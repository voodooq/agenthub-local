"""
边缘客户端零信任门禁守卫（EdgePolicyGuard）。
职责：
1. 采集高稳定设备指纹（禁绑网卡 MAC/动态 IP），生成并本地加密保护 Ed25519+X25519 密钥箱；
2. 处理指纹漂移（KEYSTORE_FINGERPRINT_DRIFT）与重置重绑；
3. 验证主控签发的 PolicyBundle 签名，用本地 X25519 私钥解封只读凭据至纯内存 EdgeSecretVault；
4. 基于单调时钟 + 持久化时间高水位线执行 72h 离线租约校验与防系统时间回拨检查；
5. 为出站至主控 /api/v1/master/edge/* 的请求生成 Ed25519 防重放签名头。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import platform
import secrets
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlparse, urlunparse

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ...core.config import settings
from ...core.logging_config import logger
from ...repository.edge_repository import EdgeRepository
from ..master.crypto_issuer import canonical_json_bytes, hkdf_sha256_derive


class KeystoreDriftError(RuntimeError):
    """本地密钥箱因设备底层指纹变化无法解密时抛出。"""


def strip_url_credentials(raw_url: str) -> str:
    """剥离 URL 中的 user:pass@ 凭据，仅用于前端回显与脱敏日志。"""
    raw = (raw_url or "").strip().rstrip("/")
    if not raw:
        return ""
    parsed = urlparse(raw)
    if parsed.username is None and parsed.password is None:
        return raw
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{parsed.port}" if parsed.port else host
    return urlunparse((parsed.scheme, netloc, parsed.path, parsed.params, parsed.query, parsed.fragment)).rstrip("/")


def compose_master_url_with_auth(
    base_url: str,
    gateway_username: str = "",
    gateway_password: str = "",
) -> str:
    """将可选网关 Basic Auth 账号密码安全编码合并到持久化 URL 中。"""
    clean_input = (base_url or "").strip().rstrip("/")
    if not clean_input:
        return ""
    user = (gateway_username or "").strip()
    pwd = gateway_password or ""
    if not user and not pwd:
        return clean_input
    parsed = urlparse(clean_input)
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    host_port = f"{host}:{parsed.port}" if parsed.port else host
    userinfo = f"{quote(user, safe='')}:{quote(pwd, safe='')}"
    return urlunparse((parsed.scheme, f"{userinfo}@{host_port}", parsed.path, parsed.params, parsed.query, parsed.fragment)).rstrip("/")


def parse_master_url_auth(
    raw_url: str,
    gateway_username: str = "",
    gateway_password: str = "",
) -> tuple[str, tuple[str, str] | None]:
    """拆分主控端 URL 与可选 HTTP Basic Auth 凭据，返回 (clean_base_url, (username, password) | None)。"""
    raw = (raw_url or "").strip().rstrip("/")
    parsed = urlparse(raw)
    url_user = unquote(parsed.username) if parsed.username is not None else ""
    url_pass = unquote(parsed.password) if parsed.password is not None else ""
    clean_url = strip_url_credentials(raw)
    eff_user = (gateway_username or "").strip() or url_user
    eff_pass = gateway_password if (gateway_password or (gateway_username or "").strip()) else url_pass
    if eff_user or eff_pass:
        return clean_url, (eff_user, eff_pass)
    return clean_url, None


@dataclass(slots=True)
class EdgeGateEvaluation:
    """边缘门禁实时评估结论。"""

    connected: bool
    valid: bool
    lock_reason: str
    node_id: str = ""
    policy_version: int = 0
    lease_remaining_seconds: int = 0
    lease_ttl_seconds: int = 259200
    identity_role: str = "guest"
    identity_scope: dict[str, str] | None = None
    market_status: str = "LOCKED"
    market_expires_at: float | None = None
    catalog_scope: list[str] | None = None
    entitlements: list[dict[str, Any]] | None = None


def _read_windows_machine_guid_and_vol() -> str:
    parts: list[str] = []
    try:
        import winreg  # type: ignore

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography") as key:
            guid, _ = winreg.QueryValueEx(key, "MachineGuid")
            if guid:
                parts.append(f"wguid:{str(guid).strip()}")
    except Exception:
        pass

    try:
        import ctypes

        sys_drive = (os.environ.get("SystemDrive") or "C:").rstrip("\\") + "\\"
        serial = ctypes.c_uint32(0)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(
            ctypes.c_wchar_p(sys_drive),
            None,
            0,
            ctypes.byref(serial),
            None,
            None,
            None,
            0,
        )
        if ok and serial.value:
            parts.append(f"wvol:{serial.value:08x}")
    except Exception:
        pass
    return "|".join(parts)


def _read_macos_platform_uuid() -> str:
    try:
        out = subprocess.check_output(
            ["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=3,
        )
        for line in out.splitlines():
            if "IOPlatformUUID" in line and "=" in line:
                uuid_val = line.split("=", 1)[1].strip().strip('"')
                return f"macuuid:{uuid_val}"
    except Exception:
        pass
    return ""


def _read_posix_machine_id() -> str:
    # 优先使用数据卷内持久化机器 ID（适配容器重建），再回退 /etc/machine-id
    persisted = Path(settings.db_path).parent / ".node_machine_id"
    if persisted.is_file():
        val = persisted.read_text(encoding="utf-8").strip()
        if val:
            return f"nodeid:{val}"

    for sys_id_file in (Path("/etc/machine-id"), Path("/var/lib/dbus/machine-id")):
        if sys_id_file.is_file():
            val = sys_id_file.read_text(encoding="utf-8").strip()
            if val:
                return f"sysid:{val}"

    persisted.parent.mkdir(parents=True, exist_ok=True)
    generated = secrets.token_hex(16)
    try:
        persisted.write_text(generated, encoding="utf-8")
    except OSError:
        pass
    return f"nodeid:{generated}"


def get_stable_device_fingerprint(override_raw: str | None = None) -> str:
    """采集高稳定设备指纹摘要（禁绑网卡 MAC 或动态 IP）。"""
    if override_raw is not None:
        return hashlib.sha256(override_raw.encode("utf-8")).hexdigest()

    raw_id = ""
    if sys.platform == "win32":
        raw_id = _read_windows_machine_guid_and_vol()
    elif sys.platform == "darwin":
        raw_id = _read_macos_platform_uuid()
    else:
        raw_id = _read_posix_machine_id()

    if not raw_id:
        raw_id = f"fallback:{platform.node()}:{Path(settings.db_path).parent}"
    return hashlib.sha256(raw_id.encode("utf-8")).hexdigest()


class EdgeSecretVault:
    """纯内存托管只读凭据库（严禁将解密后的明文凭据写入磁盘）。"""

    def __init__(self) -> None:
        self._secrets: dict[str, dict[str, Any]] = {}

    def replace_all(self, new_secrets: dict[str, dict[str, Any]]) -> None:
        self._secrets = dict(new_secrets)

    def get_secret(self, cap_id: str) -> dict[str, Any] | None:
        return self._secrets.get(cap_id)

    def list_cap_ids(self) -> list[str]:
        return list(self._secrets.keys())

    def remove_secret(self, cap_id: str) -> None:
        self._secrets.pop(cap_id, None)

    def wipe_all(self) -> None:
        self._secrets.clear()


edge_secret_vault = EdgeSecretVault()


class EdgePolicyGuard:
    """客户端密钥箱管理、PolicyBundle 验签与单调时钟防回拨守卫。"""

    def __init__(self) -> None:
        self._verified_mono_ts: float | None = None
        self._verified_wall_anchor: float | None = None

    @staticmethod
    def _keystore_path() -> Path:
        return Path(settings.db_path).parent / ".edge_keystore.bin"

    @staticmethod
    def _derive_keystore_key(fingerprint_hash: str, salt: bytes) -> bytes:
        return hkdf_sha256_derive(
            fingerprint_hash.encode("utf-8"),
            length=32,
            salt=salt,
            info=b"agenthub-v1.8-edge-keystore",
        )

    @staticmethod
    def _generate_keystore_data() -> dict[str, str]:
        """在内存中生成一对新的 Ed25519 + X25519 密钥字典，不写盘。"""
        sign_priv = Ed25519PrivateKey.generate()
        enc_priv = X25519PrivateKey.generate()
        sign_priv_b64 = base64.b64encode(
            sign_priv.private_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PrivateFormat.Raw,
                encryption_algorithm=serialization.NoEncryption(),
            )
        ).decode("ascii")
        sign_pub_b64 = base64.b64encode(
            sign_priv.public_key().public_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PublicFormat.Raw,
            )
        ).decode("ascii")
        enc_priv_b64 = base64.b64encode(
            enc_priv.private_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PrivateFormat.Raw,
                encryption_algorithm=serialization.NoEncryption(),
            )
        ).decode("ascii")
        enc_pub_b64 = base64.b64encode(
            enc_priv.public_key().public_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PublicFormat.Raw,
            )
        ).decode("ascii")
        return {
            "sign_priv_b64": sign_priv_b64,
            "sign_pub_b64": sign_pub_b64,
            "enc_priv_b64": enc_priv_b64,
            "enc_pub_b64": enc_pub_b64,
        }

    def persist_keystore_data(
        self,
        data: dict[str, str],
        *,
        fingerprint_hash: str | None = None,
    ) -> None:
        """将校验通过的密钥对加密写入本地安全密钥箱（防激活失败提前覆盖破坏旧密钥箱）。"""
        fp = fingerprint_hash or get_stable_device_fingerprint()
        ks_path = self._keystore_path()
        ks_path.parent.mkdir(parents=True, exist_ok=True)
        salt = secrets.token_bytes(16)
        nonce = secrets.token_bytes(12)
        aes_key = self._derive_keystore_key(fp, salt)
        ct = AESGCM(aes_key).encrypt(nonce, canonical_json_bytes(data), b"edge-keystore-v1")
        ks_path.write_text(
            json.dumps(
                {
                    "salt": base64.b64encode(salt).decode("ascii"),
                    "nonce": base64.b64encode(nonce).decode("ascii"),
                    "ct": base64.b64encode(ct).decode("ascii"),
                },
                separators=(",", ":"),
            ),
            encoding="utf-8",
        )
        if os.name != "nt":
            os.chmod(ks_path, 0o600)

    def prepare_activation_keystore(
        self,
        *,
        fingerprint_hash: str | None = None,
        reset: bool = False,
    ) -> tuple[dict[str, str], bool]:
        """为激活/重绑准备密钥对：若 reset=True 仅先在内存暂存，避免输错或过期绑定码时误毁旧密钥箱。"""
        if reset:
            return self._generate_keystore_data(), True
        return self.load_or_create_keystore(fingerprint_hash=fingerprint_hash, reset=False), False

    def load_or_create_keystore(
        self,
        *,
        fingerprint_hash: str | None = None,
        reset: bool = False,
    ) -> dict[str, str]:
        """加载或生成本地 Ed25519+X25519 密钥对；若指纹变化无法解密则返回漂移错误。"""
        fp = fingerprint_hash or get_stable_device_fingerprint()
        ks_path = self._keystore_path()
        ks_path.parent.mkdir(parents=True, exist_ok=True)

        if ks_path.is_file() and not reset:
            raw_obj = json.loads(ks_path.read_text(encoding="utf-8"))
            salt = base64.b64decode(raw_obj["salt"].encode("ascii"))
            nonce = base64.b64decode(raw_obj["nonce"].encode("ascii"))
            ct = base64.b64decode(raw_obj["ct"].encode("ascii"))
            aes_key = self._derive_keystore_key(fp, salt)
            try:
                plain = AESGCM(aes_key).decrypt(nonce, ct, b"edge-keystore-v1")
                loaded = json.loads(plain.decode("utf-8"))
                return loaded
            except InvalidTag as exc:
                raise KeystoreDriftError("KEYSTORE_FINGERPRINT_DRIFT") from exc

        data = self._generate_keystore_data()
        self.persist_keystore_data(data, fingerprint_hash=fp)
        return data

    def build_signed_edge_headers(
        self,
        *,
        node_id: str,
        method: str,
        path: str,
        body_bytes: bytes = b"",
        body_sha_override: str | None = None,
        fingerprint_hash: str | None = None,
        timestamp_override: float | None = None,
        nonce_override: str | None = None,
        keystore_override: dict[str, str] | None = None,
    ) -> dict[str, str]:
        """为跨网调用主控 /api/v1/master/edge/* 构造 Ed25519 防重放签名头。"""
        ks = keystore_override or self.load_or_create_keystore(fingerprint_hash=fingerprint_hash)
        sign_priv = Ed25519PrivateKey.from_private_bytes(
            base64.b64decode(ks["sign_priv_b64"].encode("ascii"))
        )
        ts_str = f"{(timestamp_override if timestamp_override is not None else time.time()):.3f}"
        nonce = nonce_override or secrets.token_urlsafe(16)
        body_sha = (
            body_sha_override.strip().lower()
            if body_sha_override
            else hashlib.sha256(body_bytes).hexdigest()
        )
        signing_str = f"{method.upper()}\n{path}\n{ts_str}\n{nonce}\n{body_sha}".encode("utf-8")
        sig = sign_priv.sign(signing_str)
        headers = {
            "X-Node-Id": node_id,
            "X-Timestamp": ts_str,
            "X-Nonce": nonce,
            "X-Signature": base64.b64encode(sig).decode("ascii"),
        }
        if body_sha_override:
            headers["X-Content-SHA256"] = body_sha
        return headers

    @staticmethod
    def unseal_secrets(
        *,
        node_id: str,
        sealed_box: dict[str, Any],
        enc_priv_b64: str,
    ) -> dict[str, dict[str, Any]]:
        """使用本机 X25519 私钥解封只读凭据密封盒。"""
        if not sealed_box or not sealed_box.get("ciphertext"):
            return {}
        enc_priv = X25519PrivateKey.from_private_bytes(base64.b64decode(enc_priv_b64.encode("ascii")))
        eph_pub = X25519PublicKey.from_public_bytes(base64.b64decode(sealed_box["eph_pub"].encode("ascii")))
        shared = enc_priv.exchange(eph_pub)
        aes_key = hkdf_sha256_derive(
            shared,
            length=32,
            salt=node_id.encode("utf-8"),
            info=b"agenthub-v1.8-sealed-secrets",
        )
        nonce = base64.b64decode(sealed_box["nonce"].encode("ascii"))
        ct = base64.b64decode(sealed_box["ciphertext"].encode("ascii"))
        plain = AESGCM(aes_key).decrypt(nonce, ct, node_id.encode("utf-8"))
        parsed = json.loads(plain.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else {}

    @staticmethod
    def verify_bundle_signature(bundle: dict[str, Any], expected_master_pubkey_b64: str = "") -> dict[str, Any]:
        """校验主控 Ed25519 签名并返回 payload；验签失败立即抛出 ValueError。"""
        payload = bundle.get("payload")
        sig_b64 = str(bundle.get("signature") or "")
        pub_b64 = expected_master_pubkey_b64 or str(bundle.get("master_pubkey") or "")
        if not isinstance(payload, dict) or not sig_b64 or not pub_b64:
            raise ValueError("POLICY_SIGNATURE_INVALID")
        try:
            pub = Ed25519PublicKey.from_public_bytes(base64.b64decode(pub_b64.encode("ascii")))
            sig = base64.b64decode(sig_b64.encode("ascii"))
            pub.verify(sig, canonical_json_bytes(payload))
        except (InvalidSignature, ValueError, TypeError) as exc:
            raise ValueError("POLICY_SIGNATURE_INVALID") from exc
        return payload

    async def verify_and_apply_bundle(
        self,
        *,
        bundle: dict[str, Any],
        master_base_url: str = "",
        fingerprint_hash: str | None = None,
        now_wall_override: float | None = None,
        reset_trust: bool = False,
        clear_telemetry_queue: bool | None = None,
        keystore_override: dict[str, str] | None = None,
    ) -> EdgeGateEvaluation:
        """验签、解封只读凭据至内存并持久化最新策略包与时钟高水位线。"""
        existing = await EdgeRepository.get_edge_state()
        pinned_pubkey = (
            ""
            if reset_trust
            else (str(existing["master_pubkey"]) if existing and existing.get("master_pubkey") else "")
        )
        # NOTE: 仅在用户显式勾选重置并重新绑定（reset_trust=True）时，才放弃旧主控钉扎并用新主控公钥重建信任
        payload = self.verify_bundle_signature(bundle, expected_master_pubkey_b64=pinned_pubkey)
        effective_pubkey = (
            str(bundle.get("master_pubkey") or "")
            if reset_trust
            else (pinned_pubkey or str(bundle.get("master_pubkey") or ""))
        )

        node_id = str(payload["node_id"])
        status = str(payload.get("status") or "SUSPENDED")
        now_wall = now_wall_override if now_wall_override is not None else time.time()

        if status in ("SUSPENDED", "REVOKED"):
            edge_secret_vault.wipe_all()
            lock_reason = f"NODE_{status}"
            await EdgeRepository.save_edge_state(
                master_base_url=master_base_url,
                master_pubkey=effective_pubkey,
                node_id=node_id,
                policy_version=int(payload.get("policy_version") or 0),
                signed_bundle_json=json.dumps(bundle, ensure_ascii=False),
                verified_wall_ts=now_wall,
                lease_ttl_seconds=int(payload.get("lease_ttl_seconds") or settings.edge_lease_ttl_seconds),
                max_observed_wall_ts=now_wall,
                lock_reason=lock_reason,
                reset_watermark=reset_trust,
                clear_telemetry_queue=clear_telemetry_queue,
            )
            await EdgeRepository.set_lock_reason(lock_reason, wipe_secrets=True)
            return EdgeGateEvaluation(connected=True, valid=False, lock_reason=lock_reason, node_id=node_id)

        if keystore_override is not None:
            ks = keystore_override
        else:
            try:
                ks = self.load_or_create_keystore(fingerprint_hash=fingerprint_hash)
            except KeystoreDriftError:
                edge_secret_vault.wipe_all()
                await EdgeRepository.set_lock_reason("KEYSTORE_FINGERPRINT_DRIFT", wipe_secrets=True)
                return EdgeGateEvaluation(
                    connected=True,
                    valid=False,
                    lock_reason="KEYSTORE_FINGERPRINT_DRIFT",
                    node_id=node_id,
                )

        sealed = payload.get("encrypted_secrets") or {}
        if isinstance(sealed, dict) and sealed.get("ciphertext"):
            unsealed = self.unseal_secrets(
                node_id=node_id,
                sealed_box=sealed,
                enc_priv_b64=ks["enc_priv_b64"],
            )
            edge_secret_vault.replace_all(unsealed)
        else:
            edge_secret_vault.wipe_all()

        self._verified_mono_ts = time.monotonic()
        self._verified_wall_anchor = now_wall
        lease_ttl = int(payload.get("lease_ttl_seconds") or settings.edge_lease_ttl_seconds)
        await EdgeRepository.save_edge_state(
            master_base_url=master_base_url,
            master_pubkey=effective_pubkey,
            node_id=node_id,
            policy_version=int(payload.get("policy_version") or 1),
            signed_bundle_json=json.dumps(bundle, ensure_ascii=False),
            verified_wall_ts=now_wall,
            lease_ttl_seconds=lease_ttl,
            max_observed_wall_ts=now_wall,
            lock_reason="",
            reset_watermark=reset_trust,
            clear_telemetry_queue=clear_telemetry_queue,
        )
        return await self.evaluate_edge_runtime_gate(
            now_wall_override=now_wall,
            fingerprint_hash=fingerprint_hash,
        )

    async def evaluate_edge_runtime_gate(
        self,
        *,
        now_wall_override: float | None = None,
        mono_elapsed_override: float | None = None,
        fingerprint_hash: str | None = None,
    ) -> EdgeGateEvaluation:
        """实时校验本地签名、密钥箱完整性、时钟回拨与 72h 租约有效期。"""
        state = await EdgeRepository.get_edge_state()
        if not state or not state.get("node_id"):
            return EdgeGateEvaluation(connected=False, valid=False, lock_reason="NOT_ACTIVATED")

        node_id = str(state["node_id"])
        if state.get("lock_reason"):
            edge_secret_vault.wipe_all()
            return EdgeGateEvaluation(
                connected=True,
                valid=False,
                lock_reason=str(state["lock_reason"]),
                node_id=node_id,
                policy_version=int(state.get("policy_version") or 0),
            )

        try:
            self.load_or_create_keystore(fingerprint_hash=fingerprint_hash)
        except KeystoreDriftError:
            edge_secret_vault.wipe_all()
            await EdgeRepository.set_lock_reason("KEYSTORE_FINGERPRINT_DRIFT", wipe_secrets=True)
            return EdgeGateEvaluation(
                connected=True,
                valid=False,
                lock_reason="KEYSTORE_FINGERPRINT_DRIFT",
                node_id=node_id,
            )

        try:
            bundle = json.loads(state.get("signed_bundle_json") or "{}")
            payload = self.verify_bundle_signature(
                bundle,
                expected_master_pubkey_b64=str(state.get("master_pubkey") or ""),
            )
        except ValueError:
            edge_secret_vault.wipe_all()
            await EdgeRepository.set_lock_reason("POLICY_SIGNATURE_INVALID", wipe_secrets=True)
            return EdgeGateEvaluation(
                connected=True,
                valid=False,
                lock_reason="POLICY_SIGNATURE_INVALID",
                node_id=node_id,
            )

        now_wall = now_wall_override if now_wall_override is not None else time.time()
        max_seen = float(state.get("max_observed_wall_ts") or 0.0)
        if now_wall < max_seen - 300.0:
            edge_secret_vault.wipe_all()
            await EdgeRepository.set_lock_reason("CLOCK_ROLLBACK_DETECTED", wipe_secrets=True)
            logger.warning(f"[EdgeGuard] 检测到系统时钟回拨: now={now_wall}, high_watermark={max_seen}")
            return EdgeGateEvaluation(
                connected=True,
                valid=False,
                lock_reason="CLOCK_ROLLBACK_DETECTED",
                node_id=node_id,
            )

        lease_ttl = int(state.get("lease_ttl_seconds") or settings.edge_lease_ttl_seconds)
        verified_wall = float(state.get("verified_wall_ts") or 0.0)
        if mono_elapsed_override is not None:
            elapsed = mono_elapsed_override
        elif self._verified_mono_ts is not None and self._verified_wall_anchor == verified_wall:
            elapsed = max(0.0, time.monotonic() - self._verified_mono_ts)
        else:
            elapsed = max(0.0, now_wall - verified_wall)

        if elapsed > lease_ttl:
            edge_secret_vault.wipe_all()
            return EdgeGateEvaluation(
                connected=True,
                valid=False,
                lock_reason="LEASE_EXPIRED_FAIL_CLOSED",
                node_id=node_id,
                policy_version=int(payload.get("policy_version") or 0),
                lease_remaining_seconds=0,
                lease_ttl_seconds=lease_ttl,
            )

        if now_wall > max_seen:
            await EdgeRepository.update_wall_clock_watermark(now_wall)

        # 冷启动/进程重启自恢复：若内存凭据库为空且本地签名策略包内含密封凭据，则自动解封恢复至内存
        sealed = payload.get("encrypted_secrets") or {}
        if (
            str(payload.get("status") or "") == "ACTIVE"
            and not edge_secret_vault.list_cap_ids()
            and isinstance(sealed, dict)
            and sealed.get("ciphertext")
        ):
            try:
                ks = self.load_or_create_keystore(fingerprint_hash=fingerprint_hash)
                unsealed = self.unseal_secrets(
                    node_id=node_id,
                    sealed_box=sealed,
                    enc_priv_b64=ks["enc_priv_b64"],
                )
                edge_secret_vault.replace_all(unsealed)
            except Exception as restore_err:
                logger.warning(f"[EdgeGuard] 冷启动恢复内存凭据失败: {restore_err}")

        identity = payload.get("identity") or {}
        market = payload.get("market_access") or {}
        return EdgeGateEvaluation(
            connected=True,
            valid=True,
            lock_reason="",
            node_id=node_id,
            policy_version=int(payload.get("policy_version") or 1),
            lease_remaining_seconds=max(0, int(lease_ttl - elapsed)),
            lease_ttl_seconds=lease_ttl,
            identity_role=str(identity.get("role") or "guest"),
            identity_scope=identity.get("scope") if isinstance(identity.get("scope"), dict) else {},
            market_status=str(market.get("status") or "LOCKED"),
            market_expires_at=market.get("expires_at_ts"),
            catalog_scope=list(market.get("catalog_scope") or []),
            entitlements=list(payload.get("entitlements") or []),
        )


edge_policy_guard = EdgePolicyGuard()

