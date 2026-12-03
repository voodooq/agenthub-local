"""
主控端密码学签发与密封信封服务（CryptoIssuer）。
职责：
1. 管理主控端 Ed25519 根签名密钥对（支持环境变量或本地持久化）；
2. 管理主控只读凭据保险箱（AES-256-GCM 静态加密）；
3. 使用 X25519 + HKDF-SHA256 + AES-256-GCM 为指定节点密封下发只读凭据（AAD 绑定 node_id）；
4. 签发不可篡改的 PolicyBundle（含节点权限、市场门禁、已授权能力版本与密封凭据）。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ...core.config import settings
from ...core.logging_config import logger
from ...repository.master_repository import MasterRepository
from ...schema.access_control import parse_scope_input


def _hkdf_sha256_stdlib(ikm: bytes, *, length: int = 32, salt: bytes = b"", info: bytes = b"") -> bytes:
    """RFC 5869 HKDF-SHA256 纯标准库兜底实现，兼容缺失 kdf 子模块的旧版 Windows EXE。"""
    hash_len = 32
    if length <= 0 or length > 255 * hash_len:
        raise ValueError(f"非法的 HKDF 输出长度: {length}")
    effective_salt = salt if salt else (b"\x00" * hash_len)
    prk = hmac.new(effective_salt, ikm, hashlib.sha256).digest()
    okm = bytearray()
    prev = b""
    counter = 1
    while len(okm) < length:
        prev = hmac.new(prk, prev + info + bytes([counter]), hashlib.sha256).digest()
        okm.extend(prev)
        counter += 1
    return bytes(okm[:length])


def hkdf_sha256_derive(
    ikm: bytes,
    *,
    length: int = 32,
    salt: bytes = b"",
    info: bytes = b"",
) -> bytes:
    """优先调用 cryptography HKDF-SHA256；缺失 kdf 子模块时自动降级为等价 RFC 5869 标准库实现。"""
    try:
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF

        return HKDF(
            algorithm=hashes.SHA256(),
            length=length,
            salt=salt or None,
            info=info,
        ).derive(ikm)
    except (ImportError, ModuleNotFoundError):
        return _hkdf_sha256_stdlib(ikm, length=length, salt=salt, info=info)


def canonical_json_bytes(obj: Any) -> bytes:
    """生成确定性规范化 JSON 字节序列，确保跨端验签一致。"""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


class CryptoIssuer:
    """主控端 Ed25519 签发与 X25519 密封信封管理器。"""

    def __init__(self) -> None:
        self._ed25519_priv_cache: Ed25519PrivateKey | None = None
        self._vault_aes_key_cache: bytes | None = None

    def _get_master_ed25519_private_key(self) -> Ed25519PrivateKey:
        if self._ed25519_priv_cache is not None:
            return self._ed25519_priv_cache

        env_b64 = (os.getenv("MASTER_ED25519_PRIVKEY_B64") or "").strip()
        if env_b64:
            raw = base64.b64decode(env_b64.encode("ascii"))
            self._ed25519_priv_cache = Ed25519PrivateKey.from_private_bytes(raw)
            return self._ed25519_priv_cache

        key_path = Path(settings.db_path).parent / ".master_ed25519.key"
        key_path.parent.mkdir(parents=True, exist_ok=True)
        if key_path.is_file():
            try:
                raw_b64 = key_path.read_text(encoding="utf-8").strip()
                if raw_b64:
                    raw = base64.b64decode(raw_b64.encode("ascii"))
                    self._ed25519_priv_cache = Ed25519PrivateKey.from_private_bytes(raw)
                    return self._ed25519_priv_cache
            except (OSError, ValueError) as exc:
                logger.warning(f"[MasterCrypto] 读取主控 Ed25519 私钥失败，将重建: {exc}")

        priv = Ed25519PrivateKey.generate()
        raw_bytes = priv.private_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PrivateFormat.Raw,
            encryption_algorithm=serialization.NoEncryption(),
        )
        try:
            key_path.write_text(base64.b64encode(raw_bytes).decode("ascii"), encoding="utf-8")
            if os.name != "nt":
                os.chmod(key_path, 0o600)
        except OSError as exc:
            logger.debug(f"[MasterCrypto] 持久化主控 Ed25519 私钥失败: {exc}")
        self._ed25519_priv_cache = priv
        return priv

    def reset_caches(self) -> None:
        """供测试或切换数据库路径后清空密钥缓存。"""
        self._ed25519_priv_cache = None
        self._vault_aes_key_cache = None

    def get_master_public_key_b64(self) -> str:
        """返回主控端 Ed25519 公钥（Base64 编码）。"""
        pub = self._get_master_ed25519_private_key().public_key()
        raw = pub.public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        return base64.b64encode(raw).decode("ascii")

    def _get_vault_aes_key(self) -> bytes:
        if self._vault_aes_key_cache is not None:
            return self._vault_aes_key_cache

        env_secret = (os.getenv("MASTER_VAULT_SECRET") or os.getenv("AGENTHUB_SECRET_KEY") or "").strip()
        if env_secret:
            self._vault_aes_key_cache = hashlib.sha256(env_secret.encode("utf-8")).digest()
            return self._vault_aes_key_cache

        vault_key_path = Path(settings.db_path).parent / ".master_vault.key"
        vault_key_path.parent.mkdir(parents=True, exist_ok=True)
        if vault_key_path.is_file():
            try:
                raw_b64 = vault_key_path.read_text(encoding="utf-8").strip()
                raw = base64.b64decode(raw_b64.encode("ascii"))
                if len(raw) == 32:
                    self._vault_aes_key_cache = raw
                    return raw
            except (OSError, ValueError):
                pass

        generated = secrets.token_bytes(32)
        try:
            vault_key_path.write_text(base64.b64encode(generated).decode("ascii"), encoding="utf-8")
            if os.name != "nt":
                os.chmod(vault_key_path, 0o600)
        except OSError as exc:
            logger.debug(f"[MasterCrypto] 写入主控保险箱密钥失败: {exc}")
        self._vault_aes_key_cache = generated
        return generated

    def encrypt_vault_secret(self, plain_obj: dict[str, Any]) -> str:
        """使用主控保险箱主密钥静态加密只读连接凭据。"""
        key = self._get_vault_aes_key()
        nonce = secrets.token_bytes(12)
        ct = AESGCM(key).encrypt(nonce, canonical_json_bytes(plain_obj), b"master-vault-v1")
        return json.dumps(
            {
                "n": base64.b64encode(nonce).decode("ascii"),
                "c": base64.b64encode(ct).decode("ascii"),
            },
            separators=(",", ":"),
        )

    def decrypt_vault_secret(self, token_json: str) -> dict[str, Any]:
        """解密主控保险箱中的只读连接凭据。"""
        if not token_json:
            return {}
        obj = json.loads(token_json)
        nonce = base64.b64decode(obj["n"].encode("ascii"))
        ct = base64.b64decode(obj["c"].encode("ascii"))
        plain = AESGCM(self._get_vault_aes_key()).decrypt(nonce, ct, b"master-vault-v1")
        parsed = json.loads(plain.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else {}

    @staticmethod
    def seal_secrets_for_node(
        *,
        node_id: str,
        node_enc_pubkey_b64: str,
        secrets_dict: dict[str, Any],
    ) -> dict[str, str]:
        """使用 X25519 + HKDF-SHA256 + AES-256-GCM 密封只读凭据，仅目标节点私钥可解。"""
        if not secrets_dict or not node_enc_pubkey_b64:
            return {}

        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

        peer_pub = X25519PublicKey.from_public_bytes(base64.b64decode(node_enc_pubkey_b64.encode("ascii")))
        eph_priv = X25519PrivateKey.generate()
        eph_pub_raw = eph_priv.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        shared = eph_priv.exchange(peer_pub)
        aes_key = hkdf_sha256_derive(
            shared,
            length=32,
            salt=node_id.encode("utf-8"),
            info=b"agenthub-v1.8-sealed-secrets",
        )

        nonce = secrets.token_bytes(12)
        aad = node_id.encode("utf-8")
        ct = AESGCM(aes_key).encrypt(nonce, canonical_json_bytes(secrets_dict), aad)
        return {
            "alg": "X25519-HKDF-AES256GCM",
            "eph_pub": base64.b64encode(eph_pub_raw).decode("ascii"),
            "nonce": base64.b64encode(nonce).decode("ascii"),
            "ciphertext": base64.b64encode(ct).decode("ascii"),
        }

    async def issue_policy_bundle(self, node_id: str) -> dict[str, Any]:
        """为指定节点组装并签发 Ed25519 签名 PolicyBundle。"""
        node = await MasterRepository.get_node_by_id(node_id)
        if not node:
            raise ValueError(f"节点不存在: {node_id}")

        now_ts = time.time()
        entitlements = await MasterRepository.list_active_entitlements_with_versions(node_id)

        ent_items: list[dict[str, Any]] = []
        raw_secrets: dict[str, Any] = {}
        for ent in entitlements:
            cap_id = str(ent["cap_id"])
            try:
                sanitized_meta = json.loads(ent.get("sanitized_meta_json") or "{}")
            except json.JSONDecodeError:
                sanitized_meta = {}
            try:
                access_policies = json.loads(ent.get("access_policies_json") or "{}")
            except json.JSONDecodeError:
                access_policies = {}

            ent_items.append(
                {
                    "cap_id": cap_id,
                    "cap_type": ent["cap_type"],
                    "name": ent["name"],
                    "domain": ent["domain"],
                    "version": ent["granted_version"],
                    "oss_object_key": ent.get("oss_object_key") or "",
                    "artifact_sha256": ent.get("artifact_sha256") or "",
                    "artifact_size_bytes": int(ent.get("artifact_size_bytes") or 0),
                    "change_log": str(ent.get("change_log") or ""),
                    "sanitized_meta": sanitized_meta,
                    "access_policies": access_policies,
                }
            )
            if node["status"] == "ACTIVE":
                vault_row = await MasterRepository.get_active_vault_for_cap(cap_id, node_id)
                if vault_row and vault_row.get("encrypted_conn_json"):
                    try:
                        raw_secrets[cap_id] = {
                            "conn_type": vault_row["conn_type"],
                            "secret": self.decrypt_vault_secret(vault_row["encrypted_conn_json"]),
                        }
                    except Exception as exc:
                        logger.warning(f"[MasterCrypto] 解密保险箱凭据失败 cap={cap_id}: {exc}")

        try:
            catalog_scope = json.loads(node.get("catalog_scope_json") or "[]")
        except json.JSONDecodeError:
            catalog_scope = []

        sealed_box = {}
        if node["status"] == "ACTIVE" and raw_secrets and node.get("node_enc_pubkey"):
            sealed_box = self.seal_secrets_for_node(
                node_id=node_id,
                node_enc_pubkey_b64=str(node["node_enc_pubkey"]),
                secrets_dict=raw_secrets,
            )

        raw_lease_hours = int(node.get("lease_ttl_hours") or 72)
        if raw_lease_hours == 72 and int(settings.edge_lease_ttl_seconds) != 259200:
            eff_lease_seconds = int(settings.edge_lease_ttl_seconds)
        else:
            eff_lease_seconds = max(24, min(720, raw_lease_hours)) * 3600

        payload: dict[str, Any] = {
            "node_id": node_id,
            "node_name": node["node_name"],
            "policy_version": int(node.get("policy_version") or 1),
            "issued_at_ts": round(now_ts, 3),
            "lease_ttl_seconds": eff_lease_seconds,
            "status": node["status"],
            "identity": {
                "role": node.get("bound_role") or "guest",
                "scope": parse_scope_input(node.get("bound_scope_json")),
            },
            "market_access": {
                "status": node.get("market_access_status") or "LOCKED",
                "expires_at_ts": node.get("market_access_expires_at"),
                "catalog_scope": catalog_scope,
            },
            "entitlements": ent_items,
            "encrypted_secrets": sealed_box,
        }

        sig_bytes = self._get_master_ed25519_private_key().sign(canonical_json_bytes(payload))
        return {
            "payload": payload,
            "signature": base64.b64encode(sig_bytes).decode("ascii"),
            "master_pubkey": self.get_master_public_key_b64(),
        }


crypto_issuer = CryptoIssuer()

