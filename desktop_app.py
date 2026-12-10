"""
AgentHub Local 桌面原生客户端启动入口 (Desktop Native App Entry)
基于 Windows 原生 Microsoft Edge WebView2 运行时 + FastAPI + 静态前端
实现免环境依赖、无黑框原生窗体、动态端口分配与父子生命周期强绑定
"""
import sys
import os
import json
import time
import socket
import threading
import uvicorn
import webview
from pathlib import Path

# 将源码根目录与 backend 路径加入 sys.path（兼容源码开发及 PyInstaller 冻结包）
_MEIPASS = getattr(sys, "_MEIPASS", None)
if _MEIPASS:
    BASE_DIR = Path(_MEIPASS).resolve()
else:
    BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))
_BACKEND_DIR = BASE_DIR / "backend"
if _BACKEND_DIR.is_dir() and str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

# 若存在版本不低于内置基础包的外部 4MB 热更目录（app_override），重置模块缓存并优先加载之
from backend.app.core.runtime_paths import get_app_override_dir  # noqa: E402

_APP_OVERRIDE_DIR = get_app_override_dir()
if _APP_OVERRIDE_DIR is not None:
    for _mod_name in [k for k in list(sys.modules.keys()) if k == "backend" or k.startswith("backend.")]:
        sys.modules.pop(_mod_name, None)
    _override_backend = _APP_OVERRIDE_DIR / "backend"
    if _override_backend.is_dir():
        sys.path.insert(0, str(_override_backend))
    sys.path.insert(0, str(_APP_OVERRIDE_DIR))
    EFFECTIVE_BASE_DIR = _APP_OVERRIDE_DIR
else:
    EFFECTIVE_BASE_DIR = BASE_DIR

try:
    from backend.main import app, find_free_port  # noqa: E402
except Exception as _override_exc:
    if _APP_OVERRIDE_DIR is None:
        raise
    # 若外部 app_override 热更新包因旧基础 EXE 缺少原生扩展依赖而无法启动，自动回退内置稳定包防闪退
    _override_paths = {str(_APP_OVERRIDE_DIR), str(_APP_OVERRIDE_DIR / "backend")}
    sys.path[:] = [p for p in sys.path if p not in _override_paths]
    for _mod_name in [
        k for k in list(sys.modules.keys()) if k in ("backend", "app", "main") or k.startswith(("backend.", "app."))
    ]:
        sys.modules.pop(_mod_name, None)
    EFFECTIVE_BASE_DIR = BASE_DIR
    print(f"[Desktop] app_override 加载失败 ({_override_exc})，已自动回退内置基础包启动", file=sys.stderr)
    from backend.main import app, find_free_port  # noqa: E402

from backend.app.core.config import settings  # noqa: E402
from backend.app.core.logging_config import logger  # noqa: E402
from backend.app.core.desktop_bridge import desktop_bridge  # noqa: E402
from backend.app.core.desktop_tray import DesktopTrayController  # noqa: E402


def start_backend_server(port: int):
    """在后台独立线程中托管 FastAPI 服务"""
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="error")


def _set_windows_app_user_model_id() -> None:
    """设置 Windows 独立 AppUserModelID，确保任务栏显示自定义图标而非默认宿主图标。"""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("com.agenthub.desktop")
    except Exception:
        pass


def _apply_windows_window_icon(icon_path: Path) -> None:
    """将自定义透明图标绑定到当前进程的 pywebview Windows 窗体（大小图标）。"""
    if sys.platform != "win32" or not icon_path.is_file():
        return
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        WM_SETICON = 0x0080
        ICON_SMALL = 0
        ICON_BIG = 1
        IMAGE_ICON = 1
        LR_LOADFROMFILE = 0x0010

        user32.LoadImageW.argtypes = [
            wintypes.HINSTANCE,
            wintypes.LPCWSTR,
            wintypes.UINT,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        user32.LoadImageW.restype = wintypes.HANDLE
        user32.SendMessageW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        user32.SendMessageW.restype = ctypes.c_ssize_t

        h_icon_big = user32.LoadImageW(None, str(icon_path), IMAGE_ICON, 256, 256, LR_LOADFROMFILE)
        h_icon_small = user32.LoadImageW(None, str(icon_path), IMAGE_ICON, 32, 32, LR_LOADFROMFILE)
        if not h_icon_big and not h_icon_small:
            return

        current_pid = os.getpid()
        EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _enum_cb(hwnd: int, _lparam: int) -> bool:
            proc_id = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(proc_id))
            if proc_id.value == current_pid and user32.IsWindowVisible(hwnd):
                if h_icon_big:
                    user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, h_icon_big)
                if h_icon_small:
                    user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, h_icon_small)
            return True

        user32.EnumWindows(EnumWindowsProc(_enum_cb), 0)
    except Exception:
        pass


def wait_for_server_ready(port: int, max_retries: int = 50) -> bool:
    """轮询等待本地服务就绪"""
    for _ in range(max_retries):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.1)
    return False


_SINGLETON_WAKE_PORT = 18686


def _try_activate_existing_desktop_instance() -> bool:
    """单实例保护：若本地已有 AgentHub 桌面端运行，通过本地唤醒端口唤起其窗口并退出。"""
    try:
        with socket.create_connection(("127.0.0.1", _SINGLETON_WAKE_PORT), timeout=0.4) as conn:
            conn.sendall(b"SHOW\n")
            return True
    except OSError:
        return False


def _start_singleton_wake_listener(on_wake) -> None:
    """在后台监听单实例唤醒信号，防止多开产生多个重叠托盘图标。"""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        srv.bind(("127.0.0.1", _SINGLETON_WAKE_PORT))
        srv.listen(4)
    except OSError:
        srv.close()
        return

    def _serve() -> None:
        while True:
            try:
                conn, _ = srv.accept()
                with conn:
                    data = conn.recv(64)
                    if data.strip().upper().startswith(b"SHOW"):
                        on_wake()
            except OSError:
                break

    threading.Thread(target=_serve, name="agenthub-wake-listener", daemon=True).start()


def main():
    import shutil

    _set_windows_app_user_model_id()

    if _try_activate_existing_desktop_instance():
        return

    # 1. 检测命令行参数
    is_debug = "--debug" in sys.argv or os.environ.get("AGENT_HUB_DEBUG") == "1" or os.environ.get("GEMINI_HUB_DEBUG") == "1"
    is_force_reload = is_debug or "--reload" in sys.argv or "--force" in sys.argv or os.environ.get("AGENT_HUB_FORCE") == "1" or os.environ.get("GEMINI_HUB_FORCE") == "1"

    # 如果在 Windows 带有 --debug 或 --force，自动在启动前清空 WebView2 本地强缓存目录，确保代码 100% 强制最新
    if is_force_reload and sys.platform == "win32":
        cache_root = Path(os.environ.get("APPDATA", "")) / "pywebview" / "EBWebView"
        if cache_root.exists():
            for folder_name in ("Cache", "Code Cache", "DawnCache", "GPUCache", "GrShaderCache", "ShaderCache"):
                folder_path = cache_root / "Default" / folder_name
                if folder_path.exists():
                    shutil.rmtree(folder_path, ignore_errors=True)
            print("[调试模式] 已自动清除 WebView2 历史缓存，执行强制刷新加载最新代码。", flush=True)

    # 2. 动态分配或检测可用端口
    target_port = 8686
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", target_port))
    except OSError:
        target_port = find_free_port()

    # 3. 标记当前主进程 PID 供守护线程监听
    os.environ["DESKTOP_PARENT_PID"] = str(os.getpid())

    # 4. 启动后台服务线程
    server_thread = threading.Thread(target=start_backend_server, args=(target_port,), daemon=True)
    server_thread.start()

    # 5. 等待本地站点完全就绪
    if not wait_for_server_ready(target_port):
        print(f"本地服务在端口 {target_port} 启动超时，请重试。")
        sys.exit(1)

    # 追加随机时间戳 query 参数，彻底粉碎任何 HTTP 级别强缓存
    app_url = f"http://127.0.0.1:{target_port}/?_t={int(time.time())}"

    # 6. 调用原生 WebView 渲染独立窗口 (支持托盘常驻、关闭隐藏、F12 开发者工具与调试模式)
    window = webview.create_window(
        title=f"AgentHub Local v{settings.app_version} - 本地全场景多源算力与智能体工作台",
        url=app_url,
        width=1440,
        height=900,
        min_size=(1024, 680),
        background_color="#101513",
        text_select=True,
        maximized=True,
    )

    is_quitting = threading.Event()
    is_window_hidden = threading.Event()
    first_hide_notified = threading.Event()

    def _resolve_icon_path(filename: str) -> Path:
        candidate = EFFECTIVE_BASE_DIR / "assets" / filename
        if candidate.is_file():
            return candidate
        return BASE_DIR / "assets" / filename

    def _activate_native_window() -> None:
        if window is None:
            return
        try:
            window.show()
        except Exception:
            pass

        if sys.platform == "win32":
            # 仅针对当前主窗体自身句柄置前，严禁 EnumWindows 误把 pystray/WebView2 隐藏辅助窗体显示到任务栏
            try:
                import ctypes

                native_form = getattr(window, "native", None)
                handle_obj = getattr(native_form, "Handle", None)
                hwnd = int(handle_obj.ToInt64()) if handle_obj is not None else 0
                if hwnd:
                    user32 = ctypes.windll.user32
                    if user32.IsIconic(hwnd):
                        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                    user32.SetForegroundWindow(hwnd)
            except Exception:
                pass
        elif sys.platform == "darwin":
            try:
                import AppKit  # type: ignore

                AppKit.NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
            except Exception:
                pass

    def show_main_window(conversation_id: str | None = None) -> None:
        is_window_hidden.clear()
        _activate_native_window()
        if conversation_id and window is not None:
            try:
                payload_js = json.dumps({"conversationId": conversation_id})
                window.evaluate_js(
                    f"window.dispatchEvent(new CustomEvent('agenthub-open-conversation', {{ detail: {payload_js} }}));"
                )
            except Exception:
                pass

    tray_icon_file = _resolve_icon_path("app_icon.ico" if sys.platform == "win32" else "app_icon.png")
    tray_controller: DesktopTrayController | None = None

    def quit_app() -> None:
        is_quitting.set()
        desktop_bridge.unregister()
        if tray_controller is not None:
            tray_controller.stop()
        if window is not None:
            try:
                window.destroy()
            except Exception:
                pass
        os._exit(0)

    tray_controller = DesktopTrayController(
        icon_path=tray_icon_file,
        on_show_window=show_main_window,
        on_quit=quit_app,
    )

    def on_closing():
        # 点击右上角关闭按钮时隐藏窗口到托盘，保持后台 FastAPI 与会话执行不中断；仅托盘「退出」才真正退出
        if not is_quitting.is_set():
            is_window_hidden.set()
            if window is not None:
                try:
                    window.hide()
                except Exception:
                    pass
            if not first_hide_notified.is_set():
                first_hide_notified.set()
                desktop_bridge.notify(
                    "AgentHub 已转入后台运行",
                    "服务仍在后台继续运行，点击托盘图标可随时重新打开对话窗口。",
                    event_type="tray_minimized",
                )
            return False
        return True

    def on_closed():
        if is_quitting.is_set():
            desktop_bridge.unregister()
            if tray_controller is not None:
                tray_controller.stop()
            os._exit(0)

    def on_shown():
        # 窗体就绪后绑定原生透明 Logo 图标到 Windows 标题栏与任务栏
        _apply_windows_window_icon(_resolve_icon_path("app_icon.ico"))

    def on_gui_ready():
        _start_singleton_wake_listener(lambda: show_main_window())
        if tray_controller is not None:
            tray_controller.start()
            desktop_bridge.register(
                is_hidden_fn=is_window_hidden.is_set,
                show_window_fn=show_main_window,
                notify_fn=tray_controller.notify,
            )

    if window:
        window.events.closing += on_closing
        window.events.closed += on_closed
        window.events.shown += on_shown

    # 启动 GUI 事件循环（private_mode=True 彻底禁用 WebView2 磁盘与 HTTP 强缓存，保证修改代码立即生效）
    webview.start(on_gui_ready, debug=is_debug, private_mode=True)


if __name__ == "__main__":
    main()

