"""
开发端本地能力资产发现、标准化脱敏打包与静态 Secret/PII 扫描服务（EdgeAssetPackager）。
职责：
1. 发现本机非托管可发布能力（expert / skill / kb / wiki / schema / mcp），识别专家关联依赖；
2. 对各类资产执行敏感信息剥离与压缩打包（.ahskill / .ahkb / .ahwiki）；
3. 实施发布前正则静态扫描（Secret/PII Lint）：高危密钥/私钥/含密连接串硬拦截，内网地址/邮箱标红确认。
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import zipfile
from pathlib import Path
from typing import Any

from ...core.config import settings
from ...core.logging_config import logger
from ...repository.db import db_manager

# 静态扫描规则定义：(rule_id, severity, label, regex)
# BLOCK 为硬拦截（绝不允许打包），WARN 为标红警告需确认或一键脱敏
_LINT_RULES: tuple[tuple[str, str, str, re.Pattern[str]], ...] = (
    (
        "SECRET_API_KEY",
        "BLOCK",
        "疑似明文 API 密钥/Token",
        re.compile(r"(?:sk-[A-Za-z0-9_-]{12,}|AIza[0-9A-Za-z_-]{20,}|AQ\.[0-9A-Za-z._-]{20,}|ghp_[0-9A-Za-z]{20,}|ah_act_[0-9A-Za-z_-]{10,})"),
    ),
    (
        "SECRET_PRIVATE_KEY",
        "BLOCK",
        "明文私钥 PEM 片段",
        re.compile(r"-----BEGIN\s+(?:RSA\s+|EC\s+|OPENSSH\s+)?PRIVATE\s+KEY-----"),
    ),
    (
        "SECRET_DB_URI",
        "BLOCK",
        "带明文密码的数据库连接 URI",
        re.compile(r"(?:postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?|redis|amqp)://[^:\s/]+:[^@\s/]+@[^\s]+", re.IGNORECASE),
    ),
    (
        "SECRET_BEARER_TOKEN",
        "BLOCK",
        "明文 Bearer 授权凭据",
        re.compile(r"Bearer\s+[A-Za-z0-9._\-]{16,}", re.IGNORECASE),
    ),
    (
        "WARN_INTERNAL_IP",
        "WARN",
        "内网私有 IP 或本机回环地址",
        re.compile(
            r"(?:\b10\.\d{1,3}\.\d{1,3}\.\d{1,3}\b"
            r"|\b192\.168\.\d{1,3}\.\d{1,3}\b"
            r"|\b172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}\b"
            r"|\b127\.0\.0\.1\b|localhost:\d{2,5})"
        ),
    ),
    (
        "WARN_PII_MOBILE",
        "WARN",
        "明文手机号码",
        re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
    ),
    (
        "WARN_PII_IDCARD",
        "WARN",
        "明文身份证号",
        re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"),
    ),
    (
        "WARN_PII_EMAIL",
        "WARN",
        "明文电子邮箱地址",
        re.compile(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+"),
    ),
)

_SKILL_SKIP_PARTS: frozenset[str] = frozenset({".git", "__pycache__", "node_modules", ".pytest_cache", ".venv"})
_SKILL_SKIP_FILES: frozenset[str] = frozenset({".env", ".env.local", ".DS_Store"})
_TEXT_EXTENSIONS: frozenset[str] = frozenset({".md", ".txt", ".py", ".ts", ".js", ".json", ".yaml", ".yml", ".sql"})
_SENSITIVE_ENV_KEYS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "AUTH")

# 系统默认预置内置技能与 MCP 兜底黑名单（无需作为个人资产上传至主控能力市场）
_BUILTIN_DEFAULT_SKILL_NAMES: frozenset[str] = frozenset(
    {
        "brand-visual-design",
        "code-architecture-review",
        "deep-research",
        "diagnosing-bugs",
        "excel-data-suite",
        "extension-creator",
        "generative-ui",
        "interactive-slides",
        "knowledge-base-master",
        "mail-assistant",
        "office-ppt",
        "regulation-biz-reconciliation",
        "spec-architect",
        "tdd",
        "ui-ux-design-pro",
        "windows-system-operator",
    }
)
_BUILTIN_DEFAULT_MCP_NAMES: frozenset[str] = frozenset(
    {
        "playwright-cdp",
        "filesystem-example",
        "fencing-gantt-mcp",
        "nvidia-app",
    }
)


def _get_builtin_skill_names() -> set[str]:
    """收集全部系统默认预置技能 ID（结合 Bundle 内置目录与静态兜底集合）。"""
    names: set[str] = set(_BUILTIN_DEFAULT_SKILL_NAMES)
    try:
        from ...core.runtime_paths import get_bundle_root
        from ...extensions.skill_loader import DEPRECATED_OLD_SKILL_IDS, SkillLoader

        names.update(SkillLoader.BUILTIN_IDS)
        names.update(DEPRECATED_OLD_SKILL_IDS)
        bundle_skills = get_bundle_root() / "skills"
        if bundle_skills.is_dir():
            for child in bundle_skills.iterdir():
                if child.is_dir():
                    names.add(child.name)
    except Exception:
        pass
    return names


def _is_builtin_skill(skill_name: str, *, skill_record: dict[str, Any] | None = None) -> bool:
    """判断技能是否为系统默认自带或主控托管技能（仅工作区重写 is_override 时允许例外）。"""
    clean_name = (skill_name or "").strip()
    if not clean_name:
        return True
    if skill_record:
        if skill_record.get("managed_by_master") or ".managed_skills" in str(skill_record.get("file_path") or ""):
            return True
        if skill_record.get("is_builtin") and not skill_record.get("is_override"):
            return True
        if clean_name in _get_builtin_skill_names() and not skill_record.get("is_override"):
            return True
        return False
    return clean_name in _get_builtin_skill_names()


def _get_builtin_mcp_names() -> set[str]:
    """收集系统默认预置/示例 MCP 服务名称（结合 Bundle 默认模板与静态兜底集合）。"""
    names: set[str] = set(_BUILTIN_DEFAULT_MCP_NAMES)
    try:
        from ...core.runtime_paths import get_bundle_root
        from ...extensions.mcp_manager import extract_mcp_servers_map

        tpl_path = get_bundle_root() / "mcp_servers.json"
        if tpl_path.is_file():
            raw = json.loads(tpl_path.read_text(encoding="utf-8"))
            names.update(extract_mcp_servers_map(raw).keys())
    except Exception:
        pass
    return names


def _is_builtin_mcp(srv_name: str, srv_cfg: dict[str, Any] | None = None) -> bool:
    """判断 MCP 服务是否为系统默认预置示例或主控下发托管服务。"""
    clean_name = (srv_name or "").strip()
    if not clean_name:
        return True
    if isinstance(srv_cfg, dict):
        if any(srv_cfg.get(flag) for flag in ("managed_by_master", "is_builtin", "builtin", "is_system")):
            return True
    return clean_name in _get_builtin_mcp_names()


def _mask_finding_sample(raw: str) -> str:
    s = raw.strip()
    if len(s) <= 8:
        return "***"
    return f"{s[:4]}***{s[-4:]}"


def scan_sensitive_content(text_map: dict[str, str]) -> dict[str, Any]:
    """对待发布文本集合执行正则静态扫描（Secret/PII Lint），绝不回传完整敏感明文。"""
    findings: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    block_count = 0
    warn_count = 0

    for field, content in (text_map or {}).items():
        txt = content or ""
        if not txt:
            continue
        for rule_id, severity, label, pattern in _LINT_RULES:
            for match in pattern.finditer(txt):
                sample = _mask_finding_sample(match.group(0))
                dedup_key = (field, rule_id, sample)
                if dedup_key in seen:
                    continue
                seen.add(dedup_key)
                if severity == "BLOCK":
                    block_count += 1
                else:
                    warn_count += 1
                findings.append(
                    {
                        "field": field,
                        "rule_id": rule_id,
                        "severity": severity,
                        "label": label,
                        "masked_sample": sample,
                    }
                )
                if len(findings) >= 50:
                    break

    return {
        "passed_hard_gate": block_count == 0,
        "block_count": block_count,
        "warn_count": warn_count,
        "findings": findings,
    }


def sanitize_text_for_publish(text: str) -> str:
    """将待发布文本中的敏感密钥、内网 IP 与 PII 替换为安全占位符。"""
    s = text or ""
    replacements = {
        "SECRET_API_KEY": "<REDACTED_KEY>",
        "SECRET_PRIVATE_KEY": "<REDACTED_PRIVATE_KEY>",
        "SECRET_DB_URI": "<REDACTED_DB_URI>",
        "SECRET_BEARER_TOKEN": "Bearer <REDACTED_TOKEN>",
        "WARN_INTERNAL_IP": "<INTERNAL_HOST>",
        "WARN_PII_MOBILE": "<MOBILE>",
        "WARN_PII_IDCARD": "<ID_CARD>",
        "WARN_PII_EMAIL": "<EMAIL>",
    }
    for rule_id, _, _, pattern in _LINT_RULES:
        s = pattern.sub(replacements[rule_id], s)
    return s


def _get_staging_dir() -> Path:
    staging = Path(settings.db_path).parent / "edge_publish_staging"
    staging.mkdir(parents=True, exist_ok=True)
    return staging


def _sha256_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest().lower()


def sanitize_relative_write_dirs(raw_dirs: list[Any] | None) -> list[str]:
    """仅保留相对工作区子目录，过滤任何盘符/绝对路径与 '..' 目录穿越路径。"""
    if not raw_dirs:
        return []
    safe_dirs: list[str] = []
    seen: set[str] = set()
    for raw in raw_dirs:
        item = str(raw or "").strip().replace("\\", "/")
        if not item:
            continue
        # 拒绝绝对路径、Windows 盘符 (C:/...)、UNC (//...)、波浪号 (~) 与含 .. 穿越段
        if item.startswith(("/", "~")) or re.match(r"^[A-Za-z]:", item):
            continue
        parts = [p for p in item.split("/") if p and p != "."]
        if not parts or any(p == ".." for p in parts):
            continue
        normalized = "/".join(parts)
        if normalized not in seen:
            seen.add(normalized)
            safe_dirs.append(normalized)
    return safe_dirs


def is_remote_http_mcp_config(cfg: dict[str, Any] | None) -> bool:
    """判定 MCP 配置是否为可安全随专家下发的远程 HTTP/SSE 服务（严禁本地 STDIO 命令）。"""
    if not isinstance(cfg, dict):
        return False
    url = str(cfg.get("url") or "").strip()
    command = str(cfg.get("command") or "").strip()
    transport = str(cfg.get("transport") or "").strip().lower()
    if command or transport == "stdio":
        return False
    return url.startswith(("http://", "https://"))


class EdgeAssetPackager:
    """开发端本地功能资产盘点、依赖解析、安全打包与脱敏扫描器。"""

    @staticmethod
    async def list_local_publishable_assets() -> list[dict[str, Any]]:
        """列出本机非托管的可发布资产，自动识别专家关联的技能/知识库/Schema 依赖。"""
        assets: list[dict[str, Any]] = []

        # 先索引可发布的自定义技能（提前排除内置与托管技能，避免作为专家默认联动依赖被一并上传）
        publishable_skills_by_name: dict[str, dict[str, Any]] = {}
        try:
            from ...skills.skill_service import SkillService

            svc = SkillService()
            for sk in svc.list_all_skills(include_content=False):
                sk_name = str(sk.get("name") or "").strip()
                if not sk_name or _is_builtin_skill(sk_name, skill_record=sk):
                    continue
                publishable_skills_by_name[sk_name] = sk
        except Exception as exc:
            logger.debug(f"[AssetPackager] 扫描技能列表跳过: {exc}")

        # 预索引可发布的远程 HTTP/SSE MCP 服务（严禁将本地 STDIO 命令服务随专家静默捆绑下发）
        publishable_http_mcp_by_name: dict[str, dict[str, Any]] = {}
        try:
            from ...extensions.mcp_manager import extract_mcp_servers_map, mcp_manager

            cfg = mcp_manager.load_config()
            for srv_name, srv_cfg in extract_mcp_servers_map(cfg).items():
                if mcp_manager.is_managed_server(srv_name) or _is_builtin_mcp(srv_name, srv_cfg):
                    continue
                if is_remote_http_mcp_config(srv_cfg):
                    publishable_http_mcp_by_name[srv_name] = srv_cfg
        except Exception as exc:
            logger.debug(f"[AssetPackager] 预索引远程 MCP 跳过: {exc}")

        from ...repository.agent_repository import AgentProfileRepository

        await AgentProfileRepository.ensure_initialized()
        async with db_manager.get_connection() as conn:
            from ...repository.edge_repository import EdgeRepository

            await EdgeRepository.ensure_tables(conn)
            # 1. 数字专家（过滤掉主控下发的只读托管专家及系统默认内置 official 专家）
            cur = await conn.execute(
                "SELECT id, name, description, ownership, skill_ids_json, allowed_tools_json, "
                "bound_wiki_spaces_json, COALESCE(allow_biz_sql, 0) AS allow_biz_sql, "
                "COALESCE(managed_by_master, 0) AS managed "
                "FROM agent_profiles "
                "WHERE COALESCE(managed_by_master, 0) = 0 AND COALESCE(ownership, 'custom') != 'official' "
                "ORDER BY updated_at DESC"
            )
            experts = [dict(r) for r in await cur.fetchall()]
            for exp in experts:
                exp_id = str(exp["id"])
                deps: list[dict[str, Any]] = []
                expert_has_secret = False
                try:
                    skill_ids = json.loads(exp.get("skill_ids_json") or "[]")
                except json.JSONDecodeError:
                    skill_ids = []
                for sid in skill_ids:
                    clean_sid = str(sid).strip()
                    if not clean_sid:
                        continue
                    sk_info = publishable_skills_by_name.get(clean_sid)
                    if _is_builtin_skill(clean_sid, skill_record=sk_info):
                        continue
                    deps.append({"cap_type": "skill", "local_id": clean_sid, "name": clean_sid, "has_secret": False})

                kb_cur = await conn.execute(
                    """
                    SELECT DISTINCT k.kb_id, k.name
                    FROM knowledge_bases k
                    WHERE k.kb_id IN (
                        SELECT kb_id FROM expert_kb_bindings WHERE expert_id = ?
                        UNION
                        SELECT kb_id FROM expert_knowledge_bases WHERE expert_id = ?
                    ) AND COALESCE(k.managed_by_master, 0) = 0
                    """,
                    (exp_id, exp_id),
                )
                for kb_row in await kb_cur.fetchall():
                    deps.append(
                        {"cap_type": "kb", "local_id": str(kb_row["kb_id"]), "name": str(kb_row["name"]), "has_secret": False}
                    )

                sch_cur = await conn.execute(
                    """
                    SELECT p.id, p.name, p.target_db, p.ontology_base_url, p.ontology_api_key
                    FROM agent_schema_bindings b
                    JOIN schema_profiles p ON b.profile_id = p.id
                    WHERE b.agent_id = ? AND COALESCE(p.managed_by_master, 0) = 0
                    """,
                    (exp_id,),
                )
                for s_row in await sch_cur.fetchall():
                    sch_has_sec = bool(
                        str(s_row["ontology_base_url"] or "").strip()
                        or str(s_row["ontology_api_key"] or "").strip()
                    )
                    if sch_has_sec:
                        expert_has_secret = True
                    deps.append(
                        {
                            "cap_type": "schema",
                            "local_id": str(s_row["id"]),
                            "name": str(s_row["name"]),
                            "domain": str(s_row["target_db"] or "general"),
                            "has_secret": sch_has_sec,
                        }
                    )

                # 扫描专家绑定的非托管 Wiki 空间
                try:
                    raw_wiki_ids = json.loads(exp.get("bound_wiki_spaces_json") or "[]")
                except json.JSONDecodeError:
                    raw_wiki_ids = []
                if isinstance(raw_wiki_ids, list):
                    for ws_id in raw_wiki_ids:
                        clean_ws = str(ws_id).strip()
                        if not clean_ws:
                            continue
                        ws_row = await (
                            await conn.execute(
                                "SELECT wiki_space_id, name FROM wiki_spaces "
                                "WHERE wiki_space_id = ? AND COALESCE(managed_by_master, 0) = 0 LIMIT 1",
                                (clean_ws,),
                            )
                        ).fetchone()
                        if ws_row:
                            deps.append(
                                {
                                    "cap_type": "wiki",
                                    "local_id": str(ws_row["wiki_space_id"]),
                                    "name": str(ws_row["name"]),
                                    "has_secret": False,
                                }
                            )

                # 从 allowed_tools 中识别绑定的远程 HTTP/SSE MCP 服务（严格跳过 STDIO 本地命令）
                try:
                    exp_tools = json.loads(exp.get("allowed_tools_json") or "[]")
                except json.JSONDecodeError:
                    exp_tools = []
                seen_mcp_names: set[str] = set()
                if isinstance(exp_tools, list):
                    for tname in exp_tools:
                        tstr = str(tname or "").strip()
                        if not tstr.startswith("mcp__") or tstr.count("__") < 2:
                            continue
                        srv_name = tstr.split("__", 2)[1].strip()
                        if not srv_name or srv_name in seen_mcp_names:
                            continue
                        srv_cfg = publishable_http_mcp_by_name.get(srv_name)
                        if not srv_cfg:
                            continue
                        seen_mcp_names.add(srv_name)
                        mcp_has_sec = bool(srv_cfg.get("headers") or srv_cfg.get("env"))
                        if mcp_has_sec:
                            expert_has_secret = True
                        deps.append(
                            {
                                "cap_type": "mcp",
                                "local_id": srv_name,
                                "name": srv_name,
                                "has_secret": mcp_has_sec,
                            }
                        )

                assets.append(
                    {
                        "cap_type": "expert",
                        "local_id": exp_id,
                        "name": str(exp["name"]),
                        "domain": "general",
                        "description": str(exp.get("description") or ""),
                        "ownership": str(exp.get("ownership") or "custom"),
                        "allow_biz_sql": int(exp.get("allow_biz_sql") or 0),
                        "has_secret": expert_has_secret,
                        "dependencies": deps,
                    }
                )

            # 2. 知识库
            kb_rows = await (
                await conn.execute(
                    "SELECT kb_id, name, description, domain_type, active_version, chunk_count "
                    "FROM knowledge_bases WHERE COALESCE(managed_by_master, 0) = 0 ORDER BY updated_at DESC"
                )
            ).fetchall()
            for r in kb_rows:
                assets.append(
                    {
                        "cap_type": "kb",
                        "local_id": str(r["kb_id"]),
                        "name": str(r["name"]),
                        "domain": str(r["domain_type"] or "general"),
                        "description": str(r["description"] or f"切片数 {int(r['chunk_count'] or 0)}"),
                        "current_version": str(r["active_version"] or "1.0.0").lstrip("vV"),
                        "has_secret": False,
                        "dependencies": [],
                    }
                )

            # 3. LLM Wiki 空间
            wiki_rows = await (
                await conn.execute(
                    "SELECT wiki_space_id, name, description FROM wiki_spaces "
                    "WHERE COALESCE(managed_by_master, 0) = 0 ORDER BY updated_at DESC"
                )
            ).fetchall()
            for r in wiki_rows:
                assets.append(
                    {
                        "cap_type": "wiki",
                        "local_id": str(r["wiki_space_id"]),
                        "name": str(r["name"]),
                        "domain": "general",
                        "description": str(r["description"] or ""),
                        "has_secret": False,
                        "dependencies": [],
                    }
                )

            # 4. Schema 数据结构图谱
            schema_rows = await (
                await conn.execute(
                    "SELECT id, name, description, domain_prefix, target_db, ontology_api_key "
                    "FROM schema_profiles WHERE COALESCE(managed_by_master, 0) = 0 ORDER BY updated_at DESC"
                )
            ).fetchall()
            for r in schema_rows:
                assets.append(
                    {
                        "cap_type": "schema",
                        "local_id": str(r["id"]),
                        "name": str(r["name"]),
                        "domain": str(r["domain_prefix"] or r["target_db"] or "general"),
                        "description": str(r["description"] or ""),
                        "has_secret": bool(str(r["ontology_api_key"] or "").strip()),
                        "dependencies": [],
                    }
                )

        # 5. Skills 技能目录（排除主控托管目录及系统默认内置技能）
        for sk in publishable_skills_by_name.values():
            assets.append(
                {
                    "cap_type": "skill",
                    "local_id": str(sk["name"]),
                    "name": str(sk.get("name") or ""),
                    "domain": "general",
                    "description": str(sk.get("description") or ""),
                    "has_secret": False,
                    "dependencies": [],
                }
            )

        # 6. MCP 工具服务（排除主控托管服务及系统默认内置/示例 MCP）
        try:
            from ...extensions.mcp_manager import extract_mcp_servers_map, mcp_manager

            cfg = mcp_manager.load_config()
            srv_map = extract_mcp_servers_map(cfg)
            for srv_name, srv_cfg in srv_map.items():
                if mcp_manager.is_managed_server(srv_name) or _is_builtin_mcp(srv_name, srv_cfg):
                    continue
                has_sec = bool(srv_cfg.get("headers") or srv_cfg.get("env"))
                assets.append(
                    {
                        "cap_type": "mcp",
                        "local_id": srv_name,
                        "name": srv_name,
                        "domain": "general",
                        "description": str(srv_cfg.get("description") or srv_cfg.get("url") or srv_cfg.get("command") or ""),
                        "has_secret": has_sec,
                        "dependencies": [],
                    }
                )
        except Exception as exc:
            logger.debug(f"[AssetPackager] 扫描 MCP 服务跳过: {exc}")

        from ..master.description_distiller import distill_natural_description

        for item in assets:
            item["distilled_description"] = distill_natural_description(
                str(item.get("description") or ""),
                cap_type=str(item.get("cap_type") or ""),
                name=str(item.get("name") or ""),
                domain=str(item.get("domain") or "general"),
            )

        return assets

    @classmethod
    async def resolve_expert_bundle_dependencies(cls, expert_id: str) -> list[dict[str, Any]]:
        """自动解析数字专家关联的全部非内置配套依赖（Skill/KB/Schema/Wiki/远程HTTP MCP）。"""
        assets = await cls.list_local_publishable_assets()
        for item in assets:
            if item.get("cap_type") == "expert" and item.get("local_id") == expert_id:
                return list(item.get("dependencies") or [])
        return []

    @classmethod
    async def package_local_asset(
        cls,
        *,
        cap_type: str,
        local_id: str,
        version: str = "1.0.0",
        auto_sanitize: bool = False,
        include_secret: bool = False,
        allow_global_ontology_fallback: bool = False,
        dependencies_override: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """将指定类型的本地资产脱敏打包并执行静态 Secret/PII Lint 扫描。"""
        clean_ver = version.strip().lstrip("vV") or "1.0.0"
        text_map: dict[str, str] = {}
        sanitized_meta: dict[str, Any] = {}
        readonly_conn_secret: dict[str, Any] | None = None
        conn_type = "ontology_api"
        bundle_path: Path | None = None
        artifact_sha256 = ""
        artifact_size_bytes = 0
        default_name = local_id
        default_desc = ""

        if cap_type == "expert":
            res = await cls._package_expert(local_id, dependencies_override=dependencies_override)
            default_name, default_desc, sanitized_meta, text_map = res
        elif cap_type == "skill":
            default_name, default_desc, sanitized_meta, text_map, bundle_path = cls._package_skill(
                local_id, clean_ver, auto_sanitize=auto_sanitize
            )
        elif cap_type == "kb":
            default_name, default_desc, sanitized_meta, text_map, bundle_path = await cls._package_kb(
                local_id, clean_ver
            )
        elif cap_type == "wiki":
            default_name, default_desc, sanitized_meta, text_map, bundle_path = await cls._package_wiki(
                local_id, clean_ver, auto_sanitize=auto_sanitize
            )
        elif cap_type == "schema":
            default_name, default_desc, sanitized_meta, text_map, readonly_conn_secret = await cls._package_schema(
                local_id,
                include_secret=include_secret,
                allow_global_ontology_fallback=allow_global_ontology_fallback,
            )
        elif cap_type == "mcp":
            default_name, default_desc, sanitized_meta, text_map, readonly_conn_secret = cls._package_mcp(
                local_id, include_secret=include_secret
            )
            conn_type = "mcp_secret"
        else:
            raise ValueError(f"不支持通过本地打包器导出的能力类型: {cap_type}")

        if auto_sanitize:
            sanitized_meta = cls._recursive_sanitize(sanitized_meta)
            text_map = {k: sanitize_text_for_publish(v) for k, v in text_map.items()}
            default_desc = sanitize_text_for_publish(default_desc)

        lint_report = scan_sensitive_content(text_map)

        if bundle_path and bundle_path.is_file():
            artifact_sha256 = _sha256_file(bundle_path)
            artifact_size_bytes = bundle_path.stat().st_size

        from ..master.description_distiller import distill_natural_description

        distilled_desc = distill_natural_description(
            default_desc,
            cap_type=cap_type,
            name=default_name,
            meta=sanitized_meta,
        )

        return {
            "cap_type": cap_type,
            "local_id": local_id,
            "name": default_name,
            "description": default_desc,
            "distilled_description": distilled_desc,
            "version": clean_ver,
            "sanitized_meta": sanitized_meta,
            "readonly_conn_secret": readonly_conn_secret,
            "conn_type": conn_type,
            "bundle_path": str(bundle_path) if bundle_path else "",
            "bundle_filename": bundle_path.name if bundle_path else "",
            "artifact_sha256": artifact_sha256,
            "artifact_size_bytes": artifact_size_bytes,
            "lint_report": lint_report,
        }

    @classmethod
    def _recursive_sanitize(cls, obj: Any) -> Any:
        if isinstance(obj, str):
            return sanitize_text_for_publish(obj)
        if isinstance(obj, list):
            return [cls._recursive_sanitize(it) for it in obj]
        if isinstance(obj, dict):
            return {str(k): cls._recursive_sanitize(v) for k, v in obj.items()}
        return obj

    @staticmethod
    async def _package_expert(
        expert_id: str,
        *,
        dependencies_override: list[dict[str, Any]] | None = None,
    ) -> tuple[str, str, dict[str, Any], dict[str, str]]:
        from ...repository.agent_repository import AgentProfileRepository

        profile = await AgentProfileRepository.get_agent(expert_id)
        if not profile:
            raise FileNotFoundError(f"数字专家不存在: {expert_id}")
        if str(profile.get("ownership") or "custom") == "official" or int(profile.get("managed_by_master") or 0) == 1:
            raise ValueError(f"系统默认内置或托管数字专家 [{profile.get('name') or expert_id}] 无需上传至能力市场")

        name = str(profile.get("name") or expert_id)
        desc = str(profile.get("description") or "")
        sys_prompt = str(profile.get("context_prompt") or "")
        deps = list(dependencies_override or [])

        # 安全红线：严禁将开发机绝对路径、Windows 盘符或 .. 越权目录同步到客户端，仅保留相对工作区子目录
        safe_write_dirs = sanitize_relative_write_dirs(list(profile.get("allowed_write_dirs") or []))

        # 提取完整的关联绑定详情（KB 权重、Schema 表白名单、Wiki 空间），供客户端 1:1 复原
        kb_bindings: list[dict[str, Any]] = []
        schema_bindings: list[dict[str, Any]] = []
        wiki_bindings: list[dict[str, Any]] = []
        from ...repository.agent_repository import AgentProfileRepository

        await AgentProfileRepository.ensure_initialized()
        async with db_manager.get_connection() as conn:
            from ...repository.edge_repository import EdgeRepository

            await EdgeRepository.ensure_tables(conn)
            kb_rows = await (
                await conn.execute(
                    """
                    SELECT ekb.kb_id, ekb.priority_weight, ekb.top_k_override, kb.name
                    FROM expert_knowledge_bases ekb
                    JOIN knowledge_bases kb ON ekb.kb_id = kb.kb_id
                    WHERE ekb.expert_id = ? AND COALESCE(kb.managed_by_master, 0) = 0
                    ORDER BY ekb.priority_weight DESC, ekb.created_at ASC
                    """,
                    (expert_id,),
                )
            ).fetchall()
            seen_kbs: set[str] = set()
            for r in kb_rows:
                kid = str(r["kb_id"])
                seen_kbs.add(kid)
                kb_bindings.append(
                    {
                        "local_id": kid,
                        "name": str(r["name"] or kid),
                        "priority_weight": float(r["priority_weight"] or 1.0),
                        "top_k_override": int(r["top_k_override"] or 5),
                    }
                )
            legacy_kbs = await (
                await conn.execute(
                    """
                    SELECT b.kb_id, b.priority_rank, kb.name
                    FROM expert_kb_bindings b
                    JOIN knowledge_bases kb ON b.kb_id = kb.kb_id
                    WHERE b.expert_id = ? AND COALESCE(kb.managed_by_master, 0) = 0
                    ORDER BY b.priority_rank ASC
                    """,
                    (expert_id,),
                )
            ).fetchall()
            for r in legacy_kbs:
                kid = str(r["kb_id"])
                if kid in seen_kbs:
                    continue
                seen_kbs.add(kid)
                kb_bindings.append(
                    {
                        "local_id": kid,
                        "name": str(r["name"] or kid),
                        "priority_weight": max(0.2, 1.0 / max(1, int(r["priority_rank"] or 1))),
                        "top_k_override": 5,
                    }
                )

            sch_rows = await (
                await conn.execute(
                    """
                    SELECT b.profile_id, b.is_primary, b.mounted_entities, p.name, p.target_db
                    FROM agent_schema_bindings b
                    JOIN schema_profiles p ON b.profile_id = p.id
                    WHERE b.agent_id = ? AND COALESCE(p.managed_by_master, 0) = 0
                    """,
                    (expert_id,),
                )
            ).fetchall()
            for r in sch_rows:
                schema_bindings.append(
                    {
                        "local_id": str(r["profile_id"]),
                        "name": str(r["name"] or r["profile_id"]),
                        "is_primary": int(r["is_primary"] if r["is_primary"] is not None else 1),
                        "mounted_entities": str(r["mounted_entities"] or "*"),
                        "target_db": str(r["target_db"] or ""),
                    }
                )

            for ws_id in list(profile.get("bound_wiki_spaces") or []):
                clean_ws = str(ws_id).strip()
                if not clean_ws:
                    continue
                ws_row = await (
                    await conn.execute(
                        "SELECT wiki_space_id, name FROM wiki_spaces "
                        "WHERE wiki_space_id = ? AND COALESCE(managed_by_master, 0) = 0 LIMIT 1",
                        (clean_ws,),
                    )
                ).fetchone()
                if ws_row:
                    wiki_bindings.append(
                        {"local_id": str(ws_row["wiki_space_id"]), "name": str(ws_row["name"] or clean_ws)}
                    )

        meta = {
            "expert_id": expert_id,
            "name": name,
            "description": desc,
            "system_prompt": sys_prompt,
            "preferred_base_model": str(profile.get("base_model") or ""),
            "skill_ids": list(profile.get("skill_ids") or []),
            "allowed_tools": list(profile.get("allowed_tools") or []),
            "allowed_write_dirs": safe_write_dirs,
            "grounding_config": dict(profile.get("grounding_config") or {}),
            "kb_isolation_mode": str(profile.get("kb_isolation_mode") or "strict_bound_only"),
            "strict_grounding": bool(profile.get("strict_grounding", True)),
            "min_relevance_score": float(profile.get("min_relevance_score", 0.42)),
            "allow_biz_sql": int(profile.get("allow_biz_sql") or 0),
            "api_service_enabled": int(profile.get("api_service_enabled") or 0),
            "api_model_slug": str(profile.get("api_model_slug") or ""),
            "bound_wiki_spaces": [w["local_id"] for w in wiki_bindings],
            "bundle_bindings": {
                "kbs": kb_bindings,
                "schemas": schema_bindings,
                "wikis": wiki_bindings,
            },
            "dependencies": deps,
        }
        text_map = {
            "description": desc,
            "system_prompt": sys_prompt,
            "grounding_rules": str(meta["grounding_config"].get("custom_rules") or ""),
        }
        return name, desc, meta, text_map

    @staticmethod
    def _package_skill(
        skill_name: str,
        version: str,
        *,
        auto_sanitize: bool = False,
    ) -> tuple[str, str, dict[str, Any], dict[str, str], Path]:
        from ...skills.skill_service import SkillService

        svc = SkillService()
        detail = svc.get_skill_detail(skill_name)
        skill_dir = svc.resolve_skill_dir(skill_name)
        if not detail or not skill_dir or not skill_dir.is_dir():
            raise FileNotFoundError(f"技能目录不存在: {skill_name}")
        if _is_builtin_skill(skill_name, skill_record=detail):
            raise ValueError(f"系统默认内置或托管技能 [{skill_name}] 无需上传至能力市场")

        text_map: dict[str, str] = {}
        staging = _get_staging_dir()
        safe_slug = re.sub(r"[^A-Za-z0-9._-]", "_", skill_name)
        zip_path = staging / f"{safe_slug}_{version}_{int(time.time())}.ahskill"

        included_files: list[str] = []
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item in skill_dir.rglob("*"):
                if not item.is_file():
                    continue
                rel = item.relative_to(skill_dir)
                if any(p in _SKILL_SKIP_PARTS for p in rel.parts) or item.name in _SKILL_SKIP_FILES:
                    continue
                if item.suffix.lower() == ".pyc":
                    continue
                rel_posix = rel.as_posix()
                included_files.append(rel_posix)
                if item.suffix.lower() in _TEXT_EXTENSIONS:
                    raw_txt = item.read_text(encoding="utf-8", errors="replace")
                    text_map[f"skill/{rel_posix}"] = raw_txt
                    out_txt = sanitize_text_for_publish(raw_txt) if auto_sanitize else raw_txt
                    zf.writestr(rel_posix, out_txt.encode("utf-8"))
                else:
                    zf.write(item, arcname=rel_posix)

            manifest = {
                "skill_name": skill_name,
                "version": version,
                "files": included_files,
                "exported_at": time.time(),
            }
            zf.writestr("skill_manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))

        meta = {
            "skill_name": skill_name,
            "command": str(detail.get("command") or f"/{skill_name}"),
            "description": str(detail.get("description") or ""),
            "sop_content": str(detail.get("sop_content") or "")[:4000],
            "files": included_files,
        }
        return str(detail.get("name") or skill_name), str(detail.get("description") or ""), meta, text_map, zip_path

    @staticmethod
    async def _package_kb(
        kb_id: str,
        version: str,
    ) -> tuple[str, str, dict[str, Any], dict[str, str], Path]:
        from ...kb.exchange import KBExchangeEngine

        async with db_manager.get_connection() as conn:
            cur = await conn.execute(
                "SELECT kb_id, name, description, active_version, domain_type FROM knowledge_bases WHERE kb_id = ? LIMIT 1",
                (kb_id,),
            )
            row = await cur.fetchone()
        if not row:
            raise FileNotFoundError(f"知识库不存在: {kb_id}")

        kb_info = dict(row)
        kb_ver = str(kb_info.get("active_version") or "v1.0.0")
        staging = _get_staging_dir()
        safe_slug = re.sub(r"[^A-Za-z0-9._-]", "_", kb_id)
        out_path = staging / f"{safe_slug}_{version}_{int(time.time())}.ahkb"
        bundle_file, content_md5, manifest = KBExchangeEngine.export_bundle(
            kb_id=kb_id,
            version=kb_ver,
            output_path=out_path,
            strip_credentials=True,
        )
        name = str(kb_info.get("name") or kb_id)
        desc = str(kb_info.get("description") or "")
        meta = {
            "kb_id": kb_id,
            "kb_name": name,
            "source_version": kb_ver,
            "content_md5": content_md5,
            "doc_count": int(manifest.get("doc_count") or 0),
            "chunk_count": int(manifest.get("chunk_count") or 0),
            "triple_count": int(manifest.get("triple_count") or 0),
        }
        return name, desc, meta, {"kb_name": name, "kb_description": desc}, bundle_file

    @staticmethod
    async def _package_wiki(
        wiki_space_id: str,
        version: str,
        *,
        auto_sanitize: bool = False,
    ) -> tuple[str, str, dict[str, Any], dict[str, str], Path]:
        async with db_manager.get_connection() as conn:
            sp_row = await (
                await conn.execute(
                    "SELECT * FROM wiki_spaces WHERE wiki_space_id = ? LIMIT 1",
                    (wiki_space_id,),
                )
            ).fetchone()
            if not sp_row:
                raise FileNotFoundError(f"Wiki 空间不存在: {wiki_space_id}")
            space = dict(sp_row)
            page_rows = await (
                await conn.execute(
                    """
                    SELECT page_id, slug, title, category_path, file_path,
                           authority_level, effective_date, summary_text
                    FROM wiki_pages
                    WHERE wiki_space_id = ? AND review_status = 'published'
                    ORDER BY category_path ASC, title ASC
                    """,
                    (wiki_space_id,),
                )
            ).fetchall()

        pages_payload: list[dict[str, Any]] = []
        text_map: dict[str, str] = {
            "wiki_name": str(space["name"]),
            "wiki_description": str(space.get("description") or ""),
        }
        staging = _get_staging_dir()
        safe_slug = re.sub(r"[^A-Za-z0-9._-]", "_", wiki_space_id)
        zip_path = staging / f"{safe_slug}_{version}_{int(time.time())}.ahwiki"

        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for r in page_rows:
                p = dict(r)
                fp = Path(str(p.get("file_path") or ""))
                md_body = fp.read_text(encoding="utf-8", errors="replace") if fp.is_file() else str(p.get("summary_text") or "")
                slug = str(p["slug"])
                text_map[f"wiki/{slug}.md"] = md_body
                out_md = sanitize_text_for_publish(md_body) if auto_sanitize else md_body
                arc = f"pages/{slug}.md"
                zf.writestr(arc, out_md.encode("utf-8"))
                pages_payload.append(
                    {
                        "slug": slug,
                        "title": str(p["title"]),
                        "category_path": str(p.get("category_path") or "未分类"),
                        "authority_level": str(p.get("authority_level") or "decision"),
                        "effective_date": str(p.get("effective_date") or ""),
                        "summary_text": str(p.get("summary_text") or ""),
                        "archive_file": arc,
                    }
                )
            manifest = {
                "wiki_space_id": wiki_space_id,
                "name": str(space["name"]),
                "description": str(space.get("description") or ""),
                "version": version,
                "page_count": len(pages_payload),
                "pages": pages_payload,
            }
            zf.writestr("wiki_manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))

        meta = {
            "wiki_space_id": wiki_space_id,
            "name": str(space["name"]),
            "page_count": len(pages_payload),
        }
        return str(space["name"]), str(space.get("description") or ""), meta, text_map, zip_path

    @staticmethod
    async def _package_schema(
        profile_id: str,
        *,
        include_secret: bool = False,
        allow_global_ontology_fallback: bool = False,
    ) -> tuple[str, str, dict[str, Any], dict[str, str], dict[str, Any] | None]:
        from ...repository.schema_repository import SchemaProfileRepository

        bundle = await SchemaProfileRepository.export_profile_bundle(profile_id)
        if not bundle:
            raise FileNotFoundError(f"Schema 图谱不存在: {profile_id}")

        prof = dict(bundle["profile"])
        name = str(prof.get("name") or profile_id)
        desc = str(prof.get("description") or "")
        entities = list(bundle.get("entities") or [])
        relations = list(bundle.get("relations") or [])

        # 从原始 prof 移除局部内部链接信息避免误入 sanitized_meta
        safe_base_url = str(prof.get("ontology_base_url") or "")
        meta = {
            "profile_id": profile_id,
            "name": name,
            "description": desc,
            "domain_prefix": str(prof.get("domain_prefix") or ""),
            "target_db": str(prof.get("target_db") or ""),
            "entities": entities,
            "relations": relations,
        }
        text_map: dict[str, str] = {"description": desc, "ontology_base_url": safe_base_url}
        for rel in relations:
            if rel.get("filter_rule") or rel.get("join_condition"):
                text_map[f"relation/{rel.get('id')}"] = f"{rel.get('join_condition', '')} {rel.get('filter_rule', '')}"

        secret: dict[str, Any] | None = None
        if include_secret:
            raw_prof = await SchemaProfileRepository.get_profile(profile_id, masked=False)
            eff_url = str((raw_prof or {}).get("ontology_base_url") or "").strip()
            eff_key = str((raw_prof or {}).get("ontology_api_key") or "").strip()
            eff_db = str((raw_prof or {}).get("target_db") or "").strip()
            if (not eff_url or not eff_key) and allow_global_ontology_fallback:
                try:
                    from ...sql.auto_ontology_client import get_auto_ontology_config

                    global_cfg = await get_auto_ontology_config(masked=False)
                    if global_cfg.get("enabled"):
                        eff_url = eff_url or str(global_cfg.get("base_url") or "").strip()
                        eff_key = eff_key or str(global_cfg.get("api_key") or "").strip()
                        eff_db = eff_db or str(global_cfg.get("target_db") or "").strip()
                except Exception as exc:
                    logger.debug(f"[AssetPackager] 读取全局 Ontology 兜底配置跳过: {exc}")
            if eff_url or eff_key:
                secret = {
                    "base_url": eff_url,
                    "api_key": eff_key,
                    "target_db": eff_db,
                }
        return name, desc, meta, text_map, secret

    @staticmethod
    def _package_mcp(
        srv_name: str,
        *,
        include_secret: bool = False,
    ) -> tuple[str, str, dict[str, Any], dict[str, str], dict[str, Any] | None]:
        from ...extensions.mcp_manager import extract_mcp_servers_map, mcp_manager

        srv_map = extract_mcp_servers_map(mcp_manager.load_config())
        cfg = srv_map.get(srv_name)
        if not isinstance(cfg, dict):
            raise FileNotFoundError(f"MCP 服务不存在: {srv_name}")
        if mcp_manager.is_managed_server(srv_name) or _is_builtin_mcp(srv_name, cfg):
            raise ValueError(f"系统默认内置或托管 MCP 服务 [{srv_name}] 无需上传至能力市场")

        desc = str(cfg.get("description") or "")
        raw_env = dict(cfg.get("env") or {}) if isinstance(cfg.get("env"), dict) else {}
        raw_headers = dict(cfg.get("headers") or {}) if isinstance(cfg.get("headers"), dict) else {}
        safe_env: dict[str, str] = {}
        secret_env: dict[str, str] = {}
        for k, v in raw_env.items():
            if any(marker in k.upper() for marker in _SENSITIVE_ENV_KEYS):
                secret_env[k] = str(v)
            else:
                safe_env[k] = str(v)

        meta = {
            "server_name": srv_name,
            "transport": str(cfg.get("transport") or ("http" if cfg.get("url") else "stdio")),
            "url": str(cfg.get("url") or ""),
            "endpoint": str(cfg.get("url") or cfg.get("command") or ""),
            "command": str(cfg.get("command") or ""),
            "args": list(cfg.get("args") or []),
            "env": safe_env,
            "description": desc,
        }
        text_map = {
            "description": desc,
            "endpoint": meta["endpoint"],
            "args": " ".join(str(a) for a in meta["args"]),
        }
        secret: dict[str, Any] | None = None
        if include_secret and (raw_headers or secret_env):
            secret = {"headers": raw_headers, "env": secret_env}
        return srv_name, desc, meta, text_map, secret


edge_asset_packager = EdgeAssetPackager()
