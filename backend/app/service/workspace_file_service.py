"""工作区文件树与代码编辑服务层。

负责 IDE 模式下工作区/沙盒物理目录的安全浏览、UTF-8 编码保真读写、
新建/重命名/删除与 mtime 乐观并发冲突校验，兼容 Windows 盘符与软链接隔离。
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from ..repository.workspace_repository import WorkspaceRepository

# 默认在文件树中忽略的依赖/构建缓存目录
IGNORED_TREE_NAMES: frozenset[str] = frozenset(
    {
        "node_modules",
        "__pycache__",
        ".git",
        ".venv",
        "venv",
        ".next",
        ".pytest_cache",
        ".mypy_cache",
        "dist",
        "build",
    }
)

MAX_EDITABLE_FILE_BYTES = 2 * 1024 * 1024  # 2 MB
MAX_TREE_ENTRIES = 500

_EXT_LANGUAGE_MAP: dict[str, str] = {
    ".py": "python",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".json": "json",
    ".md": "markdown",
    ".markdown": "markdown",
    ".html": "html",
    ".htm": "html",
    ".css": "css",
    ".scss": "scss",
    ".less": "less",
    ".sql": "sql",
    ".yml": "yaml",
    ".yaml": "yaml",
    ".toml": "ini",
    ".ini": "ini",
    ".cfg": "ini",
    ".env": "ini",
    ".sh": "shell",
    ".bash": "shell",
    ".ps1": "powershell",
    ".bat": "bat",
    ".cmd": "bat",
    ".rs": "rust",
    ".go": "go",
    ".java": "java",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".hpp": "cpp",
    ".xml": "xml",
    ".svg": "xml",
    ".txt": "plaintext",
    ".log": "plaintext",
}


def _infer_monaco_language(file_path: Path) -> str:
    name_low = file_path.name.lower()
    if name_low == "dockerfile":
        return "dockerfile"
    return _EXT_LANGUAGE_MAP.get(file_path.suffix.lower(), "plaintext")


def _normalize_rel_parts(rel_path: str) -> Path:
    clean = (rel_path or "").replace("\\", "/").strip().lstrip("/")
    if not clean or clean == ".":
        return Path(".")
    parts = [p for p in clean.split("/") if p and p != "."]
    if any(p == ".." for p in parts):
        raise PermissionError("非法路径：禁止使用 '..' 跨出工作区沙盒")
    return Path(*parts) if parts else Path(".")


def _is_within_root(resolved_root: Path, resolved_target: Path) -> bool:
    """兼容 Windows 大小写盘符的沙盒归属判断。"""
    try:
        resolved_target.relative_to(resolved_root)
        return True
    except ValueError:
        pass
    norm_root = os.path.normcase(str(resolved_root))
    norm_target = os.path.normcase(str(resolved_target))
    if norm_target == norm_root:
        return True
    sep = os.sep
    root_prefix = norm_root if norm_root.endswith(sep) else norm_root + sep
    return norm_target.startswith(root_prefix)


def _to_posix_rel(resolved_root: Path, target: Path) -> str:
    try:
        rel = target.relative_to(resolved_root)
        s = rel.as_posix()
        return "" if s == "." else s
    except ValueError:
        return target.name


def _validate_utf8_editable(raw_bytes: bytes) -> tuple[bool, bool, str | None]:
    """校验字节流是否可安全作为 UTF-8 文本编辑。

    Returns:
        (is_editable, is_binary, warning_reason)
    """
    if len(raw_bytes) > MAX_EDITABLE_FILE_BYTES:
        return False, False, "文件超过 2 MB 上限，已设为只读以保护内存与磁盘安全"
    if b"\x00" in raw_bytes[:8192] or b"\x00" in raw_bytes:
        return False, True, "检测到二进制文件，暂不支持文本编辑"
    try:
        raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return False, False, "非 UTF-8 编码文本文件，为防止保存造成乱码已设为只读"
    return True, False, None


class WorkspaceFileService:
    """工作区目录树与代码文件读写服务。"""

    @staticmethod
    async def resolve_workspace_root(ws_id: str) -> Path:
        ws = await WorkspaceRepository.get_by_id(ws_id)
        if not ws:
            raise FileNotFoundError(f"工作区不存在: {ws_id}")
        root = Path(str(ws["root_path"])).resolve()
        if not root.exists() or not root.is_dir():
            raise FileNotFoundError(f"工作区物理目录不存在或不可访问: {root}")
        return root

    @staticmethod
    def resolve_safe_path(
        root: Path,
        rel_path: str,
        *,
        allow_root: bool = False,
        follow_final_symlink: bool = True,
    ) -> tuple[Path, Path]:
        """解析并校验路径位于工作区沙盒之内。

        Returns:
            (resolved_root, target_path)
        """
        resolved_root = root.resolve()
        rel_obj = _normalize_rel_parts(rel_path)
        if rel_obj == Path("."):
            if not allow_root:
                raise PermissionError("不允许直接对工作区根目录执行该操作")
            return resolved_root, resolved_root

        candidate = resolved_root / rel_obj
        if not follow_final_symlink and candidate.is_symlink():
            # 对于软链接删除等操作，只校验其父目录归属沙盒
            resolved_parent = candidate.parent.resolve()
            if not _is_within_root(resolved_root, resolved_parent):
                raise PermissionError("越权路径：软链接父目录超出工作区沙盒")
            return resolved_root, candidate

        resolved_target = candidate.resolve()
        if not _is_within_root(resolved_root, resolved_target):
            raise PermissionError("越权路径：目标路径（含软链接）超出工作区沙盒")
        if not allow_root and os.path.normcase(str(resolved_target)) == os.path.normcase(str(resolved_root)):
            raise PermissionError("不允许直接对工作区根目录执行该操作")
        return resolved_root, resolved_target

    @classmethod
    async def list_tree(
        cls,
        ws_id: str,
        rel_path: str = "",
        *,
        show_hidden: bool = False,
    ) -> dict[str, Any]:
        root = await cls.resolve_workspace_root(ws_id)
        resolved_root, target_dir = cls.resolve_safe_path(root, rel_path, allow_root=True)
        if not target_dir.exists() or not target_dir.is_dir():
            raise FileNotFoundError(f"目录不存在: {rel_path or '.'}")

        dirs: list[dict[str, Any]] = []
        files: list[dict[str, Any]] = []
        try:
            entries = list(target_dir.iterdir())
        except OSError as exc:
            raise PermissionError(f"无法读取目录: {exc}") from exc

        for entry in entries:
            name = entry.name
            if not show_hidden and name.startswith(".") and name not in (".env.example", ".gitignore"):
                continue
            if name in IGNORED_TREE_NAMES:
                continue

            # 过滤指向沙盒外的软链接（以及死链）
            try:
                resolved_entry = entry.resolve(strict=True)
            except OSError:
                continue
            if not _is_within_root(resolved_root, resolved_entry):
                continue

            try:
                st = resolved_entry.stat()
            except OSError:
                continue

            entry_rel = _to_posix_rel(resolved_root, target_dir / name)
            item = {
                "name": name,
                "rel_path": entry_rel,
                "type": "dir" if resolved_entry.is_dir() else "file",
                "size": 0 if resolved_entry.is_dir() else int(st.st_size),
                "mtime": float(st.st_mtime),
            }
            if item["type"] == "dir":
                dirs.append(item)
            else:
                files.append(item)

        dirs.sort(key=lambda x: x["name"].lower())
        files.sort(key=lambda x: x["name"].lower())
        combined = (dirs + files)[:MAX_TREE_ENTRIES]
        return {
            "workspace_id": ws_id,
            "root_path": str(resolved_root),
            "rel_path": _to_posix_rel(resolved_root, target_dir),
            "entries": combined,
            "truncated": len(dirs) + len(files) > MAX_TREE_ENTRIES,
        }

    @classmethod
    async def read_file(cls, ws_id: str, rel_path: str) -> dict[str, Any]:
        root = await cls.resolve_workspace_root(ws_id)
        resolved_root, target_file = cls.resolve_safe_path(root, rel_path, allow_root=False)
        if not target_file.exists() or not target_file.is_file():
            raise FileNotFoundError(f"文件不存在: {rel_path}")

        st = target_file.stat()
        file_size = int(st.st_size)
        norm_rel = _to_posix_rel(resolved_root, target_file)
        lang = _infer_monaco_language(target_file)

        if file_size > MAX_EDITABLE_FILE_BYTES:
            return {
                "rel_path": norm_rel,
                "content": "",
                "mtime": float(st.st_mtime),
                "size": file_size,
                "language": lang,
                "readonly": True,
                "is_binary": False,
                "encoding_warning": "文件超过 2 MB 上限，已设为只读（不支持在线编辑）",
            }

        raw_bytes = target_file.read_bytes()
        editable, is_binary, warning = _validate_utf8_editable(raw_bytes)
        if is_binary:
            return {
                "rel_path": norm_rel,
                "content": "",
                "mtime": float(st.st_mtime),
                "size": file_size,
                "language": lang,
                "readonly": True,
                "is_binary": True,
                "encoding_warning": warning,
            }

        if not editable:
            # 非 UTF-8 编码文本：只读预览，绝不写回
            preview_text = raw_bytes.decode("utf-8", errors="replace")
            return {
                "rel_path": norm_rel,
                "content": preview_text,
                "mtime": float(st.st_mtime),
                "size": file_size,
                "language": lang,
                "readonly": True,
                "is_binary": False,
                "encoding_warning": warning,
            }

        # 使用 newline="" 原样保留文件中的 LF / CRLF 换行符
        with open(target_file, "r", encoding="utf-8", newline="") as fp:
            text_content = fp.read()

        return {
            "rel_path": norm_rel,
            "content": text_content,
            "mtime": float(st.st_mtime),
            "size": file_size,
            "language": lang,
            "readonly": False,
            "is_binary": False,
            "encoding_warning": None,
        }

    @classmethod
    async def save_file(
        cls,
        ws_id: str,
        rel_path: str,
        content: str,
        expected_mtime: float | None = None,
    ) -> dict[str, Any]:
        root = await cls.resolve_workspace_root(ws_id)
        resolved_root, target_file = cls.resolve_safe_path(root, rel_path, allow_root=False)
        norm_rel = _to_posix_rel(resolved_root, target_file)

        if target_file.exists():
            if not target_file.is_file():
                raise ValueError("目标路径不是普通文件，无法写入")

            # 二次校验：防止对非 UTF-8 或二进制文件强行覆盖写坏
            existing_bytes = target_file.read_bytes()
            editable, _, warning = _validate_utf8_editable(existing_bytes)
            if not editable:
                raise ValueError(warning or "只读或非 UTF-8 文件禁止保存覆盖")

            if expected_mtime is not None:
                cur_mtime = float(target_file.stat().st_mtime)
                if abs(cur_mtime - float(expected_mtime)) > 1e-3:
                    raise FileExistsError(
                        f"文件已被外部或 Agent 修改（expected_mtime={expected_mtime}, current_mtime={cur_mtime}）"
                    )
        else:
            target_file.parent.mkdir(parents=True, exist_ok=True)

        # 使用 newline="" 精确保留前端编辑器传入的原有 LF / CRLF 换行符
        with open(target_file, "w", encoding="utf-8", newline="") as fp:
            fp.write(content)

        new_st = target_file.stat()
        return {
            "rel_path": norm_rel,
            "mtime": float(new_st.st_mtime),
            "size": int(new_st.st_size),
        }

    @classmethod
    async def create_entry(
        cls,
        ws_id: str,
        rel_path: str,
        entry_type: str,
        content: str = "",
    ) -> dict[str, Any]:
        if entry_type not in ("file", "dir"):
            raise ValueError("entry_type 仅支持 'file' 或 'dir'")

        root = await cls.resolve_workspace_root(ws_id)
        resolved_root, target = cls.resolve_safe_path(root, rel_path, allow_root=False)
        if target.exists():
            raise FileExistsError(f"目标路径已存在: {rel_path}")

        norm_rel = _to_posix_rel(resolved_root, target)
        if entry_type == "dir":
            target.mkdir(parents=True, exist_ok=False)
            st = target.stat()
            return {
                "name": target.name,
                "rel_path": norm_rel,
                "type": "dir",
                "size": 0,
                "mtime": float(st.st_mtime),
            }

        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "w", encoding="utf-8", newline="") as fp:
            fp.write(content)
        st = target.stat()
        return {
            "name": target.name,
            "rel_path": norm_rel,
            "type": "file",
            "size": int(st.st_size),
            "mtime": float(st.st_mtime),
        }

    @classmethod
    async def rename_entry(cls, ws_id: str, old_path: str, new_path: str) -> dict[str, Any]:
        root = await cls.resolve_workspace_root(ws_id)
        resolved_root, src = cls.resolve_safe_path(root, old_path, allow_root=False)
        _, dst = cls.resolve_safe_path(root, new_path, allow_root=False)

        if not src.exists():
            raise FileNotFoundError(f"源路径不存在: {old_path}")
        if dst.exists():
            raise FileExistsError(f"目标路径已存在: {new_path}")

        dst.parent.mkdir(parents=True, exist_ok=True)
        src.rename(dst)
        st = dst.stat()
        return {
            "old_rel_path": _to_posix_rel(resolved_root, src),
            "new_rel_path": _to_posix_rel(resolved_root, dst),
            "type": "dir" if dst.is_dir() else "file",
            "mtime": float(st.st_mtime),
        }

    @classmethod
    async def delete_entry(cls, ws_id: str, rel_path: str) -> dict[str, Any]:
        root = await cls.resolve_workspace_root(ws_id)
        resolved_root, target = cls.resolve_safe_path(
            root, rel_path, allow_root=False, follow_final_symlink=False
        )
        if not target.exists() and not target.is_symlink():
            raise FileNotFoundError(f"目标路径不存在: {rel_path}")

        norm_rel = _to_posix_rel(resolved_root, target)
        # 遇到软链接直接 unlink 断开链接本身，绝不递归删除链接指向的外部目录
        if target.is_symlink():
            target.unlink()
            return {"deleted": True, "rel_path": norm_rel, "was_symlink": True}

        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()
        return {"deleted": True, "rel_path": norm_rel, "was_symlink": False}
