"""
主控端边缘节点入站 API 路由（/api/v1/master/edge/*）。
安全红线：全部接口均在路由层强制执行 Ed25519 签名 + 时间窗 + NonceTTLCache 防重放校验。
"""
from __future__ import annotations

import gzip
import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from ...repository.master_repository import MasterRepository
from ...schema.master_edge_schema import (
    EdgeActivateRequest,
    EdgeArtifactUploadCompleteRequest,
    EdgeCapabilityApplyRequest,
    EdgeCapabilityFeedbackRequest,
    EdgeHeartbeatRequest,
    EdgeMarketAccessApplyRequest,
    EdgePublisherPushRequest,
)
from ...service.master.artifact_storage_service import (
    artifact_storage_service,
    iter_file_range,
    parse_range_header,
)
from ...service.master.audit_risk_service import audit_risk_service
from ...service.master.edge_auth_guard import (
    require_master_role_enabled,
    verify_activate_pop_signature,
    verify_edge_node_request,
    verify_edge_stream_request,
)
from ...service.master.market_gate_service import market_gate_service
from ...service.master.retro_inbox_service import retro_inbox_service

router = APIRouter(
    prefix="/master/edge",
    tags=["MasterEdgeGateway"],
    dependencies=[Depends(require_master_role_enabled)],
)


@router.post("/activate")
async def activate_edge_node(request: Request, payload: EdgeActivateRequest) -> dict[str, Any]:
    """客户端提交一次性激活码与双公钥，先验证 Ed25519 PoP 持有证明后完成绑定。"""
    await verify_activate_pop_signature(request, payload.node_sign_pubkey_b64)
    res = await market_gate_service.activate_node(payload)
    return {"success": True, "data": res}


@router.post("/heartbeat")
async def edge_heartbeat(
    payload: EdgeHeartbeatRequest,
    node: dict[str, Any] = Depends(verify_edge_node_request),
) -> dict[str, Any]:
    """客户端 60 秒轻量心跳，下发策略更新或熔断指令。"""
    res = await market_gate_service.handle_heartbeat(node, payload)
    return {"success": True, "data": res}


@router.post("/market/access-request")
async def apply_market_access(
    payload: EdgeMarketAccessApplyRequest,
    node: dict[str, Any] = Depends(verify_edge_node_request),
) -> dict[str, Any]:
    """第一道门：申请开启能力市场，触发 4 项自动体检。"""
    res = await market_gate_service.submit_market_access_request(node, payload)
    return {"success": True, "data": res}


@router.get("/market/catalog")
async def get_market_catalog(
    node: dict[str, Any] = Depends(verify_edge_node_request),
) -> dict[str, Any]:
    """获取当前节点可见域内已测试发布的能力目录（未过第一道门返回 403）。"""
    items = await market_gate_service.list_visible_catalog(node)
    return {"success": True, "data": items}


@router.post("/market/apply")
async def apply_capability(
    payload: EdgeCapabilityApplyRequest,
    node: dict[str, Any] = Depends(verify_edge_node_request),
) -> dict[str, Any]:
    """第二道门：申请调用指定已发布能力。"""
    res = await market_gate_service.apply_capability(node, payload.cap_id, payload.reason)
    return {"success": True, "data": res}


@router.post("/telemetry/batch")
async def ingest_edge_telemetry_batch(
    request: Request,
    node: dict[str, Any] = Depends(verify_edge_node_request),
) -> dict[str, Any]:
    """接收边缘节点 gzip/JSON 连续序号审计帧并校验 SHA256 哈希链。"""
    raw = await request.body()
    if request.headers.get("content-encoding", "").lower() == "gzip":
        try:
            raw = gzip.decompress(raw)
        except Exception as exc:
            raise HTTPException(status_code=400, detail="GZIP_DECOMPRESS_FAILED") from exc
    try:
        body = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise HTTPException(status_code=400, detail="INVALID_TELEMETRY_JSON") from exc
    events = body.get("events") if isinstance(body, dict) else None
    if not isinstance(events, list):
        raise HTTPException(status_code=400, detail="MISSING_EVENTS_LIST")
    res = await audit_risk_service.ingest_telemetry_batch(node, events)
    return {"success": True, "data": res}


@router.post("/alerts/urgent")
async def ingest_edge_urgent_alert(
    request: Request,
    node: dict[str, Any] = Depends(verify_edge_node_request),
) -> dict[str, Any]:
    """接收边缘节点 L3 高危旁路秒级快报（不影响主链 chain_seq）。"""
    try:
        body = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="INVALID_ALERT_JSON") from exc
    alert = body.get("alert") if isinstance(body, dict) and isinstance(body.get("alert"), dict) else body
    if not isinstance(alert, dict):
        raise HTTPException(status_code=400, detail="INVALID_ALERT_PAYLOAD")
    res = await audit_risk_service.ingest_urgent_alert(node, alert)
    return {"success": True, "data": res}


@router.post("/retrospectives")
async def submit_edge_retrospective(
    request: Request,
    node: dict[str, Any] = Depends(verify_edge_node_request),
) -> dict[str, Any]:
    """接收边缘节点脱敏后的会话复盘摘要并入库待办箱。"""
    try:
        body = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="INVALID_RETRO_JSON") from exc
    report = body.get("report") if isinstance(body, dict) and isinstance(body.get("report"), dict) else body
    if not isinstance(report, dict):
        raise HTTPException(status_code=400, detail="INVALID_RETRO_PAYLOAD")
    res = await retro_inbox_service.ingest_retrospective(node, report)
    return {"success": True, "data": res}


# ────────────────────────── v1.9.0 开发节点发布、包分发与能力反馈 ──────────────────────────


@router.post("/publisher/artifacts/upload")
async def publisher_upload_artifact(
    request: Request,
    cap_id: str = Query(..., min_length=1, max_length=64),
    version: str = Query(..., min_length=1, max_length=32),
    filename: str = Query(default="bundle.zip", min_length=1, max_length=180),
    stream_auth: tuple[dict[str, Any], str] = Depends(verify_edge_stream_request),
) -> dict[str, Any]:
    """受控研发节点流式直传能力二进制包（Ed25519 签名 + SHA-256 完整性校验 + 单包体积限制）。"""
    node, expected_sha = stream_auth
    market_gate_service.assert_publisher_permission(node)
    existing = await MasterRepository.get_capability(cap_id)
    if existing:
        owner = str(existing.get("owner_node_id") or "")
        if owner and owner != str(node["node_id"]) and str(node.get("bound_role") or "") != "hq_admin":
            raise HTTPException(status_code=403, detail="NOT_CAPABILITY_OWNER")

    saved = await artifact_storage_service.save_chunk_stream(
        cap_id=cap_id,
        version=version,
        filename=filename,
        chunk_iter=request.stream(),
        expected_sha256=expected_sha,
    )
    return {"success": True, "data": saved}


@router.post("/publisher/artifacts/upload-part")
async def publisher_upload_artifact_part(
    request: Request,
    upload_id: str = Query(..., min_length=6, max_length=64),
    cap_id: str = Query(..., min_length=1, max_length=64),
    version: str = Query(..., min_length=1, max_length=32),
    part_index: int = Query(..., ge=0, le=4999),
    total_parts: int = Query(..., ge=1, le=5000),
    filename: str = Query(default="bundle.zip", min_length=1, max_length=180),
    stream_auth: tuple[dict[str, Any], str] = Depends(verify_edge_stream_request),
) -> dict[str, Any]:
    """受控研发节点分片上传单个资产分块（每片独立 Ed25519 + SHA-256 验签，防代理/隧道大包断流）。"""
    node, expected_part_sha = stream_auth
    market_gate_service.assert_publisher_permission(node)
    existing = await MasterRepository.get_capability(cap_id)
    if existing:
        owner = str(existing.get("owner_node_id") or "")
        if owner and owner != str(node["node_id"]) and str(node.get("bound_role") or "") != "hq_admin":
            raise HTTPException(status_code=403, detail="NOT_CAPABILITY_OWNER")

    res = await artifact_storage_service.save_artifact_part(
        upload_id=upload_id,
        node_id=str(node["node_id"]),
        cap_id=cap_id,
        version=version,
        part_index=part_index,
        total_parts=total_parts,
        filename=filename,
        chunk_iter=request.stream(),
        expected_part_sha256=expected_part_sha,
    )
    return {"success": True, "data": res}


@router.post("/publisher/artifacts/upload-complete")
async def publisher_complete_multipart_artifact(
    payload: EdgeArtifactUploadCompleteRequest,
    node: dict[str, Any] = Depends(verify_edge_node_request),
) -> dict[str, Any]:
    """合并分片上传的所有分块并校验整包 SHA-256 完整性。"""
    market_gate_service.assert_publisher_permission(node)
    existing = await MasterRepository.get_capability(payload.cap_id)
    if existing:
        owner = str(existing.get("owner_node_id") or "")
        if owner and owner != str(node["node_id"]) and str(node.get("bound_role") or "") != "hq_admin":
            raise HTTPException(status_code=403, detail="NOT_CAPABILITY_OWNER")

    saved = await artifact_storage_service.complete_multipart_upload(
        upload_id=payload.upload_id,
        node_id=str(node["node_id"]),
        cap_id=payload.cap_id,
        version=payload.version,
        filename=payload.filename,
        total_parts=payload.total_parts,
        expected_sha256=payload.expected_sha256,
    )
    return {"success": True, "data": saved}


@router.post("/publisher/capabilities")
async def publisher_push_capability(
    payload: EdgePublisherPushRequest,
    node: dict[str, Any] = Depends(verify_edge_node_request),
) -> dict[str, Any]:
    """开发端推送新能力或迭代版本至主控（自动执行 Test Gate，按节点权限决定建草稿或直通上架）。"""
    res = await market_gate_service.publisher_push_capability(node, payload)
    return {"success": True, "data": res}


@router.get("/publisher/capabilities")
async def publisher_list_my_capabilities(
    node: dict[str, Any] = Depends(verify_edge_node_request),
) -> dict[str, Any]:
    """查询本节点发布的全部能力及其主控状态、下载与调用次数统计。"""
    market_gate_service.assert_publisher_permission(node)
    role = str(node.get("bound_role") or "guest")
    filter_owner = None if role == "hq_admin" else str(node["node_id"])
    items = await MasterRepository.list_capabilities(owner_node_id=filter_owner)
    watermarks = await MasterRepository.get_version_watermarks_map()
    return {
        "success": True,
        "data": {
            "node_id": str(node["node_id"]),
            "can_publish_market": True,
            "auto_publish_market": market_gate_service.can_node_auto_publish(node),
            "items": items,
            "version_watermarks": watermarks,
        },
    }


@router.get("/publisher/capabilities/{cap_id}/insights")
async def publisher_get_capability_insights(
    cap_id: str,
    node: dict[str, Any] = Depends(verify_edge_node_request),
) -> dict[str, Any]:
    """查看己方发布能力在主控端的统计详情、跨客户端操作日志与智能体使用反馈。"""
    market_gate_service.assert_publisher_permission(node)
    insights = await MasterRepository.get_capability_insights(cap_id)
    if not insights:
        raise HTTPException(status_code=404, detail="CAPABILITY_NOT_FOUND")
    cap = insights["capability"]
    owner = str(cap.get("owner_node_id") or "")
    if owner and owner != str(node["node_id"]) and str(node.get("bound_role") or "") != "hq_admin":
        raise HTTPException(status_code=403, detail="NOT_CAPABILITY_OWNER")
    return {"success": True, "data": insights}


@router.post("/publisher/capabilities/{cap_id}/versions/{version}/test")
async def publisher_run_test_gate(
    cap_id: str,
    version: str,
    node: dict[str, Any] = Depends(verify_edge_node_request),
) -> dict[str, Any]:
    """开发端触发自有能力指定版本的 Test Gate 门禁校验。"""
    market_gate_service.assert_publisher_permission(node)
    cap = await MasterRepository.get_capability(cap_id)
    if not cap:
        raise HTTPException(status_code=404, detail="CAPABILITY_NOT_FOUND")
    owner = str(cap.get("owner_node_id") or "")
    if owner and owner != str(node["node_id"]) and str(node.get("bound_role") or "") != "hq_admin":
        raise HTTPException(status_code=403, detail="NOT_CAPABILITY_OWNER")
    res = await market_gate_service.run_capability_version_test(cap_id, version)
    return {"success": True, "data": res}


@router.delete("/publisher/capabilities/{cap_id}/versions/{version}")
async def publisher_withdraw_capability_version(
    cap_id: str,
    version: str,
    node: dict[str, Any] = Depends(verify_edge_node_request),
) -> dict[str, Any]:
    """开发端主动撤回等待测试或等待审核的非正式发布版本，便于修改后重传。"""
    res = await market_gate_service.withdraw_publisher_capability_version(node, cap_id, version)
    return {"success": True, "data": res}


@router.get("/artifacts/{cap_id}/{version}")
async def edge_download_capability_artifact(
    cap_id: str,
    version: str,
    request: Request,
    node: dict[str, Any] = Depends(verify_edge_node_request),
) -> StreamingResponse:
    """授权边缘节点按 HTTP Range 断点续传流式下载托管资产包。"""
    await market_gate_service.assert_market_approved(node)
    node_id = str(node["node_id"])
    cap = await MasterRepository.get_capability(cap_id)
    if not cap:
        raise HTTPException(status_code=404, detail="CAPABILITY_NOT_FOUND")

    # 校验有效授权（所有者或 hq_admin 为调试包也可拉取）
    is_owner_or_hq = (str(cap.get("owner_node_id") or "") == node_id) or (
        str(node.get("bound_role") or "") == "hq_admin"
    )
    if not is_owner_or_hq:
        ents = await MasterRepository.list_active_entitlements_with_versions(node_id)
        if not any(str(e["cap_id"]) == cap_id and str(e["granted_version"]) == version for e in ents):
            raise HTTPException(status_code=403, detail="CAPABILITY_NOT_AUTHORIZED")

    ver_row = await MasterRepository.get_capability_version(cap_id, version)
    if not ver_row:
        raise HTTPException(status_code=404, detail="CAPABILITY_VERSION_NOT_FOUND")
    if int(ver_row.get("artifact_pruned") or 0) == 1:
        raise HTTPException(status_code=410, detail="ARTIFACT_VERSION_PRUNED")

    oss_key = str(ver_row.get("oss_object_key") or "").strip()
    local_path = artifact_storage_service.resolve_local_artifact_path(oss_key)
    if not local_path:
        raise HTTPException(status_code=404, detail="ARTIFACT_FILE_NOT_FOUND")

    total_size = local_path.stat().st_size
    sha256 = str(ver_row.get("artifact_sha256") or "")
    byte_range = parse_range_header(request.headers.get("range"), total_size)

    common_headers = {
        "Accept-Ranges": "bytes",
        "X-Artifact-SHA256": sha256,
        "Content-Disposition": f'attachment; filename="{local_path.name}"',
    }
    if sha256:
        common_headers["ETag"] = f'"{sha256}"'

    if byte_range is not None:
        start, end = byte_range
        content_len = (end - start) + 1
        return StreamingResponse(
            iter_file_range(local_path, start, end),
            status_code=206,
            media_type="application/octet-stream",
            headers={
                **common_headers,
                "Content-Range": f"bytes {start}-{end}/{total_size}",
                "Content-Length": str(content_len),
            },
        )

    return StreamingResponse(
        iter_file_range(local_path, 0, total_size - 1),
        status_code=200,
        media_type="application/octet-stream",
        headers={
            **common_headers,
            "Content-Length": str(total_size),
        },
    )


@router.post("/capabilities/feedback")
async def submit_capability_feedback(
    payload: EdgeCapabilityFeedbackRequest,
    node: dict[str, Any] = Depends(verify_edge_node_request),
) -> dict[str, Any]:
    """接收下游边缘节点提交的用户显式点赞/点踩与智能体使用反馈。"""
    res = await market_gate_service.ingest_capability_feedback(node, payload)
    return {"success": True, "data": res}

