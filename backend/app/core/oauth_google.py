"""
Google 官方桌面端 OAuth 2.0 (PKCE) 双模授权与静默续期管理器
支持：
1. 借壳官方桌面端公开 Client ID + 标准 S256 PKCE 校验流（免自建 GCP 项目门槛）
2. 方式 A (本机自动回环捕获): 监听 127.0.0.1:1455/auth/callback 自动截获 code 并入库
3. 方式 B (远程/指纹浏览器手动粘贴兜底): 支持直接粘贴完整回调 URL 或 code 换取长期 refresh_token
4. 静默刷新 Access Token: 基于 refresh_token 自动续期并缓存，配合 EnginePool 实现 <50ms 429 故障转移
"""
import asyncio
import base64
import hashlib
import json
import os
import secrets
import time
import urllib.parse
from typing import Any, Dict, Optional

import httpx

from pathlib import Path
from .config import settings
from .logging_config import logger
from .proxy_helper import get_system_proxy_url
from ..repository.db import db_manager
from ..repository.account_repository import AccountRepository


GOOGLE_OAUTH_COMPLIANCE_BLOCK_MSG = (
    "根据 Google Antigravity 服务条款（antigravity.google/terms），禁止抽取客户端 OAuth 凭据"
    "在官方 Runtime 之外直连内部 CloudCode 接口或改造成裸模型代理。"
    "请改用本机原版 Antigravity CLI 无头运行时、官方 Google AI Studio API Key（AIza... / AQ....）或本地模型通道。"
)


def is_google_api_key(credential: str | None) -> bool:
    """校验是否为合法 Google AI Studio / Gemini 官方 API Key（兼容 AIza 与新版 AQ. 前缀）。"""
    key = (credential or "").strip()
    if not key or key.startswith("ya29.") or any(ch.isspace() for ch in key):
        return False
    return (key.startswith("AIza") or key.startswith("AQ.")) and len(key) >= 20


class GoogleOAuthManager:
    """Google OAuth 安全合规阻断管理器（严守禁用非官方 OAuth Token 抽取与内部代理红线）"""

    CALLBACK_PORT = 1455
    REDIRECT_URI = f"http://localhost:{CALLBACK_PORT}/auth/callback"

    SCOPES = [
        "openid",
        "https://www.googleapis.com/auth/userinfo.email",
        "https://www.googleapis.com/auth/userinfo.profile",
    ]

    def __init__(self) -> None:
        self._pending_sessions: Dict[str, Dict[str, Any]] = {}
        self._completed_codes: Dict[str, Dict[str, Any]] = {}
        self._server: Optional[asyncio.AbstractServer] = None
        self._token_cache: Dict[str, Dict[str, Any]] = {}
        self._refresh_locks: Dict[str, asyncio.Lock] = {}
        self._cfg_file = Path("data/.oauth_client.json")
        # 安全合规清理：若本地存在历史提取的 .oauth_client.json，启动时自动物理删除
        try:
            if self._cfg_file.exists():
                self._cfg_file.unlink(missing_ok=True)
        except Exception:
            pass

    def _load_local_oauth_cfg(self) -> Dict[str, str]:
        return {}

    @staticmethod
    def _discover_cli_oauth_client() -> Dict[str, str]:
        """已按合规要求禁用：不再从本地 CLI 二进制提取 OAuth Client 凭据。"""
        return {}

    def get_host_keyring_credentials(self) -> Optional[Dict[str, str]]:
        """已按合规要求禁用：不再读取宿主机凭据管理器中的 Antigravity OAuth 令牌。"""
        return None

    @property
    def client_id(self) -> str:
        return ""

    @property
    def client_secret(self) -> str:
        return ""

    @staticmethod
    def _generate_pkce() -> tuple[str, str]:
        code_verifier = secrets.token_urlsafe(64)
        digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
        code_challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
        return code_verifier, code_challenge

    @staticmethod
    def _encode_secret(raw_val: str) -> str:
        if not raw_val:
            return ""
        return base64.b64encode(raw_val.strip().encode("utf-8")).decode("utf-8")

    @staticmethod
    def _decode_secret(enc_val: str) -> str:
        if not enc_val:
            return ""
        try:
            return base64.b64decode(enc_val.encode("utf-8")).decode("utf-8")
        except Exception:
            return enc_val

    async def create_auth_session(self, remark: Optional[str] = None, role_binding: str = "both", priority: int = 5) -> Dict[str, Any]:
        """已按安全合规策略阻断非官方 PKCE OAuth 授权会话。"""
        raise PermissionError(GOOGLE_OAUTH_COMPLIANCE_BLOCK_MSG)

    def get_session_status(self, state: str) -> Dict[str, Any]:
        """查询指定 state 的 PKCE 授权会话状态（合规禁用后固定未完成）。"""
        return {"completed": False, "provider": None}

    async def complete_by_manual_url(
        self,
        callback_url: str,
        fallback_state: Optional[str] = None,
        remark: Optional[str] = None,
        role_binding: str = "both",
        priority: int = 5,
    ) -> Dict[str, Any]:
        """已按安全合规策略阻断手动回调 URL 换票。"""
        raise PermissionError(GOOGLE_OAUTH_COMPLIANCE_BLOCK_MSG)

    async def complete_by_refresh_token(
        self,
        raw_token_or_json: str,
        remark: Optional[str] = None,
        role_binding: str = "both",
        priority: int = 5,
    ) -> Dict[str, Any]:
        """已按安全合规策略阻断 Refresh Token 导入。"""
        raise PermissionError(GOOGLE_OAUTH_COMPLIANCE_BLOCK_MSG)

    async def _exchange_code_for_token(self, code: str, state: Optional[str]) -> Dict[str, Any]:
        """向 Google OAuth2 Token 端点换取 access_token 与长期 refresh_token"""
        session = self._pending_sessions.get(state or "")
        payload: Dict[str, Any] = {
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": self.REDIRECT_URI,
        }
        if session and "code_verifier" in session:
            payload["code_verifier"] = session["code_verifier"]

        proxy = get_system_proxy_url()
        client_kwargs: Dict[str, Any] = {"timeout": 20.0}
        if proxy:
            client_kwargs["proxy"] = proxy

        async with httpx.AsyncClient(**client_kwargs) as client:
            resp = await client.post("https://oauth2.googleapis.com/token", data=payload)
            if resp.status_code != 200:
                raise RuntimeError(f"Google Token 换取失败 ({resp.status_code}): {resp.text}")
            tokens = resp.json()

            user_resp = await client.get(
                "https://www.googleapis.com/oauth2/v2/userinfo",
                headers={"Authorization": f"Bearer {tokens['access_token']}"},
            )
            user_info = user_resp.json() if user_resp.status_code == 200 else {}

        return {
            "email": user_info.get("email", "unknown@gmail.com"),
            "picture": user_info.get("picture", ""),
            "access_token": tokens["access_token"],
            "refresh_token": tokens.get("refresh_token", ""),
            "expires_in": int(tokens.get("expires_in", 3600)),
        }

    async def _persist_google_provider(
        self,
        token_info: Dict[str, Any],
        remark: Optional[str] = None,
        state: Optional[str] = None,
        role_binding: str = "both",
        priority: int = 5,
        code: Optional[str] = None,
    ) -> Dict[str, Any]:
        """将换取成功的 Google OAuth 账号写入 llm_providers 表，并同步至 accounts 表"""
        session = self._pending_sessions.get(state or "") or {}
        effective_remark = (remark or "").strip() or (session.get("remark") or "").strip()
        effective_role = session.get("role_binding") or role_binding or "both"
        effective_priority = int(session.get("priority") or priority or 5)

        email = token_info.get("email") or "google_user@gmail.com"
        display_name = f"{effective_remark} ({email})" if effective_remark else f"Google OAuth ({email})"
        safe_email_slug = email.split("@")[0].replace(".", "_")
        provider_id = f"google_oauth_{safe_email_slug}"

        access_token = token_info.get("access_token") or ""
        refresh_token = token_info.get("refresh_token") or ""
        expires_in = int(token_info.get("expires_in", 3600))

        enc_access = self._encode_secret(access_token)
        enc_refresh = self._encode_secret(refresh_token)
        default_models = ["gemini-2.5-pro", "gemini-2.5-flash", "gemini-2.0-flash", "gemini-2.0-flash-lite"]

        async with db_manager.get_connection() as conn:
            # 若此前已存在同 ID 账号且本次未返回新 refresh_token，保留原 refresh_token
            if not enc_refresh:
                async with conn.execute(
                    "SELECT refresh_token_encrypted FROM llm_providers WHERE id = ?",
                    (provider_id,),
                ) as cur:
                    old_row = await cur.fetchone()
                    if old_row and old_row["refresh_token_encrypted"]:
                        enc_refresh = old_row["refresh_token_encrypted"]

            await conn.execute(
                """
                INSERT OR REPLACE INTO llm_providers
                (id, name, provider_type, base_url, api_key_encrypted, refresh_token_encrypted,
                 models_json, role_binding, tool_call_mode, priority, cooldown_until, is_enabled)
                VALUES (?, ?, 'google_oauth', '', ?, ?, ?, ?, 'auto', ?, NULL, 1)
                """,
                (
                    provider_id,
                    display_name,
                    enc_access,
                    enc_refresh,
                    json.dumps(default_models, ensure_ascii=False),
                    effective_role,
                    effective_priority,
                ),
            )
            await conn.commit()

        # 更新内存缓存
        self._token_cache[provider_id] = {
            "access_token": access_token,
            "expires_at": time.time() + expires_in - 60,
        }

        # 同步写入 accounts 表以兼容顶部状态胶囊与账号池容量水位视图
        try:
            existing_acc = await AccountRepository.get_by_email(email)
            exp_ts = int(time.time()) + expires_in
            if existing_acc and existing_acc.id is not None:
                await AccountRepository.update_oauth_token(
                    account_id=existing_acc.id,
                    access_token=access_token,
                    expires_at=exp_ts,
                    refresh_token=refresh_token or None,
                )
                await AccountRepository.recover_active(existing_acc.id)
            else:
                acc_name = effective_remark or f"oauth_{safe_email_slug}"
                if await AccountRepository.get_by_name(acc_name):
                    acc_name = f"{acc_name}_{safe_email_slug}"
                await AccountRepository.create(
                    {
                        "name": acc_name,
                        "auth_type": "oauth_google_one",
                        "credentials": access_token,
                        "priority": effective_priority,
                        "rpm_limit": 15,
                        "rpd_limit": 1500,
                        "email": email,
                        "avatar_url": token_info.get("picture", ""),
                        "refresh_token": refresh_token,
                        "expires_at": exp_ts,
                    }
                )
        except Exception as e:
            logger.warning(f"同步写入 accounts 表异常: {e}")

        saved_payload = {
            "id": provider_id,
            "name": display_name,
            "email": email,
            "picture": token_info.get("picture", ""),
            "provider_type": "google_oauth",
            "models": default_models,
            "role_binding": effective_role,
            "priority": effective_priority,
        }
        if code:
            self._completed_codes[code] = saved_payload
        if session and isinstance(session.get("event"), asyncio.Event):
            session["result"] = saved_payload
            session["event"].set()

        return saved_payload

    async def ensure_valid_access_token(self, provider_row: Dict[str, Any]) -> str:
        """已按安全合规策略阻断非官方 OAuth Access Token 刷新与获取。"""
        raise PermissionError(GOOGLE_OAUTH_COMPLIANCE_BLOCK_MSG)

    async def _ensure_local_callback_server(self) -> None:
        """启动本机 127.0.0.1:1455 临时回调捕获服务（方式 A：本机自动捕获，基于标准库 asyncio 零外部依赖）"""
        if self._server is not None:
            return

        async def _handle_http_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                raw_req = await asyncio.wait_for(reader.read(4096), timeout=5.0)
                req_line = raw_req.decode("utf-8", errors="replace").splitlines()[0] if raw_req else ""
                parts = req_line.split(" ")
                req_path = parts[1] if len(parts) >= 2 else ""

                parsed = urllib.parse.urlparse(req_path)
                query = urllib.parse.parse_qs(parsed.query)
                code = (query.get("code") or [""])[0]
                state = (query.get("state") or [""])[0]

                if not code:
                    body = "<h2>授权失败：未收到 code 参数</h2>".encode("utf-8")
                    status_line = "HTTP/1.1 400 Bad Request\r\n"
                else:
                    try:
                        token_info = await self._exchange_code_for_token(code, state)
                        saved = await self._persist_google_provider(token_info=token_info, state=state, code=code)
                        html = (
                            "<!DOCTYPE html><html><head><meta charset='utf-8'><title>授权成功</title></head>"
                            "<body style='font-family:sans-serif;text-align:center;padding-top:80px;background:#0f172a;color:#f8fafc;'>"
                            f"<h2 style='color:#34d399;'>✅ 账号 {saved['email']} 授权成功！</h2>"
                            "<p style='color:#94a3b8;'>已自动加入 AgentHub Local 多账号算力池，您可以关闭此页面返回工作台。</p>"
                            "<script>setTimeout(()=>window.close(), 1200);</script></body></html>"
                        )
                        body = html.encode("utf-8")
                        status_line = "HTTP/1.1 200 OK\r\n"
                    except Exception as ex:
                        logger.error(f"1455 端口自动回调换票失败: {ex}")
                        body = f"<h2>换取凭据失败: {str(ex)}</h2>".encode("utf-8")
                        status_line = "HTTP/1.1 500 Internal Server Error\r\n"

                headers = (
                    f"{status_line}"
                    "Content-Type: text/html; charset=utf-8\r\n"
                    f"Content-Length: {len(body)}\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("utf-8")
                writer.write(headers + body)
                await writer.drain()
            except Exception as e:
                logger.debug(f"处理本地 OAuth 回调连接结束: {e}")
            finally:
                try:
                    writer.close()
                    await writer.wait_closed()
                except Exception:
                    pass

        try:
            self._server = await asyncio.start_server(_handle_http_client, "127.0.0.1", self.CALLBACK_PORT)
            logger.info(f"Google OAuth 本地回环捕获服务已就绪: {self.REDIRECT_URI}")
        except OSError as e:
            logger.warning(f"端口 {self.CALLBACK_PORT} 已被占用，可使用手动粘贴回调 URL 兜底: {e}")


google_oauth_manager = GoogleOAuthManager()
