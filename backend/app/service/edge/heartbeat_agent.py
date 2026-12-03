"""
边缘客户端 60 秒轻量心跳与被动密钥轮换刷新代理（EdgeHeartbeatAgent）。
职责：
1. 定期向主控 /api/v1/master/edge/heartbeat 上报设备指纹、版本与当前策略版本号；
2. 接收主控 UPDATE_POLICY / SUSPEND / REVOKE 指令，触发策略包验签、内存凭据更新或自毁；
3. 提供 30 秒防抖的 force_sync_now() 供下游 401/403 被动刷新密钥；
4. 提供 OSS 预签名直链流式下载与 SHA256 校验（0 字节业务流量经过主控）。
"""
from __future__ import annotations

import asyncio
import hashlib
import time
from typing import Any, Callable, Coroutine

import httpx

from ...core.config import settings
from ...core.logging_config import logger
from ...core.proxy_helper import build_master_httpx_kwargs
from ...repository.db import db_manager
from ...repository.db import db_manager
from ...repository.edge_repository import EdgeRepository
from .policy_guard import edge_policy_guard, edge_secret_vault, parse_master_url_auth


async def collect_edge_activity_snapshot() -> tuple[int, str]:
    """轻量只读采集当前客户端活跃会话数与活动类型（严禁采集任何对话标题或正文）。

    Returns:
        tuple[int, str]: (active_sessions_count, current_activity_type)
    """
    try:
        async with db_manager.get_connection() as conn:
            loop_cur = await conn.execute(
                """
                SELECT
                    SUM(CASE WHEN loop_status IN ('planning', 'executing', 'verifying', 'reflecting') THEN 1 ELSE 0 END) AS running_cnt,
                    SUM(CASE WHEN loop_status = 'waiting_approval' THEN 1 ELSE 0 END) AS wait_cnt
                FROM task_loop_runs
                """
            )
            loop_row = await loop_cur.fetchone()
            running_loops = int((loop_row["running_cnt"] if loop_row else 0) or 0)
            waiting_loops = int((loop_row["wait_cnt"] if loop_row else 0) or 0)

            sched_cur = await conn.execute(
                "SELECT COUNT(*) AS cnt FROM scheduled_tasks WHERE status = 'running'"
            )
            sched_row = await sched_cur.fetchone()
            running_scheds = int((sched_row["cnt"] if sched_row else 0) or 0)

            msg_cur = await conn.execute(
                "SELECT COUNT(DISTINCT conversation_id) AS cnt FROM messages WHERE created_at >= datetime('now', '-2 minutes')"
            )
            msg_row = await msg_cur.fetchone()
            recent_chats = int((msg_row["cnt"] if msg_row else 0) or 0)

        total_active = max(running_loops + waiting_loops + running_scheds, recent_chats)
        if running_loops > 0:
            return total_active, "task_running"
        if waiting_loops > 0:
            return total_active, "waiting_approval"
        if running_scheds > 0:
            return total_active, "scheduled_running"
        if recent_chats > 0:
            return total_active, "chat_active"
        return 0, "idle"
    except Exception:
        return 0, "idle"


class EdgeHeartbeatAgent:
    """边缘端心跳同步与防抖凭据刷新器。"""

    def __init__(self) -> None:
        self._last_force_sync_mono: float = 0.0
        self._sync_lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._custom_sync_hook: Callable[[], Coroutine[Any, Any, bool]] | None = None

    def set_sync_hook_for_test(
        self,
        hook: Callable[[], Coroutine[Any, Any, bool]] | None,
    ) -> None:
        """供测试注入无网络同步钩子。"""
        self._custom_sync_hook = hook

    async def sync_once(self) -> dict[str, Any]:
        """执行一次心跳同步与策略更新。"""
        if self._custom_sync_hook is not None:
            ok = await self._custom_sync_hook()
            return {"action": "HOOK_SYNC" if ok else "NOOP"}

        state = await EdgeRepository.get_edge_state()
        if not state or not state.get("node_id") or not state.get("master_base_url"):
            return {"action": "NOT_ACTIVATED"}

        node_id = str(state["node_id"])
        raw_master_url = str(state["master_base_url"]).rstrip("/")
        master_url, basic_auth = parse_master_url_auth(raw_master_url)
        policy_ver = int(state.get("policy_version") or 0)
        from .policy_guard import get_stable_device_fingerprint

        eval_cur = await edge_policy_guard.evaluate_edge_runtime_gate()
        lease_ttl = max(1, int(eval_cur.lease_ttl_seconds or state.get("lease_ttl_seconds") or settings.edge_lease_ttl_seconds))
        need_renew = (
            eval_cur.lock_reason == "LEASE_EXPIRED_FAIL_CLOSED"
            or eval_cur.lease_remaining_seconds < (lease_ttl / 3.0)
        )

        fp = get_stable_device_fingerprint()
        active_sessions_count, current_activity_type = await collect_edge_activity_snapshot()
        import json

        body_bytes = json.dumps(
            {
                "device_fingerprint_hash": fp,
                "client_version": settings.app_version if hasattr(settings, "app_version") else "1.8.0",
                "policy_version": policy_ver,
                "active_sessions_count": active_sessions_count,
                "current_activity_type": current_activity_type,
                "renew_lease": need_renew,
            },
            separators=(",", ":"),
        ).encode("utf-8")
        path = "/api/v1/master/edge/heartbeat"
        headers = edge_policy_guard.build_signed_edge_headers(
            node_id=node_id,
            method="POST",
            path=path,
            body_bytes=body_bytes,
            fingerprint_hash=fp,
        )
        headers["Content-Type"] = "application/json"

        async with httpx.AsyncClient(
            **build_master_httpx_kwargs(master_url, timeout=25.0, connect_timeout=20.0, auth=basic_auth)
        ) as client:
            resp = await client.post(f"{master_url}{path}", headers=headers, content=body_bytes)
            resp.raise_for_status()
            data = (resp.json() or {}).get("data") or {}

        action = str(data.get("action") or "NOOP")
        if action in ("SUSPEND", "REVOKE"):
            from .ssh_ops_executor import ssh_ops_executor

            await ssh_ops_executor.kill_all_active_processes()
            edge_secret_vault.wipe_all()
            await EdgeRepository.set_lock_reason(f"NODE_{action}ED", wipe_secrets=True)
            from .runbook_runner import runbook_runner

            await runbook_runner.unload_all_managed_cron_tasks()
        elif action in ("UPDATE_POLICY", "RENEW_LEASE") and isinstance(data.get("policy_bundle"), dict):
            eval_res = await edge_policy_guard.verify_and_apply_bundle(
                bundle=data["policy_bundle"],
                master_base_url=raw_master_url,
                fingerprint_hash=fp,
            )
            from .runbook_runner import runbook_runner

            await runbook_runner.sync_managed_cron_tasks(eval_res.entitlements)
            if eval_res.valid:
                try:
                    from .capability_installer import capability_installer

                    # 心跳阶段仅刷新安全策略边界与清理吊销能力，不在后台静默下载大包（由用户显式点击触发安装与进度展示）
                    await capability_installer.sync_policy_state_only(eval_res.entitlements)
                except Exception as inst_err:
                    logger.warning(f"[EdgeHeartbeat] 同步托管安全状态跳过: {inst_err}")

        try:
            from .telemetry_flusher import telemetry_flusher

            await telemetry_flusher.flush_pending_batch(limit=100)
        except Exception as flush_err:
            logger.debug(f"[EdgeHeartbeat] 批量刷新审计日志跳过: {flush_err}")
        return data

    async def force_sync_now(self, *, debounce_seconds: float = 30.0) -> bool:
        """在下游返回 401/403 时触发防抖即时心跳刷新，返回是否实际发起了同步。"""
        async with self._sync_lock:
            now_mono = time.monotonic()
            if self._last_force_sync_mono > 0 and (now_mono - self._last_force_sync_mono) < debounce_seconds:
                return False
            self._last_force_sync_mono = now_mono
            try:
                await self.sync_once()
                return True
            except Exception as exc:
                logger.warning(f"[EdgeHeartbeat] 被动防抖刷新失败: {exc}")
                return False

    @staticmethod
    async def download_presigned_artifact(presigned_url: str, expected_sha256: str = "") -> bytes:
        """直接从对象存储预签名 URL 拉取能力包并校验 SHA256（零流量经主控）。"""
        async with httpx.AsyncClient(timeout=120.0) as client:
            resp = await client.get(presigned_url)
            resp.raise_for_status()
            content = resp.content
        if expected_sha256:
            actual = hashlib.sha256(content).hexdigest()
            if actual.lower() != expected_sha256.strip().lower():
                raise ValueError(f"ARTIFACT_SHA256_MISMATCH: expected={expected_sha256}, actual={actual}")
        return content

    def start_background_loop(self, interval_seconds: float = 60.0) -> None:
        if self._task and not self._task.done():
            return
        self._stop_event.clear()

        async def _loop() -> None:
            while not self._stop_event.is_set():
                try:
                    await self.sync_once()
                except Exception as exc:
                    logger.debug(f"[EdgeHeartbeat] 定时心跳跳过: {exc}")
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=interval_seconds)
                except asyncio.TimeoutError:
                    continue

        self._task = asyncio.create_task(_loop())

    async def stop_background_loop(self) -> None:
        self._stop_event.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None


edge_heartbeat_agent = EdgeHeartbeatAgent()

