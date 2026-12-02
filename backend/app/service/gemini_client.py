"""
Google Gemini 统一客户端 (Gemini Client)
双核引擎架构：
1. 官方通道：对接 Google Generative Language API (generativelanguage.googleapis.com)
2. 网页免额度通道：对接 Gemini Web Bridge Sidecar 独立容器 (gemini-web-bridge:8000)
"""
import asyncio
import json
import re
import time
from typing import AsyncGenerator, Any, Optional, Tuple
import httpx

from ..core.config import settings
from ..core.logging_config import logger
from ..core.oauth_google import GOOGLE_OAUTH_COMPLIANCE_BLOCK_MSG, is_google_api_key


class GeminiAPIException(Exception):
    """Gemini API 业务异常基类"""
    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(f"Gemini API Error [{status_code}]: {message}")
        self.status_code = status_code
        self.message = message


class GeminiClient:
    """
    统一客户端：支持官方 API、Google Cloud Code Assist OAuth 通道与网页端 Sidecar 三通道
    """
    BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models"
    CLOUDCODE_BASE_URL = "https://daily-cloudcode-pa.googleapis.com/v1internal"
    CLOUDCODE_UA = "antigravity/2.19.1 windows/amd64"
    _DETECTED_UA: str | None = None
    _PROJECT_CACHE: dict[str, str] = {}
    _FALLBACK_CACHE: dict[str, Any] = {"token": "", "expires_at": 0.0, "legacy_tokens": set()}
    # 模型级短期熔断锁：记录 (account_key, model_name) -> 冷却截止时间戳，429 或连续 2 次 503 触发 180s 冷却
    _MODEL_COOLDOWN_UNTIL: dict[tuple[str, str], float] = {}
    _MODEL_503_FAILURES: dict[tuple[str, str], int] = {}

    @classmethod
    async def resolve_cloudcode_ua(cls) -> str:
        """异步非阻塞解析 Antigravity User-Agent，防止 subprocess 探测卡住事件循环。"""
        if cls._DETECTED_UA:
            return cls._DETECTED_UA
        return await asyncio.to_thread(cls.get_cloudcode_ua)

    @classmethod
    def get_cloudcode_ua(cls) -> str:
        """动态解析本地或官方最新版 Antigravity User-Agent，避免触发弃用拦截"""
        if cls._DETECTED_UA:
            return cls._DETECTED_UA
        try:
            import os
            local_appdata = os.environ.get("LOCALAPPDATA", "")
            exe_path = os.path.join(local_appdata, "Programs", "antigravity", "Antigravity.exe")
            if os.path.exists(exe_path):
                import subprocess
                from ..core.runtime_paths import get_silent_subprocess_kwargs

                cmd = f"(Get-Item '{exe_path}').VersionInfo.FileVersion"
                res = subprocess.run(
                    ["powershell", "-NoProfile", "-Command", cmd],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    **get_silent_subprocess_kwargs(),
                )
                v = res.stdout.strip()
                if v and len(v.split(".")) >= 2:
                    cls._DETECTED_UA = f"antigravity/{v} windows/amd64"
                    return cls._DETECTED_UA
        except Exception:
            pass
        cls._DETECTED_UA = "antigravity/2.19.1 windows/amd64"
        return cls._DETECTED_UA

    @classmethod
    def is_version_deprecation_message(cls, text: str) -> bool:
        """检测输出是否为 Google 服务端返回的 Antigravity 版本受限/套餐不满足警告文本"""
        if not text:
            return False
        indicators = [
            "This version of Antigravity is no longer supported",
            "download and install the latest version at https://antigravity.google/download",
            "unlock our latest models, including Gemini 4 Argon",
        ]
        return any(ind in text for ind in indicators)

    # Cloud Code Assist (OAuth) 模型映射字典
    CLOUDCODE_MODEL_MAP = {
        "gemini-2.5-flash": "gemini-2.5-flash",
        "gemini-2.5-pro": "gemini-2.5-pro",
        "gemini-2.0-flash": "gemini-2.5-flash",
        "gemini-2.0-flash-lite": "gemini-2.5-flash-lite",
        "gemini-4-argon": "gemini-2.5-pro",
        "4 Argon": "gemini-2.5-pro",
        "gemini-4-hydrogen": "gemini-2.5-pro",
        "gemini-4-hydrogen-low": "gemini-2.5-pro",
        "gemini-4-hydrogen-medium": "gemini-2.5-pro",
        "gemini-4-hydrogen-high": "gemini-2.5-pro",
        "gemini-4-hydrogen-xhigh": "gemini-2.5-pro",
        "4 Hydrogen": "gemini-2.5-pro",
        "gemini-pro-orchestrator-g1-pro": "gemini-2.5-pro",
        "Orchestrator (Argon)": "gemini-2.5-pro",
        "gemini-4-carbon": "gemini-2.5-flash",
        "3.1 Pro": "gemini-2.5-pro",
        "gemini-3.8-flash": "gemini-2.5-flash",
        "3.8 Flash": "gemini-2.5-flash",
        "gemini-3.8-flash-high": "gemini-2.5-flash",
        "gemini-3.8-flash-medium": "gemini-2.5-flash",
        "gemini-3.8-flash-low": "gemini-2.5-flash",
        "3.5 Flash-Lite": "gemini-2.5-flash-lite",
        "gemini-3.5-flash-lite": "gemini-2.5-flash-lite",
        "claude-sonnet-5-5": "claude-sonnet-5-5-high",
        "claude-opus-5-5": "claude-opus-5-5-high",
        "gpt-oss-120b-medium": "gpt-oss-120b-medium",
    }

    # 模型映射字典：前端展示名映射至官方真实 REST 模型标识
    MODEL_MAP = {
        "4 Argon": "gemini-2.5-pro",
        "4 Hydrogen": "gemini-2.5-pro",
        "Orchestrator (Argon)": "gemini-2.5-pro",
        "3.1 Pro": "gemini-2.5-pro",
        "3.8 Flash": "gemini-2.5-flash",
        "3.5 Flash-Lite": "gemini-2.0-flash-lite",
        "gemini-4-argon": "gemini-2.5-pro",
        "gemini-4-argon-high": "gemini-2.5-pro",
        "gemini-4-argon-medium": "gemini-2.5-pro",
        "gemini-4-argon-low": "gemini-2.5-pro",
        "gemini-4-hydrogen": "gemini-2.5-pro",
        "gemini-4-hydrogen-low": "gemini-2.5-pro",
        "gemini-4-hydrogen-medium": "gemini-2.5-pro",
        "gemini-4-hydrogen-high": "gemini-2.5-pro",
        "gemini-4-hydrogen-xhigh": "gemini-2.5-pro",
        "gemini-pro-orchestrator-g1-pro": "gemini-2.5-pro",
        "gemini-4-carbon": "gemini-2.5-flash",
        "gemini-3.1-pro-preview": "gemini-2.5-pro",
        "gemini-3.8-flash": "gemini-2.5-flash",
        "gemini-3.8-flash-high": "gemini-2.5-flash",
        "gemini-3.8-flash-medium": "gemini-2.5-flash",
        "gemini-3.8-flash-low": "gemini-2.5-flash",
        "gemini-3.5-flash-lite": "gemini-2.0-flash-lite",
        "gemini-flash-latest": "gemini-2.5-flash",
        "gemini-pro-latest": "gemini-2.5-pro",
        "gemini-2.5-pro": "gemini-2.5-pro",
        "gemini-2.5-flash": "gemini-2.5-flash",
        "gemini-2.0-flash": "gemini-2.0-flash",
        "gemini-2.0-flash-thinking-exp-01-21": "gemini-2.0-flash-thinking-exp-01-21",
        "gemini-2.0-flash-lite": "gemini-2.0-flash-lite",
        # 网页端专属标识映射
        "Gemini 2.0 Pro (网页免额度)": "gemini-2.0-pro-web",
        "Gemini 2.0 Flash (网页免额度)": "gemini-2.0-flash-web",
        "Gemini 深度思考 (网页免额度)": "gemini-thinking-web",
    }

    THINKING_BUDGET_MAP = {
        "low": 2048,
        "medium": 8192,
        "high": 24576,
    }

    @classmethod
    def resolve_model_id(cls, model_name: str) -> str:
        """解析模型名称"""
        return cls.MODEL_MAP.get(model_name, model_name)

    @classmethod
    def resolve_cloudcode_model_id(cls, model_name: str) -> str:
        """解析 Cloud Code Assist OAuth 通道模型名称"""
        return cls.CLOUDCODE_MODEL_MAP.get(model_name, cls.MODEL_MAP.get(model_name, model_name))

    @classmethod
    async def _resolve_cloudcode_project(cls, token: str, client: httpx.AsyncClient) -> str:
        """动态解析并缓存当前 OAuth 账号所属的 cloudaicompanionProject"""
        cache_key = token[:32]
        if cache_key in cls._PROJECT_CACHE:
            return cls._PROJECT_CACHE[cache_key]
        try:
            ua_val = await cls.resolve_cloudcode_ua()
            resp = await client.post(
                f"{cls.CLOUDCODE_BASE_URL}:loadCodeAssist",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                    "User-Agent": ua_val,
                },
                json={
                    "metadata": {
                        "ideType": "ANTIGRAVITY",
                        "platform": "PLATFORM_UNSPECIFIED",
                        "pluginType": "GEMINI",
                    }
                },
            )
            if resp.status_code == 200:
                proj = resp.json().get("cloudaicompanionProject") or "aicode-consumers"
                cls._PROJECT_CACHE[cache_key] = proj
                return proj
        except Exception as e:
            logger.debug(f"解析 cloudaicompanionProject 使用默认值: {e}")
        return "aicode-consumers"

    @classmethod
    async def _get_fallback_oauth_token(cls, client: httpx.AsyncClient, failed_token: str = "") -> str:
        """当旧版 OAuth 令牌缺少 aicode 权限时，自动尝试从本机 Antigravity Keyring 提取/刷新有效令牌并缓存"""
        if failed_token:
            cls._FALLBACK_CACHE["legacy_tokens"].add(failed_token[:32])
        now = time.time()
        if cls._FALLBACK_CACHE.get("token") and cls._FALLBACK_CACHE.get("expires_at", 0) > now:
            return cls._FALLBACK_CACHE["token"]
        try:
            from ..core.oauth_google import google_oauth_manager
            host_cred = google_oauth_manager.get_host_keyring_credentials()
            if not host_cred:
                return ""
            if host_cred.get("refresh_token") and google_oauth_manager.client_id:
                resp = await client.post(
                    "https://oauth2.googleapis.com/token",
                    data={
                        "client_id": google_oauth_manager.client_id,
                        "client_secret": google_oauth_manager.client_secret,
                        "refresh_token": host_cred["refresh_token"],
                        "grant_type": "refresh_token",
                    },
                )
                if resp.status_code == 200:
                    data = resp.json()
                    tok = data.get("access_token", "")
                    if tok:
                        cls._FALLBACK_CACHE["token"] = tok
                        cls._FALLBACK_CACHE["expires_at"] = now + int(data.get("expires_in", 3600)) - 60
                        return tok
            tok = host_cred.get("access_token", "")
            if tok:
                cls._FALLBACK_CACHE["token"] = tok
                cls._FALLBACK_CACHE["expires_at"] = now + 600
            return tok
        except Exception:
            return ""

    @classmethod
    def _clean_credential(cls, raw: str | None) -> str:
        """清洗凭证字符串"""
        if not raw:
            return ""
        return raw.strip().replace("\r", "").replace("\n", "")

    @classmethod
    def parse_web_cookie(cls, raw_cred: str) -> Tuple[str, Optional[str]]:
        """
        高鲁棒性提取 Cookie 凭据：
        支持 JSON 格式 {"psid": "...", "psidts": "..."}、Raw Cookie 字符串或纯 PSID
        """
        cleaned = cls._clean_credential(raw_cred)
        if not cleaned:
            return "", None

        # 尝试 JSON 解析
        try:
            parsed = json.loads(cleaned)
            if isinstance(parsed, dict):
                psid = parsed.get("psid", "").strip()
                psidts = parsed.get("psidts", "")
                psidts = psidts.strip() if psidts else None
                if psid:
                    return psid, psidts
        except Exception:
            pass

        # 尝试正则从 Cookie 串提取
        psid_match = re.search(r'__Secure-1PSID=([^;]+)', cleaned)
        psidts_match = re.search(r'__Secure-1PSIDTS=([^;]+)', cleaned)
        if psid_match:
            psid = psid_match.group(1).strip()
            psidts = psidts_match.group(1).strip() if psidts_match else None
            return psid, psidts

        # 纯 PSID 兜底
        return cleaned, None

    @classmethod
    async def stream_generate_content(
        cls,
        api_key: str,
        model_name: str,
        contents: list[dict[str, Any]],
        system_instruction: str | None = None,
        thinking_level: str = "high",
        temperature: float = 0.7,
        auth_type: str = "api_key",
        on_downgrade: Any = None,
        on_usage: Any = None,
        on_first_byte: Any = None,
    ) -> AsyncGenerator[str, None]:
        """
        流式生成调度入口：自适应判断走 Sidecar 网页通道还是官方 REST 通道
        """
        cleaned_cred = cls._clean_credential(api_key)

        if not cleaned_cred:
            raise GeminiAPIException(
                status_code=401,
                message="账号凭证为空，请在后台添加有效的 API Key 或 Cookie 凭据"
            )

        # 1. 路由判断：是否走网页端 Sidecar 通道
        is_web = (
            auth_type in ("web_cookie", "web_sidecar")
            or "psid" in cleaned_cred.lower()
            or "__Secure-" in cleaned_cred
        )

        if is_web:
            psid, psidts = cls.parse_web_cookie(cleaned_cred)
            if not psid:
                raise GeminiAPIException(
                    status_code=401,
                    message="未能在网页凭证中提取到有效的 __Secure-1PSID，请重新配置 Cookie"
                )

            # 转换上下文为标准消息列表
            messages = []
            if system_instruction:
                messages.append({"role": "system", "content": system_instruction})
            
            for item in contents:
                role = "assistant" if item.get("role") == "model" else "user"
                parts = item.get("parts", [])
                text_content = "".join([p.get("text", "") for p in parts])
                if text_content:
                    messages.append({"role": role, "content": text_content})

            sidecar_payload = {
                "model": cls.resolve_model_id(model_name),
                "messages": messages,
                "stream": True,
                "psid": psid,
                "psidts": psidts,
            }

            sidecar_url = f"{settings.websidecar_url}/v1/chat/completions"
            logger.info(f"正在通过 Sidecar 网页网关调度算力 -> {sidecar_url}")

            async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=10.0)) as client:
                try:
                    async with client.stream("POST", sidecar_url, json=sidecar_payload) as response:
                        if response.status_code != 200:
                            err_body = await response.aread()
                            raise GeminiAPIException(
                                status_code=response.status_code,
                                message=f"Sidecar 网页网关响应异常: {err_body.decode('utf-8', errors='ignore')}"
                            )

                        async for line in response.aiter_lines():
                            if not line:
                                continue
                            if line.startswith("data: "):
                                raw_chunk = line[len("data: "):].strip()
                                if raw_chunk == "[DONE]":
                                    break
                                try:
                                    chunk_json = json.loads(raw_chunk)
                                    if "error" in chunk_json:
                                        raise GeminiAPIException(
                                            status_code=chunk_json.get("error", {}).get("code", 500),
                                            message=chunk_json.get("error", {}).get("message", "网页端生成失败")
                                        )
                                    choices = chunk_json.get("choices", [])
                                    if chunk_json.get("usage") and on_usage:
                                        try:
                                            on_usage(chunk_json["usage"])
                                        except Exception:
                                            pass
                                    if choices:
                                        delta = choices[0].get("delta", {}).get("content", "")
                                        if delta:
                                            if on_first_byte:
                                                try:
                                                    on_first_byte()
                                                except Exception:
                                                    pass
                                            yield delta
                                except json.JSONDecodeError:
                                    continue
                    return
                except httpx.ConnectError:
                    raise GeminiAPIException(
                        status_code=503,
                        message="无法连接至 Sidecar 网页反代容器 (gemini-web-bridge)，请检查容器运行状态"
                    )

        # 2. 官方 OAuth (Cloud Code Assist) 与 AI Studio API Key 通道
        from ..core.proxy_helper import get_system_proxy_url
        proxy = get_system_proxy_url()
        client_kwargs: dict[str, Any] = {"timeout": httpx.Timeout(90.0, connect=10.0)}
        if proxy:
            client_kwargs["proxy"] = proxy

        is_oauth = cleaned_cred.startswith("ya29.") or auth_type in ("oauth_google_one", "oauth_personal", "google_oauth")

        if is_oauth and not is_google_api_key(cleaned_cred):
            raise GeminiAPIException(status_code=403, message=GOOGLE_OAUTH_COMPLIANCE_BLOCK_MSG)

        # 3. 官方 AI Studio REST API Key 通道 (AIza... / AQ....)
        api_model_id = cls.resolve_model_id(model_name)
        headers: dict[str, str] = {"x-goog-api-key": cleaned_cred}
        url = f"{cls.BASE_URL}/{api_model_id}:streamGenerateContent?alt=sse"

        generation_config: dict[str, Any] = {"temperature": temperature}

        if thinking_level and thinking_level != "off" and ("argon" in api_model_id.lower() or "pro" in api_model_id.lower()):
            budget = cls.THINKING_BUDGET_MAP.get(thinking_level, 24576)
            generation_config["thinkingConfig"] = {"thinkingBudget": budget}

        payload: dict[str, Any] = {
            "contents": contents,
            "generationConfig": generation_config
        }
        
        if system_instruction:
            payload["systemInstruction"] = {
                "parts": [{"text": system_instruction}]
            }

        async with httpx.AsyncClient(**client_kwargs) as client:
            async with client.stream("POST", url, headers=headers, json=payload) as response:
                if response.status_code != 200:
                    error_text = await response.aread()
                    err_msg = error_text.decode("utf-8", errors="ignore")
                    raise GeminiAPIException(status_code=response.status_code, message=err_msg)

                first_byte_notified = False
                async for line in response.aiter_lines():
                    if not line:
                        continue
                    if line.startswith("data: "):
                        if not first_byte_notified and on_first_byte:
                            first_byte_notified = True
                            try:
                                on_first_byte()
                            except Exception:
                                pass
                        raw_data = line[len("data: "):].strip()
                        if raw_data == "[DONE]":
                            break
                        try:
                            data_json = json.loads(raw_data)
                            usage_meta = data_json.get("usageMetadata")
                            if usage_meta and on_usage:
                                try:
                                    on_usage(usage_meta)
                                except Exception:
                                    pass
                            candidates = data_json.get("candidates", [])
                            if candidates:
                                parts = candidates[0].get("content", {}).get("parts", [])
                                for part in parts:
                                    text = part.get("text")
                                    if text:
                                        yield text
                        except json.JSONDecodeError:
                            continue

    @classmethod
    async def test_key(
        cls,
        api_key: str,
        model_name: str = "gemini-2.0-flash-lite",
        auth_type: str = "api_key",
        strict_model: bool = False,
    ) -> dict[str, Any]:
        """测试凭证可用性与延迟（自适应网页 Cookie、Google OAuth CloudCode 或官方 API Key）"""
        cleaned_cred = cls._clean_credential(api_key)

        if not cleaned_cred:
            return {
                "valid": False,
                "latency_ms": 0,
                "status_code": 400,
                "error": "凭证为空，请提供有效 API Key 或完成授权"
            }

        # 网页 Cookie 模式探测
        is_web = (
            auth_type in ("web_cookie", "web_sidecar")
            or "psid" in cleaned_cred.lower()
            or "__Secure-" in cleaned_cred
        )

        if is_web:
            psid, psidts = cls.parse_web_cookie(cleaned_cred)
            probe_url = f"{settings.websidecar_url}/probe"
            try:
                async with httpx.AsyncClient(timeout=15.0) as client:
                    resp = await client.post(probe_url, json={"psid": psid, "psidts": psidts})
                    if resp.status_code == 200:
                        data = resp.json()
                        return {
                            "valid": data.get("success", False),
                            "latency_ms": data.get("latency_ms", 0),
                            "status_code": 200 if data.get("success") else 401,
                            "error": data.get("error") if not data.get("success") else None,
                            "message": data.get("message")
                        }
                    else:
                        return {
                            "valid": False,
                            "latency_ms": 0,
                            "status_code": resp.status_code,
                            "error": resp.text[:200]
                        }
            except httpx.ConnectError:
                return {
                    "valid": False,
                    "latency_ms": 0,
                    "status_code": 503,
                    "error": "无法连接至 Sidecar 网页反代容器 (gemini-web-bridge)，请检查容器是否已启动"
                }

        from ..core.proxy_helper import get_system_proxy_url
        proxy = get_system_proxy_url()
        client_kwargs: dict[str, Any] = {"timeout": 15.0}
        if proxy:
            client_kwargs["proxy"] = proxy

        is_oauth = cleaned_cred.startswith("ya29.") or auth_type in ("oauth_google_one", "oauth_personal", "google_oauth")

        if is_oauth and not is_google_api_key(cleaned_cred):
            return {
                "valid": False,
                "latency_ms": 0.0,
                "status_code": 403,
                "error": GOOGLE_OAUTH_COMPLIANCE_BLOCK_MSG,
            }

        # 官方 AI Studio API Key 探测
        test_models = [model_name] if strict_model else [model_name, "gemini-2.0-flash-lite", "gemini-2.5-flash", "gemini-2.0-flash"]

        for m in test_models:
            api_model_id = cls.resolve_model_id(m) if not strict_model else m
            headers: dict[str, str] = {"x-goog-api-key": cleaned_cred}
            url = f"{cls.BASE_URL}/{api_model_id}:generateContent"

            payload = {
                "contents": [{"role": "user", "parts": [{"text": "ping"}]}],
                "generationConfig": {"maxOutputTokens": 2}
            }
            start = time.time()
            try:
                async with httpx.AsyncClient(**client_kwargs) as client:
                    resp = await client.post(url, headers=headers, json=payload)
                    latency_ms = round((time.time() - start) * 1000, 1)
                    if resp.status_code == 200:
                        return {"valid": True, "latency_ms": latency_ms, "status_code": 200, "model": api_model_id}
                    elif resp.status_code == 429:
                        if strict_model:
                            return {
                                "valid": False,
                                "latency_ms": latency_ms,
                                "status_code": 429,
                                "error": "该模型当前配额受限或处于频控冷却 (429)"
                            }
                        return {"valid": True, "latency_ms": latency_ms, "status_code": 429, "error": "密钥有效，当前处于官方频控等待状态 (429)"}
                    elif resp.status_code == 503 and not strict_model:
                        continue
                    else:
                        err_summary = resp.text[:160]
                        try:
                            err_json = resp.json()
                            err_summary = err_json.get("error", {}).get("message", err_summary)
                        except Exception:
                            pass
                        return {
                            "valid": False,
                            "latency_ms": latency_ms,
                            "status_code": resp.status_code,
                            "error": f"HTTP {resp.status_code}: {err_summary[:140]}"
                        }
            except Exception as e:
                if strict_model:
                    return {
                        "valid": False,
                        "latency_ms": round((time.time() - start) * 1000, 1),
                        "status_code": 500,
                        "error": f"网络或连接超时: {str(e)[:120]}"
                    }
                continue

        return {"valid": False, "latency_ms": 0, "status_code": 500, "error": "探测超时或官方模型暂不可用"}
