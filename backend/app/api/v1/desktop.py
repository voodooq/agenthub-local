"""桌面客户端托盘状态、窗口唤起与系统原生通知 API。"""
from __future__ import annotations

import sys

from fastapi import APIRouter
from pydantic import BaseModel, Field

from ...core.desktop_bridge import desktop_bridge

router = APIRouter(prefix="/desktop", tags=["Desktop"])


class DesktopNotifyPayload(BaseModel):
    """桌面系统原生通知请求体。"""

    title: str = Field(..., min_length=1, max_length=100)
    body: str = Field(..., min_length=1, max_length=300)
    conversation_id: str | None = Field(default=None, max_length=128)
    event_type: str = Field(default="info", max_length=32)
    only_when_hidden: bool = Field(
        default=False,
        description="为 true 时仅在桌面窗口已隐藏到托盘时才发送通知；为 false 时由调用方自行判断（如窗口最小化或失焦）",
    )


class DesktopShowWindowPayload(BaseModel):
    """唤起桌面主窗口请求体。"""

    conversation_id: str | None = Field(default=None, max_length=128)


@router.get("/status")
async def get_desktop_status() -> dict[str, object]:
    """查询当前是否处于桌面客户端环境及主窗口是否隐藏在后台托盘。"""
    return {
        "is_desktop": desktop_bridge.is_desktop_mode(),
        "window_hidden": desktop_bridge.is_window_hidden(),
        "platform": sys.platform,
    }


@router.post("/notify")
async def trigger_desktop_notification(payload: DesktopNotifyPayload) -> dict[str, object]:
    """通过桌面宿主向操作系统通知中心发送原生提醒（点击可唤起窗口并查看结果）。"""
    sent = desktop_bridge.notify(
        payload.title,
        payload.body,
        conversation_id=payload.conversation_id,
        event_type=payload.event_type,
        only_when_hidden=payload.only_when_hidden,
    )
    return {
        "ok": True,
        "sent": sent,
        "is_desktop": desktop_bridge.is_desktop_mode(),
        "window_hidden": desktop_bridge.is_window_hidden(),
    }


@router.post("/window/show")
async def show_desktop_window(payload: DesktopShowWindowPayload | None = None) -> dict[str, object]:
    """唤起并置前桌面主窗口。"""
    cid = payload.conversation_id if payload else None
    shown = desktop_bridge.show_window(cid)
    return {"ok": True, "shown": shown}

