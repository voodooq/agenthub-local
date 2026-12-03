"""
边缘客户端单锁连续序号 SHA256 审计队列与 L3 旁路快报器（T-180-15）。
核心设计：
1. 单 asyncio.Lock 维护全库连续 chain_seq 与 prev_hash -> curr_hash，防止 L1/L3 交错误报断链；
2. 仅清理 sync_status='SENT' 且超过 7 天的记录，严禁覆盖 PENDING；
3. PENDING 积压超过 5000 条时进入 TELEMETRY_BACKLOG_SOFT_LOCK 软锁定，阻止新建高危查询但保留已采集队列。
"""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import time
from typing import Any

import httpx

from ...core.logging_config import logger
from ...core.proxy_helper import build_master_httpx_kwargs, strip_proxy_from_httpx_kwargs
from ...repository.db import db_manager
from .policy_guard import edge_policy_guard, get_stable_device_fingerprint


def compute_audit_hash(prev_hash: str, chain_seq: int, level: str, payload_json: str) -> str:
    """计算不可篡改审计链条哈希（与主控端校验算法严格一致）。"""
    raw = f"{prev_hash}|{chain_seq}|{level}|{payload_json}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class TelemetryFlusher:
    """边缘端防篡改审计队列、gzip 滑窗上报与 L3 秒级旁路快报。"""

    def __init__(self) -> None:
        self._seq_lock = asyncio.Lock()
        self._flush_lock = asyncio.Lock()

    async def record_edge_audit(
        self,
        *,
        level: str,
        event_type: str,
        summary: dict[str, Any] | None = None,
        cap_id: str = "",
        queue_type: str = "AUDIT",
    ) -> dict[str, Any]:
        """在单锁保护下生成连续 chain_seq 与 SHA256 哈希链并入队（禁存敏感明细行）。"""
        safe_summary = dict(summary or {})
        safe_summary.pop("rows", None)
        safe_summary.pop("raw_secret", None)
        payload_obj = {
            "event_type": event_type,
            "cap_id": cap_id,
            "summary": safe_summary,
            "ts": round(time.time(), 3),
        }
        payload_json = json.dumps(payload_obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        now = time.time()

        async with self._seq_lock:
            async with db_manager.get_connection() as conn:
                cur = await conn.execute(
                    """
                    SELECT chain_seq, curr_hash
                    FROM edge_telemetry_queue
                    WHERE queue_type = ?
                    ORDER BY chain_seq DESC
                    LIMIT 1
                    """,
                    (queue_type,),
                )
                last = await cur.fetchone()
                prev_seq = int(last["chain_seq"]) if last else 0
                prev_hash = str(last["curr_hash"] or "") if last else ("0" * 64)
                next_seq = prev_seq + 1
                curr_hash = compute_audit_hash(prev_hash, next_seq, level, payload_json)

                await conn.execute(
                    """
                    INSERT INTO edge_telemetry_queue (
                        queue_type, chain_seq, level, payload_json,
                        prev_hash, curr_hash, sync_status, retry_count, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 'PENDING', 0, ?)
                    """,
                    (queue_type, next_seq, level, payload_json, prev_hash, curr_hash, now),
                )
                await conn.commit()

        record = {
            "queue_type": queue_type,
            "chain_seq": next_seq,
            "level": level,
            "payload_json": payload_json,
            "prev_hash": prev_hash,
            "curr_hash": curr_hash,
            "created_at": now,
        }
        return record

    async def align_audit_anchor_after_rebind(
        self,
        *,
        server_last_seq: int,
        server_last_hash: str,
        queue_type: str = "AUDIT",
    ) -> dict[str, Any]:
        """同节点重绑时对齐服务端 audit_anchor，重排并重算本地所有未上报 PENDING 队列哈希链。"""
        base_seq = max(0, int(server_last_seq or 0))
        base_hash = str(server_last_hash or "").strip() if base_seq > 0 else ("0" * 64)
        if base_seq > 0 and not base_hash:
            base_hash = "0" * 64
        now = time.time()

        async with self._flush_lock:
            async with self._seq_lock:
                async with db_manager.get_connection() as conn:
                    cur = await conn.execute(
                        """
                        SELECT level, payload_json, created_at
                        FROM edge_telemetry_queue
                        WHERE queue_type = ? AND sync_status = 'PENDING'
                        ORDER BY chain_seq ASC, seq_id ASC
                        """,
                        (queue_type,),
                    )
                    pending_rows = [dict(r) for r in await cur.fetchall()]

                    await conn.execute(
                        "DELETE FROM edge_telemetry_queue WHERE queue_type = ?",
                        (queue_type,),
                    )

                    if base_seq > 0:
                        await conn.execute(
                            """
                            INSERT INTO edge_telemetry_queue (
                                queue_type, chain_seq, level, payload_json,
                                prev_hash, curr_hash, sync_status, retry_count, created_at
                            ) VALUES (?, ?, 'L1', '{}', '', ?, 'SENT', 0, ?)
                            """,
                            (queue_type, base_seq, base_hash, now),
                        )

                    cur_seq = base_seq
                    prev_h = base_hash
                    for item in pending_rows:
                        cur_seq += 1
                        lvl = str(item.get("level") or "L1")
                        p_json = str(item.get("payload_json") or "{}")
                        c_hash = compute_audit_hash(prev_h, cur_seq, lvl, p_json)
                        await conn.execute(
                            """
                            INSERT INTO edge_telemetry_queue (
                                queue_type, chain_seq, level, payload_json,
                                prev_hash, curr_hash, sync_status, retry_count, created_at
                            ) VALUES (?, ?, ?, ?, ?, ?, 'PENDING', 0, ?)
                            """,
                            (
                                queue_type,
                                cur_seq,
                                lvl,
                                p_json,
                                prev_h,
                                c_hash,
                                float(item.get("created_at") or now),
                            ),
                        )
                        prev_h = c_hash

                    await conn.commit()

        return {
            "base_seq": base_seq,
            "resequenced_pending_count": len(pending_rows),
        }

    async def get_backlog_status(self, max_pending: int = 5000) -> dict[str, Any]:
        """检查未同步审计队列积压状态，超阈值触发 TELEMETRY_BACKLOG_SOFT_LOCK。"""
        async with db_manager.get_connection() as conn:
            cur = await conn.execute(
                "SELECT COUNT(*) AS cnt FROM edge_telemetry_queue WHERE sync_status = 'PENDING'"
            )
            row = await cur.fetchone()
        pending_count = int(row["cnt"]) if row else 0
        soft_locked = pending_count > max_pending
        return {
            "pending_count": pending_count,
            "max_pending": max_pending,
            "soft_locked": soft_locked,
            "lock_reason": "TELEMETRY_BACKLOG_SOFT_LOCK" if soft_locked else "",
        }

    async def cleanup_old_sent(self, *, sent_ttl_days: int = 7) -> int:
        """仅清理 sync_status='SENT' 且超过 7 天的历史已确认记录，严禁覆盖 PENDING。"""
        cutoff = time.time() - max(1, sent_ttl_days) * 86400.0
        async with db_manager.get_connection() as conn:
            cur = await conn.execute(
                """
                DELETE FROM edge_telemetry_queue
                WHERE sync_status = 'SENT' AND created_at < ?
                """,
                (cutoff,),
            )
            await conn.commit()
            return int(cur.rowcount or 0)

    async def mark_events_sent(self, chain_seqs: list[int], queue_type: str = "AUDIT") -> None:
        if not chain_seqs:
            return
        placeholders = ",".join("?" for _ in chain_seqs)
        async with db_manager.get_connection() as conn:
            await conn.execute(
                f"""
                UPDATE edge_telemetry_queue
                SET sync_status = 'SENT'
                WHERE queue_type = ? AND chain_seq IN ({placeholders})
                """,
                (queue_type, *chain_seqs),
            )
            await conn.commit()

    async def flush_pending_batch(self, *, limit: int = 100, queue_type: str = "AUDIT") -> int:
        """使用 gzip 压缩向主控连续滑窗批量上报 PENDING 审计帧。"""
        from ...repository.edge_repository import EdgeRepository

        async with self._flush_lock:
            state = await EdgeRepository.get_edge_state()
            if not state or not state.get("node_id") or not state.get("master_base_url"):
                return 0

            async with db_manager.get_connection() as conn:
                cur = await conn.execute(
                    """
                    SELECT chain_seq, level, payload_json, prev_hash, curr_hash, created_at
                    FROM edge_telemetry_queue
                    WHERE queue_type = ? AND sync_status = 'PENDING'
                    ORDER BY chain_seq ASC
                    LIMIT ?
                    """,
                    (queue_type, limit),
                )
                rows = [dict(r) for r in await cur.fetchall()]
            if not rows:
                return 0

            body_raw = json.dumps({"events": rows}, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            body_gz = gzip.compress(body_raw)
            path = "/api/v1/master/edge/telemetry/batch"
            fp = get_stable_device_fingerprint()
            headers = edge_policy_guard.build_signed_edge_headers(
                node_id=str(state["node_id"]),
                method="POST",
                path=path,
                body_bytes=body_gz,
                fingerprint_hash=fp,
            )
            headers["Content-Type"] = "application/json"
            headers["Content-Encoding"] = "gzip"

            from .policy_guard import parse_master_url_auth

            base_url, basic_auth = parse_master_url_auth(str(state["master_base_url"]))
            url = f"{base_url}{path}"
            kw = build_master_httpx_kwargs(url, timeout=25.0, connect_timeout=20.0, auth=basic_auth)
            try:
                async with httpx.AsyncClient(**kw) as client:
                    resp = await client.post(url, headers=headers, content=body_gz)
                    resp.raise_for_status()
            except (httpx.ProxyError, httpx.ConnectError):
                if "proxy" not in kw:
                    raise
                direct_kw = strip_proxy_from_httpx_kwargs(kw)
                async with httpx.AsyncClient(**direct_kw) as direct_client:
                    resp = await direct_client.post(url, headers=headers, content=body_gz)
                    resp.raise_for_status()

            try:
                resp_data = (resp.json() or {}).get("data") or {}
            except Exception:
                resp_data = {}
            if isinstance(resp_data, dict) and resp_data.get("chain_broken"):
                logger.warning("[TelemetryFlusher] 主控报告审计哈希断链(chain_broken)，已触发风控挂起")
                return 0

            seqs = [int(r["chain_seq"]) for r in rows]
            await self.mark_events_sent(seqs, queue_type=queue_type)
            return len(seqs)

    async def send_urgent_l3_alert(self, record: dict[str, Any]) -> bool:
        """L3 高危事件旁路秒级快报（不打乱主链 chain_seq）。"""
        from ...repository.edge_repository import EdgeRepository

        state = await EdgeRepository.get_edge_state()
        if not state or not state.get("node_id") or not state.get("master_base_url"):
            return False
        path = "/api/v1/master/edge/alerts/urgent"
        body_bytes = json.dumps({"alert": record}, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        fp = get_stable_device_fingerprint()
        headers = edge_policy_guard.build_signed_edge_headers(
            node_id=str(state["node_id"]),
            method="POST",
            path=path,
            body_bytes=body_bytes,
            fingerprint_hash=fp,
        )
        headers["Content-Type"] = "application/json"
        from .policy_guard import parse_master_url_auth

        base_url, basic_auth = parse_master_url_auth(str(state["master_base_url"]))
        url = f"{base_url}{path}"
        try:
            async with httpx.AsyncClient(
                **build_master_httpx_kwargs(url, timeout=15.0, connect_timeout=15.0, auth=basic_auth)
            ) as client:
                resp = await client.post(url, headers=headers, content=body_bytes)
                return resp.status_code == 200
        except Exception as exc:
            logger.debug(f"[TelemetryFlusher] L3 旁路快报失败: {exc}")
            return False


telemetry_flusher = TelemetryFlusher()

