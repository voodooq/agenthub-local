"""
网络代理自适应检测模块
自动探测 Windows 注册表、macOS scutil 与系统环境变量，
实现 Go CLI 子进程与后端 HTTP 客户端在代理网络环境下的秒级连通。
"""
import ipaddress
import os
import re
import socket
import subprocess
import sys
from typing import Any, Optional
from urllib.parse import urlparse
from .logging_config import logger

_PROXY_ENV_KEYS = ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy", "all_proxy")
_AUTO_INJECTED_PROXY_URL: str | None = None


def _is_loopback_proxy_alive(proxy_url: str) -> bool:
    """若代理指向本机回环地址，用极短 TCP 探活确认 VPN/代理进程仍在监听，防止关 VPN 后僵尸配置阻断直连。"""
    try:
        parsed = urlparse(proxy_url if "://" in proxy_url else f"http://{proxy_url}")
        host = (parsed.hostname or "").strip().lower()
        port = parsed.port
        if not host or not port:
            return True
        if host not in ("127.0.0.1", "localhost", "::1"):
            return True
        with socket.create_connection((host, int(port)), timeout=0.25):
            return True
    except OSError:
        return False


def _detect_macos_scutil_proxy() -> Optional[str]:
    """通过 macOS 原生 scutil --proxy 检测系统 HTTPS / HTTP 代理设置。"""
    try:
        proc = subprocess.run(
            ["scutil", "--proxy"],
            capture_output=True,
            text=True,
            timeout=1.5,
        )
        if proc.returncode != 0 or not proc.stdout:
            return None
        out = proc.stdout
        for prefix in ("HTTPS", "HTTP"):
            en_match = re.search(rf"{prefix}Enable\s*:\s*1\b", out)
            host_match = re.search(rf"{prefix}Proxy\s*:\s*(\S+)", out)
            port_match = re.search(rf"{prefix}Port\s*:\s*(\d+)", out)
            if en_match and host_match and port_match:
                return f"http://{host_match.group(1)}:{port_match.group(1)}"
    except Exception as e:
        logger.debug(f"读取 macOS scutil 系统代理跳过: {e}")
    return None


def _detect_live_os_proxy() -> tuple[bool, Optional[str]]:
    """实时探测操作系统原生代理设置，返回 (os_checked, active_proxy_url)。"""
    if sys.platform == "win32":
        try:
            import winreg

            reg_key = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
            )
            proxy_enable, _ = winreg.QueryValueEx(reg_key, "ProxyEnable")
            proxy_server = ""
            if proxy_enable == 1:
                proxy_server, _ = winreg.QueryValueEx(reg_key, "ProxyServer")
            winreg.CloseKey(reg_key)
            if proxy_enable == 1 and proxy_server:
                # proxy_server 格式可能是 "127.0.0.1:10808" 或 "http=127.0.0.1:10808;https=127.0.0.1:10808"
                if "=" in proxy_server:
                    for part in proxy_server.split(";"):
                        if part.startswith("http=") or part.startswith("https="):
                            addr = part.split("=")[1]
                            return True, (f"http://{addr}" if "://" not in addr else addr)
                addr = proxy_server.strip()
                return True, (f"http://{addr}" if "://" not in addr else addr)
            return True, None
        except Exception as e:
            logger.debug(f"读取 Windows 注册表代理失败: {e}")
            return False, None
    elif sys.platform == "darwin":
        return True, _detect_macos_scutil_proxy()
    return False, None


def get_system_proxy_url() -> Optional[str]:
    """
    自适应实时获取当前系统的有效 HTTP/S 代理地址。
    在 Windows/macOS 下优先实时检测系统代理开关（防止启动后关闭 VPN 导致残留环境变量引发 ConnectError），
    并对本机回环代理端口做毫秒级探活验证。
    """
    global _AUTO_INJECTED_PROXY_URL

    os_checked, live_os_proxy = _detect_live_os_proxy()
    if os_checked:
        if live_os_proxy:
            return live_os_proxy
        # 若系统代理已关闭，清理曾经自动写入进程的僵尸代理变量
        if _AUTO_INJECTED_PROXY_URL:
            for k in _PROXY_ENV_KEYS:
                if os.environ.get(k) == _AUTO_INJECTED_PROXY_URL:
                    os.environ.pop(k, None)
            _AUTO_INJECTED_PROXY_URL = None

    for var in _PROXY_ENV_KEYS:
        val = (os.environ.get(var) or "").strip()
        if not val:
            continue
        candidate = val if "://" in val else f"http://{val}"
        if os_checked and _AUTO_INJECTED_PROXY_URL and candidate == _AUTO_INJECTED_PROXY_URL:
            continue
        if _is_loopback_proxy_alive(candidate):
            return candidate

    return None


def get_system_proxy_env() -> dict[str, str]:
    """生成适用于子进程的代理环境变量映射"""
    proxy_url = get_system_proxy_url()
    if not proxy_url:
        return {}

    return {
        "HTTP_PROXY": proxy_url,
        "HTTPS_PROXY": proxy_url,
        "ALL_PROXY": proxy_url,
        "http_proxy": proxy_url,
        "https_proxy": proxy_url,
        "all_proxy": proxy_url,
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
    }


def apply_system_proxy_to_process() -> None:
    """将检测到的代理写入当前 Python 进程环境变量（避免本地回环受影响）"""
    global _AUTO_INJECTED_PROXY_URL
    proxy_env = get_system_proxy_env()
    if proxy_env:
        _AUTO_INJECTED_PROXY_URL = proxy_env.get("HTTP_PROXY")
        for k, v in proxy_env.items():
            if k not in os.environ:
                os.environ[k] = v
        logger.info(f"已自动加载并注入系统网络代理: {proxy_env.get('HTTP_PROXY')}")


_EDGE_LOCAL_BYPASS_HOSTS = frozenset(
    {"localhost", "127.0.0.1", "0.0.0.0", "::1", "host.docker.internal"}
)


def is_local_or_private_host(target_url: str) -> bool:
    """判断目标 URL 主机是否为本机回环或局域网私有 IP（直连免代理）。"""
    host = (urlparse((target_url or "").strip()).hostname or "").strip().lower()
    if not host:
        return True
    if host in _EDGE_LOCAL_BYPASS_HOSTS or host.endswith(".local"):
        return True
    try:
        ip_obj = ipaddress.ip_address(host)
        return ip_obj.is_loopback or ip_obj.is_private or ip_obj.is_link_local
    except ValueError:
        return False


def build_master_httpx_kwargs(
    target_url: str,
    *,
    timeout: float = 30.0,
    connect_timeout: float = 20.0,
    auth: Any = None,
) -> dict[str, Any]:
    """构建边缘端连接主控端/下载直链的 httpx.AsyncClient 参数：
    - 内网或本机回环强制关闭系统代理 (trust_env=False)，防止被本地代理软件劫持；
    - 公网域名自动探测并复用系统 HTTP/HTTPS 代理，避免屏蔽代理造成 ConnectTimeout。
    """
    import httpx

    eff_timeout = httpx.Timeout(timeout, connect=min(float(timeout), float(connect_timeout)))
    kwargs: dict[str, Any] = {"timeout": eff_timeout}
    if auth is not None:
        kwargs["auth"] = auth

    if is_local_or_private_host(target_url):
        kwargs["trust_env"] = False
    else:
        proxy_url = get_system_proxy_url()
        if proxy_url:
            kwargs["proxy"] = proxy_url
        else:
            kwargs["trust_env"] = False
    return kwargs


def strip_proxy_from_httpx_kwargs(kwargs: dict[str, Any]) -> dict[str, Any]:
    """移除 httpx 参数中的代理配置并关闭环境代理读取，用于代理失败时降级直连。"""
    direct = dict(kwargs)
    direct.pop("proxy", None)
    direct["trust_env"] = False
    return direct


