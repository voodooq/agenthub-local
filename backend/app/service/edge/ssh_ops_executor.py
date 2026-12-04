"""
v1.8.1 边缘端零依赖原生 SSH 运维执行器（T-181-06）。
核心安全机制：
1. 不引入 paramiko/asyncssh 等重型第三方库，100% 兼容 4MB .pyc 热更；
2. 参数正则白名单 + 危险元字符拦截 + shlex.quote 转义（违规直报 L3 审计）；
3. Linux/macOS 优先 /dev/shm + 0o600，Windows 使用 icacls /inheritance:r /grant:r "<user>:(F)"；
4. known_hosts 兼容非 22 端口 [host]:port <algo> <base64>；
5. finally 中先确保子进程彻底退出/强杀，再全零覆写删除临时文件；支持 Kill-Switch 强杀活跃进程。
"""
from __future__ import annotations

import asyncio
import getpass
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Coroutine

from ...core.logging_config import logger
from ...schema.master_edge_schema import RunbookSshOpsSpec
from .retro_distiller import scrub_pii
from .telemetry_flusher import telemetry_flusher

_DANGEROUS_META_RE = re.compile(r"[;&|`$><\r\n]")
_PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}")
_PRIVATE_KEY_BLOCK_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.MULTILINE,
)
_IBSSH_TOKEN_RE = re.compile(r"\bibssh_[A-Za-z0-9_-]{8,}\b")


def extract_template_placeholders(command_template: str) -> list[str]:
    """按出现顺序去重提取命令模板中的 {{占位符}} 参数名列表。"""
    seen: set[str] = set()
    ordered: list[str] = []
    for match in _PLACEHOLDER_RE.finditer(command_template or ""):
        name = match.group(1).strip()
        if name and name not in seen:
            seen.add(name)
            ordered.append(name)
    return ordered


def extract_extra_secrets(secret: dict[str, Any]) -> list[str]:
    """提取需在日志与 IM 输出中重点擦除的凭据明文（私钥与网关 Token 用户名）。"""
    out: list[str] = []
    priv_pem = str(secret.get("private_key_pem") or "")
    if priv_pem:
        out.append(priv_pem)
    username = str(secret.get("username") or "").strip()
    if username.startswith("ibssh_"):
        out.append(username)
    return out


def is_token_gateway_secret(secret: dict[str, Any]) -> bool:
    """判定是否为 InstaBox 等无私钥 Token 网关凭据（兼容存量默认 private_key 模式）。"""
    auth_mode = str(secret.get("auth_mode") or "").strip().lower()
    username = str(secret.get("username") or "").strip()
    return auth_mode == "token_gateway" or username.startswith("ibssh_")


def scrub_ssh_output(
    text: str,
    *,
    extra_secrets: list[str] | None = None,
    max_chars: int = 0,
) -> str:
    """对 SSH 命令输出执行 PII、私钥块、网关 Token 擦除与安全长度截断。"""
    cleaned = _PRIVATE_KEY_BLOCK_RE.sub("<PRIVATE_KEY_REDACTED>", text or "")
    cleaned = _IBSSH_TOKEN_RE.sub("<SSH_TOKEN_REDACTED>", cleaned)
    for sec in extra_secrets or []:
        sec_str = (sec or "").strip()
        if len(sec_str) >= 6:
            cleaned = cleaned.replace(sec_str, "<SECRET>")
    cleaned = scrub_pii(cleaned)
    if max_chars > 0 and len(cleaned) > max_chars:
        return cleaned[:max_chars].rstrip() + "\n...(输出过长已截断)"
    return cleaned


def format_known_hosts_line(host: str, port: int, host_public_key: str) -> str:
    """生成 OpenSSH 标准 known_hosts 行，兼容非 22 端口的 [host]:port 格式。"""
    clean_host = host.strip()
    clean_pub = " ".join(host_public_key.strip().split()[:2])
    host_entry = clean_host if port == 22 else f"[{clean_host}]:{port}"
    return f"{host_entry} {clean_pub}\n"


def validate_and_render_ssh_command(
    spec: RunbookSshOpsSpec,
    params: dict[str, Any] | None,
) -> str:
    """双重防注入校验并安全渲染远程 SSH 命令。"""
    safe_params: dict[str, str] = {}
    incoming = params or {}

    for p_name, p_schema in spec.params_schema.items():
        if p_name not in incoming:
            raise ValueError(f"SSH_PARAM_MISSING: {p_name}")
        raw_val = str(incoming[p_name])
        if _DANGEROUS_META_RE.search(raw_val):
            raise ValueError(f"SSH_PARAM_METACHAR_BLOCKED: {p_name}")
        if ".." in raw_val:
            raise ValueError(f"SSH_PARAM_PATH_TRAVERSAL_BLOCKED: {p_name}")
        if not re.fullmatch(p_schema.pattern, raw_val):
            raise ValueError(f"SSH_PARAM_PATTERN_MISMATCH: {p_name}")
        safe_params[p_name] = shlex.quote(raw_val)

    def _replace(m: re.Match[str]) -> str:
        key = m.group(1)
        if key not in safe_params:
            raise ValueError(f"SSH_UNDECLARED_TEMPLATE_PARAM: {key}")
        return safe_params[key]

    return _PLACEHOLDER_RE.sub(_replace, spec.command_template)


def _create_ephemeral_ssh_dir() -> Path:
    shm = Path("/dev/shm")
    if sys.platform != "win32" and shm.is_dir() and os.access(shm, os.W_OK):
        return Path(tempfile.mkdtemp(prefix="ah_ssh_", dir=str(shm)))
    return Path(tempfile.mkdtemp(prefix="ah_ssh_"))


def _lock_key_file_permissions(key_path: Path) -> None:
    if sys.platform == "win32":
        user = os.environ.get("USERNAME") or getpass.getuser()
        subprocess.run(
            ["icacls", str(key_path), "/inheritance:r", "/grant:r", f"{user}:(F)"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    else:
        os.chmod(key_path, 0o600)


def _secure_wipe_file(path: Path) -> None:
    try:
        if path.is_file():
            size = path.stat().st_size
            if size > 0:
                with open(path, "r+b") as f:
                    f.write(b"\x00" * size)
                    f.flush()
                    os.fsync(f.fileno())
            path.unlink(missing_ok=True)
    except OSError as exc:
        logger.debug(f"[SshOps] 安全擦除临时文件异常: {exc}")


class SshOpsExecutor:
    """边缘端原生 OpenSSH 非交互式安全执行器。"""

    def __init__(self) -> None:
        self._active_processes: set[asyncio.subprocess.Process] = set()
        self._spawn_hook_for_test: Callable[..., Coroutine[Any, Any, tuple[int, str, str]]] | None = None

    def set_spawn_hook_for_test(
        self,
        hook: Callable[..., Coroutine[Any, Any, tuple[int, str, str]]] | None,
    ) -> None:
        """供测试注入无真实远端 SSH 服务器的子进程模拟钩子。"""
        self._spawn_hook_for_test = hook

    async def kill_all_active_processes(self) -> int:
        """Kill-Switch 触发时立即强杀全部活跃 SSH 子进程。"""
        killed = 0
        for proc in list(self._active_processes):
            if proc.returncode is None:
                try:
                    proc.kill()
                    await proc.wait()
                    killed += 1
                except Exception:
                    pass
        self._active_processes.clear()
        return killed

    async def execute(
        self,
        *,
        cap_id: str,
        spec: RunbookSshOpsSpec,
        secret: dict[str, Any],
        params: dict[str, Any] | None = None,
        record_edge_audit: bool = True,
    ) -> dict[str, Any]:
        """校验参数 -> 写受限临时私钥与 known_hosts -> 执行 ssh -> 强制清理回收。"""
        try:
            rendered_cmd = validate_and_render_ssh_command(spec, params)
        except ValueError as exc:
            if record_edge_audit:
                await telemetry_flusher.record_edge_audit(
                    level="L3",
                    event_type="SSH_COMMAND_INJECTION_BLOCKED",
                    cap_id=cap_id,
                    summary={"error": str(exc), "params": {k: str(v)[:40] for k, v in (params or {}).items()}},
                )
            return {"success": False, "blocked": True, "error": str(exc)}

        host = str(secret.get("host") or "").strip()
        port = int(secret.get("port") or 22)
        username = str(secret.get("username") or "").strip()
        priv_pem = str(secret.get("private_key_pem") or "")
        host_pub = str(secret.get("host_public_key") or "").strip()
        use_token_gateway = is_token_gateway_secret(secret)

        if not host or not username or not priv_pem or not host_pub:
            return {"success": False, "error": "SSH_VAULT_SECRET_INCOMPLETE"}

        eph_dir = _create_ephemeral_ssh_dir()
        key_path = eph_dir / "id_ops"
        kh_path = eph_dir / "known_hosts"
        proc: asyncio.subprocess.Process | None = None

        try:
            key_path.write_text(priv_pem.rstrip() + "\n", encoding="utf-8")
            _lock_key_file_permissions(key_path)
            kh_path.write_text(format_known_hosts_line(host, port, host_pub), encoding="utf-8")

            cmd = [
                "ssh",
                "-p",
                str(port),
                "-o",
                "BatchMode=yes",
                "-o",
                "StrictHostKeyChecking=yes",
                "-o",
                f"UserKnownHostsFile={kh_path}",
                "-o",
                "IdentitiesOnly=yes",
                "-o",
                "GSSAPIAuthentication=no",
                "-o",
                "ConnectTimeout=10",
                "-o",
                "ServerAliveInterval=15",
            ]
            if use_token_gateway:
                # InstaBox 等无私钥 Token 网关不走公钥认证，禁止发送占位私钥防止握手阶段被提前中断
                cmd.extend(["-o", "PubkeyAuthentication=no"])
            else:
                cmd.extend(["-i", str(key_path)])
            cmd.extend([f"{username}@{host}", rendered_cmd])

            if self._spawn_hook_for_test is not None:
                rc, out_txt, err_txt = await self._spawn_hook_for_test(cmd, key_path, kh_path)
            else:
                try:
                    proc = await asyncio.create_subprocess_exec(
                        *cmd,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                    )
                except FileNotFoundError:
                    return {
                        "success": False,
                        "error": "SSH_CLIENT_NOT_INSTALLED: 当前运行环境缺少 ssh 客户端（请在容器安装 openssh-client 或重建镜像）",
                    }
                self._active_processes.add(proc)
                try:
                    out_b, err_b = await asyncio.wait_for(
                        proc.communicate(),
                        timeout=float(spec.timeout_seconds),
                    )
                except asyncio.TimeoutError:
                    proc.kill()
                    await proc.wait()
                    return {"success": False, "error": f"SSH_TIMEOUT_{spec.timeout_seconds}S"}
                rc = proc.returncode or 0
                out_txt = out_b.decode("utf-8", errors="replace")
                err_txt = err_b.decode("utf-8", errors="replace")

            max_b = spec.max_output_bytes
            extra_secs = extract_extra_secrets(secret)
            clean_out = scrub_ssh_output(out_txt[:max_b], extra_secrets=extra_secs)
            clean_err = scrub_ssh_output(err_txt[:max_b], extra_secrets=extra_secs)

            if record_edge_audit:
                await telemetry_flusher.record_edge_audit(
                    level="L2",
                    event_type="SSH_OPS_EXECUTED",
                    cap_id=cap_id,
                    summary={
                        "host": host,
                        "port": port,
                        "returncode": rc,
                        "command_template": spec.command_template,
                    },
                )
            return {
                "success": rc == 0,
                "returncode": rc,
                "stdout": clean_out,
                "stderr": clean_err,
            }
        finally:
            # 必须先确保子进程彻底退出/强杀，再全零覆写删除临时文件
            if proc is not None:
                self._active_processes.discard(proc)
                if proc.returncode is None:
                    try:
                        proc.kill()
                        await proc.wait()
                    except Exception:
                        pass
            _secure_wipe_file(key_path)
            _secure_wipe_file(kh_path)
            shutil.rmtree(eph_dir, ignore_errors=True)


ssh_ops_executor = SshOpsExecutor()

