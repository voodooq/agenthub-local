"""
主控端管理员控制台 API 路由（/api/v1/master/admin/*）。
受本机 X-Access-Token 或独立 MASTER_ADMIN_TOKEN 双重保护。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile

from ...repository.master_repository import MasterRepository
from ...schema.master_edge_schema import (
    CreateCapabilityRequest,
    CreateCapabilityVersionRequest,
    CreateNodeTokenRequest,
    KillSwitchRequest,
    MasterRunbookTestExecuteRequest,
    ProbeSshHostKeyRequest,
    PublishCapabilityVersionRequest,
    ReissueNodeTokenRequest,
    ReviewEntitlementRequest,
    ReviewMarketRequest,
    UpdateMasterNodeConfigRequest,
    UpdateNodePublisherRoleRequest,
)
from ...core.config import normalize_agenthub_role
from ...service.master.artifact_storage_service import artifact_storage_service
from ...service.master.dashboard_service import master_dashboard_service
from ...service.master.edge_auth_guard import verify_master_admin_role_and_access
from ...service.master.market_gate_service import (
    generate_ephemeral_ssh_keypair,
    market_gate_service,
    probe_ssh_host_key,
)
from ...service.master.retro_inbox_service import retro_inbox_service

router = APIRouter(
    prefix="/master/admin",
    tags=["MasterAdmin"],
    dependencies=[Depends(verify_master_admin_role_and_access)],
)


@router.get("/auth/session")
async def get_master_admin_session(
    admin_actor: str = Depends(verify_master_admin_role_and_access),
) -> dict[str, Any]:
    """校验当前主控管理端访问凭证是否有效（供远程域名浏览器登录框验证使用）。"""
    from ...core.config import settings

    return {
        "success": True,
        "data": {
            "actor": admin_actor,
            "agenthub_role": normalize_agenthub_role(settings.agenthub_role),
            "remote_auth_enabled": bool((settings.master_admin_token or "").strip()),
        },
    }


@router.get("/nodes")
async def list_master_nodes() -> dict[str, Any]:
    """获取全部注册节点列表（剥离激活码哈希）。"""
    items = await MasterRepository.list_nodes()
    for it in items:
        it.pop("activation_token_hash", None)
    return {"success": True, "data": items}


@router.post("/nodes")
async def create_master_node(payload: CreateNodeTokenRequest) -> dict[str, Any]:
    """创建边缘节点并生成一次性明文激活码（24h 有效期）。"""
    res = await market_gate_service.create_activation_node(payload)
    res["node"].pop("activation_token_hash", None)
    return {"success": True, "data": res}


@router.patch("/nodes/{node_id}")
async def update_master_node_config(
    node_id: str,
    payload: UpdateMasterNodeConfigRequest,
    admin_actor: str = Depends(verify_master_admin_role_and_access),
) -> dict[str, Any]:
    """在线修改节点名称、单位、角色、作用域、目录范围、开发上架权与离线租约时长。"""
    updated = await market_gate_service.update_node_config(node_id, payload, actor=admin_actor)
    return {"success": True, "data": updated}


@router.post("/nodes/{node_id}/reissue-token")
async def reissue_master_node_token(
    node_id: str,
    payload: ReissueNodeTokenRequest | None = None,
    admin_actor: str = Depends(verify_master_admin_role_and_access),
) -> dict[str, Any]:
    """为未吊销的已有节点重新生成 24h 一次性重绑码（保留已批准权限与授权列表）。"""
    req = payload or ReissueNodeTokenRequest()
    res = await market_gate_service.reissue_activation_token(
        node_id,
        ttl_hours=req.ttl_hours,
        reason=req.reason,
        actor=admin_actor,
    )
    return {"success": True, "data": res}


@router.post("/nodes/{node_id}/kill-switch")
async def kill_switch_node(node_id: str, payload: KillSwitchRequest) -> dict[str, Any]:
    """一键暂停、吊销或恢复边缘节点。"""
    updated = await market_gate_service.kill_switch_node(node_id, payload)
    updated.pop("activation_token_hash", None)
    return {"success": True, "data": updated}


@router.delete("/nodes/{node_id}")
async def delete_master_node(node_id: str) -> dict[str, Any]:
    """删除未激活或已吊销的边缘节点记录。"""
    res = await market_gate_service.delete_node(node_id)
    return {"success": True, "data": res}


@router.post("/nodes/{node_id}/publisher-role")
async def update_node_publisher_role(
    node_id: str,
    payload: UpdateNodePublisherRoleRequest,
) -> dict[str, Any]:
    """为指定边缘节点授予或收回开发上架权（can_publish_market）及直通上架白名单（auto_publish_market）。"""
    updated = await MasterRepository.update_node_publisher_role(
        node_id,
        can_publish_market=payload.can_publish_market,
        auto_publish_market=payload.auto_publish_market,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="目标节点不存在")
    updated.pop("activation_token_hash", None)
    return {"success": True, "data": updated}


@router.get("/market/requests")
async def list_market_access_requests(status: str | None = Query(default=None)) -> dict[str, Any]:
    """查询市场准入申请列表。"""
    items = await MasterRepository.list_market_requests(status=status)
    return {"success": True, "data": items}


@router.post("/market/requests/{request_id}/review")
async def review_market_access_request(
    request_id: str,
    payload: ReviewMarketRequest,
    admin_actor: str = Depends(verify_master_admin_role_and_access),
) -> dict[str, Any]:
    """审批节点市场准入申请。"""
    res = await market_gate_service.review_market_request(request_id, payload, reviewed_by=admin_actor)
    return {"success": True, "data": res}


@router.get("/capabilities")
async def list_master_capabilities() -> dict[str, Any]:
    """获取全部能力元信息、多版本历史快照及脱敏保险箱摘要（绝不回传私钥）。"""
    items = await market_gate_service.list_capabilities_with_vault_summaries()
    return {"success": True, "data": items}


@router.post("/runbooks/ssh/probe-host-key")
async def probe_master_runbook_ssh_host_key(
    payload: ProbeSshHostKeyRequest,
) -> dict[str, Any]:
    """管理员只读探测远程 SSH Host 公钥与 SHA256 指纹（非 shell ssh-keyscan，5s 超时）。"""
    res = await probe_ssh_host_key(payload.host, payload.port)
    return {"success": True, "data": res}


@router.post("/runbooks/ssh/generate-keypair")
async def generate_master_runbook_ssh_keypair() -> dict[str, Any]:
    """为管理员生成隔离专用的无密码 Ed25519 OpenSSH 密钥对（不落盘）。"""
    res = generate_ephemeral_ssh_keypair()
    return {"success": True, "data": res}


@router.post("/capabilities/{cap_id}/runbook/test-execute")
async def test_execute_master_runbook(
    cap_id: str,
    payload: MasterRunbookTestExecuteRequest,
    admin_actor: str = Depends(verify_master_admin_role_and_access),
) -> dict[str, Any]:
    """主控管理员试跑 Runbook（DRAFT 前置强制校验 Test Gate）。"""
    res = await market_gate_service.test_execute_master_runbook(
        cap_id,
        payload,
        admin_actor=admin_actor,
    )
    return {"success": bool(res.get("success")), "data": res}


@router.post("/capabilities")
async def create_master_capability(payload: CreateCapabilityRequest) -> dict[str, Any]:
    """创建新能力及首个版本草稿。"""
    res = await market_gate_service.create_capability(payload)
    return {"success": True, "data": res}


@router.post("/capabilities/{cap_id}/versions")
async def create_master_capability_version(
    cap_id: str,
    payload: CreateCapabilityVersionRequest,
) -> dict[str, Any]:
    """为已有能力创建新版 DRAFT 草稿（不影响线上已发布版本）。"""
    res = await market_gate_service.create_capability_version(cap_id, payload)
    return {"success": True, "data": res}


@router.post("/capabilities/{cap_id}/versions/{version}/test")
async def test_master_capability_version(cap_id: str, version: str) -> dict[str, Any]:
    """对指定版本执行强制自动化测试门禁。"""
    res = await market_gate_service.run_capability_version_test(cap_id, version)
    return {"success": True, "data": res}


@router.post("/capabilities/{cap_id}/publish")
async def publish_master_capability_version(
    cap_id: str,
    payload: PublishCapabilityVersionRequest,
) -> dict[str, Any]:
    """原子发布指定版本或回滚至历史稳定版。"""
    res = await market_gate_service.publish_capability_version(cap_id, payload.version)
    return {"success": True, "data": res}


@router.delete("/capabilities/{cap_id}")
async def delete_master_capability(
    cap_id: str,
    admin_actor: str = Depends(verify_master_admin_role_and_access),
) -> dict[str, Any]:
    """主控管理员强制删除任意状态能力及其全部版本、授权与磁盘资产包。"""
    res = await market_gate_service.delete_capability(cap_id, actor=admin_actor)
    return {"success": True, "data": res}


@router.delete("/capabilities/{cap_id}/versions/{version}")
async def delete_master_capability_version(
    cap_id: str,
    version: str,
    admin_actor: str = Depends(verify_master_admin_role_and_access),
) -> dict[str, Any]:
    """主控管理员删除能力指定版本（含线上异常版本下架删除，便于客户端重传）。"""
    res = await market_gate_service.delete_capability_version(cap_id, version, actor=admin_actor)
    return {"success": True, "data": res}


@router.post("/capabilities/artifacts/upload")
async def upload_master_capability_artifact(
    cap_id: str = Form(...),
    version: str = Form(...),
    expected_sha256: str = Form(default=""),
    file: UploadFile = File(...),
) -> dict[str, Any]:
    """主控管理员直接流式上传能力二进制归档包（.ahkb/.ahskill/.ahwiki/.zip）。"""
    saved = await artifact_storage_service.save_uploaded_artifact(
        cap_id=cap_id,
        version=version,
        upload_file=file,
        expected_sha256=expected_sha256,
    )
    return {"success": True, "data": saved}


@router.get("/capabilities/{cap_id}/insights")
async def get_master_capability_insights(cap_id: str) -> dict[str, Any]:
    """查看单能力主控状态、各版本下载/调用统计、下游版本分布、操作日志及反馈详情。"""
    insights = await MasterRepository.get_capability_insights(cap_id)
    if not insights:
        raise HTTPException(status_code=404, detail="能力不存在")
    return {"success": True, "data": insights}


@router.get("/entitlements")
async def list_master_entitlements(
    node_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> dict[str, Any]:
    """查询节点能力授权与待审批申请。"""
    items = await MasterRepository.list_entitlements(node_id=node_id, status=status)
    return {"success": True, "data": items}


@router.post("/entitlements/{entitlement_id}/review")
async def review_master_entitlement(
    entitlement_id: int,
    payload: ReviewEntitlementRequest,
    admin_actor: str = Depends(verify_master_admin_role_and_access),
) -> dict[str, Any]:
    """审批节点单项能力调用申请。"""
    res = await market_gate_service.review_entitlement(
        entitlement_id,
        payload,
        granted_by=admin_actor,
    )
    return {"success": True, "data": res}


@router.post("/entitlements/{entitlement_id}/revoke")
async def force_uninstall_master_entitlement(
    entitlement_id: int,
    payload: dict[str, Any] | None = None,
    admin_actor: str = Depends(verify_master_admin_role_and_access),
) -> dict[str, Any]:
    """强制吊销已授权能力并通知客户端在下次同步/心跳时彻底卸载。"""
    reason = str((payload or {}).get("reason") or "主控管理员强制卸载并吊销授权")
    res = await market_gate_service.revoke_entitlement(
        entitlement_id,
        granted_by=admin_actor,
        reason=reason,
    )
    return {"success": True, "data": res}


@router.get("/audit/logs")
async def list_master_security_audit_logs(
    node_id: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, Any]:
    """查询主控侧安全探测与节点审计日志。"""
    items = await MasterRepository.list_security_audit_logs(node_id=node_id, limit=limit)
    return {"success": True, "data": items}


@router.get("/retrospectives/inbox")
async def list_retro_inbox(status: str = Query(default="OPEN")) -> dict[str, Any]:
    """查询按 (cap_id, cluster_key) 聚合的复盘优化待办箱。"""
    items = await retro_inbox_service.list_clustered_inbox(status=status)
    return {"success": True, "data": items}


@router.post("/retrospectives/adopt")
async def adopt_retro_cluster_to_draft(payload: dict[str, Any]) -> dict[str, Any]:
    """一键采纳复盘聚类并生成新版 DRAFT（不影响线上运行版本）。"""
    res = await retro_inbox_service.adopt_to_new_draft(
        cap_id=str(payload.get("cap_id") or ""),
        cluster_key=str(payload.get("cluster_key") or ""),
        new_version=str(payload.get("new_version") or ""),
        sanitized_meta=payload.get("sanitized_meta") if isinstance(payload.get("sanitized_meta"), dict) else None,
        change_log=str(payload.get("change_log") or ""),
    )
    return {"success": True, "data": res}


@router.get("/dashboard/overview")
async def get_master_dashboard_overview(
    node_id: str | None = Query(default=None, max_length=64),
    category: str = Query(default="all", max_length=32),
    level: str | None = Query(default=None, max_length=16),
    limit: int = Query(default=80, ge=1, le=150),
) -> dict[str, Any]:
    """获取主控端全局态势大屏聚合数据（含三态节点矩阵、24h 趋势与四类消息详情流）。"""
    data = await master_dashboard_service.get_overview(
        node_id=node_id,
        category=category,
        level=level,
        limit=limit,
    )
    return {"success": True, "data": data}


@router.get("/dashboard/nodes/{node_id}")
async def get_master_dashboard_node_detail(node_id: str) -> dict[str, Any]:
    """获取单个边缘客户端节点全息详情、已授权能力列表与专属历史消息。"""
    data = await master_dashboard_service.get_node_detail(node_id)
    if not data:
        raise HTTPException(status_code=404, detail="目标客户端节点不存在")
    return {"success": True, "data": data}


