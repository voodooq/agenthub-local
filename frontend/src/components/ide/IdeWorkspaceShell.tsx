'use client';

import React, { useState, useEffect, useCallback, useRef } from 'react';
import dynamic from 'next/dynamic';
import { PanelLeftClose, PanelLeftOpen } from 'lucide-react';
import { apiFetch } from '@/utils/apiClient';
import { FileTreePanel, IdeWorkspaceSummary } from './FileTreePanel';
import { IdeEditorTab, IdeSelectionPayload } from './types';

// 懒加载本地离线 Monaco 编辑器组件，避免影响对话页首屏体积与 SSR
const CodeEditorTabs = dynamic(
  () => import('./CodeEditorTabs').then((m) => m.CodeEditorTabs),
  { ssr: false }
);

interface IdeWorkspaceShellProps {
  isIdeMode: boolean;
  workspaceId: string | null;
  workspaceName?: string;
  workspaces?: IdeWorkspaceSummary[];
  /** 外部通知需要刷新树或重新拉取的文件相对路径列表（由 Agent tool_end 触发） */
  externalChangedPaths?: string[];
  externalChangeSeq?: number;
  /** 外部请求在编辑器中打开指定文件（例如点击已编辑文件台账） */
  openFileRequest?: { relPath: string; seq: number } | null;
  onSelectWorkspace?: (wsId: string) => void;
  onWorkspaceMounted?: (newWsId: string) => Promise<void> | void;
  onDirtyStateChange?: (hasDirty: boolean) => void;
  onIdeContextChange?: (ctx: { activeFile: string | null; openFiles: string[] }) => void;
  onSendSelectionToAgent: (selection: IdeSelectionPayload) => void;
  onToast?: (msg: string, type?: 'success' | 'error' | 'info') => void;
  /** 右侧插槽：复用现有 Agent 对话区 */
  children: React.ReactNode;
}

export function IdeWorkspaceShell({
  isIdeMode,
  workspaceId,
  workspaceName,
  workspaces = [],
  externalChangedPaths = [],
  externalChangeSeq = 0,
  openFileRequest,
  onSelectWorkspace,
  onWorkspaceMounted,
  onDirtyStateChange,
  onIdeContextChange,
  onSendSelectionToAgent,
  onToast,
  children,
}: IdeWorkspaceShellProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [isTreeCollapsed, setIsTreeCollapsed] = useState(false);
  const [treeWidthPx, setTreeWidthPx] = useState(230);
  const [chatWidthPx, setChatWidthPx] = useState(440);
  const [treeRefreshSeq, setTreeRefreshSeq] = useState(0);

  const [tabs, setTabs] = useState<IdeEditorTab[]>([]);
  const [activePath, setActivePath] = useState<string | null>(null);
  const tabsRef = useRef<IdeEditorTab[]>([]);
  const activePathRef = useRef<string | null>(null);
  const onToastRef = useRef(onToast);
  const onDirtyStateChangeRef = useRef(onDirtyStateChange);
  const onIdeContextChangeRef = useRef(onIdeContextChange);
  tabsRef.current = tabs;
  activePathRef.current = activePath;
  onToastRef.current = onToast;
  onDirtyStateChangeRef.current = onDirtyStateChange;
  onIdeContextChangeRef.current = onIdeContextChange;

  // 切换工作区时重置标签页状态
  useEffect(() => {
    setTabs([]);
    setActivePath(null);
  }, [workspaceId]);

  // 同步通知父页面是否存在未保存的脏标签页
  useEffect(() => {
    const hasDirty = tabs.some((t) => !t.readonly && t.content !== t.savedContent);
    onDirtyStateChangeRef.current?.(hasDirty);
  }, [tabs]);

  // 同步通知父页面当前 IDE 模式打开的文件列表与激活标签页路径
  useEffect(() => {
    onIdeContextChangeRef.current?.({
      activeFile: activePath,
      openFiles: tabs.map((t) => t.relPath),
    });
  }, [activePath, tabs]);

  const openOrReloadFile = useCallback(
    async (relPath: string, { silentExternalUpdate = false }: { silentExternalUpdate?: boolean } = {}) => {
      if (!workspaceId || !relPath) return;
      const cleanRel = relPath.replace(/\\/g, '/').replace(/^\.\//, '').replace(/^\/+/, '');
      const fileName = cleanRel.split('/').pop() || cleanRel;

      if (!silentExternalUpdate) {
        setActivePath(cleanRel);
        setTabs((prev) => {
          if (prev.some((t) => t.relPath === cleanRel)) return prev;
          return [
            ...prev,
            {
              relPath: cleanRel,
              name: fileName,
              language: 'plaintext',
              content: '',
              savedContent: '',
              mtime: 0,
              readonly: false,
              isBinary: false,
              encodingWarning: null,
              isLoading: true,
            },
          ];
        });
      }

      try {
        const res = await apiFetch(
          `/api/v1/workspaces/${encodeURIComponent(workspaceId)}/file?path=${encodeURIComponent(cleanRel)}`
        );
        if (!res.ok) {
          const errData = await res.json().catch(() => ({}));
          throw new Error(errData.detail || `HTTP ${res.status}`);
        }
        const data = await res.json();
        const serverRel = String(data.rel_path || cleanRel);

        setTabs((prev) =>
          prev.map((t) => {
            if (t.relPath !== cleanRel && t.relPath !== serverRel) return t;
            const isDirty = !t.readonly && t.content !== t.savedContent;
            // 若是外部/Agent 触发更新且本地有未保存更改，弹出 Diff 确认而非直接覆盖
            if (silentExternalUpdate && isDirty && data.content !== t.content) {
              return {
                ...t,
                externalConflict: {
                  content: String(data.content || ''),
                  mtime: Number(data.mtime || 0),
                },
              };
            }
            return {
              ...t,
              relPath: serverRel,
              name: serverRel.split('/').pop() || fileName,
              language: String(data.language || 'plaintext'),
              content: String(data.content || ''),
              savedContent: String(data.content || ''),
              mtime: Number(data.mtime || 0),
              readonly: Boolean(data.readonly),
              isBinary: Boolean(data.is_binary),
              encodingWarning: data.encoding_warning || null,
              isLoading: false,
              externalConflict: null,
            };
          })
        );
      } catch (err: any) {
        if (!silentExternalUpdate) {
          onToastRef.current?.(`打开文件失败: ${err?.message || err}`, 'error');
          setTabs((prev) => prev.filter((t) => t.relPath !== cleanRel));
        }
      }
    },
    [workspaceId]
  );

  // 响应外部请求打开文件（如点击对话中的已编辑文件台账）
  useEffect(() => {
    if (openFileRequest?.relPath) {
      void openOrReloadFile(openFileRequest.relPath);
    }
  }, [openFileRequest, openOrReloadFile]);

  // 响应 Agent 修改文件后的实时联动刷新
  useEffect(() => {
    if (externalChangeSeq === 0) return;
    setTreeRefreshSeq((s) => s + 1);
    const openedSet = new Set(tabsRef.current.map((t) => t.relPath));
    for (const rawPath of externalChangedPaths) {
      const norm = rawPath.replace(/\\/g, '/').replace(/^\.\//, '').replace(/^\/+/, '');
      if (openedSet.has(norm)) {
        void openOrReloadFile(norm, { silentExternalUpdate: true });
      }
    }
  }, [externalChangeSeq, externalChangedPaths, openOrReloadFile]);

  const handleSaveTab = useCallback(
    async (relPath: string, forceOverwrite = false) => {
      if (!workspaceId) return;
      const target = tabsRef.current.find((t) => t.relPath === relPath);
      if (!target || target.readonly || target.isSaving) return;

      setTabs((prev) => prev.map((t) => (t.relPath === relPath ? { ...t, isSaving: true } : t)));
      try {
        const res = await apiFetch(
          `/api/v1/workspaces/${encodeURIComponent(workspaceId)}/file`,
          {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              path: target.relPath,
              content: target.content,
              expected_mtime: forceOverwrite ? null : target.mtime || null,
            }),
          }
        );

        if (res.status === 409) {
          // 发生并发修改冲突：拉取最新磁盘版本弹出 Diff 对比
          const latestRes = await apiFetch(
            `/api/v1/workspaces/${encodeURIComponent(workspaceId)}/file?path=${encodeURIComponent(target.relPath)}`
          );
          if (latestRes.ok) {
            const latestData = await latestRes.json();
            setTabs((prev) =>
              prev.map((t) =>
                t.relPath === relPath
                  ? {
                      ...t,
                      isSaving: false,
                      externalConflict: {
                        content: String(latestData.content || ''),
                        mtime: Number(latestData.mtime || 0),
                      },
                    }
                  : t
              )
            );
            onToastRef.current?.('文件已被外部修改，请在 Diff 视图中确认保留版本', 'info');
            return;
          }
        }

        if (!res.ok) {
          const errData = await res.json().catch(() => ({}));
          throw new Error(errData.detail || `HTTP ${res.status}`);
        }
        const saved = await res.json();
        setTabs((prev) =>
          prev.map((t) =>
            t.relPath === relPath
              ? {
                  ...t,
                  savedContent: t.content,
                  mtime: Number(saved.mtime || t.mtime),
                  isSaving: false,
                  externalConflict: null,
                }
              : t
          )
        );
        setTreeRefreshSeq((s) => s + 1);
        onToastRef.current?.(`已保存 ${target.name}`, 'success');
      } catch (err: any) {
        setTabs((prev) => prev.map((t) => (t.relPath === relPath ? { ...t, isSaving: false } : t)));
        onToastRef.current?.(`保存失败: ${err?.message || err}`, 'error');
      }
    },
    [workspaceId]
  );

  // 容器及窗口层拦截 Ctrl+S / Cmd+S（仅在 IDE 模式下生效），避免焦点不在编辑器内部时误触浏览器“另存为”
  useEffect(() => {
    if (!isIdeMode) return;
    const handleGlobalSaveShortcut = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
        e.preventDefault();
        const cur = activePathRef.current;
        if (cur) {
          void handleSaveTab(cur);
        }
      }
    };
    window.addEventListener('keydown', handleGlobalSaveShortcut, { capture: true });
    return () => window.removeEventListener('keydown', handleGlobalSaveShortcut, { capture: true });
  }, [isIdeMode, handleSaveTab]);

  const handleCloseTab = (relPath: string) => {
    setTabs((prev) => {
      const idx = prev.findIndex((t) => t.relPath === relPath);
      const next = prev.filter((t) => t.relPath !== relPath);
      if (activePath === relPath) {
        const fallback = next[Math.min(idx, next.length - 1)]?.relPath || null;
        setActivePath(fallback);
      }
      return next;
    });
  };

  // 文件树重命名后同步更新已打开的标签页（支持目录重命名前缀更新）
  const handleEntryRenamed = (oldRel: string, newRel: string, type: 'dir' | 'file') => {
    setTabs((prev) =>
      prev.map((t) => {
        if (type === 'file' && t.relPath === oldRel) {
          return { ...t, relPath: newRel, name: newRel.split('/').pop() || newRel };
        }
        if (type === 'dir' && (t.relPath === oldRel || t.relPath.startsWith(`${oldRel}/`))) {
          const suffix = t.relPath.slice(oldRel.length);
          const updatedPath = `${newRel}${suffix}`;
          return { ...t, relPath: updatedPath, name: updatedPath.split('/').pop() || updatedPath };
        }
        return t;
      })
    );
    setActivePath((cur) => {
      if (!cur) return cur;
      if (type === 'file' && cur === oldRel) return newRel;
      if (type === 'dir' && cur.startsWith(`${oldRel}/`)) return `${newRel}${cur.slice(oldRel.length)}`;
      return cur;
    });
  };

  // 文件树删除后自动关闭已打开的对应标签页（含被删目录下的文件）
  const handleEntryDeleted = (deletedRel: string) => {
    setTabs((prev) => {
      const next = prev.filter(
        (t) => t.relPath !== deletedRel && !t.relPath.startsWith(`${deletedRel}/`)
      );
      setActivePath((cur) => {
        if (!cur) return cur;
        if (cur === deletedRel || cur.startsWith(`${deletedRel}/`)) {
          return next[0]?.relPath || null;
        }
        return cur;
      });
      return next;
    });
  };

  const handleResolveConflict = (relPath: string, resolution: 'accept_external' | 'keep_local') => {
    if (resolution === 'accept_external') {
      setTabs((prev) =>
        prev.map((t) =>
          t.relPath === relPath && t.externalConflict
            ? {
                ...t,
                content: t.externalConflict.content,
                savedContent: t.externalConflict.content,
                mtime: t.externalConflict.mtime,
                externalConflict: null,
              }
            : t
        )
      );
      onToast?.('已切换为最新磁盘内容', 'info');
    } else {
      void handleSaveTab(relPath, true);
    }
  };

  const startDragLeftResize = (e: React.MouseEvent) => {
    e.preventDefault();
    const startX = e.clientX;
    const startW = treeWidthPx;
    const onMove = (ev: MouseEvent) => {
      const next = Math.max(160, Math.min(420, startW + (ev.clientX - startX)));
      setTreeWidthPx(next);
    };
    const onUp = () => {
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('mouseup', onUp);
    };
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
  };

  const startDragRightResize = (e: React.MouseEvent) => {
    e.preventDefault();
    const startX = e.clientX;
    const startW = chatWidthPx;
    const containerW = containerRef.current?.clientWidth || window.innerWidth;
    const maxChatW = Math.max(360, containerW - (isTreeCollapsed ? 40 : treeWidthPx) - 260);
    const onMove = (ev: MouseEvent) => {
      const next = Math.max(320, Math.min(maxChatW, startW - (ev.clientX - startX)));
      setChatWidthPx(next);
    };
    const onUp = () => {
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('mouseup', onUp);
    };
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
  };

  return (
    <div
      ref={containerRef}
      className="flex-1 min-h-0 flex w-full overflow-hidden bg-background"
    >
      {/* 左侧文件树面板（非 IDE 模式下仅隐藏不卸载，保持展开树与打开标签状态） */}
      {isTreeCollapsed ? (
        <div
          className={
            isIdeMode
              ? 'w-9 shrink-0 border-r border-border bg-surface-50 dark:bg-[#11161b] flex flex-col items-center py-2'
              : 'hidden'
          }
        >
          <button
            type="button"
            onClick={() => setIsTreeCollapsed(false)}
            title="展开工作区文件树"
            className="p-1.5 rounded hover:bg-surface-200 text-muted-foreground hover:text-foreground"
          >
            <PanelLeftOpen className="w-4 h-4" />
          </button>
        </div>
      ) : (
        <>
          <div
            style={isIdeMode ? { width: `${treeWidthPx}px` } : undefined}
            className={isIdeMode ? 'shrink-0 h-full relative' : 'hidden'}
          >
            <FileTreePanel
              workspaceId={workspaceId}
              workspaceName={workspaceName}
              workspaces={workspaces}
              activeFilePath={activePath}
              refreshSignal={treeRefreshSeq}
              onOpenFile={(p) => void openOrReloadFile(p)}
              onSelectWorkspace={onSelectWorkspace}
              onWorkspaceMounted={onWorkspaceMounted}
              onEntryRenamed={handleEntryRenamed}
              onEntryDeleted={handleEntryDeleted}
              onToast={onToast}
            />
            <button
              type="button"
              onClick={() => setIsTreeCollapsed(true)}
              title="收起文件树"
              className="hidden md:flex absolute bottom-2 right-2 p-1 rounded bg-surface-100/90 hover:bg-surface-200 border border-border text-muted-foreground hover:text-foreground"
            >
              <PanelLeftClose className="w-3.5 h-3.5" />
            </button>
          </div>
          <div
            onMouseDown={startDragLeftResize}
            className={
              isIdeMode
                ? 'w-1 shrink-0 cursor-col-resize hover:bg-emerald-500/60 active:bg-emerald-500 transition-colors bg-transparent'
                : 'hidden'
            }
            title="拖拽调整文件树宽度"
          />
        </>
      )}

      {/* 中间本地离线 Monaco 多标签代码编辑区（通过 hidden 保活不卸载，保留未保存修改与撤销栈） */}
      <div className={isIdeMode ? 'flex-1 min-w-0 h-full overflow-hidden' : 'hidden'}>
        <CodeEditorTabs
          tabs={tabs}
          activePath={activePath}
          onSelectTab={setActivePath}
          onCloseTab={handleCloseTab}
          onChangeContent={(relPath, nextVal) =>
            setTabs((prev) =>
              prev.map((t) => (t.relPath === relPath ? { ...t, content: nextVal } : t))
            )
          }
          onSaveTab={(relPath, force) => void handleSaveTab(relPath, force)}
          onResolveConflict={handleResolveConflict}
          onSendSelection={onSendSelectionToAgent}
        />
      </div>

      {/* 右侧拖拽条 + 现有 Agent 对话区 */}
      {isIdeMode && (
        <div
          onMouseDown={startDragRightResize}
          className="w-1 shrink-0 cursor-col-resize hover:bg-emerald-500/60 active:bg-emerald-500 transition-colors bg-border/60"
          title="拖拽调整右侧 Agent 对话宽度"
        />
      )}
      <div
        style={isIdeMode ? { width: `${chatWidthPx}px` } : undefined}
        className={
          isIdeMode
            ? 'shrink-0 h-full min-h-0 flex flex-col overflow-hidden bg-background'
            : 'flex-1 min-w-0 h-full min-h-0 flex flex-col overflow-hidden bg-background'
        }
      >
        {children}
      </div>
    </div>
  );
}
