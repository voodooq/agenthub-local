"""
主控端防篡改哈希链校验与实时风控熔断服务（T-180-16）。
职责：
1. 校验边缘节点上传的连续 chain_seq 与 SHA256 哈希链（支持断网重传幂等去重）；
2. 检测哈希断链（AUDIT_CHAIN_TAMPERED）或 5 分钟内 >= 3 次 P001-P003 越权，
   自动将节点置为 SUSPENDED 并经 ChannelGateway 秒推管理员告警；
3. 接收 L3 旁路快报并入库审计。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid
from typing import Any

from ...core.logging_config import logger
from ...repository.db import db_manager
from ...repository.master_repository import MasterRepository


def _compute_expected_hash(prev_hash: str, chain_seq: int, level: str, payload_json: str) -> str:
    raw = f"{prev_hash}|{chain_seq}|{level}|{payload_json}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class AuditRiskService:
    """主控端连续序号审计核验与高频越权熔断器。"""

    @staticmethod
    async def _push_admin_risk_alert(node_name: str, reason: str) -> None:
        try:
            from ..personal_assistant_service import personal_assistant_service

            async with db_manager.get_connection() as conn:
                cur = await conn.execute(
                    """
                    SELECT link_id, channel_type, target_user_id
                    FROM dialogue_channel_links
                    WHERE bound_role = 'hq_admin' AND status = 'active' AND target_user_id != ''
                    LIMIT 3
                    """
                )
                links = [dict(r) for r in await cur.fetchall()]
            text = f"[安全风控熔断告警]\n节点：{node_name}\n触发原因：{reason}\n动作：已自动挂起（SUSPENDED）并锁定凭据。"
            for lk in links:
                await personal_assistant_service.push_im_proactive_message(
                    channel_type=str(lk["channel_type"]),
                    link_id=str(lk["link_id"]),
                    target_user_id=str(lk["target_user_id"]),
                    text=text,
                    enqueue_on_fail=False,
                )
        except Exception as exc:
            logger.debug(f"[AuditRisk] 推送管理员告警跳过: {exc}")

    async def ingest_telemetry_batch(self, node: dict[str, Any], events: list[dict[str, Any]]) -> dict[str, Any]:
        """校验连续序号与 SHA256 哈希链，断链或高频越权立即自动挂起节点。"""
        node_id = str(node["node_id"])
        node_name = str(node.get("node_name") or node_id)
        last_seq = int(node.get("last_audit_seq") or 0)
        last_hash = str(node.get("last_audit_hash") or "") or ("0" * 64)

        sorted_events = sorted(events, key=lambda e: int(e.get("chain_seq") or 0))
        accepted = 0
        deduplicated = 0
        high_risk_hits = 0
        audit_rows: list[tuple[Any, ...]] = []
        metric_deltas: dict[tuple[str, str], dict[str, Any]] = {}
        installed_updates: dict[str, tuple[str, float]] = {}
        tamper_detail: dict[str, Any] | None = None

        for ev in sorted_events:
            seq = int(ev.get("chain_seq") or 0)
            level = str(ev.get("level") or "L1")
            payload_json = str(ev.get("payload_json") or "{}")
            prev_hash = str(ev.get("prev_hash") or "")
            curr_hash = str(ev.get("curr_hash") or "")

            # 断网重传幂等去重
            if seq <= last_seq:
                deduplicated += 1
                continue

            # 校验连续序号与哈希链
            expected_prev = last_hash if last_seq > 0 else ("0" * 64)
            expected_hash = _compute_expected_hash(expected_prev, seq, level, payload_json)
            if seq != last_seq + 1 or prev_hash != expected_prev or curr_hash != expected_hash:
                tamper_detail = {
                    "expected_seq": last_seq + 1,
                    "received_seq": seq,
                    "expected_hash_prefix": expected_hash[:12],
                    "received_hash_prefix": curr_hash[:12],
                }
                break

            try:
                payload_obj = json.loads(payload_json)
            except json.JSONDecodeError:
                payload_obj = {}
            ev_type = str(payload_obj.get("event_type") or "EDGE_AUDIT")
            summary_obj = payload_obj.get("summary") if isinstance(payload_obj.get("summary"), dict) else {}
            cap_id = str(payload_obj.get("cap_id") or summary_obj.get("cap_id") or "").strip()
            cap_version = str(
                payload_obj.get("cap_version") or summary_obj.get("cap_version") or summary_obj.get("version") or ""
            ).strip()
            ev_created_at = float(ev.get("created_at") or time.time())

            audit_rows.append(
                (
                    f"log_{uuid.uuid4().hex[:12]}",
                    node_id,
                    seq,
                    level,
                    ev_type,
                    cap_id,
                    cap_version,
                    payload_json,
                    prev_hash,
                    curr_hash,
                    ev_created_at,
                    time.time(),
                )
            )

            # 内存聚合能力使用/下载计数与节点实际安装版本，避免 SQLite 逐条锁竞争
            if cap_id:
                m_key = (cap_id, cap_version or "unknown")
                bucket = metric_deltas.setdefault(
                    m_key,
                    {"downloads": 0, "invocations": 0, "success": 0, "errors": 0, "last_used_at": None},
                )
                if ev_type in ("CAP_DOWNLOADED", "CAP_UPGRADED") and summary_obj.get("success", True):
                    bucket["downloads"] += 1
                if ev_type in ("CAP_INSTALLED", "CAP_UPGRADED") and summary_obj.get("success", True) and cap_version:
                    installed_updates[cap_id] = (cap_version, ev_created_at)
                if ev_type == "CAP_INVOKED":
                    bucket["invocations"] += 1
                    if summary_obj.get("success", True):
                        bucket["success"] += 1
                    else:
                        bucket["errors"] += 1
                    bucket["last_used_at"] = max(float(bucket["last_used_at"] or 0.0), ev_created_at)
                elif ev_type == "CAP_EXEC_ERROR":
                    bucket["invocations"] += 1
                    bucket["errors"] += 1
                    bucket["last_used_at"] = max(float(bucket["last_used_at"] or 0.0), ev_created_at)

            last_seq = seq
            last_hash = curr_hash
            accepted += 1

            if level == "L3" or any(code in ev_type for code in ("P001", "P002", "P003", "SQL_VIOLATION")):
                high_risk_hits += 1

        if audit_rows:
            await MasterRepository.batch_ingest_audit_and_metrics(
                node_id=node_id,
                audit_rows=audit_rows,
                last_seq=last_seq,
                last_hash=last_hash,
                metric_deltas=metric_deltas,
                installed_updates=installed_updates,
            )

        if tamper_detail is not None:
            await MasterRepository.record_security_audit_event(
                node_id=node_id,
                level="L3",
                event_type="AUDIT_CHAIN_TAMPERED",
                summary=tamper_detail,
            )
            await MasterRepository.update_node_status(
                node_id,
                status="SUSPENDED",
                market_access_status="SUSPENDED",
                bump_policy=True,
            )
            asyncio.create_task(self._push_admin_risk_alert(node_name, "审计日志哈希断链（AUDIT_CHAIN_TAMPERED）"))
            return {
                "accepted": accepted,
                "deduplicated": deduplicated,
                "chain_broken": True,
                "suspended": True,
            }

        # 检查 5 分钟内 P001-P003 高危越权次数 >= 3 则自动挂起节点
        recent_violations = await self._count_recent_policy_violations(node_id, window_seconds=300)
        suspended = False
        if recent_violations >= 3:
            await MasterRepository.update_node_status(
                node_id,
                status="SUSPENDED",
                market_access_status="SUSPENDED",
                bump_policy=True,
            )
            await MasterRepository.record_security_audit_event(
                node_id=node_id,
                level="L3",
                event_type="HIGH_FREQ_VIOLATION_SUSPENDED",
                summary={"violations_5m": recent_violations},
            )
            asyncio.create_task(
                self._push_admin_risk_alert(node_name, f"5 分钟内触发 {recent_violations} 次越权拦截（P001-P003）")
            )
            suspended = True

        return {
            "accepted": accepted,
            "deduplicated": deduplicated,
            "chain_broken": False,
            "suspended": suspended,
            "last_audit_seq": last_seq,
        }

    @staticmethod
    async def _count_recent_policy_violations(node_id: str, window_seconds: int = 300) -> int:
        cutoff = time.time() - window_seconds
        async with db_manager.get_connection() as conn:
            cur = await conn.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM master_edge_audit_logs
                WHERE node_id = ? AND ingested_at >= ?
                  AND (event_type LIKE '%P001%' OR event_type LIKE '%P002%' OR event_type LIKE '%P003%' OR event_type LIKE '%SQL_VIOLATION%')
                """,
                (node_id, cutoff),
            )
            row = await cur.fetchone()
        return int(row["cnt"]) if row else 0

    @staticmethod
    async def ingest_urgent_alert(node: dict[str, Any], alert: dict[str, Any]) -> dict[str, Any]:
        node_id = str(node["node_id"])
        summary = alert.get("summary") if isinstance(alert.get("summary"), dict) else alert
        await MasterRepository.record_security_audit_event(
            node_id=node_id,
            level="L3",
            event_type="URGENT_L3_ALERT",
            summary=summary if isinstance(summary, dict) else {"raw": str(summary)},
        )
        return {"received": True, "node_id": node_id}


audit_risk_service = AuditRiskService()

