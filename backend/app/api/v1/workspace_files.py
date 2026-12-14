"""工作区 IDE 文件树与代码编辑 API 路由。"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field

from ...service.workspace_file_service import WorkspaceFileService

router = APIRouter(prefix="/workspaces/{ws_id}", tags=["WorkspaceFiles"])


class WorkspaceFileSavePayload(BaseModel):
    """保存文件内容请求体。"""

    path: str = Field(..., min_length=1, description="工作区相对文件路径")
    content: str = Field(..., description="UTF-8 文本内容")
    expected_mtime: float | None = Field(default=None, description="乐观锁预期的文件修改时间戳")


class WorkspaceFsCreatePayload(BaseModel):
    """新建文件或目录请求体。"""

    path: str = Field(..., min_length=1, description="待创建的工作区相对路径")
    type: Literal["file", "dir"] = Field(default="file", description="节点类型")
    content: str = Field(default="", description="新建文件时的初始文本内容")


class WorkspaceFsRenamePayload(BaseModel):
    """重命名或移动文件/目录请求体。"""

    old_path: str = Field(..., min_length=1, description="原相对路径")
    new_path: str = Field(..., min_length=1, description="新相对路径")


def _raise_mapped_http_error(exc: Exception) -> None:
    if isinstance(exc, PermissionError):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    if isinstance(exc, FileNotFoundError):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if isinstance(exc, FileExistsError):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    if isinstance(exc, ValueError):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)) from exc


@router.get("/tree")
async def get_workspace_tree(
    ws_id: str,
    path: str = Query(default="", description="相对子目录路径，留空表示根目录"),
    show_hidden: bool = Query(default=False, description="是否显示以点开头的隐藏文件"),
):
    """懒加载获取工作区目录树节点列表。"""
    try:
        return await WorkspaceFileService.list_tree(ws_id, path, show_hidden=show_hidden)
    except Exception as exc:
        _raise_mapped_http_error(exc)


@router.get("/file")
async def get_workspace_file(
    ws_id: str,
    path: str = Query(..., min_length=1, description="工作区相对文件路径"),
):
    """读取工作区文本文件内容及元数据。"""
    try:
        return await WorkspaceFileService.read_file(ws_id, path)
    except Exception as exc:
        _raise_mapped_http_error(exc)


@router.put("/file")
async def save_workspace_file(ws_id: str, payload: WorkspaceFileSavePayload):
    """保存编辑后的文件内容，返回最新 mtime 与大小供前端更新状态。"""
    try:
        return await WorkspaceFileService.save_file(
            ws_id,
            payload.path,
            payload.content,
            expected_mtime=payload.expected_mtime,
        )
    except Exception as exc:
        _raise_mapped_http_error(exc)


@router.post("/fs/create", status_code=status.HTTP_201_CREATED)
async def create_workspace_fs_entry(ws_id: str, payload: WorkspaceFsCreatePayload):
    """在工作区内新建文件或文件夹。"""
    try:
        return await WorkspaceFileService.create_entry(
            ws_id,
            payload.path,
            payload.type,
            content=payload.content,
        )
    except Exception as exc:
        _raise_mapped_http_error(exc)


@router.post("/fs/rename")
async def rename_workspace_fs_entry(ws_id: str, payload: WorkspaceFsRenamePayload):
    """重命名或移动工作区内的文件或文件夹。"""
    try:
        return await WorkspaceFileService.rename_entry(ws_id, payload.old_path, payload.new_path)
    except Exception as exc:
        _raise_mapped_http_error(exc)


@router.delete("/fs")
async def delete_workspace_fs_entry(
    ws_id: str,
    path: str = Query(..., min_length=1, description="待删除的工作区相对路径"),
):
    """删除工作区内的文件、目录或软链接（软链接直接 unlink）。"""
    try:
        return await WorkspaceFileService.delete_entry(ws_id, path)
    except Exception as exc:
        _raise_mapped_http_error(exc)
