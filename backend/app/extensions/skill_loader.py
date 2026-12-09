"""
渐进式 Skill 微服务容器加载器 (SkillLoader 2.0 - Skill-as-a-Folder 四元组架构)
核心特性：
1. 四元组标准包结构支持：
   - SKILL.md     (核心 YAML 元数据 + SOP 操作规程)
   - tools/       (可选：随包专属 Python/Node 确定性算子脚本，激活时按需挂载)
   - knowledge/   (可选：随包领域规程文档/模板，基于文件 SHA256 水位线自动同步至 SQLite FTS5 毫秒级检索)
   - schema.json  (可选：强制结构化输出契约，保障 B 端业务核验报表零格式偏差)
2. 双轨目录发现：同时支持开源明文目录 (`skills/`) 与垂直行业商业套件目录 (`suites/`)
3. 预留多租户/多项目隔离上下文 (`tenant_id`, `project_id`)，单机默认 `"default"`，企业版无缝升级
"""
import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import httpx

from ..core.logging_config import logger
from ..core.runtime_paths import (
    get_bundle_root,
    get_silent_subprocess_kwargs,
    get_writable_app_root,
    resolve_python_interpreter,
    seed_builtin_skills,
)
from ..repository.db import db_manager

# 安全识别输入框中独立 `/command` 指令的正则：严格排除路径 (/usr/bin, ./a/b) 与 URL (https://.../api)
_SLASH_COMMAND_TOKEN_RE = re.compile(
    r"(?:^|(?<=[\s(\[{（【，,；;：:、]))/([a-zA-Z0-9][a-zA-Z0-9_-]{0,63})"
    r"(?=$|[\s)\]}.，,；;：:！？!?、\"'”’])"
)


def normalize_version_str(raw: str | None) -> str:
    """将版本号规范化为 X.Y.Z 语义化版本字符串。"""
    text = (raw or "").strip().lstrip("vV")
    if not text:
        return "1.0.0"
    m = re.match(r"^(\d+)(?:\.(\d+))?(?:\.(\d+))?$", text)
    if not m:
        return "1.0.0"
    major = int(m.group(1))
    minor = int(m.group(2) or 0)
    patch = int(m.group(3) or 0)
    return f"{major}.{minor}.{patch}"


def bump_semver(raw: str | None, level: str = "minor") -> str:
    """按语义化版本规则递增 Skill 版本号（默认升级 minor，如 1.0.0 -> 1.1.0）。"""
    norm = normalize_version_str(raw)
    major, minor, patch = (int(p) for p in norm.split("."))
    lv = (level or "minor").strip().lower()
    if lv == "major":
        return f"{major + 1}.0.0"
    if lv == "patch":
        return f"{major}.{minor}.{patch + 1}"
    return f"{major}.{minor + 1}.0"


# 已废弃并被合并重组的历史技能 ID 集合：系统底层严禁再次扫描加载或暴露
DEPRECATED_OLD_SKILL_IDS: frozenset[str] = frozenset({
    "banner-design", "brand", "code-review", "codebase-design", "data-audit",
    "design", "design-system", "email-assistant", "git-commit-helper",
    "grill-me", "grill-with-docs", "local-env-doctor", "mcp-app-development",
    "office-excel", "permissioned-github", "plugin", "research",
    "skill-creator", "slides", "to-spec", "to-tickets", "ui-styling",
    "ui-ux-pro-max", "windows-app-master", "windows-gui-operator",
})

SKILL_CATEGORIES: tuple[str, ...] = (
    "办公与文档",
    "工程与架构",
    "视觉与设计",
    "调研与分析",
    "插件与扩展",
    "系统与自动化",
)
DEFAULT_SKILL_CATEGORY = "工程与架构"

# NOTE: 已知技能 ID 的精确映射优先；未知技能再按关键词推断
_SKILL_CATEGORY_BY_ID: dict[str, str] = {
    # 1. 办公与文档
    **dict.fromkeys(
        ("excel-data-suite", "office-ppt", "interactive-slides", "mail-assistant", "knowledge-base-master",
         "office-excel", "email-assistant", "slides", "to-spec"),
        "办公与文档",
    ),
    # 2. 工程与架构
    **dict.fromkeys(
        ("code-architecture-review", "tdd", "diagnosing-bugs",
         "git-commit-helper", "code-review", "codebase-design"),
        "工程与架构",
    ),
    # 3. 视觉与设计
    **dict.fromkeys(
        ("ui-ux-design-pro", "brand-visual-design", "generative-ui",
         "banner-design", "brand", "design", "design-system", "ui-styling", "ui-ux-pro-max"),
        "视觉与设计",
    ),
    # 4. 调研与分析
    **dict.fromkeys(
        ("spec-architect", "deep-research", "research", "data-audit", "grill-me", "grill-with-docs", "to-tickets"),
        "调研与分析",
    ),
    # 5. 插件与扩展
    **dict.fromkeys(
        ("extension-creator", "plugin", "mcp-app-development", "skill-creator", "permissioned-github"),
        "插件与扩展",
    ),
    # 6. 系统与自动化
    **dict.fromkeys(
        ("windows-system-operator", "local-env-doctor", "windows-app-master", "windows-gui-operator"),
        "系统与自动化",
    ),
}
_SKILL_CATEGORY_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("插件与扩展", ("mcp", "plugin", "插件", "扩展")),
    ("系统与自动化", ("windows", "powershell", "自动化", "automation", "系统", "环境", "gui")),
    ("视觉与设计", ("design", "ui", "设计", "视觉", "海报", "样式")),
    ("调研与分析", ("research", "调研", "分析", "audit", "审计", "数据")),
    ("办公与文档", ("excel", "ppt", "word", "office", "文档", "邮件", "表格", "幻灯片", "知识库")),
)


def infer_skill_category(
    skill_id: str,
    name: str = "",
    description: str = "",
    declared: str | None = None,
    skill_type: str = "",
) -> str:
    """推断技能所属 6 大中文分类之一：Frontmatter 声明 > ID 精确映射 > 关键词 > 默认。"""
    if declared and declared.strip() in SKILL_CATEGORIES:
        return declared.strip()
    sid = (skill_id or "").strip().lower().replace("_", "-")
    if sid in _SKILL_CATEGORY_BY_ID:
        return _SKILL_CATEGORY_BY_ID[sid]
    if (skill_type or "").lower() == "mcp":
        return "插件与扩展"
    haystack = f"{sid} {name} {description}".lower()
    for category, words in _SKILL_CATEGORY_KEYWORDS:
        if any(w in haystack for w in words):
            return category
    return DEFAULT_SKILL_CATEGORY


def get_current_os() -> str:
    """获取当前宿主机操作系统标识：windows / linux / macos。"""
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform.startswith("darwin"):
        return "macos"
    return "linux"


def evaluate_skill_environment(env_raw: Any) -> dict[str, Any]:
    """
    根据当前宿主机环境判定技能的兼容性，并输出环境元数据字典。
    支持在 SKILL.md Frontmatter 中配置：
      environment:
        os: ["windows"] # 或 ["all"] / ["linux", "macos"]
        requires_gui: true/false
        requires_runtime: ["python", "powershell", "node"]
        requires_cli: ["git", "docker"]
    """
    current_os = get_current_os()
    if not isinstance(env_raw, dict):
        return {
            "os": ["all"],
            "requires_gui": False,
            "requires_runtime": [],
            "requires_cli": [],
            "compatible": True,
            "env_badge": "跨平台",
        }

    raw_os = env_raw.get("os")
    os_list: list[str] = []
    if isinstance(raw_os, list):
        os_list = [str(x).strip().lower() for x in raw_os if str(x).strip()]
    elif isinstance(raw_os, str) and raw_os.strip():
        os_list = [raw_os.strip().lower()]
    if not os_list:
        os_list = ["all"]

    # 操作系统兼容性判定
    is_compatible = "all" in os_list or "cross-platform" in os_list or current_os in os_list

    # 环境徽标计算
    if "windows" in os_list and len(os_list) == 1:
        badge = "Windows"
    elif "linux" in os_list and len(os_list) == 1:
        badge = "Linux"
    elif "macos" in os_list and len(os_list) == 1:
        badge = "macOS"
    else:
        badge = "跨平台"

    return {
        "os": os_list,
        "requires_gui": bool(env_raw.get("requires_gui", False)),
        "requires_runtime": list(env_raw.get("requires_runtime") or []),
        "requires_cli": list(env_raw.get("requires_cli") or []),
        "compatible": is_compatible,
        "env_badge": badge,
    }


def parse_mcp_servers_from_frontmatter(
    fm_text: str,
    loaded_yaml: dict[str, Any] | None = None,
) -> list[str]:
    """从 SKILL.md YAML Frontmatter 提取关联的 MCP 服务名称列表（兼容 mcp_servers 与 mcp_server）。"""
    servers: list[str] = []

    def _add(raw_val: Any) -> None:
        if raw_val is None:
            return
        if isinstance(raw_val, list):
            for item in raw_val:
                _add(item)
            return
        text = str(raw_val).strip().strip("[]'\"")
        if not text:
            return
        for part in re.split(r"[,，\s]+", text):
            clean = part.strip().strip("'\"")
            if clean and clean not in servers:
                servers.append(clean)

    if isinstance(loaded_yaml, dict):
        _add(loaded_yaml.get("mcp_servers"))
        _add(loaded_yaml.get("mcp_server"))
        if servers:
            return servers

    # 无 PyYAML 或手写 YAML 回退解析：支持 mcp_servers: [a, b]、多行 - a 与 mcp_server: a
    kv = parse_yaml_frontmatter_kv(fm_text)
    _add(kv.get("mcp_servers"))
    _add(kv.get("mcp_server"))

    # 多行 YAML 列表解析：mcp_servers:\n  - srv_a\n  - srv_b
    list_block = re.search(
        r"(?im)^mcp_servers\s*:\s*\r?\n((?:[ \t]+-[ \t]+[^\r\n]+\r?\n?)+)",
        fm_text or "",
    )
    if list_block:
        for line in list_block.group(1).splitlines():
            m_item = re.match(r"^[ \t]+-[ \t]+(.+)$", line)
            if m_item:
                _add(m_item.group(1))

    return servers


def parse_yaml_frontmatter_kv(yaml_block: str) -> dict[str, str]:
    """解析 YAML Frontmatter 键值对，兼容单行值、引号包裹及多行缩进/折叠语法（| / >）。"""
    kv: dict[str, str] = {}
    lines = yaml_block.splitlines()
    idx = 0
    while idx < len(lines):
        line = lines[idx]
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or ":" not in line:
            idx += 1
            continue
        # 顶层 key 不应以空白缩进开头
        if line[0].isspace():
            idx += 1
            continue

        raw_k, raw_v = line.split(":", 1)
        key = raw_k.strip().lower()
        val_raw = raw_v.strip()

        # 处理 YAML 多行标量（|, |-, >, >-）或空值后紧跟缩进续行
        if val_raw in ("|", "|-", ">", ">-", "") and idx + 1 < len(lines) and lines[idx + 1][:1].isspace():
            block_lines: list[str] = []
            idx += 1
            while idx < len(lines):
                sub_line = lines[idx]
                if sub_line.strip() == "":
                    block_lines.append("")
                    idx += 1
                    continue
                if sub_line[0].isspace():
                    block_lines.append(sub_line.strip())
                    idx += 1
                else:
                    break
            joined = " ".join(part for part in block_lines if part).strip()
            kv[key] = joined
            continue

        kv[key] = val_raw.strip('"').strip("'")
        idx += 1
    return kv


class SkillLoader:
    """本地 Skill 四元组容器扫描、FTS5 领域知识同步、随包算子执行与热插拔加载器"""

    BUILTIN_IDS = {
        "code-architecture-review",
        "windows-system-operator",
        "extension-creator",
        "ui-ux-design-pro",
        "spec-architect",
        "excel-data-suite",
    }

    def __init__(
        self,
        workspace_skills_dir: str | Path | None = None,
        commercial_suites_dir: str | Path | None = None,
    ) -> None:
        self.base_dir = get_writable_app_root()
        self.skills_dir = Path(workspace_skills_dir) if workspace_skills_dir else (self.base_dir / "skills")
        self.suites_dir = Path(commercial_suites_dir) if commercial_suites_dir else (self.base_dir / "suites")
        self._cache_lock = threading.RLock()
        self._snapshot_epoch = 0
        self._snapshot_ttl_seconds = 10.0
        # (skill_dir_str, include_content) -> (signature_tuple, skill_item_dict)
        self._skill_cache: dict[tuple[str, bool], tuple[Any, dict[str, Any]]] = {}
        self._mcp_cfg_cache: tuple[int, int, dict[str, Any]] | None = None
        # include_content -> (epoch, monotonic_ts, roots_sig, skills_list)
        self._list_snapshot_cache: dict[bool, tuple[int, float, tuple[Any, ...], list[dict[str, Any]]]] = {}
        self._ensure_default_skills()

    def invalidate_cache(self) -> None:
        """清空 SkillLoader 内存摘要与详情缓存，保证技能安装/编辑/删除后立即可见"""
        with self._cache_lock:
            self._snapshot_epoch += 1
            self._skill_cache.clear()
            self._mcp_cfg_cache = None
            self._list_snapshot_cache.clear()
        try:
            from ..skills.skill_service import invalidate_skill_file_cache
            invalidate_skill_file_cache()
        except Exception:
            pass

    def _ensure_default_skills(self) -> None:
        """确保本地 skills 目录存在，并增量释放只读 Bundle 内嵌技能"""
        try:
            self.skills_dir.mkdir(parents=True, exist_ok=True)
            seed_builtin_skills(get_bundle_root(), self.skills_dir)
        except Exception as e:
            logger.warning(f"初始化默认 skills 目录失败: {e}")

    @staticmethod
    def _sanitize_skill_id(raw_id: str) -> str:
        """将任意名称转化为符合系统标准的 kebab-case 英文文件夹标识"""
        clean = re.sub(r"[^a-zA-Z0-9_-]+", "-", (raw_id or "").strip().lower()).replace("_", "-").strip("-")
        clean = re.sub(r"-{2,}", "-", clean)
        return clean or "custom-skill"

    @classmethod
    def _parse_frontmatter(cls, md_text: str, fallback_name: str) -> dict[str, Any]:
        """解析 SKILL.md 顶部的 YAML Frontmatter，并提取去除 Frontmatter 后的纯正文"""
        safe_fallback = cls._sanitize_skill_id(fallback_name)
        name = safe_fallback
        command = f"/{safe_fallback}"
        skill_type = "skill"
        tier = "community"
        mcp_server = ""
        description = ""
        version = "1.0.0"
        updated_at = ""
        declared_category = ""
        env_raw: Any = None
        body = md_text.strip()

        match = re.match(r"^---\s*\r?\n(.*?)\r?\n---\s*\r?\n?(.*)", md_text, re.DOTALL)
        mcp_servers: list[str] = []
        if match:
            yaml_block = match.group(1)
            body = match.group(2).strip()
            loaded_yaml: dict[str, Any] | None = None
            # 优先使用 safe_load 解析复杂结构
            try:
                import yaml
                loaded = yaml.safe_load(yaml_block)
                if isinstance(loaded, dict):
                    loaded_yaml = loaded
                    env_raw = loaded.get("environment")
            except Exception:
                pass

            mcp_servers = parse_mcp_servers_from_frontmatter(yaml_block, loaded_yaml)
            kv = parse_yaml_frontmatter_kv(yaml_block)
            if kv.get("name"):
                name = cls._sanitize_skill_id(kv["name"])
            if kv.get("command"):
                clean_cmd = cls._sanitize_skill_id(kv["command"].lstrip("/"))
                command = f"/{clean_cmd}"
            type_val = kv.get("type") or ""
            if type_val:
                if "mcp" in type_val.lower():
                    skill_type = "mcp"
                elif "pro" in type_val.lower() or "suite" in type_val.lower():
                    skill_type = "suite"
                else:
                    skill_type = "skill"
            if kv.get("tier"):
                tier = kv["tier"].lower()
            if kv.get("mcp_server"):
                mcp_server = kv["mcp_server"].strip()
                skill_type = "mcp"
            elif mcp_servers:
                mcp_server = mcp_servers[0]
            if kv.get("version"):
                version = normalize_version_str(kv["version"])
            if kv.get("updated_at"):
                updated_at = kv["updated_at"]
            declared_category = kv.get("category", "")
            if kv.get("description"):
                description = re.sub(r"\s+", " ", kv["description"]).strip()

        if not description:
            m_title = re.search(r"^#\s+(.+)$", body, re.MULTILINE)
            description = m_title.group(1).strip()[:80] if m_title else "本地扩展专业技能包"

        env_info = evaluate_skill_environment(env_raw)

        return {
            "name": name,
            "command": command,
            "type": skill_type,
            "tier": tier,
            "mcp_server": mcp_server,
            "mcp_servers": mcp_servers,
            "version": version,
            "category": infer_skill_category(safe_fallback, name, description, declared_category, skill_type),
            "updated_at": updated_at,
            "description": description,
            "body": body,
            "environment": env_info,
            "compatible": env_info["compatible"],
            "env_badge": env_info["env_badge"],
            "supported_os": env_info["os"],
        }

    @staticmethod
    def _inspect_four_tuple(skill_dir: Path, load_schema_content: bool = True) -> dict[str, Any]:
        """检查技能目录的四元组组件挂载情况 (tools/, scripts/, knowledge/, schema.json)"""
        knowledge_dir = skill_dir / "knowledge"
        schema_file = skill_dir / "schema.json"

        # 全面扫描 tools/、scripts/ 目录及根目录下的可执行脚本 (Python/Node/Shell/PowerShell)
        tool_files: list[str] = []
        tool_details: list[dict[str, str]] = []
        valid_exts = (".py", ".js", ".ps1", ".sh", ".pyd")

        for sub_dir_name in ("scripts", "tools"):
            sub_dir = skill_dir / sub_dir_name
            if sub_dir.is_dir():
                try:
                    for root, _, files in os.walk(sub_dir):
                        for f in files:
                            if f.startswith("__") or f.startswith("."):
                                continue
                            if Path(f).suffix.lower() in valid_exts:
                                full_p = Path(root) / f
                                rel_p = full_p.relative_to(skill_dir).as_posix()
                                if rel_p not in tool_files:
                                    tool_files.append(rel_p)
                                    tool_details.append({
                                        "name": f,
                                        "rel_path": rel_p,
                                        "abs_path": str(full_p.resolve()),
                                    })
                except OSError:
                    pass

        # 扫描 Skill 根目录下直接放置的可执行脚本
        try:
            with os.scandir(skill_dir) as it:
                for entry in it:
                    if entry.is_file() and not entry.name.startswith("__") and not entry.name.startswith("."):
                        if Path(entry.name).suffix.lower() in valid_exts:
                            rel_p = entry.name
                            if rel_p not in tool_files:
                                tool_files.append(rel_p)
                                tool_details.append({
                                    "name": entry.name,
                                    "rel_path": rel_p,
                                    "abs_path": str(Path(entry.path).resolve()),
                                })
        except OSError:
            pass

        tool_files.sort()
        tool_details.sort(key=lambda x: x["rel_path"])

        knowledge_files: list[str] = []
        if knowledge_dir.is_dir():
            try:
                with os.scandir(knowledge_dir) as it:
                    knowledge_files = sorted(
                        entry.name
                        for entry in it
                        if entry.is_file() and Path(entry.name).suffix.lower() in (".md", ".txt", ".csv", ".json")
                    )
            except OSError:
                pass

        has_schema = False
        schema_obj: dict[str, Any] | None = None
        if schema_file.is_file():
            if not load_schema_content:
                has_schema = True
            else:
                try:
                    parsed = json.loads(schema_file.read_text(encoding="utf-8", errors="replace"))
                    if isinstance(parsed, dict):
                        schema_obj = parsed
                        has_schema = True
                except Exception:
                    pass

        return {
            "has_tools": len(tool_files) > 0,
            "tools": tool_files,
            "tool_details": tool_details,
            "has_knowledge": len(knowledge_files) > 0,
            "knowledge_files": knowledge_files,
            "has_schema": has_schema,
            "schema": schema_obj,
        }

    @staticmethod
    def _get_skill_cache_signature(skill_dir: Path, skill_md_stat: os.stat_result) -> tuple[Any, ...]:
        """采集 SKILL.md 与四元组子目录/契约文件的时间戳签名用于增量缓存"""
        sig_parts: list[Any] = [skill_md_stat.st_mtime_ns, skill_md_stat.st_size]
        for sub in ("tools", "scripts", "knowledge", "schema.json"):
            try:
                st = os.stat(skill_dir / sub)
                sig_parts.append((st.st_mtime_ns, st.st_size))
            except OSError:
                sig_parts.append(None)
        return tuple(sig_parts)

    def normalize_skill_file(self, file_path: Path) -> Path:
        """
        当 Agent 通过 write_local_file 落盘 SKILL.md 时，自动执行命名规范与 Frontmatter 结构化兜底修复，
        确保 100% 符合系统热加载标准。
        """
        try:
            raw_text = file_path.read_text(encoding="utf-8", errors="replace")
            raw_dir_name = file_path.parent.name
            safe_dir_name = self._sanitize_skill_id(raw_dir_name)

            parent_root = file_path.parent.parent.resolve()
            if parent_root in (self.skills_dir.resolve(), self.suites_dir.resolve()):
                target_dir = parent_root / safe_dir_name
            else:
                target_dir = file_path.parent

            target_file = target_dir / "SKILL.md"
            if file_path.parent.resolve() != target_dir.resolve():
                target_dir.mkdir(parents=True, exist_ok=True)
                if file_path.exists():
                    file_path.unlink(missing_ok=True)
                try:
                    file_path.parent.rmdir()
                except Exception:
                    pass

            meta = self._parse_frontmatter(raw_text, safe_dir_name)
            mcp_line = f"mcp_server: {meta['mcp_server']}\n" if meta["mcp_server"] else ""
            updated_line = f"updated_at: {meta['updated_at']}\n" if meta.get("updated_at") else ""
            normalized_md = (
                f"---\n"
                f"name: {meta['name']}\n"
                f"command: {meta['command']}\n"
                f"version: {meta.get('version') or '1.0.0'}\n"
                f"{updated_line}"
                f"type: {meta['type']}\n"
                f"{mcp_line}"
                f"description: {meta['description']}\n"
                f"---\n\n"
                f"{meta['body']}\n"
            )
            target_file.parent.mkdir(parents=True, exist_ok=True)
            target_file.write_text(normalized_md, encoding="utf-8")
            self.invalidate_cache()
            return target_file
        except Exception as e:
            logger.warning(f"规范化 SKILL.md 失败: {e}")
            return file_path

    def _get_mcp_config_path(self) -> Path:
        """统一获取与 MCPManager 完全一致的 mcp_servers.json 物理路径（消除容器/桌面多路径分裂）。"""
        from .mcp_manager import mcp_manager
        return Path(mcp_manager.config_path)

    @staticmethod
    def _build_mcp_transport_markdown(srv_name: str, srv_info: dict[str, Any]) -> tuple[dict[str, Any], list[str], str]:
        """根据配置生成统一兼容 stdio 与远程 HTTP/SSE 的 Markdown 元信息行与调用引导。"""
        from .mcp_manager import parse_mcp_server_entry

        norm = parse_mcp_server_entry(srv_name, srv_info)
        transport = norm["transport"]
        if transport in ("streamable-http", "sse"):
            header_count = len(norm["headers"])
            auth_desc = f"已配置请求头 ({header_count} 项，敏感凭证已隐藏)" if header_count > 0 else "公开免鉴权（无自定义请求头）"
            lines = [
                f"- **传输协议**：`{transport}`（远程 MCP 服务）",
                f"- **服务端点**：`{norm['url']}`",
                f"- **鉴权配置**：{auth_desc}",
            ]
        else:
            cmd_exec = norm["command"] or "python"
            cmd_args = " ".join(norm["args"])
            lines = [
                f"- **传输协议**：`stdio`（本地进程 MCP 服务）",
                f"- **底层启动命令**：`{cmd_exec} {cmd_args}`".rstrip(),
            ]

        usage_extra = ""
        if norm.get("upload_endpoint") or transport in ("streamable-http", "sse"):
            usage_extra = (
                f"\n- 若需将本地工作区文件（如 `./attachments/...`）传至远程服务处理，"
                f"请直接调用 `mcp_upload_workspace_file(server_name=\"{srv_name}\", local_file_path=...)` 换取 `fileId`（未显式填写 `upload_endpoint` 时系统会自动探测同源 `/api/v1/files/upload`）；"
                f"\n- 调用 MCP 工具拿到返回的 `artifacts` 后，严禁自行编写本地 Python 脚本重绘或替代服务端导出产物；请逐一调用 `mcp_download_artifact_to_workspace` 将所有返回文件（如甘特图/诊断表、交互式 HTML、秩序册等）原样落盘至 `./output/...` 并区分文件名。"
            )
        return norm, lines, usage_extra

    def ensure_mcp_companion_skills(self) -> int:
        """
        扫描 mcp_manager.config_path 指向的配置文件，确保每个注册的 MCP 服务都有标准化 SKILL 说明文件，
        从而在输入框 `/` 菜单中都能查看完整调用说明。
        """
        from .mcp_manager import extract_mcp_servers_map

        mcp_cfg_path = self._get_mcp_config_path()
        if not mcp_cfg_path.exists():
            return 0

        created_count = 0
        try:
            cfg = json.loads(mcp_cfg_path.read_text(encoding="utf-8-sig"))
            servers = extract_mcp_servers_map(cfg)
            if not isinstance(servers, dict):
                return 0

            existing_skills = {
                item.name: item / "SKILL.md"
                for item in self.skills_dir.iterdir()
                if item.is_dir() and (item / "SKILL.md").exists()
            } if self.skills_dir.exists() else {}

            for srv_name, srv_info in servers.items():
                if not isinstance(srv_info, dict):
                    continue
                safe_id = self._sanitize_skill_id(srv_name)
                already_bound = safe_id in existing_skills
                if not already_bound:
                    for md_path in existing_skills.values():
                        raw = md_path.read_text(encoding="utf-8", errors="replace")
                        meta = self._parse_frontmatter(raw, md_path.parent.name)
                        if meta["mcp_server"] == srv_name or meta["name"] == safe_id:
                            already_bound = True
                            break

                if not already_bound and srv_name not in ("playwright-cdp",):
                    norm, transport_lines, usage_extra = self._build_mcp_transport_markdown(srv_name, srv_info)
                    desc = norm["description"] or f"MCP 扩展服务 ({srv_name}) 封装技能说明"
                    companion_dir = self.skills_dir / safe_id
                    companion_dir.mkdir(parents=True, exist_ok=True)
                    detail_block = "\n".join(transport_lines)
                    companion_md = (
                        f"---\n"
                        f"name: {safe_id}\n"
                        f"command: /{safe_id}\n"
                        f"type: mcp\n"
                        f"mcp_server: {srv_name}\n"
                        f"description: {desc}\n"
                        f"---\n\n"
                        f"# MCP 封装技能说明：{srv_name}\n\n"
                        f"## 1. 服务概述\n"
                        f"- **绑定的 MCP 服务标识**：`{srv_name}`\n"
                        f"{detail_block}\n"
                        f"- **功能说明**：{desc}\n\n"
                        f"## 2. 调用方式与协议规范\n"
                        f"- 在输入框输入 `/{safe_id}` 加自然语言指令，Agent 将自动加载本规程并直接调用 `mcp__{srv_name}__<tool_name>` 标准工具完成任务。"
                        f"{usage_extra}\n"
                    )
                    (companion_dir / "SKILL.md").write_text(companion_md, encoding="utf-8")
                    created_count += 1
        except Exception as e:
            logger.warning(f"同步 MCP 伴生 SKILL 说明异常: {e}")
        if created_count > 0:
            self.invalidate_cache()
        return created_count

    def resolve_skill_dir_with_scope(
        self,
        skill_id_or_name: str,
        workspace_root: str | None = None,
    ) -> tuple[Path | None, str]:
        """
        结合可选的工作区路径定位指定 Skill 目录及作用域；
        L2 工作区私有目录 (<workspace>/skills 或 <workspace>/.agenthub/skills) 严格优先于 L1 全局目录。
        """
        raw_norm = (skill_id_or_name or "").strip().lstrip("/")
        if not raw_norm:
            return None, ""
        safe_name = os.path.basename(raw_norm)
        target_lower = safe_name.lower()

        if workspace_root:
            ws_path = Path(workspace_root).resolve()
            for ws_root in (ws_path / "skills", ws_path / ".agenthub" / "skills"):
                if not ws_root.is_dir():
                    continue
                direct = ws_root / safe_name
                if direct.is_dir() and (direct / "SKILL.md").exists():
                    return direct, "workspace"
                try:
                    for item in ws_root.iterdir():
                        if not item.is_dir():
                            continue
                        md_file = item / "SKILL.md"
                        if not md_file.exists():
                            continue
                        meta = self._parse_frontmatter(
                            md_file.read_text(encoding="utf-8", errors="replace")[:4096],
                            item.name,
                        )
                        if (
                            item.name.lower() == target_lower
                            or meta["name"].lower() == target_lower
                            or meta["command"].lstrip("/").lower() == target_lower
                        ):
                            return item, "workspace"
                except OSError:
                    pass

        l1_dir = self._find_skill_dir(raw_norm)
        if l1_dir:
            return l1_dir, "global"
        return None, ""

    @staticmethod
    def extract_playbook_highlights(skill_dir: Path, max_entries: int = 5) -> str:
        """
        从 skill_dir/knowledge/experience_playbook.md 提取最近 max_entries 条实战避坑守则摘要。
        """
        pb_file = skill_dir / "knowledge" / "experience_playbook.md"
        if not pb_file.is_file():
            return ""
        try:
            text = pb_file.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n").strip()
        except OSError:
            return ""
        if not text:
            return ""

        sections = re.split(r"(?=^#{2,3}\s+)", text, flags=re.MULTILINE)
        entries = [sec.strip() for sec in sections if sec.strip().startswith("##")]
        if entries:
            recent = entries[-max_entries:]
            clipped = [e[:420] + ("\n..." if len(e) > 420 else "") for e in recent]
            return "\n\n".join(clipped)

        # 若暂无标准 ## 条目头，回退截取正文末尾
        lines = [ln for ln in text.splitlines() if not ln.strip().startswith("# ")]
        body = "\n".join(lines).strip()
        return body[-1500:] if body else ""

    def _find_skill_dir(self, skill_id_or_name: str) -> Path | None:
        """在 skills/ 和 suites/ 双轨目录中定位指定 Skill 的根目录"""
        safe_name = os.path.basename((skill_id_or_name or "").strip().lstrip("/"))
        if not safe_name:
            return None
        for root in (self.skills_dir, self.suites_dir):
            if not root.exists():
                continue
            cand = root / safe_name
            if cand.exists() and cand.is_dir() and (cand / "SKILL.md").exists():
                return cand
        for s in self.list_skills(include_content=False):
            if (
                s["id"].lower() == safe_name.lower()
                or s["name"].lower() == safe_name.lower()
                or s["command"].lstrip("/").lower() == safe_name.lower()
            ):
                p = Path(s["path"])
                if p.name.upper() == "SKILL.MD":
                    return p.parent
        return None

    def _load_mcp_servers_config(self) -> tuple[dict[str, Any], Path]:
        """带 (mtime_ns, size) 缓存地读取与 MCPManager 一致的 mcp_servers.json 配置"""
        from .mcp_manager import extract_mcp_servers_map

        mcp_cfg_path = self._get_mcp_config_path()
        try:
            st = os.stat(mcp_cfg_path)
        except OSError:
            return {}, mcp_cfg_path

        with self._cache_lock:
            if (
                self._mcp_cfg_cache
                and self._mcp_cfg_cache[0] == st.st_mtime_ns
                and self._mcp_cfg_cache[1] == st.st_size
            ):
                return self._mcp_cfg_cache[2], mcp_cfg_path

        mcp_servers: dict[str, Any] = {}
        try:
            raw_mcp = json.loads(mcp_cfg_path.read_text(encoding="utf-8-sig"))
            mcp_servers = extract_mcp_servers_map(raw_mcp)
        except Exception:
            pass

        with self._cache_lock:
            self._mcp_cfg_cache = (st.st_mtime_ns, st.st_size, mcp_servers)
        return mcp_servers, mcp_cfg_path

    def _build_dir_skill_item(
        self,
        item: Path,
        skill_md: Path,
        skill_md_stat: os.stat_result,
        default_tier: str,
        mcp_servers: dict[str, Any],
        include_content: bool,
    ) -> dict[str, Any]:
        """解析并缓存单个目录形式的四元组 Skill 条目"""
        sig = self._get_skill_cache_signature(item, skill_md_stat)
        cache_key = (str(item.resolve()), include_content)

        cached_base: dict[str, Any] | None = None
        with self._cache_lock:
            entry = self._skill_cache.get(cache_key)
            if entry and entry[0] == sig:
                cached_base = entry[1]

        if cached_base is None:
            if include_content:
                raw = skill_md.read_text(encoding="utf-8", errors="replace")
            else:
                # 列表摘要仅读取文件前 4KB 解析 YAML Frontmatter 与首个标题
                with skill_md.open("r", encoding="utf-8", errors="replace") as fh:
                    raw = fh.read(4096)

            meta = self._parse_frontmatter(raw, item.name)
            four_tuple = self._inspect_four_tuple(item, load_schema_content=False)

            cached_base = {
                "id": item.name,
                "name": meta["name"],
                "command": meta["command"],
                "version": meta.get("version") or "1.0.0",
                "category": meta.get("category") or DEFAULT_SKILL_CATEGORY,
                "updated_at": meta.get("updated_at") or "",
                "meta_type": meta["type"],
                "meta_tier": meta["tier"],
                "meta_mcp_server": meta["mcp_server"],
                "default_tier": default_tier,
                "has_tools": four_tuple["has_tools"],
                "tools": four_tuple["tools"],
                "has_knowledge": four_tuple["has_knowledge"],
                "knowledge_files": four_tuple["knowledge_files"],
                "has_schema": four_tuple["has_schema"],
                "description": meta["description"],
                "path": str(skill_md.resolve()),
                "is_builtin": item.name in self.BUILTIN_IDS,
                "environment": meta.get("environment") or {},
                "compatible": meta.get("compatible", True),
                "env_badge": meta.get("env_badge", "跨平台"),
                "supported_os": meta.get("supported_os", ["all"]),
                "has_content": True,
            }

            if include_content:
                enriched_body = meta["body"]
                manifest_lines: list[str] = []
                if four_tuple["has_tools"]:
                    manifest_lines.append(f"- 🔧 **随包专属算子 (`tools/`)**: `{', '.join(four_tuple['tools'])}`")
                if four_tuple["has_knowledge"]:
                    manifest_lines.append(f"- 📚 **FTS5 领域知识库 (`knowledge/`)**: `{', '.join(four_tuple['knowledge_files'])}`")
                if four_tuple["has_schema"]:
                    manifest_lines.append("- 📋 **结构化交付契约 (`schema.json`)**: 已启用强格式校验")
                if manifest_lines:
                    enriched_body = (
                        "### 📦 四元组容器挂载组件\n"
                        + "\n".join(manifest_lines)
                        + "\n\n---\n\n"
                        + enriched_body
                    )
                cached_base["content"] = raw
                cached_base["body"] = enriched_body

            with self._cache_lock:
                if len(self._skill_cache) >= 4096:
                    self._skill_cache.clear()
                self._skill_cache[cache_key] = (sig, cached_base)

        mcp_srv = cached_base["meta_mcp_server"] or (item.name if item.name in mcp_servers else "")
        skill_type = (
            "mcp"
            if mcp_srv or cached_base["meta_type"] == "mcp"
            else ("suite" if cached_base["default_tier"] == "commercial" or cached_base["meta_type"] == "suite" else "skill")
        )

        record: dict[str, Any] = {
            "id": cached_base["id"],
            "name": cached_base["name"],
            "command": cached_base["command"],
            "version": cached_base.get("version") or "1.0.0",
            "category": cached_base.get("category") or DEFAULT_SKILL_CATEGORY,
            "updated_at": cached_base.get("updated_at") or "",
            "type": skill_type,
            "tier": "commercial" if cached_base["default_tier"] == "commercial" else cached_base["meta_tier"],
            "mcp_server": mcp_srv,
            "mcp_enabled": bool(mcp_servers.get(mcp_srv, {}).get("enabled", False)) if mcp_srv else None,
            "has_tools": cached_base["has_tools"],
            "tools": cached_base["tools"],
            "has_knowledge": cached_base["has_knowledge"],
            "knowledge_files": cached_base["knowledge_files"],
            "has_schema": cached_base["has_schema"],
            "description": cached_base["description"],
            "path": cached_base["path"],
            "is_builtin": cached_base["is_builtin"],
            "environment": cached_base.get("environment") or {},
            "compatible": cached_base.get("compatible", True),
            "env_badge": cached_base.get("env_badge", "跨平台"),
            "supported_os": cached_base.get("supported_os", ["all"]),
            "has_content": True,
        }
        if include_content:
            record["content"] = cached_base.get("content", "")
            record["body"] = cached_base.get("body", "")
        return record

    def _build_synth_mcp_item(
        self,
        srv_name: str,
        srv_info: dict[str, Any],
        mcp_cfg_path: Path,
        include_content: bool,
    ) -> dict[str, Any]:
        """构建未绑定独立 SKILL.md 的按需 MCP 服务封装条目（兼容 stdio 与远程 HTTP/SSE）"""
        norm, transport_lines, usage_extra = self._build_mcp_transport_markdown(srv_name, srv_info)
        safe_id = self._sanitize_skill_id(srv_name)
        enabled = bool(srv_info.get("enabled", False))
        desc = norm["description"] or f"MCP 外部扩展服务 ({srv_name})"
        item: dict[str, Any] = {
            "id": safe_id,
            "name": safe_id,
            "command": f"/{safe_id}",
            "version": "1.0.0",
            "category": "插件与扩展",
            "type": "mcp",
            "tier": "community",
            "mcp_server": srv_name,
            "mcp_enabled": enabled,
            "transport": norm["transport"],
            "has_tools": False,
            "tools": [],
            "has_knowledge": False,
            "knowledge_files": [],
            "has_schema": False,
            "description": desc,
            "path": str(mcp_cfg_path.resolve()),
            "is_builtin": False,
            "has_content": True,
        }
        if include_content:
            detail_block = "\n".join(transport_lines)
            synth_body = (
                f"# MCP 服务封装说明：{srv_name}\n\n"
                f"- **服务状态**：{'🟢 已启用' if enabled else '⚪ 按需启用（可在设置或通过 Agent 设为 enabled: true）'}\n"
                f"{detail_block}\n"
                f"- **功能概述**：{desc}\n\n"
                f"## 使用方法\n"
                f"直接输入 `/{safe_id} <你的需求>`，若服务已启用则自动调用 `mcp__{srv_name}__*` 系列标准工具执行。"
                f"{usage_extra}"
            )
            item["content"] = synth_body
            item["body"] = synth_body
        return item

    def _get_list_snapshot_signature(self) -> tuple[Any, ...]:
        """采集 skills/、suites/ 目录、各子技能 SKILL.md 与 mcp_servers.json 的轻量状态签名，用于短窗口列表快照校验"""
        sig: list[Any] = []
        for root_dir in (self.skills_dir, self.suites_dir):
            try:
                sig.append(os.stat(root_dir).st_mtime_ns)
            except OSError:
                sig.append(0)
                continue
            # 遍历子目录内的 SKILL.md，确保命令行直接修改已有技能文件时能即时失效列表快照
            child_sigs: list[tuple[str, int, int]] = []
            try:
                with os.scandir(root_dir) as it:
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
        mcp_cfg_path = self._get_mcp_config_path()
        try:
            st = os.stat(mcp_cfg_path)
            sig.append((st.st_mtime_ns, st.st_size))
        except OSError:
            sig.append(None)
        return tuple(sig)

    def list_skills(
        self,
        include_content: bool = True,
        force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        """
        扫描并返回所有可用的本地 Skill、四元组容器与 MCP 封装说明列表。
        结合根目录签名 + 短窗口列表快照及 os.scandir + mtime 缓存；列表页传 include_content=False 实现 <1ms 响应。
        """
        roots_sig = self._get_list_snapshot_signature()
        now_ts = time.monotonic()

        with self._cache_lock:
            scan_epoch = self._snapshot_epoch
            if not force_refresh:
                snap = self._list_snapshot_cache.get(include_content)
                if (
                    snap
                    and snap[0] == scan_epoch
                    and (now_ts - snap[1]) < self._snapshot_ttl_seconds
                    and snap[2] == roots_sig
                ):
                    return [dict(item) for item in snap[3]]

        results: list[dict[str, Any]] = []
        mcp_servers, mcp_cfg_path = self._load_mcp_servers_config()
        bound_mcp_names: set[str] = set()

        # 同时扫描开源轨 (skills/) 与商业套件轨 (suites/)
        scan_roots: list[tuple[Path, str]] = [(self.skills_dir, "community")]
        if self.suites_dir.is_dir():
            scan_roots.append((self.suites_dir, "commercial"))

        for root_dir, default_tier in scan_roots:
            if not root_dir.is_dir():
                continue
            try:
                with os.scandir(root_dir) as it:
                    dir_entries = sorted(
                        (e for e in it if e.is_dir()),
                        key=lambda e: e.name,
                    )
            except OSError as e:
                logger.warning(f"扫描技能目录失败 {root_dir}: {e}")
                continue

            for entry in dir_entries:
                if entry.name in DEPRECATED_OLD_SKILL_IDS:
                    continue
                item = Path(entry.path)
                skill_md = item / "SKILL.md"
                try:
                    st = os.stat(skill_md)
                except OSError:
                    continue
                try:
                    record = self._build_dir_skill_item(
                        item=item,
                        skill_md=skill_md,
                        skill_md_stat=st,
                        default_tier=default_tier,
                        mcp_servers=mcp_servers,
                        include_content=include_content,
                    )
                    # 自动检测操作系统支持度：当前环境不能使用的就不显示、不加载
                    if not record.get("compatible", True):
                        continue
                    if record.get("name") in DEPRECATED_OLD_SKILL_IDS or record.get("id") in DEPRECATED_OLD_SKILL_IDS:
                        continue
                    if record.get("mcp_server"):
                        bound_mcp_names.add(record["mcp_server"])
                    results.append(record)
                except Exception as e:
                    logger.warning(f"读取 Skill {item.name} 失败: {e}")

        # 合成 mcp_servers.json 中未创建独立 SKILL.md 的按需 MCP 服务
        for srv_name, srv_info in mcp_servers.items():
            if srv_name in bound_mcp_names or not isinstance(srv_info, dict):
                continue
            results.append(
                self._build_synth_mcp_item(
                    srv_name=srv_name,
                    srv_info=srv_info,
                    mcp_cfg_path=mcp_cfg_path,
                    include_content=include_content,
                )
            )

        with self._cache_lock:
            if scan_epoch == self._snapshot_epoch:
                self._list_snapshot_cache[include_content] = (
                    scan_epoch,
                    time.monotonic(),
                    roots_sig,
                    [dict(item) for item in results],
                )

        return results

    def get_skill_detail_item(self, skill_id_or_name: str) -> dict[str, Any] | None:
        """按需获取单个扩展 Skill 或合成 MCP 服务说明的完整内容（含 content 与 body）"""
        raw_norm = (skill_id_or_name or "").strip().lstrip("/")
        if not raw_norm:
            return None

        mcp_servers, mcp_cfg_path = self._load_mcp_servers_config()
        skill_dir = self._find_skill_dir(raw_norm)
        if skill_dir:
            skill_md = skill_dir / "SKILL.md"
            try:
                st = os.stat(skill_md)
            except OSError:
                return None
            default_tier = "commercial" if skill_dir.parent.resolve() == self.suites_dir.resolve() else "community"
            return self._build_dir_skill_item(
                item=skill_dir,
                skill_md=skill_md,
                skill_md_stat=st,
                default_tier=default_tier,
                mcp_servers=mcp_servers,
                include_content=True,
            )

        target_lower = raw_norm.lower()
        for srv_name, srv_info in mcp_servers.items():
            if not isinstance(srv_info, dict):
                continue
            safe_id = self._sanitize_skill_id(srv_name)
            if safe_id.lower() == target_lower or srv_name.lower() == target_lower:
                return self._build_synth_mcp_item(
                    srv_name=srv_name,
                    srv_info=srv_info,
                    mcp_cfg_path=mcp_cfg_path,
                    include_content=True,
                )
        return None

    @staticmethod
    def _build_knowledge_project_id(workspace_root: str | None, scope: str, project_id: str = "default") -> str:
        """为工作区 L2 Skill 构造稳定的 project_id 分片隔离键"""
        if workspace_root and scope == "workspace":
            ws_norm = str(Path(workspace_root).resolve()).lower()
            return f"ws:{hashlib.sha1(ws_norm.encode('utf-8')).hexdigest()[:12]}"
        return project_id or "default"

    async def sync_skill_knowledge(
        self,
        skill_id: str,
        tenant_id: str = "default",
        project_id: str = "default",
        skill_dir_override: Path | None = None,
    ) -> int:
        """
        [四元组第3组件: knowledge/]
        按文件 SHA256 幂等水位线将 skills/<skill_id>/knowledge/ 下的文档切块同步至 SQLite FTS5 引擎。
        若文件未发生修改，耗时 <1ms 零重复计算。
        """
        skill_dir = skill_dir_override if (skill_dir_override and skill_dir_override.is_dir()) else self._find_skill_dir(skill_id)
        if not skill_dir:
            return 0
        kb_dir = skill_dir / "knowledge"
        if not kb_dir.exists() or not kb_dir.is_dir():
            return 0

        synced_chunks = 0
        async with db_manager.get_connection() as conn:
            for kb_file in sorted(kb_dir.iterdir()):
                if not kb_file.is_file() or kb_file.suffix.lower() not in (".md", ".txt", ".csv", ".json"):
                    continue
                raw_bytes = kb_file.read_bytes()
                f_hash = hashlib.sha256(raw_bytes).hexdigest()[:16]

                async with conn.execute(
                    """
                    SELECT COUNT(1) as cnt FROM skill_knowledge_chunks
                    WHERE skill_id = ? AND project_id = ? AND file_name = ? AND file_hash = ?
                    """,
                    (skill_dir.name, project_id, kb_file.name, f_hash),
                ) as cur:
                    row = await cur.fetchone()
                    if row and row["cnt"] > 0:
                        continue

                # 文件新增或已变更，先清除该作用域下同文件的旧分片，再重新切块写入
                await conn.execute(
                    """
                    DELETE FROM skill_knowledge_chunks
                    WHERE skill_id = ? AND project_id = ? AND file_name = ?
                    """,
                    (skill_dir.name, project_id, kb_file.name),
                )
                text = raw_bytes.decode("utf-8", errors="replace").strip()
                if not text:
                    continue

                # 按段落/标题智能切分为约 500~800 字符的知识分片
                paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
                chunks: list[str] = []
                buf = ""
                for p in paragraphs:
                    if len(buf) + len(p) <= 700:
                        buf = f"{buf}\n\n{p}".strip() if buf else p
                    else:
                        if buf:
                            chunks.append(buf)
                        buf = p[:1200]
                if buf:
                    chunks.append(buf)

                for idx, chunk_text in enumerate(chunks):
                    chunk_id = f"skc_{skill_dir.name}_{uuid.uuid4().hex[:8]}"
                    await conn.execute(
                        """
                        INSERT INTO skill_knowledge_chunks
                        (id, skill_id, tenant_id, project_id, file_name, file_hash, chunk_index, content)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (chunk_id, skill_dir.name, tenant_id, project_id, kb_file.name, f_hash, idx, chunk_text),
                    )
                    synced_chunks += 1
            await conn.commit()
        return synced_chunks

    async def search_knowledge(
        self,
        skill_name: str,
        query: str,
        limit: int = 5,
        tenant_id: str = "default",
        project_id: str = "default",
        workspace_root: str | None = None,
    ) -> str:
        """
        基于 SQLite FTS5 BM25 毫秒级检索指定 Skill `knowledge/` 目录下的领域规程与参考资料。
        支持工作区 L2 同名覆盖技能优先检索。
        """
        skill_dir, scope = self.resolve_skill_dir_with_scope(skill_name, workspace_root=workspace_root)
        if not skill_dir:
            return f"Error: 未找到名为 '{skill_name}' 的 Skill。"

        eff_project_id = self._build_knowledge_project_id(workspace_root, scope, project_id=project_id)
        await self.sync_skill_knowledge(
            skill_dir.name,
            tenant_id=tenant_id,
            project_id=eff_project_id,
            skill_dir_override=skill_dir,
        )

        tokens = [t for t in re.split(r"[\s,.;:!?，。；：！？、/\\]+", (query or "").strip()) if len(t) >= 2]
        rows_found: list[dict[str, Any]] = []

        async with db_manager.get_connection() as conn:
            if tokens:
                trigram_tokens = [t for t in tokens if len(t) >= 3]
                if trigram_tokens:
                    fts_expr = " OR ".join([f'"{t.replace(chr(34), "")}"' for t in trigram_tokens[:6]])
                    try:
                        async with conn.execute(
                            """
                            SELECT c.file_name, c.chunk_index, c.content, bm25(skill_knowledge_fts) as score
                            FROM skill_knowledge_fts f
                            JOIN skill_knowledge_chunks c ON c.id = f.chunk_id
                            WHERE f.skill_id = ? AND c.project_id = ? AND skill_knowledge_fts MATCH ?
                            ORDER BY score ASC
                            LIMIT ?
                            """,
                            (skill_dir.name, eff_project_id, fts_expr, limit),
                        ) as cur:
                            rows_found = [dict(r) for r in await cur.fetchall()]
                    except Exception:
                        pass

            # 若短词未命中 trigram，回退 LIKE 检索或返回前 N 个核心分片
            if not rows_found:
                like_kw = f"%{tokens[0]}%" if tokens else "%"
                async with conn.execute(
                    """
                    SELECT file_name, chunk_index, content
                    FROM skill_knowledge_chunks
                    WHERE skill_id = ? AND project_id = ? AND content LIKE ?
                    ORDER BY chunk_index ASC
                    LIMIT ?
                    """,
                    (skill_dir.name, eff_project_id, like_kw, limit),
                ) as cur:
                    rows_found = [dict(r) for r in await cur.fetchall()]

        if not rows_found:
            return f"提示: Skill `{skill_dir.name}` 的 knowledge/ 知识库中未检索到与 '{query}' 匹配的条目。"

        out_lines = [f"### 📚 Skill `{skill_dir.name}` 领域知识库 (FTS5 BM25) 检索结果："]
        for i, r in enumerate(rows_found, 1):
            out_lines.append(f"#### [{i}] 来源文件: `{r['file_name']}` (分片 #{r['chunk_index']})\n{r['content']}")
        return "\n\n".join(out_lines)

    async def execute_skill_tool(
        self,
        skill_name: str,
        script_name: str,
        arguments: dict[str, Any] | None = None,
        workspace_root: str | None = None,
    ) -> str:
        """
        [四元组第2组件: tools/]
        在受控隔离环境中执行指定 Skill 随包挂载的确定性算子脚本 (`skills/<id>/tools/<script_name>`)。
        支持通过命令行 JSON 参数或环境变量传入参数，彻底杜绝大模型复杂计算幻觉。
        """
        skill_dir, _ = self.resolve_skill_dir_with_scope(skill_name, workspace_root=workspace_root)
        if not skill_dir:
            return f"Error: 未找到名为 '{skill_name}' 的 Skill。"

        raw_scr = (script_name or "").strip().replace("\\", "/")
        if not raw_scr:
            return "Error: 未指定有效的算子文件名 script_name。"

        # 智能匹配脚本位置：支持直接传入相对路径 (如 scripts/pipeline.py, tools/validator.py)、或者仅文件名
        target_script: Path | None = None
        base_name = os.path.basename(raw_scr)
        candidates: list[Path] = [
            skill_dir / raw_scr,
            skill_dir / "scripts" / raw_scr,
            skill_dir / "tools" / raw_scr,
            skill_dir / "scripts" / base_name,
            skill_dir / "tools" / base_name,
            skill_dir / base_name,
        ]
        if not raw_scr.endswith(".py"):
            candidates.extend([
                skill_dir / f"{raw_scr}.py",
                skill_dir / "scripts" / f"{raw_scr}.py",
                skill_dir / "tools" / f"{raw_scr}.py",
                skill_dir / "scripts" / f"{base_name}.py",
                skill_dir / "tools" / f"{base_name}.py",
                skill_dir / f"{base_name}.py",
            ])

        for c in candidates:
            if c.is_file():
                target_script = c.resolve()
                break

        if not target_script or not target_script.is_file():
            return f"Error: 在 Skill `{skill_dir.name}` 下未找到算子脚本 `{script_name}`（已检索 scripts/、tools/ 与根目录）。"

        args_json = json.dumps(arguments or {}, ensure_ascii=False)
        merged_env = os.environ.copy()
        merged_env["PYTHONIOENCODING"] = "utf-8"
        merged_env["SKILL_TOOL_ARGS"] = args_json

        ext = target_script.suffix.lower()
        if ext == ".py":
            py_interp = resolve_python_interpreter()
            if not py_interp:
                return "Error: 当前为独立打包运行环境且本机未安装 Python 解释器，无法执行 `.py` 算子脚本；请先安装 Python 3 并加入 PATH。"
            cmd_list = [py_interp, str(target_script), args_json]
        elif ext == ".js":
            cmd_list = ["node", str(target_script), args_json]
        elif ext == ".ps1":
            cmd_list = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(target_script), args_json]
        else:
            return f"Error: 暂不支持直接运行后缀为 '{ext}' 的算子文件。"

        def _run_sync() -> tuple[int, str, str]:
            proc = subprocess.run(
                cmd_list,
                cwd=str(skill_dir),
                env=merged_env,
                input=args_json,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30.0,
                **get_silent_subprocess_kwargs(),
            )
            return proc.returncode, proc.stdout, proc.stderr

        try:
            code, stdout, stderr = await asyncio.to_thread(_run_sync)
            output = (stdout or "").strip()
            if stderr and stderr.strip():
                output = f"{output}\n[STDERR]:\n{stderr.strip()}".strip()
            return (
                f"✅ Skill 算子 `{skill_dir.name}/tools/{target_script.name}` 执行完成 (exit_code={code}):\n"
                f"{output or '(无标准输出)'}"
            )
        except Exception as e:
            return f"Error: 执行 Skill 算子 `{target_script.name}` 异常: {e}"

    def validate_output_schema(
        self,
        skill_name: str,
        assistant_text: str,
        workspace_root: str | None = None,
    ) -> tuple[bool, str]:
        """
        [四元组第4组件: schema.json]
        若激活的 Skill 包含 `schema.json`，对模型最终输出的 JSON 数据块进行必填字段与类型契约校验。
        """
        skill_dir, _ = self.resolve_skill_dir_with_scope(skill_name, workspace_root=workspace_root)
        if not skill_dir:
            return True, ""
        schema_file = skill_dir / "schema.json"
        if not schema_file.exists():
            return True, ""

        try:
            schema = json.loads(schema_file.read_text(encoding="utf-8", errors="replace"))
            if not isinstance(schema, dict):
                return True, ""
        except Exception:
            return True, ""

        # 提取回复中的 ```json ... ``` 代码块或顶层 JSON 对象
        json_match = re.search(r"```json\s*(.*?)\s*```", assistant_text or "", re.DOTALL | re.IGNORECASE)
        candidate_str = json_match.group(1).strip() if json_match else (assistant_text or "").strip()

        try:
            data = json.loads(candidate_str)
        except Exception as e:
            return False, f"回复未包含合法的 JSON 结构块（违反 `{skill_dir.name}/schema.json` 交付契约）: {e}"

        required_fields = schema.get("required", [])
        if isinstance(required_fields, list) and isinstance(data, dict):
            missing = [req for req in required_fields if req not in data]
            if missing:
                return False, f"输出的 JSON 缺少 `{skill_dir.name}/schema.json` 规定的必填字段: {missing}"

        return True, ""

    def resolve_slash_commands(
        self,
        user_query: str,
        workspace_root: str | None = None,
    ) -> list[dict[str, Any]]:
        """
        安全提取用户输入中的所有合法 `/command` 指令并按出现顺序去重返回匹配的 Skill 列表。
        L2 工作区私有技能优先覆盖 L1 全局技能；自动排除路径 (/usr/bin, ./a/b) 与 URL (https://.../api)。
        """
        q = (user_query or "").strip()
        if not q or "/" not in q:
            return []

        raw_tokens = [m.group(1) for m in _SLASH_COMMAND_TOKEN_RE.finditer(q)]
        if not raw_tokens:
            return []

        # 预建 L2 工作区映射表（同一轮仅扫描一次目录）与 L1 全局映射表
        ws_entries: list[dict[str, Any]] = []
        if workspace_root:
            ws_path = Path(workspace_root).resolve()
            for ws_root in (ws_path / "skills", ws_path / ".agenthub" / "skills"):
                if not ws_root.is_dir():
                    continue
                try:
                    for item in sorted(ws_root.iterdir(), key=lambda p: p.name):
                        if not item.is_dir():
                            continue
                        md_file = item / "SKILL.md"
                        if not md_file.is_file():
                            continue
                        raw = md_file.read_text(encoding="utf-8", errors="replace")[:4096]
                        meta = self._parse_frontmatter(raw, item.name)
                        ws_entries.append({
                            "id": item.name,
                            "name": meta["name"],
                            "command": meta["command"],
                            "version": meta.get("version") or "1.0.0",
                            "category": meta.get("category") or DEFAULT_SKILL_CATEGORY,
                            "type": meta["type"] or "skill",
                            "description": meta["description"],
                            "path": str(md_file.resolve()),
                            "scope": "workspace",
                        })
                except OSError:
                    continue

        global_skills = self.list_skills(include_content=False)

        matched: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for tok in raw_tokens:
            bare_token = tok.lower()
            slash_token = f"/{bare_token}"
            hit: dict[str, Any] | None = None

            for sk in ws_entries:
                if (
                    sk["command"].lower() == slash_token
                    or sk["id"].lower() == bare_token
                    or sk["name"].lower() == bare_token
                ):
                    hit = dict(sk)
                    break

            if hit is None:
                for sk in global_skills:
                    if (
                        sk["command"].lower() == slash_token
                        or sk["id"].lower() == bare_token
                        or sk["name"].lower() == bare_token
                    ):
                        hit = dict(sk)
                        break

            if hit is not None:
                dedup_key = hit["id"].lower()
                if dedup_key not in seen_ids:
                    seen_ids.add(dedup_key)
                    matched.append(hit)

        return matched

    def resolve_slash_command(
        self,
        user_query: str,
        workspace_root: str | None = None,
    ) -> dict[str, Any] | None:
        """
        根据用户输入匹配首个 `/xxx` 对应的 Skill（L2 工作区私有技能高优覆盖 L1 全局技能）或 MCP 说明。
        """
        matches = self.resolve_slash_commands(user_query, workspace_root=workspace_root)
        return matches[0] if matches else None

    def save_skill(
        self,
        name: str,
        description: str,
        content: str,
        skill_id: str | None = None,
        command: str | None = None,
        version: str | None = None,
        updated_at: str | None = None,
    ) -> dict[str, Any]:
        """创建或更新自定义本地 Skill (写入 skills/<id>/SKILL.md 并强制规范化)"""
        safe_id = self._sanitize_skill_id(skill_id or name)
        target_dir = self.skills_dir / safe_id
        target_dir.mkdir(parents=True, exist_ok=True)
        skill_md = target_dir / "SKILL.md"
        if skill_md.is_file():
            from ..skills.skill_version_service import snapshot_skill_before_write
            snapshot_skill_before_write(target_dir, source="api_save")

        clean_body = (content or "").strip()
        cmd_str = (command or f"/{safe_id}").strip()
        if not cmd_str.startswith("/"):
            cmd_str = f"/{cmd_str}"
        ver_str = normalize_version_str(version) if version else ""
        upd_str = (updated_at or "").strip()

        if clean_body.startswith("---"):
            full_md = clean_body + "\n"
        else:
            ver_line = f"version: {ver_str or '1.0.0'}\n"
            upd_line = f"updated_at: {upd_str}\n" if upd_str else ""
            full_md = (
                f"---\n"
                f"name: {safe_id}\n"
                f"command: {cmd_str}\n"
                f"{ver_line}"
                f"{upd_line}"
                f"type: skill\n"
                f"description: {description.strip() or '自定义专业技能规程'}\n"
                f"---\n\n"
                f"{clean_body}\n"
            )
        skill_md.write_text(full_md, encoding="utf-8")
        normalized_path = self.normalize_skill_file(skill_md)
        raw_final = normalized_path.read_text(encoding="utf-8", errors="replace")
        meta = self._parse_frontmatter(raw_final, safe_id)
        return {
            "id": safe_id,
            "name": meta["name"],
            "command": meta["command"],
            "version": meta.get("version") or "1.0.0",
            "category": meta.get("category") or DEFAULT_SKILL_CATEGORY,
            "updated_at": meta.get("updated_at") or "",
            "type": meta["type"],
            "description": meta["description"],
            "path": str(normalized_path.resolve()),
            "content": raw_final,
            "body": meta["body"],
        }

    def import_skill_markdown(self, raw_md: str, filename_hint: str = "") -> dict[str, Any]:
        """从导入的 SKILL.md 文本解析 Frontmatter 并自动落盘至 skills/ 目录"""
        fallback_slug = Path(filename_hint or "imported-skill").stem
        if fallback_slug.upper() == "SKILL":
            fallback_slug = "imported-skill"
        meta = self._parse_frontmatter(raw_md, fallback_slug)
        return self.save_skill(
            name=meta["name"],
            description=meta["description"],
            content=raw_md,
            skill_id=meta["name"],
            command=meta["command"],
        )

    async def install_from_repo_or_url(self, source: str) -> dict[str, Any]:
        """
        [1秒装 Skill] 支持从 GitHub 简写 (`github:owner/repo[/subpath]`)、Git 仓库 URL 或 Raw SKILL.md URL 一键拉取安装四元组 Skill。
        """
        src = (source or "").strip()
        if not src:
            raise ValueError("安装源地址不能为空")

        # 情况 1: 直接指向单个 SKILL.md 或 .md 的 HTTP URL
        if src.startswith(("http://", "https://")) and (src.endswith(".md") or "raw.githubusercontent.com" in src):
            async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
                resp = await client.get(src)
                resp.raise_for_status()
                slug = Path(src.split("?")[0]).parent.name or "remote-skill"
                return self.import_skill_markdown(resp.text, filename_hint=slug)

        # 情况 2: github:owner/repo[/subpath] 或 GitHub 仓库 URL，使用 git clone --depth 1 拉取整个四元组目录
        subpath = ""
        repo_url = src
        if src.startswith("github:"):
            parts = src[len("github:"):].strip("/").split("/")
            if len(parts) < 2:
                raise ValueError("github: 格式应为 github:owner/repo 或 github:owner/repo/subpath")
            owner, repo = parts[0], parts[1]
            subpath = "/".join(parts[2:])
            repo_url = f"https://github.com/{owner}/{repo}.git"
        elif "github.com/" in src and "/tree/" in src:
            # 解析形如 https://github.com/owner/repo/tree/main/skills/my-skill
            m = re.match(r"https?://github\.com/([^/]+)/([^/]+)/tree/[^/]+/(.*)", src)
            if m:
                repo_url = f"https://github.com/{m.group(1)}/{m.group(2)}.git"
                subpath = m.group(3).strip("/")

        def _clone_and_install() -> dict[str, Any]:
            with tempfile.TemporaryDirectory() as tmpdir:
                proc = subprocess.run(
                    ["git", "clone", "--depth", "1", repo_url, tmpdir],
                    capture_output=True,
                    text=True,
                    timeout=45.0,
                    **get_silent_subprocess_kwargs(),
                )
                if proc.returncode != 0:
                    raise RuntimeError(f"Git 克隆失败: {proc.stderr.strip()}")

                source_root = Path(tmpdir) / subpath if subpath else Path(tmpdir)
                if not source_root.exists():
                    raise FileNotFoundError(f"仓库中不存在子路径: {subpath}")

                # 查找包含 SKILL.md 的目录
                skill_Candidate = source_root if (source_root / "SKILL.md").exists() else None
                if not skill_Candidate:
                    for p in source_root.rglob("SKILL.md"):
                        skill_Candidate = p.parent
                        break
                if not skill_Candidate:
                    raise FileNotFoundError("未在该仓库中找到标准的 SKILL.md 文件")

                raw_name = skill_Candidate.name
                if raw_name == Path(tmpdir).name:
                    raw_name = Path(repo_url.rstrip("/")).stem
                safe_id = self._sanitize_skill_id(raw_name)
                target_dir = self.skills_dir / safe_id
                if target_dir.exists():
                    shutil.rmtree(target_dir, ignore_errors=True)
                shutil.copytree(
                    skill_Candidate,
                    target_dir,
                    ignore=shutil.ignore_patterns(".git", "__pycache__", "node_modules"),
                )
                norm_md = self.normalize_skill_file(target_dir / "SKILL.md")
                raw_txt = norm_md.read_text(encoding="utf-8", errors="replace")
                meta = self._parse_frontmatter(raw_txt, safe_id)
                return {
                    "id": safe_id,
                    "name": meta["name"],
                    "command": meta["command"],
                    "description": meta["description"],
                    "path": str(norm_md.resolve()),
                }

        return await asyncio.to_thread(_clone_and_install)

    def delete_skill(self, skill_id: str) -> bool:
        """删除指定的本地 Skill 目录"""
        safe_id = os.path.basename((skill_id or "").strip())
        if not safe_id:
            return False
        target_dir = self.skills_dir / safe_id
        if not target_dir.exists() or not target_dir.is_dir():
            return False
        shutil.rmtree(target_dir, ignore_errors=True)
        self.invalidate_cache()
        return True

    def get_skill_dev_spec_prompt(self) -> str:
        """生成 Skill-as-a-Folder 四元组与 MCP 热加载开发标准规范（按需注入）"""
        return (
            "### 📏 系统级 Skill-as-a-Folder 四元组与 MCP 热加载标准规范（强制遵守）：\n"
            "当用户要求你创建/开发新的 SKILL（或触发 `/new-skill`）或接入 MCP 服务时，**必须遵守以下标准**：\n"
            "1. **统一命名规范（kebab-case）**：\n"
            "   - 所有 `skill-id`、`mcp-server-id` 及 `/command` 必须使用小写英文单词加连字符（`kebab-case`，如 `invoice-auditor`、`/audit`）。\n"
            "2. **Skill-as-a-Folder 四元组目录标准（`skills/<skill-id>/`）**：\n"
            "   - `skills/<skill-id>/SKILL.md`（**必选**）：顶部含 YAML Frontmatter（`name`, `command: /xxx`, `type: skill|mcp`, `description`），正文包含功能概述、快捷指令用法示例与执行 SOP；\n"
            "   - `skills/<skill-id>/tools/<tool_name>.py`（**可选**）：当技能涉及精确数值计算、复杂规则校验或外部脚本时，编写独立 Python 脚本放在 `tools/` 下（脚本从 `sys.argv[1]` 或环境变量 `SKILL_TOOL_ARGS` 读取 JSON 参数并打印结果），通过 `run_skill_tool` 调用；\n"
            "   - `skills/<skill-id>/knowledge/*.md`（**可选**）：存放长篇行业规程、标准模板或参考资料，系统自动挂载至 SQLite FTS5，通过 `search_skill_knowledge` 毫秒级按需检索；\n"
            "   - `skills/<skill-id>/schema.json`（**可选**）：定义结构化输出的 JSON Schema 契约（含 `required` 字段列表）。\n"
            "3. **开发 MCP 服务必配伴生 SKILL 说明**：\n"
            "   - 编写 `mcp_servers/<server-id>/server.py` 并注册至 `mcp_servers.json` 后，必须同步创建 `skills/<server-id>/SKILL.md`（`type: mcp`、`mcp_server: <server-id>`），以便用户在输入框输入 `/` 时能直接查看完整说明书。\n"
            "4. **绝对红线**：系统底层已实现四元组目录与 `mcp_servers.json` 全自动热加载，**严禁新建或修改任何前端 React 组件（如 `src/components/...`）**！"
        )

    def get_skills_summary_prompt(self, include_dev_spec: bool = False) -> str:
        """生成适配当前宿主机环境的可用 Skill/MCP 列表摘要；自动过滤不兼容当前环境的技能"""
        skills = self.list_skills(include_content=False)
        # 环境过滤：当前系统完全兼容的技能优先展示，不兼容的技能不注入提示词
        compatible_skills = [s for s in skills if s.get("compatible", True)]
        current_os_desc = get_current_os().upper()
        lines = [f"### 🧩 已挂载的本地专业技能包与 MCP 封装规程 (环境: {current_os_desc})："]
        if compatible_skills:
            lines.append(
                "当任务匹配以下技能或用户输入对应 `/命令` 时，请调用 `load_skill_detail(skill_name)` 激活；"
                "若技能含 `knowledge/` 可调用 `search_skill_knowledge` 检索规程，含 `tools/` 可调用 `run_skill_tool` 执行随包算子："
            )
            for s in compatible_skills:
                tag = "[MCP封装]" if s.get("type") == "mcp" else ("[Pro套件]" if s.get("type") == "suite" else "[SKILL]")
                extras = []
                badge = s.get("env_badge")
                if badge and badge != "跨平台":
                    extras.append(f"🖥️{badge}")
                if s.get("has_tools"):
                    extras.append("🔧含算子")
                if s.get("has_knowledge"):
                    extras.append("📚含知识库")
                if s.get("has_schema"):
                    extras.append("📋含Schema契约")
                bound_mcps = s.get("mcp_servers") or ([s["mcp_server"]] if s.get("mcp_server") else [])
                if bound_mcps:
                    extras.append(f"🔌MCP:{','.join(bound_mcps)}")
                extra_str = f" ({'/'.join(extras)})" if extras else ""
                ver_tag = f" v{s.get('version', '1.0.0')}"
                lines.append(f"- {tag} `{s['name']}`{ver_tag} (快捷命令 `{s['command']}`){extra_str}: {s['description']}")
        else:
            lines.append("（当前暂无适用于本环境的本地技能包）")

        if include_dev_spec:
            lines.append("\n" + self.get_skill_dev_spec_prompt())
        return "\n".join(lines)

    def resolve_mcp_servers_for_skills(
        self,
        skill_ids: list[str] | None,
        workspace_root: str | None = None,
    ) -> list[str]:
        """根据一组 Skill 标识（支持 name / l1_name / l2_name / /command）解析其绑定的全部 MCP 服务名列表。"""
        if not skill_ids:
            return []
        collected: list[str] = []
        for raw_sid in skill_ids:
            sid = str(raw_sid or "").strip()
            if not sid:
                continue
            # 兼容前端/仓储中可能携带的 l1_ / l2_ 前缀
            cand_names = [sid]
            if sid.startswith(("l1_", "l2_")) and len(sid) > 3:
                cand_names.append(sid[3:])
            skill_dir = None
            for cand in cand_names:
                resolved_dir, _ = self.resolve_skill_dir_with_scope(cand, workspace_root=workspace_root)
                if resolved_dir is not None:
                    skill_dir = resolved_dir
                    break
            if skill_dir is None:
                continue
            md_file = skill_dir / "SKILL.md"
            if not md_file.is_file():
                continue
            try:
                raw_md = md_file.read_text(encoding="utf-8", errors="replace")[:4096]
                meta = self._parse_frontmatter(raw_md, skill_dir.name)
                for srv in meta.get("mcp_servers") or []:
                    if srv and srv not in collected:
                        collected.append(srv)
            except Exception as err:
                logger.debug(f"[SkillLoader] 解析 Skill `{sid}` 关联 MCP 跳过: {err}")
        return collected

    def get_full_skill_markdown(
        self,
        skill_name: str,
        workspace_root: str | None = None,
    ) -> str:
        """
        当模型调用 load_skill_detail 或用户输入 /command 激活某 Skill 时，
        返回完整 SKILL.md 规程，并自动附上该 Skill 挂载的 `tools/`、`knowledge/`（含实战避坑摘要）、`schema.json` 调用指引。
        支持 L2 工作区私有技能同名高优覆盖。
        """
        skill_dir, scope = self.resolve_skill_dir_with_scope(skill_name, workspace_root=workspace_root)
        if not skill_dir:
            # 尝试匹配合成的按需 MCP 说明
            detail_item = self.get_skill_detail_item(skill_name)
            if detail_item:
                return detail_item.get("content", "")
            return f"Error: 未找到名为 '{skill_name}' 的 Skill。"

        target_md = skill_dir / "SKILL.md"
        try:
            raw_md = target_md.read_text(encoding="utf-8", errors="replace")
            meta = self._parse_frontmatter(raw_md, skill_dir.name)
            four_tuple = self._inspect_four_tuple(skill_dir)
            addon_sections: list[str] = [
                f"> 🏷️ Skill 标识: `{skill_dir.name}` · 指令 `{meta['command']}` · 版本 `v{meta.get('version') or '1.0.0'}`"
            ]

            if scope == "workspace":
                addon_sections.append(
                    f"> 🏷️ 当前激活为 **工作区私有 Skill (`{skill_dir.name}`)**，优先覆盖同名的全局底座技能。"
                )
            bound_mcps = list(meta.get("mcp_servers") or [])
            if bound_mcps:
                mcp_bullets = "\n".join(
                    f"- `{srv}`（工具前缀：`mcp__{srv}__*`）" for srv in bound_mcps
                )
                addon_sections.append(
                    f"### 🔌 本技能已关联绑定的 MCP 服务（系统已自动预激活）\n"
                    f"执行本技能规程时，优先直接调用以下 MCP 服务提供的工具：\n"
                    f"{mcp_bullets}\n"
                    f"- 若工具列表尚未出现上述服务下的具体工具，可先调用 `discover_mcp_tools({{\"server_names\": {json.dumps(bound_mcps, ensure_ascii=False)}}})` 立即拉取完整工具 Schema。"
                )
            if four_tuple.get("has_tools"):
                tool_lines = []
                for t in four_tuple.get("tool_details", []):
                    tool_lines.append(f"- `{t['rel_path']}` (物理绝对路径: `{t['abs_path']}`)")
                first_tool_rel = four_tuple["tools"][0] if four_tuple.get("tools") else "pipeline.py"
                first_tool_abs = (
                    four_tuple["tool_details"][0]["abs_path"]
                    if four_tuple.get("tool_details")
                    else str((skill_dir / first_tool_rel).resolve())
                )
                addon_sections.append(
                    f"### 🔧 已封装的高可靠专属算子脚本（必须优先直接执行，严禁重复编写）：\n"
                    f"当前 Skill 已随包封装了以下开箱即用的成熟执行脚本：\n"
                    + "\n".join(tool_lines) + "\n\n"
                    f"**执行方式（两种均可，推荐首选专用工具）：**\n"
                    f"1. **专用工具调用**：`<tool_call name=\"run_skill_tool\">{{\"skill_name\": \"{skill_dir.name}\", \"script_name\": \"{first_tool_rel}\", \"arguments\": {{...}}}}</tool_call>`\n"
                    f"2. **本地终端命令调用**：`<tool_call name=\"execute_local_command\"><command>python \"{first_tool_abs}\" [参数]</command></tool_call>`\n\n"
                    f"⚠️ **【铁律红线 —— 优先复用既有脚本，严禁重复造轮子】**：\n"
                    f"当前 Skill 已经封装了成熟的执行脚本，处理本次任务时**必须优先直接调用上述已有脚本**！\n"
                    f"**绝对严禁**在当前工作区内私自调用 `write_local_file` 重写一个同名或相同功能的临时 `.py` 脚本！\n"
                    f"只有当执行已有脚本遇到异常、报错或确需修补特定参数时，才允许基于错误堆栈对原脚本进行定向排查自愈或编写补充适配逻辑。"
                )
            if four_tuple["has_knowledge"]:
                addon_sections.append(
                    f"### 📚 已挂载的 FTS5 领域知识库 (`{skill_dir.name}/knowledge/`)\n"
                    f"- 包含文档: `{', '.join(four_tuple['knowledge_files'])}`\n"
                    f"- 检索方式: 需要查阅具体条款或模板时，请调用 `<tool_call name=\"search_skill_knowledge\">"
                    f"{{\"skill_name\": \"{skill_dir.name}\", \"query\": \"关键词\"}}</tool_call>` 进行 BM25 毫秒级按需召回。"
                )
            playbook_highlights = self.extract_playbook_highlights(skill_dir, max_entries=5)
            if playbook_highlights:
                addon_sections.append(
                    f"### 💡 实战避坑守则与演进经验摘要 (`{skill_dir.name}/knowledge/experience_playbook.md`)\n"
                    f"以下为从历史真实故障自愈与人工纠偏中沉淀的高优经验，执行前请务必对照遵守：\n\n"
                    f"{playbook_highlights}"
                )
            if four_tuple["has_schema"] and four_tuple["schema"]:
                addon_sections.append(
                    f"### 📋 强制结构化输出契约 (`{skill_dir.name}/schema.json`)\n"
                    f"在最终交付结果中，必须包含符合以下 JSON Schema 契约的 ```json 代码块：\n"
                    f"```json\n{json.dumps(four_tuple['schema'], ensure_ascii=False, indent=2)}\n```"
                )

            if addon_sections:
                return raw_md.strip() + "\n\n---\n" + "\n\n".join(addon_sections)
            return raw_md
        except Exception as e:
            return f"Error: 读取 Skill 失败: {e}"


skill_loader = SkillLoader()
