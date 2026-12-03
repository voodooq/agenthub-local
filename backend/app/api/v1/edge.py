"""
边缘客户端本地管理 API 路由（/api/v1/edge/*）。
供客户端前端工作台查询租约门禁状态、连接主控激活、触发立即心跳与转发能力市场申请。
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import asdict
from typing import Any, Awaitable, Callable
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse

from ...core.cap_id_utils import resolve_cap_id
from ...core.config import normalize_agenthub_role, settings
from ...core.logging_config import logger
from ...core.proxy_helper import build_master_httpx_kwargs, strip_proxy_from_httpx_kwargs
from ...repository.edge_repository import EdgeRepository
from ...repository.master_repository import bump_semver_patch, compare_semver, max_semver
from ...schema.master_edge_schema import (
    EdgeCapabilityFeedbackRequest,
    LocalCapSubscribeRequest,
    LocalConnectMasterRequest,
    LocalDistillDescriptionRequest,
    LocalMarketApplyRequest,
    LocalPublishPreviewRequest,
    LocalPublishPushRequest,
)
from ...service.master.edge_auth_guard import require_edge_role_enabled
from ...service.edge.policy_guard import (
    KeystoreDriftError,
    compose_master_url_with_auth,
    edge_policy_guard,
    get_stable_device_fingerprint,
    parse_master_url_auth,
    strip_url_credentials,
)

router = APIRouter(
    prefix="/edge",
    tags=["EdgeClient"],
    dependencies=[Depends(require_edge_role_enabled)],
)


def _build_master_card_description(
    raw_desc: str,
    meta: dict[str, Any],
    *,
    max_card_len: int = 980,
) -> str:
    """将长业务介绍完整保留在 sanitized_meta 中，同时为外层能力卡片生成 <= 1000 字摘要以兼容各版本主控。"""
    clean_desc = (raw_desc or "").strip()
    if len(clean_desc) <= max_card_len:
        return clean_desc
    if len(str(meta.get("description") or "")) < len(clean_desc):
        meta["description"] = clean_desc
    meta.setdefault("full_description", clean_desc)
    return f"{clean_desc[:max_card_len - 3].rstrip()}..."


def _truncate_change_log(raw_log: str, *, max_len: int = 480) -> str:
    clean_log = (raw_log or "").strip()
    if len(clean_log) <= max_len:
        return clean_log
    return f"{clean_log[:max_len - 3].rstrip()}..."


def _format_master_http_error(status_code: int, raw_text: str) -> str:
    """将反代网关（如 Nginx 401 Basic Auth）、422 校验错误或主控旧版本 404 HTML 转为可读中文提示。"""
    detail = raw_text
    try:
        parsed_json = json.loads(raw_text)
        if isinstance(parsed_json, dict) and parsed_json.get("detail") is not None:
            raw_detail = parsed_json["detail"]
            if isinstance(raw_detail, list) and raw_detail:
                parts: list[str] = []
                for err in raw_detail[:4]:
                    if isinstance(err, dict):
                        loc = ".".join(str(p) for p in (err.get("loc") or []))
                        msg = str(err.get("msg") or "校验失败")
                        parts.append(f"{loc}: {msg}" if loc else msg)
                    else:
                        parts.append(str(err))
                detail = f"参数校验未通过（{'; '.join(parts)}）"
            else:
                detail = str(raw_detail)
    except (ValueError, TypeError):
        pass
    lowered = raw_text.lower()
    is_html = "<!doctype html" in lowered or "<html" in lowered
    if status_code == 401 and ("401 authorization required" in lowered or is_html or "nginx" in lowered):
        return (
            "主控端反向代理返回 401 未授权（检测到 Nginx 启用了网关访问密码）。"
            "请展开下方「反代网关 Basic Auth 认证」填写网关用户名与密码（或直接在地址栏写为 https://用户名:密码@域名）。"
        )
    if status_code == 404 and (is_html or detail.strip() in ("Not Found", "")):
        return (
            "远程主控端返回 404 接口不存在：当前主控端版本可能尚未升级至 v1.8.9 或以上版本，"
            "请先在 Linux 服务端网页完成版本更新与重启后再试。"
        )
    if is_html:
        return f"远程主控端返回异常网页响应 (HTTP {status_code})，请确认主控服务状态与版本是否正常。"
    code_upper = detail.strip().upper()
    if code_upper == "INVALID_CAP_ID":
        return (
            "能力 ID 格式无效 (INVALID_CAP_ID)：仅支持英文字母、数字、点(.)、下划线(_)和连字符(-)，"
            "不能包含中文、空格或 '..'，且长度不超过 64 字符。"
        )
    if code_upper == "INVALID_VERSION":
        return "版本号格式无效 (INVALID_VERSION)：仅支持英文字母、数字、点(.)、下划线(_)和连字符(-)。"
    return detail


async def _send_master_request_with_proxy_fallback(
    *,
    method: str,
    url: str,
    headers: dict[str, str],
    content: Any = None,
    content_factory: Callable[[], Any] | None = None,
    auth: Any = None,
    timeout: float = 25.0,
) -> httpx.Response:
    """向主控端发送 HTTP 请求；若命中代理故障或代理阻断连接，自动降级为无代理直连重试。"""
    kw = build_master_httpx_kwargs(url, timeout=timeout, connect_timeout=20.0, auth=auth)

    async def _dispatch(client_kw: dict[str, Any]) -> httpx.Response:
        body = content_factory() if content_factory is not None else content
        async with httpx.AsyncClient(**client_kw) as client:
            upper_method = method.upper()
            if upper_method == "POST":
                return await client.post(url, headers=headers, content=body)
            if upper_method == "GET":
                return await client.get(url, headers=headers)
            return await client.request(method=method, url=url, content=body, headers=headers)

    try:
        return await _dispatch(kw)
    except (httpx.ProxyError, httpx.ConnectError) as exc:
        if "proxy" not in kw:
            raise
        logger.warning(f"[EdgeClient] 通过代理连接主控失败 ({exc.__class__.__name__})，自动降级直连: {url}")
        direct_kw = strip_proxy_from_httpx_kwargs(kw)
        return await _dispatch(direct_kw)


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
        resp = await _send_master_request_with_proxy_fallback(
            method=method,
            url=f"{base_url}{path}",
            content=body_bytes if method != "GET" else None,
            headers=headers,
            auth=basic_auth,
            timeout=25.0,
        )
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"主控端不可达（{exc.__class__.__name__}: {base_url}），当前保持本地离线租约状态",
        ) from exc
    if resp.status_code >= 400:
        raise HTTPException(status_code=resp.status_code, detail=_format_master_http_error(resp.status_code, resp.text))
    return resp.json()


def _summarize_local_entitlement_updates(
    entitlements: list[dict[str, Any]] | None,
    installed_rows: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """基于本地有效 PolicyBundle 授权列表汇总待安装/可更新能力清单（零远程请求）。"""
    from ...service.edge.capability_installer import capability_installer

    ents = list(entitlements or [])
    ent_map: dict[str, dict[str, Any]] = {
        str(e.get("cap_id") or "").strip(): e
        for e in ents
        if str(e.get("cap_id") or "").strip()
    }
    inst_map: dict[str, dict[str, Any]] = {
        str(r.get("cap_id") or "").strip(): r
        for r in (installed_rows or [])
        if str(r.get("status") or "") == "ACTIVE"
    }
    bundled_ids = capability_installer._collect_bundled_cap_ids(ents)

    pending_install_count = 0
    update_available_count = 0
    updatable_capabilities: list[dict[str, Any]] = []

    for cid, ent in ent_map.items():
        # 若该能力属于某专家捆绑子组件，则归入顶层专家卡片统一检查与提醒
        if cid in bundled_ids and str(ent.get("cap_type") or "") != "expert":
            continue
        target_ver = str(ent.get("version") or "").strip()
        inst_row = inst_map.get(cid)
        installed_ver = str(inst_row.get("installed_version") or "").strip() if inst_row else ""

        if not inst_row:
            pending_install_count += 1
            continue

        self_changed = bool(target_ver and installed_ver and installed_ver != target_ver)
        dep_changed = False
        meta = ent.get("sanitized_meta") if isinstance(ent.get("sanitized_meta"), dict) else {}
        deps = meta.get("dependencies") if isinstance(meta.get("dependencies"), list) else []
        for dep in deps:
            dep_id = str(dep.get("cap_id") if isinstance(dep, dict) else dep).strip()
            if not dep_id or dep_id == cid:
                continue
            dep_ent = ent_map.get(dep_id)
            if not dep_ent:
                continue
            dep_target = str(dep_ent.get("version") or "").strip()
            dep_inst = inst_map.get(dep_id)
            dep_inst_ver = str(dep_inst.get("installed_version") or "").strip() if dep_inst else ""
            if dep_target and dep_target != dep_inst_ver:
                dep_changed = True
                break

        if self_changed or dep_changed:
            pending_install_count += 1
            update_available_count += 1
            updatable_capabilities.append(
                {
                    "cap_id": cid,
                    "name": str(ent.get("name") or cid),
                    "cap_type": str(ent.get("cap_type") or ""),
                    "installed_version": installed_ver,
                    "target_version": target_ver or installed_ver,
                }
            )

    return {
        "pending_install_count": pending_install_count,
        "update_available_count": update_available_count,
        "updatable_capabilities": updatable_capabilities,
    }


async def _fetch_master_publisher_version_snapshot() -> dict[str, dict[str, str]]:
    """尝试查询当前主控线上版本与全历史水位线（用于向导推荐递增版本号，离线/未绑定返回空）。"""
    try:
        state = await EdgeRepository.get_edge_state()
        if not state or not state.get("node_id") or not state.get("master_base_url"):
            return {}
        res = await _post_or_get_master(method="GET", path="/api/v1/master/edge/publisher/capabilities")
        data = dict(res.get("data") or {}) if isinstance(res, dict) else {}
    except Exception:
        return {}

    snap: dict[str, dict[str, str]] = {}
    raw_watermarks = data.get("version_watermarks") if isinstance(data.get("version_watermarks"), dict) else {}
    for wm_cid, wm_ver in raw_watermarks.items():
        clean_cid = str(wm_cid or "").strip()
        clean_wm = str(wm_ver or "").strip()
        if clean_cid and clean_wm:
            snap[clean_cid] = {
                "published_version": "",
                "watermark": clean_wm,
                "status": "",
            }

    for item in data.get("items") or []:
        if not isinstance(item, dict):
            continue
        cid = str(item.get("cap_id") or "").strip()
        if not cid:
            continue
        pub_ver = str(item.get("published_version") or "").strip()
        draft_ver = str(item.get("latest_draft_version") or "").strip()
        vers = [str(v.get("version") or "").strip() for v in (item.get("versions") or []) if isinstance(v, dict)]
        wm = max_semver(
            [
                snap.get(cid, {}).get("watermark", ""),
                str(item.get("version_watermark") or ""),
                pub_ver,
                draft_ver,
                *vers,
            ]
        )
        snap[cid] = {
            "published_version": pub_ver,
            "watermark": wm,
            "status": str(item.get("status") or ""),
        }
    return snap


@router.get("/status")
async def get_edge_status() -> dict[str, Any]:
    """获取当前边缘节点门禁评估状态与租约剩余时间。"""
    eval_res = await edge_policy_guard.evaluate_edge_runtime_gate()
    state = await EdgeRepository.get_edge_state()
    data = asdict(eval_res)
    data["master_base_url"] = strip_url_credentials(str(state.get("master_base_url") or "")) if state else ""
    data["agenthub_role"] = normalize_agenthub_role(settings.agenthub_role)
    if eval_res.connected and eval_res.valid and eval_res.market_status == "APPROVED":
        installed_rows = await EdgeRepository.list_installed_capabilities()
        summary = _summarize_local_entitlement_updates(eval_res.entitlements, installed_rows)
        data.update(summary)
    else:
        data["pending_install_count"] = 0
        data["update_available_count"] = 0
        data["updatable_capabilities"] = []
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
    prev_node_id = str(existing_state.get("node_id") or "").strip() if existing_state else ""
    if existing_state and prev_node_id and not payload.reset_keystore:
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
        ks, ks_is_staged = edge_policy_guard.prepare_activation_keystore(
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
        keystore_override=ks,
    )
    headers["Content-Type"] = "application/json"

    try:
        resp = await _send_master_request_with_proxy_fallback(
            method="POST",
            url=f"{clean_base_url}{api_path}",
            content=body_bytes,
            headers=headers,
            auth=basic_auth,
            timeout=25.0,
        )
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"无法连接主控端 {clean_base_url}（{exc.__class__.__name__}），请确认地址和端口可达",
        ) from exc

    if resp.status_code >= 400:
        raise HTTPException(status_code=resp.status_code, detail=_format_master_http_error(resp.status_code, resp.text))

    act_data = resp.json()["data"]
    bundle = act_data["policy_bundle"]
    audit_anchor = act_data.get("audit_anchor") if isinstance(act_data.get("audit_anchor"), dict) else {}
    target_node_id = str(act_data.get("node_id") or (bundle.get("payload") or {}).get("node_id") or "")
    is_cross_node = bool(prev_node_id and target_node_id and prev_node_id != target_node_id)
    is_same_node_rebind = bool(prev_node_id and target_node_id and prev_node_id == target_node_id)
    is_rebind = bool(act_data.get("is_rebind")) or is_same_node_rebind

    try:
        eval_res = await edge_policy_guard.verify_and_apply_bundle(
            bundle=bundle,
            master_base_url=stored_url,
            fingerprint_hash=fp_hash,
            reset_trust=payload.reset_keystore,
            clear_telemetry_queue=is_cross_node,
            keystore_override=ks,
        )
    except ValueError as exc:
        detail_msg = (
            "主控策略签名校验失败：当前本地已绑定其他主控公钥，请勾选「重置本地安全密钥箱并重新绑定」并使用新激活码重试"
            if not payload.reset_keystore
            else f"主控返回策略包签名校验失败 ({exc})"
        )
        raise HTTPException(status_code=409, detail=detail_msg) from exc

    # 主控激活响应与策略验签全部成功后，再将暂存密钥箱原子写入磁盘（防输错激活码破坏现有密钥箱）
    if ks_is_staged:
        edge_policy_guard.persist_keystore_data(ks, fingerprint_hash=fp_hash)

    from ...service.edge.capability_installer import capability_installer
    from ...service.edge.telemetry_flusher import telemetry_flusher

    reconcile_summary: dict[str, Any] = {}
    if is_cross_node:
        # 切换绑定到不同节点时清理所有旧节点托管资产缓存，避免串权残留
        await capability_installer.sync_policy_state_only([])
        reconcile_summary = await capability_installer.sync_policy_state_only(eval_res.entitlements)
    else:
        await telemetry_flusher.align_audit_anchor_after_rebind(
            server_last_seq=int(audit_anchor.get("last_seq") or 0),
            server_last_hash=str(audit_anchor.get("last_hash") or ""),
        )
        if is_rebind:
            await telemetry_flusher.record_edge_audit(
                level="L2",
                event_type="NODE_REBOUND",
                summary={
                    "prev_node_id": prev_node_id or eval_res.node_id,
                    "new_node_id": eval_res.node_id,
                    "reset_keystore": payload.reset_keystore,
                },
            )
            reconcile_summary = await capability_installer.reconcile_on_rebind(
                eval_res.entitlements,
                verify_physical_files=True,
            )
        else:
            reconcile_summary = await capability_installer.sync_policy_state_only(eval_res.entitlements)

    out_data = asdict(eval_res)
    out_data["is_rebind"] = is_rebind
    out_data["reconcile_summary"] = reconcile_summary
    return {"success": True, "data": out_data}


@router.post("/heartbeat-now")
async def trigger_edge_heartbeat_now() -> dict[str, Any]:
    """手动立即向主控发起一次心跳与租约续签，拉取最新策略包或接收熔断状态。"""
    eval_cur = await edge_policy_guard.evaluate_edge_runtime_gate()
    if not eval_cur.connected:
        raise HTTPException(status_code=400, detail="当前尚未连接主控端")

    from ...service.edge.heartbeat_agent import collect_edge_activity_snapshot

    state = await EdgeRepository.get_edge_state()
    raw_master_url = str((state or {}).get("master_base_url") or "")
    fp_hash = get_stable_device_fingerprint()
    active_sessions_count, current_activity_type = await collect_edge_activity_snapshot()
    try:
        res = await _post_or_get_master(
            method="POST",
            path="/api/v1/master/edge/heartbeat",
            payload={
                "device_fingerprint_hash": fp_hash,
                "client_version": settings.app_version,
                "policy_version": eval_cur.policy_version,
                "active_sessions_count": active_sessions_count,
                "current_activity_type": current_activity_type,
                "renew_lease": True,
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
    if action in ("UPDATE_POLICY", "RENEW_LEASE") and hb_data.get("policy_bundle"):
        eval_new = await edge_policy_guard.verify_and_apply_bundle(
            bundle=hb_data["policy_bundle"],
            master_base_url=raw_master_url,
            fingerprint_hash=fp_hash,
        )
        if eval_new.valid:
            try:
                from ...service.edge.capability_installer import capability_installer

                # 手动同步策略时同步吊销/运行态安全边界，具体资产下载安装由前端显式点击触发并展示进度
                await capability_installer.sync_policy_state_only(eval_new.entitlements)
            except Exception:
                pass
        return {"success": True, "action": action, "data": asdict(eval_new)}
    if action in ("SUSPEND", "REVOKE"):
        lock_code = f"NODE_{hb_data.get('status') or action}"
        await EdgeRepository.set_lock_reason(lock_code, wipe_secrets=True)
        eval_locked = await edge_policy_guard.evaluate_edge_runtime_gate()
        return {"success": True, "action": action, "data": asdict(eval_locked)}

    try:
        from ...service.edge.telemetry_flusher import telemetry_flusher

        await telemetry_flusher.flush_pending_batch(limit=100)
    except Exception:
        pass
    out: dict[str, Any] = {"success": True, "action": action or "NOOP", "data": asdict(eval_cur)}
    if hb_data.get("lease_cooldown_remaining_seconds"):
        out["lease_cooldown_remaining_seconds"] = hb_data["lease_cooldown_remaining_seconds"]
    return out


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
    res = await _post_or_get_master(method="GET", path="/api/v1/master/edge/market/catalog")
    items = list(res.get("data") or [])
    eval_cur = await edge_policy_guard.evaluate_edge_runtime_gate()
    ent_map = {
        str(e.get("cap_id") or "").strip(): e
        for e in (eval_cur.entitlements or [])
        if str(e.get("cap_id") or "").strip()
    }
    installed_rows = await EdgeRepository.list_installed_capabilities()
    inst_map = {
        str(row.get("cap_id") or "").strip(): row
        for row in installed_rows
        if str(row.get("status") or "") == "ACTIVE"
    }

    pending_install_count = 0
    update_available_count = 0
    for it in items:
        cid = str(it.get("cap_id") or "").strip()
        ent_status = str(it.get("entitlement_status") or "NONE")
        pub_ver = str(it.get("published_version") or "").strip()
        ent_entry = ent_map.get(cid) or {}
        granted_ver = str(it.get("granted_version") or ent_entry.get("version") or pub_ver).strip()
        target_ver = granted_ver or pub_ver

        inst_row = inst_map.get(cid)
        installed_ver = str(inst_row.get("installed_version") or "").strip() if inst_row else ""
        it["installed_version"] = installed_ver
        it["granted_version"] = granted_ver

        total_size_bytes = int(it.get("artifact_size_bytes") or ent_entry.get("artifact_size_bytes") or 0)
        updatable_components: list[dict[str, Any]] = []
        if ent_status == "ACTIVE" and inst_row and installed_ver and target_ver and installed_ver != target_ver:
            updatable_components.append(
                {
                    "cap_id": cid,
                    "name": str(it.get("name") or cid),
                    "cap_type": str(it.get("cap_type") or ""),
                    "from_version": installed_ver,
                    "to_version": target_ver,
                }
            )

        deps = it.get("dependencies")
        if not isinstance(deps, list) and isinstance(ent_entry.get("sanitized_meta"), dict):
            deps = ent_entry["sanitized_meta"].get("dependencies")
        if isinstance(deps, list):
            for dep in deps:
                dep_id = str(dep.get("cap_id") if isinstance(dep, dict) else dep).strip()
                if not dep_id or dep_id == cid:
                    continue
                dep_ent = ent_map.get(dep_id) or {}
                dep_inst = inst_map.get(dep_id)
                dep_target = str(dep_ent.get("version") or (dep.get("version") if isinstance(dep, dict) else "") or "").strip()
                dep_inst_ver = str(dep_inst.get("installed_version") or "").strip() if dep_inst else ""
                dep_sz = int(dep_ent.get("artifact_size_bytes") or 0)
                if not inst_row or (dep_target and dep_target != dep_inst_ver):
                    total_size_bytes += dep_sz
                if ent_status == "ACTIVE" and inst_row and dep_ent and dep_target and dep_target != dep_inst_ver:
                    updatable_components.append(
                        {
                            "cap_id": dep_id,
                            "name": str(dep_ent.get("name") or dep_id),
                            "cap_type": str(dep_ent.get("cap_type") or ""),
                            "from_version": dep_inst_ver or "未安装",
                            "to_version": dep_target,
                        }
                    )

        it["artifact_size_bytes"] = total_size_bytes
        it["updatable_components"] = updatable_components
        it["change_log"] = str(it.get("change_log") or ent_entry.get("change_log") or "")

        if ent_status != "ACTIVE":
            install_state = "NONE"
        elif not inst_row:
            install_state = "NOT_INSTALLED"
            pending_install_count += 1
        elif (target_ver and installed_ver != target_ver) or len(updatable_components) > 0:
            install_state = "UPDATE_AVAILABLE"
            pending_install_count += 1
            update_available_count += 1
        else:
            install_state = "INSTALLED"
        it["install_state"] = install_state

    res["data"] = items
    res["pending_install_count"] = pending_install_count
    res["update_available_count"] = update_available_count
    return res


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


@router.post("/runbooks/{cap_id}/confirm")
async def confirm_local_managed_runbook(cap_id: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Web UI 对变更类（mutation）Runbook 提交 60 秒 6 位一次性确认码。"""
    from ...service.edge.runbook_runner import runbook_runner

    eval_res = await edge_policy_guard.evaluate_edge_runtime_gate()
    if not eval_res.connected or not eval_res.valid:
        raise HTTPException(status_code=403, detail=eval_res.lock_reason or "EDGE_GATE_LOCKED")

    raw_code = str((payload or {}).get("code") or "").strip() if isinstance(payload, dict) else ""
    if not raw_code:
        raise HTTPException(status_code=400, detail="CONFIRM_CODE_REQUIRED")
    res = await runbook_runner.resolve_ssh_confirmation_reply(
        sender_id="local_web",
        link_id="web_ui",
        text=f"确认 {raw_code}",
    )
    if not res.get("handled"):
        raise HTTPException(status_code=400, detail="CONFIRM_CODE_INVALID_OR_EXPIRED")
    exec_res = res.get("exec_result") if isinstance(res.get("exec_result"), dict) else {}
    return {
        "success": bool(exec_res.get("success")),
        "data": {**exec_res, "expired": bool(res.get("expired")), "reply_text": res.get("reply_text")},
    }


@router.post("/market/apply")
async def local_subscribe_capability(payload: LocalCapSubscribeRequest) -> dict[str, Any]:
    return await _post_or_get_master(
        method="POST",
        path="/api/v1/master/edge/market/apply",
        payload={"cap_id": payload.cap_id, "reason": payload.reason},
    )


# ────────────────────────── v1.9.0 开发端图形化发布与观测代理路由 ──────────────────────────


async def _stream_upload_artifact_to_master(
    *,
    cap_id: str,
    version: str,
    bundle_path_str: str,
    artifact_sha256: str,
    on_bytes_progress: Callable[[int, int], Awaitable[None]] | None = None,
) -> dict[str, Any]:
    """将本地归档包安全上传至主控资产仓库：>2MB 自动切分为 2MB 分片并支持单片断流重传，兼容旧版单请求回退。"""
    import hashlib
    import math
    import uuid
    from pathlib import Path
    from urllib.parse import urlencode

    bundle_path = Path(bundle_path_str)
    if not bundle_path.is_file():
        raise HTTPException(status_code=400, detail="待上传资产包文件不存在")

    exact_bytes = bundle_path.stat().st_size
    total_bytes = max(1, exact_bytes)
    part_size_bytes = 2 * 1024 * 1024  # 2 MB 分片，彻底避开代理与 Cloudflare 长流断流及百兆上限

    state = await EdgeRepository.get_edge_state()
    if not state or not state.get("master_base_url") or not state.get("node_id"):
        raise HTTPException(status_code=400, detail="当前客户端尚未激活连接主控端")

    base_url, basic_auth = parse_master_url_auth(str(state["master_base_url"]))
    node_id = str(state["node_id"])

    async def _single_shot_upload() -> dict[str, Any]:
        chunk_size = min(256 * 1024, max(32 * 1024, total_bytes // 30))
        api_path = "/api/v1/master/edge/publisher/artifacts/upload"
        query_str = urlencode({"cap_id": cap_id, "version": version, "filename": bundle_path.name})
        max_attempts = 3
        for attempt in range(1, max_attempts + 1):
            headers = edge_policy_guard.build_signed_edge_headers(
                node_id=node_id,
                method="POST",
                path=api_path,
                body_bytes=b"",
                body_sha_override=artifact_sha256,
            )
            headers["Content-Type"] = "application/octet-stream"
            headers["Content-Length"] = str(exact_bytes)

            async def _file_chunks():
                sent_bytes = 0
                with bundle_path.open("rb") as fh:
                    while True:
                        chunk = fh.read(chunk_size)
                        if not chunk:
                            break
                        sent_bytes += len(chunk)
                        if on_bytes_progress is not None:
                            await on_bytes_progress(sent_bytes, total_bytes)
                        yield chunk

            try:
                resp = await _send_master_request_with_proxy_fallback(
                    method="POST",
                    url=f"{base_url}{api_path}?{query_str}",
                    headers=headers,
                    content_factory=_file_chunks,
                    auth=basic_auth,
                    timeout=300.0,
                )
            except httpx.RequestError as exc:
                if attempt < max_attempts:
                    logger.warning(f"[EdgeUpload] 单包上传网络抖动({exc.__class__.__name__})，第 {attempt} 次重试...")
                    await asyncio.sleep(0.6 * attempt)
                    continue
                raise HTTPException(
                    status_code=503,
                    detail=f"流式上传至主控失败（{exc.__class__.__name__}: {base_url}）",
                ) from exc

            if resp.status_code in (502, 503, 504) and attempt < max_attempts:
                logger.warning(f"[EdgeUpload] 主控网关暂不可用 HTTP {resp.status_code}，第 {attempt} 次重试...")
                await asyncio.sleep(0.8 * attempt)
                continue
            if resp.status_code >= 400:
                raise HTTPException(
                    status_code=resp.status_code,
                    detail=_format_master_http_error(resp.status_code, resp.text),
                )
            return dict((resp.json() or {}).get("data") or {})

        raise HTTPException(status_code=503, detail=f"流式上传至主控失败: {base_url}")

    if exact_bytes <= part_size_bytes:
        return await _single_shot_upload()

    # > 2 MB 大文件启用 2 MB 分片上传 + 单片自动重试
    total_parts = math.ceil(exact_bytes / part_size_bytes)
    upload_id = f"up_{uuid.uuid4().hex[:16]}"
    part_api_path = "/api/v1/master/edge/publisher/artifacts/upload-part"
    complete_api_path = "/api/v1/master/edge/publisher/artifacts/upload-complete"
    sent_confirmed = 0

    with bundle_path.open("rb") as fh:
        for part_idx in range(total_parts):
            part_bytes = fh.read(part_size_bytes)
            if not part_bytes:
                break
            part_sha = hashlib.sha256(part_bytes).hexdigest()
            part_query = urlencode(
                {
                    "upload_id": upload_id,
                    "cap_id": cap_id,
                    "version": version,
                    "part_index": part_idx,
                    "total_parts": total_parts,
                    "filename": bundle_path.name,
                }
            )

            part_done = False
            max_part_attempts = 4
            for attempt in range(1, max_part_attempts + 1):
                headers = edge_policy_guard.build_signed_edge_headers(
                    node_id=node_id,
                    method="POST",
                    path=part_api_path,
                    body_bytes=b"",
                    body_sha_override=part_sha,
                )
                headers["Content-Type"] = "application/octet-stream"
                headers["Content-Length"] = str(len(part_bytes))

                try:
                    resp = await _send_master_request_with_proxy_fallback(
                        method="POST",
                        url=f"{base_url}{part_api_path}?{part_query}",
                        headers=headers,
                        content=part_bytes,
                        auth=basic_auth,
                        timeout=90.0,
                    )
                except httpx.RequestError as exc:
                    if attempt < max_part_attempts:
                        logger.warning(
                            f"[EdgeUpload] 分片 {part_idx + 1}/{total_parts} 网络异常({exc.__class__.__name__})，"
                            f"第 {attempt} 次重传..."
                        )
                        await asyncio.sleep(0.5 * (2 ** (attempt - 1)))
                        continue
                    raise HTTPException(
                        status_code=503,
                        detail=f"分片 {part_idx + 1}/{total_parts} 上传失败（{exc.__class__.__name__}: {base_url}）",
                    ) from exc

                # 兼容未升级分片接口的老主控端：第 0 片返回 404 时平滑回退到单请求定长上传
                if part_idx == 0 and resp.status_code == 404:
                    logger.info("[EdgeUpload] 主控端暂未开启分片上传接口，回退单请求流式上传")
                    return await _single_shot_upload()

                if resp.status_code in (502, 503, 504) and attempt < max_part_attempts:
                    logger.warning(
                        f"[EdgeUpload] 分片 {part_idx + 1}/{total_parts} 网关返回 HTTP {resp.status_code}，第 {attempt} 次重传..."
                    )
                    await asyncio.sleep(0.8 * attempt)
                    continue

                if resp.status_code >= 400:
                    raise HTTPException(
                        status_code=resp.status_code,
                        detail=_format_master_http_error(resp.status_code, resp.text),
                    )
                part_done = True
                break

            if not part_done:
                raise HTTPException(status_code=503, detail=f"分片 {part_idx + 1}/{total_parts} 上传重试耗尽")

            sent_confirmed = min(total_bytes, sent_confirmed + len(part_bytes))
            if on_bytes_progress is not None:
                await on_bytes_progress(sent_confirmed, total_bytes)

    # 全部分片上传完毕，发送合并请求并验签整包 SHA-256
    complete_payload = {
        "upload_id": upload_id,
        "cap_id": cap_id,
        "version": version,
        "filename": bundle_path.name,
        "total_parts": total_parts,
        "expected_sha256": artifact_sha256,
    }
    complete_body = json.dumps(complete_payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    for attempt in range(1, 4):
        comp_headers = edge_policy_guard.build_signed_edge_headers(
            node_id=node_id,
            method="POST",
            path=complete_api_path,
            body_bytes=complete_body,
        )
        comp_headers["Content-Type"] = "application/json"
        try:
            comp_resp = await _send_master_request_with_proxy_fallback(
                method="POST",
                url=f"{base_url}{complete_api_path}",
                headers=comp_headers,
                content=complete_body,
                auth=basic_auth,
                timeout=120.0,
            )
        except httpx.RequestError as exc:
            if attempt < 3:
                await asyncio.sleep(0.8 * attempt)
                continue
            raise HTTPException(
                status_code=503,
                detail=f"分片合并确认失败（{exc.__class__.__name__}: {base_url}）",
            ) from exc

        if comp_resp.status_code in (502, 503, 504) and attempt < 3:
            await asyncio.sleep(0.8 * attempt)
            continue
        if comp_resp.status_code >= 400:
            raise HTTPException(
                status_code=comp_resp.status_code,
                detail=_format_master_http_error(comp_resp.status_code, comp_resp.text),
            )
        return dict((comp_resp.json() or {}).get("data") or {})

    raise HTTPException(status_code=503, detail=f"分片合并确认失败: {base_url}")


def _cleanup_staging_file(bundle_path_str: str) -> None:
    from pathlib import Path

    if not bundle_path_str:
        return
    try:
        p = Path(bundle_path_str)
        if p.is_file():
            p.unlink(missing_ok=True)
    except OSError:
        pass


@router.get("/publisher/local-assets")
async def list_local_publishable_assets() -> dict[str, Any]:
    """列出开发端全部非托管可发布资产（自动匹配主控已有版本与推荐递升版本号）。"""
    from ...service.edge.asset_packager import edge_asset_packager

    assets = await edge_asset_packager.list_local_publishable_assets()
    master_snap = await _fetch_master_publisher_version_snapshot()
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        cap_type = str(asset.get("cap_type") or "")
        local_id = str(asset.get("local_id") or "")
        name = str(asset.get("name") or local_id)
        try:
            m_cap_id = resolve_cap_id(cap_type, str(asset.get("cap_id") or "") or None, name=name, local_id=local_id)
        except Exception:
            m_cap_id = str(asset.get("cap_id") or local_id)
        info = master_snap.get(m_cap_id) or {}
        pub_ver = (info.get("published_version") or "").strip()
        wm_ver = (info.get("watermark") or "").strip()
        base_ver = max_semver([wm_ver, str(asset.get("current_version") or "").strip()])
        suggested = bump_semver_patch(base_ver) if base_ver else "1.0.0"

        asset["master_cap_id"] = m_cap_id
        asset["master_published_version"] = pub_ver
        asset["master_version_watermark"] = wm_ver
        asset["master_status"] = info.get("status") or ""
        asset["suggested_next_version"] = suggested

        deps = asset.get("dependencies")
        if isinstance(deps, list):
            for dep in deps:
                if not isinstance(dep, dict):
                    continue
                d_type = str(dep.get("cap_type") or "")
                d_local = str(dep.get("local_id") or "")
                d_name = str(dep.get("name") or d_local)
                try:
                    d_cap_id = resolve_cap_id(d_type, str(dep.get("cap_id") or "") or None, name=d_name, local_id=d_local)
                except Exception:
                    d_cap_id = str(dep.get("cap_id") or d_local)
                d_info = master_snap.get(d_cap_id) or {}
                d_pub = (d_info.get("published_version") or "").strip()
                d_wm = (d_info.get("watermark") or "").strip()
                dep["master_cap_id"] = d_cap_id
                dep["master_published_version"] = d_pub
                dep["master_version_watermark"] = d_wm
                dep["suggested_next_version"] = bump_semver_patch(d_wm) if d_wm else suggested
    return {"success": True, "data": assets}


@router.post("/publisher/preview")
async def preview_local_asset_package(payload: LocalPublishPreviewRequest) -> dict[str, Any]:
    """预览本地资产脱敏元数据并执行静态 Secret/PII Lint 扫描。"""
    from ...service.edge.asset_packager import edge_asset_packager

    dep_list = [d.model_dump() for d in payload.dependencies]
    try:
        packaged = await edge_asset_packager.package_local_asset(
            cap_type=payload.cap_type,
            local_id=payload.local_id,
            version=payload.version,
            auto_sanitize=payload.auto_sanitize,
            include_secret=payload.include_secret,
            dependencies_override=dep_list,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # 预览生成的临时归档包若存在则立即清掉（正式推送时会再构建或复用）
    _cleanup_staging_file(str(packaged.get("bundle_path") or ""))
    packaged.pop("bundle_path", None)
    # 绝不向前端明文回传 readonly_conn_secret 明文内容，只提示包含与否
    has_secret = bool(packaged.pop("readonly_conn_secret", None))
    packaged["has_readonly_secret"] = has_secret
    packaged["suggested_cap_id"] = resolve_cap_id(
        payload.cap_type,
        None,
        name=str(packaged.get("name") or payload.local_id),
        local_id=payload.local_id,
    )

    from ...service.master.description_distiller import distill_description_with_llm

    distilled_desc, distill_source = await distill_description_with_llm(
        str(packaged.get("description") or ""),
        cap_type=payload.cap_type,
        name=str(packaged.get("name") or payload.local_id),
        meta=packaged.get("sanitized_meta") if isinstance(packaged.get("sanitized_meta"), dict) else {},
    )
    packaged["distilled_description"] = distilled_desc
    packaged["distill_source"] = distill_source
    return {"success": True, "data": packaged}


@router.post("/publisher/distill-description")
async def distill_local_asset_description(payload: LocalDistillDescriptionRequest) -> dict[str, Any]:
    """将能力介绍、System Prompt 或口径 Markdown 提炼为简洁可读的市场自然语言描述。"""
    from ...service.master.description_distiller import distill_description_with_llm

    summary, source = await distill_description_with_llm(
        payload.raw_description,
        cap_type=payload.cap_type,
        name=payload.name or payload.local_id,
        domain=payload.domain,
        meta=payload.sanitized_meta,
    )
    return {"success": True, "data": {"distilled_description": summary, "source": source}}


async def _execute_publish_push(
    payload: LocalPublishPushRequest,
    *,
    progress_cb: Callable[[int, str], Awaitable[None]] | None = None,
) -> dict[str, Any]:
    """执行本地打包、静态扫检、流式上传及主控版本提交核心流程（支持实时进度回调）。"""
    from ...schema.master_edge_schema import LocalPublishDependencyItem
    from ...service.edge.asset_packager import (
        _is_builtin_mcp,
        _is_builtin_skill,
        edge_asset_packager,
        is_remote_http_mcp_config,
    )

    last_pct = 0

    async def _emit(pct: int, stage: str) -> None:
        nonlocal last_pct
        bounded = max(last_pct, min(100, pct))
        last_pct = bounded
        if progress_cb is not None:
            await progress_cb(bounded, stage)

    await _emit(5, "准备打包本地资产...")
    master_snap = await _fetch_master_publisher_version_snapshot()
    requested_main_ver = payload.version.strip() or "1.0.0"
    try:
        pre_main_cap_id = resolve_cap_id(
            payload.cap_type,
            payload.cap_id,
            name=payload.name,
            local_id=payload.local_id,
        )
    except Exception:
        pre_main_cap_id = (payload.cap_id or "").strip()
    main_wm = ((master_snap.get(pre_main_cap_id) or {}).get("watermark") or "").strip()
    eff_main_ver = (
        bump_semver_patch(main_wm)
        if main_wm and compare_semver(requested_main_ver, main_wm) <= 0
        else requested_main_ver
    )

    raw_dep_items = list(payload.dependencies)
    if payload.cap_type == "expert":
        # 只要上传专家，自动补全其本地已绑定的 KB/Schema/Wiki/自定义Skill/远程MCP，确保全套打包不遗漏
        local_expert_id = payload.local_id.strip() or (payload.cap_id or "").strip()
        if local_expert_id:
            try:
                auto_deps = await edge_asset_packager.resolve_expert_bundle_dependencies(local_expert_id)
                existing_keys: set[tuple[str, str]] = {(str(d.cap_type), d.local_id) for d in raw_dep_items}
                for ad in auto_deps:
                    d_type = str(ad.get("cap_type") or "").strip()
                    d_local = str(ad.get("local_id") or "").strip()
                    if d_type and d_local and (d_type, d_local) not in existing_keys:
                        raw_dep_items.append(
                            LocalPublishDependencyItem(
                                cap_type=d_type,  # type: ignore[arg-type]
                                local_id=d_local,
                                version=eff_main_ver,
                                domain=str(ad.get("domain") or payload.domain or "general"),
                            )
                        )
                        existing_keys.add((d_type, d_local))
            except Exception as dep_err:
                logger.debug(f"[EdgePublish] 自动扫描专家绑定依赖跳过: {dep_err}")

    eligible_deps = [
        dep for dep in raw_dep_items
        if not (
            dep.cap_type == "expert"
            or (dep.cap_type == "skill" and _is_builtin_skill(dep.local_id))
            or (dep.cap_type == "mcp" and _is_builtin_mcp(dep.local_id))
        )
    ]

    pushed_deps: list[dict[str, Any]] = []
    bundle_components: list[dict[str, Any]] = []
    dep_include_secret = True if payload.cap_type == "expert" else payload.include_secret
    # 若连带勾选了专家关联依赖，先按非 expert 类型逐个推送，确保线上具备同步递升版本记录（跳过系统内置默认技能与 MCP）
    dep_total = max(1, len(eligible_deps))
    for idx, dep in enumerate(eligible_deps):
        dep_base = 8 + int(27 * idx / dep_total)
        dep_span = max(2, int(27 / dep_total))
        await _emit(dep_base, f"正在打包联动依赖 [{dep.local_id}]...")
        try:
            # 预先推导目标依赖 cap_id 与同步递升版本号（确保打包、上传与专家 manifest 保持同一版本）
            try:
                pre_dep_cap_id = resolve_cap_id(
                    dep.cap_type,
                    dep.cap_id,
                    name=dep.local_id,
                    local_id=dep.local_id,
                )
            except Exception:
                pre_dep_cap_id = (dep.cap_id or "").strip()
            dep_wm = ((master_snap.get(pre_dep_cap_id) or {}).get("watermark") or "").strip()
            dep_req_ver = (dep.version or "").strip() or eff_main_ver
            # 若主能力正在升版或该依赖在主控已有历史版本，防止停留在写死的 '1.0.0'，自动联动推进
            dep_eff_ver = dep_req_ver
            if dep_wm and compare_semver(dep_req_ver, dep_wm) <= 0:
                dep_eff_ver = max_semver([eff_main_ver, bump_semver_patch(dep_wm)])
            elif compare_semver(dep_req_ver, eff_main_ver) < 0:
                dep_eff_ver = eff_main_ver

            dep_pkg = await edge_asset_packager.package_local_asset(
                cap_type=dep.cap_type,
                local_id=dep.local_id,
                version=dep_eff_ver,
                auto_sanitize=payload.auto_sanitize,
                include_secret=dep_include_secret,
                allow_global_ontology_fallback=(payload.cap_type == "expert"),
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        try:
            dep_meta_check = dep_pkg.get("sanitized_meta") or {}
            if payload.cap_type == "expert" and dep.cap_type == "mcp" and not is_remote_http_mcp_config(dep_meta_check):
                raise HTTPException(
                    status_code=400,
                    detail=f"安全限制：随专家一键装配的 MCP [{dep.local_id}] 仅支持远程 HTTP/SSE 服务，禁止静默下发本地 STDIO 命令",
                )
            dep_lint = dep_pkg["lint_report"]
            if not dep_lint["passed_hard_gate"]:
                raise HTTPException(
                    status_code=400,
                    detail=f"关联依赖 [{dep.local_id}] 静态扫描命中高危密钥，已拦截：{dep_lint['findings']}",
                )
            if dep_lint["warn_count"] > 0 and not payload.confirm_warn_lint and not payload.auto_sanitize:
                raise HTTPException(
                    status_code=400,
                    detail=f"关联依赖 [{dep.local_id}] 包含内网地址或 PII 提示，请先确认或开启一键脱敏",
                )
            try:
                dep_cap_id = resolve_cap_id(
                    dep.cap_type,
                    dep.cap_id,
                    name=str(dep_pkg.get("name") or dep.local_id),
                    local_id=dep.local_id,
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            # 二次按真实 name 解析后的 dep_cap_id 校准水位线（如 kb 的 cap_id 与 local_id 相同通常一致，skill 则用 name slug）
            dep_wm2 = ((master_snap.get(dep_cap_id) or {}).get("watermark") or "").strip()
            if dep_wm2 and compare_semver(dep_eff_ver, dep_wm2) <= 0:
                dep_eff_ver = max_semver([eff_main_ver, bump_semver_patch(dep_wm2)])

            dep_oss = ""
            dep_sha = ""
            dep_size = 0
            if dep_pkg.get("bundle_path"):
                async def _on_dep_bytes(sent: int, total: int) -> None:
                    sub_pct = dep_base + int(dep_span * 0.75 * sent / max(1, total))
                    await _emit(sub_pct, f"上传依赖 [{dep.local_id}]...")

                up_dep = await _stream_upload_artifact_to_master(
                    cap_id=dep_cap_id,
                    version=dep_eff_ver,
                    bundle_path_str=str(dep_pkg["bundle_path"]),
                    artifact_sha256=str(dep_pkg["artifact_sha256"]),
                    on_bytes_progress=_on_dep_bytes,
                )
                dep_oss = str(up_dep.get("oss_object_key") or "")
                dep_sha = str(up_dep.get("artifact_sha256") or "")
                dep_size = int(up_dep.get("artifact_size_bytes") or 0)
            dep_meta = dict(dep_pkg["sanitized_meta"])
            dep_card_desc = _build_master_card_description(
                str(dep_pkg.get("distilled_description") or dep_pkg.get("description") or ""),
                dep_meta,
            )
            dep_push_res = await _post_or_get_master(
                method="POST",
                path="/api/v1/master/edge/publisher/capabilities",
                payload={
                    "cap_id": dep_cap_id,
                    "cap_type": dep.cap_type,
                    "name": str(dep_pkg.get("name") or dep.local_id),
                    "domain": dep.domain or payload.domain,
                    "description": dep_card_desc,
                    "version": dep_eff_ver,
                    "oss_object_key": dep_oss,
                    "artifact_sha256": dep_sha,
                    "artifact_size_bytes": dep_size,
                    "sanitized_meta": dep_meta,
                    "readonly_conn_secret": dep_pkg.get("readonly_conn_secret"),
                    "conn_type": str(dep_pkg.get("conn_type") or "ontology_api"),
                    "change_log": _truncate_change_log(f"随专家 {payload.name} 联动发布 (v{dep_eff_ver})"),
                    "run_test_gate": payload.run_test_gate,
                    "publish_immediately": payload.publish_immediately,
                    "catalog_visibility": "BUNDLED_ONLY" if payload.cap_type == "expert" else "PUBLIC",
                },
            )
            dep_res_data = dep_push_res.get("data") or {} if isinstance(dep_push_res, dict) else {}
            final_dep_cap_id = str(dep_res_data.get("cap_id") or dep_cap_id)
            final_dep_ver = str(dep_res_data.get("effective_version") or dep_res_data.get("version") or dep_eff_ver)
            pushed_deps.append(
                {
                    "cap_id": final_dep_cap_id,
                    "cap_type": dep.cap_type,
                    "local_id": dep.local_id,
                    "version": final_dep_ver,
                    "name": str(dep_pkg.get("name") or dep.local_id),
                    "has_secret": bool(dep_pkg.get("readonly_conn_secret")),
                }
            )
            bundle_components.append(
                {
                    "cap_id": final_dep_cap_id,
                    "cap_type": dep.cap_type,
                    "name": str(dep_pkg.get("name") or dep.local_id),
                    "version": final_dep_ver,
                    "has_secret": bool(dep_pkg.get("readonly_conn_secret")),
                }
            )
        finally:
            _cleanup_staging_file(str(dep_pkg.get("bundle_path") or ""))

    main_pack_pct = 38 if eligible_deps else 15
    await _emit(main_pack_pct, "正在打包主能力并执行安全扫描...")

    if payload.cap_type == "runbook":
        main_meta = dict(payload.sanitized_meta_override or {})
        oss_key = ""
        sha256 = ""
        size_bytes = 0
        secret_obj = payload.readonly_conn_secret_override
        conn_type = "ssh_ops" if secret_obj else "ontology_api"
        main_pkg: dict[str, Any] = {}
    else:
        local_id = payload.local_id.strip() or (payload.cap_id or "").strip()
        try:
            main_pkg = await edge_asset_packager.package_local_asset(
                cap_type=payload.cap_type,
                local_id=local_id,
                version=eff_main_ver,
                auto_sanitize=payload.auto_sanitize,
                include_secret=payload.include_secret,
                dependencies_override=pushed_deps or [d.model_dump() for d in payload.dependencies],
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        lint = main_pkg["lint_report"]
        if not lint["passed_hard_gate"]:
            _cleanup_staging_file(str(main_pkg.get("bundle_path") or ""))
            raise HTTPException(
                status_code=400,
                detail=f"静态扫描拦截：检测到未脱敏的高危凭据（{lint['block_count']} 处），请剔除或开启一键脱敏",
            )
        if lint["warn_count"] > 0 and not payload.confirm_warn_lint and not payload.auto_sanitize:
            _cleanup_staging_file(str(main_pkg.get("bundle_path") or ""))
            raise HTTPException(
                status_code=400,
                detail=f"静态扫描发现 {lint['warn_count']} 处内网地址/PII 提醒，请在向导确认或开启自动脱敏",
            )
        main_meta = dict(payload.sanitized_meta_override or main_pkg["sanitized_meta"])
        if pushed_deps and payload.cap_type == "expert":
            main_meta["dependencies"] = pushed_deps
        secret_obj = payload.readonly_conn_secret_override or main_pkg.get("readonly_conn_secret")
        conn_type = str(main_pkg.get("conn_type") or "ontology_api")
        oss_key = ""
        sha256 = ""
        size_bytes = 0

    try:
        try:
            resolved_cap_id = resolve_cap_id(
                payload.cap_type,
                payload.cap_id,
                name=payload.name,
                local_id=payload.local_id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        main_wm2 = ((master_snap.get(resolved_cap_id) or {}).get("watermark") or "").strip()
        if main_wm2 and compare_semver(eff_main_ver, main_wm2) <= 0:
            eff_main_ver = bump_semver_patch(main_wm2)

        if main_pkg.get("bundle_path"):
            upload_start_pct = max(main_pack_pct + 4, 22 if not eligible_deps else 42)
            upload_span = 86 - upload_start_pct
            await _emit(upload_start_pct, f"正在流式上传能力包 v{eff_main_ver} 至主控...")

            async def _on_main_bytes(sent: int, total: int) -> None:
                pct = upload_start_pct + int(upload_span * sent / max(1, total))
                await _emit(pct, f"正在流式上传能力包 v{eff_main_ver} 至主控...")

            up_res = await _stream_upload_artifact_to_master(
                cap_id=resolved_cap_id,
                version=eff_main_ver,
                bundle_path_str=str(main_pkg["bundle_path"]),
                artifact_sha256=str(main_pkg["artifact_sha256"]),
                on_bytes_progress=_on_main_bytes,
            )
            oss_key = str(up_res.get("oss_object_key") or "")
            sha256 = str(up_res.get("artifact_sha256") or "")
            size_bytes = int(up_res.get("artifact_size_bytes") or 0)
        else:
            await _emit(72, "打包校验完成，准备提交主控...")

        await _emit(88, "正在主控注册能力并执行 Test Gate...")
        main_card_desc = _build_master_card_description(payload.description, main_meta)
        bundle_summary_obj: dict[str, Any] = {}
        if payload.cap_type == "expert" and bundle_components:
            type_counts: dict[str, int] = {}
            for comp in bundle_components:
                ct = str(comp.get("cap_type") or "other")
                type_counts[ct] = type_counts.get(ct, 0) + 1
            bundle_summary_obj = {
                "counts": type_counts,
                "components": bundle_components,
                "has_ontology_secret": any(
                    comp.get("cap_type") == "schema" and comp.get("has_secret") for comp in bundle_components
                ),
            }
        push_res = await _post_or_get_master(
            method="POST",
            path="/api/v1/master/edge/publisher/capabilities",
            payload={
                "cap_id": resolved_cap_id,
                "cap_type": payload.cap_type,
                "name": payload.name.strip(),
                "domain": payload.domain.strip() or "general",
                "description": main_card_desc,
                "version": eff_main_ver,
                "oss_object_key": oss_key,
                "artifact_sha256": sha256,
                "artifact_size_bytes": size_bytes,
                "sanitized_meta": main_meta,
                "readonly_conn_secret": secret_obj,
                "conn_type": conn_type,
                "change_log": _truncate_change_log(payload.change_log),
                "source_feedback_ids": list(payload.source_feedback_ids or []),
                "run_test_gate": payload.run_test_gate,
                "publish_immediately": payload.publish_immediately,
                "catalog_visibility": payload.catalog_visibility,
                "bundle_summary": bundle_summary_obj,
            },
        )
        if isinstance(push_res, dict) and isinstance(push_res.get("data"), dict):
            push_res["data"]["pushed_dependencies"] = pushed_deps
            push_res["data"].setdefault("effective_version", eff_main_ver)
        await _emit(100, "上传与发布完成")
        return push_res
    finally:
        _cleanup_staging_file(str(main_pkg.get("bundle_path") or ""))


@router.post("/publisher/push")
async def push_local_asset_to_master(payload: LocalPublishPushRequest) -> dict[str, Any]:
    """一键打包、静扫描校验、上传二进制包并推送草稿/版本至远程主控市场。"""
    return await _execute_publish_push(payload)


@router.post("/publisher/push-stream")
async def push_local_asset_to_master_stream(payload: LocalPublishPushRequest) -> StreamingResponse:
    """流式返回打包、安全扫检、分片上传与 Test Gate 实时百分比进度事件（SSE）。"""
    queue: asyncio.Queue[str | None] = asyncio.Queue()

    async def _on_progress(percent: int, stage: str) -> None:
        event = json.dumps({"type": "progress", "percent": percent, "stage": stage}, ensure_ascii=False)
        await queue.put(f"data: {event}\n\n")

    async def _worker() -> None:
        try:
            res = await _execute_publish_push(payload, progress_cb=_on_progress)
            done_ev = json.dumps(
                {"type": "done", "percent": 100, "stage": "完成", "result": res},
                ensure_ascii=False,
            )
            await queue.put(f"data: {done_ev}\n\n")
        except HTTPException as exc:
            err_ev = json.dumps(
                {"type": "error", "status_code": exc.status_code, "detail": exc.detail},
                ensure_ascii=False,
            )
            await queue.put(f"data: {err_ev}\n\n")
        except Exception as exc:
            err_ev = json.dumps(
                {"type": "error", "status_code": 500, "detail": str(exc)},
                ensure_ascii=False,
            )
            await queue.put(f"data: {err_ev}\n\n")
        finally:
            await queue.put(None)

    async def _sse_gen():
        task = asyncio.create_task(_worker())
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield item
        finally:
            if not task.done():
                task.cancel()

    return StreamingResponse(
        _sse_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/publisher/capabilities")
async def list_my_published_capabilities() -> dict[str, Any]:
    """查询本开发端节点在主控端的已推送能力及下载/调用统计。"""
    return await _post_or_get_master(method="GET", path="/api/v1/master/edge/publisher/capabilities")


@router.get("/publisher/capabilities/{cap_id}/insights")
async def get_my_published_capability_insights(cap_id: str) -> dict[str, Any]:
    """查询己方能力在主控端的状态、节点版本分布、客户端操作日志及反馈详情。"""
    return await _post_or_get_master(
        method="GET",
        path=f"/api/v1/master/edge/publisher/capabilities/{cap_id}/insights",
    )


@router.post("/publisher/capabilities/{cap_id}/versions/{version}/test")
async def trigger_my_published_test_gate(cap_id: str, version: str) -> dict[str, Any]:
    """触发己方能力指定版本的 Test Gate 门禁校验。"""
    return await _post_or_get_master(
        method="POST",
        path=f"/api/v1/master/edge/publisher/capabilities/{cap_id}/versions/{version}/test",
        payload={},
    )


@router.delete("/publisher/capabilities/{cap_id}/versions/{version}")
async def withdraw_my_published_capability_version(cap_id: str, version: str) -> dict[str, Any]:
    """开发端主动撤回等待测试/待主控审核的能力版本，便于修改后重新上传。"""
    return await _post_or_get_master(
        method="DELETE",
        path=f"/api/v1/master/edge/publisher/capabilities/{cap_id}/versions/{version}",
    )


@router.get("/installed")
async def list_edge_installed_capabilities() -> dict[str, Any]:
    """查询本机已从主控下载安装的托管能力列表与版本状态。"""
    items = await EdgeRepository.list_installed_capabilities()
    return {"success": True, "data": items}


@router.get("/install-progress")
async def get_edge_install_progress(cap_id: str | None = None) -> dict[str, Any]:
    """查询客户端当前或最近一次能力下载与部署进度快照。"""
    from ...service.edge.capability_installer import capability_installer

    return {"success": True, "data": capability_installer.get_install_progress(cap_id)}


@router.post("/capabilities/{cap_id}/install/stream")
async def install_edge_capability_stream(
    cap_id: str,
    payload: dict[str, Any] | None = None,
) -> StreamingResponse:
    """用户显式点击下载/更新指定已获批能力（自动包含全部依赖），并实时流式推送 SSE 字节与部署进度。"""
    from ...service.edge.capability_installer import capability_installer
    from ...service.edge.heartbeat_agent import edge_heartbeat_agent

    force_reinstall = bool((payload or {}).get("force_reinstall", False))
    queue: asyncio.Queue[str | None] = asyncio.Queue()

    async def _emit_progress(snap: dict[str, Any]) -> None:
        ev = json.dumps({"type": "progress", **snap}, ensure_ascii=False)
        await queue.put(f"data: {ev}\n\n")

    async def _worker() -> None:
        try:
            # 1. 下载前先刷新一次最新策略与授权，避免刚在主控审批通过或发版时还未等到 60s 心跳
            await _emit_progress(
                {
                    "cap_id": cap_id,
                    "status": "syncing_policy",
                    "percent": 1,
                    "stage": "正在同步最新授权策略与校验签名...",
                    "speed_bps": 0,
                }
            )
            try:
                await edge_heartbeat_agent.sync_once()
            except Exception as sync_err:
                logger.debug(f"[EdgeInstall] 安装前预同步跳过，沿用本地有效租约: {sync_err}")

            eval_cur = await edge_policy_guard.evaluate_edge_runtime_gate()
            state_cur = await EdgeRepository.get_edge_state()
            if not eval_cur.connected or not eval_cur.valid or not state_cur:
                raise HTTPException(
                    status_code=403,
                    detail=f"边缘节点门禁未解锁或租约无效（{eval_cur.lock_reason or 'NOT_CONNECTED'}）",
                )

            res = await capability_installer.install_capability_with_dependencies(
                target_cap_id=cap_id,
                entitlements=eval_cur.entitlements,
                node_id=eval_cur.node_id,
                master_base_url=str(state_cur.get("master_base_url") or ""),
                force_reinstall=force_reinstall,
                progress_cb=_emit_progress,
            )
            done_ev = json.dumps(
                {
                    "type": "done",
                    "cap_id": cap_id,
                    "status": "completed",
                    "percent": 100,
                    "stage": "下载并部署完成",
                    "result": res,
                },
                ensure_ascii=False,
            )
            await queue.put(f"data: {done_ev}\n\n")
        except HTTPException as exc:
            err_ev = json.dumps(
                {"type": "error", "cap_id": cap_id, "status_code": exc.status_code, "detail": exc.detail},
                ensure_ascii=False,
            )
            await queue.put(f"data: {err_ev}\n\n")
        except Exception as exc:
            err_ev = json.dumps(
                {"type": "error", "cap_id": cap_id, "status_code": 400, "detail": str(exc)},
                ensure_ascii=False,
            )
            await queue.put(f"data: {err_ev}\n\n")
        finally:
            await queue.put(None)

    async def _sse_gen():
        task = asyncio.create_task(_worker())
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield item
        finally:
            if not task.done():
                task.cancel()

    return StreamingResponse(
        _sse_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/capabilities/feedback")
async def submit_local_capability_feedback(payload: EdgeCapabilityFeedbackRequest) -> dict[str, Any]:
    """边缘端提交托管能力的人工点赞/点踩或改进意见至主控端。"""
    from ...service.edge.retro_distiller import edge_retro_distiller

    ok = await edge_retro_distiller.submit_capability_feedback(
        cap_id=payload.cap_id,
        cap_version=payload.cap_version,
        source_type=payload.source_type,
        rating=payload.rating,
        category=payload.category,
        comment=payload.comment,
        context_digest=payload.context_digest,
    )
    if not ok:
        raise HTTPException(status_code=503, detail="提交能力反馈至主控失败，请检查主控连通性")
    return {"success": True, "message": "反馈已脱敏上报至主控市场，感谢协助改进！"}

