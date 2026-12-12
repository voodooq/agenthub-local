"""
Antigravity IDE 本地凭据管理与无缝切号服务
负责宿主机 Antigravity 安装与账号配置文件探测、本地账号同步与一键切号
支持宿主机原生运行及 Docker 容器挂载探测
"""
import os
import json
import sqlite3
from pathlib import Path
from typing import Any
from ..core.logging_config import logger
from ..repository.account_repository import AccountRepository
from ..schema.account_schema import AntigravityDetectResponse


class AntigravityService:
    """Antigravity IDE 本地联动服务"""

    def __init__(self) -> None:
        self.user_home = os.path.expanduser("~")
        self.appdata = os.environ.get("APPDATA", os.path.join(self.user_home, "AppData", "Roaming"))
        self.known_install_paths = [
            r"D:\Programs\Antigravity IDE\bin",
            r"D:\Programs\Antigravity\bin",
            r"C:\Program Files\Antigravity\bin",
            os.path.join(self.user_home, "AppData", "Local", "Programs", "Antigravity", "bin"),
            "/mnt/d/Programs/Antigravity IDE/bin",
            "/mnt/d/Programs/Antigravity/bin",
            os.path.expanduser("~/.gemini/bin"),
        ]

    def _resolve_accounts_json_path(self) -> str:
        """智能解析宿主机或容器内的 google_accounts.json 真实路径"""
        candidates = [
            "/root/.gemini/google_accounts.json",
            os.path.join(self.user_home, ".gemini", "google_accounts.json"),
            "/host_gemini/google_accounts.json"
        ]
        for p in candidates:
            if os.path.exists(p):
                return p
        return os.path.join(self.user_home, ".gemini", "google_accounts.json")

    def _resolve_ide_state_db_path(self) -> str | None:
        """解析跨平台 Antigravity IDE 本地状态库 state.vscdb 路径。"""
        candidates = [
            os.path.join(self.appdata, "Antigravity", "User", "globalStorage", "state.vscdb"),
            os.path.join(self.user_home, "Library", "Application Support", "Antigravity", "User", "globalStorage", "state.vscdb"),
            os.path.join(self.user_home, ".config", "Antigravity", "User", "globalStorage", "state.vscdb"),
            "/root/.config/Antigravity/User/globalStorage/state.vscdb",
        ]
        for p in candidates:
            if p and os.path.isfile(p):
                return p
        return None

    def _detect_ide_active_email(self) -> str | None:
        """以只读不加锁模式读取 Antigravity IDE 当前登录邮箱（绝不读取或暴露 apiKey 等敏感凭据）。"""
        db_path = self._resolve_ide_state_db_path()
        if not db_path:
            return None
        try:
            uri = f"file:{Path(db_path).resolve().as_posix()}?immutable=1"
            conn = sqlite3.connect(uri, uri=True, timeout=1.0)
            try:
                row = conn.execute(
                    "SELECT value FROM ItemTable WHERE key = ? LIMIT 1",
                    ("antigravityAuthStatus",),
                ).fetchone()
            finally:
                conn.close()
            if not row or not row[0]:
                return None
            raw_val = row[0].decode("utf-8", "ignore") if isinstance(row[0], bytes) else str(row[0])
            data = json.loads(raw_val)
            if isinstance(data, dict):
                email = str(data.get("email") or "").strip()
                if email and "@" in email:
                    return email
        except Exception as exc:
            logger.debug(f"只读探测 Antigravity IDE 状态库邮箱失败（已安全忽略）: {exc}")
        return None

    def detect_environment(self) -> AntigravityDetectResponse:
        """
        探测本地 Antigravity IDE 运行环境及账号凭据状态
        :returns: AntigravityDetectResponse 探测结构
        """
        installed_path = None
        for p in self.known_install_paths:
            if os.path.exists(p):
                installed_path = p
                break

        ide_active_email = self._detect_ide_active_email()
        accounts_json_path = self._resolve_accounts_json_path()
        accounts_file_exists = os.path.exists(accounts_json_path)
        cli_active_email = None
        old_emails: list[str] = []

        if accounts_file_exists:
            try:
                with open(accounts_json_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    cli_active_email = data.get("active")
                    old_emails = data.get("old", [])
            except Exception as e:
                logger.error(f"读取 google_accounts.json 异常: {e}")

        active_email = ide_active_email or cli_active_email
        if cli_active_email and ide_active_email and cli_active_email != ide_active_email and cli_active_email not in old_emails:
            old_emails = [cli_active_email, *old_emails]

        total_accounts = (1 if active_email else 0) + len(old_emails)

        detected = bool(installed_path or accounts_file_exists or ide_active_email)

        return AntigravityDetectResponse(
            detected=detected,
            installed_path=installed_path or "D:\\Programs\\Antigravity IDE\\bin (本机)",
            accounts_file_path=accounts_json_path if accounts_file_exists else None,
            active_email=active_email,
            old_emails=old_emails,
            total_accounts=total_accounts,
            database_path=None,
            database_exists=False
        )

    async def sync_local_accounts(self, import_active: bool = True, import_old: bool = True) -> dict[str, Any]:
        """已按防封号安全合规要求禁用批量导入本地 OAuth 账号。"""
        raise PermissionError(
            "为防止触发多账号关联风控封禁，已禁用批量导入本地 OAuth 账号及自动改写 google_accounts.json 切号功能。"
        )

    async def switch_active_account(self, target_email: str, sync_priority: bool = True) -> dict[str, Any]:
        """已按防封号安全合规要求禁用自动改写 google_accounts.json 切号。"""
        raise PermissionError(
            "为防止触发多账号关联风控封禁，已禁用批量导入本地 OAuth 账号及自动改写 google_accounts.json 切号功能。"
        )

        return {
            "success": True,
            "target_email": target_email,
            "previous_active": prev_active,
            "message": f"成功将 Antigravity IDE 活跃账号切换为: {target_email}"
        }


antigravity_service = AntigravityService()
