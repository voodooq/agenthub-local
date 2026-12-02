"""主控端全局态势大屏聚合编排服务（MasterDashboardService）。

负责将主控多张控制面与遥测表限流聚合为前端大屏直接消费的态势总览、
三态节点在线矩阵（<=90s 在线 / 90s~180s 延迟 / >180s 离线）、24h 小时桶趋势，
以及包含完整详情载荷的四类统一消息流。
"""
from __future__ import annotations

import json
import time
from datetime import datetime
from typing import Any

from ...core.config import settings
from ...repository.master_repository import MasterRepository
from .market_gate_service import is_semver_gte

HEARTBEAT_ONLINE_SECONDS = 90.0
HEARTBEAT_DELAYED_SECONDS = 180.0


def _safe_json_loads(raw: Any, default: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return default
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return default


def derive_node_live_state(
    status: str,
    last_heartbeat_at: float | None,
    *,
    now_ts: float | None = None,
) -> tuple[str, int | None]:
    """根据节点生命周期状态与心跳延迟计算三态在线状态。

    Returns:
        tuple[str, int | None]: (live_state, heartbeat_age_seconds)
            live_state 取值: online | delayed | offline | pending | suspended | revoked
    """
    now = now_ts if now_ts is not None else time.time()
    norm_status = (status or "").strip().upper()
    if norm_status == "PENDING_ACTIVATE":
        return "pending", None
    if norm_status == "SUSPENDED":
        return "suspended", None
    if norm_status == "REVOKED":
        return "revoked", None

    if not last_heartbeat_at:
        return "offline", None

    age = max(0, int(round(now - float(last_heartbeat_at))))
    if age <= HEARTBEAT_ONLINE_SECONDS:
        return "online", age
    if age <= HEARTBEAT_DELAYED_SECONDS:
        return "delayed", age
    return "offline", age


def _format_ts_str(ts: Any) -> str:
    try:
        val = float(ts or 0)
        if val <= 0:
            return "-"
        return datetime.fromtimestamp(val).strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, TypeError, OSError):
        return "-"


class MasterDashboardService:
    """主控大屏全网节点与消息流聚合服务。"""

    async def get_overview(
        self,
        *,
        node_id: str | None = None,
        category: str = "all",
        level: str | None = None,
        limit: int = 80,
    ) -> dict[str, Any]:
        """获取主控端大屏全景态势、客户端状态矩阵、24h 趋势与消息详情流。"""
        now_ts = time.time()
        since_24h = now_ts - 86400.0
        safe_limit = max(1, min(150, int(limit or 80)))
        per_table_limit = max(20, min(100, safe_limit))
        clean_node = (node_id or "").strip() or None
        clean_cat = (category or "all").strip().lower()
        clean_level = (level or "").strip().upper() or None

        raw = await MasterRepository.fetch_dashboard_raw_snapshot(
            node_id=clean_node,
            per_table_limit=per_table_limit,
            since_ts=since_24h,
        )

        ent_map = {str(r["node_id"]): r for r in raw["entitlement_counts"]}
        aud_map = {str(r["node_id"]): r for r in raw["audit_counts"]}
        node_name_map = {str(n["node_id"]): str(n.get("node_name") or n["node_id"]) for n in raw["nodes"]}

        # 先构建全部节点最后动态索引（按事件流最新时间填充）
        messages = self._build_unified_messages(raw, node_name_map)
        last_activity_by_node: dict[str, dict[str, Any]] = {}
        for m in messages:
            nid = m["node_id"]
            if nid and nid not in last_activity_by_node:
                last_activity_by_node[nid] = {
                    "title": m["title"],
                    "timestamp": m["timestamp"],
                    "time_str": m["time_str"],
                    "level": m["level"],
                }

        server_ver = str(getattr(settings, "app_version", "1.9.0") or "1.9.0").lstrip("vV")
        nodes_view: list[dict[str, Any]] = []
        state_counts = {"online": 0, "delayed": 0, "offline": 0, "pending": 0, "suspended": 0, "revoked": 0}
        total_active_sessions = 0

        for n in raw["nodes"]:
            nid = str(n["node_id"])
            live_state, hb_age = derive_node_live_state(
                str(n.get("status") or ""),
                n.get("last_heartbeat_at"),
                now_ts=now_ts,
            )
            state_counts[live_state] = state_counts.get(live_state, 0) + 1
            ent_stat = ent_map.get(nid, {})
            aud_stat = aud_map.get(nid, {})
            cli_ver = str(n.get("client_version") or "0.0.0").lstrip("vV")
            active_sess = int(n.get("active_sessions_count") or 0)
            total_active_sessions += active_sess
            fp = str(n.get("device_fingerprint_hash") or "")
            last_act = last_activity_by_node.get(nid)

            nodes_view.append(
                {
                    "node_id": nid,
                    "node_name": str(n.get("node_name") or nid),
                    "org_name": str(n.get("org_name") or ""),
                    "bound_role": str(n.get("bound_role") or "guest"),
                    "bound_scope": _safe_json_loads(n.get("bound_scope_json"), {}),
                    "status": str(n.get("status") or ""),
                    "live_state": live_state,
                    "heartbeat_age_seconds": hb_age,
                    "last_heartbeat_at": n.get("last_heartbeat_at"),
                    "last_heartbeat_str": _format_ts_str(n.get("last_heartbeat_at")),
                    "client_version": cli_ver,
                    "version_outdated": bool(cli_ver and not is_semver_gte(cli_ver, server_ver)),
                    "market_access_status": str(n.get("market_access_status") or "LOCKED"),
                    "policy_version": int(n.get("policy_version") or 1),
                    "can_publish_market": bool(int(n.get("can_publish_market") or 0)),
                    "auto_publish_market": bool(int(n.get("auto_publish_market") or 0)),
                    "active_sessions_count": active_sess,
                    "current_activity_type": str(n.get("current_activity_type") or "idle"),
                    "active_cap_count": int(ent_stat.get("active_cap_cnt") or 0),
                    "pending_cap_count": int(ent_stat.get("pending_cap_cnt") or 0),
                    "audit_24h_count": int(aud_stat.get("total_24h_cnt") or 0),
                    "l3_24h_count": int(aud_stat.get("l3_24h_cnt") or 0),
                    "chain_broken_count": int(aud_stat.get("broken_24h_cnt") or 0),
                    "last_audit_seq": int(n.get("last_audit_seq") or 0),
                    "device_fingerprint_prefix": f"{fp[:16]}..." if len(fp) > 16 else fp,
                    "last_activity": last_act,
                    "created_at": n.get("created_at"),
                }
            )

        filtered_msgs = [
            m for m in messages
            if (clean_cat == "all" or m["category"] == clean_cat)
            and (not clean_level or m["level"] == clean_level)
        ][:safe_limit]

        totals = raw["totals"]
        l3_24h_total = sum(int(r.get("l3_24h_cnt") or 0) for r in raw["audit_counts"])
        audit_24h_total = sum(int(r.get("total_24h_cnt") or 0) for r in raw["audit_counts"])
        trend_24h = self._build_24h_trend(raw["trend_buckets"], now_ts=now_ts)

        return {
            "server_version": server_ver,
            "server_unix_ts": now_ts,
            "summary": {
                "total_nodes": len(nodes_view),
                "online_nodes": state_counts["online"],
                "delayed_nodes": state_counts["delayed"],
                "offline_nodes": state_counts["offline"],
                "pending_nodes": state_counts["pending"],
                "suspended_nodes": state_counts["suspended"] + state_counts["revoked"],
                "active_sessions_total": total_active_sessions,
                "pending_approvals": totals["pending_market_requests"] + totals["pending_entitlements"],
                "pending_market_requests": totals["pending_market_requests"],
                "pending_entitlements": totals["pending_entitlements"],
                "l3_alerts_24h": l3_24h_total,
                "audit_events_24h": audit_24h_total,
                "open_retro_and_feedback": totals["open_retrospectives"] + totals["open_feedbacks"],
                "total_capabilities": totals["total_capabilities"],
                "total_downloads": totals["total_downloads"],
                "total_invocations": totals["total_invocations"],
            },
            "nodes": nodes_view,
            "messages": filtered_msgs,
            "trend_24h": trend_24h,
        }

    async def get_node_detail(self, node_id: str) -> dict[str, Any] | None:
        """获取单个边缘客户端的节点态势、授权能力清单与历史消息。"""
        overview = await self.get_overview(node_id=node_id, limit=100)
        node_item = next((n for n in overview["nodes"] if n["node_id"] == node_id), None)
        if not node_item:
            return None
        entitlements = await MasterRepository.fetch_node_entitlements(node_id, limit=100)
        return {
            "node": node_item,
            "entitlements": entitlements,
            "messages": overview["messages"],
        }

    @staticmethod
    def _build_24h_trend(buckets: list[dict[str, Any]], *, now_ts: float) -> list[dict[str, Any]]:
        bucket_map = {int(b["hour_bucket"]): b for b in buckets}
        cur_hour = int(now_ts // 3600)
        series: list[dict[str, Any]] = []
        for h in range(cur_hour - 23, cur_hour + 1):
            row = bucket_map.get(h, {})
            label = datetime.fromtimestamp(h * 3600).strftime("%H:00")
            series.append(
                {
                    "hour": label,
                    "events": int(row.get("total_cnt") or 0),
                    "l3_alerts": int(row.get("l3_cnt") or 0),
                }
            )
        return series

    @staticmethod
    def _build_unified_messages(
        raw: dict[str, Any],
        node_name_map: dict[str, str],
    ) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []

        # 1. 安全审计与风控消息
        for a in raw["audit_logs"]:
            nid = str(a.get("node_id") or "")
            nname = str(a.get("node_name") or node_name_map.get(nid) or nid)
            lvl = str(a.get("level") or "L1").upper()
            ev = str(a.get("event_type") or "audit_event")
            ts = float(a.get("ingested_at") or a.get("client_created_at") or 0)
            summary_obj = _safe_json_loads(a.get("summary_json"), {})
            rule_hits = _safe_json_loads(a.get("rule_hits_json"), [])
            cap_id = str(a.get("cap_id") or "")
            reason_snippet = ""
            if isinstance(summary_obj, dict):
                reason_snippet = str(
                    summary_obj.get("reason")
                    or summary_obj.get("error")
                    or summary_obj.get("tool")
                    or summary_obj.get("action")
                    or ""
                )[:90]
            summary_txt = f"序列 #{a.get('chain_seq')} · 关联能力 {cap_id or '系统通用'}" + (
                f" · {reason_snippet}" if reason_snippet else ""
            )
            items.append(
                {
                    "id": f"audit:{a.get('log_id')}",
                    "category": "audit",
                    "level": lvl,
                    "timestamp": ts,
                    "time_str": _format_ts_str(ts),
                    "node_id": nid,
                    "node_name": nname,
                    "title": f"[{lvl}] {ev}",
                    "summary": summary_txt,
                    "action_type": None,
                    "action_target_id": None,
                    "actionable": False,
                    "detail": {
                        "log_id": a.get("log_id"),
                        "event_type": ev,
                        "level": lvl,
                        "chain_seq": a.get("chain_seq"),
                        "chain_valid": bool(int(a.get("chain_valid") or 0)),
                        "prev_hash": a.get("prev_hash"),
                        "curr_hash": a.get("curr_hash"),
                        "cap_id": cap_id or None,
                        "cap_version": a.get("cap_version") or None,
                        "rule_hits": rule_hits,
                        "sql_text": a.get("sql_text") or None,
                        "summary": summary_obj,
                        "client_created_at": _format_ts_str(a.get("client_created_at")),
                        "ingested_at": _format_ts_str(ts),
                    },
                }
            )

        # 2A. 第一道门：市场准入申请
        for mr in raw["market_requests"]:
            nid = str(mr.get("node_id") or "")
            nname = str(mr.get("node_name") or node_name_map.get(nid) or nid)
            st = str(mr.get("status") or "PENDING").upper()
            ts = float(mr.get("reviewed_at") or mr.get("created_at") or 0)
            is_pending = st == "PENDING"
            lvl = "WARN" if is_pending else ("INFO" if st == "APPROVED" else "L2")
            items.append(
                {
                    "id": f"market_req:{mr.get('request_id')}",
                    "category": "approval",
                    "level": lvl,
                    "timestamp": ts,
                    "time_str": _format_ts_str(ts),
                    "node_id": nid,
                    "node_name": nname,
                    "title": f"[市场准入·{st}] 第一道门准入申请",
                    "summary": str(mr.get("apply_reason") or "未填写申请理由")[:100],
                    "action_type": "market_request" if is_pending else None,
                    "action_target_id": str(mr.get("request_id") or "") if is_pending else None,
                    "actionable": is_pending,
                    "detail": {
                        "request_id": mr.get("request_id"),
                        "request_type": "MARKET_ACCESS_GATE_1",
                        "status": st,
                        "client_version": mr.get("client_version"),
                        "auto_check_passed": bool(int(mr.get("auto_check_passed") or 0)),
                        "auto_check_report": _safe_json_loads(mr.get("auto_check_report_json"), {}),
                        "apply_reason": mr.get("apply_reason") or "",
                        "reviewed_by": mr.get("reviewed_by") or None,
                        "review_note": mr.get("review_note") or None,
                        "created_at": _format_ts_str(mr.get("created_at")),
                        "reviewed_at": _format_ts_str(mr.get("reviewed_at")),
                    },
                }
            )

        # 2B. 第二道门：单项能力授权申请
        for ent in raw["entitlements"]:
            nid = str(ent.get("node_id") or "")
            nname = str(ent.get("node_name") or node_name_map.get(nid) or nid)
            st = str(ent.get("status") or "PENDING").upper()
            ts = float(ent.get("updated_at") or 0)
            cap_label = str(ent.get("cap_name") or ent.get("cap_id") or "")
            is_pending = st == "PENDING"
            lvl = "WARN" if is_pending else ("INFO" if st == "ACTIVE" else "L2")
            items.append(
                {
                    "id": f"entitlement:{ent.get('id')}",
                    "category": "approval",
                    "level": lvl,
                    "timestamp": ts,
                    "time_str": _format_ts_str(ts),
                    "node_id": nid,
                    "node_name": nname,
                    "title": f"[能力授权·{st}] {cap_label} ({ent.get('granted_version')})",
                    "summary": str(ent.get("apply_reason") or f"能力 {ent.get('cap_id')} 授权状态更新")[:100],
                    "action_type": "entitlement" if is_pending else None,
                    "action_target_id": str(ent.get("id") or "") if is_pending else None,
                    "actionable": is_pending,
                    "detail": {
                        "entitlement_id": ent.get("id"),
                        "request_type": "CAPABILITY_ENTITLEMENT",
                        "cap_id": ent.get("cap_id"),
                        "cap_name": cap_label,
                        "cap_type": ent.get("cap_type"),
                        "granted_version": ent.get("granted_version"),
                        "installed_version": ent.get("installed_version") or None,
                        "pin_version": bool(int(ent.get("pin_version") or 0)),
                        "status": st,
                        "apply_reason": ent.get("apply_reason") or "",
                        "granted_by": ent.get("granted_by") or None,
                        "updated_at": _format_ts_str(ts),
                    },
                }
            )

        # 3A. 客户端显式评价与智能体自动脱敏反馈
        for fb in raw["feedbacks"]:
            nid = str(fb.get("node_id") or "")
            nname = str(fb.get("node_name") or node_name_map.get(nid) or nid)
            ts = float(fb.get("created_at") or 0)
            rating = int(fb.get("rating") or 0)
            lvl = "WARN" if rating < 0 else "INFO"
            cap_label = str(fb.get("cap_name") or fb.get("cap_id") or "")
            items.append(
                {
                    "id": f"feedback:{fb.get('feedback_id')}",
                    "category": "feedback",
                    "level": lvl,
                    "timestamp": ts,
                    "time_str": _format_ts_str(ts),
                    "node_id": nid,
                    "node_name": nname,
                    "title": f"[运行反馈] {cap_label} ({'正向' if rating > 0 else '负向/建议' if rating < 0 else '中性'})",
                    "summary": str(fb.get("comment") or fb.get("context_digest") or "无文字备注")[:100],
                    "action_type": None,
                    "action_target_id": None,
                    "actionable": False,
                    "detail": {
                        "feedback_id": fb.get("feedback_id"),
                        "cap_id": fb.get("cap_id"),
                        "cap_name": cap_label,
                        "cap_version": fb.get("cap_version"),
                        "source_type": fb.get("source_type"),
                        "rating": rating,
                        "category": fb.get("category"),
                        "triage_status": fb.get("triage_status"),
                        "adopted_version": fb.get("adopted_version") or None,
                        "comment": fb.get("comment") or "",
                        "context_digest": fb.get("context_digest") or "",
                        "created_at": _format_ts_str(ts),
                    },
                }
            )

        # 3B. 智能体复盘与聚类优化待办
        for ret in raw["retrospectives"]:
            nid = str(ret.get("node_id") or "")
            nname = str(ret.get("node_name") or node_name_map.get(nid) or nid)
            ts = float(ret.get("created_at") or 0)
            outcome = str(ret.get("outcome") or "")
            lvl = "WARN" if outcome.upper() in ("FAILED", "ERROR", "PARTIAL_SUCCESS") else "INFO"
            cap_label = str(ret.get("cap_name") or ret.get("cap_id") or "通用流程")
            items.append(
                {
                    "id": f"retro:{ret.get('retro_id')}",
                    "category": "feedback",
                    "level": lvl,
                    "timestamp": ts,
                    "time_str": _format_ts_str(ts),
                    "node_id": nid,
                    "node_name": nname,
                    "title": f"[复盘聚类] {cap_label} · {ret.get('intent_category')}",
                    "summary": str(ret.get("improvement_suggestion") or f"执行结果：{outcome}")[:100],
                    "action_type": None,
                    "action_target_id": None,
                    "actionable": False,
                    "detail": {
                        "retro_id": ret.get("retro_id"),
                        "cap_id": ret.get("cap_id"),
                        "cap_name": cap_label,
                        "intent_category": ret.get("intent_category"),
                        "outcome": outcome,
                        "triage_status": ret.get("triage_status"),
                        "cluster_key": ret.get("cluster_key"),
                        "root_cause_tags": _safe_json_loads(ret.get("root_cause_tags_json"), []),
                        "improvement_suggestion": ret.get("improvement_suggestion") or "",
                        "sql_skeleton": ret.get("sql_skeleton") or None,
                        "tool_trace": _safe_json_loads(ret.get("tool_trace_json"), []),
                        "created_at": _format_ts_str(ts),
                    },
                }
            )

        # 4. 能力上架、Test Gate 与版本发布动态
        for ver in raw["cap_versions"]:
            nid = str(ver.get("owner_node_id") or "master")
            nname = str(ver.get("owner_node_name") or node_name_map.get(nid) or ("主控管理员" if nid == "master" else nid))
            ts = float(ver.get("published_at") or ver.get("created_at") or 0)
            st = str(ver.get("status") or "DRAFT").upper()
            cap_label = str(ver.get("cap_name") or ver.get("cap_id") or "")
            items.append(
                {
                    "id": f"cap_ver:{ver.get('version_id')}",
                    "category": "publish",
                    "level": "INFO" if st == "PUBLISHED" else "WARN",
                    "timestamp": ts,
                    "time_str": _format_ts_str(ts),
                    "node_id": nid,
                    "node_name": nname,
                    "title": f"[能力版本·{st}] {cap_label} v{ver.get('version')}",
                    "summary": str(ver.get("change_log") or f"{ver.get('cap_type')} 能力版本更新")[:100],
                    "action_type": None,
                    "action_target_id": None,
                    "actionable": False,
                    "detail": {
                        "version_id": ver.get("version_id"),
                        "cap_id": ver.get("cap_id"),
                        "cap_name": cap_label,
                        "cap_type": ver.get("cap_type"),
                        "domain": ver.get("domain"),
                        "version": ver.get("version"),
                        "status": st,
                        "test_passed": bool(int(ver.get("test_passed") or 0)),
                        "test_report": _safe_json_loads(ver.get("test_report_json"), {}),
                        "artifact_size_bytes": int(ver.get("artifact_size_bytes") or 0),
                        "artifact_sha256": ver.get("artifact_sha256") or "",
                        "change_log": ver.get("change_log") or "",
                        "created_at": _format_ts_str(ver.get("created_at")),
                        "published_at": _format_ts_str(ver.get("published_at")),
                    },
                }
            )

        items.sort(key=lambda x: x["timestamp"], reverse=True)
        return items


master_dashboard_service = MasterDashboardService()

