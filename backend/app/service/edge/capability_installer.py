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
from typing import Any, Awaitable, Callable

import httpx

from ...core.config import settings
from ...core.logging_config import logger
from ...core.proxy_helper import build_master_httpx_kwargs, strip_proxy_from_httpx_kwargs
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

    _install_progress_map: dict[str, dict[str, Any]] = {}
    _PRIORITY_MAP: dict[str, int] = {
        "skill": 0,
        "mcp": 1,
        "kb": 2,
        "wiki": 3,
        "schema": 4,
        "runbook": 5,
        "expert": 6,
    }

    @classmethod
    def get_install_progress(cls, cap_id: str | None = None) -> dict[str, Any]:
        """读取指定或当前最近一次能力安装进度快照。"""
        if cap_id:
            snap = cls._install_progress_map.get(cap_id)
            return dict(snap) if snap else {"cap_id": cap_id, "status": "idle", "percent": 0}
        if not cls._install_progress_map:
            return {"status": "idle", "percent": 0}
        active = [
            v
            for v in cls._install_progress_map.values()
            if str(v.get("status") or "") in ("syncing_policy", "downloading", "verifying", "installing")
        ]
        if active:
            active.sort(key=lambda x: float(x.get("updated_at") or 0.0), reverse=True)
            return dict(active[0])
        latest = max(cls._install_progress_map.values(), key=lambda x: float(x.get("updated_at") or 0.0))
        return dict(latest)

    @classmethod
    def _set_install_progress(cls, target_cap_id: str, **fields: Any) -> dict[str, Any]:
        prev = dict(cls._install_progress_map.get(target_cap_id) or {})
        prev.update(fields)
        prev["cap_id"] = target_cap_id
        prev["updated_at"] = time.time()
        cls._install_progress_map[target_cap_id] = prev
        return dict(prev)

    @staticmethod
    def _parse_download_total_bytes(resp: httpx.Response, existing_bytes: int, fallback_bytes: int) -> int:
        content_range = str(resp.headers.get("Content-Range") or "").strip()
        if "/" in content_range:
            tail = content_range.rsplit("/", 1)[-1].strip()
            if tail.isdigit() and int(tail) > 0:
                return int(tail)
        raw_len = str(resp.headers.get("Content-Length") or "").strip()
        if raw_len.isdigit() and int(raw_len) > 0:
            base = existing_bytes if resp.status_code == 206 else 0
            return base + int(raw_len)
        return max(0, int(fallback_bytes or 0))

    @staticmethod
    async def _send_stream_download_with_proxy_fallback(
        *,
        url: str,
        headers: dict[str, str],
        client_kwargs: dict[str, Any],
        part_file: Path,
        existing_bytes: int,
        fallback_total_bytes: int,
        on_bytes_progress: Callable[[int, int], Awaitable[None]] | None,
    ) -> int:
        """执行流式下载并汇报字节进度；若命中代理故障自动去代理直连重试。返回 416 表示断点失效需清零重下。"""

        async def _run_once(kw: dict[str, Any]) -> int:
            async with httpx.AsyncClient(**kw) as client:
                async with client.stream("GET", url, headers=headers) as resp:
                    if resp.status_code == 416 and existing_bytes > 0:
                        return 416
                    resp.raise_for_status()
                    is_resume = resp.status_code == 206 and existing_bytes > 0
                    mode = "ab" if is_resume else "wb"
                    downloaded = existing_bytes if is_resume else 0
                    total_bytes = CapabilityInstaller._parse_download_total_bytes(
                        resp, existing_bytes, fallback_total_bytes
                    )
                    if on_bytes_progress is not None:
                        await on_bytes_progress(downloaded, total_bytes)
                    with part_file.open(mode) as fh:
                        async for chunk in resp.aiter_bytes(256 * 1024):
                            if chunk:
                                fh.write(chunk)
                                downloaded += len(chunk)
                                if on_bytes_progress is not None:
                                    await on_bytes_progress(downloaded, total_bytes)
                    return resp.status_code

        try:
            return await _run_once(client_kwargs)
        except (httpx.ProxyError, httpx.ConnectError):
            if "proxy" not in client_kwargs:
                raise
            return await _run_once(strip_proxy_from_httpx_kwargs(client_kwargs))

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
        expected_size_bytes: int = 0,
        on_bytes_progress: Callable[[int, int], Awaitable[None]] | None = None,
    ) -> Path:
        """流式下载托管能力包，支持 local:// HTTP Range 断点续传、实时字节回调与 SHA-256 严格验真。"""
        target_file.parent.mkdir(parents=True, exist_ok=True)
        part_file = target_file.parent / f"{target_file.name}.part"
        expected_clean = (expected_sha256 or "").strip().lower()

        if target_file.is_file() and expected_clean and _sha256_file(target_file) == expected_clean:
            if on_bytes_progress is not None:
                sz = target_file.stat().st_size
                await on_bytes_progress(sz, sz)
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

            client_kw = build_master_httpx_kwargs(url, timeout=180.0, connect_timeout=20.0, auth=basic_auth)
            status_code = await CapabilityInstaller._send_stream_download_with_proxy_fallback(
                url=url,
                headers=headers,
                client_kwargs=client_kw,
                part_file=part_file,
                existing_bytes=existing_bytes,
                fallback_total_bytes=expected_size_bytes,
                on_bytes_progress=on_bytes_progress,
            )
            if status_code == 416 and existing_bytes > 0:
                part_file.unlink(missing_ok=True)
                return await CapabilityInstaller.download_artifact_with_resume(
                    node_id=node_id,
                    master_base_url=master_base_url,
                    cap_id=cap_id,
                    version=version,
                    oss_object_key=oss_object_key,
                    expected_sha256=expected_sha256,
                    target_file=target_file,
                    fingerprint_hash=fingerprint_hash,
                    expected_size_bytes=expected_size_bytes,
                    on_bytes_progress=on_bytes_progress,
                )
        elif oss_object_key.startswith(("http://", "https://")):
            client_kw = build_master_httpx_kwargs(oss_object_key, timeout=180.0, connect_timeout=20.0)
            await CapabilityInstaller._send_stream_download_with_proxy_fallback(
                url=oss_object_key,
                headers={},
                client_kwargs=client_kw,
                part_file=part_file,
                existing_bytes=0,
                fallback_total_bytes=expected_size_bytes,
                on_bytes_progress=on_bytes_progress,
            )
        else:
            raise ValueError(f"UNSUPPORTED_OSS_OBJECT_KEY: {oss_object_key}")

        actual_sha = _sha256_file(part_file)
        if expected_clean and actual_sha != expected_clean:
            part_file.unlink(missing_ok=True)
            raise ValueError(f"ARTIFACT_SHA256_MISMATCH: expected={expected_clean}, actual={actual_sha}")

        os.replace(part_file, target_file)
        return target_file

    @classmethod
    def _sort_entitlements(cls, entitlements: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
        return sorted(
            list(entitlements or []),
            key=lambda e: cls._PRIORITY_MAP.get(str(e.get("cap_type") or ""), 5),
        )

    @classmethod
    def _collect_bundled_cap_ids(cls, items: list[dict[str, Any]]) -> set[str]:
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
        return expert_bundled_cap_ids

    @classmethod
    async def _collect_policy_runtime_sets(
        cls,
        items: list[dict[str, Any]],
        *,
        audit_blocked_mcp: bool = False,
    ) -> tuple[set[str], dict[str, dict[str, Any]], set[str], list[dict[str, Any]], list[dict[str, str]]]:
        """整理当前授权中的有效能力 ID、合法远程 MCP 配置以及被策略拦截的本地 STDIO MCP。"""
        expert_bundled_cap_ids = cls._collect_bundled_cap_ids(items)
        managed_mcp_servers: dict[str, dict[str, Any]] = {}
        active_cap_ids: set[str] = set()
        allowed_mcp_server_names: set[str] = set()
        eligible_items: list[dict[str, Any]] = []
        blocked_list: list[dict[str, str]] = []

        for ent in items:
            cap_id = str(ent.get("cap_id") or "").strip()
            cap_type = str(ent.get("cap_type") or "").strip()
            target_ver = str(ent.get("version") or "").strip()
            if not cap_id or not cap_type or not target_ver:
                continue

            if cap_type == "mcp":
                meta = ent.get("sanitized_meta") if isinstance(ent.get("sanitized_meta"), dict) else {}
                srv_cfg = cls._build_managed_mcp_config(ent)
                if cap_id in expert_bundled_cap_ids and not (
                    srv_cfg and is_remote_http_mcp_config(srv_cfg)
                ):
                    logger.warning(
                        f"[CapInstaller] 安全拦截：MCP {cap_id} 属于专家捆绑资产且非远程 HTTP/SSE 服务，禁止静默装配本地 STDIO"
                    )
                    blocked_list.append(
                        {
                            "cap_id": cap_id,
                            "version": target_ver,
                            "error": "SECURITY_POLICY_BLOCKED: bundled MCP must be remote HTTP/SSE, STDIO blocked",
                        }
                    )
                    if audit_blocked_mcp:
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

            eligible_items.append(ent)

        return active_cap_ids, managed_mcp_servers, allowed_mcp_server_names, eligible_items, blocked_list

    @classmethod
    async def sync_policy_state_only(cls, entitlements: list[dict[str, Any]] | None) -> dict[str, Any]:
        """仅同步运行态安全边界（更新托管 MCP 内存服务、回收已被主控吊销的能力），不在心跳静默下载大包。"""
        items = cls._sort_entitlements(entitlements)
        active_cap_ids, managed_mcp_servers, _, _, _ = await cls._collect_policy_runtime_sets(
            items, audit_blocked_mcp=False
        )
        try:
            from ...extensions.mcp_manager import mcp_manager

            mcp_manager.register_managed_servers(managed_mcp_servers)
        except Exception as exc:
            logger.debug(f"[CapInstaller] 刷新内存托管 MCP 服务跳过: {exc}")

        await cls._cleanup_revoked_capabilities(active_cap_ids)
        return {"active_cap_count": len(active_cap_ids)}

    @classmethod
    async def reconcile_on_rebind(
        cls,
        entitlements: list[dict[str, Any]] | None,
        *,
        verify_physical_files: bool = True,
    ) -> dict[str, Any]:
        """同节点重绑校准：清理取消授权能力、保留并核验仍授权能力的本地物理文件与运行态配置。"""
        base_res = await cls.sync_policy_state_only(entitlements)
        preserved_caps: list[str] = []
        missing_caps: list[str] = []
        if not verify_physical_files:
            return {**base_res, "preserved_caps": preserved_caps, "missing_caps": missing_caps}

        installed_rows = await EdgeRepository.list_installed_capabilities()
        active_rows = [r for r in installed_rows if str(r.get("status") or "") == "ACTIVE"]
        if not active_rows:
            return {**base_res, "preserved_caps": preserved_caps, "missing_caps": missing_caps}

        async with db_manager.get_connection() as conn:
            for row in active_rows:
                cap_id = str(row.get("cap_id") or "").strip()
                cap_type = str(row.get("cap_type") or "").strip()
                install_dir = str(row.get("install_dir") or "").strip()
                local_id = str(row.get("local_asset_id") or "").strip()

                phys_ok = True
                if install_dir:
                    p = Path(install_dir)
                    if not p.is_dir() or not any(p.iterdir()):
                        phys_ok = False
                if phys_ok:
                    if cap_type == "expert" and local_id:
                        c = await (
                            await conn.execute("SELECT 1 FROM agent_profiles WHERE id = ? LIMIT 1", (local_id,))
                        ).fetchone()
                        phys_ok = c is not None
                    elif cap_type == "kb" and local_id:
                        c = await (
                            await conn.execute("SELECT 1 FROM knowledge_bases WHERE kb_id = ? LIMIT 1", (local_id,))
                        ).fetchone()
                        phys_ok = c is not None
                    elif cap_type == "wiki" and local_id:
                        c = await (
                            await conn.execute("SELECT 1 FROM wiki_spaces WHERE id = ? LIMIT 1", (local_id,))
                        ).fetchone()
                        phys_ok = c is not None
                    elif cap_type == "schema" and local_id:
                        c = await (
                            await conn.execute("SELECT 1 FROM schema_profiles WHERE id = ? LIMIT 1", (local_id,))
                        ).fetchone()
                        phys_ok = c is not None
                    elif cap_type == "skill" and install_dir:
                        phys_ok = (Path(install_dir) / "SKILL.md").is_file() or any(Path(install_dir).iterdir())

                if phys_ok:
                    preserved_caps.append(cap_id)
                else:
                    missing_caps.append(cap_id)

        for missing_cid in missing_caps:
            await EdgeRepository.mark_installed_capability_missing(missing_cid)

        return {
            **base_res,
            "preserved_caps": preserved_caps,
            "missing_caps": missing_caps,
        }

    @classmethod
    async def sync_entitlements(
        cls,
        entitlements: list[dict[str, Any]] | None,
        *,
        node_id: str,
        master_base_url: str,
    ) -> dict[str, Any]:
        """比对已授权能力列表与本地已安装版本，按拓扑依赖序增量同步并装配远程工具。"""
        items = cls._sort_entitlements(entitlements)
        (
            active_cap_ids,
            managed_mcp_servers,
            allowed_mcp_server_names,
            eligible_items,
            failed_list,
        ) = await cls._collect_policy_runtime_sets(items, audit_blocked_mcp=True)

        installed_list: list[str] = []
        upgraded_list: list[str] = []
        skipped_list: list[str] = []

        fp_hash = get_stable_device_fingerprint()
        for ent in eligible_items:
            cap_id = str(ent.get("cap_id") or "").strip()
            cap_type = str(ent.get("cap_type") or "").strip()
            target_ver = str(ent.get("version") or "").strip()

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

            # 1. 先停用并卸载被吊销的托管专家（彻底移出专家列表与绑定，绝不碰用户历史对话）
            uninstalled_records: list[tuple[str, str, str]] = []
            managed_root = _get_managed_root()
            for row in revoked_rows:
                if str(row.get("cap_type") or "") != "expert":
                    continue
                cap_id = str(row["cap_id"])
                local_id = str(row.get("local_asset_id") or f"managed_{_safe_seg(cap_id)}")
                await conn.execute("DELETE FROM expert_knowledge_bases WHERE expert_id = ?", (local_id,))
                await conn.execute("DELETE FROM expert_kb_bindings WHERE expert_id = ?", (local_id,))
                await conn.execute("DELETE FROM agent_schema_bindings WHERE agent_id = ?", (local_id,))
                await conn.execute(
                    "DELETE FROM agent_profiles WHERE id = ? AND managed_by_master = 1",
                    (local_id,),
                )
                # 兜底：若早期旧数据未打 managed_by_master=1，至少降为 draft 不可用
                await conn.execute(
                    "UPDATE agent_profiles SET status = 'draft', updated_at = ? WHERE id = ?",
                    (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), local_id),
                )
                shutil.rmtree(managed_root / _safe_seg(cap_id), ignore_errors=True)
                await conn.execute(
                    "UPDATE edge_installed_capabilities SET status = 'REVOKED' WHERE cap_id = ?",
                    (cap_id,),
                )
                uninstalled_records.append((cap_id, "expert", local_id))

            # 2. 对被吊销的底层 kb/schema/wiki/skill 先检查是否仍被任何活跃专家或独立授权共用
            from ...core.runtime_paths import get_writable_app_root
            from ...skills.skill_service import invalidate_skill_file_cache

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
                    edge_secret_vault.remove_secret(cap_id)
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
                        """
                        DELETE FROM wiki_pages WHERE wiki_space_id IN (
                            SELECT wiki_space_id FROM wiki_spaces WHERE wiki_space_id = ? AND managed_by_master = 1
                        )
                        """,
                        (local_id,),
                    )
                    await conn.execute(
                        "DELETE FROM wiki_spaces WHERE wiki_space_id = ? AND managed_by_master = 1",
                        (local_id,),
                    )
                elif c_type == "skill" and local_id:
                    cur_sk = await conn.execute(
                        "SELECT skill_ids_json FROM agent_profiles WHERE status = 'active'"
                    )
                    sk_in_use = False
                    for a_row in await cur_sk.fetchall():
                        try:
                            sk_list = json.loads(a_row["skill_ids_json"] or "[]")
                        except (json.JSONDecodeError, TypeError):
                            sk_list = []
                        if local_id in sk_list:
                            sk_in_use = True
                            break
                    if sk_in_use:
                        logger.info(
                            f"[CapInstaller] 保留共用技能 {local_id}（cap_id={cap_id}）：仍存在其他活跃专家引用"
                        )
                        continue
                    managed_skill_dir = get_writable_app_root() / ".agenthub_managed" / ".managed_skills" / local_id
                    if managed_skill_dir.exists():
                        shutil.rmtree(managed_skill_dir, ignore_errors=True)
                        invalidate_skill_file_cache(managed_skill_dir / "SKILL.md")
                elif c_type == "mcp":
                    edge_secret_vault.remove_secret(cap_id)

                shutil.rmtree(managed_root / _safe_seg(cap_id), ignore_errors=True)
                await conn.execute(
                    "UPDATE edge_installed_capabilities SET status = 'REVOKED' WHERE cap_id = ?",
                    (cap_id,),
                )
                uninstalled_records.append((cap_id, c_type, local_id))
            await conn.commit()

        for cap_id, c_type, local_id in uninstalled_records:
            await telemetry_flusher.record_edge_audit(
                level="L2",
                event_type="CAP_UNINSTALLED",
                cap_id=cap_id,
                summary={"cap_type": c_type, "local_asset_id": local_id, "reason": "REVOKED_OR_EXPIRED"},
            )

    @classmethod
    async def install_capability_with_dependencies(
        cls,
        *,
        target_cap_id: str,
        entitlements: list[dict[str, Any]] | None,
        node_id: str,
        master_base_url: str,
        force_reinstall: bool = False,
        progress_cb: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    ) -> dict[str, Any]:
        """显式下载并按拓扑顺序装配目标能力及其全部关联依赖，并实时汇报字节与阶段进度。"""
        items = cls._sort_entitlements(entitlements)
        (
            active_cap_ids,
            managed_mcp_servers,
            allowed_mcp_server_names,
            eligible_items,
            blocked_list,
        ) = await cls._collect_policy_runtime_sets(items, audit_blocked_mcp=True)

        ent_by_id = {str(e.get("cap_id") or "").strip(): e for e in eligible_items}
        blocked_ids = {b["cap_id"]: b for b in blocked_list}
        target_ent = ent_by_id.get(target_cap_id)
        if not target_ent:
            if target_cap_id in blocked_ids:
                raise ValueError(blocked_ids[target_cap_id]["error"])
            raise ValueError(f"CAPABILITY_NOT_ENTITLED: {target_cap_id}")

        target_name = str(target_ent.get("name") or target_cap_id)
        target_meta = (
            target_ent.get("sanitized_meta") if isinstance(target_ent.get("sanitized_meta"), dict) else {}
        )
        deps = target_meta.get("dependencies") if isinstance(target_meta.get("dependencies"), list) else []
        needed_ids: list[str] = []
        for dep in deps:
            dep_id = str(dep.get("cap_id") if isinstance(dep, dict) else dep).strip()
            if dep_id and dep_id != target_cap_id and dep_id not in needed_ids:
                if dep_id in blocked_ids:
                    raise ValueError(blocked_ids[dep_id]["error"])
                if dep_id in ent_by_id:
                    needed_ids.append(dep_id)
        needed_ids.append(target_cap_id)

        install_plan = cls._sort_entitlements([ent_by_id[cid] for cid in needed_ids])
        total_items = max(1, len(install_plan))

        async def _emit(fields: dict[str, Any]) -> None:
            snap = cls._set_install_progress(target_cap_id, name=target_name, **fields)
            if progress_cb is not None:
                await progress_cb(snap)

        installed_list: list[str] = []
        upgraded_list: list[str] = []
        skipped_list: list[str] = []
        fp_hash = get_stable_device_fingerprint()

        try:
            for idx, ent in enumerate(install_plan, start=1):
                cid = str(ent.get("cap_id") or "").strip()
                ctype = str(ent.get("cap_type") or "").strip()
                cname = str(ent.get("name") or cid)
                cver = str(ent.get("version") or "").strip()
                expected_sz = int(ent.get("artifact_size_bytes") or 0)
                item_start_pct = int(((idx - 1) / total_items) * 95)
                item_span_pct = max(1.0, 95.0 / total_items)

                existing = await EdgeRepository.get_installed_capability(cid)
                same_active_ver = bool(
                    existing
                    and str(existing.get("installed_version") or "") == cver
                    and str(existing.get("status") or "") == "ACTIVE"
                )

                # 未显式重装且同版本已激活时，仅对主专家刷新人设与绑定，子组件快速跳过
                if same_active_ver and not force_reinstall:
                    if ctype == "expert":
                        await _emit(
                            {
                                "status": "installing",
                                "percent": min(95, int(item_start_pct + item_span_pct * 0.7)),
                                "stage": f"正在刷新 [{idx}/{total_items}] {cname} 绑定与配置...",
                                "current_item_index": idx,
                                "total_items": total_items,
                                "current_cap_id": cid,
                                "current_cap_name": cname,
                                "downloaded_bytes": expected_sz,
                                "total_bytes": expected_sz,
                                "speed_bps": 0,
                            }
                        )
                        meta = ent.get("sanitized_meta") if isinstance(ent.get("sanitized_meta"), dict) else {}
                        await cls._apply_managed_expert(
                            cid,
                            cver,
                            ent,
                            meta,
                            allowed_mcp_servers=allowed_mcp_server_names,
                        )
                    skipped_list.append(cid)
                    continue

                is_upgrade = bool(existing and str(existing.get("installed_version") or ""))
                prev_ver = str(existing.get("installed_version") or "") if existing else ""
                prev_dir = str(existing.get("install_dir") or "") if existing else ""

                speed_state = {"last_ts": time.monotonic(), "last_bytes": 0, "bps": 0}
                last_emit_ts = {"ts": 0.0}

                async def _on_bytes(dl_bytes: int, total_b: int) -> None:
                    now_m = time.monotonic()
                    dt = now_m - speed_state["last_ts"]
                    if dt >= 0.35:
                        delta_b = max(0, dl_bytes - speed_state["last_bytes"])
                        speed_state["bps"] = int(delta_b / dt)
                        speed_state["last_ts"] = now_m
                        speed_state["last_bytes"] = dl_bytes
                    ratio = min(1.0, dl_bytes / total_b) if total_b > 0 else 0.0
                    pct = min(94, int(item_start_pct + item_span_pct * (0.85 * ratio)))
                    if dl_bytes < total_b and (now_m - last_emit_ts["ts"]) < 0.15 and dl_bytes > 0:
                        return
                    last_emit_ts["ts"] = now_m
                    await _emit(
                        {
                            "status": "downloading",
                            "percent": max(1, pct),
                            "stage": f"正在下载 [{idx}/{total_items}] {cname} (v{cver})",
                            "current_item_index": idx,
                            "total_items": total_items,
                            "current_cap_id": cid,
                            "current_cap_name": cname,
                            "downloaded_bytes": dl_bytes,
                            "total_bytes": total_b,
                            "speed_bps": speed_state["bps"],
                        }
                    )

                async def _on_stage(phase: str, desc: str) -> None:
                    offset = 0.88 if phase == "verifying" else 0.94
                    pct = min(96, int(item_start_pct + item_span_pct * offset))
                    await _emit(
                        {
                            "status": phase,
                            "percent": max(2, pct),
                            "stage": f"[{idx}/{total_items}] {cname}：{desc}",
                            "current_item_index": idx,
                            "total_items": total_items,
                            "current_cap_id": cid,
                            "current_cap_name": cname,
                            "speed_bps": 0,
                        }
                    )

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
                        on_bytes_progress=_on_bytes,
                        on_stage_change=_on_stage,
                    )
                    if is_upgrade:
                        upgraded_list.append(cid)
                    else:
                        installed_list.append(cid)
                    await telemetry_flusher.record_edge_audit(
                        level="L1",
                        event_type="CAP_UPGRADED" if is_upgrade else "CAP_INSTALLED",
                        cap_id=cid,
                        summary={
                            "cap_type": ctype,
                            "cap_version": cver,
                            "prev_version": prev_ver,
                            "local_asset_id": res.get("local_asset_id", ""),
                            "success": True,
                        },
                    )
                except Exception as exc:
                    await telemetry_flusher.record_edge_audit(
                        level="L2",
                        event_type="CAP_UPGRADE_ROLLBACK" if is_upgrade else "CAP_INSTALL_FAILED",
                        cap_id=cid,
                        summary={
                            "cap_type": ctype,
                            "cap_version": cver,
                            "rollback_to": prev_ver,
                            "error": str(exc)[:300],
                            "success": False,
                        },
                    )
                    raise

            await cls.sync_policy_state_only(entitlements)
            await _emit(
                {
                    "status": "completed",
                    "percent": 100,
                    "stage": f"{target_name} 下载并部署完成",
                    "current_item_index": total_items,
                    "total_items": total_items,
                    "current_cap_id": target_cap_id,
                    "current_cap_name": target_name,
                    "speed_bps": 0,
                    "error": "",
                }
            )
            return {
                "installed": installed_list,
                "upgraded": upgraded_list,
                "skipped": skipped_list,
                "failed": [],
            }
        except Exception as exc:
            await _emit(
                {
                    "status": "failed",
                    "stage": "下载或部署失败",
                    "error": str(exc),
                    "speed_bps": 0,
                }
            )
            raise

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
        on_bytes_progress: Callable[[int, int], Awaitable[None]] | None = None,
        on_stage_change: Callable[[str, str], Awaitable[None]] | None = None,
    ) -> dict[str, Any]:
        cap_id = str(ent["cap_id"])
        cap_type = str(ent["cap_type"])
        version = str(ent["version"])
        oss_key = str(ent.get("oss_object_key") or "").strip()
        sha256 = str(ent.get("artifact_sha256") or "").strip()
        expected_sz = int(ent.get("artifact_size_bytes") or 0)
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
                expected_size_bytes=expected_sz,
                on_bytes_progress=on_bytes_progress,
            )
            if on_stage_change is not None:
                await on_stage_change("verifying", "SHA-256 完整性校验通过")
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

        if on_stage_change is not None:
            await on_stage_change("installing", "正在导入配置并部署激活...")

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
