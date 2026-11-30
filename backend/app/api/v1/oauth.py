"""
Google OAuth 2.0 合规企业接入路由接口
提供自建 OAuth 客户端授权跳转、认证回调处理、配置更新与手动刷新
"""
import html
from typing import Any
from fastapi import APIRouter, HTTPException, Query, Path
from fastapi.responses import HTMLResponse
from ...schema.account_schema import OAuthUrlResponse, OAuthConfigRequest
from ...service.oauth_service import oauth_service
from ...core.oauth_google import GOOGLE_OAUTH_COMPLIANCE_BLOCK_MSG
from ...repository.account_repository import AccountRepository
from ...core.logging_config import logger

router = APIRouter(prefix="/accounts/oauth", tags=["OAuth"])


@router.get("/google/url", response_model=OAuthUrlResponse)
async def get_google_auth_url() -> OAuthUrlResponse:
    """已按安全合规策略阻断 OAuth 授权跳转。"""
    raise HTTPException(status_code=403, detail=GOOGLE_OAUTH_COMPLIANCE_BLOCK_MSG)


@router.get("/callback", response_class=HTMLResponse)
async def google_oauth_callback(
    code: str = Query(None, description="Google 授权码"),
    state: str = Query(None, description="防 CSRF state 凭据"),
    error: str = Query(None, description="Google 授权错误信息")
) -> HTMLResponse:
    """已按安全合规策略阻断 Google OAuth 回调绑定。"""
    safe_msg = html.escape(GOOGLE_OAUTH_COMPLIANCE_BLOCK_MSG)
    return HTMLResponse(
        content=f"<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'><title>合规阻断</title></head>"
        f"<body style='font-family:sans-serif;background:#131314;color:#f28b82;padding:40px;text-align:center;'>"
        f"<h3>已按安全合规策略禁用 Google OAuth 接入</h3><p style='color:#e3e3e3;'>{safe_msg}</p></body></html>",
        status_code=403,
    )


@router.post("/config")
async def update_oauth_config(cfg: OAuthConfigRequest) -> dict[str, str]:
    """已按安全合规策略禁用 OAuth 客户端配置写入。"""
    raise HTTPException(status_code=403, detail=GOOGLE_OAUTH_COMPLIANCE_BLOCK_MSG)


@router.post("/{account_id}/refresh")
async def force_refresh_oauth_token(account_id: int = Path(...)) -> dict[str, Any]:
    """已按安全合规策略阻断 OAuth Token 刷新。"""
    raise HTTPException(status_code=403, detail=GOOGLE_OAUTH_COMPLIANCE_BLOCK_MSG)

from pydantic import BaseModel, Field

class ImportRefreshTokenRequest(BaseModel):
    refresh_token: str = Field(..., description="Google OAuth Refresh Token")
    alias_name: str | None = None
    priority: int = 1
    client_id: str | None = None
    client_secret: str | None = None


@router.post("/import-token")
async def import_refresh_token(req: ImportRefreshTokenRequest) -> dict[str, Any]:
    """已按安全合规策略阻断 Refresh Token 导入。"""
    raise HTTPException(status_code=403, detail=GOOGLE_OAUTH_COMPLIANCE_BLOCK_MSG)


@router.get("/config")
async def get_oauth_config() -> dict[str, Any]:
    """获取当前 OAuth 客户端配置状态（已按合规策略禁用）"""
    return {
        "is_configured": False,
        "client_id": "",
        "redirect_uri": "",
        "disabled_by_policy": True,
    }
