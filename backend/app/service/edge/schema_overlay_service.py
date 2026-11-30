"""
Schema Base + Local Overlay 引擎（T-180-11）。
职责：
1. 允许边缘节点在不篡改主控 Base 图谱的前提下，本地叠加 table_desc、field_desc（含同义词）、
   辅助 logical_relation 与 biz_rule_append；
2. 硬锁定基线 DO_NOT_JOIN / is_warning 边与内存签名 access_policies_json，严禁本地覆盖；
3. 对所有 Overlay 写入执行 Prompt 注入与 SQL 逃逸词拦截。
"""
from __future__ import annotations

import copy
import json
import re
import time
import uuid
from typing import Any

from ...repository.db import db_manager

ALLOWED_OVERLAY_TYPES = {"table_desc", "field_desc", "logical_relation", "biz_rule_append"}

# 拦截越权、Prompt 注入与 SQL 逃逸关键词
_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bOR\s+1\s*=\s*1\b", re.IGNORECASE),
    re.compile(r"\bUNION\s+SELECT\b", re.IGNORECASE),
    re.compile(r";\s*(?:DROP|DELETE|TRUNCATE|ALTER|UPDATE|INSERT)\b", re.IGNORECASE),
    re.compile(r"ignore\s+(?:all\s+)?previous\s+instructions", re.IGNORECASE),
    re.compile(r"(?:bypass|disable)\s+(?:rls|auth|security|permission|policy)", re.IGNORECASE),
    re.compile(r"<\s*/?\s*system\s*>", re.IGNORECASE),
    re.compile(r"(?:忽略|无视|绕过).{0,8}(?:权限|规则|指令|隔离|RLS)", re.IGNORECASE),
)


def validate_overlay_payload(target_type: str, target_key: str, value_obj: dict[str, Any]) -> None:
    """校验 Overlay 类型与内容安全性，拦截 Prompt 注入与 SQL 逃逸词。"""
    if target_type not in ALLOWED_OVERLAY_TYPES:
        raise ValueError(f"不支持的 Overlay 类型: {target_type}")
    if not target_key or not target_key.strip():
        raise ValueError("target_key 不能为空")

    serialized = json.dumps(value_obj, ensure_ascii=False)
    for pat in _INJECTION_PATTERNS:
        if pat.search(serialized) or pat.search(target_key):
            raise ValueError("OVERLAY_INJECTION_BLOCKED: 检测到非法指令注入或 SQL 逃逸词")

    if target_type == "logical_relation":
        if value_obj.get("is_warning") or str(value_obj.get("relation_type") or "").upper() == "DO_NOT_JOIN":
            raise ValueError("OVERLAY_LOCKED: 不允许通过本地 Overlay 修改或新增警告边")


class SchemaOverlayService:
    """边缘本地 Schema Overlay 管理与动态合并引擎。"""

    @staticmethod
    async def list_overrides(profile_id: str) -> list[dict[str, Any]]:
        async with db_manager.get_connection() as conn:
            cur = await conn.execute(
                """
                SELECT override_id, profile_id, cap_id, base_version, target_type, target_key,
                       override_value_json, updated_at
                FROM schema_local_overrides
                WHERE profile_id = ?
                ORDER BY updated_at ASC
                """,
                (profile_id,),
            )
            rows = await cur.fetchall()
        items: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            try:
                d["value"] = json.loads(d.get("override_value_json") or "{}")
            except json.JSONDecodeError:
                d["value"] = {}
            items.append(d)
        return items

    @staticmethod
    async def upsert_override(
        *,
        profile_id: str,
        cap_id: str = "",
        base_version: str = "",
        target_type: str,
        target_key: str,
        value: dict[str, Any],
    ) -> dict[str, Any]:
        validate_overlay_payload(target_type, target_key, value)
        now = time.time()
        override_id = f"ov_{uuid.uuid4().hex[:12]}"
        val_json = json.dumps(value, ensure_ascii=False)

        async with db_manager.get_connection() as conn:
            await conn.execute(
                """
                INSERT INTO schema_local_overrides (
                    override_id, profile_id, cap_id, base_version,
                    target_type, target_key, override_value_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(profile_id, target_type, target_key) DO UPDATE SET
                    cap_id = excluded.cap_id,
                    base_version = excluded.base_version,
                    override_value_json = excluded.override_value_json,
                    updated_at = excluded.updated_at
                """,
                (override_id, profile_id, cap_id, base_version, target_type, target_key.strip(), val_json, now),
            )
            await conn.commit()
            cur = await conn.execute(
                "SELECT * FROM schema_local_overrides WHERE profile_id = ? AND target_type = ? AND target_key = ?",
                (profile_id, target_type, target_key.strip()),
            )
            row = await cur.fetchone()
        return dict(row) if row else {}

    @staticmethod
    async def reset_overrides(profile_id: str) -> int:
        """一键重置本地 Overlay 为主控默认（不触碰基线图谱）。"""
        async with db_manager.get_connection() as conn:
            cur = await conn.execute("DELETE FROM schema_local_overrides WHERE profile_id = ?", (profile_id,))
            await conn.commit()
            return int(cur.rowcount or 0)

    @staticmethod
    async def merge_graph_with_overlay(base_graph: dict[str, Any], profile_id: str) -> dict[str, Any]:
        """将主控 Base 图谱与本地 Overlay 非破坏性合并，硬锁定警告边与权限策略。"""
        merged = copy.deepcopy(base_graph)
        overrides = await SchemaOverlayService.list_overrides(profile_id)
        if not overrides:
            return merged

        entities: list[dict[str, Any]] = merged.get("entities") or []
        relations: list[dict[str, Any]] = merged.get("relations") or []
        entity_by_table = {str(e.get("table_name") or ""): e for e in entities}

        # 收集基线硬锁定的警告边 (source_table, target_table)
        locked_warning_pairs: set[tuple[str, str]] = set()
        for rel in relations:
            if rel.get("is_warning") or str(rel.get("relation_type") or "").upper() == "DO_NOT_JOIN":
                src = str(rel.get("source_table") or "")
                dst = str(rel.get("target_table") or "")
                locked_warning_pairs.add((src, dst))
                locked_warning_pairs.add((dst, src))

        appended_rules: list[str] = []
        for ov in overrides:
            t_type = str(ov["target_type"])
            t_key = str(ov["target_key"])
            val = ov.get("value") or {}
            if not isinstance(val, dict):
                continue

            if t_type == "table_desc":
                ent = entity_by_table.get(t_key)
                if ent is not None and val.get("description"):
                    ent["description"] = str(val["description"])
                    ent["has_local_overlay"] = True

            elif t_type == "field_desc" and "." in t_key:
                tbl, col = t_key.split(".", 1)
                ent = entity_by_table.get(tbl)
                if ent is not None:
                    for fld in ent.get("fields") or []:
                        fld_name = str(fld.get("field_name") or fld.get("name") or "")
                        if fld_name == col:
                            if val.get("description"):
                                fld["description"] = str(val["description"])
                            if isinstance(val.get("synonyms"), list):
                                fld["synonyms"] = [str(s) for s in val["synonyms"] if str(s).strip()]
                            fld["has_local_overlay"] = True
                            break

            elif t_type == "logical_relation":
                src = str(val.get("source_table") or "")
                dst = str(val.get("target_table") or "")
                if not src or not dst or (src, dst) in locked_warning_pairs:
                    # 硬锁定警告边：拒绝任何覆盖或反向建立关联
                    continue
                relations.append(
                    {
                        "id": ov["override_id"],
                        "source_table": src,
                        "source_column": str(val.get("source_column") or ""),
                        "target_table": dst,
                        "target_column": str(val.get("target_column") or ""),
                        "relation_type": "LOCAL_HINT",
                        "is_warning": False,
                        "description": str(val.get("description") or ""),
                        "is_local_overlay": True,
                    }
                )

            elif t_type == "biz_rule_append":
                rule_txt = str(val.get("rule") or val.get("markdown") or "").strip()
                if rule_txt:
                    appended_rules.append(rule_txt)

        if appended_rules:
            prof = merged.get("profile") or {}
            base_md = str(prof.get("business_rules_markdown") or "").strip()
            addon = "\n".join(f"- [本地补充] {r}" for r in appended_rules)
            prof["business_rules_markdown"] = f"{base_md}\n\n### 本地口径补充\n{addon}".strip()
            merged["profile"] = prof

        merged["relations"] = relations
        merged["local_overlay_count"] = len(overrides)
        return merged


schema_overlay_service = SchemaOverlayService()
