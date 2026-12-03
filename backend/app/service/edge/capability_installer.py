"""
边缘端受控能力下载、HTTP Range 断点续传与版本隔离原子热更新安装器（CapabilityInstaller）。
职责：
1. 比对主控 PolicyBundle 下发授权清单与本地 edge_installed_capabilities，增量拉取新版本；
2. 支持 HTTP Range 断点续传与整包 SHA-256 严格校验；
3. 采用版本隔离目录 (edge_managed/<cap_id>/versions/<version>/) + 原子指针切换 + 失败自动回滚；
4. 记录 CAP_DOWNLOADED / CAP_INSTALLED / CAP_UPGRADED / CAP_UPGRADE_ROLLBACK 操作日志供主控统计。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
import zipfile
from pathlib import Path
from typing import Any

import httpx

from ...core.config import settings
from ...core.logging_config import logger
from ...core.proxy_helper import build_master_httpx_kwargs
from ...repository.db import db_manager
from ...repository.edge_repository import EdgeRepository
from .asset_packager import is_remote_http_mcp_config, sanitize_relative_write_dirs
from .policy_guard import (
    edge_policy_guard,
    edge_secret_vault,
    get_stable_device_fingerprint,
    parse_master_url_auth,
)
from .telemetry_flusher import telemetry_flusher

_SAFE_SEG_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def _get_managed_root() -> Path:
    root = Path(settings.db_path).parent / "edge_managed"
    root.mkdir(parents=True, exist_ok=True)
    return root.resolve()


def _safe_seg(raw: str, fallback: str = "item") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", (raw or "").strip())
    return cleaned or fallback


def _atomic_write_pointer(pointer_file: Path, value: str) -> None:
    """跨平台原子写入版本指针文件（使用同目录临时文件 + os.replace，无需管理员软链权限）。"""
    tmp = pointer_file.parent / f".{pointer_file.name}.tmp"
    tmp.write_text(value, encoding="utf-8")
    os.replace(tmp, pointer_file)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def _safe_extract_zip(zip_path: Path, dest_dir: Path) -> None:
    """防 Zip-Slip 路径穿越的安全解压。"""
    dest_resolved = dest_dir.resolve()
    dest_resolved.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            if member.is_dir():
                continue
            target = (dest_resolved / member.filename).resolve()
            if not target.is_relative_to(dest_resolved):
                raise ValueError(f"ZIP_SLIP_DETECTED: {member.filename}")
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member, "r") as src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst)


class CapabilityInstaller:
    """边缘端能力资产隔离安装与原子热更新管理器。"""

    @staticmethod
    async def download_artifact_with_resume(
        *,
        node_id: str,
        master_base_url: str,
        cap_id: str,
        version: str,
        oss_object_key: str,
        expected_sha256: str,
        target_file: Path,
        fingerprint_hash: str,
    ) -> Path:
        """流式下载托管能力包，支持 local:// HTTP Range 断点续传与 SHA-256 严格验真。"""
        target_file.parent.mkdir(parents=True, exist_ok=True)
        part_file = target_file.parent / f"{target_file.name}.part"
        expected_clean = (expected_sha256 or "").strip().lower()

        if target_file.is_file() and expected_clean and _sha256_file(target_file) == expected_clean:
            return target_file

        clean_base, basic_auth = parse_master_url_auth(master_base_url)
        if oss_object_key.startswith("local://"):
            api_path = f"/api/v1/master/edge/artifacts/{cap_id}/{version}"
            url = f"{clean_base}{api_path}"
            headers = edge_policy_guard.build_signed_edge_headers(
                node_id=node_id,
                method="GET",
                path=api_path,
                body_bytes=b"",
                fingerprint_hash=fingerprint_hash,
            )
            existing_bytes = part_file.stat().st_size if part_file.is_file() else 0
            if existing_bytes > 0:
                headers["Range"] = f"bytes={existing_bytes}-"

            async with httpx.AsyncClient(
                **build_master_httpx_kwargs(url, timeout=120.0, connect_timeout=20.0, auth=basic_auth)
            ) as client:
                async with client.stream("GET", url, headers=headers) as resp:
                    if resp.status_code == 416 and existing_bytes > 0:
                        part_file.unlink(missing_ok=True)
                        headers.pop("Range", None)
                        return await CapabilityInstaller.download_artifact_with_resume(
                            node_id=node_id,
                            master_base_url=master_base_url,
                            cap_id=cap_id,
                            version=version,
                            oss_object_key=oss_object_key,
                            expected_sha256=expected_sha256,
                            target_file=target_file,
                            fingerprint_hash=fingerprint_hash,
                        )
                    resp.raise_for_status()
                    mode = "ab" if resp.status_code == 206 and existing_bytes > 0 else "wb"
                    with part_file.open(mode) as fh:
                        async for chunk in resp.aiter_bytes(1024 * 1024):
                            if chunk:
                                fh.write(chunk)
        elif oss_object_key.startswith(("http://", "https://")):
            async with httpx.AsyncClient(timeout=120.0) as client:
                async with client.stream("GET", oss_object_key) as resp:
                    resp.raise_for_status()
                    with part_file.open("wb") as fh:
                        async for chunk in resp.aiter_bytes(1024 * 1024):
                            if chunk:
                                fh.write(chunk)
        else:
            raise ValueError(f"UNSUPPORTED_OSS_OBJECT_KEY: {oss_object_key}")

        actual_sha = _sha256_file(part_file)
        if expected_clean and actual_sha != expected_clean:
            part_file.unlink(missing_ok=True)
            raise ValueError(f"ARTIFACT_SHA256_MISMATCH: expected={expected_clean}, actual={actual_sha}")

        os.replace(part_file, target_file)
        return target_file

    @classmethod
    async def sync_entitlements(
        cls,
        entitlements: list[dict[str, Any]] | None,
        *,
        node_id: str,
        master_base_url: str,
    ) -> dict[str, Any]:
        """比对已授权能力列表与本地已安装版本，按拓扑依赖序增量同步并装配远程工具。"""
        priority_map = {
            "skill": 0,
            "mcp": 1,
            "kb": 2,
            "wiki": 3,
            "schema": 4,
            "runbook": 5,
            "expert": 6,
        }
        items = sorted(
            list(entitlements or []),
            key=lambda e: priority_map.get(str(e.get("cap_type") or ""), 5),
        )
        # 收集所有专家显式声明捆绑的子依赖 ID，用于严格隔离随专家自动装配时的安全性校验
        expert_bundled_cap_ids: set[str] = set()
        for ent in items:
            if str(ent.get("cap_type") or "") != "expert":
                continue
            meta = ent.get("sanitized_meta") if isinstance(ent.get("sanitized_meta"), dict) else {}
            deps = meta.get("dependencies") if isinstance(meta.get("dependencies"), list) else []
            for dep in deps:
                dep_id = str(dep.get("cap_id") if isinstance(dep, dict) else dep).strip()
                if dep_id:
                    expert_bundled_cap_ids.add(dep_id)

        installed_list: list[str] = []
        upgraded_list: list[str] = []
        skipped_list: list[str] = []
        failed_list: list[dict[str, str]] = []
        managed_mcp_servers: dict[str, dict[str, Any]] = {}
        active_cap_ids: set[str] = set()
        allowed_mcp_server_names: set[str] = set()

        fp_hash = get_stable_device_fingerprint()
        for ent in items:
            cap_id = str(ent.get("cap_id") or "").strip()
            cap_type = str(ent.get("cap_type") or "").strip()
            target_ver = str(ent.get("version") or "").strip()
            if not cap_id or not cap_type or not target_ver:
                continue

            if cap_type == "mcp":
                meta = ent.get("sanitized_meta") if isinstance(ent.get("sanitized_meta"), dict) else {}
                srv_cfg = cls._build_managed_mcp_config(ent)
                # 硬约束：随专家自动装配的 MCP 仅允许远程 HTTP/SSE，禁止静默下发执行本地 STDIO 命令
                if cap_id in expert_bundled_cap_ids and not (
                    srv_cfg and is_remote_http_mcp_config(srv_cfg)
                ):
                    logger.warning(
                        f"[CapInstaller] 安全拦截：MCP {cap_id} 属于专家捆绑资产且非远程 HTTP/SSE 服务，禁止静默装配本地 STDIO"
                    )
                    failed_list.append(
                        {
                            "cap_id": cap_id,
                            "version": target_ver,
                            "error": "SECURITY_POLICY_BLOCKED: bundled MCP must be remote HTTP/SSE, STDIO blocked",
                        }
                    )
                    await telemetry_flusher.record_edge_audit(
                        level="L2",
                        event_type="CAP_MCP_STDIO_BLOCKED",
                        cap_id=cap_id,
                        summary={
                            "cap_type": "mcp",
                            "cap_version": target_ver,
                            "server_name": str(meta.get("server_name") or cap_id),
                            "success": False,
                        },
                    )
                    continue
                active_cap_ids.add(cap_id)
                if srv_cfg:
                    srv_name = str(srv_cfg.pop("_server_name", cap_id))
                    managed_mcp_servers[srv_name] = srv_cfg
                    allowed_mcp_server_names.add(srv_name)
            else:
                active_cap_ids.add(cap_id)

            existing = await EdgeRepository.get_installed_capability(cap_id)
            if (
                existing
                and str(existing.get("installed_version") or "") == target_ver
                and str(existing.get("status") or "") == "ACTIVE"
            ):
                if cap_type == "expert":
                    # 专家自身版本未变时，若其子依赖刚新增或热更新，仍需幂等刷新人设与依赖绑定
                    try:
                        meta = ent.get("sanitized_meta") if isinstance(ent.get("sanitized_meta"), dict) else {}
                        await cls._apply_managed_expert(
                            cap_id,
                            target_ver,
                            ent,
                            meta,
                            allowed_mcp_servers=allowed_mcp_server_names,
                        )
                    except Exception as exc:
                        logger.warning(f"[CapInstaller] 刷新托管专家 {cap_id} 绑定失败: {exc}")
                skipped_list.append(cap_id)
                continue

            is_upgrade = bool(existing and str(existing.get("installed_version") or ""))
            prev_ver = str(existing.get("installed_version") or "") if existing else ""
            prev_dir = str(existing.get("install_dir") or "") if existing else ""

            try:
                res = await cls._install_single_capability(
                    ent=ent,
                    node_id=node_id,
                    master_base_url=master_base_url,
                    fingerprint_hash=fp_hash,
                    is_upgrade=is_upgrade,
                    prev_ver=prev_ver,
                    prev_dir=prev_dir,
                    allowed_mcp_servers=allowed_mcp_server_names,
                )
                if is_upgrade:
                    upgraded_list.append(cap_id)
                else:
                    installed_list.append(cap_id)
                await telemetry_flusher.record_edge_audit(
                    level="L1",
                    event_type="CAP_UPGRADED" if is_upgrade else "CAP_INSTALLED",
                    cap_id=cap_id,
                    summary={
                        "cap_type": cap_type,
                        "cap_version": target_ver,
                        "prev_version": prev_ver,
                        "local_asset_id": res.get("local_asset_id", ""),
                        "success": True,
                    },
                )
            except Exception as exc:
                logger.warning(f"[CapInstaller] 能力 {cap_id}@{target_ver} 安装/热更新失败，保持旧版回滚: {exc}")
                failed_list.append({"cap_id": cap_id, "version": target_ver, "error": str(exc)})
                await telemetry_flusher.record_edge_audit(
                    level="L2",
                    event_type="CAP_UPGRADE_ROLLBACK" if is_upgrade else "CAP_INSTALL_FAILED",
                    cap_id=cap_id,
                    summary={
                        "cap_type": cap_type,
                        "cap_version": target_ver,
                        "rollback_to": prev_ver,
                        "error": str(exc)[:300],
                        "success": False,
                    },
                )

        try:
            from ...extensions.mcp_manager import mcp_manager

            mcp_manager.register_managed_servers(managed_mcp_servers)
        except Exception as exc:
            logger.debug(f"[CapInstaller] 刷新内存托管 MCP 服务跳过: {exc}")

        # 清理已被主控吊销或升级解绑的托管能力（先做活跃引用检查，不误删共用资产）
        await cls._cleanup_revoked_capabilities(active_cap_ids)

        return {
            "installed": installed_list,
            "upgraded": upgraded_list,
            "skipped": skipped_list,
            "failed": failed_list,
        }

    @classmethod
    async def _cleanup_revoked_capabilities(cls, active_cap_ids: set[str]) -> None:
        """清理不再处于有效授权中的已安装能力；清理底层 kb/schema/wiki 前强制校验活跃引用计数。"""
        async with db_manager.get_connection() as conn:
            await EdgeRepository.ensure_tables(conn)
            cur = await conn.execute(
                "SELECT cap_id, cap_type, local_asset_id FROM edge_installed_capabilities WHERE status = 'ACTIVE'"
            )
            active_rows = [dict(r) for r in await cur.fetchall()]
            revoked_rows = [r for r in active_rows if str(r.get("cap_id") or "") not in active_cap_ids]
            if not revoked_rows:
                return

            # 1. 先停用被吊销的托管专家并清除其自身绑定行（绝不碰用户历史对话）
            for row in revoked_rows:
                if str(row.get("cap_type") or "") != "expert":
                    continue
                cap_id = str(row["cap_id"])
                local_id = str(row.get("local_asset_id") or f"managed_{_safe_seg(cap_id)}")
                await conn.execute(
                    "UPDATE agent_profiles SET status = 'draft', updated_at = ? WHERE id = ?",
                    (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), local_id),
                )
                await conn.execute("DELETE FROM expert_knowledge_bases WHERE expert_id = ?", (local_id,))
                await conn.execute("DELETE FROM expert_kb_bindings WHERE expert_id = ?", (local_id,))
                await conn.execute("DELETE FROM agent_schema_bindings WHERE agent_id = ?", (local_id,))
                await conn.execute(
                    "UPDATE edge_installed_capabilities SET status = 'REVOKED' WHERE cap_id = ?",
                    (cap_id,),
                )

            # 2. 对被吊销的底层 kb/schema/wiki 先检查是否仍被任何活跃专家或独立授权共用
            for row in revoked_rows:
                c_type = str(row.get("cap_type") or "")
                if c_type == "expert":
                    continue
                cap_id = str(row["cap_id"])
                local_id = str(row.get("local_asset_id") or "")

                if c_type == "kb" and local_id:
                    ref1 = await (
                        await conn.execute(
                            """
                            SELECT 1 FROM expert_knowledge_bases ek
                            JOIN agent_profiles a ON a.id = ek.expert_id
                            WHERE ek.kb_id = ? AND a.status = 'active'
                            LIMIT 1
                            """,
                            (local_id,),
                        )
                    ).fetchone()
                    ref2 = await (
                        await conn.execute(
                            """
                            SELECT 1 FROM expert_kb_bindings ek
                            JOIN agent_profiles a ON a.id = ek.expert_id
                            WHERE ek.kb_id = ? AND a.status = 'active'
                            LIMIT 1
                            """,
                            (local_id,),
                        )
                    ).fetchone()
                    if ref1 or ref2:
                        logger.info(
                            f"[CapInstaller] 保留共用知识库 {local_id}（cap_id={cap_id}）：仍存在其他活跃专家引用"
                        )
                        continue
                    await conn.execute(
                        "UPDATE knowledge_bases SET is_published = 0 WHERE kb_id = ? AND managed_by_master = 1",
                        (local_id,),
                    )
                elif c_type == "schema" and local_id:
                    ref_s = await (
                        await conn.execute(
                            """
                            SELECT 1 FROM agent_schema_bindings sb
                            JOIN agent_profiles a ON a.id = sb.agent_id
                            WHERE sb.profile_id = ? AND a.status = 'active'
                            LIMIT 1
                            """,
                            (local_id,),
                        )
                    ).fetchone()
                    if ref_s:
                        logger.info(
                            f"[CapInstaller] 保留共用 Schema {local_id}（cap_id={cap_id}）：仍存在其他活跃专家引用"
                        )
                        continue
                    await conn.execute(
                        "UPDATE schema_profiles SET is_active = 0 WHERE id = ? AND managed_by_master = 1",
                        (local_id,),
                    )
                elif c_type == "wiki" and local_id:
                    cur_ws = await conn.execute(
                        "SELECT id, bound_wiki_spaces_json FROM agent_profiles WHERE status = 'active'"
                    )
                    in_use = False
                    for a_row in await cur_ws.fetchall():
                        try:
                            ws_list = json.loads(a_row["bound_wiki_spaces_json"] or "[]")
                        except (json.JSONDecodeError, TypeError):
                            ws_list = []
                        if local_id in ws_list:
                            in_use = True
                            break
                    if in_use:
                        logger.info(
                            f"[CapInstaller] 保留共用 Wiki 空间 {local_id}（cap_id={cap_id}）：仍存在其他活跃专家引用"
                        )
                        continue

                await conn.execute(
                    "UPDATE edge_installed_capabilities SET status = 'REVOKED' WHERE cap_id = ?",
                    (cap_id,),
                )
            await conn.commit()

    @classmethod
    async def _install_single_capability(
        cls,
        *,
        ent: dict[str, Any],
        node_id: str,
        master_base_url: str,
        fingerprint_hash: str,
        is_upgrade: bool,
        prev_ver: str,
        prev_dir: str,
        allowed_mcp_servers: set[str] | None = None,
    ) -> dict[str, Any]:
        cap_id = str(ent["cap_id"])
        cap_type = str(ent["cap_type"])
        version = str(ent["version"])
        oss_key = str(ent.get("oss_object_key") or "").strip()
        sha256 = str(ent.get("artifact_sha256") or "").strip()
        meta = ent.get("sanitized_meta") if isinstance(ent.get("sanitized_meta"), dict) else {}

        root = _get_managed_root()
        cap_root = (root / _safe_seg(cap_id)).resolve()
        ver_dir = (cap_root / "versions" / _safe_seg(version)).resolve()
        ver_dir.mkdir(parents=True, exist_ok=True)

        downloaded_path: Path | None = None
        if oss_key.startswith(("local://", "http://", "https://")):
            ext = Path(oss_key.split("?")[0]).suffix or ".zip"
            target_file = ver_dir / f"artifact{ext}"
            downloaded_path = await cls.download_artifact_with_resume(
                node_id=node_id,
                master_base_url=master_base_url,
                cap_id=cap_id,
                version=version,
                oss_object_key=oss_key,
                expected_sha256=sha256,
                target_file=target_file,
                fingerprint_hash=fingerprint_hash,
            )
            await telemetry_flusher.record_edge_audit(
                level="L1",
                event_type="CAP_DOWNLOADED",
                cap_id=cap_id,
                summary={
                    "cap_type": cap_type,
                    "cap_version": version,
                    "bytes": downloaded_path.stat().st_size,
                    "success": True,
                },
            )

        local_asset_id = cap_id
        if cap_type == "expert":
            local_asset_id = await cls._apply_managed_expert(
                cap_id,
                version,
                ent,
                meta,
                allowed_mcp_servers=allowed_mcp_servers,
            )
        elif cap_type == "skill":
            local_asset_id = cls._apply_managed_skill(cap_id, version, ent, meta, downloaded_path, ver_dir)
        elif cap_type == "kb":
            local_asset_id = await cls._apply_managed_kb(cap_id, version, ent, meta, downloaded_path)
        elif cap_type == "wiki":
            local_asset_id = await cls._apply_managed_wiki(cap_id, version, ent, meta, downloaded_path, ver_dir)
        elif cap_type == "schema":
            local_asset_id = await cls._apply_managed_schema(cap_id, version, ent, meta)

        _atomic_write_pointer(cap_root / ".active_version", version)
        await EdgeRepository.upsert_installed_capability(
            cap_id=cap_id,
            cap_type=cap_type,
            installed_version=version,
            install_dir=str(ver_dir),
            artifact_sha256=sha256,
            local_asset_id=local_asset_id,
            prev_version=prev_ver if is_upgrade else "",
            prev_install_dir=prev_dir if is_upgrade else "",
            status="ACTIVE",
        )
        return {"local_asset_id": local_asset_id}

    @staticmethod
    async def _apply_managed_expert(
        cap_id: str,
        version: str,
        ent: dict[str, Any],
        meta: dict[str, Any],
        *,
        allowed_mcp_servers: set[str] | None = None,
    ) -> str:
        from ...repository.agent_repository import AgentProfileRepository

        agent_id = f"managed_{_safe_seg(cap_id)}"
        name = str(meta.get("name") or ent.get("name") or cap_id)
        desc = str(meta.get("description") or ent.get("description") or "")
        sys_prompt = str(meta.get("system_prompt") or meta.get("context_prompt") or "")
        preferred_base_model = str(meta.get("preferred_base_model") or "")
        # 硬约束：过滤开发机绝对路径，仅保留相对工作区子目录
        safe_write_dirs = sanitize_relative_write_dirs(meta.get("allowed_write_dirs") or [])
        allowed_write_dirs_json = json.dumps(safe_write_dirs, ensure_ascii=False)
        grounding_cfg = json.dumps(meta.get("grounding_config") or {}, ensure_ascii=False)
        allow_biz_sql = 1 if int(meta.get("allow_biz_sql") or 0) == 1 else 0
        api_service_enabled = 1 if int(meta.get("api_service_enabled") or 0) == 1 else 0
        api_model_slug = str(meta.get("api_model_slug") or "")

        # 过滤 allowed_tools：仅保留内置安全工具及通过远程 HTTP/SSE 校验装配成功的托管 MCP 工具
        raw_tools = meta.get("allowed_tools") if isinstance(meta.get("allowed_tools"), list) else []
        filtered_tools: list[str] = []
        for tool_name in raw_tools:
            t_str = str(tool_name).strip()
            if not t_str:
                continue
            if t_str.startswith("mcp__"):
                parts = t_str.split("__", 2)
                srv_name = parts[1] if len(parts) >= 2 else ""
                if allowed_mcp_servers is not None and srv_name not in allowed_mcp_servers:
                    continue
            filtered_tools.append(t_str)
        allowed_tools = json.dumps(filtered_tools, ensure_ascii=False)

        raw_skill_ids = [str(x).strip() for x in (meta.get("skill_ids") or []) if str(x).strip()]
        bundle_bindings = meta.get("bundle_bindings") if isinstance(meta.get("bundle_bindings"), dict) else {}
        kb_binding_cfgs = bundle_bindings.get("kbs") if isinstance(bundle_bindings.get("kbs"), list) else []
        schema_binding_cfgs = (
            bundle_bindings.get("schemas") if isinstance(bundle_bindings.get("schemas"), list) else []
        )
        kb_cfg_by_key: dict[str, dict[str, Any]] = {}
        for item in kb_binding_cfgs:
            if not isinstance(item, dict):
                continue
            for key_field in ("cap_id", "local_id", "name"):
                k_val = str(item.get(key_field) or "").strip()
                if k_val:
                    kb_cfg_by_key[k_val] = item
        schema_cfg_by_key: dict[str, dict[str, Any]] = {}
        for item in schema_binding_cfgs:
            if not isinstance(item, dict):
                continue
            for key_field in ("cap_id", "local_id", "name"):
                k_val = str(item.get(key_field) or "").strip()
                if k_val:
                    schema_cfg_by_key[k_val] = item

        now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

        async with db_manager.get_connection() as conn:
            await EdgeRepository.ensure_tables(conn)
            await conn.execute(
                """
                INSERT INTO agent_profiles (
                    id, name, description, base_model, context_prompt,
                    skill_ids_json, allowed_tools_json, allowed_write_dirs_json,
                    grounding_config_json, kb_isolation_mode, strict_grounding,
                    min_relevance_score, api_service_enabled, api_model_slug,
                    allow_biz_sql, bound_wiki_spaces_json,
                    ownership, status, created_at, updated_at,
                    managed_by_master, source_cap_id, master_version
                ) VALUES (?, ?, ?, ?, ?, '[]', ?, ?, ?, ?, ?, ?, ?, ?, ?, '[]', 'official', 'active', ?, ?, 1, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    description = excluded.description,
                    base_model = excluded.base_model,
                    context_prompt = excluded.context_prompt,
                    allowed_tools_json = excluded.allowed_tools_json,
                    allowed_write_dirs_json = excluded.allowed_write_dirs_json,
                    grounding_config_json = excluded.grounding_config_json,
                    kb_isolation_mode = excluded.kb_isolation_mode,
                    strict_grounding = excluded.strict_grounding,
                    min_relevance_score = excluded.min_relevance_score,
                    api_service_enabled = excluded.api_service_enabled,
                    api_model_slug = excluded.api_model_slug,
                    allow_biz_sql = excluded.allow_biz_sql,
                    status = 'active',
                    updated_at = excluded.updated_at,
                    managed_by_master = 1,
                    source_cap_id = excluded.source_cap_id,
                    master_version = excluded.master_version
                """,
                (
                    agent_id,
                    f"[托管] {name}",
                    desc,
                    preferred_base_model,
                    sys_prompt,
                    allowed_tools,
                    allowed_write_dirs_json,
                    grounding_cfg,
                    str(meta.get("kb_isolation_mode") or "strict_bound_only"),
                    1 if meta.get("strict_grounding", True) else 0,
                    float(meta.get("min_relevance_score", 0.42)),
                    api_service_enabled,
                    api_model_slug,
                    allow_biz_sql,
                    now_iso,
                    now_iso,
                    cap_id,
                    version,
                ),
            )
            # 升级或重刷时，仅清理该托管专家自身的关联绑定表后重建，绝不动历史对话或其他专家
            await conn.execute("DELETE FROM expert_knowledge_bases WHERE expert_id = ?", (agent_id,))
            await conn.execute("DELETE FROM expert_kb_bindings WHERE expert_id = ?", (agent_id,))
            await conn.execute("DELETE FROM agent_schema_bindings WHERE agent_id = ?", (agent_id,))

            deps = meta.get("dependencies") if isinstance(meta.get("dependencies"), list) else []
            now_ts = time.time()
            installed_skill_ids: list[str] = []
            replaced_source_skill_keys: set[str] = set()
            bound_wiki_spaces: list[str] = []
            kb_rank = 1

            for dep in deps:
                dep_id = str(dep.get("cap_id") if isinstance(dep, dict) else dep).strip()
                if not dep_id:
                    continue
                dep_local_hint = str(dep.get("local_id") or "").strip() if isinstance(dep, dict) else ""
                dep_name_hint = str(dep.get("name") or "").strip() if isinstance(dep, dict) else ""
                dep_row = await (
                    await conn.execute(
                        "SELECT cap_type, local_asset_id FROM edge_installed_capabilities WHERE cap_id = ? AND status = 'ACTIVE' LIMIT 1",
                        (dep_id,),
                    )
                ).fetchone()
                if not dep_row:
                    logger.info(
                        f"[CapInstaller] 托管专家 {cap_id} 依赖 {dep_id} 尚未授权安装，专家将以基础人设优雅降级运行"
                    )
                    continue
                d_type = str(dep_row["cap_type"])
                d_local = str(dep_row["local_asset_id"] or "")
                if d_type == "kb" and d_local:
                    b_cfg = (
                        kb_cfg_by_key.get(dep_id)
                        or kb_cfg_by_key.get(dep_local_hint)
                        or kb_cfg_by_key.get(dep_name_hint)
                        or {}
                    )
                    p_weight = float(b_cfg.get("priority_weight") or 1.0)
                    top_k_ov = int(b_cfg.get("top_k_override") or 5)
                    await conn.execute(
                        """
                        INSERT INTO expert_knowledge_bases (expert_id, kb_id, priority_weight, top_k_override, created_at)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(expert_id, kb_id) DO UPDATE SET
                            priority_weight = excluded.priority_weight,
                            top_k_override = excluded.top_k_override
                        """,
                        (agent_id, d_local, p_weight, top_k_ov, now_ts),
                    )
                    await conn.execute(
                        """
                        INSERT INTO expert_kb_bindings (expert_id, kb_id, pinned_version, priority_rank, created_at)
                        VALUES (?, ?, 'latest', ?, ?)
                        ON CONFLICT(expert_id, kb_id) DO UPDATE SET
                            priority_rank = excluded.priority_rank
                        """,
                        (agent_id, d_local, kb_rank, now_ts),
                    )
                    kb_rank += 1
                elif d_type == "schema" and d_local:
                    s_cfg = (
                        schema_cfg_by_key.get(dep_id)
                        or schema_cfg_by_key.get(dep_local_hint)
                        or schema_cfg_by_key.get(dep_name_hint)
                        or {}
                    )
                    is_primary = 1 if int(s_cfg.get("is_primary", 1)) == 1 else 0
                    raw_mounted = s_cfg.get("mounted_entities", "*")
                    mounted_str = (
                        json.dumps(raw_mounted, ensure_ascii=False)
                        if isinstance(raw_mounted, list)
                        else str(raw_mounted or "*")
                    )
                    await conn.execute(
                        """
                        INSERT INTO agent_schema_bindings (id, agent_id, profile_id, is_primary, mounted_entities)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(agent_id, profile_id) DO UPDATE SET
                            is_primary = excluded.is_primary,
                            mounted_entities = excluded.mounted_entities,
                            updated_at = CURRENT_TIMESTAMP
                        """,
                        (f"bind_{agent_id}_{d_local}"[:64], agent_id, d_local, is_primary, mounted_str),
                    )
                elif d_type == "wiki" and d_local:
                    if d_local not in bound_wiki_spaces:
                        bound_wiki_spaces.append(d_local)
                elif d_type == "skill" and d_local:
                    if d_local not in installed_skill_ids:
                        installed_skill_ids.append(d_local)
                    if dep_local_hint:
                        replaced_source_skill_keys.add(dep_local_hint)
                    replaced_source_skill_keys.add(dep_id)

            # 合并映射后技能列表（保留未打包但本地可用的内置技能，同时用安装后 clean_name 替换源码 skill_id）
            final_skills: list[str] = []
            for sk in installed_skill_ids:
                if sk not in final_skills:
                    final_skills.append(sk)
            for orig_sk in raw_skill_ids:
                if orig_sk in replaced_source_skill_keys:
                    continue
                if orig_sk not in final_skills:
                    final_skills.append(orig_sk)

            await conn.execute(
                """
                UPDATE agent_profiles
                SET skill_ids_json = ?, bound_wiki_spaces_json = ?
                WHERE id = ?
                """,
                (
                    json.dumps(final_skills, ensure_ascii=False),
                    json.dumps(bound_wiki_spaces, ensure_ascii=False),
                    agent_id,
                ),
            )
            await conn.commit()
        AgentProfileRepository.invalidate_cache() if hasattr(AgentProfileRepository, "invalidate_cache") else None
        return agent_id

    @staticmethod
    def _apply_managed_skill(
        cap_id: str,
        version: str,
        ent: dict[str, Any],
        meta: dict[str, Any],
        downloaded_path: Path | None,
        ver_dir: Path,
    ) -> str:
        from ...core.runtime_paths import get_writable_app_root
        from ...skills.skill_service import invalidate_skill_file_cache

        clean_name = re.sub(r"[^\w\-]", "", str(meta.get("skill_name") or cap_id).strip().lower())
        if not clean_name:
            clean_name = _safe_seg(cap_id).lower()

        if downloaded_path and downloaded_path.is_file():
            extracted_dir = ver_dir / "skill_files"
            _safe_extract_zip(downloaded_path, extracted_dir)
            managed_skills_dir = get_writable_app_root() / ".agenthub_managed" / ".managed_skills" / clean_name
            staging_dir = managed_skills_dir.parent / f".staging_{clean_name}_{int(time.time() * 1000)}"
            shutil.copytree(extracted_dir, staging_dir, dirs_exist_ok=True)
            backup_dir = managed_skills_dir.parent / f".bak_{clean_name}_{int(time.time() * 1000)}"
            try:
                if managed_skills_dir.exists():
                    os.replace(managed_skills_dir, backup_dir)
                os.replace(staging_dir, managed_skills_dir)
                if backup_dir.exists():
                    shutil.rmtree(backup_dir, ignore_errors=True)
            except Exception:
                if backup_dir.exists() and not managed_skills_dir.exists():
                    os.replace(backup_dir, managed_skills_dir)
                raise
            invalidate_skill_file_cache(managed_skills_dir / "SKILL.md")
            return clean_name

        # 若无二进制包，仅由元数据落盘安全 SKILL.md 规程
        managed_skills_dir = get_writable_app_root() / ".agenthub_managed" / ".managed_skills" / clean_name
        managed_skills_dir.mkdir(parents=True, exist_ok=True)
        skill_md = managed_skills_dir / "SKILL.md"
        sop = str(meta.get("sop_content") or ent.get("description") or "").strip()
        desc = str(meta.get("description") or ent.get("description") or "").strip()
        body = (
            f"---\nname: {clean_name}\ncommand: /{clean_name}\nversion: {version}\n"
            f"managed_by_master: true\ndescription: {desc}\n---\n\n{sop}\n"
        )
        skill_md.write_text(body, encoding="utf-8")
        invalidate_skill_file_cache(skill_md)
        return clean_name

    @staticmethod
    async def _apply_managed_kb(
        cap_id: str,
        version: str,
        ent: dict[str, Any],
        meta: dict[str, Any],
        downloaded_path: Path | None,
    ) -> str:
        kb_id = str(meta.get("kb_id") or f"kb_{_safe_seg(cap_id)}")
        if downloaded_path and downloaded_path.is_file():
            from ...kb.exchange import KBExchangeEngine

            res = await KBExchangeEngine.import_bundle(
                bundle_path=downloaded_path,
                conflict_strategy="backup_and_overwrite",
                target_kb_name=str(meta.get("kb_name") or ent.get("name") or kb_id),
            )
            kb_id = str(res.get("kb_id") or kb_id)

        async with db_manager.get_connection() as conn:
            await EdgeRepository.ensure_tables(conn)
            await conn.execute(
                """
                UPDATE knowledge_bases
                SET managed_by_master = 1, source_cap_id = ?, master_version = ?, is_published = 1
                WHERE kb_id = ?
                """,
                (cap_id, version, kb_id),
            )
            kb_row = await (
                await conn.execute("SELECT active_version FROM knowledge_bases WHERE kb_id = ? LIMIT 1", (kb_id,))
            ).fetchone()
            active_ver = str((kb_row["active_version"] if kb_row else "") or "v1.0.0")
            await conn.execute(
                """
                UPDATE kb_versions
                SET is_published = 1, status = 'published'
                WHERE kb_id = ? AND (version = ? OR version = 'v1.0.0')
                """,
                (kb_id, active_ver),
            )
            await conn.commit()
        return kb_id

    @staticmethod
    async def _apply_managed_wiki(
        cap_id: str,
        version: str,
        ent: dict[str, Any],
        meta: dict[str, Any],
        downloaded_path: Path | None,
        ver_dir: Path,
    ) -> str:
        from ...wiki.storage_manager import WikiStorageManager

        space_id = f"managed_{_safe_seg(cap_id)}"
        space_name = str(meta.get("name") or ent.get("name") or cap_id)
        desc = str(meta.get("description") or ent.get("description") or "")
        wiki_dir = ver_dir / "wiki_files"
        wiki_dir.mkdir(parents=True, exist_ok=True)

        if downloaded_path and downloaded_path.is_file():
            _safe_extract_zip(downloaded_path, wiki_dir)
            manifest_path = wiki_dir / "wiki_manifest.json"
            if manifest_path.is_file():
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                async with db_manager.get_connection() as conn:
                    await EdgeRepository.ensure_tables(conn)
                    await conn.execute(
                        """
                        INSERT INTO wiki_spaces (
                            wiki_space_id, name, description, root_dir_path,
                            auto_ingest_chat, managed_by_master, source_cap_id, master_version
                        ) VALUES (?, ?, ?, ?, 0, 1, ?, ?)
                        ON CONFLICT(wiki_space_id) DO UPDATE SET
                            name = excluded.name,
                            description = excluded.description,
                            root_dir_path = excluded.root_dir_path,
                            managed_by_master = 1,
                            source_cap_id = excluded.source_cap_id,
                            master_version = excluded.master_version,
                            updated_at = CURRENT_TIMESTAMP
                        """,
                        (space_id, f"[托管] {space_name}", desc, str(wiki_dir), cap_id, version),
                    )
                    for page in manifest.get("pages") or []:
                        slug = str(page.get("slug") or "")
                        arc = str(page.get("archive_file") or "")
                        md_file = (wiki_dir / arc).resolve()
                        if not slug or not md_file.is_relative_to(wiki_dir.resolve()) or not md_file.is_file():
                            continue
                        page_id = f"{space_id}_{_safe_seg(slug)}"
                        await conn.execute(
                            """
                            INSERT INTO wiki_pages (
                                page_id, wiki_space_id, slug, title, category_path, file_path,
                                authority_level, review_status, effective_date, summary_text
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'published', ?, ?)
                            ON CONFLICT(wiki_space_id, slug) DO UPDATE SET
                                title = excluded.title,
                                category_path = excluded.category_path,
                                file_path = excluded.file_path,
                                authority_level = excluded.authority_level,
                                effective_date = excluded.effective_date,
                                summary_text = excluded.summary_text,
                                updated_at = CURRENT_TIMESTAMP
                            """,
                            (
                                page_id,
                                space_id,
                                slug,
                                str(page.get("title") or slug),
                                str(page.get("category_path") or "未分类"),
                                str(md_file),
                                str(page.get("authority_level") or "official"),
                                str(page.get("effective_date") or ""),
                                str(page.get("summary_text") or ""),
                            ),
                        )
                    await conn.commit()
        WikiStorageManager.invalidate_cache() if hasattr(WikiStorageManager, "invalidate_cache") else None
        return space_id

    @staticmethod
    async def _apply_managed_schema(
        cap_id: str,
        version: str,
        ent: dict[str, Any],
        meta: dict[str, Any],
    ) -> str:
        from ...repository.schema_repository import SchemaProfileRepository

        profile_id = f"managed_{_safe_seg(cap_id)}"
        name = str(meta.get("name") or ent.get("name") or cap_id)
        desc = str(meta.get("description") or ent.get("description") or "")
        domain_prefix = str(meta.get("domain_prefix") or "")
        vault_entry = edge_secret_vault.get_secret(cap_id)
        sec = vault_entry.get("secret") if isinstance(vault_entry, dict) else {}
        if not isinstance(sec, dict):
            sec = {}
        target_db = str(meta.get("target_db") or sec.get("target_db") or "")
        # 非敏感服务地址可写入 schema_profiles 供状态回显，API Key 严格零落盘
        eff_ontology_url = str(sec.get("base_url") or sec.get("endpoint") or meta.get("ontology_base_url") or "").strip()

        async with db_manager.get_connection() as conn:
            await EdgeRepository.ensure_tables(conn)
            await conn.execute(
                """
                INSERT INTO schema_profiles (
                    id, name, description, domain_prefix, target_db,
                    ontology_base_url, ontology_api_key, is_active,
                    managed_by_master, source_cap_id, master_version
                ) VALUES (?, ?, ?, ?, ?, ?, '', 1, 1, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    description = excluded.description,
                    domain_prefix = excluded.domain_prefix,
                    target_db = excluded.target_db,
                    ontology_base_url = CASE
                        WHEN excluded.ontology_base_url != '' THEN excluded.ontology_base_url
                        ELSE schema_profiles.ontology_base_url
                    END,
                    ontology_api_key = '',
                    is_active = 1,
                    managed_by_master = 1,
                    source_cap_id = excluded.source_cap_id,
                    master_version = excluded.master_version,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (profile_id, f"[托管] {name}", desc, domain_prefix, target_db, eff_ontology_url, cap_id, version),
            )
            await conn.commit()

        entities = list(meta.get("entities") or [])
        relations = list(meta.get("relations") or [])
        if entities or relations:
            await SchemaProfileRepository.batch_import_parsed(
                profile_id=profile_id,
                entities=entities,
                relations=relations,
                replace_existing=True,
            )
        return profile_id

    @staticmethod
    def _build_managed_mcp_config(ent: dict[str, Any]) -> dict[str, Any] | None:
        meta = ent.get("sanitized_meta") if isinstance(ent.get("sanitized_meta"), dict) else {}
        cap_id = str(ent.get("cap_id") or "")
        srv_name = str(meta.get("server_name") or cap_id)
        vault_entry = edge_secret_vault.get_secret(cap_id)
        sec = vault_entry.get("secret") if isinstance(vault_entry, dict) else {}
        if not isinstance(sec, dict):
            sec = {}

        cfg: dict[str, Any] = {
            "_server_name": srv_name,
            "description": str(meta.get("description") or ent.get("description") or ""),
            "enabled": True,
        }
        remote_url = str(meta.get("url") or sec.get("url") or sec.get("base_url") or "").strip()
        if remote_url:
            cfg["url"] = remote_url
            cfg["transport"] = str(meta.get("transport") or sec.get("transport") or "http")
        elif meta.get("command"):
            cfg["command"] = str(meta.get("command"))
            cfg["args"] = list(meta.get("args") or [])
        else:
            return None

        merged_env = dict(meta.get("env") or {}) if isinstance(meta.get("env"), dict) else {}
        if isinstance(sec.get("env"), dict):
            merged_env.update(sec["env"])
        merged_headers: dict[str, Any] = (
            dict(sec["headers"]) if isinstance(sec.get("headers"), dict) else {}
        )
        if sec.get("api_key") and "Authorization" not in merged_headers:
            merged_headers["Authorization"] = f"Bearer {sec['api_key']}"
        if merged_headers:
            cfg["headers"] = merged_headers
        if merged_env:
            cfg["env"] = merged_env
        return cfg


capability_installer = CapabilityInstaller()
