"""桌面原生宿主桥接管理器。

用于在 `desktop_app.py`（Windows / macOS pywebview 容器）与 FastAPI 后端之间
安全传递窗口显隐状态、系统原生通知以及点击通知后的会话定位指令。
在非桌面部署模式（如 Docker / 纯 Web 服务）下所有方法自动降级为无副作用（no-op）。
"""
from __future__ import annotations

import sys
import threading
from typing import Callable

from ..core.logging_config import logger


class DesktopBridge:
    """线程安全的桌面宿主窗口与原生通知桥接器。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._is_desktop: bool = False
        self._is_hidden_fn: Callable[[], bool] | None = None
        self._show_window_fn: Callable[[str | None], None] | None = None
        self._notify_fn: Callable[[str, str, str | None, str], bool] | None = None
        self._pending_conversation_id: str | None = None

    def register(
        self,
        *,
        is_hidden_fn: Callable[[], bool],
        show_window_fn: Callable[[str | None], None],
        notify_fn: Callable[[str, str, str | None, str], bool],
    ) -> None:
        """由 desktop_app.py 在初始化桌面窗口后注册原生控制回调。"""
        with self._lock:
            self._is_desktop = True
            self._is_hidden_fn = is_hidden_fn
            self._show_window_fn = show_window_fn
            self._notify_fn = notify_fn
            logger.info("桌面宿主桥接已就绪 (platform={})", sys.platform)

    def unregister(self) -> None:
        """退出桌面应用时清理回调引用。"""
        with self._lock:
            self._is_desktop = False
            self._is_hidden_fn = None
            self._show_window_fn = None
            self._notify_fn = None
            self._pending_conversation_id = None

    def is_desktop_mode(self) -> bool:
        """当前是否运行在桌面原生客户端容器内。"""
        with self._lock:
            return self._is_desktop

    def is_window_hidden(self) -> bool:
        """查询桌面主窗口当前是否已关闭/隐藏到系统托盘。"""
        with self._lock:
            fn = self._is_hidden_fn
        if fn is None:
            return False
        try:
            return fn()
        except Exception:
            return False

    def show_window(self, conversation_id: str | None = None) -> bool:
        """唤起并聚焦桌面主窗口，可选定位到指定会话。"""
        with self._lock:
            fn = self._show_window_fn
            if conversation_id:
                self._pending_conversation_id = conversation_id
        if fn is None:
            return False
        try:
            fn(conversation_id)
            return True
        except Exception as exc:
            logger.warning("唤起桌面主窗口失败: {}", exc)
            return False

    def notify(
        self,
        title: str,
        body: str,
        *,
        conversation_id: str | None = None,
        event_type: str = "info",
        only_when_hidden: bool = False,
    ) -> bool:
        """发送桌面系统原生通知；支持点击通知唤起窗口并跳转目标会话。"""
        with self._lock:
            if not self._is_desktop or self._notify_fn is None:
                return False
            if only_when_hidden and not self.is_window_hidden():
                return False
            notify_fn = self._notify_fn
            if conversation_id:
                self._pending_conversation_id = conversation_id

        clean_title = (title or "AgentHub Local").strip()[:80]
        clean_body = (body or "").strip()[:240]
        if not clean_body:
            clean_body = "任务状态已更新，点击查看详情。"

        try:
            return notify_fn(clean_title, clean_body, conversation_id, event_type)
        except Exception as exc:
            logger.warning("发送桌面系统通知失败: {}", exc)
            return False

    def pop_pending_conversation_id(self) -> str | None:
        """提取并清空待定位的会话 ID（用于前端兜底轮询或加载后定位）。"""
        with self._lock:
            cid = self._pending_conversation_id
            self._pending_conversation_id = None
            return cid


desktop_bridge = DesktopBridge()

