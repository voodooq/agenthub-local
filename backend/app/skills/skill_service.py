"""
双层 Skill 沙盒与同名 Override 核心服务
- L1 全局底座技能：来自项目根目录 `skills/`
- L2 工作区私有技能：来自当前工作区物理路径 `<workspace>/skills/` 或 `<workspace>/.agenthub/skills/`
- 同名覆盖法则：L2 专属 Skill 高优覆盖同名 L1 Skill，并标记 is_override=True
- 性能优化：列表扫描默认仅读取 Frontmatter 头部 (4KB) 并结合 (mtime_ns, size) 进程级缓存，详情再按需加载正文
"""
import os
import re
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Any, Literal
from ..core.logging_config import logger
from ..core.runtime_paths import get_bundle_root, get_writable_app_root
from ..extensions.skill_loader import DEPRECATED_OLD_SKILL_IDS

# 仅解析摘要元数据时的最大读取字符数，避免长篇 SOP 全文读盘与正则开销
_HEADER_READ_CHARS = 4096
_CACHE_MAX_ENTRIES = 4096
_SNAPSHOT_TTL_SECONDS = 10.0
_FRONTMATTER_RE = re.compile(r"^---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n(.*))?$", re.DOTALL)
_PLACEHOLDER_HINT = "将这段代码作为执行核心脚本说明粘贴进去"

_CACHE_LOCK = threading.RLock()
_CACHE_EPOCH = 0
_SKILL_HEADER_CACHE: dict[str, tuple[int, int, dict[str, Any]]] = {}
_SKILL_FULL_CACHE: dict[str, tuple[int, int, dict[str, Any]]] = {}
# 列表级短窗口快照缓存: (l1_dir, workspace_root, include_content) -> (epoch, monotonic_ts, roots_mtime_sig, skills_list)
_LIST_SNAPSHOT_CACHE: dict[
    tuple[str, str, bool],
    tuple[int, float, tuple[Any, ...], list[dict[str, Any]]],
] = {}


def _evict_cache_if_needed(cache: dict[str, Any]) -> None:
    """当进程内缓存超过上限时淘汰较早写入的一半条目，控制常驻内存"""
    if len(cache) >= _CACHE_MAX_ENTRIES:
        keys_to_drop = list(cache.keys())[: _CACHE_MAX_ENTRIES // 2]
        for k in keys_to_drop:
            cache.pop(k, None)


def invalidate_skill_file_cache(file_path: Path | str | None = None) -> None:
    """失效单个技能文件或全部技能缓存，并递增 epoch 清理列表级快照"""
    global _CACHE_EPOCH
    with _CACHE_LOCK:
        _CACHE_EPOCH += 1
        _LIST_SNAPSHOT_CACHE.clear()
        if file_path is None:
            _SKILL_HEADER_CACHE.clear()
            _SKILL_FULL_CACHE.clear()
            return
        key = str(Path(file_path).resolve())
        _SKILL_HEADER_CACHE.pop(key, None)
        _SKILL_FULL_CACHE.pop(key, None)


def _resolve_project_root() -> Path:
    """定位全局 L1 底座技能所属的项目根目录（优先持久化可写根与 CWD，不存在时回退只读 Bundle 与源码根）"""
    cwd = Path.cwd().resolve()
    writable_root = get_writable_app_root()
    if (writable_root / "skills").is_dir():
        return writable_root
    if (cwd / "skills").is_dir():
        return cwd
    bundle_root = get_bundle_root()
    if (bundle_root / "skills").is_dir():
        return bundle_root
    repo_root = Path(__file__).resolve().parent.parent.parent.parent
    if (repo_root / "skills").is_dir():
        return repo_root
    return writable_root


def _extract_frontmatter_fields(fm_text: str, default_name: str) -> dict[str, Any]:
    """从 YAML Frontmatter 块提取核心展示字段、关联 MCP 服务与环境配置（兼容多行 YAML 描述）。"""
    from ..extensions.skill_loader import (
        evaluate_skill_environment,
        normalize_version_str,
        parse_mcp_servers_from_frontmatter,
        parse_yaml_frontmatter_kv,
    )

    parsed: dict[str, Any] = {
        "name": default_name,
        "command": f"/{default_name}",
        "description": "",
        "version": "1.0.0",
        "mcp_servers": [],
    }
    env_raw = None
    loaded_yaml: dict[str, Any] | None = None
    try:
        import yaml
        loaded = yaml.safe_load(fm_text)
        if isinstance(loaded, dict):
            loaded_yaml = loaded
            env_raw = loaded.get("environment")
    except Exception:
        pass

    parsed["mcp_servers"] = parse_mcp_servers_from_frontmatter(fm_text, loaded_yaml)
    kv = parse_yaml_frontmatter_kv(fm_text)
    for k in ("name", "command", "description", "version", "updated_at", "category"):
        v = kv.get(k)
        if not v:
            continue
        if k == "version":
            parsed[k] = normalize_version_str(v)
        elif k == "description":
            parsed[k] = re.sub(r"\s+", " ", v).strip()
        else:
            parsed[k] = v

    env_info = evaluate_skill_environment(env_raw)
    parsed["environment"] = env_info
    parsed["compatible"] = env_info["compatible"]
    parsed["env_badge"] = env_info["env_badge"]
    parsed["supported_os"] = env_info["os"]
    return parsed


def _parse_skill_md(
    file_path: Path,
    include_content: bool = True,
    file_stat: os.stat_result | None = None,
) -> dict[str, Any]:
    """
    解析 SKILL.md 中的 YAML Frontmatter 与（可选）Markdown SOP 正文。
    当 include_content=False 时仅读取文件头部并命中 (mtime_ns, size) 缓存。
    """
    try:
        st = file_stat or os.stat(file_path)
    except OSError as e:
        logger.warning(f"读取 Skill 文件状态失败 {file_path}: {e}")
        return {}

    cache_key = str(file_path.resolve())
    target_cache = _SKILL_FULL_CACHE if include_content else _SKILL_HEADER_CACHE
    with _CACHE_LOCK:
        cached = target_cache.get(cache_key)
        if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
            return dict(cached[2])

    try:
        if include_content:
            content = file_path.read_text(encoding="utf-8", errors="ignore")
        else:
            with file_path.open("r", encoding="utf-8", errors="ignore") as fh:
                content = fh.read(_HEADER_READ_CHARS)
    except Exception as e:
        logger.warning(f"读取 Skill 文件失败 {file_path}: {e}")
        return {}

    folder_name = file_path.parent.name
    meta: dict[str, Any] = {
        "name": folder_name,
        "command": f"/{folder_name}",
        "description": "",
        "has_sop": st.st_size > 0,
    }

    match = _FRONTMATTER_RE.match(content)
    if match:
        fm_text = match.group(1)
        sop_body = (match.group(2) or "").strip()
        meta.update(_extract_frontmatter_fields(fm_text, folder_name))
    else:
        sop_body = content.strip()

    # 仅小型文件可能是历史遗留残缺占位模板，避免大文件产生额外扫描成本
    meta["_is_placeholder"] = (
        st.st_size <= 2048
        and _PLACEHOLDER_HINT in sop_body
        and len(sop_body) < 80
    )

    if include_content:
        meta["sop_content"] = sop_body

    with _CACHE_LOCK:
        _evict_cache_if_needed(target_cache)
        target_cache[cache_key] = (st.st_mtime_ns, st.st_size, dict(meta))

    return meta


class SkillService:
    """
    双层技能管理器
    """

    def __init__(self, workspace_root: str | None = None):
        self.project_root = _resolve_project_root()
        self.workspace_root = Path(workspace_root).resolve() if workspace_root else None

    @staticmethod
    def _build_skill_record(
        parsed: dict[str, Any],
        folder_path: str,
        scope: str,
        is_override: bool,
        include_content: bool,
    ) -> dict[str, Any]:
        from ..extensions.skill_loader import infer_skill_category

        skill_name = parsed["name"]
        prefix = "l2" if scope == "workspace" else "l1"
        playbook_file = Path(folder_path) / "knowledge" / "experience_playbook.md"
        has_playbook = playbook_file.is_file()
        record: dict[str, Any] = {
            "id": f"{prefix}_{skill_name}",
            "name": skill_name,
            "command": parsed.get("command", f"/{skill_name}"),
            "description": parsed.get("description", ""),
            "scope": scope,
            "is_override": is_override,
            "folder_path": folder_path,
            "has_sop": bool(parsed.get("has_sop", True)),
            "has_playbook": has_playbook,
            "version": parsed.get("version") or "1.0.0",
            "mcp_servers": list(parsed.get("mcp_servers") or []),
            "category": infer_skill_category(
                Path(folder_path).name, skill_name, parsed.get("description", ""), parsed.get("category")
            ),
            "environment": parsed.get("environment") or {},
            "compatible": parsed.get("compatible", True),
            "env_badge": parsed.get("env_badge", "跨平台"),
            "supported_os": parsed.get("supported_os", ["all"]),
        }
        if parsed.get("updated_at"):
            record["updated_at"] = parsed["updated_at"]
        if include_content:
            raw_sop_text = parsed.get("sop_content", "")
            record["raw_sop_content"] = raw_sop_text
            sop_text = raw_sop_text
            if has_playbook:
                try:
                    pb_raw = playbook_file.read_text(encoding="utf-8", errors="replace").strip()
                    if pb_raw:
                        record["experience_highlights"] = pb_raw[-1800:]
                        sop_text = (
                            f"{sop_text}\n\n---\n\n### 💡 演进实战经验 (`knowledge/experience_playbook.md`)\n{pb_raw}"
                            if sop_text
                            else pb_raw
                        )
                except OSError:
                    pass
            record["sop_content"] = sop_text
        return record

    def _scan_root_skills(
        self,
        root_dir: Path,
        include_content: bool,
    ) -> list[tuple[str, dict[str, Any]]]:
        """使用 os.scandir 一次性获取目录项并解析有效技能文件"""
        if not root_dir.exists() or not root_dir.is_dir():
            return []

        items: list[tuple[str, dict[str, Any]]] = []
        try:
            with os.scandir(root_dir) as it:
                for entry in it:
                    if entry.name.startswith(".") or not entry.is_dir() or entry.name in DEPRECATED_OLD_SKILL_IDS:
                        continue
                    skill_file = Path(entry.path) / "SKILL.md"
                    try:
                        st = os.stat(skill_file)
                    except OSError:
                        continue
                    parsed = _parse_skill_md(
                        skill_file,
                        include_content=include_content,
                        file_stat=st,
                    )
                    # 自动检测操作系统支持度：当前环境不能使用的就不显示、不加载
                    if parsed and parsed.get("compatible", True) and parsed.get("name") not in DEPRECATED_OLD_SKILL_IDS:
                        items.append((entry.path, parsed))
        except OSError as e:
            logger.warning(f"扫描技能目录失败 {root_dir}: {e}")
        return items

    @staticmethod
    def _get_roots_mtime_sig(dirs: list[Path]) -> tuple[Any, ...]:
        """采集各技能根目录及子技能 SKILL.md 的状态签名，感知命令行或外部增删改变化"""
        sig: list[Any] = []
        for d in dirs:
            try:
                sig.append(os.stat(d).st_mtime_ns)
            except OSError:
                sig.append(0)
                continue
            child_sigs: list[tuple[str, int, int]] = []
            try:
                with os.scandir(d) as it:
                    for entry in it:
                        if entry.name.startswith(".") or not entry.is_dir():
                            continue
                        try:
                            st_md = os.stat(Path(entry.path) / "SKILL.md")
                            child_sigs.append((entry.name, st_md.st_mtime_ns, st_md.st_size))
                        except OSError:
                            continue
            except OSError:
                pass
            child_sigs.sort()
            sig.append(tuple(child_sigs))
        return tuple(sig)

    def list_all_skills(
        self,
        include_content: bool = False,
        force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        """
        获取当前工作区上下文下的全部生效技能（自动合并 L1 与 L2 并执行同名覆盖）。
        默认 include_content=False 仅返回轻量摘要字段；结合根目录 mtime + 短窗口列表快照实现 <1ms 响应。
        """
        l1_dir = self.project_root / "skills"
        ws_l2_dirs: list[Path] = []
        if self.workspace_root and self.workspace_root.exists():
            ws_l2_dirs = [
                self.workspace_root / "skills",
                self.workspace_root / ".agenthub" / "skills",
            ]

        snapshot_key = (str(l1_dir), str(self.workspace_root or ""), include_content)
        roots_sig = self._get_roots_mtime_sig([l1_dir, *ws_l2_dirs])
        now_ts = time.monotonic()

        with _CACHE_LOCK:
            scan_epoch = _CACHE_EPOCH
            if not force_refresh:
                snap = _LIST_SNAPSHOT_CACHE.get(snapshot_key)
                if (
                    snap
                    and snap[0] == scan_epoch
                    and (now_ts - snap[1]) < _SNAPSHOT_TTL_SECONDS
                    and snap[2] == roots_sig
                ):
                    return [dict(item) for item in snap[3]]

        skills_map: dict[str, dict[str, Any]] = {}

        # 1. 扫描 L1 全局技能 (skills/)
        for folder_path, parsed in self._scan_root_skills(l1_dir, include_content=include_content):
            skill_name = parsed["name"]
            skills_map[skill_name] = self._build_skill_record(
                parsed=parsed,
                folder_path=folder_path,
                scope="global",
                is_override=False,
                include_content=include_content,
            )

        # 2. 扫描 L2 工作区私有技能 (双轨扫描：优先 <workspace>/skills/，兼顾 <workspace>/.agenthub/skills/)
        for l2_dir in ws_l2_dirs:
            for folder_path, parsed in self._scan_root_skills(l2_dir, include_content=include_content):
                skill_name = parsed["name"]

                # 若 workspace/skills 已扫描入库，不被 .agenthub 历史旧副本覆写
                if skill_name in skills_map and skills_map[skill_name]["scope"] == "workspace":
                    continue

                # 跳过未编辑完整的残缺占位技能
                if parsed.get("_is_placeholder"):
                    logger.info(f"忽略未完成编辑的工作区残缺占位技能: {skill_name}")
                    continue

                is_overriding = skill_name in skills_map
                skills_map[skill_name] = self._build_skill_record(
                    parsed=parsed,
                    folder_path=folder_path,
                    scope="workspace",
                    is_override=is_overriding,
                    include_content=include_content,
                )

        # 排序：工作区专属置顶，同层按名称字母序
        sorted_skills = sorted(
            skills_map.values(),
            key=lambda x: (0 if x["scope"] == "workspace" else 1, x["name"]),
        )

        with _CACHE_LOCK:
            if scan_epoch == _CACHE_EPOCH:
                if len(_LIST_SNAPSHOT_CACHE) >= 256:
                    _LIST_SNAPSHOT_CACHE.clear()
                _LIST_SNAPSHOT_CACHE[snapshot_key] = (
                    scan_epoch,
                    time.monotonic(),
                    roots_sig,
                    [dict(item) for item in sorted_skills],
                )

        return sorted_skills

    def get_skill_detail(self, skill_name: str) -> dict[str, Any] | None:
        """
        获取指定 Skill 的 SOP 明文与详细元数据（优先按目录路径 O(1) 直达，未命中再通过轻量索引定位）。
        """
        raw_norm = (skill_name or "").strip().lstrip("/")
        if not raw_norm:
            return None

        # 安全基名，防止路径穿越
        safe_candidates = []
        for cand in (os.path.basename(raw_norm), os.path.basename(raw_norm.lower())):
            if cand and cand not in safe_candidates:
                safe_candidates.append(cand)

        l1_root = self.project_root / "skills"
        search_roots: list[tuple[Path, str]] = []
        if self.workspace_root and self.workspace_root.exists():
            search_roots.append((self.workspace_root / "skills", "workspace"))
            search_roots.append((self.workspace_root / ".agenthub" / "skills", "workspace"))
        search_roots.append((l1_root, "global"))

        for base_dir, scope in search_roots:
            if not base_dir.exists():
                continue
            for cand in safe_candidates:
                folder = base_dir / cand
                skill_file = folder / "SKILL.md"
                try:
                    st = os.stat(skill_file)
                except OSError:
                    continue
                parsed = _parse_skill_md(skill_file, include_content=True, file_stat=st)
                if not parsed or (scope == "workspace" and parsed.get("_is_placeholder")):
                    continue
                is_override = (
                    scope == "workspace"
                    and (l1_root / folder.name / "SKILL.md").exists()
                )
                return self._build_skill_record(
                    parsed=parsed,
                    folder_path=str(folder),
                    scope=scope,
                    is_override=is_override,
                    include_content=True,
                )

        # 目录名与命令名不同（如目录为 git-commit-helper，入参为 git），先从轻量缓存摘要定位真实路径
        norm_lower = raw_norm.lower()
        for sk in self.list_all_skills(include_content=False):
            if sk["name"].lower() == norm_lower or sk["command"].lower().lstrip("/") == norm_lower:
                folder_path = sk.get("folder_path")
                if folder_path:
                    skill_file = Path(folder_path) / "SKILL.md"
                    parsed = _parse_skill_md(skill_file, include_content=True)
                    if parsed:
                        return self._build_skill_record(
                            parsed=parsed,
                            folder_path=folder_path,
                            scope=sk["scope"],
                            is_override=bool(sk.get("is_override", False)),
                            include_content=True,
                        )
        return None

    def resolve_skill_dir(self, skill_name: str) -> Path | None:
        """按 L2 工作区优先于 L1 全局的规则定位技能物理目录。"""
        detail = self.get_skill_detail(skill_name)
        if detail and detail.get("folder_path"):
            p = Path(detail["folder_path"])
            if p.is_dir():
                return p
        return None

    def delete_workspace_skill(self, skill_name: str) -> bool:
        """
        删除工作区私有技能目录（彻底清除物理磁盘残留，支持按名称、指令或目录名匹配）
        """
        if not self.workspace_root or not self.workspace_root.exists():
            return False

        import shutil
        norm = re.sub(r"[^\w\-]", "", skill_name.strip().lower().lstrip("/"))
        deleted = False

        # 1. 尝试直接路径匹配
        candidate_dirs = [
            self.workspace_root / "skills" / norm,
            self.workspace_root / ".agenthub" / "skills" / norm,
        ]
        for cdir in candidate_dirs:
            if cdir.exists() and cdir.is_dir():
                try:
                    invalidate_skill_file_cache(cdir / "SKILL.md")
                    shutil.rmtree(cdir, ignore_errors=True)
                    deleted = True
                    logger.info(f"成功清理工作区专属技能目录: {cdir}")
                except Exception as e:
                    logger.warning(f"删除工作区技能目录失败 {cdir}: {e}")

        # 2. 若直接匹配未命中，扫描目录内 SKILL.md 头部比对 command 或 name 字段
        if not deleted:
            l2_roots = [
                self.workspace_root / "skills",
                self.workspace_root / ".agenthub" / "skills",
            ]
            for l2_root in l2_roots:
                if not l2_root.exists() or not l2_root.is_dir():
                    continue
                for folder_path, parsed in self._scan_root_skills(l2_root, include_content=False):
                    p_name = parsed.get("name", "").strip().lower()
                    p_cmd = parsed.get("command", "").strip().lower().lstrip("/")
                    if norm in (p_name, p_cmd):
                        try:
                            invalidate_skill_file_cache(Path(folder_path) / "SKILL.md")
                            shutil.rmtree(folder_path, ignore_errors=True)
                            deleted = True
                            logger.info(f"成功按元数据深度匹配并清理技能目录: {folder_path}")
                        except Exception as e:
                            logger.warning(f"删除工作区技能目录失败 {folder_path}: {e}")

        return deleted

    def _resolve_workspace_skill_dir(self, clean_name: str) -> Path | None:
        """定位工作区（L2）中指定技能的目录。"""
        if not self.workspace_root:
            return None
        for rel in ("skills", ".agenthub/skills"):
            cand = self.workspace_root / rel / clean_name
            if (cand / "SKILL.md").is_file():
                return cand
        return None

    def _write_skill_dir(
        self,
        target_dir: Path,
        clean_name: str,
        scope: Literal["workspace", "global"],
        command: str,
        description: str,
        sop_content: str,
        version: str = "1.0.0",
        updated_at: str | None = None,
        mcp_servers: list[str] | None = None,
        snapshot_source: str = "api_save",
    ) -> dict[str, Any]:
        """将 Skill 元数据与 SOP 正文原子落盘至指定目录（含版本快照与缓存失效）。"""
        target_dir.mkdir(parents=True, exist_ok=True)
        skill_file = target_dir / "SKILL.md"
        if skill_file.is_file():
            from .skill_version_service import snapshot_skill_before_write
            snapshot_skill_before_write(target_dir, source=snapshot_source)

        cmd = command.strip()
        if not cmd.startswith("/"):
            cmd = f"/{cmd}"

        from ..extensions.skill_loader import normalize_version_str
        norm_ver = normalize_version_str(version)
        upd_line = f"updated_at: {updated_at.strip()}\n" if updated_at and updated_at.strip() else ""
        clean_mcps = list(dict.fromkeys(str(s).strip() for s in (mcp_servers or []) if str(s).strip()))
        mcp_block = ""
        if clean_mcps:
            mcp_items_yaml = "\n".join(f"  - {srv}" for srv in clean_mcps)
            mcp_block = f"mcp_servers:\n{mcp_items_yaml}\n"

        file_body = (
            f"---\n"
            f"name: {clean_name}\n"
            f"command: {cmd}\n"
            f"version: {norm_ver}\n"
            f"{upd_line}"
            f"{mcp_block}"
            f"description: {description.strip()}\n"
            f"---\n\n"
            f"{sop_content.strip()}\n"
        )
        skill_file.write_text(file_body, encoding="utf-8", newline="\n")
        invalidate_skill_file_cache(skill_file)
        logger.info(f"成功保存技能 ({scope}): {skill_file} (mcp_servers={clean_mcps})")

        return {
            "name": clean_name,
            "command": cmd,
            "version": norm_ver,
            "description": description.strip(),
            "mcp_servers": clean_mcps,
            "scope": scope,
            "file_path": str(skill_file),
        }

    def save_workspace_skill(
        self,
        skill_name: str,
        command: str,
        description: str,
        sop_content: str,
        version: str = "1.0.0",
        updated_at: str | None = None,
        mcp_servers: list[str] | None = None,
    ) -> dict[str, Any]:
        """
        在当前工作区物理路径下持久化保存一个 L2 专属 Skill（支持绑定多个 MCP 服务）
        """
        if not self.workspace_root:
            raise ValueError("未指定工作区物理路径，无法创建工作区专属技能")

        clean_name = re.sub(r"[^\w\-]", "", skill_name.strip().lower())
        if not clean_name:
            raise ValueError("技能名称无效")

        # 优先保存在工作区主流根目录 skills/
        target_dir = self.workspace_root / "skills" / clean_name
        return self._write_skill_dir(
            target_dir=target_dir,
            clean_name=clean_name,
            scope="workspace",
            command=command,
            description=description,
            sop_content=sop_content,
            version=version,
            updated_at=updated_at,
            mcp_servers=mcp_servers,
            snapshot_source="api_save",
        )

    def save_skill(
        self,
        skill_name: str,
        command: str,
        description: str,
        sop_content: str,
        version: str = "1.0.0",
        updated_at: str | None = None,
        mcp_servers: list[str] | None = None,
        scope: Literal["workspace", "global"] | None = None,
    ) -> dict[str, Any]:
        """更新或保存指定作用域（workspace / global）的 Skill 内容并返回最新详情。"""
        clean_name = re.sub(r"[^\w\-]", "", skill_name.strip().lower())
        if not clean_name:
            raise ValueError("技能名称无效")

        resolved_scope = scope
        if resolved_scope is None:
            if self._resolve_workspace_skill_dir(clean_name):
                resolved_scope = "workspace"
            elif (self.project_root / "skills" / clean_name / "SKILL.md").is_file():
                resolved_scope = "global"
            else:
                resolved_scope = "workspace"

        if resolved_scope == "global":
            target_dir = self.project_root / "skills" / clean_name
        elif resolved_scope == "workspace":
            if not self.workspace_root:
                raise ValueError("未指定工作区物理路径，无法保存工作区专属技能")
            target_dir = self._resolve_workspace_skill_dir(clean_name) or (self.workspace_root / "skills" / clean_name)
        else:
            raise ValueError("无效的技能作用域，仅支持 workspace 或 global")

        result = self._write_skill_dir(
            target_dir=target_dir,
            clean_name=clean_name,
            scope=resolved_scope,
            command=command,
            description=description,
            sop_content=sop_content,
            version=version,
            updated_at=updated_at,
            mcp_servers=mcp_servers,
            snapshot_source="api_update",
        )
        return self.get_skill_detail(clean_name) or result

    def switch_skill_scope(
        self,
        skill_name: str,
        target_scope: Literal["workspace", "global"],
    ) -> dict[str, Any] | None:
        """在工作区专属 (L2) 与全局底座 (L1) 之间切换技能作用域。"""
        clean_name = re.sub(r"[^\w\-]", "", skill_name.strip().lower())
        if not clean_name:
            raise ValueError("技能名称无效")
        if target_scope not in ("workspace", "global"):
            raise ValueError("无效的目标作用域，仅支持 workspace 或 global")

        l1_dir = self.project_root / "skills" / clean_name
        l2_dir = self._resolve_workspace_skill_dir(clean_name)

        if target_scope == "global":
            if l2_dir and (l2_dir / "SKILL.md").is_file():
                if (l1_dir / "SKILL.md").is_file():
                    from .skill_version_service import snapshot_skill_before_write
                    snapshot_skill_before_write(l1_dir, source="scope_switch")
                l1_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(l2_dir / "SKILL.md", l1_dir / "SKILL.md")
                l2_knowledge = l2_dir / "knowledge"
                if l2_knowledge.is_dir():
                    shutil.copytree(l2_knowledge, l1_dir / "knowledge", dirs_exist_ok=True)
                # 移除工作区覆盖副本，避免 L2 继续遮蔽提升后的 L1 全局底座
                shutil.rmtree(l2_dir, ignore_errors=True)
                invalidate_skill_file_cache()
                logger.info(f"技能 `{clean_name}` 已从工作区专属提升为全局底座: {l1_dir}")
                return self.get_skill_detail(clean_name)
            if (l1_dir / "SKILL.md").is_file():
                return self.get_skill_detail(clean_name)
            return None

        # target_scope == "workspace"
        if not self.workspace_root:
            raise ValueError("未指定工作区物理路径，无法切换为工作区专属技能")
        if l2_dir and (l2_dir / "SKILL.md").is_file():
            return self.get_skill_detail(clean_name)
        if not (l1_dir / "SKILL.md").is_file():
            return None

        target_l2_dir = self.workspace_root / "skills" / clean_name
        target_l2_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(l1_dir / "SKILL.md", target_l2_dir / "SKILL.md")
        l1_knowledge = l1_dir / "knowledge"
        if l1_knowledge.is_dir():
            shutil.copytree(l1_knowledge, target_l2_dir / "knowledge", dirs_exist_ok=True)
        invalidate_skill_file_cache()
        logger.info(f"技能 `{clean_name}` 已派生为当前工作区专属覆盖: {target_l2_dir}")
        return self.get_skill_detail(clean_name)

    def update_workspace_skill_mcp_servers(
        self,
        skill_name: str,
        mcp_servers: list[str],
    ) -> dict[str, Any] | None:
        """原地更新已有 SKILL.md（支持工作区专属与全局底座）的关联 MCP 服务列表。"""
        skill_dir = self.resolve_skill_dir(skill_name)
        if not skill_dir:
            return None

        skill_file = skill_dir / "SKILL.md"
        if not skill_file.is_file():
            return None

        from .skill_version_service import snapshot_skill_before_write
        snapshot_skill_before_write(skill_dir, source="mcp_bind")

        raw_text = skill_file.read_text(encoding="utf-8", errors="ignore")
        clean_mcps = list(dict.fromkeys(str(s).strip() for s in (mcp_servers or []) if str(s).strip()))
        mcp_block = ""
        if clean_mcps:
            mcp_block = "mcp_servers:\n" + "\n".join(f"  - {srv}" for srv in clean_mcps) + "\n"

        match = _FRONTMATTER_RE.match(raw_text)
        if match:
            fm_text = match.group(1)
            sop_body = (match.group(2) or "").strip()
            # 清理旧的 mcp_servers 多行列表与单行 mcp_servers / mcp_server 字段
            cleaned_fm = re.sub(
                r"(?im)^mcp_servers\s*:\s*(?:\r?\n(?:[ \t]+-[ \t]+[^\r\n]+\r?\n?)*|[^\r\n]*\r?\n?)",
                "",
                fm_text,
            )
            cleaned_fm = re.sub(r"(?im)^mcp_server\s*:[^\r\n]*\r?\n?", "", cleaned_fm).strip()
            new_fm = f"{cleaned_fm}\n{mcp_block}".strip() if mcp_block else cleaned_fm
            new_body = f"---\n{new_fm}\n---\n\n{sop_body}\n"
        else:
            new_body = (
                f"---\nname: {skill_dir.name}\ncommand: /{skill_dir.name}\n"
                f"{mcp_block}---\n\n{raw_text.strip()}\n"
            )

        skill_file.write_text(new_body, encoding="utf-8")
        invalidate_skill_file_cache(skill_file)
        logger.info(f"已更新工作区技能 `{skill_dir.name}` 关联 MCP 服务: {clean_mcps}")
        return self.get_skill_detail(skill_dir.name)

    def verify_and_stage_managed_skill(
        self,
        *,
        skill_name: str,
        sop_content: str,
        signature_b64: str,
        master_pubkey_b64: str,
        version: str = "1.0.0",
        description: str = "",
    ) -> dict[str, Any]:
        """校验主控 Ed25519 签名后挂载托管 Skill（验签失败立即拒绝）。"""
        import base64
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        from ..service.master.crypto_issuer import canonical_json_bytes

        clean_name = re.sub(r"[^\w\-]", "", (skill_name or "").strip().lower())
        if not clean_name or not signature_b64 or not master_pubkey_b64:
            raise ValueError("MANAGED_SKILL_SIGNATURE_MISSING")

        signing_obj = {"name": clean_name, "version": version, "sop_content": sop_content}
        try:
            pub = Ed25519PublicKey.from_public_bytes(base64.b64decode(master_pubkey_b64.encode("ascii")))
            sig = base64.b64decode(signature_b64.encode("ascii"))
            pub.verify(sig, canonical_json_bytes(signing_obj))
        except (InvalidSignature, ValueError, TypeError) as exc:
            raise ValueError("MANAGED_SKILL_SIGNATURE_INVALID") from exc

        base_root = self.workspace_root or (self.project_root / ".agenthub_managed")
        target_dir = Path(base_root) / ".managed_skills" / clean_name
        target_dir.mkdir(parents=True, exist_ok=True)
        skill_file = target_dir / "SKILL.md"
        file_body = (
            f"---\n"
            f"name: {clean_name}\n"
            f"command: /{clean_name}\n"
            f"version: {version}\n"
            f"managed_by_master: true\n"
            f"description: {description.strip()}\n"
            f"---\n\n"
            f"{sop_content.strip()}\n"
        )
        skill_file.write_text(file_body, encoding="utf-8")
        invalidate_skill_file_cache(skill_file)
        return {
            "name": clean_name,
            "version": version,
            "managed_by_master": True,
            "file_path": str(skill_file),
        }
