"""
边缘客户端本地管理 API 路由（/api/v1/edge/*）。
供客户端前端工作台查询租约门禁状态、连接主控激活、触发立即心跳与转发能力市场申请。
"""
from __future__ import annotations

import json
from dataclasses import asdict
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, HTTPException

from ...core.config import settings
from ...repository.edge_repository import EdgeRepository
from ...schema.master_edge_schema import (
    LocalCapSubscribeRequest,
    LocalConnectMasterRequest,
    LocalMarketApplyRequest,
)
from ...service.edge.policy_guard import (
    KeystoreDriftError,
    edge_policy_guard,
    get_stable_device_fingerprint,
)

router = APIRouter(prefix="/edge", tags=["EdgeClient"])


async def _post_or_get_master(
    *,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    state = await EdgeRepository.get_edge_state()
    if not state or not state.get("master_base_url") or not state.get("node_id"):
        raise HTTPException(status_code=400, detail="当前客户端尚未激活连接主控端")

    base_url = str(state["master_base_url"]).rstrip("/")
    node_id = str(state["node_id"])
    body_bytes = (
        json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        if payload is not None
        else b""
    )
    try:
        headers = edge_policy_guard.build_signed_edge_headers(
            node_id=node_id,
            method=method,
            path=path,
            body_bytes=body_bytes,
        )
    except KeystoreDriftError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    if payload is not None:
        headers["Content-Type"] = "application/json"

    try:
        async with httpx.AsyncClient(timeout=15.0, trust_env=False) as client:
            resp = await client.request(
                method=method,
                url=f"{base_url}{path}",
                content=body_bytes if method != "GET" else None,
                headers=headers,
            )
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"主控端不可达（{exc.__class__.__name__}: {base_url}），当前保持本地离线租约状态",
        ) from exc
    if resp.status_code >= 400:
        detail = resp.text
        try:
            detail = str(resp.json().get("detail") or detail)
        except ValueError:
            pass
        raise HTTPException(status_code=resp.status_code, detail=detail)
    return resp.json()


@router.get("/status")
async def get_edge_status() -> dict[str, Any]:
    """获取当前边缘节点门禁评估状态与租约剩余时间。"""
    eval_res = await edge_policy_guard.evaluate_edge_runtime_gate()
    state = await EdgeRepository.get_edge_state()
    data = asdict(eval_res)
    data["master_base_url"] = str(state.get("master_base_url") or "") if state else ""
    data["agenthub_role"] = settings.agenthub_role
    return {"success": True, "data": data}


@router.post("/activate")
async def connect_and_activate_master(payload: LocalConnectMasterRequest) -> dict[str, Any]:
    """在本地生成双密钥对并向主控端发起激活绑定。"""
    base_url = payload.master_base_url.strip().rstrip("/")
    parsed = urlparse(base_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise HTTPException(status_code=400, detail="主控端地址格式不合法")

    fp_hash = get_stable_device_fingerprint()
    try:
        ks = edge_policy_guard.load_or_create_keystore(
            fingerprint_hash=fp_hash,
            reset=payload.reset_keystore,
        )
    except KeystoreDriftError as exc:
        raise HTTPException(status_code=409, detail="KEYSTORE_FINGERPRINT_DRIFT") from exc

    req_body = {
        "activation_token": payload.activation_token.strip(),
        "device_fingerprint_hash": fp_hash,
        "node_sign_pubkey_b64": ks["sign_pub_b64"],
        "node_enc_pubkey_b64": ks["enc_pub_b64"],
        "client_version": settings.app_version,
    }
    body_bytes = json.dumps(req_body, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    api_path = "/api/v1/master/edge/activate"
    headers = edge_policy_guard.build_signed_edge_headers(
        node_id="pending_activate",
        method="POST",
        path=api_path,
        body_bytes=body_bytes,
        fingerprint_hash=fp_hash,
    )
    headers["Content-Type"] = "application/json"

    try:
        async with httpx.AsyncClient(timeout=15.0, trust_env=False) as client:
            resp = await client.post(f"{base_url}{api_path}", content=body_bytes, headers=headers)
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"无法连接主控端 {base_url}（{exc.__class__.__name__}），请确认地址和端口可达",
        ) from exc

    if resp.status_code >= 400:
        detail = resp.text
        try:
            detail = str(resp.json().get("detail") or detail)
        except ValueError:
            pass
        raise HTTPException(status_code=resp.status_code, detail=detail)

    bundle = resp.json()["data"]["policy_bundle"]
    eval_res = await edge_policy_guard.verify_and_apply_bundle(
        bundle=bundle,
        master_base_url=base_url,
        fingerprint_hash=fp_hash,
    )
    return {"success": True, "data": asdict(eval_res)}


@router.post("/heartbeat-now")
async def trigger_edge_heartbeat_now() -> dict[str, Any]:
    """手动立即向主控发起一次心跳以拉取最新策略包或接收熔断状态。"""
    eval_cur = await edge_policy_guard.evaluate_edge_runtime_gate()
    if not eval_cur.connected:
        raise HTTPException(status_code=400, detail="当前尚未连接主控端")

    fp_hash = get_stable_device_fingerprint()
    try:
        res = await _post_or_get_master(
            method="POST",
            path="/api/v1/master/edge/heartbeat",
            payload={
                "device_fingerprint_hash": fp_hash,
                "client_version": settings.app_version,
                "policy_version": eval_cur.policy_version,
            },
        )
    except HTTPException as exc:
        if exc.status_code == 503:
            return {
                "success": False,
                "offline": True,
                "action": "OFFLINE_LEASE_AUTONOMOUS",
                "detail": exc.detail,
                "data": asdict(eval_cur),
            }
        raise
    hb_data = res.get("data") or {}
    action = hb_data.get("action")
    if action == "UPDATE_POLICY" and hb_data.get("policy_bundle"):
        eval_new = await edge_policy_guard.verify_and_apply_bundle(
            bundle=hb_data["policy_bundle"],
            fingerprint_hash=fp_hash,
        )
        return {"success": True, "action": action, "data": asdict(eval_new)}
    if action in ("SUSPEND", "REVOKE"):
        lock_code = f"NODE_{hb_data.get('status') or action}"
        await EdgeRepository.set_lock_reason(lock_code, wipe_secrets=True)
        eval_locked = await edge_policy_guard.evaluate_edge_runtime_gate()
        return {"success": True, "action": action, "data": asdict(eval_locked)}

    return {"success": True, "action": action or "NOOP", "data": asdict(eval_cur)}


@router.post("/market/access-request")
async def local_apply_market_access(payload: LocalMarketApplyRequest) -> dict[str, Any]:
    fp_hash = get_stable_device_fingerprint()
    res = await _post_or_get_master(
        method="POST",
        path="/api/v1/master/edge/market/access-request",
        payload={
            "device_fingerprint_hash": fp_hash,
            "client_version": settings.app_version,
            "reason": payload.reason,
        },
    )
    return res


@router.get("/market/catalog")
async def local_get_market_catalog() -> dict[str, Any]:
    return await _post_or_get_master(method="GET", path="/api/v1/master/edge/market/catalog")


@router.post("/market/apply")
async def local_subscribe_capability(payload: LocalCapSubscribeRequest) -> dict[str, Any]:
    return await _post_or_get_master(
        method="POST",
        path="/api/v1/master/edge/market/apply",
        payload={"cap_id": payload.cap_id, "reason": payload.reason},
    )

