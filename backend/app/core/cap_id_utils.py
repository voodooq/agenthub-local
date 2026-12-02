"""能力标识 (cap_id) 规范化与安全校验工具。

主控端二进制仓库与路由要求 cap_id 仅包含 ASCII 字母、数字、点、下划线和连字符，
且长度不超过 64、禁止出现 '..' 或路径分隔符。
Python 内置 str.isalnum() 会将中文等 Unicode 字符判定为 True，不能用于生成路径安全标识。
"""
from __future__ import annotations

import hashlib
import re

SAFE_CAP_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
MAX_CAP_ID_LENGTH = 64


def validate_cap_id(raw_cap_id: str) -> str:
    """校验显式传入的 cap_id 是否严格满足主控存储与路径安全规范。

    Args:
        raw_cap_id: 待校验的能力唯一标识。

    Returns:
        str: 去除首尾空白后的合法 cap_id。

    Raises:
        ValueError: 当 cap_id 为空、超长、包含 '..'、斜杠或非 ASCII 字符时抛出。
    """
    val = (raw_cap_id or "").strip()
    if (
        not val
        or len(val) > MAX_CAP_ID_LENGTH
        or ".." in val
        or "/" in val
        or "\\" in val
        or not SAFE_CAP_ID_RE.match(val)
    ):
        raise ValueError(
            f"能力 ID「{val or '(空)'}」格式无效：仅支持英文字母、数字、点(.)、下划线(_)和连字符(-)，"
            f"不可包含中文、空格或 '..'，且长度不超过 {MAX_CAP_ID_LENGTH} 个字符。"
        )
    return val


def _extract_ascii_slug(raw: str) -> str:
    """仅保留 ASCII 字母数字、下划线和连字符并归一化，屏蔽汉字等 Unicode 字符。"""
    lowered = (raw or "").strip().lower()
    replaced = re.sub(r"[^a-z0-9_-]+", "_", lowered)
    collapsed = re.sub(r"_+", "_", replaced)
    return collapsed.strip("._-")


def resolve_cap_id(
    cap_type: str,
    explicit_cap_id: str | None = None,
    *,
    name: str = "",
    local_id: str = "",
) -> str:
    """解析或生成满足主控安全正则且跨版本稳定的纯 ASCII cap_id。

    Args:
        cap_type: 能力类型（如 kb / expert / skill / wiki / schema / mcp / runbook）。
        explicit_cap_id: 用户显式指定的 cap_id；非空时按严格规则校验后原样返回。
        name: 资产展示名称（可能包含中文）。
        local_id: 本地资产主键 ID（如知识库 kb_id、技能目录名等）。

    Returns:
        str: 严格匹配 ^[A-Za-z0-9._-]+$ 且长度 <= 64 的确定性 cap_id。
    """
    cleaned_explicit = (explicit_cap_id or "").strip()
    if cleaned_explicit:
        return validate_cap_id(cleaned_explicit)

    clean_type = _extract_ascii_slug(cap_type) or "cap"
    clean_name = (name or "").strip()
    clean_local = (local_id or "").strip()

    # 1. 纯 ASCII 命名（无非 ASCII 字母数字丢失语义）：保留可读 slug（如 kb_fencing_rules）
    ascii_name = _extract_ascii_slug(clean_name)
    has_non_ascii_word = any(ord(ch) > 127 and ch.isalnum() for ch in clean_name)
    if ascii_name and not has_non_ascii_word:
        max_body = MAX_CAP_ID_LENGTH - len(clean_type) - 1
        candidate = f"{clean_type}_{ascii_name[:max_body]}".strip("._-")
        if SAFE_CAP_ID_RE.match(candidate) and ".." not in candidate:
            return candidate

    # 2. 若 local_id 本身是不带非 ASCII 丢失的有意义标识（如 kb_3a7f9c12），优先复用避免重复前缀与随机漂移
    local_no_prefix = clean_local
    if clean_local.lower().startswith(f"{clean_type}_"):
        local_no_prefix = clean_local[len(clean_type) + 1 :]
    local_is_pure_safe = (
        bool(local_no_prefix)
        and ".." not in local_no_prefix
        and bool(SAFE_CAP_ID_RE.match(local_no_prefix))
        and len(re.sub(r"[^A-Za-z0-9]", "", local_no_prefix)) >= 4
    )
    if local_is_pure_safe:
        max_body = MAX_CAP_ID_LENGTH - len(clean_type) - 1
        body = local_no_prefix.strip("._-")[:max_body]
        if body:
            candidate = f"{clean_type}_{body}".strip("._-")
            if SAFE_CAP_ID_RE.match(candidate) and ".." not in candidate:
                return candidate

    # 3. 含中文名称（如“马术知识库”）且无纯 ASCII 主键时：使用“可读 ASCII 片段(如有) + 稳定 SHA-1 短哈希”
    seed = f"{clean_type}:{clean_local or clean_name}:{clean_name}"
    short_hash = hashlib.sha1(seed.encode("utf-8")).hexdigest()[:10]
    if ascii_name:
        max_ascii = max(8, MAX_CAP_ID_LENGTH - len(clean_type) - len(short_hash) - 2)
        candidate = f"{clean_type}_{ascii_name[:max_ascii].strip('_-')}_{short_hash}"
    else:
        candidate = f"{clean_type}_{short_hash}"

    candidate = re.sub(r"\.{2,}", ".", candidate)[:MAX_CAP_ID_LENGTH].strip("._-")
    return validate_cap_id(candidate)

