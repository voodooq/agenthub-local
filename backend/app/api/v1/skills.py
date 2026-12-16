"""
技能 (Skills) 检索与工作区沙盒管理路由
"""
import asyncio
from typing import Literal
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from ...core.logging_config import logger
from ...repository.workspace_repository import WorkspaceRepository
from ...skills.skill_service import SkillService
from ...skills.skill_version_service import (
    get_skill_version_detail,
    list_skill_versions,
    rollback_skill_version,
)

router = APIRouter(prefix="/skills", tags=["Skills & MCP"])


class WorkspaceSkillCreateRequest(BaseModel):
    workspace_id: str = Field(..., description="归属工作区 ID")
    name: str = Field(..., description="技能英文标识")
    command: str = Field(..., description="呼出快捷指令 (如 /test)")
    description: str = Field(..., description="技能简要说明")
    sop_content: str = Field(..., description="Markdown 格式 SOP 执行规程")
    mcp_servers: list[str] = Field(default_factory=list, description="该技能关联绑定的 MCP 服务名称列表（支持多选）")


class SkillMcpBindRequest(BaseModel):
    """更新已有工作区技能关联的 MCP 服务列表"""

    workspace_id: str = Field(..., description="归属工作区 ID")
    mcp_servers: list[str] = Field(default_factory=list, description="关联绑定的 MCP 服务名称列表")


class SkillRollbackRequest(BaseModel):
    """按历史版本快照回滚 Skill"""

    version_id: str = Field(..., description="目标历史版本快照 ID")
    workspace_id: str | None = Field(default=None, description="可选归属工作区 ID")


class SkillUpdateRequest(BaseModel):
    """原地更新已有 Skill 的元数据与 SOP 正文"""

    workspace_id: str | None = Field(default=None, description="可选归属工作区 ID")
    command: str = Field(..., description="呼出快捷指令 (如 /test)")
    version: str = Field(default="1.0.0", description="技能版本号")
    description: str = Field(default="", description="技能简要说明")
    sop_content: str = Field(..., description="Markdown 格式 SOP 执行规程")
    mcp_servers: list[str] = Field(default_factory=list, description="关联绑定的 MCP 服务名称列表")
    scope: Literal["workspace", "global"] | None = Field(default=None, description="目标写入作用域（不传则自动沿用当前作用域）")


class SkillScopeSwitchRequest(BaseModel):
    """切换 Skill 作用域（工作区专属 <-> 全局底座）"""

    workspace_id: str | None = Field(default=None, description="当前工作区 ID")
    target_scope: Literal["workspace", "global"] = Field(..., description="目标作用域")


@router.get("")
async def list_skills(
    workspace_id: str | None = Query(None),
    include_content: bool = Query(False, description="是否一并返回完整 SOP 正文，列表页默认 False 仅返摘要"),
    refresh: bool = Query(False, description="是否强制绕过列表短窗口快照缓存即时重扫磁盘"),
):
    """
    获取可用技能列表（若提供 workspace_id 则合并该工作区的 L2 专属技能与 L1 底座技能）。
    在线程池执行磁盘扫描，避免大量技能文件 I/O 阻塞异步事件循环。
    """
    ws_root = None
    if workspace_id:
        ws_root = await WorkspaceRepository.get_root_path_by_id(workspace_id)

    service = SkillService(workspace_root=ws_root)
    skills = await asyncio.to_thread(
        service.list_all_skills,
        include_content=include_content,
        force_refresh=refresh,
    )
    return {"skills": skills, "total": len(skills)}


@router.get("/{name}")
async def get_skill_detail(name: str, workspace_id: str | None = Query(None)):
    """
    按需获取单个指定技能的 SOP 明文规程
    """
    ws_root = None
    if workspace_id:
        ws_root = await WorkspaceRepository.get_root_path_by_id(workspace_id)

    service = SkillService(workspace_root=ws_root)
    detail = await asyncio.to_thread(service.get_skill_detail, name)
    if not detail:
        raise HTTPException(status_code=404, detail=f"未找到技能: {name}")
    return detail


@router.post("")
async def create_workspace_skill(req: WorkspaceSkillCreateRequest):
    """
    在工作区物理路径下创建或覆盖 L2 专属技能 (<workspace>/skills/<name>/SKILL.md)
    """
    ws_root = await WorkspaceRepository.get_root_path_by_id(req.workspace_id)
    if not ws_root:
        raise HTTPException(status_code=404, detail="工作区不存在")

    service = SkillService(workspace_root=ws_root)
    try:
        saved = await asyncio.to_thread(
            service.save_workspace_skill,
            skill_name=req.name,
            command=req.command,
            description=req.description,
            sop_content=req.sop_content,
            mcp_servers=req.mcp_servers,
        )
        return {"success": True, "skill": saved}
    except Exception as e:
        logger.error(f"创建工作区技能失败: {e}")
        raise HTTPException(status_code=400, detail=str(e))


@router.put("/{name}")
async def update_skill(name: str, req: SkillUpdateRequest):
    """更新指定技能的指令、版本号、描述、SOP 正文及关联 MCP（支持工作区专属与全局底座）"""
    ws_root = await WorkspaceRepository.get_root_path_by_id(req.workspace_id) if req.workspace_id else None
    if req.workspace_id and not ws_root:
        raise HTTPException(status_code=404, detail="工作区不存在")

    service = SkillService(workspace_root=ws_root)
    try:
        updated = await asyncio.to_thread(
            service.save_skill,
            skill_name=name,
            command=req.command,
            description=req.description,
            sop_content=req.sop_content,
            version=req.version,
            mcp_servers=req.mcp_servers,
            scope=req.scope,
        )
        latest_skills = await asyncio.to_thread(service.list_all_skills, include_content=False, force_refresh=True)
        return {"success": True, "skill": updated, "skills": latest_skills}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.put("/{name}/scope")
async def switch_skill_scope(name: str, req: SkillScopeSwitchRequest):
    """切换指定技能的作用域：工作区专属 (workspace) <-> 全局底座 (global)"""
    ws_root = await WorkspaceRepository.get_root_path_by_id(req.workspace_id) if req.workspace_id else None
    if req.workspace_id and not ws_root:
        raise HTTPException(status_code=404, detail="工作区不存在")

    service = SkillService(workspace_root=ws_root)
    try:
        updated = await asyncio.to_thread(
            service.switch_skill_scope,
            skill_name=name,
            target_scope=req.target_scope,
        )
        if not updated:
            raise HTTPException(status_code=404, detail=f"未找到技能: {name}")
        latest_skills = await asyncio.to_thread(service.list_all_skills, include_content=False, force_refresh=True)
        return {"success": True, "skill": updated, "skills": latest_skills}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.put("/{name}/mcp-servers")
async def update_workspace_skill_mcp_servers(name: str, req: SkillMcpBindRequest):
    """更新指定工作区专属技能关联绑定的 MCP 服务列表（支持多选）"""
    ws_root = await WorkspaceRepository.get_root_path_by_id(req.workspace_id)
    if not ws_root:
        raise HTTPException(status_code=404, detail="工作区不存在")

    service = SkillService(workspace_root=ws_root)
    try:
        updated = await asyncio.to_thread(
            service.update_workspace_skill_mcp_servers,
            skill_name=name,
            mcp_servers=req.mcp_servers,
        )
        if not updated:
            raise HTTPException(status_code=404, detail=f"未找到工作区专属技能: {name}")
        return {"success": True, "skill": updated}
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/{name}")
async def delete_workspace_skill(name: str, workspace_id: str = Query(..., description="工作区 ID")):
    """
    删除指定工作区私有专属技能
    """
    ws_root = await WorkspaceRepository.get_root_path_by_id(workspace_id)
    if not ws_root:
        raise HTTPException(status_code=404, detail="工作区不存在")

    service = SkillService(workspace_root=ws_root)
    deleted = await asyncio.to_thread(service.delete_workspace_skill, name)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"未找到可删除的工作区专属技能: {name}")
    return {"success": True, "deleted": name}


@router.get("/{name}/versions")
async def list_workspace_skill_versions(name: str, workspace_id: str | None = Query(None)):
    """获取指定技能的历史版本快照列表（按时间倒序）"""
    ws_root = await WorkspaceRepository.get_root_path_by_id(workspace_id) if workspace_id else None
    service = SkillService(workspace_root=ws_root)
    skill_dir = await asyncio.to_thread(service.resolve_skill_dir, name)
    if not skill_dir:
        raise HTTPException(status_code=404, detail=f"未找到技能: {name}")
    return await asyncio.to_thread(list_skill_versions, skill_dir)


@router.get("/{name}/versions/{version_id}")
async def get_workspace_skill_version_detail(
    name: str,
    version_id: str,
    workspace_id: str | None = Query(None),
):
    """获取指定历史版本快照的完整内容与解析正文"""
    ws_root = await WorkspaceRepository.get_root_path_by_id(workspace_id) if workspace_id else None
    service = SkillService(workspace_root=ws_root)
    skill_dir = await asyncio.to_thread(service.resolve_skill_dir, name)
    if not skill_dir:
        raise HTTPException(status_code=404, detail=f"未找到技能: {name}")
    try:
        detail = await asyncio.to_thread(get_skill_version_detail, skill_dir, version_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not detail:
        raise HTTPException(status_code=404, detail=f"未找到历史版本: {version_id}")
    return detail


@router.post("/{name}/rollback")
async def rollback_workspace_skill(name: str, req: SkillRollbackRequest):
    """将技能一键回滚到指定的历史版本快照，并强制刷新服务端缓存"""
    ws_root = await WorkspaceRepository.get_root_path_by_id(req.workspace_id) if req.workspace_id else None
    service = SkillService(workspace_root=ws_root)
    skill_dir = await asyncio.to_thread(service.resolve_skill_dir, name)
    if not skill_dir:
        raise HTTPException(status_code=404, detail=f"未找到技能: {name}")
    try:
        res = await asyncio.to_thread(rollback_skill_version, skill_dir, req.version_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))

    latest_detail = await asyncio.to_thread(service.get_skill_detail, name)
    latest_skills = await asyncio.to_thread(service.list_all_skills, include_content=False, force_refresh=True)
    return {
        "success": True,
        "skill": latest_detail or res,
        "skills": latest_skills,
        "rolled_back_to": res["rolled_back_to"],
    }
