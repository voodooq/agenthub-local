"""
主控端自托管二进制资产包仓库与 HTTP Range 断点续传服务（ArtifactStorageService）。
职责：
1. 流式接收开发端上传的 .ahkb / .ahskill / .ahwiki / .zip 归档包，严格强制单包大小上限与 SHA-256 完整性校验；
2. 提供授权边缘节点凭签名按 HTTP Range 断点续传下载；
3. 发布或迭代后按配额自动清理历史废弃版本大包，防止主控磁盘膨胀。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import HTTPException, UploadFile

from ...core.config import settings
from ...core.logging_config import logger
from ...repository.master_repository import MasterRepository

ALLOWED_ARTIFACT_EXTENSIONS: frozenset[str] = frozenset({".ahkb", ".ahskill", ".ahwiki", ".zip"})
DEFAULT_MAX_ARTIFACT_BYTES = 500 * 1024 * 1024  # 单包默认上限 500 MB
DEFAULT_KEEP_ARTIFACT_VERSIONS = 3
CHUNK_SIZE = 1024 * 1024  # 1 MB 流式块

_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def _get_max_artifact_bytes() -> int:
    raw = (os.getenv("MASTER_ARTIFACT_MAX_BYTES") or "").strip()
    if raw.isdigit() and int(raw) > 0:
        return int(raw)
    return DEFAULT_MAX_ARTIFACT_BYTES


def get_artifacts_root_dir() -> Path:
    """获取主控资产包本地根目录，确保目录存在。"""
    override = (os.getenv("MASTER_ARTIFACTS_DIR") or "").strip()
    root = Path(override) if override else (Path(settings.db_path).parent / "master_artifacts")
    root.mkdir(parents=True, exist_ok=True)
    return root.resolve()


def _sanitize_segment(raw: str, *, field_name: str) -> str:
    val = (raw or "").strip()
    if not val or ".." in val or "/" in val or "\\" in val or not _SAFE_SEGMENT_RE.match(val):
        raise HTTPException(status_code=400, detail=f"INVALID_{field_name.upper()}")
    return val


def _safe_filename(raw_name: str, default_ext: str = ".zip") -> str:
    base = Path(raw_name or f"bundle{default_ext}").name.strip()
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", base)
    ext = Path(cleaned).suffix.lower()
    if ext not in ALLOWED_ARTIFACT_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"UNSUPPORTED_ARTIFACT_EXT: 仅支持 {', '.join(sorted(ALLOWED_ARTIFACT_EXTENSIONS))}",
        )
    return cleaned or f"bundle{ext}"


def parse_range_header(range_header: str | None, total_size: int) -> tuple[int, int] | None:
    """解析标准 HTTP Range: bytes=start-end 请求头，非法范围抛出 416。"""
    if not range_header:
        return None
    raw = range_header.strip()
    if not raw.lower().startswith("bytes="):
        raise HTTPException(status_code=416, detail="INVALID_RANGE_UNIT")

    spec = raw[6:].strip()
    if "," in spec or "-" not in spec:
        raise HTTPException(status_code=416, detail="UNSUPPORTED_MULTI_RANGE")

    start_s, end_s = spec.split("-", 1)
    if total_size <= 0:
        raise HTTPException(status_code=416, detail="EMPTY_ARTIFACT_RANGE")

    if not start_s and not end_s:
        raise HTTPException(status_code=416, detail="EMPTY_RANGE_SPEC")

    if not start_s:
        # bytes=-N 表示末尾 N 字节
        try:
            suffix_len = int(end_s)
        except ValueError as exc:
            raise HTTPException(status_code=416, detail="INVALID_RANGE_SUFFIX") from exc
        if suffix_len <= 0:
            raise HTTPException(status_code=416, detail="INVALID_RANGE_SUFFIX")
        start = max(0, total_size - suffix_len)
        end = total_size - 1
        return start, end

    try:
        start = int(start_s)
        end = int(end_s) if end_s else (total_size - 1)
    except ValueError as exc:
        raise HTTPException(status_code=416, detail="INVALID_RANGE_BOUNDS") from exc

    if start < 0 or start >= total_size or end < start:
        raise HTTPException(
            status_code=416,
            detail="RANGE_NOT_SATISFIABLE",
            headers={"Content-Range": f"bytes */{total_size}"},
        )
    end = min(end, total_size - 1)
    return start, end


async def iter_file_range(path: Path, start: int, end: int, chunk_size: int = CHUNK_SIZE) -> AsyncIterator[bytes]:
    """异步分块读取本地文件指定字节闭区间 [start, end]。"""
    remaining = (end - start) + 1
    with path.open("rb") as fh:
        fh.seek(start)
        while remaining > 0:
            to_read = min(chunk_size, remaining)
            chunk = fh.read(to_read)
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


class ArtifactStorageService:
    """主控本地资产包直传、校验、Range 分发与磁盘配额清理服务。"""

    @staticmethod
    async def save_chunk_stream(
        *,
        cap_id: str,
        version: str,
        filename: str,
        chunk_iter: AsyncIterator[bytes],
        expected_sha256: str = "",
    ) -> dict[str, Any]:
        """将任意异步字节流安全写入版本隔离目录，强制校验体积上限与 SHA-256。"""
        safe_cap = _sanitize_segment(cap_id, field_name="cap_id")
        safe_ver = _sanitize_segment(version, field_name="version")
        safe_name = _safe_filename(filename or "artifact.zip")

        root = get_artifacts_root_dir()
        target_dir = (root / safe_cap / safe_ver).resolve()
        if not target_dir.is_relative_to(root):
            raise HTTPException(status_code=400, detail="INVALID_ARTIFACT_PATH")
        target_dir.mkdir(parents=True, exist_ok=True)

        target_path = (target_dir / safe_name).resolve()
        tmp_path = target_dir / f".{safe_name}.{int(time.time() * 1000)}.tmp"

        max_bytes = _get_max_artifact_bytes()
        hasher = hashlib.sha256()
        total_size = 0

        try:
            from starlette.requests import ClientDisconnect
        except ImportError:  # pragma: no cover
            ClientDisconnect = tuple()  # type: ignore[misc,assignment]

        try:
            with tmp_path.open("wb") as out:
                async for chunk in chunk_iter:
                    if not chunk:
                        continue
                    total_size += len(chunk)
                    if total_size > max_bytes:
                        raise HTTPException(
                            status_code=413,
                            detail=f"ARTIFACT_TOO_LARGE: 单包体积超过限制 ({max_bytes // (1024 * 1024)} MB)",
                        )
                    hasher.update(chunk)
                    out.write(chunk)

            if total_size == 0:
                raise HTTPException(status_code=400, detail="EMPTY_ARTIFACT_FILE")

            actual_sha = hasher.hexdigest().lower()
            expected_clean = (expected_sha256 or "").strip().lower()
            if expected_clean and actual_sha != expected_clean:
                raise HTTPException(
                    status_code=400,
                    detail=f"ARTIFACT_SHA256_MISMATCH: expected={expected_clean}, actual={actual_sha}",
                )

            # 清理同版本旧文件，保持版本目录仅存最新归档文件
            for old_item in target_dir.iterdir():
                if old_item != tmp_path and old_item.is_file() and not old_item.name.startswith("."):
                    try:
                        old_item.unlink()
                    except OSError:
                        pass

            os.replace(tmp_path, target_path)
        except ClientDisconnect as exc:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            raise HTTPException(
                status_code=400,
                detail="UPLOAD_STREAM_DISCONNECTED: 客户端上传连接在传输完成前中断，请检查网络代理后重试",
            ) from exc
        except Exception:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            raise

        oss_key = f"local://{safe_cap}/{safe_ver}/{safe_name}"
        logger.info(
            f"[MasterArtifact] 已保存托管资产包: cap={safe_cap}@{safe_ver}, size={total_size}, sha256={actual_sha[:12]}"
        )
        return {
            "oss_object_key": oss_key,
            "artifact_sha256": actual_sha,
            "artifact_size_bytes": total_size,
            "filename": safe_name,
        }

    @staticmethod
    def _cleanup_stale_multipart_dirs(mp_root: Path, max_age_seconds: float = 86400.0) -> None:
        """顺带清理超过 24 小时的未完成分片临时目录，防止孤儿分片占满磁盘。"""
        now = time.time()
        try:
            for item in mp_root.iterdir():
                if not item.is_dir():
                    continue
                try:
                    if now - item.stat().st_mtime > max_age_seconds:
                        shutil.rmtree(item, ignore_errors=True)
                except OSError:
                    pass
        except OSError:
            pass

    @classmethod
    async def save_artifact_part(
        cls,
        *,
        upload_id: str,
        node_id: str,
        cap_id: str,
        version: str,
        part_index: int,
        total_parts: int,
        filename: str,
        chunk_iter: AsyncIterator[bytes],
        expected_part_sha256: str = "",
    ) -> dict[str, Any]:
        """接收并幂等落盘单个资产包分片（支持单片重试与独立 SHA-256 校验）。"""
        safe_upload_id = _sanitize_segment(upload_id, field_name="upload_id")
        safe_cap = _sanitize_segment(cap_id, field_name="cap_id")
        safe_ver = _sanitize_segment(version, field_name="version")
        safe_name = _safe_filename(filename or "artifact.zip")
        if total_parts < 1 or total_parts > 5000:
            raise HTTPException(status_code=400, detail="INVALID_TOTAL_PARTS")
        if part_index < 0 or part_index >= total_parts:
            raise HTTPException(status_code=400, detail="INVALID_PART_INDEX")

        root = get_artifacts_root_dir()
        mp_root = (root / ".multipart").resolve()
        mp_root.mkdir(parents=True, exist_ok=True)
        cls._cleanup_stale_multipart_dirs(mp_root)

        upload_dir = (mp_root / safe_upload_id).resolve()
        if not upload_dir.is_relative_to(mp_root):
            raise HTTPException(status_code=400, detail="INVALID_UPLOAD_PATH")
        upload_dir.mkdir(parents=True, exist_ok=True)

        meta_file = upload_dir / "meta.json"
        if meta_file.is_file():
            try:
                meta = json.loads(meta_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                meta = {}
            if (
                meta.get("node_id") != node_id
                or meta.get("cap_id") != safe_cap
                or meta.get("version") != safe_ver
                or int(meta.get("total_parts") or 0) != total_parts
            ):
                raise HTTPException(status_code=409, detail="UPLOAD_SESSION_MISMATCH")
        else:
            meta_file.write_text(
                json.dumps(
                    {
                        "upload_id": safe_upload_id,
                        "node_id": node_id,
                        "cap_id": safe_cap,
                        "version": safe_ver,
                        "filename": safe_name,
                        "total_parts": total_parts,
                        "created_at": time.time(),
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

        part_path = upload_dir / f"part_{part_index:05d}"
        tmp_part = upload_dir / f".part_{part_index:05d}.{int(time.time() * 1000)}.tmp"
        max_bytes = _get_max_artifact_bytes()
        hasher = hashlib.sha256()
        part_size = 0

        try:
            from starlette.requests import ClientDisconnect
        except ImportError:  # pragma: no cover
            ClientDisconnect = tuple()  # type: ignore[misc,assignment]

        try:
            with tmp_part.open("wb") as out:
                async for chunk in chunk_iter:
                    if not chunk:
                        continue
                    part_size += len(chunk)
                    if part_size > max_bytes:
                        raise HTTPException(
                            status_code=413,
                            detail=f"ARTIFACT_TOO_LARGE: 分片体积超过限制 ({max_bytes // (1024 * 1024)} MB)",
                        )
                    hasher.update(chunk)
                    out.write(chunk)

            if part_size == 0:
                raise HTTPException(status_code=400, detail="EMPTY_ARTIFACT_PART")

            actual_part_sha = hasher.hexdigest().lower()
            expected_clean = (expected_part_sha256 or "").strip().lower()
            if expected_clean and actual_part_sha != expected_clean:
                raise HTTPException(
                    status_code=400,
                    detail=f"PART_SHA256_MISMATCH: part={part_index}, expected={expected_clean}, actual={actual_part_sha}",
                )

            os.replace(tmp_part, part_path)
        except ClientDisconnect as exc:
            tmp_part.unlink(missing_ok=True)
            raise HTTPException(
                status_code=400,
                detail="UPLOAD_STREAM_DISCONNECTED: 分片上传连接在传输完成前中断，请自动重试该分片",
            ) from exc
        except Exception:
            tmp_part.unlink(missing_ok=True)
            raise

        return {
            "upload_id": safe_upload_id,
            "part_index": part_index,
            "part_size": part_size,
            "part_sha256": actual_part_sha,
        }

    @classmethod
    async def complete_multipart_upload(
        cls,
        *,
        upload_id: str,
        node_id: str,
        cap_id: str,
        version: str,
        filename: str,
        total_parts: int,
        expected_sha256: str = "",
    ) -> dict[str, Any]:
        """校验分片完整性、流式合并至版本隔离仓库、验证整包 SHA-256 并清理分片缓存。"""
        safe_upload_id = _sanitize_segment(upload_id, field_name="upload_id")
        safe_cap = _sanitize_segment(cap_id, field_name="cap_id")
        safe_ver = _sanitize_segment(version, field_name="version")
        safe_name = _safe_filename(filename or "artifact.zip")

        root = get_artifacts_root_dir()
        mp_root = (root / ".multipart").resolve()
        upload_dir = (mp_root / safe_upload_id).resolve()
        if not upload_dir.is_relative_to(mp_root) or not upload_dir.is_dir():
            raise HTTPException(status_code=404, detail="UPLOAD_SESSION_NOT_FOUND")

        meta_file = upload_dir / "meta.json"
        if not meta_file.is_file():
            raise HTTPException(status_code=404, detail="UPLOAD_META_NOT_FOUND")
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=400, detail="UPLOAD_META_CORRUPTED") from exc

        if (
            meta.get("node_id") != node_id
            or meta.get("cap_id") != safe_cap
            or meta.get("version") != safe_ver
            or int(meta.get("total_parts") or 0) != total_parts
        ):
            raise HTTPException(status_code=409, detail="UPLOAD_SESSION_MISMATCH")

        part_paths: list[Path] = []
        for idx in range(total_parts):
            p = upload_dir / f"part_{idx:05d}"
            if not p.is_file():
                raise HTTPException(status_code=400, detail=f"UPLOAD_PART_MISSING: part_index={idx}")
            part_paths.append(p)

        target_dir = (root / safe_cap / safe_ver).resolve()
        if not target_dir.is_relative_to(root):
            raise HTTPException(status_code=400, detail="INVALID_ARTIFACT_PATH")
        target_dir.mkdir(parents=True, exist_ok=True)
        target_path = (target_dir / safe_name).resolve()
        tmp_merged = target_dir / f".{safe_name}.{int(time.time() * 1000)}.merge.tmp"

        max_bytes = _get_max_artifact_bytes()
        hasher = hashlib.sha256()
        total_size = 0
        try:
            with tmp_merged.open("wb") as out:
                for p in part_paths:
                    with p.open("rb") as pf:
                        while True:
                            buf = pf.read(CHUNK_SIZE)
                            if not buf:
                                break
                            total_size += len(buf)
                            if total_size > max_bytes:
                                raise HTTPException(
                                    status_code=413,
                                    detail=f"ARTIFACT_TOO_LARGE: 单包体积超过限制 ({max_bytes // (1024 * 1024)} MB)",
                                )
                            hasher.update(buf)
                            out.write(buf)

            if total_size == 0:
                raise HTTPException(status_code=400, detail="EMPTY_ARTIFACT_FILE")

            actual_sha = hasher.hexdigest().lower()
            expected_clean = (expected_sha256 or "").strip().lower()
            if expected_clean and actual_sha != expected_clean:
                raise HTTPException(
                    status_code=400,
                    detail=f"ARTIFACT_SHA256_MISMATCH: expected={expected_clean}, actual={actual_sha}",
                )

            for old_item in target_dir.iterdir():
                if old_item != tmp_merged and old_item.is_file() and not old_item.name.startswith("."):
                    try:
                        old_item.unlink()
                    except OSError:
                        pass

            os.replace(tmp_merged, target_path)
        except Exception:
            tmp_merged.unlink(missing_ok=True)
            raise

        shutil.rmtree(upload_dir, ignore_errors=True)
        oss_key = f"local://{safe_cap}/{safe_ver}/{safe_name}"
        logger.info(
            f"[MasterArtifact] 分片合并完成并落盘: cap={safe_cap}@{safe_ver}, parts={total_parts}, size={total_size}, sha256={actual_sha[:12]}"
        )
        return {
            "oss_object_key": oss_key,
            "artifact_sha256": actual_sha,
            "artifact_size_bytes": total_size,
            "filename": safe_name,
        }

    @classmethod
    async def save_uploaded_artifact(
        cls,
        *,
        cap_id: str,
        version: str,
        upload_file: UploadFile,
        expected_sha256: str = "",
    ) -> dict[str, Any]:
        async def _upload_iter() -> AsyncIterator[bytes]:
            while True:
                chunk = await upload_file.read(CHUNK_SIZE)
                if not chunk:
                    break
                yield chunk

        return await cls.save_chunk_stream(
            cap_id=cap_id,
            version=version,
            filename=upload_file.filename or "artifact.zip",
            chunk_iter=_upload_iter(),
            expected_sha256=expected_sha256,
        )

    @staticmethod
    def resolve_local_artifact_path(oss_object_key: str) -> Path | None:
        key = (oss_object_key or "").strip()
        if not key.startswith("local://"):
            return None
        rel = key[len("local://") :].lstrip("/")
        if not rel or ".." in rel:
            return None
        root = get_artifacts_root_dir()
        candidate = (root / rel).resolve()
        if not candidate.is_relative_to(root) or not candidate.is_file():
            return None
        return candidate

    @classmethod
    def copy_artifact_to_version(
        cls,
        *,
        cap_id: str,
        oss_object_key: str,
        target_version: str,
    ) -> str:
        """将刚上传的物理包复制到自动递增后的目标版本目录，避免与历史已发布版本包目录冲突。"""
        src = cls.resolve_local_artifact_path(oss_object_key)
        if not src or not src.is_file():
            return oss_object_key
        safe_cap = _sanitize_segment(cap_id, field_name="cap_id")
        safe_ver = _sanitize_segment(target_version, field_name="version")
        safe_name = _safe_filename(src.name or "artifact.zip")
        root = get_artifacts_root_dir()
        target_dir = (root / safe_cap / safe_ver).resolve()
        if not target_dir.is_relative_to(root):
            return oss_object_key
        target_dir.mkdir(parents=True, exist_ok=True)
        dst = (target_dir / safe_name).resolve()
        if dst != src:
            tmp_dst = target_dir / f".{safe_name}.{int(time.time() * 1000)}.copy.tmp"
            try:
                shutil.copy2(src, tmp_dst)
                os.replace(tmp_dst, dst)
            except Exception:
                tmp_dst.unlink(missing_ok=True)
                raise
        return f"local://{safe_cap}/{safe_ver}/{safe_name}"

    @staticmethod
    async def prune_old_artifacts(
        cap_id: str,
        *,
        keep_archived_count: int = DEFAULT_KEEP_ARTIFACT_VERSIONS,
    ) -> list[str]:
        """按配额清理指定能力超出保留窗口的历史废弃版本磁盘包，保留元信息快照。"""
        cap = await MasterRepository.get_capability(cap_id)
        if not cap:
            return []

        published_ver = str(cap.get("published_version") or "").strip()
        versions = list(cap.get("versions") or [])
        keep_set: set[str] = set()
        if published_ver:
            keep_set.add(published_ver)

        # 保留尚未发布的 DRAFT / TESTING 版本包，防止清理正在测试的包
        for v in versions:
            if str(v.get("status") or "") in ("DRAFT", "TESTING"):
                keep_set.add(str(v.get("version") or ""))

        # 额外保留最近 N 个历史已发布/归档版本用于快速回滚
        archived_seen = 0
        for v in versions:
            ver_str = str(v.get("version") or "").strip()
            if not ver_str or ver_str in keep_set:
                continue
            if archived_seen < max(0, keep_archived_count):
                keep_set.add(ver_str)
                archived_seen += 1

        root = get_artifacts_root_dir()
        cap_dir = (root / _sanitize_segment(cap_id, field_name="cap_id")).resolve()
        pruned_versions: list[str] = []

        for v in versions:
            ver_str = str(v.get("version") or "").strip()
            if not ver_str or ver_str in keep_set:
                continue
            oss_key = str(v.get("oss_object_key") or "").strip()
            if not oss_key.startswith("local://"):
                continue
            ver_dir = (cap_dir / _sanitize_segment(ver_str, field_name="version")).resolve()
            if ver_dir.is_relative_to(cap_dir) and ver_dir.exists():
                try:
                    shutil.rmtree(ver_dir, ignore_errors=True)
                    pruned_versions.append(ver_str)
                except OSError as exc:
                    logger.warning(f"[MasterArtifact] 清理废弃包目录失败 {ver_dir}: {exc}")

        if pruned_versions:
            await MasterRepository.mark_versions_artifact_pruned(cap_id, pruned_versions)
            logger.info(f"[MasterArtifact] 已按配额清理 {cap_id} 历史包: {pruned_versions}")
        return pruned_versions

    @staticmethod
    def delete_capability_artifacts(cap_id: str) -> None:
        """删除指定能力在主控磁盘仓库中的全部归档包目录。"""
        root = get_artifacts_root_dir()
        safe_cap = _sanitize_segment(cap_id, field_name="cap_id")
        cap_dir = (root / safe_cap).resolve()
        if cap_dir.is_relative_to(root) and cap_dir != root and cap_dir.exists():
            shutil.rmtree(cap_dir, ignore_errors=True)
            logger.info(f"[MasterArtifact] 已删除能力磁盘资产目录: {cap_id}")

    @staticmethod
    def delete_version_artifact(cap_id: str, version: str) -> None:
        """删除指定能力版本在主控磁盘仓库中的归档包目录。"""
        root = get_artifacts_root_dir()
        safe_cap = _sanitize_segment(cap_id, field_name="cap_id")
        safe_ver = _sanitize_segment(version, field_name="version")
        cap_dir = (root / safe_cap).resolve()
        ver_dir = (cap_dir / safe_ver).resolve()
        if ver_dir.is_relative_to(cap_dir) and ver_dir != cap_dir and ver_dir.exists():
            shutil.rmtree(ver_dir, ignore_errors=True)
            logger.info(f"[MasterArtifact] 已删除版本磁盘资产包: {cap_id}@{version}")


artifact_storage_service = ArtifactStorageService()

