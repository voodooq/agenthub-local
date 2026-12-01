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
    compose_master_url_with_auth,
    edge_policy_guard,
    get_stable_device_fingerprint,
    parse_master_url_auth,
    strip_url_credentials,
)

router = APIRouter(prefix="/edge", tags=["EdgeClient"])


def _format_master_http_error(status_code: int, raw_text: str) -> str:
    """将反代网关（如 Nginx 401 Basic Auth）或主控错误转为可读中文提示。"""
    detail = raw_text
    try:
        parsed_json = json.loads(raw_text)
        if isinstance(parsed_json, dict) and parsed_json.get("detail"):
            detail = str(parsed_json["detail"])
    except (ValueError, TypeError):
        pass
    if status_code == 401 and ("401 Authorization Required" in raw_text or "<html" in raw_text.lower() or "nginx" in raw_text.lower()):
        return (
            "主控端反向代理返回 401 未授权（检测到 Nginx 启用了网关访问密码）。"
            "请展开下方「反代网关 Basic Auth 认证」填写网关用户名与密码（或直接在地址栏写为 https://用户名:密码@域名）。"
        )
    return detail


async def _post_or_get_master(
    *,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    state = await EdgeRepository.get_edge_state()
    if not state or not state.get("master_base_url") or not state.get("node_id"):
        raise HTTPException(status_code=400, detail="当前客户端尚未激活连接主控端")

    base_url, basic_auth = parse_master_url_auth(str(state["master_base_url"]))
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
        async with httpx.AsyncClient(timeout=15.0, trust_env=False, auth=basic_auth) as client:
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
        raise HTTPException(status_code=resp.status_code, detail=_format_master_http_error(resp.status_code, resp.text))
    return resp.json()


@router.get("/status")
async def get_edge_status() -> dict[str, Any]:
    """获取当前边缘节点门禁评估状态与租约剩余时间。"""
    eval_res = await edge_policy_guard.evaluate_edge_runtime_gate()
    state = await EdgeRepository.get_edge_state()
    data = asdict(eval_res)
    data["master_base_url"] = strip_url_credentials(str(state.get("master_base_url") or "")) if state else ""
    data["agenthub_role"] = settings.agenthub_role
    return {"success": True, "data": data}


@router.post("/activate")
async def connect_and_activate_master(payload: LocalConnectMasterRequest) -> dict[str, Any]:
    """在本地生成双密钥对并向主控端发起激活绑定。"""
    stored_url = compose_master_url_with_auth(
        payload.master_base_url,
        gateway_username=payload.gateway_username,
        gateway_password=payload.gateway_password,
    )
    clean_base_url, basic_auth = parse_master_url_auth(stored_url)
    parsed = urlparse(clean_base_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise HTTPException(status_code=400, detail="主控端地址格式不合法")

    # NOTE: 若本地已绑定其他主控或处于门禁锁定态且未勾选重置重绑，在发起请求前拦下，避免浪费主控一次性激活码
    existing_state = await EdgeRepository.get_edge_state()
    if existing_state and existing_state.get("node_id") and not payload.reset_keystore:
        prev_clean_url = strip_url_credentials(str(existing_state.get("master_base_url") or ""))
        prev_lock = str(existing_state.get("lock_reason") or "")
        if (prev_clean_url and prev_clean_url != clean_base_url) or prev_lock in (
            "CLOCK_ROLLBACK_DETECTED",
            "POLICY_SIGNATURE_INVALID",
            "KEYSTORE_FINGERPRINT_DRIFT",
        ):
            raise HTTPException(
                status_code=409,
                detail="检测到主控切换或本地安全门禁锁定，请勾选「重置本地 Ed25519 + X25519 安全密钥箱并重新绑定」后再提交",
            )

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
        async with httpx.AsyncClient(timeout=15.0, trust_env=False, auth=basic_auth) as client:
            resp = await client.post(f"{clean_base_url}{api_path}", content=body_bytes, headers=headers)
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"无法连接主控端 {clean_base_url}（{exc.__class__.__name__}），请确认地址和端口可达",
        ) from exc

    if resp.status_code >= 400:
        raise HTTPException(status_code=resp.status_code, detail=_format_master_http_error(resp.status_code, resp.text))

    bundle = resp.json()["data"]["policy_bundle"]
    try:
        eval_res = await edge_policy_guard.verify_and_apply_bundle(
            bundle=bundle,
            master_base_url=stored_url,
            fingerprint_hash=fp_hash,
            reset_trust=payload.reset_keystore,
        )
    except ValueError as exc:
        detail_msg = (
            "主控策略签名校验失败：当前本地已绑定其他主控公钥，请勾选「重置本地安全密钥箱并重新绑定」并使用新激活码重试"
            if not payload.reset_keystore
            else f"主控返回策略包签名校验失败 ({exc})"
        )
        raise HTTPException(status_code=409, detail=detail_msg) from exc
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


@router.get("/runbooks")
async def list_local_managed_runbooks() -> dict[str, Any]:
    """查看当前节点已授权挂载的托管对账/运维剧本列表（剥离全部 SSH 私钥明文）。"""
    eval_res = await edge_policy_guard.evaluate_edge_runtime_gate()
    if not eval_res.connected or not eval_res.valid:
        return {"success": True, "data": []}
    runbooks = [
        {
            "cap_id": e.get("cap_id"),
            "name": e.get("name"),
            "version": e.get("version"),
            "domain": e.get("domain"),
            "sanitized_meta": e.get("sanitized_meta") or {},
        }
        for e in (eval_res.entitlements or [])
        if str(e.get("cap_type") or "") == "runbook"
    ]
    return {"success": True, "data": runbooks}


@router.post("/runbooks/{cap_id}/execute")
async def execute_local_managed_runbook(cap_id: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """手动触发指定已授权 Runbook。"""
    from ...schema.access_control import CallerIdentity
    from ...service.edge.runbook_runner import runbook_runner

    eval_res = await edge_policy_guard.evaluate_edge_runtime_gate()
    if not eval_res.connected or not eval_res.valid:
        raise HTTPException(status_code=403, detail=eval_res.lock_reason or "EDGE_GATE_LOCKED")

    ent = next((e for e in (eval_res.entitlements or []) if str(e.get("cap_id") or "") == cap_id), None)
    if not ent or str(ent.get("cap_type") or "") != "runbook":
        raise HTTPException(status_code=404, detail="RUNBOOK_NOT_FOUND")

    meta = ent.get("sanitized_meta") or {}
    kind = str(meta.get("runbook_kind") or "")
    if kind == "reconcile":
        res = await runbook_runner.execute_reconcile_runbook(cap_id, trigger_type="manual")
        return {"success": bool(res.get("success")), "data": res}

    caller = CallerIdentity(
        channel="web_ui",
        role=eval_res.identity_role,
        scope=eval_res.identity_scope or {},
        caller_id="local_web",
    )
    res = await runbook_runner.execute_ssh_ops_runbook(
        cap_id,
        caller=caller,
        params=(payload or {}).get("params") if isinstance(payload, dict) else {},
        link_id="web_ui",
        chat_id="web_ui",
    )
    return {"success": bool(res.get("success")), "data": res}


@router.post("/market/apply")
async def local_subscribe_capability(payload: LocalCapSubscribeRequest) -> dict[str, Any]:
    return await _post_or_get_master(
        method="POST",
        path="/api/v1/master/edge/market/apply",
        payload={"cap_id": payload.cap_id, "reason": payload.reason},
    )

