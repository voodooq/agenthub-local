'use client';

import React, { useState, useEffect, useCallback, useRef } from 'react';
import {
  ChevronRight,
  ChevronDown,
  Folder,
  FolderOpen,
  FolderInput,
  FileCode2,
  FileText,
  FileJson,
  FilePlus,
  FolderPlus,
  RefreshCw,
  Pencil,
  Trash2,
  Eye,
  EyeOff,
  Loader2,
  Check,
} from 'lucide-react';
import { apiFetch } from '@/utils/apiClient';
import { IdeTreeEntry } from './types';

export interface IdeWorkspaceSummary {
  id: string;
  name: string;
  root_path?: string;
  type?: string;
}

interface FileTreePanelProps {
  workspaceId: string | null;
  workspaceName?: string;
  workspaces?: IdeWorkspaceSummary[];
  activeFilePath: string | null;
  refreshSignal?: number;
  onOpenFile: (relPath: string) => void;
  onSelectWorkspace?: (wsId: string) => void;
  onWorkspaceMounted?: (newWsId: string) => Promise<void> | void;
  onEntryRenamed?: (oldRelPath: string, newRelPath: string, type: 'dir' | 'file') => void;
  onEntryDeleted?: (relPath: string) => void;
  onToast?: (msg: string, type?: 'success' | 'error' | 'info') => void;
}

function getFileIcon(name: string) {
  const low = name.toLowerCase();
  if (low.endsWith('.json') || low.endsWith('.yml') || low.endsWith('.yaml')) {
    return <FileJson className="w-3.5 h-3.5 text-amber-500 shrink-0" />;
  }
  if (
    low.endsWith('.ts') ||
    low.endsWith('.tsx') ||
    low.endsWith('.js') ||
    low.endsWith('.jsx') ||
    low.endsWith('.py') ||
    low.endsWith('.rs') ||
    low.endsWith('.go')
  ) {
    return <FileCode2 className="w-3.5 h-3.5 text-sky-500 shrink-0" />;
  }
  return <FileText className="w-3.5 h-3.5 text-slate-400 dark:text-zinc-400 shrink-0" />;
}

export function FileTreePanel({
  workspaceId,
  workspaceName,
  workspaces = [],
  activeFilePath,
  refreshSignal = 0,
  onOpenFile,
  onSelectWorkspace,
  onWorkspaceMounted,
  onEntryRenamed,
  onEntryDeleted,
  onToast,
}: FileTreePanelProps) {
  const [childrenByDir, setChildrenByDir] = useState<Record<string, IdeTreeEntry[]>>({});
  const [expandedDirs, setExpandedDirs] = useState<Set<string>>(new Set(['']));
  const [loadingDirs, setLoadingDirs] = useState<Set<string>>(new Set());
  const [showHidden, setShowHidden] = useState(false);
  const [selectedDir, setSelectedDir] = useState<string>('');
  const [rootError, setRootError] = useState<string | null>(null);
  const [isWsDropdownOpen, setIsWsDropdownOpen] = useState(false);
  const [isMountingFolder, setIsMountingFolder] = useState(false);
  const wsDropdownRef = useRef<HTMLDivElement | null>(null);
  const onToastRef = useRef(onToast);
  onToastRef.current = onToast;
  const expandedDirsRef = useRef(expandedDirs);
  expandedDirsRef.current = expandedDirs;

  useEffect(() => {
    if (!isWsDropdownOpen) return;
    const handleClickOutside = (ev: MouseEvent) => {
      if (wsDropdownRef.current && !wsDropdownRef.current.contains(ev.target as Node)) {
        setIsWsDropdownOpen(false);
      }
    };
    window.addEventListener('mousedown', handleClickOutside);
    return () => window.removeEventListener('mousedown', handleClickOutside);
  }, [isWsDropdownOpen]);

  const handleMountLocalFolder = async () => {
    if (isMountingFolder) return;
    setIsMountingFolder(true);
    try {
      const selRes = await apiFetch('/api/v1/workspaces/select-folder', { method: 'POST' });
      const selData = await selRes.json().catch(() => ({}));
      let chosenPath = '';
      if (selData.headless_remote) {
        const manual = window.prompt(
          '当前为远程服务器环境，请输入要挂载的服务器目录路径：',
          selData.suggested_root || ''
        );
        chosenPath = (manual || '').trim();
      } else if (!selData.canceled && selData.selected_path) {
        chosenPath = String(selData.selected_path).trim();
      }
      if (!chosenPath) return;

      // 若该路径已在已挂载工作区列表中，直接切换过去
      const normChosen = chosenPath.replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase();
      const existing = workspaces.find(
        (w) =>
          (w.root_path || '').replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase() === normChosen
      );
      if (existing) {
        onSelectWorkspace?.(existing.id);
        onToast?.(`已切换到已挂载工作区: ${existing.name}`, 'info');
        return;
      }

      const folderName = chosenPath.split(/[\\/]/).filter(Boolean).pop() || '本地工作区';
      const createRes = await apiFetch('/api/v1/workspaces', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          name: folderName,
          type: 'local',
          root_path: chosenPath,
        }),
      });
      if (!createRes.ok) {
        const errData = await createRes.json().catch(() => ({}));
        throw new Error(errData.detail || `HTTP ${createRes.status}`);
      }
      const created = await createRes.json();
      await onWorkspaceMounted?.(created.id);
      onToast?.(`已打开并挂载本地工作区: ${created.name || folderName}`, 'success');
    } catch (err: any) {
      onToast?.(`挂载本地目录失败: ${err?.message || err}`, 'error');
    } finally {
      setIsMountingFolder(false);
    }
  };

  const fetchDirEntries = useCallback(
    async (relDir: string, forceHidden = showHidden) => {
      if (!workspaceId) return;
      setLoadingDirs((prev) => new Set(prev).add(relDir));
      try {
        const params = new URLSearchParams();
        if (relDir) params.set('path', relDir);
        if (forceHidden) params.set('show_hidden', 'true');
        const res = await apiFetch(
          `/api/v1/workspaces/${encodeURIComponent(workspaceId)}/tree?${params.toString()}`
        );
        if (!res.ok) {
          const errData = await res.json().catch(() => ({}));
          throw new Error(errData.detail || `HTTP ${res.status}`);
        }
        const data = await res.json();
        setChildrenByDir((prev) => ({
          ...prev,
          [relDir]: Array.isArray(data.entries) ? data.entries : [],
        }));
        if (relDir === '') setRootError(null);
      } catch (err: any) {
        if (relDir === '') {
          setRootError(err?.message || '无法加载工作区目录');
        } else {
          onToastRef.current?.(`加载目录失败: ${err?.message || err}`, 'error');
        }
      } finally {
        setLoadingDirs((prev) => {
          const next = new Set(prev);
          next.delete(relDir);
          return next;
        });
      }
    },
    [workspaceId, showHidden]
  );

  const fetchDirEntriesRef = useRef(fetchDirEntries);
  fetchDirEntriesRef.current = fetchDirEntries;

  // 仅当工作区或隐藏文件开关变化时才重置并重载根目录，避免流式渲染触发树形闪动
  useEffect(() => {
    setChildrenByDir({});
    setExpandedDirs(new Set(['']));
    setSelectedDir('');
    setRootError(null);
    if (workspaceId) {
      void fetchDirEntriesRef.current('');
    }
  }, [workspaceId, showHidden]);

  // 外部变更信号（例如 Agent 修改文件后）静默增量刷新已展开的目录，不清空现有节点
  useEffect(() => {
    if (!workspaceId || refreshSignal === 0) return;
    const dirsToRefresh = Array.from(expandedDirsRef.current);
    if (!dirsToRefresh.includes('')) dirsToRefresh.unshift('');
    dirsToRefresh.forEach((d) => {
      void fetchDirEntriesRef.current(d);
    });
  }, [refreshSignal, workspaceId]);

  const handleToggleDir = (dirRelPath: string) => {
    setSelectedDir(dirRelPath);
    setExpandedDirs((prev) => {
      const next = new Set(prev);
      if (next.has(dirRelPath)) {
        next.delete(dirRelPath);
      } else {
        next.add(dirRelPath);
        if (!childrenByDir[dirRelPath]) {
          void fetchDirEntries(dirRelPath);
        }
      }
      return next;
    });
  };

  const handleRefreshAll = () => {
    if (!workspaceId) return;
    const dirs = Array.from(expandedDirs);
    if (!dirs.includes('')) dirs.unshift('');
    dirs.forEach((d) => {
      void fetchDirEntries(d);
    });
  };

  const handleCreate = async (type: 'file' | 'dir', baseDir?: string) => {
    if (!workspaceId) return;
    const parent = baseDir !== undefined ? baseDir : selectedDir;
    const label = type === 'dir' ? '文件夹' : '文件';
    const rawName = window.prompt(`在 ${parent || '根目录'} 下新建${label}，请输入名称：`);
    const cleanName = (rawName || '').trim().replace(/^[/\\]+|[/\\]+$/g, '');
    if (!cleanName) return;

    const targetRelPath = parent ? `${parent}/${cleanName}` : cleanName;
    try {
      const res = await apiFetch(
        `/api/v1/workspaces/${encodeURIComponent(workspaceId)}/fs/create`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ path: targetRelPath, type, content: '' }),
        }
      );
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errData.detail || `HTTP ${res.status}`);
      }
      const created = await res.json();
      setExpandedDirs((prev) => new Set(prev).add(parent));
      await fetchDirEntries(parent);
      if (type === 'file') {
        onOpenFile(created.rel_path || targetRelPath);
      }
      onToast?.(`已创建${label}: ${cleanName}`, 'success');
    } catch (err: any) {
      onToast?.(`创建${label}失败: ${err?.message || err}`, 'error');
    }
  };

  const handleRename = async (entry: IdeTreeEntry) => {
    if (!workspaceId) return;
    const nextName = window.prompt('重命名为（支持相对当前目录的新名称）：', entry.name);
    const cleanName = (nextName || '').trim();
    if (!cleanName || cleanName === entry.name) return;

    const parts = entry.rel_path.split('/');
    parts.pop();
    const newRelPath = parts.length > 0 ? `${parts.join('/')}/${cleanName}` : cleanName;
    const parentDir = parts.join('/');

    try {
      const res = await apiFetch(
        `/api/v1/workspaces/${encodeURIComponent(workspaceId)}/fs/rename`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ old_path: entry.rel_path, new_path: newRelPath }),
        }
      );
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errData.detail || `HTTP ${res.status}`);
      }
      await fetchDirEntries(parentDir);
      onEntryRenamed?.(entry.rel_path, newRelPath, entry.type);
      onToast?.(`已重命名为 ${cleanName}`, 'success');
    } catch (err: any) {
      onToast?.(`重命名失败: ${err?.message || err}`, 'error');
    }
  };

  const handleDelete = async (entry: IdeTreeEntry) => {
    if (!workspaceId) return;
    const ok = window.confirm(
      entry.type === 'dir'
        ? `确定要删除文件夹「${entry.rel_path}」及其全部内容吗？`
        : `确定要删除文件「${entry.rel_path}」吗？`
    );
    if (!ok) return;

    const parts = entry.rel_path.split('/');
    parts.pop();
    const parentDir = parts.join('/');

    try {
      const res = await apiFetch(
        `/api/v1/workspaces/${encodeURIComponent(workspaceId)}/fs?path=${encodeURIComponent(entry.rel_path)}`,
        { method: 'DELETE' }
      );
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errData.detail || `HTTP ${res.status}`);
      }
      await fetchDirEntries(parentDir);
      onEntryDeleted?.(entry.rel_path);
      onToast?.(`已删除: ${entry.name}`, 'info');
    } catch (err: any) {
      onToast?.(`删除失败: ${err?.message || err}`, 'error');
    }
  };

  const renderNodes = (dirRelPath: string, depth: number) => {
    const entries = childrenByDir[dirRelPath] || [];
    if (entries.length === 0 && !loadingDirs.has(dirRelPath)) {
      return depth === 0 ? (
        <div className="px-3 py-6 text-center text-xs text-muted-foreground">当前目录为空</div>
      ) : null;
    }

    return entries.map((entry) => {
      const isDir = entry.type === 'dir';
      const isExpanded = isDir && expandedDirs.has(entry.rel_path);
      const isActive = !isDir && activeFilePath === entry.rel_path;
      const isSelectedDir = isDir && selectedDir === entry.rel_path;
      const isLoading = loadingDirs.has(entry.rel_path);

      return (
        <div key={entry.rel_path}>
          <div
            onClick={() => {
              if (isDir) {
                handleToggleDir(entry.rel_path);
              } else {
                const parentParts = entry.rel_path.split('/');
                parentParts.pop();
                setSelectedDir(parentParts.join('/'));
                onOpenFile(entry.rel_path);
              }
            }}
            style={{ paddingLeft: `${8 + depth * 14}px` }}
            className={`group flex items-center justify-between pr-1.5 py-1 text-[12px] cursor-pointer select-none transition-colors ${
              isActive
                ? 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 font-medium'
                : isSelectedDir
                  ? 'bg-surface-200/70 text-foreground'
                  : 'text-foreground/85 hover:bg-surface-200/50'
            }`}
          >
            <div className="flex items-center gap-1.5 min-w-0 flex-1">
              {isDir ? (
                isLoading ? (
                  <Loader2 className="w-3.5 h-3.5 text-muted-foreground animate-spin shrink-0" />
                ) : isExpanded ? (
                  <ChevronDown className="w-3.5 h-3.5 text-muted-foreground shrink-0" />
                ) : (
                  <ChevronRight className="w-3.5 h-3.5 text-muted-foreground shrink-0" />
                )
              ) : (
                <span className="w-3.5 shrink-0" />
              )}

              {isDir ? (
                isExpanded ? (
                  <FolderOpen className="w-3.5 h-3.5 text-emerald-500 shrink-0" />
                ) : (
                  <Folder className="w-3.5 h-3.5 text-emerald-500/80 shrink-0" />
                )
              ) : (
                getFileIcon(entry.name)
              )}

              <span className="truncate">{entry.name}</span>
            </div>

            <div
              className="hidden group-hover:flex items-center gap-0.5 shrink-0"
              onClick={(e) => e.stopPropagation()}
            >
              {isDir && (
                <>
                  <button
                    type="button"
                    onClick={() => void handleCreate('file', entry.rel_path)}
                    title="在此目录新建文件"
                    className="p-0.5 rounded hover:bg-surface-300 text-muted-foreground hover:text-foreground"
                  >
                    <FilePlus className="w-3 h-3" />
                  </button>
                  <button
                    type="button"
                    onClick={() => void handleCreate('dir', entry.rel_path)}
                    title="在此目录新建文件夹"
                    className="p-0.5 rounded hover:bg-surface-300 text-muted-foreground hover:text-foreground"
                  >
                    <FolderPlus className="w-3 h-3" />
                  </button>
                </>
              )}
              <button
                type="button"
                onClick={() => void handleRename(entry)}
                title="重命名"
                className="p-0.5 rounded hover:bg-surface-300 text-muted-foreground hover:text-foreground"
              >
                <Pencil className="w-3 h-3" />
              </button>
              <button
                type="button"
                onClick={() => void handleDelete(entry)}
                title="删除"
                className="p-0.5 rounded hover:bg-rose-500/20 text-muted-foreground hover:text-rose-500"
              >
                <Trash2 className="w-3 h-3" />
              </button>
            </div>
          </div>

          {isDir && isExpanded && <div>{renderNodes(entry.rel_path, depth + 1)}</div>}
        </div>
      );
    });
  };

  return (
    <div className="h-full flex flex-col bg-surface-50 dark:bg-[#11161b] border-r border-border overflow-hidden">
      <div className="px-2.5 py-2 border-b border-border space-y-1.5 shrink-0">
        <div className="flex items-center justify-between gap-1">
          <span className="text-[11px] font-bold uppercase tracking-wider text-muted-foreground shrink-0">
            工作区文件
          </span>
          <div className="flex items-center gap-0.5 shrink-0">
            <button
              type="button"
              disabled={isMountingFolder}
              onClick={() => void handleMountLocalFolder()}
              title="打开本地文件夹挂载为工作区"
              className="p-1 rounded hover:bg-emerald-500/15 text-emerald-600 dark:text-emerald-400 transition-colors disabled:opacity-50"
            >
              {isMountingFolder ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : (
                <FolderInput className="w-3.5 h-3.5" />
              )}
            </button>
            <button
              type="button"
              onClick={() => void handleCreate('file')}
              title="新建文件"
              className="p-1 rounded hover:bg-surface-200 text-muted-foreground hover:text-foreground transition-colors"
            >
              <FilePlus className="w-3.5 h-3.5" />
            </button>
            <button
              type="button"
              onClick={() => void handleCreate('dir')}
              title="新建文件夹"
              className="p-1 rounded hover:bg-surface-200 text-muted-foreground hover:text-foreground transition-colors"
            >
              <FolderPlus className="w-3.5 h-3.5" />
            </button>
            <button
              type="button"
              onClick={handleRefreshAll}
              title="刷新文件树"
              className="p-1 rounded hover:bg-surface-200 text-muted-foreground hover:text-foreground transition-colors"
            >
              <RefreshCw
                className={`w-3.5 h-3.5 ${loadingDirs.has('') ? 'animate-spin' : ''}`}
              />
            </button>
            <button
              type="button"
              onClick={() => setShowHidden((v) => !v)}
              title={showHidden ? '隐藏点文件' : '显示点文件'}
              className={`p-1 rounded hover:bg-surface-200 transition-colors ${
                showHidden ? 'text-emerald-500' : 'text-muted-foreground hover:text-foreground'
              }`}
            >
              {showHidden ? <Eye className="w-3.5 h-3.5" /> : <EyeOff className="w-3.5 h-3.5" />}
            </button>
          </div>
        </div>

        {/* 可点击的工作区切换下拉菜单 */}
        <div ref={wsDropdownRef} className="relative">
          <button
            type="button"
            onClick={() => setIsWsDropdownOpen((o) => !o)}
            title="点击切换已挂载的工作区目录"
            className="w-full flex items-center justify-between gap-1.5 px-2 py-1 rounded-md bg-surface-100/80 hover:bg-surface-200/80 border border-border/80 text-xs text-foreground transition-colors"
          >
            <span className="truncate font-medium">
              {workspaceName || '选择工作区'}
            </span>
            <ChevronDown
              className={`w-3.5 h-3.5 text-muted-foreground shrink-0 transition-transform ${
                isWsDropdownOpen ? 'rotate-180' : ''
              }`}
            />
          </button>

          {isWsDropdownOpen && (
            <div className="absolute left-0 right-0 top-full mt-1 z-50 max-h-64 overflow-y-auto rounded-lg border border-border bg-background dark:bg-[#161c22] shadow-xl py-1">
              {workspaces.length === 0 ? (
                <div className="px-3 py-2 text-[11px] text-muted-foreground">暂无已挂载工作区</div>
              ) : (
                workspaces.map((ws) => {
                  const isCur = ws.id === workspaceId;
                  return (
                    <button
                      key={ws.id}
                      type="button"
                      onClick={() => {
                        setIsWsDropdownOpen(false);
                        if (!isCur) {
                          onSelectWorkspace?.(ws.id);
                        }
                      }}
                      className={`w-full text-left px-2.5 py-1.5 text-xs flex items-center justify-between gap-2 transition-colors ${
                        isCur
                          ? 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 font-medium'
                          : 'text-foreground/85 hover:bg-surface-200/70'
                      }`}
                    >
                      <div className="min-w-0 flex-1">
                        <div className="truncate">{ws.name}</div>
                        {ws.root_path && (
                          <div className="text-[10px] text-muted-foreground truncate font-mono">
                            {ws.root_path}
                          </div>
                        )}
                      </div>
                      {isCur && <Check className="w-3.5 h-3.5 text-emerald-500 shrink-0" />}
                    </button>
                  );
                })
              )}
            </div>
          )}
        </div>
      </div>

      <div className="flex-1 overflow-y-auto py-1">
        {!workspaceId ? (
          <div className="px-3 py-6 text-center text-xs text-muted-foreground">
            请先选择或创建工作区
          </div>
        ) : rootError ? (
          <div className="px-3 py-4 text-xs text-rose-500 break-words">{rootError}</div>
        ) : (
          renderNodes('', 0)
        )}
      </div>
    </div>
  );
}
