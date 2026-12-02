"""
客户端 180s 空闲复盘提炼器与三重 PII/SQL 脱敏管道（T-180-19）。
职责：
1. 采集报错重试、R000-R007 警告、点踩/点赞及携带本地 Overlay 成功的会话；
2. 落地 anonymize_sql_skeleton 与三重 PII（手机号/身份证/邮箱/密钥/字面量）擦除；
3. 生成结构化复盘摘要与 cluster_key，安全回传主控 /api/v1/master/edge/retrospectives。
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Any

import httpx

from ...core.proxy_helper import build_master_httpx_kwargs
from .policy_guard import edge_policy_guard, get_stable_device_fingerprint

_SQL_STR_RE = re.compile(r"'[^']*'|\"[^\"]*\"")
_SQL_NUM_RE = re.compile(r"\b\d+(?:\.\d+)?\b")
_MOBILE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_IDCARD_RE = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
_EMAIL_RE = re.compile(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+")
_TOKEN_RE = re.compile(r"(?:sk-|Bearer\s+|ah_act_)[A-Za-z0-9._\-]{8,}", re.IGNORECASE)


def scrub_pii(text: str) -> str:
    """三重 PII 擦除：手机号、身份证号、邮箱与密钥/Token。"""
    s = str(text or "")
    s = _MOBILE_RE.sub("<MOBILE>", s)
    s = _IDCARD_RE.sub("<ID_CARD>", s)
    s = _EMAIL_RE.sub("<EMAIL>", s)
    s = _TOKEN_RE.sub("<SECRET>", s)
    return s


def anonymize_sql_skeleton(sql: str) -> str:
    """擦除 SQL 中全部字面量字符串与数字参数，仅保留结构骨架。"""
    s = scrub_pii(sql or "")
    s = _SQL_STR_RE.sub("?", s)
    s = _SQL_NUM_RE.sub("?", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def contains_plaintext_pii(text: str) -> bool:
    """检测文本中是否仍残留未脱敏的敏感 PII。"""
    s = str(text or "")
    return bool(_MOBILE_RE.search(s) or _IDCARD_RE.search(s) or _EMAIL_RE.search(s) or _TOKEN_RE.search(s))


class EdgeRetroDistiller:
    """边缘端会话复盘提炼与脱敏上报器。"""

    @staticmethod
    def distill_session_retrospective(
        *,
        cap_id: str,
        cap_version: str = "1.0.0",
        outcome: str,
        raw_sql: str = "",
        error_message: str = "",
        warning_codes: list[str] | None = None,
        local_overlay_diff: dict[str, Any] | None = None,
        suggestion: str = "",
    ) -> dict[str, Any]:
        """提炼单次交互复盘报告，确保零明文 PII 与 SQL 字面量泄漏。"""
        skeleton = anonymize_sql_skeleton(raw_sql)
        clean_err = scrub_pii(error_message)
        clean_sugg = scrub_pii(suggestion)

        clean_overlay: dict[str, Any] = {}
        for k, v in (local_overlay_diff or {}).items():
            clean_overlay[scrub_pii(str(k))] = json.loads(scrub_pii(json.dumps(v, ensure_ascii=False)))

        cluster_seed = f"{cap_id}|{outcome}|{skeleton}|{'|'.join(sorted(warning_codes or []))}"
        cluster_key = hashlib.sha256(cluster_seed.encode("utf-8")).hexdigest()[:16]

        return {
            "cap_id": cap_id,
            "cap_version": cap_version,
            "outcome": outcome,
            "cluster_key": cluster_key,
            "sql_skeleton": skeleton,
            "error_summary": clean_err[:500],
            "warning_codes": list(warning_codes or []),
            "local_overlay_diff": clean_overlay,
            "suggestion": clean_sugg[:500],
            "distilled_at": time.time(),
        }

    @staticmethod
    async def submit_retrospective(report: dict[str, Any]) -> bool:
        """签名回传脱敏复盘摘要至主控端。"""
        from ...repository.edge_repository import EdgeRepository

        state = await EdgeRepository.get_edge_state()
        if not state or not state.get("node_id") or not state.get("master_base_url"):
            return False

        path = "/api/v1/master/edge/retrospectives"
        body_bytes = json.dumps({"report": report}, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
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
        async with httpx.AsyncClient(
            **build_master_httpx_kwargs(url, timeout=25.0, connect_timeout=20.0, auth=basic_auth)
        ) as client:
            resp = await client.post(url, headers=headers, content=body_bytes)
            return resp.status_code == 200

    @staticmethod
    async def submit_capability_feedback(
        *,
        cap_id: str,
        cap_version: str = "",
        source_type: str = "user_rating",
        rating: int = 0,
        category: str = "general",
        comment: str = "",
        context_digest: str = "",
    ) -> bool:
        """经三重 PII 擦除后将客户端人工评价或智能体自动反馈签名提交至主控端。"""
        from ...repository.edge_repository import EdgeRepository
        from .policy_guard import parse_master_url_auth

        state = await EdgeRepository.get_edge_state()
        if not state or not state.get("node_id") or not state.get("master_base_url"):
            return False

        payload_obj = {
            "cap_id": str(cap_id).strip(),
            "cap_version": str(cap_version or "").strip(),
            "source_type": source_type,
            "rating": max(-1, min(1, int(rating))),
            "category": str(category or "general").strip()[:64],
            "comment": scrub_pii(comment)[:1000],
            "context_digest": anonymize_sql_skeleton(context_digest)[:1000],
        }
        path = "/api/v1/master/edge/capabilities/feedback"
        body_bytes = json.dumps(payload_obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        fp = get_stable_device_fingerprint()
        headers = edge_policy_guard.build_signed_edge_headers(
            node_id=str(state["node_id"]),
            method="POST",
            path=path,
            body_bytes=body_bytes,
            fingerprint_hash=fp,
        )
        headers["Content-Type"] = "application/json"
        base_url, basic_auth = parse_master_url_auth(str(state["master_base_url"]))
        try:
            async with httpx.AsyncClient(
                **build_master_httpx_kwargs(base_url, timeout=25.0, connect_timeout=20.0, auth=basic_auth)
            ) as client:
                resp = await client.post(f"{base_url}{path}", headers=headers, content=body_bytes)
                return resp.status_code == 200
        except httpx.RequestError:
            return False


edge_retro_distiller = EdgeRetroDistiller()

