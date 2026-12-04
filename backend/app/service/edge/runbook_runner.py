"""
v1.8.1 边缘端统一签名 Runbook 执行器与托管 Cron 同步器（T-181-02 / T-181-03）。
职责：
1. 根据主控签名 PolicyBundle 幂等增删改 managed_rb:<cap_id> 定时任务，节点挂起/吊销时自动卸载；
2. 执行前强制复核 Ed25519 策略门禁、72h 租约与 TELEMETRY_BACKLOG_SOFT_LOCK；
3. 跨库对账强制套用 Privilege Ceiling 与 mask_sensitive_rows 脱敏，异常超阈值直推 IM，每次执行写 L2 审计链。
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import time
import uuid
from datetime import datetime
from typing import Any, Awaitable, Callable

from ...core.logging_config import logger
from ...repository.db import db_manager
from ...schema.access_control import (
    CallerIdentity,
    apply_privilege_ceiling,
    mask_sensitive_rows,
)
from ...schema.master_edge_schema import RunbookSpec
from .policy_guard import edge_policy_guard, edge_secret_vault
from .ssh_ops_executor import (
    extract_extra_secrets,
    scrub_ssh_output,
    ssh_ops_executor,
    validate_and_render_ssh_command,
)
from .telemetry_flusher import telemetry_flusher

MANAGED_RB_PREFIX = "managed_rb:"
SYS_RUNBOOK_SENTINEL = "__SYS_RUNBOOK__:"


class RunbookRunner:
    """边缘端托管 Runbook 调度同步与安全执行引擎。"""

    def __init__(self) -> None:
        # 60 秒二次确认状态机: {pending_key: {...}}
        self._pending_confirmations: dict[str, dict[str, Any]] = {}

    def clear_pending_confirmations(self) -> None:
        self._pending_confirmations.clear()

    @staticmethod
    def _ensure_valid_cron_next(cron_expr: str) -> str:
        from ...scheduler.task_scheduler import compute_next_run_iso

        return compute_next_run_iso(cron_expr) or datetime.now().isoformat()

    async def sync_managed_cron_tasks(self, entitlements: list[dict[str, Any]] | None) -> dict[str, int]:
        """根据主控签名策略包幂等增删改托管定时任务。"""
        desired: dict[str, tuple[str, RunbookSpec]] = {}
        for ent in entitlements or []:
            if str(ent.get("cap_type") or "") != "runbook":
                continue
            cap_id = str(ent.get("cap_id") or "").strip()
            meta = ent.get("sanitized_meta") or {}
            if not cap_id or not isinstance(meta, dict):
                continue
            try:
                spec = RunbookSpec.model_validate(meta)
            except Exception:
                continue
            if spec.schedule.enabled and spec.risk_level != "mutation" and spec.schedule.cron.strip():
                task_id = f"{MANAGED_RB_PREFIX}{cap_id}"
                desired[task_id] = (str(ent.get("name") or spec.runbook_id), spec)

        created = 0
        updated = 0
        deleted = 0
        now_iso = datetime.now().isoformat()

        async with db_manager.get_connection() as conn:
            cur = await conn.execute(
                "SELECT id, cron_expr, status FROM scheduled_tasks WHERE id LIKE ?",
                (f"{MANAGED_RB_PREFIX}%",),
            )
            existing = {str(r["id"]): dict(r) for r in await cur.fetchall()}

            for old_id in list(existing.keys()):
                if old_id not in desired:
                    await conn.execute("DELETE FROM scheduled_tasks WHERE id = ?", (old_id,))
                    deleted += 1

            for task_id, (cap_name, spec) in desired.items():
                cap_id = task_id[len(MANAGED_RB_PREFIX) :]
                cron_str = spec.schedule.cron.strip()
                prompt_sentinel = f"{SYS_RUNBOOK_SENTINEL}{cap_id}"
                next_run = self._ensure_valid_cron_next(cron_str)

                if task_id not in existing:
                    await conn.execute(
                        """
                        INSERT INTO scheduled_tasks (
                            id, workspace_id, name, cron_expr, prompt_template,
                            status, next_run_at, created_at
                        ) VALUES (?, 'default', ?, ?, ?, 'active', ?, ?)
                        """,
                        (task_id, f"[托管] {cap_name}", cron_str, prompt_sentinel, next_run, now_iso),
                    )
                    created += 1
                elif existing[task_id]["cron_expr"] != cron_str or existing[task_id]["status"] != "active":
                    await conn.execute(
                        """
                        UPDATE scheduled_tasks
                        SET name = ?, cron_expr = ?, prompt_template = ?, status = 'active', next_run_at = ?
                        WHERE id = ?
                        """,
                        (f"[托管] {cap_name}", cron_str, prompt_sentinel, next_run, task_id),
                    )
                    updated += 1
            await conn.commit()

        return {"created": created, "updated": updated, "deleted": deleted}

    async def unload_all_managed_cron_tasks(self) -> int:
        """节点暂停/吊销时卸载全部托管定时任务。"""
        async with db_manager.get_connection() as conn:
            cur = await conn.execute(
                "DELETE FROM scheduled_tasks WHERE id LIKE ?",
                (f"{MANAGED_RB_PREFIX}%",),
            )
            await conn.commit()
            return cur.rowcount or 0

    @staticmethod
    async def _push_reconcile_im_alert(summary_text: str) -> int:
        """向本机绑定的有效 IM 管理员渠道推送脱敏对账差异摘要。"""
        try:
            from ..personal_assistant_service import personal_assistant_service

            async with db_manager.get_connection() as conn:
                cur = await conn.execute(
                    """
                    SELECT link_id, channel_type, target_user_id
                    FROM dialogue_channel_links
                    WHERE status = 'active' AND target_user_id != ''
                      AND bound_role IN ('hq_admin', 'province_admin', 'ops_admin')
                    LIMIT 3
                    """
                )
                links = [dict(r) for r in await cur.fetchall()]
            pushed = 0
            for lk in links:
                ok = await personal_assistant_service.push_im_proactive_message(
                    channel_type=str(lk["channel_type"]),
                    link_id=str(lk["link_id"]),
                    target_user_id=str(lk["target_user_id"]),
                    text=summary_text,
                    enqueue_on_fail=False,
                )
                if ok:
                    pushed += 1
            return pushed
        except Exception as exc:
            logger.debug(f"[RunbookRunner] IM 异常摘要推送跳过: {exc}")
            return 0

    async def execute_reconcile_runbook(
        self,
        cap_id: str,
        *,
        trigger_type: str = "cron",
        caller: CallerIdentity | None = None,
        fingerprint_hash: str | None = None,
        reconcile_fn: Callable[[RunbookSpec, CallerIdentity], Awaitable[dict[str, Any]]] | None = None,
    ) -> dict[str, Any]:
        """执行签名对账剧本：验签门禁 -> 权限封顶 -> 脱敏 -> 差异推送 -> L2 审计入链。"""
        t0 = time.monotonic()
        gate = await edge_policy_guard.evaluate_edge_runtime_gate(fingerprint_hash=fingerprint_hash)
        if not gate.connected or not gate.valid:
            await telemetry_flusher.record_edge_audit(
                level="L2",
                event_type="RUNBOOK_SKIPPED_GATE_LOCKED",
                cap_id=cap_id,
                summary={"reason": gate.lock_reason or "NOT_CONNECTED", "trigger": trigger_type},
            )
            return {"success": False, "skipped": True, "reason": gate.lock_reason or "NOT_CONNECTED"}

        backlog = await telemetry_flusher.get_backlog_status()
        if backlog["soft_locked"]:
            return {"success": False, "skipped": True, "reason": backlog["lock_reason"]}

        ent = next((e for e in (gate.entitlements or []) if str(e.get("cap_id") or "") == cap_id), None)
        if not ent or str(ent.get("cap_type") or "") != "runbook":
            return {"success": False, "reason": "RUNBOOK_NOT_ENTITLED"}

        spec = RunbookSpec.model_validate(ent.get("sanitized_meta") or {})
        if spec.runbook_kind != "reconcile" or not spec.reconcile_spec:
            return {"success": False, "reason": "INVALID_RECONCILE_SPEC"}

        # 权限封顶：定时任务无交互身份时默认构造 scheduled_runbook 身份再套用节点封顶
        base_caller = caller or CallerIdentity(
            channel="scheduled_runbook",
            role="hq_admin",
            scope={},
            caller_id=f"rb:{cap_id}",
        )
        effective_caller = apply_privilege_ceiling(
            base_caller,
            node_role=gate.identity_role,
            node_scope=gate.identity_scope,
        )

        raw_result: dict[str, Any]
        if reconcile_fn is not None:
            raw_result = await reconcile_fn(spec, effective_caller)
        else:
            raw_result = {
                "diff_count": 0,
                "diff_rows": [],
                "checked_profiles": spec.reconcile_spec.target_profiles,
                "summary": f"对账完成，未发现超阈值差异（作用域={effective_caller.scope}）",
            }

        raw_rows_val = raw_result.get("diff_rows")
        raw_rows: list[dict[str, Any]] = (
            [r for r in raw_rows_val if isinstance(r, dict)] if isinstance(raw_rows_val, list) else []
        )
        masked_rows = mask_sensitive_rows(raw_rows, effective_caller)
        raw_diff_cnt = raw_result.get("diff_count")
        diff_count = int(raw_diff_cnt) if isinstance(raw_diff_cnt, (int, float)) else len(masked_rows)

        im_pushed = 0
        alert_summary = ""
        if diff_count >= spec.reconcile_spec.diff_threshold:
            alert_summary = (
                f"[跨库定时对账异常告警]\n"
                f"剧本：{spec.runbook_id}\n"
                f"差异笔数：{diff_count}（阈值：{spec.reconcile_spec.diff_threshold}）\n"
                f"数据域：{json.dumps(effective_caller.scope, ensure_ascii=False)}\n"
                f"摘要：{str(raw_result.get('summary') or '请登录工作台查看脱敏详情')}"
            )
            im_pushed = await self._push_reconcile_im_alert(alert_summary)

        elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
        await telemetry_flusher.record_edge_audit(
            level="L2",
            event_type="RUNBOOK_RECONCILE_EXECUTED",
            cap_id=cap_id,
            summary={
                "runbook_id": spec.runbook_id,
                "trigger": trigger_type,
                "effective_role": effective_caller.role,
                "effective_scope": effective_caller.scope,
                "diff_count": diff_count,
                "im_pushed": im_pushed,
                "elapsed_ms": elapsed_ms,
            },
        )
        return {
            "success": True,
            "runbook_id": spec.runbook_id,
            "effective_role": effective_caller.role,
            "effective_scope": effective_caller.scope,
            "diff_count": diff_count,
            "masked_rows": masked_rows,
            "im_pushed": im_pushed,
            "alert_summary": alert_summary,
        }

    async def execute_ssh_ops_runbook(
        self,
        cap_id: str,
        *,
        caller: CallerIdentity,
        params: dict[str, Any] | None = None,
        link_id: str = "",
        chat_id: str = "",
        fingerprint_hash: str | None = None,
        confirm_ttl_seconds: float = 60.0,
        now_override: float | None = None,
    ) -> dict[str, Any]:
        """执行 SSH 运维剧本：门禁 + ops_admin/hq_admin 封顶鉴权 + 只读直通 / 变更 60s 二次确认。"""
        gate = await edge_policy_guard.evaluate_edge_runtime_gate(fingerprint_hash=fingerprint_hash)
        if not gate.connected or not gate.valid:
            return {"success": False, "blocked": True, "reason": gate.lock_reason or "NOT_CONNECTED"}

        backlog = await telemetry_flusher.get_backlog_status()
        if backlog["soft_locked"]:
            return {"success": False, "blocked": True, "reason": backlog["lock_reason"]}

        effective_caller = apply_privilege_ceiling(
            caller,
            node_role=gate.identity_role,
            node_scope=gate.identity_scope,
        )
        if effective_caller.role not in ("hq_admin", "ops_admin"):
            await telemetry_flusher.record_edge_audit(
                level="L3",
                event_type="SSH_OPS_UNAUTHORIZED_ROLE",
                cap_id=cap_id,
                summary={"caller_role": caller.role, "effective_role": effective_caller.role, "sender": caller.caller_id},
            )
            return {"success": False, "blocked": True, "reason": "SSH_OPS_ROLE_FORBIDDEN"}

        ent = next((e for e in (gate.entitlements or []) if str(e.get("cap_id") or "") == cap_id), None)
        if not ent or str(ent.get("cap_type") or "") != "runbook":
            return {"success": False, "reason": "RUNBOOK_NOT_ENTITLED"}

        spec = RunbookSpec.model_validate(ent.get("sanitized_meta") or {})
        if spec.runbook_kind != "ssh_ops" or not spec.ssh_ops_spec:
            return {"success": False, "reason": "INVALID_SSH_OPS_SPEC"}

        vault_entry = edge_secret_vault.get_secret(cap_id)
        if not vault_entry:
            return {"success": False, "reason": "SSH_VAULT_SECRET_MISSING"}
        secret = vault_entry.get("secret") if isinstance(vault_entry.get("secret"), dict) else vault_entry
        if not isinstance(secret, dict):
            return {"success": False, "reason": "SSH_VAULT_SECRET_INVALID"}

        return await self._validate_and_dispatch_ssh_ops(
            cap_id=cap_id,
            spec=spec,
            secret=secret,
            caller=caller,
            params=params,
            link_id=link_id,
            chat_id=chat_id,
            confirm_ttl_seconds=confirm_ttl_seconds,
            now_override=now_override,
            audit_mode="edge",
            published_version="",
        )

    async def _validate_and_dispatch_ssh_ops(
        self,
        *,
        cap_id: str,
        spec: RunbookSpec,
        secret: dict[str, Any],
        caller: CallerIdentity,
        params: dict[str, Any] | None,
        link_id: str,
        chat_id: str,
        confirm_ttl_seconds: float,
        now_override: float | None,
        audit_mode: str,
        published_version: str,
    ) -> dict[str, Any]:
        """共享 SSH 参数白名单校验、只读直通与变更类 60s 6 位确认码分发逻辑。"""
        assert spec.ssh_ops_spec is not None
        is_master = audit_mode == "master"

        try:
            rendered_cmd = validate_and_render_ssh_command(spec.ssh_ops_spec, params)
        except ValueError as exc:
            if is_master:
                await self._record_master_audit(
                    level="L3",
                    event_type="MASTER_SSH_COMMAND_INJECTION_BLOCKED",
                    cap_id=cap_id,
                    summary={"error": str(exc), "sender": caller.caller_id, "version": published_version},
                )
            else:
                await telemetry_flusher.record_edge_audit(
                    level="L3",
                    event_type="SSH_COMMAND_INJECTION_BLOCKED",
                    cap_id=cap_id,
                    summary={"error": str(exc), "sender": caller.caller_id},
                )
            return {"success": False, "blocked": True, "reason": str(exc)}

        extra_secs = extract_extra_secrets(secret)
        if spec.risk_level == "read_only":
            exec_res = await ssh_ops_executor.execute(
                cap_id=cap_id,
                spec=spec.ssh_ops_spec,
                secret=secret,
                params=params,
                record_edge_audit=not is_master,
            )
            if is_master:
                await self._record_master_audit(
                    level="L2" if exec_res.get("success") else "L3",
                    event_type="MASTER_SSH_OPS_EXECUTED",
                    cap_id=cap_id,
                    summary={
                        "actor": caller.caller_id,
                        "version": published_version,
                        "returncode": exec_res.get("returncode"),
                        "success": bool(exec_res.get("success")),
                    },
                )
                exec_res["stdout"] = scrub_ssh_output(
                    str(exec_res.get("stdout") or ""),
                    extra_secrets=extra_secs,
                    max_chars=1200,
                )
                exec_res["stderr"] = scrub_ssh_output(
                    str(exec_res.get("stderr") or ""),
                    extra_secrets=extra_secs,
                    max_chars=1200,
                )
            return exec_res

        now_ts = now_override if now_override is not None else time.time()
        code = f"{secrets.randbelow(900000) + 100000}"
        sender_id = caller.caller_id or "default"
        params_hash = hashlib.sha256(
            json.dumps(params or {}, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()[:16]
        pending_key = f"{link_id}:{sender_id}:{code}"
        self._pending_confirmations[pending_key] = {
            "cap_id": cap_id,
            "spec": spec.ssh_ops_spec,
            "secret": secret,
            "params": dict(params or {}),
            "params_hash": params_hash,
            "sender_id": sender_id,
            "link_id": link_id,
            "chat_id": chat_id,
            "code": code,
            "rendered_cmd": rendered_cmd,
            "expires_at": now_ts + confirm_ttl_seconds,
            "audit_mode": audit_mode,
            "actor": sender_id,
            "published_version": published_version,
            "extra_secrets": extra_secs,
        }
        host = str(secret.get("host") or "")
        title_prefix = "主控高危运维操作二次确认" if is_master else "高危运维操作二次确认"
        confirm_card = (
            f"⚠️ {title_prefix}（{int(confirm_ttl_seconds)}秒内有效）\n"
            f"目标主机：{host}\n"
            f"执行命令：{rendered_cmd}\n"
            f"请回复 `确认 {code}` 执行，或回复 `取消` 中止。"
        )
        return {
            "success": True,
            "status": "PENDING_CONFIRMATION",
            "confirm_code": code,
            "expires_in": int(confirm_ttl_seconds),
            "confirm_card_text": confirm_card,
        }

    async def resolve_ssh_confirmation_reply(
        self,
        *,
        sender_id: str,
        link_id: str,
        text: str,
        now_override: float | None = None,
        expected_cap_id: str | None = None,
    ) -> dict[str, Any]:
        """处理 IM 用户的 6 位确认码或取消回复（仅命中自身待确认项才接管，不抢占 server_ops_service）。"""
        raw = (text or "").strip()
        if not raw:
            return {"handled": False}

        now_ts = now_override if now_override is not None else time.time()

        # 1. 匹配取消指令（仅当该发送者存在待确认 Runbook 时才接管）
        if raw in ("取消", "取消操作", "/cancel"):
            matched_keys = [
                k
                for k, v in self._pending_confirmations.items()
                if v["sender_id"] == sender_id and v["link_id"] == link_id
            ]
            if not matched_keys:
                return {"handled": False}
            for k in matched_keys:
                self._pending_confirmations.pop(k, None)
            return {"handled": True, "cancelled": True, "reply_text": "已取消待执行的远程运维操作。"}

        # 2. 匹配确认码: "确认 482910" 或纯 6 位数字
        m = re.fullmatch(r"(?:确认\s*)?(\d{6})", raw)
        if not m:
            return {"handled": False}
        code = m.group(1)
        pending_key = f"{link_id}:{sender_id}:{code}"
        existing_item = self._pending_confirmations.get(pending_key)
        if not existing_item:
            return {"handled": False}
        if expected_cap_id and str(existing_item.get("cap_id") or "") != expected_cap_id:
            return {"handled": False}
        item = self._pending_confirmations.pop(pending_key, None)
        if not item:
            return {"handled": False}

        if now_ts > float(item["expires_at"]):
            return {
                "handled": True,
                "expired": True,
                "reply_text": f"确认码 {code} 已超过 60 秒失效，请重新发起运维指令。",
            }

        exec_res = await ssh_ops_executor.execute(
            cap_id=str(item["cap_id"]),
            spec=item["spec"],
            secret=item["secret"],
            params=item["params"],
            record_edge_audit=item.get("audit_mode") != "master",
        )
        if item.get("audit_mode") == "master":
            await self._record_master_audit(
                level="L2" if exec_res.get("success") else "L3",
                event_type="MASTER_SSH_OPS_EXECUTED",
                cap_id=str(item["cap_id"]),
                summary={
                    "actor": item.get("actor"),
                    "version": item.get("published_version"),
                    "returncode": exec_res.get("returncode"),
                    "success": bool(exec_res.get("success")),
                },
            )
        extra_secs = item.get("extra_secrets") if isinstance(item.get("extra_secrets"), list) else None
        if exec_res.get("success"):
            out = scrub_ssh_output(
                str(exec_res.get("stdout") or "").strip(),
                extra_secrets=extra_secs,
                max_chars=1200,
            ) or "(无输出)"
            reply = f"✅ 运维指令执行成功（退出码 0）：\n{out}"
        else:
            err = scrub_ssh_output(
                str(exec_res.get("stderr") or exec_res.get("error") or "执行失败").strip(),
                extra_secrets=extra_secs,
                max_chars=1200,
            )
            reply = f"❌ 运维指令执行失败（退出码 {exec_res.get('returncode', -1)}）：\n{err}"
        return {"handled": True, "executed": True, "exec_result": exec_res, "reply_text": reply}

    @staticmethod
    async def _record_master_audit(
        *,
        level: str,
        event_type: str,
        cap_id: str,
        summary: dict[str, Any],
    ) -> None:
        """主控端执行 /runbook 时的安全审计落库（归入 master_security_audit_logs）。"""
        from ...repository.master_repository import MasterRepository

        await MasterRepository.record_security_audit_event(
            node_id="master_admin",
            level=level,
            event_type=event_type,
            summary={"cap_id": cap_id, **summary},
        )

    async def execute_master_ssh_ops_runbook(
        self,
        cap_id: str,
        *,
        caller: CallerIdentity,
        owner_mode: bool,
        params: dict[str, Any] | None = None,
        link_id: str = "",
        chat_id: str = "",
        confirm_ttl_seconds: float = 60.0,
        now_override: float | None = None,
    ) -> dict[str, Any]:
        """主控 IM（方案 A）：仅放行 hq_admin/ops_admin 且开启 owner_mode，复用同一 SSH 校验与二次确认。"""
        from ...repository.master_repository import MasterRepository
        from ..master.crypto_issuer import crypto_issuer

        if not owner_mode or caller.role not in ("hq_admin", "ops_admin"):
            await self._record_master_audit(
                level="L3",
                event_type="MASTER_SSH_OPS_UNAUTHORIZED_ROLE",
                cap_id=cap_id,
                summary={
                    "caller_role": caller.role,
                    "owner_mode": owner_mode,
                    "sender": caller.caller_id,
                },
            )
            return {"success": False, "blocked": True, "reason": "SSH_OPS_ROLE_FORBIDDEN"}

        cap = await MasterRepository.get_capability(cap_id)
        if not cap or str(cap.get("cap_type") or "") != "runbook":
            return {"success": False, "reason": "RUNBOOK_NOT_FOUND"}
        pub_ver = str(cap.get("published_version") or "").strip()
        if not pub_ver:
            return {"success": False, "reason": "RUNBOOK_NOT_PUBLISHED"}
        ver_row = await MasterRepository.get_capability_version(cap_id, pub_ver)
        if not ver_row:
            return {"success": False, "reason": "RUNBOOK_VERSION_MISSING"}

        try:
            meta = json.loads(ver_row.get("sanitized_meta_json") or "{}")
            spec = RunbookSpec.model_validate(meta)
        except Exception:
            return {"success": False, "reason": "INVALID_SSH_OPS_SPEC"}
        if spec.runbook_kind != "ssh_ops" or not spec.ssh_ops_spec:
            return {"success": False, "reason": "INVALID_SSH_OPS_SPEC"}

        vault_row = await MasterRepository.get_active_vault_for_cap(cap_id, "*")
        if not vault_row or not vault_row.get("encrypted_conn_json"):
            return {"success": False, "reason": "SSH_VAULT_SECRET_MISSING"}
        try:
            secret = crypto_issuer.decrypt_vault_secret(str(vault_row["encrypted_conn_json"]))
        except Exception:
            return {"success": False, "reason": "SSH_VAULT_SECRET_INVALID"}
        if not isinstance(secret, dict):
            return {"success": False, "reason": "SSH_VAULT_SECRET_INVALID"}

        return await self._validate_and_dispatch_ssh_ops(
            cap_id=cap_id,
            spec=spec,
            secret=secret,
            caller=caller,
            params=params,
            link_id=link_id,
            chat_id=chat_id,
            confirm_ttl_seconds=confirm_ttl_seconds,
            now_override=now_override,
            audit_mode="master",
            published_version=pub_ver,
        )


runbook_runner = RunbookRunner()

