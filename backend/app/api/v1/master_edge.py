"""
主控端边缘节点入站 API 路由（/api/v1/master/edge/*）。
安全红线：全部接口均在路由层强制执行 Ed25519 签名 + 时间窗 + NonceTTLCache 防重放校验。
"""
from __future__ import annotations

import gzip
import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from ...schema.master_edge_schema import (
    EdgeActivateRequest,
    EdgeCapabilityApplyRequest,
    EdgeHeartbeatRequest,
    EdgeMarketAccessApplyRequest,
)
from ...service.master.audit_risk_service import audit_risk_service
from ...service.master.edge_auth_guard import (
    verify_activate_pop_signature,
    verify_edge_node_request,
)
from ...service.master.market_gate_service import market_gate_service
from ...service.master.retro_inbox_service import retro_inbox_service

router = APIRouter(prefix="/master/edge", tags=["MasterEdgeGateway"])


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

