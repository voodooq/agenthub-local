'use client';

import React, { useState } from 'react';
import {
  FileText,
  FileSpreadsheet,
  FileCode2,
  Image as ImageIcon,
  CheckCircle2,
  FolderOpen,
  ExternalLink,
  Download,
  Loader2,
  History,
  RotateCcw,
  ChevronDown,
  ChevronUp,
  Eye,
} from 'lucide-react';
import { apiFetch, downloadWorkspaceFile } from '@/utils/apiClient';
import type { VerifiedFileEntry } from '@/hooks/useVerifiedWorkspacePaths';

interface DeliverablesCardProps {
  filePaths: string[];
  workspaceId: string;
  verifiedMap?: Record<string, VerifiedFileEntry>;
  onSavedToast?: (message: string) => void;
  onPreviewFile?: (filePath: string) => void;
}

function getFileExtBadge(filePath: string): string {
  const fileName = filePath.split(/[\\/]/).pop() || '';
  const dotIdx = fileName.lastIndexOf('.');
  if (dotIdx > 0 && dotIdx < fileName.length - 1) {
    return fileName.slice(dotIdx + 1).toUpperCase().slice(0, 6);
  }
  return 'FILE';
}

function formatDeliverableSize(bytes?: number): string {
  if (!bytes || bytes <= 0) return '';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function getFileMeta(filePath: string): { label: string; kind: 'doc' | 'sheet' | 'code' | 'img' | 'other' } {
  const lower = filePath.toLowerCase();
  if (lower.endsWith('.docx') || lower.endsWith('.doc')) return { label: 'Word', kind: 'doc' };
  if (lower.endsWith('.xlsx') || lower.endsWith('.xls') || lower.endsWith('.csv')) return { label: '表格', kind: 'sheet' };
  if (lower.endsWith('.pdf')) return { label: 'PDF', kind: 'doc' };
  if (lower.endsWith('.pptx') || lower.endsWith('.ppt')) return { label: 'PPT', kind: 'doc' };
  if (lower.endsWith('.md')) return { label: 'Markdown', kind: 'doc' };
  if (lower.endsWith('.html') || lower.endsWith('.htm')) return { label: 'HTML', kind: 'code' };
  if (/\.(png|jpg|jpeg|webp|gif|svg)$/i.test(lower)) return { label: '图片', kind: 'img' };
  if (/\.(py|ts|tsx|js|jsx|json)$/i.test(lower)) return { label: '脚本/代码', kind: 'code' };
  return { label: '文件', kind: 'other' };
}

/**
 * 判断路径是否为面向用户的最终交付物（过滤掉中间转换脚本、临时文件与内部引擎工具）
 */
function isIntermediateArtifact(filePath: string): boolean {
  const fileName = filePath.split(/[\\/]/).pop()?.toLowerCase() || '';
  if (/\.(tmp|log|pyc|pyo|bak)$/i.test(fileName)) return true;
  if (
    /(?:engine|generator|builder|parser|worker|helper|driver|pipeline|test_helper|check_|scratch_|generate_|build_|convert_|temp_|_tmp|debug_)/.test(fileName) &&
    /\.(py|sh|bat|ps1)$/i.test(fileName)
  ) {
    return true;
  }
  return false;
}

export function DeliverablesCard({
  filePaths,
  workspaceId,
  verifiedMap = {},
  onSavedToast,
  onPreviewFile,
}: DeliverablesCardProps) {
  const [busyMap, setBusyMap] = useState<Record<string, 'open' | 'desktop' | 'reveal' | null>>({});
  const [savedNoticeMap, setSavedNoticeMap] = useState<Record<string, string>>({});
  const [openSnapshotFp, setOpenSnapshotFp] = useState<string | null>(null);
  const [openMenuFp, setOpenMenuFp] = useState<string | null>(null);
  const [snapshotListMap, setSnapshotListMap] = useState<Record<string, any[]>>({});
  const [loadingSnapMap, setLoadingSnapMap] = useState<Record<string, boolean>>({});
  const [restoringMap, setRestoringMap] = useState<Record<string, boolean>>({});

  if (!filePaths || filePaths.length === 0) return null;

  // 1. 优先按规范化物理路径去重，再过滤内部工具脚本与临时生成物
  const dedupedPaths: string[] = [];
  const seenKeys = new Set<string>();
  for (const p of filePaths) {
    const info = verifiedMap[p];
    const key = String(info?.relPath || p)
      .replace(/\\/g, '/')
      .replace(/^\.\//, '')
      .toLowerCase();
    if (!seenKeys.has(key)) {
      seenKeys.add(key);
      dedupedPaths.push(p);
    }
  }
  const cleanList = dedupedPaths.filter((p) => !isIntermediateArtifact(p));

  // 2. 如果存在表格、文档、图片等面向用户的业务交付物，强制屏蔽所有底层代码脚本，确保成果绝对聚焦
  const hasUserFacingDocs = cleanList.some((p) =>
    /\.(xlsx|xls|csv|docx|doc|pdf|pptx|ppt|png|jpg|jpeg|webp|gif|svg|md|html)$/i.test(p)
  );

  const displayList = hasUserFacingDocs
    ? cleanList.filter((p) => !/\.(py|sh|bat|ps1)$/i.test(p))
    : cleanList;

  if (displayList.length === 0) return null;

  const handleFetchSnapshots = async (filePath: string) => {
    if (openSnapshotFp === filePath) {
      setOpenSnapshotFp(null);
      return;
    }
    setOpenSnapshotFp(filePath);
    setLoadingSnapMap((prev) => ({ ...prev, [filePath]: true }));
    try {
      const res = await apiFetch(
        `/api/v1/artifacts/snapshots?workspace_id=${encodeURIComponent(workspaceId || 'default')}&file_path=${encodeURIComponent(filePath)}`
      );
      if (res.ok) {
        const data = await res.json();
        setSnapshotListMap((prev) => ({ ...prev, [filePath]: data?.snapshots || [] }));
      }
    } catch {
      // 忽略查询失败容错
    } finally {
      setLoadingSnapMap((prev) => ({ ...prev, [filePath]: false }));
    }
  };

  const handleRestoreSnapshot = async (mainFilePath: string, snapshotPath: string) => {
    setRestoringMap((prev) => ({ ...prev, [snapshotPath]: true }));
    try {
      const res = await apiFetch('/api/v1/artifacts/restore-snapshot', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          workspace_id: workspaceId || 'default',
          file_path: mainFilePath,
          snapshot_path: snapshotPath,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok) {
        onSavedToast?.(data?.message || '已成功还原为主文件');
        // 刷新快照列表以同步最新的自动备份
        const refreshRes = await apiFetch(
          `/api/v1/artifacts/snapshots?workspace_id=${encodeURIComponent(workspaceId || 'default')}&file_path=${encodeURIComponent(mainFilePath)}`
        );
        if (refreshRes.ok) {
          const freshData = await refreshRes.json();
          setSnapshotListMap((prev) => ({ ...prev, [mainFilePath]: freshData?.snapshots || [] }));
        }
      } else {
        onSavedToast?.(data?.detail || '还原快照失败');
      }
    } catch (err: any) {
      onSavedToast?.(err?.message || '还原快照异常');
    } finally {
      setRestoringMap((prev) => ({ ...prev, [snapshotPath]: false }));
    }
  };

  const handleOpenByMode = async (filePath: string, mode: 'launch' | 'reveal') => {
    const opKey = mode === 'launch' ? 'open' : 'reveal';
    setBusyMap((prev) => ({ ...prev, [filePath]: opKey }));
    try {
      const res = await apiFetch('/api/v1/artifacts/open-by-path', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          workspace_id: workspaceId || 'default',
          file_path: filePath,
          mode,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        onSavedToast?.(data?.detail || '打开文件失败');
        return;
      }
      if (data?.headless_remote) {
        if (!data.is_dir) {
          const ok = await downloadWorkspaceFile(workspaceId || 'default', filePath, data.file_name);
          onSavedToast?.(
            ok
              ? `远程环境已开始下载 ${data.file_name || filePath}`
              : data.message || '远程容器环境暂不支持打开本地窗口'
          );
        } else {
          onSavedToast?.(data.message || `服务器目录: ${data.path || filePath}`);
        }
      }
    } catch (err: any) {
      onSavedToast?.(err?.message || '打开文件请求失败');
    } finally {
      setBusyMap((prev) => ({ ...prev, [filePath]: null }));
    }
  };

  const handleSaveToDesktop = async (filePath: string) => {
    setBusyMap((prev) => ({ ...prev, [filePath]: 'desktop' }));
    try {
      const res = await apiFetch('/api/v1/artifacts/save-to-desktop', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          workspace_id: workspaceId || 'default',
          file_path: filePath,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        onSavedToast?.(data?.detail || '保存到桌面失败');
        return;
      }
      const notice = `已存至桌面: ${data?.file_name || ''}`;
      setSavedNoticeMap((prev) => ({ ...prev, [filePath]: notice }));
      onSavedToast?.(data?.message || notice);
      setTimeout(() => {
        setSavedNoticeMap((prev) => {
          const next = { ...prev };
          delete next[filePath];
          return next;
        });
      }, 4000);
    } catch (err: any) {
      onSavedToast?.(err?.message || '保存到桌面异常');
    } finally {
      setBusyMap((prev) => ({ ...prev, [filePath]: null }));
    }
  };

  return (
    <div className="my-2.5 space-y-2">
      {displayList.map((fp) => {
        const verified = verifiedMap[fp];
        const fileName = verified?.fileName || fp.split(/[\\/]/).pop() || fp;
        const meta = getFileMeta(fp);
        const extBadge = getFileExtBadge(fileName);
        const sizeLabel = formatDeliverableSize(verified?.fileSize);
        const busy = busyMap[fp];
        const savedTip = savedNoticeMap[fp];
        const isMenuOpen = openMenuFp === fp;

        return (
          <div
            key={fp}
            className="rounded-xl border border-slate-200/90 dark:border-zinc-800/85 bg-white dark:bg-[#161b22] hover:border-slate-300 dark:hover:border-zinc-700 transition-colors shadow-2xs"
          >
            <div className="flex flex-wrap items-center justify-between gap-2.5 px-3.5 py-2.5">
              {/* 左侧：大写扩展名徽章 + 蓝色文件名 + 文件元信息 */}
              <div className="flex items-center space-x-3 min-w-0 flex-1">
                <span className="inline-flex items-center justify-center min-w-[40px] px-2 py-1 rounded-md bg-sky-500/12 text-sky-600 dark:bg-sky-400/15 dark:text-sky-300 font-mono text-[10.5px] font-bold tracking-wide shrink-0">
                  {extBadge}
                </span>
                <div className="min-w-0 flex-1">
                  <div className="flex items-center space-x-2">
                    <button
                      type="button"
                      onClick={() => (onPreviewFile ? onPreviewFile(fp) : handleOpenByMode(fp, 'launch'))}
                      className="text-[13px] font-semibold text-sky-600 dark:text-sky-400 hover:underline truncate text-left"
                      title={fp}
                    >
                      {fileName}
                    </button>
                    {savedTip && (
                      <span className="text-[11px] text-emerald-600 dark:text-emerald-400 font-medium truncate shrink-0">
                        ✓ {savedTip}
                      </span>
                    )}
                  </div>
                  <div className="text-[11px] text-slate-400 dark:text-zinc-500 font-mono mt-0.5 flex items-center space-x-1.5">
                    <span>{sizeLabel || meta.label}</span>
                    {sizeLabel && <span>·</span>}
                    {sizeLabel && <span className="font-sans">{meta.label}</span>}
                  </div>
                </div>
              </div>

              {/* 右侧：[快照] [预览] [打开 ▾] */}
              <div className="flex items-center space-x-2 shrink-0">
                {(verified?.snapshotCount || 0) > 0 && (
                  <button
                    type="button"
                    onClick={() => handleFetchSnapshots(fp)}
                    className={`inline-flex items-center space-x-1 px-2.5 py-1 rounded-lg border text-[11.5px] font-medium transition-colors ${
                      openSnapshotFp === fp
                        ? 'border-sky-500/40 bg-sky-500/10 text-sky-600 dark:text-sky-300'
                        : 'border-slate-200 dark:border-zinc-700/80 bg-slate-50 dark:bg-zinc-800/60 hover:bg-slate-100 dark:hover:bg-zinc-800 text-slate-600 dark:text-zinc-300'
                    }`}
                    title="查看因同名防覆写而自动保存的历史快照版本"
                  >
                    <History className="w-3 h-3" />
                    <span>快照 ({verified?.snapshotCount})</span>
                    {openSnapshotFp === fp ? (
                      <ChevronUp className="w-2.5 h-2.5" />
                    ) : (
                      <ChevronDown className="w-2.5 h-2.5" />
                    )}
                  </button>
                )}

                {onPreviewFile && (
                  <button
                    type="button"
                    onClick={() => onPreviewFile(fp)}
                    className="inline-flex items-center space-x-1.5 px-2.5 py-1 rounded-lg border border-slate-200 dark:border-zinc-700/80 bg-slate-50 dark:bg-zinc-800/70 hover:bg-slate-100 dark:hover:bg-zinc-800 text-[12px] font-medium text-slate-700 dark:text-zinc-200 transition-colors"
                  >
                    <Eye className="w-3.5 h-3.5 text-slate-400 dark:text-zinc-400" />
                    <span>预览</span>
                  </button>
                )}

                {/* 组合按钮：打开 + 更多操作下拉（保存到桌面 / 在资源管理器中打开） */}
                <div className="relative inline-flex rounded-lg border border-slate-200 dark:border-zinc-700/80 bg-slate-100/80 dark:bg-zinc-800/90">
                  <button
                    type="button"
                    onClick={() => handleOpenByMode(fp, 'launch')}
                    disabled={Boolean(busy)}
                    className="inline-flex items-center space-x-1.5 px-2.5 py-1 text-[12px] font-medium text-slate-800 dark:text-zinc-100 hover:bg-slate-200/70 dark:hover:bg-zinc-700/70 rounded-l-lg transition-colors disabled:opacity-50"
                  >
                    {busy === 'open' || busy === 'desktop' || busy === 'reveal' ? (
                      <Loader2 className="w-3 h-3 animate-spin" />
                    ) : null}
                    <span>打开</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => setOpenMenuFp(isMenuOpen ? null : fp)}
                    disabled={Boolean(busy)}
                    className="px-1.5 py-1 border-l border-slate-200 dark:border-zinc-700/80 text-slate-500 dark:text-zinc-400 hover:text-slate-800 dark:hover:text-zinc-100 hover:bg-slate-200/70 dark:hover:bg-zinc-700/70 rounded-r-lg transition-colors disabled:opacity-50"
                    title="更多文件操作"
                  >
                    <ChevronDown className="w-3.5 h-3.5" />
                  </button>

                  {isMenuOpen && (
                    <div
                      className="absolute right-0 top-full mt-1 w-44 rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-[#1c2128] shadow-lg py-1 z-30 animate-fade-in"
                      onMouseLeave={() => setOpenMenuFp(null)}
                    >
                      <button
                        type="button"
                        onClick={() => {
                          setOpenMenuFp(null);
                          void handleSaveToDesktop(fp);
                        }}
                        className="w-full px-3 py-1.5 text-left text-xs text-slate-700 dark:text-zinc-200 hover:bg-slate-100 dark:hover:bg-zinc-800 flex items-center space-x-2"
                      >
                        <Download className="w-3.5 h-3.5 text-emerald-500" />
                        <span>保存到桌面</span>
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          setOpenMenuFp(null);
                          void handleOpenByMode(fp, 'reveal');
                        }}
                        className="w-full px-3 py-1.5 text-left text-xs text-slate-700 dark:text-zinc-200 hover:bg-slate-100 dark:hover:bg-zinc-800 flex items-center space-x-2"
                      >
                        <FolderOpen className="w-3.5 h-3.5 text-sky-500" />
                        <span>在资源管理器中打开</span>
                      </button>
                    </div>
                  )}
                </div>
              </div>
            </div>

            {/* 展开的历史快照抽屉 */}
            {openSnapshotFp === fp && (
              <div className="border-t border-slate-200/80 dark:border-zinc-800 bg-slate-50/70 dark:bg-zinc-900/40 px-3.5 py-2 space-y-1.5 animate-fade-in text-xs rounded-b-xl">
                <div className="flex items-center justify-between text-[11px] text-slate-500 dark:text-zinc-400 font-medium">
                  <span>⏱ 自动快照历史（覆写前安全留痕，不丢数据）</span>
                  {loadingSnapMap[fp] && <Loader2 className="w-3 h-3 animate-spin text-sky-500" />}
                </div>
                {loadingSnapMap[fp] ? (
                  <div className="py-2 text-center text-slate-400 dark:text-zinc-500 text-xs">正在读取快照版本...</div>
                ) : (snapshotListMap[fp] || []).length === 0 ? (
                  <div className="py-1 text-slate-400 dark:text-zinc-500 text-xs">暂无历史快照版本</div>
                ) : (
                  <div className="divide-y divide-slate-200/70 dark:divide-zinc-800 rounded-lg border border-slate-200/70 dark:border-zinc-800 bg-white dark:bg-[#161b22] overflow-hidden">
                    {(snapshotListMap[fp] || []).map((snap: any, sIdx: number) => {
                      const isRestoring = restoringMap[snap.snapshot_path];
                      return (
                        <div
                          key={snap.snapshot_path || sIdx}
                          className="flex items-center justify-between px-2.5 py-1.5 text-xs hover:bg-slate-50 dark:hover:bg-zinc-800/50 transition-colors"
                        >
                          <div className="min-w-0 flex-1 pr-2">
                            <div className="font-mono text-[11.5px] text-slate-800 dark:text-zinc-200 truncate">
                              {snap.timestamp || snap.snapshot_name}
                            </div>
                            <div className="text-[10px] text-slate-400 dark:text-zinc-500 font-mono">
                              {snap.file_size ? `${(snap.file_size / 1024).toFixed(1)} KB` : ''} · {snap.snapshot_name}
                            </div>
                          </div>
                          <div className="flex items-center space-x-1.5 shrink-0">
                            <button
                              type="button"
                              onClick={() => handleOpenByMode(snap.snapshot_path, 'launch')}
                              className="px-2 py-0.5 rounded border border-slate-200 dark:border-zinc-700 bg-slate-50 dark:bg-zinc-800 hover:bg-slate-100 dark:hover:bg-zinc-700 text-[11px] text-slate-700 dark:text-zinc-200 transition-colors"
                              title="打开此历史快照"
                            >
                              查看
                            </button>
                            <button
                              type="button"
                              onClick={() => handleSaveToDesktop(snap.snapshot_path)}
                              className="px-2 py-0.5 rounded bg-slate-100 dark:bg-zinc-800 hover:bg-slate-200 dark:hover:bg-zinc-700 text-[11px] text-slate-700 dark:text-zinc-200 transition-colors"
                              title="导出此历史快照到桌面"
                            >
                              存到桌面
                            </button>
                            <button
                              type="button"
                              onClick={() => handleRestoreSnapshot(fp, snap.snapshot_path)}
                              disabled={Boolean(isRestoring)}
                              className="inline-flex items-center space-x-1 px-2 py-0.5 rounded bg-sky-600 hover:bg-sky-500 text-white text-[11px] font-medium transition-colors disabled:opacity-50"
                              title="将主文件一键还原为该快照版本（当前版本会自动另存为最新快照）"
                            >
                              {isRestoring ? (
                                <Loader2 className="w-2.5 h-2.5 animate-spin" />
                              ) : (
                                <RotateCcw className="w-2.5 h-2.5" />
                              )}
                              <span>还原</span>
                            </button>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}
