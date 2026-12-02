"""
主控端双域鉴权与防重放守卫（EdgeAuthGuard）。
职责：
1. 为 /api/v1/master/edge/* 提供 Ed25519 节点请求验签（含 ±300s 时间窗与单 Worker 有界 NonceTTLCache 防重放）；
2. 为 /api/v1/master/edge/activate 提供私钥持有证明（PoP）验签与 Nonce 防重放；
3. 为 /api/v1/master/admin/* 提供本机 X-Access-Token 或高强度 MASTER_ADMIN_TOKEN 鉴权。
"""
from __future__ import annotations

import base64
import hashlib
import secrets
import threading
import time
from collections import OrderedDict
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import HTTPException, Request

from ...core.config import (
    is_edge_client_enabled,
    is_master_control_enabled,
    normalize_agenthub_role,
    settings,
)
from ...repository.master_repository import MasterRepository


class NonceTTLCache:
    """单进程异步 Uvicorn (--workers 1) 内存有界防重放 Nonce 缓存。"""

    def __init__(self, ttl_seconds: float = 600.0, max_entries: int = 50000) -> None:
        self._ttl = float(ttl_seconds)
        self._max_entries = int(max_entries)
        self._items: OrderedDict[tuple[str, str], float] = OrderedDict()
        self._lock = threading.Lock()

    def _evict_expired_locked(self, now_mono: float) -> None:
        while self._items:
            _, exp_ts = next(iter(self._items.items()))
            if exp_ts <= now_mono or len(self._items) > self._max_entries:
                self._items.popitem(last=False)
            else:
                break

    def check_and_record(self, namespace: str, nonce: str) -> bool:
        """若 (namespace, nonce) 未出现且未过期则登记并返回 True；重复返回 False。"""
        now_mono = time.monotonic()
        key = (namespace, nonce)
        with self._lock:
            self._evict_expired_locked(now_mono)
            exp = self._items.get(key)
            if exp is not None and exp > now_mono:
                return False
            self._items[key] = now_mono + self._ttl
            self._items.move_to_end(key, last=True)
            if len(self._items) > self._max_entries:
                self._items.popitem(last=False)
            return True

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


edge_nonce_cache = NonceTTLCache(ttl_seconds=600.0, max_entries=50000)


def _verify_ed25519_http_signature_digest(
    *,
    pubkey_b64: str,
    method: str,
    path: str,
    ts_header: str,
    nonce_header: str,
    sig_header: str,
    body_sha: str,
) -> None:
    """基于已知消息体 SHA-256 摘要校验 Ed25519 HTTP 签名与时间窗。"""
    if not ts_header or not nonce_header or not sig_header or not pubkey_b64 or not body_sha:
        raise HTTPException(status_code=401, detail="EDGE_AUTH_HEADERS_MISSING")

    try:
        req_ts = float(ts_header)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail="EDGE_TIMESTAMP_INVALID") from exc

    if abs(time.time() - req_ts) > 300.0:
        raise HTTPException(status_code=401, detail="EDGE_TIMESTAMP_EXPIRED")

    signing_str = f"{method.upper()}\n{path}\n{ts_header}\n{nonce_header}\n{body_sha.lower()}".encode("utf-8")
    try:
        pub = Ed25519PublicKey.from_public_bytes(base64.b64decode(pubkey_b64.encode("ascii")))
        sig = base64.b64decode(sig_header.encode("ascii"))
        pub.verify(sig, signing_str)
    except (InvalidSignature, ValueError, TypeError) as exc:
        raise HTTPException(status_code=401, detail="EDGE_SIGNATURE_INVALID") from exc


def _verify_ed25519_http_signature(
    *,
    pubkey_b64: str,
    method: str,
    path: str,
    ts_header: str,
    nonce_header: str,
    sig_header: str,
    body_bytes: bytes,
) -> None:
    body_sha = hashlib.sha256(body_bytes).hexdigest()
    _verify_ed25519_http_signature_digest(
        pubkey_b64=pubkey_b64,
        method=method,
        path=path,
        ts_header=ts_header,
        nonce_header=nonce_header,
        sig_header=sig_header,
        body_sha=body_sha,
    )


async def verify_edge_stream_request(request: Request) -> tuple[dict[str, Any], str]:
    """流式大文件上传专用 Ed25519 签名守卫（先验 X-Content-SHA256 签名，避免把百 MB 流读入内存）。"""
    node_id = (request.headers.get("x-node-id") or "").strip()
    ts_header = (request.headers.get("x-timestamp") or "").strip()
    nonce_header = (request.headers.get("x-nonce") or "").strip()
    sig_header = (request.headers.get("x-signature") or "").strip()
    body_sha = (request.headers.get("x-content-sha256") or "").strip().lower()

    if not node_id:
        raise HTTPException(status_code=401, detail="EDGE_NODE_ID_MISSING")
    if len(body_sha) != 64:
        raise HTTPException(status_code=400, detail="X_CONTENT_SHA256_REQUIRED")

    node = await MasterRepository.get_node_by_id(node_id)
    if not node or not node.get("node_sign_pubkey"):
        raise HTTPException(status_code=401, detail="EDGE_NODE_UNKNOWN")

    _verify_ed25519_http_signature_digest(
        pubkey_b64=str(node["node_sign_pubkey"]),
        method=request.method,
        path=request.url.path,
        ts_header=ts_header,
        nonce_header=nonce_header,
        sig_header=sig_header,
        body_sha=body_sha,
    )
    if not edge_nonce_cache.check_and_record(node_id, nonce_header):
        raise HTTPException(status_code=401, detail="NONCE_REPLAY_DETECTED")
    return node, body_sha


async def verify_activate_pop_signature(request: Request, pubkey_b64: str) -> None:
    """校验节点激活请求的 Ed25519 私钥持有证明（PoP）与 Nonce 防重放。"""
    body_bytes = await request.body()
    ts_header = (request.headers.get("x-timestamp") or "").strip()
    nonce_header = (request.headers.get("x-nonce") or "").strip()
    sig_header = (request.headers.get("x-signature") or "").strip()

    _verify_ed25519_http_signature(
        pubkey_b64=pubkey_b64,
        method=request.method,
        path=request.url.path,
        ts_header=ts_header,
        nonce_header=nonce_header,
        sig_header=sig_header,
        body_bytes=body_bytes,
    )
    if not edge_nonce_cache.check_and_record("__activate__", nonce_header):
        raise HTTPException(status_code=401, detail="NONCE_REPLAY_DETECTED")


async def verify_edge_node_request(request: Request) -> dict[str, Any]:
    """校验边缘节点已绑定请求的 Ed25519 签名、时间窗与 Nonce 防重放。"""
    node_id = (request.headers.get("x-node-id") or "").strip()
    ts_header = (request.headers.get("x-timestamp") or "").strip()
    nonce_header = (request.headers.get("x-nonce") or "").strip()
    sig_header = (request.headers.get("x-signature") or "").strip()

    if not node_id:
        raise HTTPException(status_code=401, detail="EDGE_NODE_ID_MISSING")

    node = await MasterRepository.get_node_by_id(node_id)
    if not node or not node.get("node_sign_pubkey"):
        raise HTTPException(status_code=401, detail="EDGE_NODE_UNKNOWN")

    body_bytes = await request.body()
    _verify_ed25519_http_signature(
        pubkey_b64=str(node["node_sign_pubkey"]),
        method=request.method,
        path=request.url.path,
        ts_header=ts_header,
        nonce_header=nonce_header,
        sig_header=sig_header,
        body_bytes=body_bytes,
    )
    if not edge_nonce_cache.check_and_record(node_id, nonce_header):
        raise HTTPException(status_code=401, detail="NONCE_REPLAY_DETECTED")
    return node


async def verify_master_admin_access(request: Request) -> str:
    """校验主控管理员权限（支持独立 X-Master-Admin-Token / Bearer MASTER_ADMIN_TOKEN 与本机 X-Access-Token）。"""
    configured_admin_tok = (settings.master_admin_token or "").strip()
    custom_admin_tok = (request.headers.get("x-master-admin-token") or "").strip()
    if custom_admin_tok:
        if configured_admin_tok and secrets.compare_digest(custom_admin_tok, configured_admin_tok):
            return "remote_master_admin"
        raise HTTPException(status_code=403, detail="MASTER_ADMIN_FORBIDDEN")

    auth_header = (request.headers.get("authorization") or "").strip()
    if configured_admin_tok and auth_header.lower().startswith("bearer "):
        candidate = auth_header[7:].strip()
        if candidate and secrets.compare_digest(candidate, configured_admin_tok):
            return "remote_master_admin"
        raise HTTPException(status_code=403, detail="MASTER_ADMIN_FORBIDDEN")

    local_tok = (request.headers.get("x-access-token") or request.query_params.get("token") or "").strip()
    if settings.access_token and local_tok and secrets.compare_digest(local_tok, settings.access_token):
        return "local_master_admin"
    raise HTTPException(status_code=403, detail="MASTER_ADMIN_FORBIDDEN")


async def require_master_role_enabled() -> str:
    """校验当前实例角色是否启用主控端服务（仅 master / hybrid 放行）。"""
    role = normalize_agenthub_role(settings.agenthub_role)
    if not is_master_control_enabled(role):
        raise HTTPException(
            status_code=403,
            detail=f"MASTER_ROLE_DISABLED: 当前节点运行角色为 {role}，未启用主控管理与控制面服务。",
        )
    return role


async def verify_master_admin_role_and_access(request: Request) -> str:
    """先验证实例角色支持主控管理，再校验管理员访问令牌。"""
    await require_master_role_enabled()
    return await verify_master_admin_access(request)


async def require_edge_role_enabled() -> str:
    """校验当前实例角色是否具备边缘客户端能力（纯 master 禁止作为边缘端接入）。"""
    role = normalize_agenthub_role(settings.agenthub_role)
    if not is_edge_client_enabled(role):
        raise HTTPException(
            status_code=403,
            detail="EDGE_ROLE_DISABLED_ON_MASTER: 当前节点处于纯主控模式（master），不可作为边缘客户端接入或推送。",
        )
    return role

