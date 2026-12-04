"""
主控端双阶段零信任门禁与能力发布服务（MarketGateService）。
职责：
1. 一次性激活码签发、核销绑定、60 秒心跳响应与远程 Kill-Switch；
2. 第一道门：能力市场准入 4 项自动前置体检、管理员审批与 API 级 403 防枚举；
3. 第二道门：7 类能力多版本草稿/测试门禁（Test Gate）/原子发布与历史稳定版一键回滚；
4. 单项能力授权申请与审批流。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import ipaddress
import json
import re
import secrets
import time
import uuid
from typing import Any

from fastapi import HTTPException

from ...core.cap_id_utils import _extract_ascii_slug, resolve_cap_id
from ...core.config import settings
from ...core.logging_config import logger
from ...repository.master_repository import (
    MasterRepository,
    bump_semver_patch,
    compare_semver,
    max_semver,
)
from ...schema.access_control import parse_scope_input
from ...schema.master_edge_schema import (
    CreateCapabilityRequest,
    CreateCapabilityVersionRequest,
    CreateNodeTokenRequest,
    EdgeActivateRequest,
    EdgeHeartbeatRequest,
    EdgeMarketAccessApplyRequest,
    KillSwitchRequest,
    MasterRunbookTestExecuteRequest,
    ReviewEntitlementRequest,
    ReviewMarketRequest,
)
from .crypto_issuer import crypto_issuer


def _parse_semver(ver: str) -> tuple[int, ...]:
    nums: list[int] = []
    for seg in (ver or "0.0.0").strip().lstrip("vV").split("."):
        digits = "".join(ch for ch in seg if ch.isdigit())
        nums.append(int(digits) if digits else 0)
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums[:3])


def is_semver_gte(current_ver: str, min_ver: str) -> bool:
    """比较语义化版本号 current_ver >= min_ver。"""
    return _parse_semver(current_ver) >= _parse_semver(min_ver)


def _hash_activation_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.strip().encode("utf-8")).hexdigest()


def _slugify_cap_id(raw: str) -> str:
    clean_raw = (raw or "").strip()
    ascii_slug = _extract_ascii_slug(clean_raw)
    has_non_ascii_word = any(ord(ch) > 127 and ch.isalnum() for ch in clean_raw)
    if ascii_slug and not has_non_ascii_word:
        return ascii_slug[:48].strip("._-")
    seed = clean_raw or uuid.uuid4().hex
    short_hash = hashlib.sha1(seed.encode("utf-8")).hexdigest()[:10]
    if ascii_slug:
        return f"{ascii_slug[:32].strip('._-')}_{short_hash}"
    return f"cap_{short_hash}"


_SSH_HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)"
    r"(?:\.(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?))*$"
)
_SSH_KEYSCAN_LINE_RE = re.compile(
    r"(ssh-(?:ed25519|rsa|dss)|ecdsa-sha2-nistp(?:256|384|521))\s+([A-Za-z0-9+/=]{16,})"
)


def validate_ssh_host(raw_host: str) -> str:
    """严格校验 SSH 目标主机名/IP，拦截选项注入、空白字符与 user@host 误填。"""
    host = (raw_host or "").strip()
    if not host or len(host) > 253:
        raise HTTPException(status_code=400, detail="SSH_OPS_HOST_INVALID")
    if "@" in host:
        raise HTTPException(
            status_code=400,
            detail="SSH_OPS_HOST_INVALID: Host 仅填写域名或 IP，不要包含 @ 用户名",
        )
    if host.startswith("-") or ".." in host or any(ch.isspace() or ord(ch) < 32 for ch in host):
        raise HTTPException(status_code=400, detail="SSH_OPS_HOST_INVALID")
    if any(ch in host for ch in "/\\;|&$`'\""):
        raise HTTPException(status_code=400, detail="SSH_OPS_HOST_INVALID")

    ip_candidate = host[1:-1] if host.startswith("[") and host.endswith("]") else host
    try:
        ipaddress.ip_address(ip_candidate)
        return host
    except ValueError:
        pass

    if not _SSH_HOSTNAME_RE.fullmatch(host):
        raise HTTPException(status_code=400, detail="SSH_OPS_HOST_INVALID")
    return host


def compute_ssh_pubkey_fingerprint(host_pub: str) -> str:
    """计算 OpenSSH 公钥的标准 SHA256 指纹字符串。"""
    parts = host_pub.strip().split()
    if len(parts) < 2:
        return ""
    raw = base64.b64decode(parts[1].encode("ascii"), validate=True)
    digest = base64.b64encode(hashlib.sha256(raw).digest()).decode("ascii").rstrip("=")
    return f"SHA256:{digest}"


def generate_ephemeral_ssh_keypair() -> dict[str, str]:
    """在内存生成无密码 Ed25519 OpenSSH 密钥对供管理员一键填充（服务端不落盘）。"""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    priv = Ed25519PrivateKey.generate()
    priv_pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.OpenSSH,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    pub_openssh = priv.public_key().public_bytes(
        encoding=serialization.Encoding.OpenSSH,
        format=serialization.PublicFormat.OpenSSH,
    ).decode("utf-8")
    return {
        "private_key_pem": priv_pem,
        "public_key_openssh": pub_openssh,
        "fingerprint_sha256": compute_ssh_pubkey_fingerprint(pub_openssh),
    }


async def probe_ssh_host_key(host: str, port: int = 22) -> dict[str, Any]:
    """使用非 shell ssh-keyscan 数组探测远端 SSH 服务器公钥与指纹（5 秒超时）。"""
    clean_host = validate_ssh_host(host)
    port_int = port
    if port_int < 1 or port_int > 65535:
        raise HTTPException(status_code=400, detail="SSH_OPS_PORT_INVALID")

    cmd = ["ssh-keyscan", "-T", "5", "-p", str(port_int), "--", clean_host]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=500,
            detail="SSH_KEYSCAN_NOT_INSTALLED: 当前运行环境缺少 ssh-keyscan（请在容器安装 openssh-client 或重建镜像）",
        ) from exc
    try:
        out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=5.0)
    except asyncio.TimeoutError as exc:
        if proc.returncode is None:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
        raise HTTPException(status_code=504, detail="SSH_HOST_PROBE_TIMEOUT_5S") from exc

    out_txt = out_b.decode("utf-8", errors="replace")
    err_txt = err_b.decode("utf-8", errors="replace")

    candidates: list[dict[str, str]] = []
    seen_keys: set[str] = set()
    for line in out_txt.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        m = _SSH_KEYSCAN_LINE_RE.search(s)
        if not m:
            continue
        k_type = m.group(1)
        k_blob = m.group(2)
        try:
            base64.b64decode(k_blob.encode("ascii"), validate=True)
        except Exception:
            continue
        pub_line = f"{k_type} {k_blob}"
        if pub_line in seen_keys:
            continue
        seen_keys.add(pub_line)
        candidates.append(
            {
                "key_type": k_type,
                "host_public_key": pub_line,
                "fingerprint_sha256": compute_ssh_pubkey_fingerprint(pub_line),
            }
        )

    if not candidates:
        err_hint = (err_txt.strip().splitlines() or ["目标主机不可达或未响应"])[-1][:120]
        raise HTTPException(status_code=400, detail=f"SSH_HOST_PROBE_FAILED: {err_hint}")

    preferred = next((c for c in candidates if c["key_type"] == "ssh-ed25519"), candidates[0])
    return {
        "host": clean_host,
        "port": port_int,
        "host_public_key": preferred["host_public_key"],
        "key_type": preferred["key_type"],
        "fingerprint_sha256": preferred["fingerprint_sha256"],
        "candidates": candidates,
    }


def validate_ssh_ops_secret(secret: dict[str, Any]) -> None:
    """强校验 ssh_ops 凭据保险箱内容：强制校验 host/port/host_public_key 格式并禁止明文密码录入。"""
    for bad_key in ("password", "passwd", "pwd", "root_password", "passphrase_plain"):
        if str(secret.get(bad_key) or "").strip():
            raise HTTPException(status_code=400, detail="SSH_OPS_PLAINTEXT_PASSWORD_FORBIDDEN")

    raw_host = str(secret.get("host") or "").strip()
    username = str(secret.get("username") or "").strip()
    priv_pem = str(secret.get("private_key_pem") or "").strip()
    host_pub = str(secret.get("host_public_key") or "").strip()

    if not raw_host or not username:
        raise HTTPException(status_code=400, detail="SSH_OPS_HOST_OR_USER_MISSING")
    validate_ssh_host(raw_host)

    try:
        port_int = int(secret.get("port") or 22)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="SSH_OPS_PORT_INVALID") from exc
    if port_int < 1 or port_int > 65535:
        raise HTTPException(status_code=400, detail="SSH_OPS_PORT_INVALID")

    if "PRIVATE KEY" not in priv_pem:
        raise HTTPException(status_code=400, detail="SSH_OPS_PRIVATE_KEY_INVALID")

    pub_match = re.fullmatch(
        r"(ssh-(?:ed25519|rsa|dss)|ecdsa-sha2-nistp(?:256|384|521))\s+([A-Za-z0-9+/=]{16,})(?:\s+.*)?",
        host_pub,
    )
    if not pub_match:
        raise HTTPException(status_code=400, detail="SSH_OPS_HOST_PUBLIC_KEY_INVALID")
    try:
        base64.b64decode(pub_match.group(2).encode("ascii"), validate=True)
    except Exception as exc:
        raise HTTPException(status_code=400, detail="SSH_OPS_HOST_PUBLIC_KEY_INVALID") from exc


def validate_runbook_spec_issues(meta: dict[str, Any]) -> list[str]:
    """静态校验 Runbook 规格完整性、命令模板占位符与参数正则安全性。"""
    from ...scheduler.task_scheduler import CronExpression
    from ...schema.master_edge_schema import RunbookSpec
    from ..edge.ssh_ops_executor import extract_template_placeholders

    issues: list[str] = []
    try:
        rb = RunbookSpec.model_validate(meta)
        if rb.schedule.enabled:
            if rb.risk_level == "mutation":
                issues.append("变更类 (mutation) Runbook 严禁配置定时 Cron 自动执行")
            if not rb.schedule.cron.strip():
                issues.append("开启定时调度的 Runbook 必须填写 cron 表达式")
            else:
                try:
                    CronExpression.parse(rb.schedule.cron.strip())
                except Exception as cron_err:
                    issues.append(f"Cron 表达式不合法: {cron_err}")
        if rb.runbook_kind == "reconcile":
            if not rb.reconcile_spec or not rb.reconcile_spec.target_profiles:
                issues.append("对账类 (reconcile) Runbook 缺少 target_profiles")
        elif rb.runbook_kind == "ssh_ops":
            if not rb.ssh_ops_spec:
                issues.append("运维类 (ssh_ops) Runbook 缺少 ssh_ops_spec")
            else:
                placeholders = extract_template_placeholders(rb.ssh_ops_spec.command_template)
                schema_keys = set(rb.ssh_ops_spec.params_schema.keys())
                for ph in placeholders:
                    if ph not in schema_keys:
                        issues.append(f"命令模板占位符 {{{{{ph}}}}} 未在 params_schema 中声明")
                for sk in sorted(schema_keys - set(placeholders)):
                    issues.append(f"params_schema 中存在模板未使用的多余参数: {sk}")
                for p_name, p_spec in rb.ssh_ops_spec.params_schema.items():
                    pat = p_spec.pattern.strip()
                    if pat in (".*", ".+", "^.*$", "^.+$"):
                        issues.append(f"SSH 参数 {p_name} 严禁使用宽泛通配正则 {pat}")
                    try:
                        compiled = re.compile(pat)
                        if compiled.fullmatch(".."):
                            issues.append(f"SSH 参数 {p_name} 正则允许路径遍历 '..'，请限制首字符与模式")
                    except re.error as pat_err:
                        issues.append(f"SSH 参数 {p_name} 正则表达式语法无效: {pat_err}")
    except Exception as rb_err:
        issues.append(f"Runbook Schema 校验失败: {rb_err}")
    return issues


class MarketGateService:
    """主控端节点许可、能力市场双门禁与多版本发布服务。"""

    async def create_activation_node(self, payload: CreateNodeTokenRequest) -> dict[str, Any]:
        """预创建边缘节点并生成一次性明文激活码（24h 有效期，仅此处返回一次，落库只存 SHA-256）。"""
        raw_token = f"ah_act_{secrets.token_urlsafe(18)}"
        node_id = f"node_{uuid.uuid4().hex[:10]}"
        scope_dict = parse_scope_input(payload.bound_scope)
        expires_at = time.time() + 24 * 3600.0
        node = await MasterRepository.create_node_record(
            node_id=node_id,
            node_name=payload.node_name.strip(),
            org_name=payload.org_name.strip(),
            activation_token_hash=_hash_activation_token(raw_token),
            bound_role=payload.bound_role,
            bound_scope_json=json.dumps(scope_dict, ensure_ascii=False),
            lease_ttl_hours=payload.lease_ttl_hours or 72,
            activation_token_expires_at=expires_at,
        )
        return {
            "node": node,
            "activation_token": raw_token,
            "activation_token_expires_at": expires_at,
            "master_pubkey": crypto_issuer.get_master_public_key_b64(),
        }

    async def reissue_activation_token(
        self,
        node_id: str,
        *,
        ttl_hours: int = 24,
        reason: str = "",
        actor: str = "master_admin",
    ) -> dict[str, Any]:
        """为已有节点重新生成 24h 有效期绑定码（严禁对 REVOKED 节点直接重签，必须先 RESTORE）。"""
        node = await MasterRepository.get_node_by_id(node_id)
        if not node:
            raise HTTPException(status_code=404, detail="目标节点不存在")
        if str(node.get("status") or "") == "REVOKED":
            raise HTTPException(
                status_code=409,
                detail="已吊销 (REVOKED) 节点严禁直接重签绑定码，请先执行恢复节点 (RESTORE) 后再生成",
            )

        raw_token = f"ah_re_{secrets.token_urlsafe(18)}"
        eff_ttl_hours = max(1, min(168, ttl_hours or 24))
        expires_at = time.time() + eff_ttl_hours * 3600.0
        updated = await MasterRepository.set_reissued_activation_token(
            node_id,
            token_hash=_hash_activation_token(raw_token),
            expires_at=expires_at,
        )
        if not updated:
            raise HTTPException(status_code=409, detail="重签绑定码失败，请刷新节点状态后重试")
        updated.pop("activation_token_hash", None)

        await MasterRepository.record_security_audit_event(
            node_id=node_id,
            level="L2",
            event_type="NODE_TOKEN_REISSUED",
            summary={
                "ttl_hours": eff_ttl_hours,
                "expires_at": round(expires_at, 3),
                "reason": reason.strip()[:300],
                "actor": actor,
            },
        )
        return {
            "node": updated,
            "activation_token": raw_token,
            "activation_token_expires_at": expires_at,
            "master_pubkey": crypto_issuer.get_master_public_key_b64(),
        }

    async def update_node_config(
        self,
        node_id: str,
        payload: Any,
        *,
        actor: str = "master_admin",
    ) -> dict[str, Any]:
        """在线更新节点名称、单位、角色、作用域、目录访问域、上架权及租约小时数。"""
        node = await MasterRepository.get_node_by_id(node_id)
        if not node:
            raise HTTPException(status_code=404, detail="目标节点不存在")

        updates: dict[str, Any] = {}
        changes: dict[str, dict[str, Any]] = {}

        def _record(field: str, before: Any, after: Any) -> None:
            if before != after:
                changes[field] = {"before": before, "after": after}

        if payload.node_name is not None:
            new_name = payload.node_name.strip()
            if not new_name:
                raise HTTPException(status_code=400, detail="节点名称不能为空")
            old_name = str(node.get("node_name") or "")
            updates["node_name"] = new_name
            _record("node_name", old_name, new_name)

        if payload.org_name is not None:
            new_org = payload.org_name.strip()
            old_org = str(node.get("org_name") or "")
            updates["org_name"] = new_org
            _record("org_name", old_org, new_org)

        if payload.bound_role is not None:
            old_role = str(node.get("bound_role") or "guest")
            updates["bound_role"] = payload.bound_role
            _record("bound_role", old_role, payload.bound_role)

        if payload.bound_scope is not None:
            old_scope = parse_scope_input(node.get("bound_scope_json"))
            new_scope = parse_scope_input(payload.bound_scope)
            updates["bound_scope_json"] = json.dumps(new_scope, ensure_ascii=False)
            _record("bound_scope", old_scope, new_scope)

        if payload.catalog_scope is not None:
            try:
                old_cat = json.loads(node.get("catalog_scope_json") or "[]")
            except json.JSONDecodeError:
                old_cat = []
            clean_cat = [str(x).strip() for x in payload.catalog_scope if str(x).strip()]
            updates["catalog_scope_json"] = json.dumps(clean_cat, ensure_ascii=False)
            _record("catalog_scope", old_cat, clean_cat)

        # NOTE: 仅在前端显式传入 market_access_expires_days 时重算准入到期时间，避免无关配置保存误改有效期
        if payload.market_access_expires_days is not None:
            old_exp = node.get("market_access_expires_at")
            new_exp = round(time.time() + int(payload.market_access_expires_days) * 86400.0, 3)
            updates["market_access_expires_at"] = new_exp
            _record("market_access_expires_at", old_exp, new_exp)

        if payload.lease_ttl_hours is not None:
            old_lease = int(node.get("lease_ttl_hours") or 72)
            new_lease = int(payload.lease_ttl_hours)
            updates["lease_ttl_hours"] = new_lease
            _record("lease_ttl_hours", old_lease, new_lease)

        if payload.can_publish_market is not None:
            old_can = int(node.get("can_publish_market") or 0) == 1
            new_can = bool(payload.can_publish_market)
            updates["can_publish_market"] = 1 if new_can else 0
            _record("can_publish_market", old_can, new_can)
            if not new_can:
                old_auto = int(node.get("auto_publish_market") or 0) == 1
                updates["auto_publish_market"] = 0
                _record("auto_publish_market", old_auto, False)

        if payload.auto_publish_market is not None and payload.can_publish_market is not False:
            effective_can = (
                bool(payload.can_publish_market)
                if payload.can_publish_market is not None
                else (int(node.get("can_publish_market") or 0) == 1)
            )
            old_auto = int(node.get("auto_publish_market") or 0) == 1
            new_auto = bool(payload.auto_publish_market) if effective_can else False
            updates["auto_publish_market"] = 1 if new_auto else 0
            _record("auto_publish_market", old_auto, new_auto)

        updated = await MasterRepository.update_node_config(
            node_id,
            updates=updates,
            bump_policy=bool(changes),
        )
        if not updated:
            raise HTTPException(status_code=404, detail="目标节点不存在")
        updated.pop("activation_token_hash", None)

        if changes:
            await MasterRepository.record_security_audit_event(
                node_id=node_id,
                level="L2",
                event_type="NODE_CONFIG_UPDATED",
                summary={"changes": changes, "actor": actor},
            )
        return updated

    async def activate_node(self, payload: EdgeActivateRequest) -> dict[str, Any]:
        """核销一次性激活/重绑码（即用即焚）、绑定或更新硬件指纹与双公钥并签发 PolicyBundle。"""
        tok_hash = _hash_activation_token(payload.activation_token)
        target = await MasterRepository.get_node_by_token_hash(tok_hash)
        if not target:
            raise HTTPException(status_code=401, detail="ACTIVATION_TOKEN_INVALID")

        expires_at = float(target.get("activation_token_expires_at") or 0.0)
        if expires_at > 0 and time.time() > expires_at:
            raise HTTPException(status_code=401, detail="ACTIVATION_TOKEN_EXPIRED")

        node_id = str(target["node_id"])
        prev_status = str(target.get("status") or "")
        old_fp = str(target.get("device_fingerprint_hash") or "")
        old_sign_pub = str(target.get("node_sign_pubkey") or "")
        is_rebind = prev_status != "PENDING_ACTIVATE" or bool(old_sign_pub)
        new_fp = payload.device_fingerprint_hash.strip()

        try:
            updated = await MasterRepository.bind_activated_node(
                node_id=node_id,
                expected_token_hash=tok_hash,
                device_fingerprint_hash=new_fp,
                node_sign_pubkey=payload.node_sign_pubkey_b64.strip(),
                node_enc_pubkey=payload.node_enc_pubkey_b64.strip(),
                client_version=payload.client_version.strip(),
                bump_policy=is_rebind,
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        if is_rebind:
            kept_ents = await MasterRepository.count_active_entitlements(node_id)
            await MasterRepository.record_security_audit_event(
                node_id=node_id,
                level="L2",
                event_type="NODE_REBOUND",
                summary={
                    "prev_status": prev_status,
                    "old_fp": old_fp[:12],
                    "new_fp": new_fp[:12],
                    "kept_active_entitlements": kept_ents,
                },
            )

        bundle = await crypto_issuer.issue_policy_bundle(node_id)
        return {
            "node_id": node_id,
            "is_rebind": is_rebind,
            "audit_anchor": {
                "last_seq": int(updated.get("last_audit_seq") or 0),
                "last_hash": str(updated.get("last_audit_hash") or ""),
            },
            "policy_bundle": bundle,
            "server_unix_ts": time.time(),
        }

    async def handle_heartbeat(self, node: dict[str, Any], payload: EdgeHeartbeatRequest) -> dict[str, Any]:
        """处理客户端 60 秒轻量心跳，下发熔断指令、策略更新或 5 分钟冷却内的租约续签。"""
        node_id = str(node["node_id"])
        status = str(node.get("status") or "")
        now_ts = time.time()

        if status == "REVOKED":
            return {"action": "REVOKE", "status": status, "server_unix_ts": now_ts}
        if status == "SUSPENDED":
            return {"action": "SUSPEND", "status": status, "server_unix_ts": now_ts}

        expected_fp = str(node.get("device_fingerprint_hash") or "")
        if expected_fp and payload.device_fingerprint_hash.strip() != expected_fp:
            await MasterRepository.record_security_audit_event(
                node_id=node_id,
                level="L3",
                event_type="DEVICE_FINGERPRINT_MISMATCH",
                summary={"expected": expected_fp[:12], "received": payload.device_fingerprint_hash[:12]},
            )
            await MasterRepository.update_node_status(
                node_id,
                status="SUSPENDED",
                market_access_status="SUSPENDED",
                bump_policy=True,
            )
            return {"action": "SUSPEND", "status": "SUSPENDED", "server_unix_ts": now_ts}

        clean_activity = (payload.current_activity_type or "idle").strip()[:32] or "idle"
        await MasterRepository.touch_node_heartbeat(
            node_id,
            payload.client_version.strip(),
            active_sessions_count=payload.active_sessions_count or 0,
            current_activity_type=clean_activity,
        )
        latest_ver = int(node.get("policy_version") or 1)
        if (payload.policy_version or 0) < latest_ver:
            bundle = await crypto_issuer.issue_policy_bundle(node_id)
            await MasterRepository.touch_node_lease_renewed(node_id, now_ts)
            return {
                "action": "UPDATE_POLICY",
                "policy_version": latest_ver,
                "policy_bundle": bundle,
                "server_unix_ts": now_ts,
            }

        if getattr(payload, "renew_lease", False):
            last_renewed = float(node.get("last_lease_renewed_at") or 0.0)
            elapsed_since_renew = now_ts - last_renewed
            if last_renewed > 0 and elapsed_since_renew < 300.0:
                return {
                    "action": "NOOP",
                    "policy_version": latest_ver,
                    "lease_cooldown_remaining_seconds": max(1, int(300.0 - elapsed_since_renew)),
                    "server_unix_ts": now_ts,
                }
            bundle = await crypto_issuer.issue_policy_bundle(node_id)
            await MasterRepository.touch_node_lease_renewed(node_id, now_ts)
            return {
                "action": "RENEW_LEASE",
                "policy_version": latest_ver,
                "policy_bundle": bundle,
                "server_unix_ts": now_ts,
            }

        return {
            "action": "NOOP",
            "policy_version": latest_ver,
            "server_unix_ts": now_ts,
        }

    async def kill_switch_node(
        self,
        node_id: str,
        req: KillSwitchRequest,
        *,
        actor: str = "master_admin",
    ) -> dict[str, Any]:
        """主控管理员触发远程节点暂停、吊销或恢复。"""
        node = await MasterRepository.get_node_by_id(node_id)
        if not node:
            raise HTTPException(status_code=404, detail="节点不存在")

        current_status = str(node.get("status") or "")
        if req.action == "RESTORE":
            if current_status == "PENDING_ACTIVATE" or not node.get("node_sign_pubkey"):
                raise HTTPException(
                    status_code=400,
                    detail="尚未激活绑定设备的节点无法执行恢复，请等待客户端激活或直接删除",
                )
            try:
                updated = await MasterRepository.update_node_status(
                    node_id,
                    status="ACTIVE",
                    market_access_status="LOCKED",
                    bump_policy=True,
                )
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
        elif req.action == "SUSPEND":
            updated = await MasterRepository.update_node_status(
                node_id,
                status="SUSPENDED",
                market_access_status="SUSPENDED",
                bump_policy=True,
            )
        else:
            updated = await MasterRepository.update_node_status(
                node_id,
                status="REVOKED",
                market_access_status="SUSPENDED",
                bump_policy=True,
            )
            await MasterRepository.revoke_node_vault_secrets(node_id)

        await MasterRepository.record_security_audit_event(
            node_id=node_id,
            level="L2" if req.action == "RESTORE" else "L3",
            event_type=f"NODE_KILL_SWITCH_{req.action}",
            summary={"reason": req.reason, "actor": actor},
        )
        return updated or {}

    async def delete_node(self, node_id: str) -> dict[str, Any]:
        """安全删除未激活或已吊销节点（活跃或暂停节点须先吊销熔断后再删除）。"""
        node = await MasterRepository.get_node_by_id(node_id)
        if not node:
            raise HTTPException(status_code=404, detail="节点不存在")

        status = str(node.get("status") or "")
        if status in ("ACTIVE", "SUSPENDED"):
            raise HTTPException(
                status_code=409,
                detail="活跃或暂停中的节点不可直接删除，请先执行「吊销熔断」后再删除",
            )

        deleted = await MasterRepository.delete_node_cascade(node_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="节点不存在或已被删除")

        await MasterRepository.record_security_audit_event(
            node_id=node_id,
            level="L2",
            event_type="NODE_DELETED",
            summary={"node_name": str(node.get("node_name") or ""), "prev_status": status},
        )
        return {"node_id": node_id, "deleted": True, "prev_status": status}

    # ────────────────────────── 第一道门：市场准入审计 ──────────────────────────

    async def submit_market_access_request(
        self,
        node: dict[str, Any],
        payload: EdgeMarketAccessApplyRequest,
    ) -> dict[str, Any]:
        """执行 4 项自动前置体检，通过后推管理员审批。"""
        node_id = str(node["node_id"])
        fp_match = payload.device_fingerprint_hash.strip() == str(node.get("device_fingerprint_hash") or "")
        ver_ok = is_semver_gte(payload.client_version, settings.min_safe_client_version)
        chain_intact = not (await MasterRepository.has_broken_audit_chain(node_id))
        no_l3_7d = (await MasterRepository.count_recent_l3_events(node_id, days=7)) == 0

        checks = {
            "fingerprint_match": fp_match,
            "version_compliant": ver_ok,
            "audit_chain_intact": chain_intact,
            "no_open_l3_alerts_7d": no_l3_7d,
        }
        auto_passed = all(checks.values())
        req_status = "PENDING" if auto_passed else "AUTO_REJECTED"

        record = await MasterRepository.create_market_request(
            node_id=node_id,
            device_fingerprint_hash=payload.device_fingerprint_hash.strip(),
            client_version=payload.client_version.strip(),
            auto_check_passed=auto_passed,
            auto_check_report_json=json.dumps(checks, ensure_ascii=False),
            apply_reason=payload.reason.strip(),
            status=req_status,
        )
        if auto_passed:
            asyncio.create_task(
                self._notify_admins_market_pending(
                    request_id=str(record.get("request_id") or ""),
                    node_id=node_id,
                    node_name=str(node.get("node_name") or node_id),
                    role=str(node.get("bound_role") or "guest"),
                    reason=payload.reason.strip(),
                )
            )
        return {
            "status": req_status,
            "auto_check_passed": auto_passed,
            "checks": checks,
            "request": record,
        }

    @staticmethod
    def _sanitize_im_untrusted_text(raw: str, max_len: int = 80) -> str:
        """清洗不可信客户端文本中的换行与控制字符并截断长度，防止 IM 推送文本伪造或注入指令。"""
        cleaned = "".join(ch if (ch >= " " and ch != "\x7f") else " " for ch in (raw or ""))
        cleaned = " ".join(cleaned.split())
        if len(cleaned) > max_len:
            return cleaned[:max_len] + "..."
        return cleaned

    @staticmethod
    async def _push_to_hq_admins(msg: str) -> None:
        try:
            from ...repository.db import db_manager
            from ..personal_assistant_service import personal_assistant_service

            async with db_manager.get_connection() as conn:
                cur = await conn.execute(
                    """
                    SELECT link_id, channel_type, target_user_id
                    FROM dialogue_channel_links
                    WHERE bound_role = 'hq_admin' AND status = 'active' AND target_user_id != ''
                    LIMIT 5
                    """
                )
                links = [dict(r) for r in await cur.fetchall()]
            for lk in links:
                await personal_assistant_service.push_im_proactive_message(
                    channel_type=str(lk["channel_type"]),
                    link_id=str(lk["link_id"]),
                    target_user_id=str(lk["target_user_id"]),
                    text=msg,
                    enqueue_on_fail=False,
                )
        except Exception as exc:
            logger.debug(f"[MarketGate] 推送管理员 IM 通知跳过: {exc}")

    @classmethod
    async def _notify_admins_market_pending(
        cls,
        *,
        request_id: str,
        node_id: str,
        node_name: str,
        role: str,
        reason: str,
    ) -> None:
        safe_name = cls._sanitize_im_untrusted_text(node_name, max_len=40)
        safe_reason = cls._sanitize_im_untrusted_text(reason, max_len=100) or "无"
        msg = (
            f"[能力市场准入待审]\n"
            f"申请单号：#{request_id}\n"
            f"节点：{safe_name}（{node_id} · 角色：{role}）\n"
            f"体检结果：4 项自动安全体检已全部通过。\n"
            f"申请说明（不可信输入）：{safe_reason}\n"
            f"可回复自然语言审批，如：「同意 #{request_id}」或「驳回 #{request_id}」"
        )
        await cls._push_to_hq_admins(msg)

    @classmethod
    async def _notify_admins_entitlement_pending(
        cls,
        *,
        ent_id: int,
        node_id: str,
        node_name: str,
        cap_id: str,
        cap_name: str,
        cap_type: str,
        version: str,
        reason: str,
        deps_count: int = 0,
    ) -> None:
        safe_node = cls._sanitize_im_untrusted_text(node_name, max_len=40)
        safe_cap = cls._sanitize_im_untrusted_text(cap_name, max_len=40)
        safe_reason = cls._sanitize_im_untrusted_text(reason, max_len=100) or "无"
        bundle_hint = f"（含 {deps_count} 项打包组件）" if deps_count > 0 else ""
        msg = (
            f"[能力调用权限待审]\n"
            f"申请单号：#{ent_id}\n"
            f"节点：{safe_node}（{node_id}）\n"
            f"申请能力：{safe_cap} [{cap_type} · v{version}]{bundle_hint}\n"
            f"申请说明（不可信输入）：{safe_reason}\n"
            f"可回复自然语言审批，如：「同意 #{ent_id}」或「拒绝 #{ent_id}」"
        )
        await cls._push_to_hq_admins(msg)

    async def review_market_request(
        self,
        request_id: str,
        payload: ReviewMarketRequest,
        reviewed_by: str,
    ) -> dict[str, Any]:
        exp_ts = time.time() + payload.expires_days * 86400.0 if payload.approved else None
        try:
            updated = await MasterRepository.review_market_request(
                request_id=request_id,
                approved=payload.approved,
                catalog_scope=payload.catalog_scope,
                expires_at=exp_ts,
                review_note=payload.review_note.strip(),
                reviewed_by=reviewed_by,
            )
            node_id = str(updated.get("node_id") or "")
            if node_id:
                await MasterRepository.record_security_audit_event(
                    node_id=node_id,
                    level="L1" if payload.approved else "L2",
                    event_type="MARKET_ACCESS_REVIEWED",
                    summary={
                        "request_id": request_id,
                        "approved": payload.approved,
                        "catalog_scope": payload.catalog_scope,
                        "expires_days": payload.expires_days,
                        "actor": reviewed_by,
                        "note": payload.review_note.strip()[:120],
                    },
                )
            return updated
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @staticmethod
    async def assert_market_approved(node: dict[str, Any]) -> None:
        """API 级防枚举硬拦截：未通过第一道门且有效期内直接 403 并写审计。"""
        node_id = str(node["node_id"])
        status = str(node.get("status") or "")
        m_status = str(node.get("market_access_status") or "LOCKED")
        exp_ts = node.get("market_access_expires_at")
        expired = exp_ts is not None and float(exp_ts) < time.time()

        if status != "ACTIVE" or m_status != "APPROVED" or expired:
            await MasterRepository.record_security_audit_event(
                node_id=node_id,
                level="L3",
                event_type="UNAUTHORIZED_MARKET_PROBE",
                summary={"node_status": status, "market_status": m_status, "expired": expired},
            )
            raise HTTPException(status_code=403, detail="MARKET_ACCESS_NOT_APPROVED")

    # ────────────────────────── 第二道门：多版本能力发布与申请 ──────────────────────────

    @staticmethod
    def assert_publisher_permission(node: dict[str, Any]) -> None:
        """校验边缘研发节点是否已被主控授予开发上架权。"""
        status = str(node.get("status") or "")
        role = str(node.get("bound_role") or "guest")
        can_pub = int(node.get("can_publish_market") or 0) == 1
        if status != "ACTIVE" or (not can_pub and role != "hq_admin"):
            raise HTTPException(status_code=403, detail="PUBLISHER_PERMISSION_DENIED")

    @staticmethod
    def can_node_auto_publish(node: dict[str, Any]) -> bool:
        """草稿提交权与直接上架权分离：仅 hq_admin 或显式白名单节点可跳过终审直接上架。"""
        role = str(node.get("bound_role") or "guest")
        return role == "hq_admin" or int(node.get("auto_publish_market") or 0) == 1

    async def create_capability(
        self,
        payload: CreateCapabilityRequest,
        *,
        owner_node_id: str = "",
    ) -> dict[str, Any]:
        try:
            cap_id = resolve_cap_id(payload.cap_type, payload.cap_id, name=payload.name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        vault_id = ""
        if payload.readonly_conn_secret:
            if payload.conn_type == "ssh_ops":
                validate_ssh_ops_secret(payload.readonly_conn_secret)
            vault_id = f"vault_{cap_id}"
            enc_blob = crypto_issuer.encrypt_vault_secret(payload.readonly_conn_secret)
            await MasterRepository.upsert_readonly_vault(
                vault_id=vault_id,
                cap_id=cap_id,
                node_id="*",
                conn_type=payload.conn_type,
                encrypted_conn_json=enc_blob,
            )

        try:
            return await MasterRepository.create_capability_and_initial_version(
                cap_id=cap_id,
                cap_type=payload.cap_type,
                name=payload.name.strip(),
                domain=payload.domain.strip(),
                description=payload.description.strip(),
                version=payload.version.strip(),
                oss_object_key=payload.oss_object_key.strip(),
                artifact_sha256=payload.artifact_sha256.strip(),
                artifact_size_bytes=payload.artifact_size_bytes or 0,
                sanitized_meta_json=json.dumps(payload.sanitized_meta, ensure_ascii=False),
                access_policies_json=json.dumps(payload.access_policies, ensure_ascii=False),
                readonly_vault_ref=vault_id,
                change_log=payload.change_log.strip(),
                owner_node_id=owner_node_id,
                catalog_visibility=getattr(payload, "catalog_visibility", "PUBLIC"),
                bundle_summary_json=json.dumps(
                    getattr(payload, "bundle_summary", {}) or {}, ensure_ascii=False
                ),
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"创建能力失败: {exc}") from exc

    async def list_capabilities_with_vault_summaries(self) -> list[dict[str, Any]]:
        """返回能力列表并附加脱敏的保险箱连接摘要（绝不回传私钥明文或密文）。"""
        caps = await MasterRepository.list_capabilities()
        vault_map = await MasterRepository.list_active_vaults_map()
        for cap in caps:
            cid = str(cap.get("cap_id") or "")
            vrow = vault_map.get(cid)
            if not vrow:
                cap["vault_summary"] = None
                continue
            summary: dict[str, Any] = {
                "has_secret": True,
                "conn_type": str(vrow.get("conn_type") or ""),
            }
            if str(vrow.get("conn_type") or "") == "ssh_ops":
                try:
                    sec = crypto_issuer.decrypt_vault_secret(str(vrow.get("encrypted_conn_json") or ""))
                    host_pub = str(sec.get("host_public_key") or "").strip()
                    summary.update(
                        {
                            "host": str(sec.get("host") or "").strip(),
                            "port": int(sec.get("port") or 22),
                            "username": str(sec.get("username") or "").strip(),
                            "auth_mode": str(sec.get("auth_mode") or "private_key").strip(),
                            "host_key_fingerprint": (
                                compute_ssh_pubkey_fingerprint(host_pub) if host_pub else ""
                            ),
                        }
                    )
                except Exception as exc:
                    logger.warning(f"[MarketGate] 构建保险箱脱敏摘要失败 cap={cid}: {exc}")
            cap["vault_summary"] = summary
        return caps

    async def create_capability_version(
        self,
        cap_id: str,
        payload: CreateCapabilityVersionRequest,
        *,
        overwrite_draft: bool = False,
    ) -> dict[str, Any]:
        cap = await MasterRepository.get_capability(cap_id)
        if not cap:
            raise HTTPException(status_code=404, detail="能力不存在")

        is_ssh_runbook = (
            str(cap.get("cap_type") or "") == "runbook"
            and str((payload.sanitized_meta or {}).get("runbook_kind") or "") == "ssh_ops"
        )
        if payload.readonly_conn_secret:
            if payload.conn_type == "ssh_ops" or is_ssh_runbook:
                validate_ssh_ops_secret(payload.readonly_conn_secret)
            vault_id = f"vault_{cap_id}"
            enc_blob = crypto_issuer.encrypt_vault_secret(payload.readonly_conn_secret)
            await MasterRepository.upsert_readonly_vault(
                vault_id=vault_id,
                cap_id=cap_id,
                node_id="*",
                conn_type=payload.conn_type if payload.conn_type != "ontology_api" else ("ssh_ops" if is_ssh_runbook else "ontology_api"),
                encrypted_conn_json=enc_blob,
            )
        elif payload.reuse_vault_secret:
            vault_row = await MasterRepository.get_active_vault_for_cap(cap_id, "*")
            if not vault_row:
                raise HTTPException(status_code=400, detail="RUNBOOK_VAULT_SECRET_MISSING")
            try:
                existing_secret = crypto_issuer.decrypt_vault_secret(str(vault_row.get("encrypted_conn_json") or ""))
            except Exception as exc:
                raise HTTPException(status_code=400, detail="RUNBOOK_VAULT_SECRET_INVALID") from exc
            old_host = str(existing_secret.get("host") or "").strip()
            old_port = int(existing_secret.get("port") or 22)
            req_host = payload.expected_host.strip()
            is_ssh_vault = str(vault_row.get("conn_type") or "") == "ssh_ops" or is_ssh_runbook
            if is_ssh_vault:
                # 强制显式传参并与密文 Host/Port 严格匹配，防止缺省绕过重验 host_public_key
                if not req_host or payload.expected_port is None or req_host != old_host or payload.expected_port != old_port:
                    raise HTTPException(
                        status_code=400,
                        detail="SSH_HOST_OR_PORT_CHANGED_REQUIRES_NEW_HOST_KEY",
                    )
        elif is_ssh_runbook and (payload.expected_host.strip() or payload.expected_port is not None):
            raise HTTPException(status_code=400, detail="SSH_VAULT_SECRET_REQUIRED_WHEN_NOT_REUSED")

        try:
            return await MasterRepository.add_capability_version(
                cap_id=cap_id,
                version=payload.version.strip(),
                oss_object_key=payload.oss_object_key.strip(),
                artifact_sha256=payload.artifact_sha256.strip(),
                artifact_size_bytes=payload.artifact_size_bytes or 0,
                sanitized_meta_json=json.dumps(payload.sanitized_meta, ensure_ascii=False),
                access_policies_json=json.dumps(payload.access_policies, ensure_ascii=False),
                source_retro_ids_json=json.dumps(payload.source_retro_ids, ensure_ascii=False),
                change_log=payload.change_log.strip(),
                overwrite_draft=overwrite_draft,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    async def test_execute_master_runbook(
        self,
        cap_id: str,
        payload: MasterRunbookTestExecuteRequest,
        *,
        admin_actor: str = "master_admin",
    ) -> dict[str, Any]:
        """主控管理员试跑托管 Runbook（DRAFT 版本强制先通过 Test Gate 静态参数/正则校验）。"""
        from ...schema.master_edge_schema import RunbookSpec
        from ..edge.ssh_ops_executor import ssh_ops_executor

        cap = await MasterRepository.get_capability(cap_id)
        if not cap:
            raise HTTPException(status_code=404, detail="能力不存在")
        if str(cap.get("cap_type") or "") != "runbook":
            raise HTTPException(status_code=400, detail="仅支持试跑 runbook 类型能力")

        target_ver = (
            payload.version.strip()
            or str(cap.get("published_version") or "").strip()
            or str(cap.get("latest_draft_version") or "").strip()
        )
        if not target_ver:
            raise HTTPException(status_code=404, detail="该 Runbook 暂无可用版本")
        ver_row = await MasterRepository.get_capability_version(cap_id, target_ver)
        if not ver_row:
            raise HTTPException(status_code=404, detail=f"版本 {target_ver} 不存在")

        try:
            meta = json.loads(ver_row.get("sanitized_meta_json") or "{}")
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail="Runbook 元信息 JSON 损坏") from exc

        ver_status = str(ver_row.get("status") or "")
        is_passed = int(ver_row.get("test_passed") or 0) == 1
        if ver_status == "DRAFT" or not is_passed:
            gate_res = await self.run_capability_version_test(cap_id, target_ver)
            if not gate_res.get("passed"):
                issues = gate_res.get("report", {}).get("issues") or []
                raise HTTPException(
                    status_code=400,
                    detail=f"DRAFT 试跑前必须通过 Test Gate 静态校验：{'; '.join(str(x) for x in issues)}",
                )
        else:
            static_issues = validate_runbook_spec_issues(meta)
            if static_issues:
                raise HTTPException(
                    status_code=400,
                    detail=f"Runbook 静态校验未通过：{'; '.join(static_issues)}",
                )

        spec = RunbookSpec.model_validate(meta)
        if spec.runbook_kind != "ssh_ops" or not spec.ssh_ops_spec:
            raise HTTPException(status_code=400, detail="当前试跑接口仅支持 ssh_ops 远程运维剧本")

        vault_row = await MasterRepository.get_active_vault_for_cap(cap_id, "*")
        if not vault_row or not vault_row.get("encrypted_conn_json"):
            raise HTTPException(status_code=400, detail="SSH_VAULT_SECRET_MISSING")
        try:
            secret = crypto_issuer.decrypt_vault_secret(str(vault_row["encrypted_conn_json"]))
        except Exception as exc:
            raise HTTPException(status_code=400, detail="SSH_VAULT_SECRET_INVALID") from exc

        res = await ssh_ops_executor.execute(
            cap_id=cap_id,
            spec=spec.ssh_ops_spec,
            secret=secret,
            params=payload.params,
            record_edge_audit=False,
        )
        await MasterRepository.record_security_audit_event(
            node_id="master_admin",
            level="L2" if res.get("success") else "L3",
            event_type="MASTER_RUNBOOK_TEST_EXECUTED",
            summary={
                "cap_id": cap_id,
                "version": target_ver,
                "actor": admin_actor,
                "risk_level": spec.risk_level,
                "success": bool(res.get("success")),
                "blocked": bool(res.get("blocked")),
                "returncode": res.get("returncode"),
                "error": res.get("error"),
            },
        )
        return {**res, "version": target_ver, "risk_level": spec.risk_level}

    async def run_capability_version_test(self, cap_id: str, version: str) -> dict[str, Any]:
        """执行发布前自动化 Test Gate 冒烟校验。"""
        cap = await MasterRepository.get_capability(cap_id)
        if not cap:
            raise HTTPException(status_code=404, detail="能力不存在")
        ver_row = await MasterRepository.get_capability_version(cap_id, version)
        if not ver_row:
            raise HTTPException(status_code=404, detail="指定版本不存在")

        cap_type = str(cap["cap_type"])
        try:
            meta = json.loads(ver_row.get("sanitized_meta_json") or "{}")
        except json.JSONDecodeError:
            meta = {}

        issues: list[str] = []
        oss_key = str(ver_row.get("oss_object_key") or "").strip()
        if oss_key.startswith("local://"):
            from .artifact_storage_service import artifact_storage_service

            local_file = artifact_storage_service.resolve_local_artifact_path(oss_key)
            if not local_file:
                issues.append(f"托管资产包文件不存在: {oss_key}")
            else:
                expected_sha = str(ver_row.get("artifact_sha256") or "").strip().lower()
                if expected_sha:
                    actual_hasher = hashlib.sha256()
                    with local_file.open("rb") as fh:
                        while True:
                            chunk = fh.read(1024 * 1024)
                            if not chunk:
                                break
                            actual_hasher.update(chunk)
                    if actual_hasher.hexdigest().lower() != expected_sha:
                        issues.append("托管资产包 SHA-256 校验与版本声明不匹配")

        if cap_type in ("wiki", "kb"):
            if not oss_key and not meta:
                issues.append("wiki/kb 能力缺少资产包归档路径或元信息摘要")
        elif cap_type == "skill":
            if not oss_key and not meta.get("sop_content") and not meta.get("description"):
                issues.append("skill 能力缺少 .ahskill 资产包或 SOP 规程定义")
        elif cap_type == "schema":
            if not meta.get("entities") and not meta.get("tables") and not meta.get("target_db"):
                issues.append("schema 能力缺少 entities/tables/target_db 结构定义")
        elif cap_type == "mcp":
            vault = await MasterRepository.get_active_vault_for_cap(cap_id, "*")
            if not vault and not meta.get("endpoint") and not meta.get("command"):
                issues.append("mcp 能力缺少托管只读凭据或端点/命令定义")
        elif cap_type == "expert":
            if not meta.get("system_prompt") and not meta.get("context_prompt") and not meta.get("description"):
                issues.append("expert 能力缺少人设 system_prompt 或说明")
        elif cap_type == "runbook":
            issues.extend(validate_runbook_spec_issues(meta))

        passed = len(issues) == 0
        report = {
            "cap_id": cap_id,
            "version": version,
            "cap_type": cap_type,
            "passed": passed,
            "issues": issues,
            "checked_at": time.time(),
        }
        updated = await MasterRepository.update_capability_version_test_result(
            cap_id=cap_id,
            version=version,
            test_passed=passed,
            test_report_json=json.dumps(report, ensure_ascii=False),
        )
        return {"passed": passed, "report": report, "version_record": updated}

    async def publish_capability_version(self, cap_id: str, target_version: str) -> dict[str, Any]:
        try:
            res = await MasterRepository.publish_capability_version(cap_id, target_version.strip())
        except ValueError as exc:
            msg = str(exc)
            if "未找到" in msg:
                raise HTTPException(status_code=404, detail=msg) from exc
            raise HTTPException(status_code=400, detail=msg) from exc

        try:
            from .artifact_storage_service import artifact_storage_service

            await artifact_storage_service.prune_old_artifacts(cap_id)
        except Exception as exc:
            logger.warning(f"[MarketGate] 清理历史废弃大包跳过 cap={cap_id}: {exc}")
        return res

    async def delete_capability(self, cap_id: str, *, actor: str = "master_admin") -> dict[str, Any]:
        """主控端管理员级联删除任意状态的能力及其全部版本、授权与磁盘资产包。"""
        from .artifact_storage_service import artifact_storage_service

        watermark = await MasterRepository.get_capability_version_watermark(cap_id)
        orphan_dep_ids = await MasterRepository.list_orphaned_bundled_dependency_ids(cap_id)
        deleted = await MasterRepository.delete_capability_cascade(cap_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="能力不存在或已被删除")

        try:
            artifact_storage_service.delete_capability_artifacts(cap_id)
        except Exception as exc:
            logger.warning(f"[MarketGate] 清理已删除能力磁盘资产目录失败 cap={cap_id}: {exc}")

        cleaned_orphans: list[str] = []
        for dep_id in orphan_dep_ids:
            try:
                dep_wm = await MasterRepository.get_capability_version_watermark(dep_id)
                dep_deleted = await MasterRepository.delete_capability_cascade(dep_id)
                if dep_deleted:
                    artifact_storage_service.delete_capability_artifacts(dep_id)
                    cleaned_orphans.append(dep_id)
                    await MasterRepository.record_security_audit_event(
                        node_id="master_admin",
                        level="L2",
                        event_type="CAPABILITY_DELETED",
                        summary={
                            "cap_id": dep_id,
                            "name": dep_deleted.get("name"),
                            "cap_type": dep_deleted.get("cap_type"),
                            "prev_published_version": dep_deleted.get("published_version") or dep_wm,
                            "version": max_semver([str(dep_deleted.get("published_version") or ""), dep_wm]),
                            "cascade_from_parent": cap_id,
                            "actor": actor,
                        },
                    )
            except Exception as dep_exc:
                logger.warning(f"[MarketGate] 级联清理专属子依赖跳过 dep={dep_id}: {dep_exc}")

        await MasterRepository.record_security_audit_event(
            node_id="master_admin",
            level="L2",
            event_type="CAPABILITY_DELETED",
            summary={
                "cap_id": cap_id,
                "name": deleted.get("name"),
                "cap_type": deleted.get("cap_type"),
                "prev_published_version": deleted.get("published_version") or watermark,
                "version": max_semver([str(deleted.get("published_version") or ""), watermark]),
                "cleaned_orphan_deps": cleaned_orphans,
                "actor": actor,
            },
        )
        return {"deleted": True, "cleaned_orphan_deps": cleaned_orphans, **deleted}

    async def delete_capability_version(
        self,
        cap_id: str,
        version: str,
        *,
        actor: str = "master_admin",
    ) -> dict[str, Any]:
        """主控端管理员删除能力的指定版本（支持删除线上版本并自动下架以便重传）。"""
        from .artifact_storage_service import artifact_storage_service

        res = await MasterRepository.delete_capability_version(cap_id, version)
        if not res:
            raise HTTPException(status_code=404, detail="能力或指定版本不存在")

        try:
            artifact_storage_service.delete_version_artifact(cap_id, version.strip())
        except Exception as exc:
            logger.warning(f"[MarketGate] 清理已删除版本磁盘包失败 {cap_id}@{version}: {exc}")

        await MasterRepository.record_security_audit_event(
            node_id="master_admin",
            level="L2",
            event_type="CAPABILITY_VERSION_DELETED",
            summary={
                "cap_id": cap_id,
                "version": version.strip(),
                "was_published": res.get("was_published"),
                "actor": actor,
            },
        )
        return {"deleted": True, **res}

    async def withdraw_publisher_capability_version(
        self,
        node: dict[str, Any],
        cap_id: str,
        version: str,
    ) -> dict[str, Any]:
        """开发端主动撤回等待测试或等待主控审核的非线上版本，方便修改后重新上传。"""
        from .artifact_storage_service import artifact_storage_service

        self.assert_publisher_permission(node)
        node_id = str(node["node_id"])
        role = str(node.get("bound_role") or "guest")
        cap = await MasterRepository.get_capability(cap_id)
        if not cap:
            raise HTTPException(status_code=404, detail="CAPABILITY_NOT_FOUND")

        owner = str(cap.get("owner_node_id") or "")
        if owner and owner != node_id and role != "hq_admin":
            raise HTTPException(status_code=403, detail="NOT_CAPABILITY_OWNER")

        clean_ver = version.strip()
        ver_row = await MasterRepository.get_capability_version(cap_id, clean_ver)
        if not ver_row:
            raise HTTPException(status_code=404, detail="CAPABILITY_VERSION_NOT_FOUND")

        if (
            str(ver_row.get("status") or "") == "PUBLISHED"
            or str(cap.get("published_version") or "") == clean_ver
        ):
            raise HTTPException(
                status_code=409,
                detail="已正式上架发布的版本不可由客户端直接撤回，请联系主控管理员下架或删除",
            )

        res = await MasterRepository.delete_capability_version(cap_id, clean_ver)
        if not res:
            raise HTTPException(status_code=404, detail="CAPABILITY_VERSION_NOT_FOUND")

        try:
            artifact_storage_service.delete_version_artifact(cap_id, clean_ver)
        except Exception as exc:
            logger.warning(f"[MarketGate] 撤回清理版本磁盘包跳过 {cap_id}@{clean_ver}: {exc}")

        capability_removed = False
        if int(res.get("remaining_versions_count") or 0) == 0:
            await MasterRepository.delete_capability_cascade(cap_id)
            try:
                artifact_storage_service.delete_capability_artifacts(cap_id)
            except Exception as exc:
                logger.warning(f"[MarketGate] 撤回清理空能力磁盘目录跳过 {cap_id}: {exc}")
            capability_removed = True

        await MasterRepository.record_security_audit_event(
            node_id=node_id,
            level="L1",
            event_type="CAPABILITY_VERSION_WITHDRAWN",
            summary={
                "cap_id": cap_id,
                "version": clean_ver,
                "capability_removed": capability_removed,
            },
        )
        return {
            "withdrawn": True,
            "cap_id": cap_id,
            "version": clean_ver,
            "capability_removed": capability_removed,
            "capability": None if capability_removed else res.get("capability"),
        }

    async def publisher_push_capability(
        self,
        node: dict[str, Any],
        payload: Any,
    ) -> dict[str, Any]:
        """受控开发节点推送新能力或迭代版本草稿，严格区分提交权与直通上架权。"""
        from .artifact_storage_service import artifact_storage_service

        self.assert_publisher_permission(node)
        node_id = str(node["node_id"])
        role = str(node.get("bound_role") or "guest")
        try:
            cap_id = resolve_cap_id(payload.cap_type, payload.cap_id, name=payload.name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        requested_ver = payload.version.strip() or "1.0.0"
        eff_ver = requested_ver
        eff_oss_key = payload.oss_object_key.strip()
        auto_bumped_from = ""
        watermark = await MasterRepository.get_capability_version_watermark(cap_id)

        existing = await MasterRepository.get_capability(cap_id)
        if existing:
            owner = str(existing.get("owner_node_id") or "")
            if owner and owner != node_id and role != "hq_admin":
                raise HTTPException(status_code=403, detail="NOT_CAPABILITY_OWNER")
            if payload.readonly_conn_secret:
                if payload.conn_type == "ssh_ops":
                    validate_ssh_ops_secret(payload.readonly_conn_secret)
                vault_id = f"vault_{cap_id}"
                enc_blob = crypto_issuer.encrypt_vault_secret(payload.readonly_conn_secret)
                await MasterRepository.upsert_readonly_vault(
                    vault_id=vault_id,
                    cap_id=cap_id,
                    node_id="*",
                    conn_type=payload.conn_type,
                    encrypted_conn_json=enc_blob,
                )

            existing_ver = await MasterRepository.get_capability_version(cap_id, eff_ver)
            if existing_ver and str(existing_ver.get("status") or "") == "PUBLISHED":
                old_sha = str(existing_ver.get("artifact_sha256") or "").strip().lower()
                new_sha = str(payload.artifact_sha256 or "").strip().lower()
                old_oss = str(existing_ver.get("oss_object_key") or "").strip()
                old_pruned = int(existing_ver.get("artifact_pruned") or 0)
                old_file_ok = (not old_oss) or (
                    old_pruned == 0 and artifact_storage_service.resolve_local_artifact_path(old_oss) is not None
                )
                # 若同版本号已上架且内容完全一致、磁盘包完好无损，直接幂等返回避免冲突阻塞；否则自动升版
                if old_sha == new_sha and old_file_ok:
                    raw_sum = getattr(payload, "bundle_summary", None)
                    await MasterRepository.update_capability_bundle_meta(
                        cap_id,
                        catalog_visibility=getattr(payload, "catalog_visibility", None),
                        bundle_summary_json=json.dumps(raw_sum, ensure_ascii=False)
                        if isinstance(raw_sum, dict) and raw_sum
                        else None,
                    )
                    cap_after = await MasterRepository.get_capability(cap_id)
                    return {
                        "cap_id": cap_id,
                        "version": eff_ver,
                        "effective_version": eff_ver,
                        "reused_existing": True,
                        "published": True,
                        "requires_admin_review": False,
                        "test_result": {"passed": int(existing_ver.get("test_passed") or 0) == 1},
                        "capability": cap_after,
                    }
                base_ver = max_semver([eff_ver, watermark])
                eff_ver = bump_semver_patch(base_ver)
                auto_bumped_from = requested_ver
                if eff_oss_key:
                    eff_oss_key = artifact_storage_service.copy_artifact_to_version(
                        cap_id=cap_id,
                        oss_object_key=eff_oss_key,
                        target_version=eff_ver,
                    )
            elif not existing_ver and watermark and compare_semver(eff_ver, watermark) <= 0:
                # NOTE: 处理“管理员删版本后开发者用同版本号重传”场景，必须递升版本号以触发客户端更新提醒
                eff_ver = bump_semver_patch(watermark)
                auto_bumped_from = requested_ver
                if eff_oss_key:
                    eff_oss_key = artifact_storage_service.copy_artifact_to_version(
                        cap_id=cap_id,
                        oss_object_key=eff_oss_key,
                        target_version=eff_ver,
                    )

            ver_req = CreateCapabilityVersionRequest(
                version=eff_ver,
                oss_object_key=eff_oss_key,
                artifact_sha256=payload.artifact_sha256.strip(),
                artifact_size_bytes=int(getattr(payload, "artifact_size_bytes", 0) or 0),
                sanitized_meta=payload.sanitized_meta,
                access_policies=payload.access_policies,
                source_retro_ids=list(payload.source_feedback_ids or []),
                change_log=payload.change_log.strip(),
            )
            await self.create_capability_version(
                cap_id,
                ver_req,
                overwrite_draft=bool(getattr(payload, "overwrite_draft", True)),
            )
            raw_sum = getattr(payload, "bundle_summary", None)
            await MasterRepository.update_capability_bundle_meta(
                cap_id,
                catalog_visibility=getattr(payload, "catalog_visibility", None),
                bundle_summary_json=json.dumps(raw_sum, ensure_ascii=False)
                if isinstance(raw_sum, dict) and raw_sum
                else None,
            )
        else:
            if watermark and compare_semver(eff_ver, watermark) <= 0:
                # NOTE: 整项能力曾发布后被彻底删除重建时，自动突破历史最高版本水位线
                eff_ver = bump_semver_patch(watermark)
                auto_bumped_from = requested_ver
                if eff_oss_key:
                    eff_oss_key = artifact_storage_service.copy_artifact_to_version(
                        cap_id=cap_id,
                        oss_object_key=eff_oss_key,
                        target_version=eff_ver,
                    )
            create_req = CreateCapabilityRequest(
                cap_id=cap_id,
                cap_type=payload.cap_type,
                name=payload.name.strip(),
                domain=payload.domain.strip(),
                description=payload.description.strip(),
                version=eff_ver,
                oss_object_key=eff_oss_key,
                artifact_sha256=payload.artifact_sha256.strip(),
                artifact_size_bytes=int(getattr(payload, "artifact_size_bytes", 0) or 0),
                sanitized_meta=payload.sanitized_meta,
                access_policies=payload.access_policies,
                readonly_conn_secret=payload.readonly_conn_secret,
                conn_type=payload.conn_type,
                change_log=payload.change_log.strip(),
                catalog_visibility=getattr(payload, "catalog_visibility", "PUBLIC"),
                bundle_summary=dict(getattr(payload, "bundle_summary", {}) or {}),
            )
            await self.create_capability(create_req, owner_node_id=node_id)

        ver_str = eff_ver
        test_res: dict[str, Any] | None = None
        if payload.run_test_gate:
            test_res = await self.run_capability_version_test(cap_id, ver_str)

        if payload.source_feedback_ids:
            await MasterRepository.mark_feedbacks_adopted(cap_id, list(payload.source_feedback_ids), ver_str)

        published = False
        requires_admin_review = False
        if payload.publish_immediately:
            if not test_res or not test_res.get("passed"):
                requires_admin_review = True
            elif self.can_node_auto_publish(node):
                await self.publish_capability_version(cap_id, ver_str)
                published = True
            else:
                requires_admin_review = True

        cap_after = await MasterRepository.get_capability(cap_id)
        return {
            "cap_id": cap_id,
            "version": ver_str,
            "effective_version": ver_str,
            "auto_bumped_from": auto_bumped_from or None,
            "published": published,
            "requires_admin_review": requires_admin_review,
            "test_result": test_res,
            "capability": cap_after,
        }

    async def ingest_capability_feedback(
        self,
        node: dict[str, Any],
        payload: Any,
    ) -> dict[str, Any]:
        """接收下游节点的用户评价与智能体自动复盘反馈，服务端二次脱敏后落盘。"""
        from ..edge.retro_distiller import scrub_pii

        cap_id = str(payload.cap_id).strip()
        cap = await MasterRepository.get_capability(cap_id)
        if not cap:
            raise HTTPException(status_code=404, detail="CAPABILITY_NOT_FOUND")

        clean_comment = scrub_pii(str(payload.comment or ""))[:1000]
        clean_digest = scrub_pii(str(payload.context_digest or ""))[:1000]
        category = str(payload.category or "general").strip()[:64]
        ver = str(payload.cap_version or cap.get("published_version") or "").strip()[:32]
        seed = f"{cap_id}|{ver}|{payload.source_type}|{category}|{clean_digest[:120]}"
        cluster_key = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]

        return await MasterRepository.record_capability_feedback(
            cap_id=cap_id,
            cap_version=ver,
            node_id=str(node["node_id"]),
            source_type=str(payload.source_type),
            rating=int(payload.rating),
            category=category,
            comment=clean_comment,
            context_digest=clean_digest,
            cluster_key=cluster_key,
        )

    async def list_visible_catalog(self, node: dict[str, Any]) -> list[dict[str, Any]]:
        from .description_distiller import distill_natural_description

        await self.assert_market_approved(node)
        try:
            scope_domains = json.loads(node.get("catalog_scope_json") or "[]")
        except json.JSONDecodeError:
            scope_domains = []

        items = await MasterRepository.list_published_catalog_for_domains(scope_domains)
        ent_rows = await MasterRepository.list_entitlements(node_id=str(node["node_id"]))
        ent_map = {str(e["cap_id"]): e for e in ent_rows}
        for it in items:
            ent = ent_map.get(str(it["cap_id"]))
            it["entitlement_status"] = ent["status"] if ent else "NONE"
            it["granted_version"] = ent["granted_version"] if ent else ""
            try:
                meta = json.loads(it.get("sanitized_meta_json") or "{}")
            except (json.JSONDecodeError, TypeError):
                meta = {}
            raw_desc = str(it.get("description") or "").strip()
            full_desc = str(
                meta.get("full_description") or meta.get("description") or raw_desc
            ).strip()
            it["full_description"] = full_desc
            it["summary"] = distill_natural_description(
                raw_desc or full_desc,
                cap_type=str(it.get("cap_type") or ""),
                name=str(it.get("name") or ""),
                domain=str(it.get("domain") or "general"),
                meta=meta if isinstance(meta, dict) else {},
            )
            deps = meta.get("dependencies") if isinstance(meta, dict) else None
            if isinstance(deps, list):
                it["dependencies"] = deps
            try:
                bundle_sum = json.loads(it.get("bundle_summary_json") or "{}")
            except (json.JSONDecodeError, TypeError):
                bundle_sum = {}
            it["bundle_summary"] = bundle_sum if isinstance(bundle_sum, dict) else {}
            it["catalog_visibility"] = str(it.get("catalog_visibility") or "PUBLIC")
        return items

    async def apply_capability(self, node: dict[str, Any], cap_id: str, reason: str) -> dict[str, Any]:
        await self.assert_market_approved(node)
        cap = await MasterRepository.get_capability(cap_id)
        if not cap or cap.get("status") != "PUBLISHED" or not cap.get("published_version"):
            raise HTTPException(status_code=404, detail="CAPABILITY_NOT_PUBLISHED")

        try:
            scope_domains = json.loads(node.get("catalog_scope_json") or "[]")
        except json.JSONDecodeError:
            scope_domains = []
        if scope_domains and "*" not in scope_domains:
            allowed = {str(d).lower() for d in scope_domains}
            if str(cap.get("domain") or "").lower() not in allowed:
                raise HTTPException(status_code=403, detail="CAPABILITY_OUT_OF_CATALOG_SCOPE")

        res = await MasterRepository.upsert_entitlement_request(
            node_id=str(node["node_id"]),
            cap_id=cap_id,
            granted_version=str(cap["published_version"]),
            apply_reason=reason.strip(),
        )
        was_already_pending = bool(res.pop("_was_already_pending", False))
        if str(res.get("status") or "") == "PENDING" and not was_already_pending:
            deps_cnt = 0
            try:
                ver_row = await MasterRepository.get_capability_version(cap_id, str(cap["published_version"]))
                meta = json.loads((ver_row or {}).get("sanitized_meta_json") or "{}")
                if isinstance(meta, dict) and isinstance(meta.get("dependencies"), list):
                    deps_cnt = len(meta["dependencies"])
            except Exception:
                deps_cnt = 0
            asyncio.create_task(
                self._notify_admins_entitlement_pending(
                    ent_id=int(res.get("id") or 0),
                    node_id=str(node["node_id"]),
                    node_name=str(node.get("node_name") or node["node_id"]),
                    cap_id=cap_id,
                    cap_name=str(cap.get("name") or cap_id),
                    cap_type=str(cap.get("cap_type") or ""),
                    version=str(cap["published_version"]),
                    reason=reason.strip(),
                    deps_count=deps_cnt,
                )
            )
        return res

    async def review_entitlement(
        self,
        entitlement_id: int,
        payload: ReviewEntitlementRequest,
        granted_by: str,
    ) -> dict[str, Any]:
        exp_ts = time.time() + payload.expires_days * 86400.0 if payload.approved else None
        try:
            updated = await MasterRepository.review_entitlement(
                entitlement_id=entitlement_id,
                approved=payload.approved,
                expires_at=exp_ts,
                pin_version=payload.pin_version,
                granted_by=granted_by,
            )
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        auto_granted: list[str] = []
        missing_deps: list[str] = []
        if payload.approved and getattr(payload, "grant_dependencies", True):
            cap_id = str(updated.get("cap_id") or "")
            ver = str(updated.get("granted_version") or "")
            node_id = str(updated.get("node_id") or "")
            ver_row = await MasterRepository.get_capability_version(cap_id, ver) if (cap_id and ver) else None
            if ver_row:
                try:
                    meta = json.loads(ver_row.get("sanitized_meta_json") or "{}")
                except json.JSONDecodeError:
                    meta = {}
                deps = meta.get("dependencies") if isinstance(meta.get("dependencies"), list) else []
                for dep in deps:
                    dep_id = str(dep.get("cap_id") if isinstance(dep, dict) else dep).strip()
                    if not dep_id or dep_id == cap_id:
                        continue
                    dep_cap = await MasterRepository.get_capability(dep_id)
                    if not dep_cap or dep_cap.get("status") != "PUBLISHED" or not dep_cap.get("published_version"):
                        missing_deps.append(dep_id)
                        continue
                    await MasterRepository.grant_entitlement_direct(
                        node_id=node_id,
                        cap_id=dep_id,
                        granted_version=str(dep_cap["published_version"]),
                        granted_by=granted_by,
                        expires_at=exp_ts,
                    )
                    auto_granted.append(dep_id)

        updated["auto_granted_dependencies"] = auto_granted
        updated["missing_dependencies"] = missing_deps
        if payload.approved:
            await MasterRepository.record_security_audit_event(
                node_id=str(updated.get("node_id") or ""),
                level="L1",
                event_type="CAPABILITY_ENTITLEMENT_APPROVED",
                summary={
                    "entitlement_id": entitlement_id,
                    "cap_id": str(updated.get("cap_id") or ""),
                    "version": str(updated.get("granted_version") or ""),
                    "auto_granted_dependencies": auto_granted,
                    "actor": granted_by,
                },
            )
        else:
            auto_revoked = await self._revoke_exclusive_bundled_dependencies(
                node_id=str(updated.get("node_id") or ""),
                cap_id=str(updated.get("cap_id") or ""),
                granted_version=str(updated.get("granted_version") or ""),
                actor=granted_by,
            )
            updated["auto_revoked_dependencies"] = auto_revoked
            await MasterRepository.record_security_audit_event(
                node_id=str(updated.get("node_id") or ""),
                level="L2",
                event_type="CAPABILITY_ENTITLEMENT_REJECTED",
                summary={
                    "entitlement_id": entitlement_id,
                    "cap_id": str(updated.get("cap_id") or ""),
                    "auto_revoked_dependencies": auto_revoked,
                    "actor": granted_by,
                },
            )
        return updated

    async def revoke_entitlement(
        self,
        entitlement_id: int,
        *,
        granted_by: str,
        reason: str = "主控管理员强制卸载并吊销授权",
    ) -> dict[str, Any]:
        """主控管理员强制吊销节点单项能力授权并触发客户端彻底卸载。"""
        try:
            updated = await MasterRepository.review_entitlement(
                entitlement_id=entitlement_id,
                approved=False,
                expires_at=None,
                pin_version=False,
                granted_by=granted_by,
            )
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        node_id = str(updated.get("node_id") or "")
        cap_id = str(updated.get("cap_id") or "")
        ver = str(updated.get("granted_version") or "")
        auto_revoked = await self._revoke_exclusive_bundled_dependencies(
            node_id=node_id,
            cap_id=cap_id,
            granted_version=ver,
            actor=granted_by,
        )
        updated["auto_revoked_dependencies"] = auto_revoked
        await MasterRepository.record_security_audit_event(
            node_id=node_id,
            level="L2",
            event_type="CAPABILITY_FORCE_UNINSTALLED",
            summary={
                "cap_id": cap_id,
                "version": ver,
                "auto_revoked_dependencies": auto_revoked,
                "actor": granted_by,
                "reason": reason.strip()[:200],
            },
        )
        return updated

    async def _revoke_exclusive_bundled_dependencies(
        self,
        *,
        node_id: str,
        cap_id: str,
        granted_version: str,
        actor: str,
    ) -> list[str]:
        """吊销主能力时，安全连带收回仅随该主能力捆绑且未被同节点其他活跃能力共用的子依赖。"""
        if not node_id or not cap_id or not granted_version:
            return []
        ver_row = await MasterRepository.get_capability_version(cap_id, granted_version)
        if not ver_row:
            return []
        try:
            meta = json.loads(ver_row.get("sanitized_meta_json") or "{}")
        except (json.JSONDecodeError, TypeError):
            meta = {}
        deps = meta.get("dependencies") if isinstance(meta, dict) and isinstance(meta.get("dependencies"), list) else []
        dep_ids = [str(d.get("cap_id") if isinstance(d, dict) else d).strip() for d in deps]
        dep_ids = [d for d in dep_ids if d and d != cap_id]
        if not dep_ids:
            return []

        active_ents = await MasterRepository.list_active_entitlements_with_versions(node_id)
        shared_refs: set[str] = set()
        ent_id_by_cap: dict[str, int] = {}
        for other in active_ents:
            o_id = str(other.get("cap_id") or "").strip()
            if o_id and other.get("id") is not None:
                ent_id_by_cap[o_id] = int(other["id"])
            if o_id == cap_id:
                continue
            try:
                o_meta = json.loads(other.get("sanitized_meta_json") or "{}")
            except (json.JSONDecodeError, TypeError):
                o_meta = {}
            o_deps = o_meta.get("dependencies") if isinstance(o_meta, dict) and isinstance(o_meta.get("dependencies"), list) else []
            for od in o_deps:
                od_id = str(od.get("cap_id") if isinstance(od, dict) else od).strip()
                if od_id:
                    shared_refs.add(od_id)

        revoked_deps: list[str] = []
        for did in dep_ids:
            if did in shared_refs or did not in ent_id_by_cap:
                continue
            dep_cap = await MasterRepository.get_capability(did)
            if not dep_cap or str(dep_cap.get("catalog_visibility") or "PUBLIC") != "BUNDLED_ONLY":
                continue
            await MasterRepository.review_entitlement(
                entitlement_id=ent_id_by_cap[did],
                approved=False,
                expires_at=None,
                pin_version=False,
                granted_by=actor,
            )
            revoked_deps.append(did)
        return revoked_deps


market_gate_service = MarketGateService()

