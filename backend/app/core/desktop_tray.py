"""跨平台桌面系统托盘 / macOS 菜单栏与系统原生通知控制器。

支持：
1. Windows：基于 pystray 创建右下角系统托盘图标，支持单击/双击打开窗口、右键菜单退出，
   以及原生通知气泡 + 点击通知回调（NIN_BALLOONUSERCLICK）自动唤起窗口并跳转目标会话。
2. macOS：基于 AppKit (NSStatusBar / NSUserNotificationCenter) 在 Cocoa 主线程安全挂载
   顶部菜单栏图标与原生通知，支持点击菜单项或点击通知唤起隐藏窗口并跳转目标会话。
"""
from __future__ import annotations

import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable

from ..core.logging_config import logger


class DesktopTrayController:
    """统一封装 Windows 与 macOS 的系统托盘图标和原生通知生命周期。"""

    def __init__(
        self,
        *,
        icon_path: Path,
        on_show_window: Callable[[str | None], None],
        on_quit: Callable[[], None],
    ) -> None:
        self._icon_path = icon_path
        self._on_show_window = on_show_window
        self._on_quit = on_quit
        self._lock = threading.RLock()
        self._pending_conv_id: str | None = None
        self._win_tray = None
        self._mac_controller = None
        self._stopped = False

    def start(self) -> None:
        """启动当前平台对应的托盘/菜单栏常驻控制器。"""
        if sys.platform == "win32":
            self._start_windows_tray()
        elif sys.platform == "darwin":
            self._start_macos_tray()

    def stop(self) -> None:
        """停止并销毁托盘图标。"""
        with self._lock:
            self._stopped = True
            win_tray = self._win_tray
            self._win_tray = None
            mac_ctrl = self._mac_controller
            self._mac_controller = None

        if win_tray is not None:
            try:
                win_tray.stop()
            except Exception:
                pass
        if mac_ctrl is not None:
            try:
                mac_ctrl.teardown()
            except Exception:
                pass

    def notify(
        self,
        title: str,
        body: str,
        conversation_id: str | None = None,
        _event_type: str = "info",
    ) -> bool:
        """发送操作系统原生通知，并记录关联的会话 ID 以支持点击直达。"""
        with self._lock:
            if conversation_id:
                self._pending_conv_id = conversation_id

        if sys.platform == "win32":
            return self._notify_windows(title, body)
        if sys.platform == "darwin":
            return self._notify_macos(title, body, conversation_id)
        return False

    def _consume_pending_conversation_id(self) -> str | None:
        with self._lock:
            cid = self._pending_conv_id
            self._pending_conv_id = None
            return cid

    def _handle_open_clicked(self, conversation_id: str | None = None) -> None:
        target_cid = conversation_id or self._consume_pending_conversation_id()

        def _dispatch() -> None:
            try:
                self._on_show_window(target_cid)
            except Exception as exc:
                logger.warning("托盘唤起主窗口回调异常: {}", exc)

        # 异步派发，防止在 pystray Win32 消息线程中同步 Invoke UI 导致托盘菜单卡死
        threading.Thread(target=_dispatch, name="agenthub-tray-open", daemon=True).start()

    def _handle_quit_clicked(self) -> None:
        def _dispatch() -> None:
            self.stop()
            try:
                self._on_quit()
            except Exception as exc:
                logger.warning("托盘退出回调异常: {}", exc)

        threading.Thread(target=_dispatch, name="agenthub-tray-quit", daemon=True).start()

    # ------------------------------------------------------------------
    # Windows (pystray + Win32 NIN_BALLOONUSERCLICK)
    # ------------------------------------------------------------------
    def _start_windows_tray(self) -> None:
        try:
            import pystray
            from PIL import Image
        except ImportError as exc:
            logger.warning("Windows 托盘依赖未就绪，跳过托盘初始化: {}", exc)
            return

        if not self._icon_path.is_file():
            logger.warning("未找到托盘图标文件: {}", self._icon_path)
            return

        try:
            image = Image.open(self._icon_path)
        except Exception as exc:
            logger.warning("加载托盘图标失败: {}", exc)
            return

        menu = pystray.Menu(
            pystray.MenuItem(
                "打开 AgentHub",
                lambda _icon, _item: self._handle_open_clicked(),
                default=True,
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "退出 AgentHub",
                lambda _icon, _item: self._handle_quit_clicked(),
            ),
        )

        # 扩展 pystray._win32.Icon 的消息处理：捕获 NIN_BALLOONUSERCLICK (0x0405) 点击通知气泡直达会话
        controller_ref = self

        class _AgentHubWinIcon(pystray.Icon):
            def _on_notify(self, wparam, lparam):  # type: ignore[override]
                # 0x0405 = NIN_BALLOONUSERCLICK
                if lparam == 0x0405:
                    controller_ref._handle_open_clicked()
                parent_handler = getattr(super(), "_on_notify", None)
                if callable(parent_handler):
                    return parent_handler(wparam, lparam)
                return 0

        icon = _AgentHubWinIcon(
            "AgentHub",
            image,
            "AgentHub Local（后台运行中）",
            menu=menu,
        )
        with self._lock:
            if self._stopped:
                return
            self._win_tray = icon

        tray_thread = threading.Thread(target=icon.run, name="agenthub-win-tray", daemon=True)
        tray_thread.start()
        logger.info("Windows 系统托盘图标已启动")

    def _notify_windows(self, title: str, body: str) -> bool:
        with self._lock:
            icon = self._win_tray
        if icon is None:
            return False
        try:
            icon.notify(body, title=title)
            return True
        except Exception as exc:
            logger.warning("Windows 托盘通知发送失败: {}", exc)
            return False

    # ------------------------------------------------------------------
    # macOS (AppKit NSStatusBar + NSUserNotificationCenter)
    # ------------------------------------------------------------------
    def _start_macos_tray(self) -> None:
        try:
            import AppKit  # type: ignore
            import Foundation  # type: ignore
            import objc  # type: ignore
        except ImportError as exc:
            logger.warning("macOS AppKit 不可用，跳过状态栏初始化: {}", exc)
            return

        controller_ref = self

        class _MacTrayDelegate(Foundation.NSObject):  # type: ignore[misc]
            def setupOnMainThread_(self, _arg) -> None:
                status_bar = AppKit.NSStatusBar.systemStatusBar()
                status_item = status_bar.statusItemWithLength_(AppKit.NSVariableStatusItemLength)
                self._status_item = status_item

                button = status_item.button()
                if button is not None:
                    if controller_ref._icon_path.is_file():
                        ns_img = AppKit.NSImage.alloc().initWithContentsOfFile_(
                            str(controller_ref._icon_path)
                        )
                        if ns_img is not None:
                            ns_img.setSize_(Foundation.NSMakeSize(18.0, 18.0))
                            button.setImage_(ns_img)
                    else:
                        button.setTitle_("AH")
                    button.setToolTip_("AgentHub Local（点击查看菜单）")

                menu = AppKit.NSMenu.alloc().init()
                open_item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                    "打开 AgentHub", "openMainWindow:", ""
                )
                open_item.setTarget_(self)
                menu.addItem_(open_item)

                menu.addItem_(AppKit.NSMenuItem.separatorItem())

                quit_item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                    "退出 AgentHub", "quitAgentHub:", ""
                )
                quit_item.setTarget_(self)
                menu.addItem_(quit_item)
                status_item.setMenu_(menu)

                # 注册原生通知中心代理，点击通知横幅时自动唤起窗口并定位到目标会话
                try:
                    center = Foundation.NSUserNotificationCenter.defaultUserNotificationCenter()
                    center.setDelegate_(self)
                except Exception:
                    pass

            def openMainWindow_(self, _sender) -> None:
                controller_ref._handle_open_clicked()

            def quitAgentHub_(self, _sender) -> None:
                controller_ref._handle_quit_clicked()

            def teardownOnMainThread_(self, _arg) -> None:
                status_item = getattr(self, "_status_item", None)
                if status_item is not None:
                    try:
                        AppKit.NSStatusBar.systemStatusBar().removeStatusItem_(status_item)
                    except Exception:
                        pass
                    self._status_item = None

            def userNotificationCenter_didActivateNotification_(self, _center, notification) -> None:
                cid = None
                try:
                    info = notification.userInfo()
                    if info is not None and "conversation_id" in info:
                        cid = str(info["conversation_id"]) or None
                except Exception:
                    cid = None
                controller_ref._handle_open_clicked(cid)

            def userNotificationCenter_shouldPresentNotification_(self, _center, _notification) -> bool:
                return True

        class _MacControllerWrapper:
            def __init__(self, delegate) -> None:
                self.delegate = delegate

            def teardown(self) -> None:
                self.delegate.performSelectorOnMainThread_withObject_waitUntilDone_(
                    "teardownOnMainThread:", None, False
                )

        try:
            delegate = _MacTrayDelegate.alloc().init()
            delegate.performSelectorOnMainThread_withObject_waitUntilDone_(
                "setupOnMainThread:", None, False
            )
            with self._lock:
                self._mac_controller = _MacControllerWrapper(delegate)
            logger.info("macOS 菜单栏状态图标已初始化")
        except Exception as exc:
            logger.warning("macOS 菜单栏初始化失败: {}", exc)

    def _notify_macos(self, title: str, body: str, conversation_id: str | None) -> bool:
        try:
            import Foundation  # type: ignore

            center = Foundation.NSUserNotificationCenter.defaultUserNotificationCenter()
            note = Foundation.NSUserNotification.alloc().init()
            note.setTitle_(title)
            note.setInformativeText_(body)
            note.setSoundName_(Foundation.NSUserNotificationDefaultSoundName)
            if conversation_id:
                note.setUserInfo_({"conversation_id": conversation_id})
            center.deliverNotification_(note)
            return True
        except Exception:
            # 兜底使用 AppleScript 发送通知
            try:
                esc_title = title.replace('"', '\\"')
                esc_body = body.replace('"', '\\"')
                subprocess.Popen(
                    ["osascript", "-e", f'display notification "{esc_body}" with title "{esc_title}"'],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return True
            except Exception as exc:
                logger.warning("macOS 系统通知发送失败: {}", exc)
                return False

