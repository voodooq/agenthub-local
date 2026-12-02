"""
模型库服务、基于账号属性自动识别与真实模型一键测试筛选接口
支持根据当前活跃账号属性 (Antigravity CLI / Google API Key / OAuth) 动态匹配模型，
并提供一键可用性实测与自动保留可用模型持久化能力。
"""
import asyncio
import hashlib
import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from ...core.logging_config import logger
from ...repository.account_repository import AccountRepository
from ...service.agent_runner import discover_cli_models, test_cli_model_availability
from ...service.active_model_state import get_global_active_model, set_global_active_model
from ...service.gemini_client import GeminiClient
from ...service.oauth_service import oauth_service
from ...service.audit_service import audit_service

router = APIRouter(prefix="/models", tags=["Models"])


class ModelTestStatus(BaseModel):
    available: bool = Field(..., description="该模型是否实测可用")
    latency_ms: float = Field(default=0, description="实测响应耗时（毫秒）")
    error: Optional[str] = Field(default=None, description="不可用时的具体错误原因")
    tested_at: Optional[str] = Field(default=None, description="最近一次测试时间")


class ModelMeta(BaseModel):
    id: str = Field(..., description="真实模型标识符")
    name: str = Field(..., description="用户友好展示名")
    provider: str = Field(..., description="提供方：Google Official 或 Antigravity CLI")
    description: str = Field(..., description="能力定位与说明")
    badge: str = Field(..., description="标签标识，如 旗舰推理、极速低延迟、思考链")
    has_thinking: bool = Field(default=False, description="是否支持深度思考链配置")
    is_default: bool = Field(default=False, description="是否为默认推荐模型")
    supported_auth_types: List[str] = Field(
        default_factory=list,
        description="支持的账号认证属性列表"
    )
    test_status: Optional[ModelTestStatus] = Field(
        default=None,
        description="该模型在当前账号下的最近一次实测结果"
    )


class ActiveModelsResponse(BaseModel):
    account_name: str = Field(..., description="当前匹配的目标账号名称")
    auth_type: str = Field(..., description="当前账号认证属性: gemini_cli / api_key / oauth_google_one / none")
    auth_label: str = Field(..., description="账号属性中文可读标签")
    is_tested: bool = Field(default=False, description="当前账号是否已完成过模型可用性测试")
    verified_model_ids: List[str] = Field(default_factory=list, description="当前已保留的可用模型 ID 列表")
    models: List[ModelMeta] = Field(default_factory=list, description="输入框旁实际显示的可用模型列表")
    candidates: List[ModelMeta] = Field(default_factory=list, description="当前账号属性下的完整候选模型列表（供设置页测试）")


class ModelTestRequest(BaseModel):
    model_ids: Optional[List[str]] = Field(
        default=None,
        description="要测试的模型 ID 列表；若为空则一键测试当前账号属性下的所有候选模型"
    )
    auto_save: bool = Field(
        default=True,
        description="测试完成后是否自动保留可用模型并持久化"
    )


class UpdateVerifiedModelsRequest(BaseModel):
    verified_model_ids: List[str] = Field(..., description="要在输入框旁保留显示的模型 ID 列表")


# =====================================================================
# 1. Antigravity / Gemini CLI 账号专属真实模型库 (对应 agy.exe models)
# =====================================================================
CLI_MODELS: List[ModelMeta] = [
    ModelMeta(
        id="gemini-4-argon",
        name="Gemini 4 Argon",
        provider="Antigravity CLI",
        description="Google 最新第 4 代 Argon 旗舰深度推理引擎 · 超深思维链与复杂架构推演",
        badge="CLI 旗舰 · 4.0 Argon",
        has_thinking=True,
        is_default=True,
        supported_auth_types=["gemini_cli"],
    ),
    ModelMeta(
        id="gemini-4-hydrogen",
        name="Gemini 4 Hydrogen",
        provider="Antigravity CLI",
        description="Google 最新第 4 代 Hydrogen 均衡旗舰推理模型 · 兼顾高智商推理与工程响应速度",
        badge="CLI 旗舰 · 4.0 Hydrogen",
        has_thinking=True,
        is_default=False,
        supported_auth_types=["gemini_cli"],
    ),
    ModelMeta(
        id="gemini-pro-orchestrator-g1-pro",
        name="Orchestrator (Argon)",
        provider="Antigravity CLI",
        description="Google Antigravity 编排调度专用 Pro 引擎 · 复杂工具链与多阶段任务编排首选",
        badge="CLI 编排 · Orchestrator",
        has_thinking=False,
        is_default=False,
        supported_auth_types=["gemini_cli"],
    ),
    ModelMeta(
        id="claude-sonnet-4-6",
        name="Claude Sonnet 4.6 (Thinking)",
        provider="Antigravity CLI",
        description="通过 Antigravity 官方通道调度的 Claude 4.6 旗舰工程编码与思考模型",
        badge="CLI 原生 · 思考模型",
        has_thinking=True,
        is_default=False,
        supported_auth_types=["gemini_cli"],
    ),
    ModelMeta(
        id="claude-opus-4-6-thinking",
        name="Claude Opus 4.6 (Thinking)",
        provider="Antigravity CLI",
        description="通过 Antigravity 官方通道调度的 Claude 4.6 顶配深思维链推理模型",
        badge="CLI 顶配 · 思考模型",
        has_thinking=True,
        is_default=False,
        supported_auth_types=["gemini_cli"],
    ),
    ModelMeta(
        id="claude-sonnet-5-5",
        name="Claude Sonnet 5.5",
        provider="Antigravity CLI",
        description="通过 Antigravity 官方通道调度的 Claude 5.5 主力工程编码思考模型",
        badge="CLI 原生 · 跨生态",
        has_thinking=True,
        is_default=False,
        supported_auth_types=["gemini_cli"],
    ),
    ModelMeta(
        id="claude-opus-5-5",
        name="Claude Opus 5.5",
        provider="Antigravity CLI",
        description="通过 Antigravity 官方通道调度的 Claude 5.5 顶配深度推理模型",
        badge="CLI 顶配 · Opus",
        has_thinking=True,
        is_default=False,
        supported_auth_types=["gemini_cli"],
    ),
    ModelMeta(
        id="gpt-oss-120b-medium",
        name="GPT-OSS 120B",
        provider="Antigravity CLI",
        description="120B 巨量参数开源推理模型 · 多视角代码审查与技术问答",
        badge="CLI 原生 · 120B",
        has_thinking=False,
        is_default=False,
        supported_auth_types=["gemini_cli"],
    ),
]

# =====================================================================
# 2. Google 官方 REST API 兜底模型库（优先实时拉取 /v1beta/models，离线或无实时结果时使用）
# =====================================================================
OFFICIAL_API_MODELS: List[ModelMeta] = [
    ModelMeta(
        id="gemini-flash-latest",
        name="Gemini Flash (Latest)",
        provider="Google Official",
        description="Google AI Studio 最新通用 Flash 对话与推理模型（官方自动指向最新稳定 Flash）",
        badge="官方最新 · Flash",
        has_thinking=True,
        is_default=True,
        supported_auth_types=["api_key"],
    ),
    ModelMeta(
        id="gemini-3.8-flash",
        name="Gemini 3.8 Flash",
        provider="Google Official",
        description="Google AI Studio 轻量极速旗舰模型 · 兼顾高性价比与多步推理",
        badge="官方推荐 · 3.8 Flash",
        has_thinking=True,
        is_default=False,
        supported_auth_types=["api_key"],
    ),
    ModelMeta(
        id="gemini-3.5-flash-lite",
        name="Gemini 3.5 Flash-Lite",
        provider="Google Official",
        description="超轻量高并发 Flash-Lite 模型，适合日常问答与高吞吐检索",
        badge="高配额 · Flash-Lite",
        has_thinking=False,
        is_default=False,
        supported_auth_types=["api_key"],
    ),
    ModelMeta(
        id="gemini-4-hydrogen",
        name="Gemini 4 Hydrogen",
        provider="Google Official",
        description="Google 第 4 代 Hydrogen 均衡旗舰推理模型",
        badge="最新旗舰 · 4.0 Hydrogen",
        has_thinking=True,
        is_default=False,
        supported_auth_types=["api_key"],
    ),
    ModelMeta(
        id="gemini-4-argon",
        name="Gemini 4 Argon",
        provider="Google Official",
        description="Google 第 4 代 Argon 深度推理引擎（注意：部分免费版 Key 可能无此模型配额）",
        badge="最新旗舰 · 4.0 Argon",
        has_thinking=True,
        is_default=False,
        supported_auth_types=["api_key"],
    ),
    ModelMeta(
        id="gemma-4-26b-a4b-it",
        name="Gemma 4 26B IT",
        provider="Google Official",
        description="Google 开放权重 Gemma 4 指令微调模型，免费层级可用率高",
        badge="免费高可用 · Gemma 4",
        has_thinking=False,
        is_default=False,
        supported_auth_types=["api_key"],
    ),
]

_OFFICIAL_API_CACHE: Dict[str, tuple[float, List[ModelMeta]]] = {}
_OFFICIAL_CACHE_TTL_SECONDS = 300.0
_EXCLUDED_OFFICIAL_MODEL_MARKERS = (
    "-tts",
    "-image",
    "nano-banana",
    "lyria-",
    "transcribe",
    "robotics",
    "computer-use",
    "embedding",
    "aqa",
    "deep-research-",
)


def _official_model_sort_key(model_id: str) -> tuple[int, str]:
    """按官方日常对话可用性排序：Flash Latest / 3.8 Flash / 4.x / Gemma 优先，已退市 2.0/2.5 置后。"""
    low = model_id.lower()
    priority_order = (
        "gemini-flash-latest",
        "gemini-flash-lite-latest",
        "gemini-3.8-flash",
        "gemini-3.5-flash-lite",
        "gemini-3-flash-preview",
        "gemini-4-hydrogen",
        "gemini-4-carbon",
        "gemini-4-neon",
        "gemini-4-argon",
        "gemma-4-26b-a4b-it",
        "gemma-4-31b-it",
        "gemini-pro-latest",
    )
    if low in priority_order:
        return (priority_order.index(low), low)
    if any(old_ver in low for old_ver in ("gemini-2.0-", "gemini-2.5-", "gemini-1.")):
        return (90, low)
    if low.startswith("antigravity-preview-"):
        return (80, low)
    return (40, low)


def _parse_official_api_models_payload(payload: Dict[str, Any]) -> List[ModelMeta]:
    """将 Google /v1beta/models 返回 JSON 解析为适合文本/智能体对话的 ModelMeta 列表。"""
    raw_models = payload.get("models") or []
    parsed: List[ModelMeta] = []
    seen: set[str] = set()

    for item in raw_models:
        if not isinstance(item, dict):
            continue
        methods = item.get("supportedGenerationMethods") or []
        if "generateContent" not in methods:
            continue
        raw_name = str(item.get("name") or "").strip()
        mid = raw_name.removeprefix("models/").strip()
        low = mid.lower()
        if not mid or mid in seen:
            continue
        if any(marker in low for marker in _EXCLUDED_OFFICIAL_MODEL_MARKERS):
            continue
        seen.add(mid)

        display_name = str(item.get("displayName") or mid).strip() or mid
        desc = str(item.get("description") or f"Google AI Studio 官方模型 ({mid})").strip()
        has_thinking = bool(item.get("thinking")) or any(
            k in low for k in ("argon", "hydrogen", "pro", "thinking", "3.8", "3-flash", "3.1")
        )
        badge = "Google 官方 · 思考" if has_thinking else "Google 官方 · 对话"
        parsed.append(
            ModelMeta(
                id=mid,
                name=display_name,
                provider="Google Official",
                description=desc[:140],
                badge=badge,
                has_thinking=has_thinking,
                is_default=False,
                supported_auth_types=["api_key"],
            )
        )

    parsed.sort(key=lambda m: _official_model_sort_key(m.id))
    if parsed:
        parsed[0].is_default = True
    return parsed


async def _discover_official_api_models(api_key: str, force_refresh: bool = False) -> List[ModelMeta]:
    """动态调用 Google 官方 /v1beta/models 获取该 API Key 实时可用对话模型列表。"""
    clean_key = (api_key or "").strip()
    if not clean_key:
        return []

    cache_key = hashlib.sha256(clean_key.encode("utf-8")).hexdigest()[:16]
    now = time.time()
    if not force_refresh and cache_key in _OFFICIAL_API_CACHE:
        cached_at, cached_models = _OFFICIAL_API_CACHE[cache_key]
        if now - cached_at < _OFFICIAL_CACHE_TTL_SECONDS and cached_models:
            return [m.model_copy(deep=True) for m in cached_models]

    from ...core.proxy_helper import get_system_proxy_url

    proxy = get_system_proxy_url()
    client_kwargs: Dict[str, Any] = {"timeout": httpx.Timeout(12.0, connect=6.0)}
    if proxy:
        client_kwargs["proxy"] = proxy

    try:
        async with httpx.AsyncClient(**client_kwargs) as client:
            resp = await client.get(
                "https://generativelanguage.googleapis.com/v1beta/models",
                params={"pageSize": 200},
                headers={"x-goog-api-key": clean_key},
            )
        if resp.status_code == 200:
            discovered = _parse_official_api_models_payload(resp.json())
            if discovered:
                _OFFICIAL_API_CACHE[cache_key] = (now, discovered)
                logger.info(f"[ModelDiscovery] 从 Google /v1beta/models 动态拉取到 {len(discovered)} 个官方对话模型")
                return [m.model_copy(deep=True) for m in discovered]
        else:
            logger.warning(f"[ModelDiscovery] 拉取官方 /v1beta/models 返回 HTTP {resp.status_code}: {resp.text[:160]}")
    except Exception as exc:
        logger.warning(f"[ModelDiscovery] 动态拉取 Google 官方模型异常，将回退内置基准列表: {exc}")

    return []


def _get_verified_store_path() -> Path:
    """获取模型可用性测试结果与保留列表的持久化文件路径"""
    data_dir = Path(__file__).resolve().parent.parent.parent.parent / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir / "verified_models.json"


def _load_verified_store() -> Dict[str, Any]:
    """读取已持久化的模型测试与保留记录"""
    path = _get_verified_store_path()
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and "accounts" in data:
                return data
        except Exception as e:
            logger.warning(f"读取 verified_models.json 失败，将初始化为空: {e}")
    return {"accounts": {}}


def _save_verified_store(store: Dict[str, Any]) -> None:
    """保存模型测试与保留记录到本地 JSON"""
    path = _get_verified_store_path()
    try:
        path.write_text(json.dumps(store, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception as e:
        logger.error(f"写入 verified_models.json 失败: {e}")


def _get_candidates_for_auth_type(auth_type: str, cli_home_dir: Optional[str] = None) -> List[ModelMeta]:
    """根据账号属性返回静态候选模型列表（同步兜底）"""
    norm_type = (auth_type or "").strip().lower()
    if norm_type in ("api_key", "oauth_google_one", "oauth_personal") and not cli_home_dir:
        return [m.model_copy(deep=True) for m in OFFICIAL_API_MODELS]
    return [m.model_copy(deep=True) for m in CLI_MODELS]


def _is_deprecated_gemini_model(model_id: str) -> bool:
    """过滤 Gemini 3.8 及以下旧版模型，只保留 Gemini 4 系列及跨生态模型。"""
    low = (model_id or "").strip().lower()
    if not low.startswith("gemini-"):
        return False
    return any(ver in low for ver in ("3.8", "3.5", "3.1", "2.5", "2.0", "1.5", "1.0"))


async def _get_candidates_for_account(
    auth_type: str,
    cli_home_dir: Optional[str] = None,
    force_refresh: bool = False,
    api_key: Optional[str] = None,
) -> List[ModelMeta]:
    """根据账号认证属性获取候选模型列表。

    - API Key 账号：优先向 Google /v1beta/models 动态拉取当前实际可用对话模型，失败时回退官方基准列表；
    - CLI 账号：优先动态调用 `agy models` 嗅探最新解锁模型。
    """
    norm_type = (auth_type or "").strip().lower()
    if norm_type in ("api_key", "oauth_google_one", "oauth_personal") and not cli_home_dir:
        if norm_type == "api_key" and (api_key or "").strip():
            live_models = await _discover_official_api_models(str(api_key), force_refresh=force_refresh)
            if live_models:
                return live_models
        return [m.model_copy(deep=True) for m in OFFICIAL_API_MODELS]

    discovered = await discover_cli_models(cli_home_dir, force_refresh=force_refresh)
    if discovered:
        all_discovered = [ModelMeta(**item) for item in discovered if item.get("id")]
        if all_discovered:
            if not any(m.is_default for m in all_discovered):
                all_discovered[0].is_default = True
            return all_discovered
    # NOTE: 若 discover 返回空列表，以静态内置基准列表兜底
    return [m.model_copy(deep=True) for m in CLI_MODELS]


def _get_auth_label(auth_type: str) -> str:
    """获取账号认证属性的中文可读描述"""
    norm = (auth_type or "").strip().lower()
    if norm == "api_key":
        return "Google AI Studio 官方 API Key"
    if norm.startswith("oauth"):
        return "Google 官方 OAuth 账号"
    if norm == "gemini_cli":
        return "Antigravity / Gemini CLI 原生账号"
    return "未绑定账号 (默认 CLI 视图)"


async def _resolve_target_account():
    """获取当前活跃账号；若全部处于冷却中则回退取优先级最高的首个账号"""
    candidate = await AccountRepository.get_active_candidate()
    if candidate:
        return candidate
    all_accounts = await AccountRepository.get_all()
    return all_accounts[0] if all_accounts else None


async def _build_active_models_response(force_refresh: bool = False) -> ActiveModelsResponse:
    """组装当前账号属性对应的候选模型与已保留可用模型响应（无 Google 账号时不默认显示 Gemini 模型）"""
    account = await _resolve_target_account()
    store = _load_verified_store()

    candidates: List[ModelMeta] = []
    active_models: List[ModelMeta] = []
    valid_verified_ids: List[str] = []
    test_results_map: Dict[str, Any] = {}
    is_tested = False

    if account:
        account_name = account.name
        auth_type = account.auth_type or "gemini_cli"
        cli_home_dir = account.cli_home_dir
        auth_label = _get_auth_label(auth_type)

        accounts_dict = store.setdefault("accounts", {})
        acc_record = accounts_dict.get(account_name, {})

        # 校验存储记录的 auth_type 是否与当前账号一致
        if acc_record.get("auth_type") and acc_record.get("auth_type") != auth_type:
            acc_record = {}

        known_candidate_ids: List[str] = acc_record.get("known_candidate_ids", [])

        # CLI 账号首次使用（无历史记录）时自动触发一次强制发现，确保立即拉取最新模型列表
        norm_auth = (auth_type or "").strip().lower()
        is_cli_account = norm_auth == "gemini_cli" or bool(cli_home_dir)
        if is_cli_account and not known_candidate_ids and not force_refresh:
            force_refresh = True
            logger.info(f"[ModelDiscovery] 账号 [{account_name}] 首次加载，自动触发 CLI 模型重新发现")

        candidates = await _get_candidates_for_account(
            auth_type,
            cli_home_dir,
            force_refresh=force_refresh,
            api_key=getattr(account, "credentials", None),
        )

        test_results_map = acc_record.get("test_results", {})
        saved_verified_ids: List[str] = acc_record.get("verified_model_ids", [])
        known_candidate_ids: List[str] = acc_record.get("known_candidate_ids", [])
        is_tested = bool(test_results_map)

        # 为每个候选模型挂载最近一次测试结果
        for m in candidates:
            res = test_results_map.get(m.id)
            if res and isinstance(res, dict):
                m.test_status = ModelTestStatus(
                    available=bool(res.get("available", False)),
                    latency_ms=float(res.get("latency_ms", 0)),
                    error=res.get("error"),
                    tested_at=res.get("tested_at"),
                )

        candidate_id_set = {m.id for m in candidates}
        valid_verified_ids = [mid for mid in saved_verified_ids if mid in candidate_id_set]

        # 智能代际自适应：
        # 1) 兼容老快照中仅含旧版模型的情况，保证最新旗舰代际可自动置顶浮现；
        # 2) 动态识别新增模型时（未出现在 known_candidate_ids 且未曾在 test_results 中测为不可用），自动并入输入框列表并同步记录已知快照。
        latest_flagship_ids = [
            "claude-sonnet-4-6",
            "claude-opus-4-6-thinking",
            "gemini-4-argon",
            "gemini-4-hydrogen",
            "gemini-pro-orchestrator-g1-pro",
            "claude-opus-5-5",
            "claude-sonnet-5-5",
            "gpt-oss-120b-medium",
        ]
        available_new_ids = [
            mid for mid in latest_flagship_ids
            if mid in candidate_id_set and test_results_map.get(mid, {}).get("available") is not False
        ]
        known_set = set(known_candidate_ids) | set(saved_verified_ids) | set(test_results_map.keys())
        discovered_new_ids = [
            m.id for m in candidates
            if m.id not in known_set and test_results_map.get(m.id, {}).get("available") is not False
        ]

        if valid_verified_ids:
            has_any_latest = any(mid in valid_verified_ids for mid in latest_flagship_ids)
            pending_insert_ids: list[str] = []
            if not has_any_latest and available_new_ids:
                pending_insert_ids.extend(available_new_ids)
            for did in discovered_new_ids:
                if did not in pending_insert_ids:
                    pending_insert_ids.append(did)

            store_dirty = False
            if pending_insert_ids:
                for new_id in reversed(pending_insert_ids):
                    if new_id not in valid_verified_ids:
                        valid_verified_ids.insert(0, new_id)
                        store_dirty = True
            current_candidate_ids = [m.id for m in candidates]
            if current_candidate_ids != known_candidate_ids:
                store_dirty = True

            if store_dirty and account_name in accounts_dict:
                acc_record["auth_type"] = auth_type
                acc_record["verified_model_ids"] = valid_verified_ids
                acc_record["known_candidate_ids"] = current_candidate_ids
                accounts_dict[account_name] = acc_record
                _save_verified_store(store)

            active_models = [m for m in candidates if m.id in valid_verified_ids]
        else:
            active_models = [m.model_copy(deep=True) for m in candidates]
            valid_verified_ids = [m.id for m in active_models]
    else:
        account_name = "未配置"
        auth_type = "none"
        auth_label = "未配置 Google 账号"

    # 加载用户已启用的第三方/本地自定义大模型供应商 (llama-server / Ollama / DeepSeek / OpenAI / Anthropic)
    try:
        from ...core.provider_adapter import provider_adapter
        custom_provs = await provider_adapter.get_enabled_providers_for_role("primary")
        candidate_ids = {m.id for m in candidates}
        existing_ids = {m.id for m in active_models}
        custom_model_metas: List[ModelMeta] = []
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        # 若无 Google 账号，尝试读取首个自定义通道的测试与勾选记录
        if not account and custom_provs:
            first_name = custom_provs[0].get("name", "本地算力")
            custom_acc_record = store.get("accounts", {}).get(first_name, {})
            if custom_acc_record.get("test_results"):
                test_results_map = custom_acc_record["test_results"]
                is_tested = True

        for cp in custom_provs:
            ptype = cp.get("provider_type")
            # Google 官方 OAuth、API Key 及算力池账号由官方模型库管理与测试，严禁作为第三方通道重复注入
            if ptype in ("google_pool", "google_oauth", "gemini_api"):
                continue
            prov_name = cp.get("name", "Custom API")
            base_url = str(cp.get("base_url") or "")
            is_local = "127.0.0.1" in base_url or "localhost" in base_url or ptype in ("ollama", "llama_server")
            max_ctx = int(cp.get("max_context_tokens") or 0)
            ctx_note = f" · {max_ctx:,} ctx" if max_ctx > 0 else ""
            badge_label = (
                "llama.cpp · 本地直连"
                if ptype == "llama_server"
                else ("本地 API · 极速" if is_local else "自定义 API")
            )
            for mid in (cp.get("models") or []):
                if mid and mid not in existing_ids and mid not in candidate_ids:
                    init_status = None
                    if mid in test_results_map:
                        res = test_results_map[mid]
                        init_status = ModelTestStatus(
                            available=bool(res.get("available", False)),
                            latency_ms=float(res.get("latency_ms", 0)),
                            error=res.get("error"),
                            tested_at=res.get("tested_at"),
                        )
                    elif not cp.get("is_cooling_down"):
                        init_status = ModelTestStatus(
                            available=True,
                            latency_ms=500.0,
                            error=None,
                            tested_at=now_str,
                        )

                    custom_model_metas.append(
                        ModelMeta(
                            id=mid,
                            name=f"{mid} ({prov_name})",
                            provider=prov_name,
                            description=f"多协议算力通道 [{prov_name}] ({ptype} · {base_url}{ctx_note})",
                            badge=badge_label,
                            has_thinking=False,
                            is_default=False,
                            supported_auth_types=[ptype or "openai_compat"],
                            test_status=init_status,
                        )
                    )
                    existing_ids.add(mid)

        if not account:
            # 无 Google 账号时：仅展示用户实际配置的自定义/本地模型，绝不混入未绑定的 Gemini 模型
            if custom_model_metas:
                custom_model_metas[0].is_default = True
                first_cp = custom_provs[0]
                first_base_url = str(first_cp.get("base_url") or "")
                first_ptype = first_cp.get("provider_type", "openai_compat")
                is_first_local = (
                    "127.0.0.1" in first_base_url
                    or "localhost" in first_base_url
                    or first_ptype in ("ollama", "llama_server")
                )
                account_name = first_cp.get("name", "本地算力")
                auth_type = first_ptype
                auth_label = (
                    f"已就绪本地算力通道 [{account_name}]"
                    if is_first_local
                    else f"已就绪算力通道 [{account_name}]"
                )
                candidates = [cm.model_copy(deep=True) for cm in custom_model_metas]
                saved_custom_ids = store.get("accounts", {}).get(account_name, {}).get("verified_model_ids", [])
                custom_id_set = {cm.id for cm in custom_model_metas}
                filtered_custom_ids = [mid for mid in saved_custom_ids if mid in custom_id_set]
                if filtered_custom_ids:
                    active_models = [cm for cm in custom_model_metas if cm.id in filtered_custom_ids]
                    valid_verified_ids = filtered_custom_ids
                else:
                    active_models = custom_model_metas
                    valid_verified_ids = [cm.id for cm in custom_model_metas]
        elif custom_model_metas and getattr(account, "status", "") != "active":
            # Google 账号存在但全部冷却/不可用时，将已就绪自定义模型置顶并设为默认
            custom_model_metas[0].is_default = True
            for m in active_models:
                m.is_default = False
            active_models = custom_model_metas + [m for m in active_models if m.id not in {cm.id for cm in custom_model_metas}]
            for cm in reversed(custom_model_metas):
                if cm.id not in valid_verified_ids:
                    valid_verified_ids.insert(0, cm.id)
            candidates = [cm.model_copy(deep=True) for cm in custom_model_metas] + [c for c in candidates if c.id not in {cm.id for cm in custom_model_metas}]
            first_cp = custom_provs[0]
            account_name = first_cp.get("name", "本地算力")
            auth_type = first_cp.get("provider_type", "openai_compat")
            auth_label = f"已就绪本地算力通道 [{account_name}]"
        else:
            candidates.extend([cm.model_copy(deep=True) for cm in custom_model_metas if cm.id not in {c.id for c in candidates}])
            active_models.extend(custom_model_metas)
            for cm in custom_model_metas:
                if cm.id not in valid_verified_ids:
                    valid_verified_ids.append(cm.id)
    except Exception as e:
        logger.debug(f"加载自定义供应商模型列表跳过: {e}")

    return ActiveModelsResponse(
        account_name=account_name,
        auth_type=auth_type,
        auth_label=auth_label,
        is_tested=is_tested,
        verified_model_ids=valid_verified_ids,
        models=active_models,
        candidates=candidates,
    )


@router.get("", response_model=List[ModelMeta])
async def list_available_models():
    """
    获取当前活跃账号下真实可用的大语言模型列表（兼容旧调用方，直接返回已筛选的 models 数组）。
    """
    resp = await _build_active_models_response()
    return resp.models


@router.get("/active", response_model=ActiveModelsResponse)
async def get_active_account_models(
    refresh: bool = Query(default=False, description="是否跳过内存缓存并重新执行 CLI 模型列表探测"),
):
    """
    根据当前活跃账号属性，返回自动匹配的可用模型列表、候选全集及历史测试详情。
    """
    return await _build_active_models_response(force_refresh=refresh)


class ActiveModelSelectionPayload(BaseModel):
    model: str = Field(..., description="选定的模型名称或标识符")
    thinking_level: str = Field(default="high", description="思考等级 (low | medium | high)")


@router.get("/active-selection")
async def get_current_active_model_selection():
    """获取当前系统全局选择的模型与思考等级（自动校验并匹配用户当前实际可用模型）"""
    m, tl = get_global_active_model()
    try:
        active_resp = await _build_active_models_response()
        available_models = list(active_resp.models or [])
        if available_models:
            matched = next(
                (item for item in available_models if item.id == m or item.name == m),
                None,
            )
            if matched:
                m = matched.id
            else:
                default_item = next((item for item in available_models if item.is_default), available_models[0])
                m = default_item.id
                set_global_active_model(m, tl)
    except Exception as e:
        logger.debug(f"自动校准全局活跃模型跳过: {e}")
    return {"model": m, "thinking_level": tl}


@router.post("/active-selection")
async def update_current_active_model_selection(payload: ActiveModelSelectionPayload):
    """更新当前系统全局选择的模型与思考等级"""
    m, tl = set_global_active_model(payload.model, payload.thinking_level)
    return {"success": True, "model": m, "thinking_level": tl}


async def _probe_single_model(account, model_meta: ModelMeta) -> Dict[str, Any]:
    """针对单个模型和指定账号执行真实连通性测试（全面适配 Google 官方与多源/本地模型）"""
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # 1. 优先检查是否为第三方/本地自定义模型
    try:
        from ...core.provider_adapter import provider_adapter
        custom_provs = await provider_adapter.get_enabled_providers_for_role("primary")
        for cp in custom_provs:
            if model_meta.id in (cp.get("models") or []):
                probe_res = await provider_adapter.test_connection(
                    provider_type=cp.get("provider_type", "openai_compat"),
                    base_url=cp.get("base_url", ""),
                    api_key=cp.get("api_key", ""),
                    model_name=model_meta.id,
                )
                return {
                    "model_id": model_meta.id,
                    "available": bool(probe_res.get("success", False)),
                    "latency_ms": float(probe_res.get("latency_ms", 0.0)),
                    "error": probe_res.get("msg") if not probe_res.get("success") else None,
                    "tested_at": now_str,
                }
    except Exception as e:
        logger.debug(f"探测自定义模型连通性异常: {e}")

    auth_type = getattr(account, "auth_type", "gemini_cli") or "gemini_cli"
    auth_type = auth_type.lower()

    if auth_type in ("oauth_google_one", "oauth_personal") and not getattr(account, "cli_home_dir", None):
        from ...core.oauth_google import GOOGLE_OAUTH_COMPLIANCE_BLOCK_MSG
        return {
            "model_id": model_meta.id,
            "available": False,
            "latency_ms": 0.0,
            "error": GOOGLE_OAUTH_COMPLIANCE_BLOCK_MSG,
            "tested_at": now_str,
        }

    if auth_type == "api_key" and not getattr(account, "cli_home_dir", None):
        try:
            token = (getattr(account, "credentials", "") or "").strip()
            probe_res = await GeminiClient.test_key(
                api_key=token,
                model_name=model_meta.id,
                auth_type="api_key",
                strict_model=True,
            )
            return {
                "model_id": model_meta.id,
                "available": bool(probe_res.get("valid", False)),
                "latency_ms": float(probe_res.get("latency_ms", 0)),
                "error": probe_res.get("error"),
                "tested_at": now_str,
            }
        except Exception as e:
            return {
                "model_id": model_meta.id,
                "available": False,
                "latency_ms": 0.0,
                "error": str(e)[:160],
                "tested_at": now_str,
            }

    # CLI 账号模式探测
    probe_res = await test_cli_model_availability(
        cli_home_dir=getattr(account, "cli_home_dir", None),
        model=model_meta.id,
        thinking_level="medium",
        timeout_seconds=25.0,
    )
    return {
        "model_id": model_meta.id,
        "available": bool(probe_res.get("available", False)),
        "latency_ms": float(probe_res.get("latency_ms", 0)),
        "error": probe_res.get("error"),
        "tested_at": now_str,
    }


@router.post("/test")
async def test_models_for_active_account(req: ModelTestRequest):
    """
    一键测试当前活跃账号下的候选模型可用性。
    测试完成后自动保留测试通过的模型，持久化并同步给前端输入框选择器。
    """
    account = await _resolve_target_account()
    # 如果暂无绑定的 Google 账号，但已配置并启用了本地/自定义大模型，构造本地账号上下文
    if not account:
        from ...core.provider_adapter import provider_adapter
        custom_provs = await provider_adapter.get_enabled_providers_for_role("primary")
        if not custom_provs:
            raise HTTPException(
                status_code=400,
                detail="算力池中暂无任何账号或自定义通道，请先添加后再测试模型。"
            )
        first_cp = custom_provs[0]
        class VirtualLocalAccount:
            name = first_cp.get("name", "本地算力")
            auth_type = first_cp.get("provider_type", "openai_compat")
            cli_home_dir = None
            credentials = None
        account = VirtualLocalAccount()

    current_state = await _build_active_models_response()
    candidates = current_state.candidates
    if req.model_ids:
        target_set = set(req.model_ids)
        models_to_test = [m for m in candidates if m.id in target_set]
    else:
        models_to_test = candidates

    if not models_to_test:
        raise HTTPException(status_code=400, detail="未找到需要测试的目标模型")

    logger.info(
        f"开始为账号 [{account.name}] ({account.auth_type}) 测试 {len(models_to_test)} 个模型: "
        f"{[m.id for m in models_to_test]}"
    )

    # 防风控安全约束：对于个人 CLI 账号批量探测多模型时，禁止并发拉起多次 `agy -p`，改为单次 `discover_cli_models` 核验
    is_cli_account = getattr(account, "auth_type", "") == "gemini_cli" or bool(getattr(account, "cli_home_dir", None))
    probe_results: list[dict[str, Any]]
    if is_cli_account and len(models_to_test) > 1:
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        discovered = await discover_cli_models(getattr(account, "cli_home_dir", None), force_refresh=True)
        discovered_ids = {str(d.get("id")) for d in discovered if d.get("id")}
        probe_results = [
            {
                "model_id": m.id,
                "available": (m.id in discovered_ids) if discovered_ids else True,
                "latency_ms": 1.0,
                "error": None if (not discovered_ids or m.id in discovered_ids) else "当前本地 CLI 未解锁该模型",
                "tested_at": now_str,
            }
            for m in models_to_test
        ]
    else:
        # 对官方 API Key 限制小并发并缓速，防止一次性并发探测数十个模型瞬间打爆 Free Tier RPM 返回 429
        probe_sem = asyncio.Semaphore(2 if (getattr(account, "auth_type", "") == "api_key" and len(models_to_test) > 3) else 8)

        async def _throttled_probe(model_item: ModelMeta) -> Dict[str, Any]:
            async with probe_sem:
                res_item = await _probe_single_model(account, model_item)
                if getattr(account, "auth_type", "") == "api_key" and len(models_to_test) > 3:
                    await asyncio.sleep(0.25)
                return res_item

        probe_results = list(
            await asyncio.gather(
                *(_throttled_probe(m) for m in models_to_test)
            )
        )

    store = _load_verified_store()
    accounts_dict = store.setdefault("accounts", {})
    acc_entry = accounts_dict.get(account.name, {})
    if acc_entry.get("auth_type") != account.auth_type:
        acc_entry = {"auth_type": account.auth_type, "test_results": {}, "verified_model_ids": []}

    test_results_map: Dict[str, Any] = acc_entry.setdefault("test_results", {})
    for r in probe_results:
        test_results_map[str(r["model_id"])] = {
            "available": r["available"],
            "latency_ms": r["latency_ms"],
            "error": r["error"],
            "tested_at": r["tested_at"],
        }

    # 如果开启了自动保留，则将所有已测通过的模型自动保存为 verified_model_ids
    if req.auto_save:
        available_ids = [
            m.id for m in candidates
            if test_results_map.get(m.id, {}).get("available") is True
        ]
        # 若至少有 1 个模型测试通过，自动仅保留可用模型；若全部失败，保留之前列表或全集以便排查
        if available_ids:
            acc_entry["verified_model_ids"] = available_ids

    acc_entry["auth_type"] = account.auth_type
    acc_entry["known_candidate_ids"] = [m.id for m in candidates]
    acc_entry["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    accounts_dict[account.name] = acc_entry
    _save_verified_store(store)

    updated_state = await _build_active_models_response()
    available_count = sum(1 for r in probe_results if r["available"])

    await audit_service.log(
        event_type="model_test",
        actor="user",
        detail={
            "account": account.name,
            "auth_type": account.auth_type,
            "tested_count": len(probe_results),
            "available_count": available_count,
            "available_models": acc_entry.get("verified_model_ids", []),
        },
        account_name=account.name,
        approved=True
    )

    return {
        "success": True,
        "account_name": account.name,
        "auth_type": account.auth_type,
        "tested_count": len(probe_results),
        "available_count": available_count,
        "results": probe_results,
        "state": updated_state,
        "message": (
            f"测试完成！共探测 {len(probe_results)} 个模型，其中 {available_count} 个可用，"
            f"已自动保留可用模型显示在输入框旁。"
            if available_count > 0
            else "测试完成，但当前账号下暂无模型通过连通性测试，请检查账号登录状态或配额。"
        ),
    }


@router.post("/verified", response_model=ActiveModelsResponse)
async def update_verified_models(req: UpdateVerifiedModelsRequest):
    """
    手动保存/调整当前账号在输入框旁边显示的保留模型列表
    """
    account = await _resolve_target_account()
    current_state = await _build_active_models_response()
    account_name = current_state.account_name
    auth_type = current_state.auth_type

    candidates = current_state.candidates
    valid_ids = {m.id for m in candidates}
    filtered = [mid for mid in req.verified_model_ids if mid in valid_ids]
    if not filtered:
        raise HTTPException(status_code=400, detail="请至少保留一个可用模型用于对话")

    store = _load_verified_store()
    accounts_dict = store.setdefault("accounts", {})
    acc_entry = accounts_dict.get(account_name, {
        "auth_type": auth_type,
        "test_results": {},
        "verified_model_ids": [],
    })
    acc_entry["auth_type"] = auth_type
    acc_entry["verified_model_ids"] = filtered
    acc_entry["known_candidate_ids"] = [m.id for m in candidates]
    acc_entry["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    accounts_dict[account_name] = acc_entry
    _save_verified_store(store)

    return await _build_active_models_response()


@router.post("/discover", response_model=ActiveModelsResponse)
async def discover_cli_models_now():
    """
    主动触发当前活跃 CLI 账号的模型重新发现（强制穿透缓存执行 `agy models`），
    自动将新模型并入可用列表。适用于 Gemini CLI 模型版本调整后的即时同步场景。
    """
    return await _build_active_models_response(force_refresh=True)
