"""
Gemini / Antigravity CLI 账号目录管理服务
负责为每个账号创建/删除独立 GEMINI_CLI_HOME 目录，
以及引导用户在该目录完成官方 CLI 登录授权
基于 Windows 全环境兼容的子进程管道适配器
"""
import os
import re
import sys
import json
import subprocess
import threading
import asyncio
from pathlib import Path
from typing import Any, Tuple

from ..core.logging_config import logger
from ..core.proxy_helper import get_system_proxy_env, get_system_proxy_url
from ..core.runtime_paths import get_silent_subprocess_kwargs
from ..repository.account_repository import AccountRepository
from .agent_runner import _find_cli_binary

# 账号目录根路径（优先使用 .agenthub/accounts，兼容回退旧路径）
_new_root = Path.home() / ".agenthub" / "accounts"
_legacy_root = Path.home() / ".gemini" / "geminihub-accounts"
ACCOUNTS_ROOT = _legacy_root if not _new_root.exists() and _legacy_root.exists() else _new_root

# 内存中暂存各账号拉起登录时捕获的 OAuth 授权链接或终端命令
_AUTH_URL_STORE: dict[str, str] = {}
_AUTH_MSG_STORE: dict[str, str] = {}

CLI_MULTI_POOL_BLOCK_MSG = (
    "根据 Google Antigravity 服务条款（antigravity.google/terms），禁止多账号拼池（pooling）、自动切号轮询与共享转售额度。"
    "仅支持纳管本机唯一官方原生 CLI 无头运行时（Antigravity-Local），"
    "扩容并发请配置 Google AI Studio API Key 或本地模型。"
)


class CliLoginProcess:
    """Windows 全环境透明兼容的 CLI 登录子进程管理器（彻底免疫 NotImplementedError）"""
    def __init__(self, cmd: list[str], env: dict[str, str], cwd: str, alias: str):
        self.alias = alias
        silent_opts = get_silent_subprocess_kwargs()
        if sys.platform == "win32":
            self._proc: subprocess.Popen[bytes] = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                cwd=cwd,
                creationflags=int(silent_opts.get("creationflags", 0)),
                startupinfo=silent_opts.get("startupinfo"),
            )
        else:
            self._proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                cwd=cwd,
            )
        self.pid = self._proc.pid
        self.returncode: int | None = None

        def _pump_stream(stream: Any, name: str) -> None:
            url_pattern = re.compile(r'https://[^\s]+(?:accounts\.google\.com|oauth)[^\s]*')
            while True:
                line_bytes = stream.readline()
                if not line_bytes:
                    break
                line = line_bytes.decode("utf-8", errors="replace").strip()
                if line:
                    logger.info(f"[CLI Login - {alias} - {name}]: {line}")
                    m = url_pattern.search(line)
                    if m:
                        url = m.group(0).rstrip(").,;")
                        _AUTH_URL_STORE[alias] = url
                        logger.info(f"捕获到账号 [{alias}] 官方登录授权 URL: {url}")
            try:
                stream.close()
            except Exception:
                pass

        threading.Thread(target=_pump_stream, args=(self._proc.stdout, "stdout"), daemon=True).start()
        threading.Thread(target=_pump_stream, args=(self._proc.stderr, "stderr"), daemon=True).start()

    def write_stdin(self, text: str) -> None:
        """向等待中的 CLI 进程写入授权码并冲刷管道（同时支持 Windows CRLF 与 LF 冲刷）"""
        if self._proc.stdin and not self._proc.stdin.closed:
            clean = text.strip()
            # 写入 CRLF 确保 Windows 控制台感知回车
            self._proc.stdin.write(f"{clean}\r\n".encode("utf-8"))
            self._proc.stdin.flush()
            logger.info(f"已向账号 [{self.alias}] 管道写入授权码并冲刷缓冲区 (长度: {len(clean)})")

    def poll(self) -> int | None:
        self.returncode = self._proc.poll()
        return self.returncode

    def kill(self) -> None:
        try:
            self._proc.kill()
        except Exception:
            pass


_CLI_PROC_STORE: dict[str, CliLoginProcess] = {}


def get_account_cli_home(alias: str) -> Path:
    """根据账号别名获取其专属 CLI 目录路径"""
    return ACCOUNTS_ROOT / alias


def open_interactive_terminal(alias: str) -> bool:
    raise PermissionError(CLI_MULTI_POOL_BLOCK_MSG)


def get_windows_account_cmd(alias: str) -> str:
    """生成适用于 Windows PowerShell 的账号专属交互式登录命令"""
    cli_bin, _ = _find_cli_binary()
    acc_dir = ACCOUNTS_ROOT / alias
    return f'$env:GEMINI_CLI_HOME="{acc_dir}"; & "{cli_bin}" -p "hi"'


def get_account_auth_info(alias: str) -> dict:
    """获取指定账号的授权指引信息"""
    return {
        "auth_url": _AUTH_URL_STORE.get(alias),
        "auth_command": get_windows_account_cmd(alias),
        "auth_message": _AUTH_MSG_STORE.get(alias)
    }


def create_account_dir(alias: str) -> Path:
    """
    为账号创建独立 CLI 目录，预置 OAuth 设置并设置安全权限（仅当前用户可读写）。
    """
    account_dir = get_account_cli_home(alias)
    account_dir.mkdir(parents=True, exist_ok=True)

    gemini_conf_dir = account_dir / ".gemini"
    gemini_conf_dir.mkdir(parents=True, exist_ok=True)
    settings_file = gemini_conf_dir / "settings.json"
    if not settings_file.exists():
        try:
            settings_file.write_text(
                json.dumps({
                    "security": {
                        "auth": {
                            "selectedType": "oauth-personal"
                        }
                    }
                }, indent=2),
                encoding="utf-8"
            )
        except Exception as e:
            logger.warning(f"预置 settings.json 失败: {e}")

    try:
        username = os.environ.get("USERNAME", "")
        if username:
            subprocess.run(
                ["icacls", str(account_dir), "/inheritance:r",
                 "/grant:r", f"{username}:(OI)(CI)F"],
                capture_output=True, check=False,
                **get_silent_subprocess_kwargs(),
            )
    except Exception as e:
        logger.warning(f"设置账号目录权限失败（非致命）: {e}")

    return account_dir


def delete_account_dir(alias: str) -> None:
    """删除账号专属 CLI 目录（账号删除时调用）"""
    import shutil
    account_dir = get_account_cli_home(alias)
    if account_dir.exists():
        shutil.rmtree(account_dir, ignore_errors=True)
        logger.info(f"已删除账号目录: {account_dir}")
    _AUTH_URL_STORE.pop(alias, None)
    _AUTH_MSG_STORE.pop(alias, None)
    proc = _CLI_PROC_STORE.pop(alias, None)
    if proc:
        proc.kill()


def is_account_logged_in(alias: str) -> bool:
    """
    检测账号是否已完成 CLI 登录（目录内存在有效的凭据文件或为宿主机已纳管原生引擎）
    """
    if alias.lower() in ("antigravity-local", "default", "antigravity_local"):
        return True

    account_dir = get_account_cli_home(alias)
    gemini_dir = account_dir / ".gemini"

    # 检查进程退出状态
    proc = _CLI_PROC_STORE.get(alias)
    if proc and proc.poll() == 0:
        return True

    creds_exist = (
        (gemini_dir / "oauth_creds.json").exists()
        or (gemini_dir / "google_accounts.json").exists()
        or (gemini_dir / "credentials.json").exists()
        or (gemini_dir / "tokens.json").exists()
        or (account_dir / "installation_id").exists()
    )
    if creds_exist:
        return True

    settings_path = gemini_dir / "settings.json"
    if settings_path.exists():
        try:
            content = json.loads(settings_path.read_text(encoding="utf-8"))
            if content.get("security", {}).get("auth", {}).get("token"):
                return True
        except Exception:
            pass

    return False


def get_login_status_all(aliases: list[str]) -> dict[str, bool]:
    """批量查询多个账号的登录状态"""
    return {alias: is_account_logged_in(alias) for alias in aliases}


def get_account_auth_url(alias: str) -> str | None:
    """获取指定账号捕获到的 OAuth 登录地址"""
    return _AUTH_URL_STORE.get(alias)


async def launch_cli_login(alias: str) -> dict:
    """已按安全合规要求禁用多 CLI 账号拉起登录。"""
    raise PermissionError(CLI_MULTI_POOL_BLOCK_MSG)


class CliAccountService:
    """Gemini CLI 账号管理服务门面"""

    async def add_account(self, alias: str, email: str | None = None,
                          priority: int = 1) -> dict:
        """已按安全合规要求禁用新建隔离多 CLI 账号。"""
        raise PermissionError(CLI_MULTI_POOL_BLOCK_MSG)

    async def submit_auth_code(self, alias: str, code: str) -> Tuple[bool, str]:
        """向正在等待交互式输入的 CLI 进程 stdin 写入用户复制的 Google 授权代码"""
        proc = _CLI_PROC_STORE.get(alias)
        if not proc or proc.poll() is not None:
            return False, "当前未检测到正在运行的授权进程，请重新点击拉起登录"

        try:
            proc.write_stdin(code.strip())
            logger.info(f"已成功向账号 [{alias}] CLI 子进程写入授权码")
            return True, "授权码已成功提交给 CLI 进程，正在完成认证..."
        except Exception as e:
            logger.error(f"向 CLI 子进程写入授权码失败: {e}")
            return False, f"写入授权码异常: {str(e)}"

    async def remove_account(self, account_id: int) -> None:
        """删除账号：从数据库删除并清理 CLI 目录"""
        account = await AccountRepository.get_by_id(account_id)
        if account:
            delete_account_dir(account.name)
            await AccountRepository.delete(account_id)

    def get_login_status(self, alias: str) -> bool:
        """查询单个账号是否已完成登录"""
        return is_account_logged_in(alias)


    async def import_system_cli_account(self, priority: int = 1) -> dict:
        """
        一键纳管宿主机已安装且已登录的官方 Antigravity / Gemini CLI 原生引擎（全库严格锁定单实例）
        """
        cli_bin, cli_type = _find_cli_binary()
        if not cli_bin:
            raise FileNotFoundError("未在系统中检测到可用的 Antigravity (agy) 或 Gemini CLI 可执行文件")

        alias = "Antigravity-Local"
        detected_email = "local-antigravity@gemini"
        try:
            from .antigravity_service import antigravity_service
            env_info = antigravity_service.detect_environment()
            if env_info.active_email:
                detected_email = env_info.active_email
        except Exception:
            pass

        all_accounts = await AccountRepository.get_all()
        for acc in all_accounts:
            if acc.name == alias or (acc.auth_type == "gemini_cli" and acc.cli_home_dir == "default"):
                return {
                    "account_id": acc.id,
                    "alias": acc.name,
                    "active_email": detected_email,
                    "cli_type": cli_type,
                    "cli_binary": cli_bin,
                    "message": f"宿主机官方 {cli_type} 原生引擎已存在于算力池中（就绪状态）！"
                }

        other_cli = [acc for acc in all_accounts if acc.auth_type == "gemini_cli"]
        if other_cli:
            raise PermissionError(
                f"当前算力池已存在其他 CLI 账号（{[a.name for a in other_cli]}），请先删除多余 CLI 账号后再纳管本机单实例引擎。"
            )

        account_id = await AccountRepository.create({
            "name": alias,
            "auth_type": "gemini_cli",
            "credentials": "system_default",
            "priority": priority,
            "rpm_limit": 60,
            "rpd_limit": 1500,
            "email": detected_email,
            "cli_home_dir": "default",
            "extra_meta": json.dumps({"source": "system_default", "cli_binary": cli_bin})
        })

        logger.info(f"成功一键纳管宿主机官方 {cli_type} 原生引擎 (ID: {account_id})")
        return {
            "account_id": account_id,
            "alias": alias,
            "active_email": detected_email,
            "cli_type": cli_type,
            "cli_binary": cli_bin,
            "message": f"成功一键纳管宿主机官方 {cli_type} 原生引擎（{detected_email}），已就绪可随时调用！"
        }


cli_account_service = CliAccountService()
