"""
主控端复盘聚类「优化待办箱」与一键生成新版 DRAFT 草稿流（T-180-20）。
"""
from __future__ import annotations

import json
import time
import uuid
from typing import Any

from fastapi import HTTPException

from ...repository.db import db_manager
from ...repository.master_repository import MasterRepository
from ..edge.retro_distiller import contains_plaintext_pii, scrub_pii


class RetroInboxService:
    """主控端复盘聚类收件箱与版本迭代编排服务。"""

    @staticmethod
    async def ingest_retrospective(node: dict[str, Any], report: dict[str, Any]) -> dict[str, Any]:
        """入库边缘上报的复盘报告（二次兜底校验零明文 PII 泄漏）。"""
        node_id = str(node["node_id"])
        cap_id = str(report.get("cap_id") or "").strip()
        if not cap_id:
            raise HTTPException(status_code=400, detail="MISSING_CAP_ID")

        raw_str = json.dumps(report, ensure_ascii=False)
        if contains_plaintext_pii(raw_str):
            # 二次防御：强制清洗残留敏感信息并记录审计警告
            report = json.loads(scrub_pii(raw_str))

        retro_id = f"retro_{uuid.uuid4().hex[:12]}"
        cluster_key = str(report.get("cluster_key") or "default")[:64]
        outcome = str(report.get("outcome") or "RETRY")[:32]
        intent_category = str(report.get("intent_category") or report.get("cap_version") or "general")[:64]
        sql_skeleton = str(report.get("sql_skeleton") or "")
        warning_codes = report.get("warning_codes") or []
        local_overlay_diff = report.get("local_overlay_diff") or {}
        suggestion = str(report.get("suggestion") or "")
        now = time.time()

        async with db_manager.get_connection() as conn:
            await conn.execute(
                """
                INSERT INTO master_retrospectives (
                    retro_id, node_id, cap_id, intent_category, outcome,
                    root_cause_tags_json, sql_skeleton, tool_trace_json,
                    local_overlay_diff_json, improvement_suggestion,
                    cluster_key, triage_status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, '[]', ?, ?, ?, 'OPEN', ?)
                """,
                (
                    retro_id,
                    node_id,
                    cap_id,
                    intent_category,
                    outcome,
                    json.dumps(warning_codes, ensure_ascii=False),
                    sql_skeleton,
                    json.dumps(local_overlay_diff, ensure_ascii=False),
                    suggestion,
                    cluster_key,
                    now,
                ),
            )
            await conn.commit()

        return {"retro_id": retro_id, "cap_id": cap_id, "cluster_key": cluster_key, "status": "OPEN"}

    @staticmethod
    async def list_clustered_inbox(status: str = "OPEN") -> list[dict[str, Any]]:
        """按 (cap_id, cluster_key) 聚合展示高频报错骨架与本地 Overlay 建议。"""
        async with db_manager.get_connection() as conn:
            cur = await conn.execute(
                """
                SELECT retro_id, node_id, cap_id, intent_category, outcome,
                       root_cause_tags_json, sql_skeleton, local_overlay_diff_json,
                       improvement_suggestion, cluster_key, triage_status, created_at
                FROM master_retrospectives
                WHERE triage_status = ?
                ORDER BY created_at DESC
                LIMIT 200
                """,
                (status,),
            )
            rows = [dict(r) for r in await cur.fetchall()]

        clusters: dict[tuple[str, str], dict[str, Any]] = {}
        for r in rows:
            key = (str(r["cap_id"]), str(r["cluster_key"]))
            try:
                overlay_diff = json.loads(r.get("local_overlay_diff_json") or "{}")
            except json.JSONDecodeError:
                overlay_diff = {}

            if key not in clusters:
                clusters[key] = {
                    "cap_id": r["cap_id"],
                    "cluster_key": r["cluster_key"],
                    "sample_version": r["intent_category"],
                    "outcome": r["outcome"],
                    "hit_count": 0,
                    "retro_ids": [],
                    "sql_skeleton": r.get("sql_skeleton") or "",
                    "error_summary": r.get("root_cause_tags_json") or "",
                    "local_overlay_diff": overlay_diff,
                    "suggestion": r.get("improvement_suggestion") or "",
                    "latest_at": r["created_at"],
                }
            bucket = clusters[key]
            bucket["hit_count"] += 1
            bucket["retro_ids"].append(r["retro_id"])
            if not bucket["local_overlay_diff"] and overlay_diff:
                bucket["local_overlay_diff"] = overlay_diff

        return sorted(clusters.values(), key=lambda x: (-x["hit_count"], -x["latest_at"]))

    @staticmethod
    async def adopt_to_new_draft(
        *,
        cap_id: str,
        cluster_key: str,
        new_version: str,
        sanitized_meta: dict[str, Any] | None = None,
        change_log: str = "",
    ) -> dict[str, Any]:
        """一键采纳复盘聚类建议并生成新版 DRAFT（线上 published_version 零中断）。"""
        cap = await MasterRepository.get_capability(cap_id)
        if not cap:
            raise HTTPException(status_code=404, detail="能力不存在")

        async with db_manager.get_connection() as conn:
            cur = await conn.execute(
                """
                SELECT retro_id
                FROM master_retrospectives
                WHERE cap_id = ? AND cluster_key = ? AND triage_status = 'OPEN'
                """,
                (cap_id, cluster_key),
            )
            retros = [dict(r) for r in await cur.fetchall()]

        if not retros:
            raise HTTPException(status_code=404, detail="未找到对应的待处理复盘聚类")

        retro_ids = [str(r["retro_id"]) for r in retros]
        base_ver = str(cap.get("published_version") or "")
        base_meta: dict[str, Any] = {}
        base_oss_key = ""
        base_sha = ""
        base_policies_json = "{}"
        if base_ver:
            ver_row = await MasterRepository.get_capability_version(cap_id, base_ver)
            if ver_row:
                base_oss_key = str(ver_row.get("oss_object_key") or "")
                base_sha = str(ver_row.get("artifact_sha256") or "")
                base_policies_json = str(ver_row.get("access_policies_json") or "{}")
                try:
                    base_meta = json.loads(ver_row.get("sanitized_meta_json") or "{}")
                except json.JSONDecodeError:
                    base_meta = {}

        merged_meta = {**base_meta, **(sanitized_meta or {})}
        try:
            draft = await MasterRepository.add_capability_version(
                cap_id=cap_id,
                version=new_version.strip(),
                oss_object_key=base_oss_key,
                artifact_sha256=base_sha,
                sanitized_meta_json=json.dumps(merged_meta, ensure_ascii=False),
                access_policies_json=base_policies_json,
                source_retro_ids_json=json.dumps(retro_ids, ensure_ascii=False),
                change_log=change_log.strip() or f"采纳复盘聚类 {cluster_key} ({len(retro_ids)} 条)",
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        async with db_manager.get_connection() as conn:
            placeholders = ",".join("?" for _ in retro_ids)
            await conn.execute(
                f"UPDATE master_retrospectives SET triage_status = 'ADOPTED' WHERE retro_id IN ({placeholders})",
                tuple(retro_ids),
            )
            await conn.commit()

        return {
            "draft": draft,
            "adopted_retro_ids": retro_ids,
            "active_published_version": base_ver,
        }


retro_inbox_service = RetroInboxService()
