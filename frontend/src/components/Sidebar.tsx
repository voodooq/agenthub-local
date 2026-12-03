'use client';

import React, { useState, useEffect, useRef, useMemo } from 'react';
import { createPortal } from 'react-dom';
import {
  Menu,
  Plus,
  MessageSquare,
  Pin,
  Search,
  Trash2,
  MoreVertical,
  Edit2,
  Share2,
  Sliders,
  Library,
  Clock,
  Puzzle,
  Bot,
  FolderInput,
  Brain,
  Folder,
  FolderGit2,
  FolderPlus,
  Box,
  Cloud,
  ChevronRight,
  ChevronDown,
  GitBranch,
  BarChart3,
  Activity,
  UploadCloud,
  Sparkles,
  FileCode2,
  X,
  AlertCircle,
  Loader2,
  ShieldCheck,
} from 'lucide-react';
import { Conversation, StatusPillData, Workspace } from '@/types';
import { useAppVersion } from '@/config/version';
import { apiFetch } from '@/utils/apiClient';
import { useAgentHubRole } from '@/utils/roleAccess';
import { ServerFolderBrowser } from './ServerFolderBrowser';
import { ShareConversationModal } from './ShareConversationModal';

export type MainNavHub = 'chat' | 'agents' | 'library' | 'scheduled' | 'skills' | 'memory' | 'llmwiki' | 'market';

interface SidebarProps {
  conversations: Conversation[];
  activeConvId: string | null;
  runningConvIds?: string[];
  unreadConvIds?: string[];
  workspaces: Workspace[];
  activeWorkspaceId: string;
  activeNavHub?: MainNavHub;
  statusPill?: StatusPillData | null;
  pendingProposalCount?: number;
  onSelectNavHub?: (hub: MainNavHub) => void;
  onSelectWorkspace: (id: string) => void;
  onRefreshWorkspaces: () => void;
  onSelectConv: (id: string) => void;
  onNewChat: (targetWorkspaceId?: string) => void;
  onDeleteConv: (id: string) => void;
  onTogglePin: (id: string, isPinned: boolean) => void;
  onRenameConv: (id: string, newTitle: string) => void;
  onMoveConvWorkspace?: (convId: string, targetWorkspaceId: string) => void;
  onOpenSearch: () => void;
  onOpenMemoryHub?: () => void;
  onOpenAccounts: () => void;
  onOpenCloudWiki?: () => void;
  onOpenSync: () => void;
  onOpenSettings: () => void;
  onOpenTokenStats?: () => void;
  onOpenSystemMonitor?: () => void;
  onOpenWorkspaceContract?: (workspace: Workspace) => void;
  onCleanupDuplicates?: () => void;
  hasUpdate?: boolean;
  latestVersion?: string;
  onOpenUpdateModal?: () => void;
  /** 当外部触发值递增时自动收起侧边栏（仅触发一次，用户可随时手动展开） */
  collapseSignal?: number;
}

/**
 * 格式化列表右侧精简相对时间（如 刚刚 / 8分钟 / 5小时 / 1天）
 */
function formatRelativeAge(dateStr?: string): string {
  if (!dateStr) return '';
  try {
    const parsed = new Date(dateStr.includes('T') ? dateStr : `${dateStr.replace(' ', 'T')}Z`);
    const ts = parsed.getTime();
    if (Number.isNaN(ts)) return '';
    const diffSec = Math.max(0, Math.floor((Date.now() - ts) / 1000));
    if (diffSec < 60) return '刚刚';
    const diffMin = Math.floor(diffSec / 60);
    if (diffMin < 60) return `${diffMin}分钟`;
    const diffHour = Math.floor(diffMin / 60);
    if (diffHour < 24) return `${diffHour}小时`;
    const diffDay = Math.floor(diffHour / 24);
    if (diffDay < 30) return `${diffDay}天`;
    const diffMonth = Math.floor(diffDay / 30);
    return `${diffMonth}月`;
  } catch {
    return '';
  }
}

function isBranchedConversation(conv: Conversation): boolean {
  return Boolean(conv.parent_conversation_id) || (conv.title || '').startsWith('分支 · ');
}

export function Sidebar({
  conversations,
  activeConvId,
  runningConvIds = [],
  unreadConvIds = [],
  workspaces,
  activeWorkspaceId,
  activeNavHub = 'chat',
  statusPill,
  pendingProposalCount = 0,
  onSelectNavHub,
  onSelectWorkspace,
  onRefreshWorkspaces,
  onSelectConv,
  onNewChat,
  onDeleteConv,
  onTogglePin,
  onRenameConv,
  onMoveConvWorkspace,
  onOpenSearch,
  onOpenMemoryHub,
  onOpenAccounts,
  onOpenCloudWiki,
  onOpenSync,
  onOpenSettings,
  onOpenTokenStats,
  onOpenSystemMonitor,
  onOpenWorkspaceContract,
  onCleanupDuplicates,
  hasUpdate = false,
  latestVersion,
  onOpenUpdateModal,
  collapseSignal = 0,
}: SidebarProps) {
  const { tag: appVersionTag } = useAppVersion();
  const { canMasterControl, canEdgeClient } = useAgentHubRole();
  const [isCollapsed, setIsCollapsed] = useState(false);
  const [isSystemMenuOpen, setIsSystemMenuOpen] = useState(false);

  useEffect(() => {
    if (collapseSignal > 0) {
      setIsCollapsed(true);
    }
  }, [collapseSignal]);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editingTitle, setEditingTitle] = useState('');
  const [menuOpenId, setMenuOpenId] = useState<string | null>(null);
  const [movingConvId, setMovingConvId] = useState<string | null>(null);
  const [shareTarget, setShareTarget] = useState<{ id: string; title: string } | null>(null);
  const [expandedWorkspaceIds, setExpandedWorkspaceIds] = useState<Record<string, boolean>>({});

  // 内联挂载本地目录 / 新建沙盒工作区状态（替代原本 WorkspaceSwitcher 的下拉隐藏操作）
  const [isMountingModalOpen, setIsMountingModalOpen] = useState(false);
  const [mountPath, setMountPath] = useState('');
  const [mountName, setMountName] = useState('');
  const [mountContext, setMountContext] = useState('');
  const [isSelectingNative, setIsSelectingNative] = useState(false);
  const [isRemoteFolderMode, setIsRemoteFolderMode] = useState(false);
  const [isCreatingVirtual, setIsCreatingVirtual] = useState(false);
  const [virtualName, setVirtualName] = useState('');
  const [wsErrorMsg, setWsErrorMsg] = useState('');
  // 沙盒与项目快捷过滤状态
  const [isFilterOpen, setIsFilterOpen] = useState(false);
  const [filterQuery, setFilterQuery] = useState('');
  const filterInputRef = useRef<HTMLInputElement>(null);
  const sidebarRef = useRef<HTMLElement>(null);
  const [edgeUpdateSummary, setEdgeUpdateSummary] = useState<{
    pendingInstallCount: number;
    updateAvailableCount: number;
    updatableNames: string[];
  }>({
    pendingInstallCount: 0,
    updateAvailableCount: 0,
    updatableNames: [],
  });

  useEffect(() => {
    if (!canEdgeClient) {
      setEdgeUpdateSummary({ pendingInstallCount: 0, updateAvailableCount: 0, updatableNames: [] });
      return;
    }
    let cancelled = false;
    const refreshEdgeSummary = async () => {
      try {
        const res = await apiFetch('/api/v1/edge/status');
        if (!res.ok || cancelled) return;
        const json = await res.json().catch(() => ({}));
        const d = json?.data || {};
        if (cancelled) return;
        const names = Array.isArray(d.updatable_capabilities)
          ? d.updatable_capabilities
              .slice(0, 3)
              .map((c: { name?: string; cap_id?: string; installed_version?: string; target_version?: string }) =>
                c.name
                  ? `${c.name} (${c.installed_version ? `v${c.installed_version}→` : ''}v${c.target_version || ''})`
                  : String(c.cap_id || '')
              )
              .filter(Boolean)
          : [];
        setEdgeUpdateSummary({
          pendingInstallCount: Number(d.pending_install_count || 0),
          updateAvailableCount: Number(d.update_available_count || 0),
          updatableNames: names,
        });
      } catch {
        // 静默忽略后台检查网络抖动
      }
    };
    refreshEdgeSummary();
    const timer = window.setInterval(refreshEdgeSummary, 45000);
    window.addEventListener('agenthub:edge-status-changed', refreshEdgeSummary);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
      window.removeEventListener('agenthub:edge-status-changed', refreshEdgeSummary);
    };
  }, [canEdgeClient]);

  // 当前激活工作区默认自动展开
  useEffect(() => {
    if (activeWorkspaceId && activeWorkspaceId !== 'default') {
      setExpandedWorkspaceIds((prev) => ({ ...prev, [activeWorkspaceId]: true }));
    }
  }, [activeWorkspaceId]);

  // 监听按键 '[' 快捷折叠/展开侧边栏
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement;
      if (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable) {
        return;
      }
      if (e.key === '[') {
        e.preventDefault();
        setIsCollapsed((prev) => !prev);
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, []);

  // 点击侧栏外部关闭会话操作菜单
  useEffect(() => {
    const handleOutside = (e: MouseEvent) => {
      if (menuOpenId && sidebarRef.current && !sidebarRef.current.contains(e.target as Node)) {
        setMenuOpenId(null);
        setMovingConvId(null);
      }
    };
    document.addEventListener('mousedown', handleOutside);
    return () => document.removeEventListener('mousedown', handleOutside);
  }, [menuOpenId]);

  // 划分项目工作区（非 default）与独立对话（default），保持沙盒原位固定，点击对话或切换激活沙盒时不移动位置
  const normalizedFilter = filterQuery.trim().toLowerCase();

  const { projectWorkspaces, filteredProjectWorkspaces, pinnedStandalone, regularStandalone, standaloneConvs } =
    useMemo(() => {
      const allProjects = workspaces.filter((w) => w.id !== 'default');

      // 保持沙盒列表原位固定顺序，点击对话或切换激活沙盒时绝不重新排序跳动
      const filteredProjects = normalizedFilter
        ? allProjects.filter((w) => (w.name || '').toLowerCase().includes(normalizedFilter))
        : allProjects;

      // 过滤蜂群内部 Worker 临时通信子会话，避免污染用户的主侧边栏会话列表
      const isUserVisibleConv = (c: Conversation) =>
        !(c.title && c.title.startsWith('[Swarm:')) && !(c.id && c.id.startsWith('swarm_'));

      const allStandalone = conversations.filter(
        (c) => isUserVisibleConv(c) && (!c.workspace_id || c.workspace_id === 'default')
      );
      const filteredStandalone = normalizedFilter
        ? allStandalone.filter((c) => (c.title || '').toLowerCase().includes(normalizedFilter))
        : allStandalone;

      return {
        projectWorkspaces: allProjects,
        filteredProjectWorkspaces: filteredProjects,
        standaloneConvs: filteredStandalone,
        pinnedStandalone: filteredStandalone.filter((c) => c.is_pinned),
        regularStandalone: filteredStandalone.filter((c) => !c.is_pinned),
      };
    }, [workspaces, conversations, normalizedFilter]);

  const handleStartRename = (conv: Conversation) => {
    setEditingId(conv.id);
    setEditingTitle(conv.title);
    setMenuOpenId(null);
  };

  const handleFinishRename = (id: string) => {
    if (editingTitle.trim()) {
      onRenameConv(id, editingTitle.trim());
    }
    setEditingId(null);
  };

  const toggleWorkspaceExpand = (wsId: string) => {
    setExpandedWorkspaceIds((prev) => ({
      ...prev,
      [wsId]: !prev[wsId],
    }));
  };

  // 唤起 Windows 原生文件夹选择对话框
  const handlePickNativeFolder = async () => {
    try {
      setIsSelectingNative(true);
      setWsErrorMsg('');
      const res = await apiFetch('/api/v1/workspaces/select-folder', { method: 'POST' });
      if (res.ok) {
        const data = await res.json();
        if (data?.headless_remote) {
          const initialPath = data.suggested_root || '';
          setIsRemoteFolderMode(true);
          setMountPath(initialPath);
          const parts = String(initialPath).split(/[\\/]/).filter(Boolean);
          setMountName(parts[parts.length - 1] || '工作区目录');
          setIsMountingModalOpen(true);
        } else if (data?.selected_path) {
          setIsRemoteFolderMode(false);
          setMountPath(data.selected_path);
          const parts = String(data.selected_path).split(/[\\/]/).filter(Boolean);
          setMountName(parts[parts.length - 1] || '本地工程工作区');
          setIsMountingModalOpen(true);
        }
      }
    } catch (e: any) {
      setWsErrorMsg(e?.message || '调用文件夹选择器失败');
    } finally {
      setIsSelectingNative(false);
    }
  };

  const handleConfirmMount = async () => {
    if (!mountPath.trim() || !mountName.trim()) {
      setWsErrorMsg('请完整填写工作区名称与物理目录路径');
      return;
    }
    try {
      setWsErrorMsg('');
      const res = await apiFetch('/api/v1/workspaces', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          name: mountName.trim(),
          type: 'physical',
          root_path: mountPath.trim(),
          context_prompt: mountContext.trim() || undefined,
        }),
      });
      if (res.ok) {
        const data = await res.json();
        if (data?.id) {
          setIsMountingModalOpen(false);
          setMountPath('');
          setMountName('');
          setMountContext('');
          onRefreshWorkspaces();
          onSelectWorkspace(data.id);
        }
      } else {
        const err = await res.json().catch(() => ({}));
        setWsErrorMsg(err.detail || '挂载本地工作区失败');
      }
    } catch (e: any) {
      setWsErrorMsg(e?.message || '挂载本地工作区失败');
    }
  };

  const handleConfirmVirtual = async () => {
    if (!virtualName.trim()) {
      setWsErrorMsg('请输入工作区名称');
      return;
    }
    try {
      setWsErrorMsg('');
      const res = await apiFetch('/api/v1/workspaces', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          name: virtualName.trim(),
          type: 'virtual',
        }),
      });
      if (res.ok) {
        const data = await res.json();
        if (data?.id) {
          setIsCreatingVirtual(false);
          setVirtualName('');
          onRefreshWorkspaces();
          onSelectWorkspace(data.id);
        }
      } else {
        const err = await res.json().catch(() => ({}));
        setWsErrorMsg(err.detail || '创建工作区失败');
      }
    } catch (e: any) {
      setWsErrorMsg(e?.message || '创建工作区失败');
    }
  };

  const handleDeleteWorkspace = async (ws: Workspace, e: React.MouseEvent) => {
    e.stopPropagation();
    if (!confirm(`确定解除挂载项目【${ws.name}】吗？\n\n安全提示：本地物理文件将完整保留，仅在 AgentHub 中解绑。`)) {
      return;
    }
    try {
      await apiFetch(`/api/v1/workspaces/${ws.id}`, { method: 'DELETE' });
      onRefreshWorkspaces();
      if (activeWorkspaceId === ws.id) {
        onSelectWorkspace('default');
      }
    } catch (err: any) {
      alert(err?.message || '解除挂载失败');
    }
  };

  // 底部账号状态点样式
  const accountDotClass = !statusPill
    ? 'bg-muted-foreground/40'
    : statusPill.status === 'exhausted' || statusPill.status === 'cooldown'
      ? 'bg-rose-500'
      : statusPill.is_warning
        ? 'bg-amber-500'
        : 'bg-emerald-500';

  // 快捷导航网格配置（统一克制语义色调）
  const marketHasUpdates = edgeUpdateSummary.updateAvailableCount > 0;
  const marketHasPending = edgeUpdateSummary.pendingInstallCount > 0;
  const marketTooltip = marketHasUpdates
    ? `发现 ${edgeUpdateSummary.updateAvailableCount} 项能力版本更新${
        edgeUpdateSummary.updatableNames.length > 0 ? `：${edgeUpdateSummary.updatableNames.join('、')}` : ''
      }，点击前往更新`
    : marketHasPending
      ? `您有 ${edgeUpdateSummary.pendingInstallCount} 项已审批能力待下载安装`
      : canMasterControl && !canEdgeClient
        ? '零信任主控审批与发布台'
        : canMasterControl
          ? '能力发布市场与零信任主控中枢 (混合模式)'
          : '能力发布市场与远程协作';

  const secondaryHubs: {
    id: MainNavHub;
    label: string;
    title: string;
    icon: React.ReactNode;
    hasIndicator?: boolean;
    badgeText?: string;
    badgeTone?: 'update' | 'pending';
    spanFull?: boolean;
    onClick?: () => void;
  }[] = [
    {
      id: 'agents',
      label: '智能体专家',
      title: '智能体 (专家装配与沙盒启动)',
      icon: <Bot className="w-3.5 h-3.5 shrink-0" />,
    },
    {
      id: 'skills',
      label: '技能与应用',
      title: '技能与应用 (Skills & MCP)',
      icon: <Puzzle className="w-3.5 h-3.5 shrink-0" />,
    },
    {
      id: 'memory',
      label: '记忆中枢',
      title: '记忆中枢 (长期记忆 · 事实双时间轴 · 行为账本 · 人设)',
      icon: <Brain className="w-3.5 h-3.5 shrink-0" />,
    },
    {
      id: 'library',
      label: '资产与库',
      title: '资产与库 (Library · 沉淀文档与媒体资产)',
      icon: <Library className="w-3.5 h-3.5 shrink-0" />,
    },
    {
      id: 'llmwiki',
      label: 'LLMwiki',
      title: 'LLMwiki (知识库挂载与训练中枢 · 企业微信微盘 / WebDAV / OSS)',
      icon: <Cloud className="w-3.5 h-3.5 shrink-0 text-sky-500" />,
    },
    {
      id: 'scheduled',
      label: '已安排调度',
      title: '已安排调度 (Triggers · 计划任务)',
      icon: <Clock className="w-3.5 h-3.5 shrink-0" />,
      hasIndicator: true,
    },
    {
      id: 'market',
      label: canMasterControl && !canEdgeClient ? '主控中枢' : canMasterControl ? '能力与主控' : '能力市场',
      title: marketTooltip,
      icon: <ShieldCheck className="w-3.5 h-3.5 shrink-0" />,
      hasIndicator: marketHasUpdates || marketHasPending,
      badgeText: marketHasUpdates
        ? `更新 ${edgeUpdateSummary.updateAvailableCount}`
        : marketHasPending
          ? `待装 ${edgeUpdateSummary.pendingInstallCount}`
          : undefined,
      badgeTone: marketHasUpdates ? 'update' : marketHasPending ? 'pending' : undefined,
      spanFull: true,
    },
  ];

  return (
    <aside
      ref={sidebarRef}
      className={`bg-[var(--sidebar-bg)] border-r border-[var(--sidebar-border)] text-[var(--sidebar-fg)] flex flex-col h-full select-none transition-all duration-300 z-30 ${
        isCollapsed ? 'w-16' : 'w-[264px]'
      }`}
    >
      {/* ① 顶部 Brand 与紧凑单行操作条 */}
      <div className="px-3 pt-2.5 pb-2 border-b border-[var(--sidebar-border)] space-y-2">
        <div className="flex items-center justify-between">
          {!isCollapsed && (
            <div className="flex items-center space-x-1.5 pl-0.5 min-w-0">
              <img
                src="/icon.png"
                alt="AgentHub Logo"
                className="w-5 h-5 rounded-md object-contain shrink-0"
              />
              <span className="text-xs font-bold tracking-wider text-[var(--sidebar-section-fg)] font-mono">
                AGENT-HUB
              </span>
              {onOpenUpdateModal ? (
                <button
                  type="button"
                  onClick={onOpenUpdateModal}
                  className="text-[10px] text-[var(--sidebar-section-fg)] hover:text-[var(--sidebar-item-active-fg)] font-mono transition-colors"
                  title="点击检查客户端版本更新"
                >
                  {appVersionTag}
                </button>
              ) : (
                <span className="text-[10px] text-[var(--sidebar-section-fg)] font-normal font-mono">
                  {appVersionTag}
                </span>
              )}
              {hasUpdate && onOpenUpdateModal && (
                <button
                  type="button"
                  onClick={onOpenUpdateModal}
                  className="px-1.5 py-0.5 rounded-full bg-[var(--sidebar-item-active)] border border-[var(--sidebar-item-active-border)] text-[9px] font-semibold text-[var(--sidebar-item-active-fg)] flex items-center space-x-1 shrink-0 transition-colors"
                  title={latestVersion ? `发现新版本 v${latestVersion}，点击查看更新日志并升级` : '发现新版本'}
                >
                  <span className="w-1.5 h-1.5 rounded-full bg-[var(--sidebar-indicator)] animate-pulse" />
                  <span>新版本</span>
                </button>
              )}
            </div>
          )}
          <button
            onClick={() => setIsCollapsed(!isCollapsed)}
            className="p-1.5 rounded-lg hover:bg-[var(--sidebar-item-hover)] text-[var(--sidebar-section-fg)] hover:text-[var(--sidebar-fg)] transition-colors ml-auto"
            title={isCollapsed ? '展开侧边栏 ([)' : '收起侧边栏 ([)'}
          >
            <Menu className="w-4 h-4" />
          </button>
        </div>

        {/* 单行双列紧凑操作条：+ 新对话 | 全局检索 Ctrl K */}
        {!isCollapsed ? (
          <div className="flex items-center gap-1.5">
            <button
              onClick={() => onNewChat()}
              className="flex-1 flex items-center justify-center gap-1.5 h-8 px-2.5 rounded-xl bg-[var(--sidebar-item-active)] hover:brightness-110 text-[var(--sidebar-item-active-fg)] border border-[var(--sidebar-item-active-border)] text-xs font-semibold transition-all"
              title="在当前工作区发起新对话 / 新任务 (Ctrl+N)"
            >
              <Plus className="w-3.5 h-3.5 shrink-0" />
              <span>新对话</span>
            </button>
            <button
              onClick={onOpenSearch}
              className="flex items-center gap-1.5 h-8 px-2.5 rounded-xl bg-[var(--sidebar-pill-bg)] hover:bg-[var(--sidebar-item-hover)] border border-[var(--sidebar-pill-border)] text-xs text-[var(--sidebar-section-fg)] hover:text-[var(--sidebar-fg)] transition-colors shrink-0"
              title="全局检索历史对话与记忆 (Ctrl+K)"
            >
              <Search className="w-3.5 h-3.5 shrink-0" />
              <kbd className="text-[10px] font-mono opacity-80">Ctrl K</kbd>
            </button>
          </div>
        ) : (
          <div className="flex flex-col items-center gap-1.5">
            <button
              onClick={() => onNewChat()}
              className="w-9 h-9 rounded-xl flex items-center justify-center bg-[var(--sidebar-item-active)] text-[var(--sidebar-item-active-fg)] border border-[var(--sidebar-item-active-border)] transition-all"
              title="在当前工作区发起新对话 / 新任务 (Ctrl+N)"
            >
              <Plus className="w-4 h-4" />
            </button>
            <button
              onClick={onOpenSearch}
              className="w-9 h-9 rounded-xl flex items-center justify-center hover:bg-[var(--sidebar-item-hover)] text-[var(--sidebar-section-fg)] hover:text-[var(--sidebar-fg)] transition-colors"
              title="全文检索历史 (Ctrl+K)"
            >
              <Search className="w-4 h-4" />
            </button>
          </div>
        )}
      </div>

      {/* ② 核心导航枢纽区：主入口置顶 + 2列紧凑快捷网格 */}
      <div className="px-2.5 py-2 border-b border-[var(--sidebar-border)] space-y-1.5">
        {/* 主入口：对话与任务 */}
        <button
          onClick={() => onSelectNavHub?.('chat')}
          className={`w-full flex items-center rounded-lg text-xs transition-colors ${
            activeNavHub === 'chat'
              ? 'bg-[var(--sidebar-item-active)] text-[var(--sidebar-item-active-fg)] font-semibold border-l-2 border-[var(--sidebar-indicator)] rounded-l-none'
              : 'hover:bg-[var(--sidebar-item-hover)] text-[var(--sidebar-section-fg)] hover:text-[var(--sidebar-fg)]'
          } ${isCollapsed ? 'justify-center p-2' : 'gap-2 px-2.5 py-1.5'}`}
          title="对话与任务"
        >
          <MessageSquare className="w-4 h-4 shrink-0" />
          {!isCollapsed && <span>对话与任务</span>}
        </button>

        {/* 其余高频枢纽：2 列紧凑网格（折叠态为垂直图标栏） */}
        {isCollapsed ? (
          <div className="flex flex-col items-center gap-1 pt-1 border-t border-[var(--sidebar-border)]">
            {secondaryHubs.map((hub) => {
              const isActive = activeNavHub === hub.id;
              return (
                <button
                  key={hub.id}
                  onClick={() => {
                    if (hub.onClick) {
                      hub.onClick();
                    } else {
                      onSelectNavHub?.(hub.id as MainNavHub);
                    }
                  }}
                  className={`relative w-9 h-9 rounded-xl flex items-center justify-center transition-colors ${
                    isActive
                      ? 'bg-[var(--sidebar-item-active)] text-[var(--sidebar-item-active-fg)]'
                      : 'hover:bg-[var(--sidebar-item-hover)] text-[var(--sidebar-section-fg)] hover:text-[var(--sidebar-fg)]'
                  }`}
                  title={hub.title}
                >
                  {hub.icon}
                  {hub.hasIndicator && (
                    <span
                      className={`absolute top-1.5 right-1.5 w-1.5 h-1.5 rounded-full ${
                        hub.badgeTone === 'update' ? 'bg-amber-500 animate-pulse' : 'bg-[var(--sidebar-indicator)]'
                      }`}
                    />
                  )}
                </button>
              );
            })}
          </div>
        ) : (
          <div className="grid grid-cols-2 gap-1">
            {secondaryHubs.map((hub) => {
              const isActive = activeNavHub === hub.id;
              return (
                <button
                  key={hub.id}
                  onClick={() => {
                    if (hub.onClick) {
                      hub.onClick();
                    } else {
                      onSelectNavHub?.(hub.id as MainNavHub);
                    }
                  }}
                  className={`flex items-center justify-between px-2 py-1.5 rounded-lg text-[11px] transition-colors ${
                    hub.spanFull ? 'col-span-2' : ''
                  } ${
                    isActive
                      ? 'bg-[var(--sidebar-item-active)] text-[var(--sidebar-item-active-fg)] font-semibold'
                      : 'hover:bg-[var(--sidebar-item-hover)] text-[var(--sidebar-section-fg)] hover:text-[var(--sidebar-fg)]'
                  }`}
                  title={hub.title}
                >
                  <span className="flex items-center gap-1.5 min-w-0">
                    {hub.icon}
                    <span className="truncate">{hub.label}</span>
                  </span>
                  {hub.badgeText ? (
                    <span
                      className={`px-1.5 py-0.5 rounded-full text-[9px] font-semibold shrink-0 flex items-center gap-1 ${
                        hub.badgeTone === 'update'
                          ? 'bg-amber-500/20 text-amber-500 border border-amber-500/40'
                          : 'bg-sky-500/15 text-sky-500 border border-sky-500/30'
                      }`}
                      title={hub.title}
                    >
                      {hub.badgeTone === 'update' && (
                        <span className="w-1.5 h-1.5 rounded-full bg-amber-500 animate-pulse" />
                      )}
                      <span>{hub.badgeText}</span>
                    </span>
                  ) : (
                    hub.hasIndicator && (
                      <span
                        className="w-1.5 h-1.5 rounded-full bg-[var(--sidebar-indicator)] shrink-0"
                        title="后台调度守护就绪"
                      />
                    )
                  )}
                </button>
              );
            })}
          </div>
        )}
        {!isCollapsed && canEdgeClient && marketHasUpdates && activeNavHub !== 'market' && (
          <button
            type="button"
            onClick={() => onSelectNavHub?.('market')}
            className="w-full mt-1 px-2.5 py-1.5 rounded-lg border border-amber-500/40 bg-amber-500/10 hover:bg-amber-500/15 text-amber-600 dark:text-amber-300 text-[10px] flex items-center justify-between gap-1.5 transition-colors text-left"
            title={marketTooltip}
          >
            <span className="truncate font-medium">
              发现 {edgeUpdateSummary.updateAvailableCount} 项能力更新
              {edgeUpdateSummary.updatableNames[0] ? `：${edgeUpdateSummary.updatableNames[0]}` : ''}
            </span>
            <span className="shrink-0 font-semibold underline">更新</span>
          </button>
        )}
      </div>

      {/* ③ 中部滚动区：「沙盒与项目」折叠树 + 「对话」独立列表 */}
      <div className="flex-1 overflow-y-auto px-2.5 py-2 space-y-3">
        {/* 分组一：沙盒与项目 (对应非 default 工作区) */}
        <div className="space-y-1">
          {!isCollapsed && (
            <div className="px-1 py-0.5 flex items-center justify-between text-[11px] font-semibold text-[var(--sidebar-section-fg)]">
              <span className="flex items-center gap-1.5">
                <span>沙盒与项目 ({projectWorkspaces.length})</span>
              </span>
              <div className="flex items-center gap-0.5">
                <button
                  type="button"
                  onClick={() => {
                    setIsFilterOpen((prev) => {
                      const next = !prev;
                      if (!next) setFilterQuery('');
                      else setTimeout(() => filterInputRef.current?.focus(), 0);
                      return next;
                    });
                  }}
                  className={`p-1 rounded transition-colors ${
                    isFilterOpen || filterQuery
                      ? 'bg-[var(--sidebar-item-active)] text-[var(--sidebar-item-active-fg)]'
                      : 'hover:bg-[var(--sidebar-item-hover)] text-[var(--sidebar-section-fg)] hover:text-[var(--sidebar-fg)]'
                  }`}
                  title="快捷过滤沙盒、项目与对话"
                >
                  <Search className="w-3.5 h-3.5" />
                </button>
                <button
                  type="button"
                  onClick={handlePickNativeFolder}
                  disabled={isSelectingNative}
                  className="p-1 rounded hover:bg-[var(--sidebar-item-hover)] text-[var(--sidebar-section-fg)] hover:text-[var(--sidebar-item-active-fg)] transition-colors"
                  title="挂载本地已有工程目录"
                >
                  <FolderPlus className="w-3.5 h-3.5" />
                </button>
                <button
                  type="button"
                  onClick={() => setIsCreatingVirtual(true)}
                  className="p-1 rounded hover:bg-[var(--sidebar-item-hover)] text-[var(--sidebar-section-fg)] hover:text-[var(--sidebar-fg)] transition-colors"
                  title="新建托管隔离沙盒"
                >
                  <Plus className="w-3.5 h-3.5" />
                </button>
              </div>
            </div>
          )}

          {/* 一键展开快捷过滤搜索框 */}
          {!isCollapsed && isFilterOpen && (
            <div className="relative px-0.5 pb-1">
              <Search className="w-3 h-3 text-[var(--sidebar-section-fg)] absolute left-2.5 top-2 pointer-events-none" />
              <input
                ref={filterInputRef}
                type="text"
                value={filterQuery}
                onChange={(e) => setFilterQuery(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Escape') {
                    setFilterQuery('');
                    setIsFilterOpen(false);
                  }
                }}
                placeholder="按名称过滤沙盒、项目或对话..."
                className="w-full h-7 pl-7 pr-6 rounded-lg bg-[var(--sidebar-pill-bg)] border border-[var(--sidebar-pill-border)] focus:border-[var(--sidebar-item-active-border)] text-[11px] text-[var(--sidebar-fg)] placeholder:text-[var(--sidebar-section-fg)] outline-none transition-colors"
              />
              {filterQuery && (
                <button
                  type="button"
                  onClick={() => setFilterQuery('')}
                  className="absolute right-2 top-1.5 p-0.5 rounded hover:bg-[var(--sidebar-item-hover)] text-[var(--sidebar-section-fg)]"
                  title="清空过滤"
                >
                  <X className="w-3 h-3" />
                </button>
              )}
            </div>
          )}

          {filteredProjectWorkspaces.length > 0 ? (
            <div className="space-y-0.5">
              {filteredProjectWorkspaces.map((ws) => {
                const wsConvs = conversations.filter(
                  (c) =>
                    c.workspace_id === ws.id &&
                    !(c.title && c.title.startsWith('[Swarm:')) &&
                    !(c.id && c.id.startsWith('swarm_'))
                );
                const isWsActive = activeWorkspaceId === ws.id;
                const isExpanded = Boolean(expandedWorkspaceIds[ws.id]);
                const isImSandbox =
                  (ws.id || '').startsWith('ws_im_') ||
                  (ws.name || '').startsWith('[IM]');
                const isSandbox =
                  isImSandbox || ws.type !== 'physical' || (ws.name || '').startsWith('[沙盒]');
                const displayName = (ws.name || '').replace(/^(?:\[沙盒\]|\[IM\])\s*/, '');
                const isAgentSandbox =
                  !isImSandbox &&
                  Boolean(ws.agent_id || ws.bound_agent_id || displayName.includes('专家'));
                const sandboxTitle = isImSandbox
                  ? `${displayName} · IM 对接专属沙盒 (${wsConvs.length} 个会话)`
                  : isAgentSandbox
                    ? ws.agent_strict_mode
                      ? `${displayName} · 专家沙盒 · 严谨模式 (T=0.1)`
                      : `${displayName} · 专家沙盒`
                    : `项目: ${ws.name} (${wsConvs.length} 个会话)`;
                const hasPinnedConv = wsConvs.some((c) => c.is_pinned);

                if (isCollapsed) {
                  return (
                    <button
                      key={ws.id}
                      onClick={() => {
                        onSelectWorkspace(ws.id);
                        onSelectNavHub?.('chat');
                      }}
                      className={`w-9 h-9 mx-auto rounded-xl flex items-center justify-center transition-colors relative ${
                        isWsActive
                          ? 'bg-[var(--sidebar-item-active)] text-[var(--sidebar-item-active-fg)] border border-[var(--sidebar-item-active-border)]'
                          : 'hover:bg-[var(--sidebar-item-hover)] text-[var(--sidebar-section-fg)]'
                      }`}
                      title={sandboxTitle}
                    >
                      {ws.type === 'physical' ? (
                        <FolderGit2 className="w-4 h-4" />
                      ) : isImSandbox ? (
                        <MessageSquare className="w-4 h-4 text-sky-400" />
                      ) : isAgentSandbox ? (
                        <Bot className="w-4 h-4 text-emerald-400" />
                      ) : (
                        <Box className="w-4 h-4" />
                      )}
                    </button>
                  );
                }

                return (
                  <div key={ws.id} className="space-y-0.5">
                    <div
                      onClick={() => {
                        onSelectWorkspace(ws.id);
                        toggleWorkspaceExpand(ws.id);
                      }}
                      className={`group/ws flex items-center justify-between px-2 py-1.5 rounded-lg cursor-pointer text-xs transition-colors ${
                        isWsActive
                          ? 'bg-[var(--sidebar-item-active)] text-[var(--sidebar-item-active-fg)] font-semibold'
                          : 'hover:bg-[var(--sidebar-item-hover)] text-[var(--sidebar-fg)]/90'
                      }`}
                    >
                      <div className="flex items-center gap-1.5 min-w-0 flex-1 pr-1">
                        <span className="text-[var(--sidebar-section-fg)] shrink-0">
                          {isExpanded ? (
                            <ChevronDown className="w-3.5 h-3.5" />
                          ) : (
                            <ChevronRight className="w-3.5 h-3.5" />
                          )}
                        </span>
                        <div className="relative shrink-0" title={isAgentSandbox || isImSandbox ? sandboxTitle : undefined}>
                          {ws.type === 'physical' ? (
                            <Folder
                              className={`w-3.5 h-3.5 ${
                                isWsActive ? 'text-[var(--sidebar-item-active-fg)]' : 'text-[var(--sidebar-section-fg)]'
                              }`}
                            />
                          ) : isImSandbox ? (
                            <MessageSquare className="w-3.5 h-3.5 text-sky-400" />
                          ) : isAgentSandbox ? (
                            <Bot className="w-3.5 h-3.5 text-emerald-400" />
                          ) : (
                            <Box
                              className={`w-3.5 h-3.5 ${
                                isWsActive ? 'text-[var(--sidebar-item-active-fg)]' : 'text-[var(--sidebar-section-fg)]'
                              }`}
                            />
                          )}
                          {/* 仅在路径不可访问时展示异常警告点，移除泛滥的绿色圆点 */}
                          {ws.is_path_accessible === false && (
                            <span
                              className="absolute -bottom-0.5 -right-0.5 w-1.5 h-1.5 rounded-full bg-rose-500"
                              title="工作区路径不可访问"
                            />
                          )}
                        </div>
                        <span className="truncate">{displayName}</span>
                        {isImSandbox && (
                          <span className="px-1 py-0.2 rounded text-[9px] bg-sky-500/15 text-sky-400 border border-sky-500/30 shrink-0 font-mono">
                            IM
                          </span>
                        )}
                        {ws.type === 'physical' && (
                          <span className="px-1 py-0.2 rounded text-[9px] bg-[var(--sidebar-tag-bg)] text-[var(--sidebar-tag-fg)] shrink-0 font-normal">
                            本地
                          </span>
                        )}
                        {hasPinnedConv && !isWsActive && (
                          <Pin className="w-2.5 h-2.5 text-amber-500/80 shrink-0 rotate-45" />
                        )}
                      </div>

                      <div className="flex items-center gap-0.5 opacity-0 group-hover/ws:opacity-100 transition-opacity shrink-0">
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            setExpandedWorkspaceIds((prev) => ({ ...prev, [ws.id]: true }));
                            onNewChat(ws.id);
                          }}
                          className="p-1 rounded hover:bg-[var(--sidebar-item-hover)] text-[var(--sidebar-section-fg)] hover:text-[var(--sidebar-item-active-fg)]"
                          title="在此项目下新建对话"
                        >
                          <Plus className="w-3 h-3" />
                        </button>
                        {onOpenWorkspaceContract && (
                          <button
                            type="button"
                            onClick={(e) => {
                              e.stopPropagation();
                              onOpenWorkspaceContract(ws);
                            }}
                            className="p-1 rounded hover:bg-[var(--sidebar-item-hover)] text-[var(--sidebar-section-fg)] hover:text-[var(--sidebar-fg)]"
                            title="编辑项目背景契约 WORKSPACE.md"
                          >
                            <FileCode2 className="w-3 h-3" />
                          </button>
                        )}
                        <button
                          type="button"
                          onClick={(e) => handleDeleteWorkspace(ws, e)}
                          className="p-1 rounded hover:bg-rose-500/15 text-[var(--sidebar-section-fg)] hover:text-rose-400"
                          title="解除挂载（保留本地文件）"
                        >
                          <Trash2 className="w-3 h-3" />
                        </button>
                      </div>
                    </div>

                    {isExpanded && (
                      <div className="pl-3.5 border-l border-[var(--sidebar-border)] ml-3 space-y-0.5">
                        {wsConvs.length > 0 ? (
                          wsConvs.map((conv) => (
                            <ConversationRow
                              key={conv.id}
                              conv={conv}
                              workspaces={workspaces}
                              isActive={activeConvId === conv.id}
                              isRunning={runningConvIds.includes(conv.id)}
                              hasUnread={unreadConvIds.includes(conv.id)}
                              isCollapsed={false}
                              isEditing={editingId === conv.id}
                              editingTitle={editingTitle}
                              setEditingTitle={setEditingTitle}
                              onSelect={() => {
                                if (conv.workspace_id && conv.workspace_id !== activeWorkspaceId) {
                                  onSelectWorkspace(conv.workspace_id);
                                }
                                onSelectConv(conv.id);
                              }}
                              onFinishRename={() => handleFinishRename(conv.id)}
                              onStartRename={() => handleStartRename(conv)}
                              onTogglePin={() => onTogglePin(conv.id, !conv.is_pinned)}
                              onDelete={() => onDeleteConv(conv.id)}
                              onShare={() => setShareTarget({ id: conv.id, title: conv.title })}
                              onMoveWorkspace={(targetWsId) => onMoveConvWorkspace?.(conv.id, targetWsId)}
                              menuOpenId={menuOpenId}
                              setMenuOpenId={setMenuOpenId}
                              movingConvId={movingConvId}
                              setMovingConvId={setMovingConvId}
                            />
                          ))
                        ) : (
                          <div className="px-2 py-1 text-[11px] text-[var(--sidebar-section-fg)] opacity-70">
                            暂无对话
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          ) : (
            !isCollapsed && (
              <div className="px-2.5 py-2 rounded-lg border border-dashed border-[var(--sidebar-border)] text-[11px] text-[var(--sidebar-section-fg)] flex items-center justify-between">
                <span>{normalizedFilter ? '无匹配沙盒或项目' : '尚未挂载项目'}</span>
                {normalizedFilter ? (
                  <button
                    type="button"
                    onClick={() => setFilterQuery('')}
                    className="text-[var(--sidebar-item-active-fg)] hover:underline"
                  >
                    清空
                  </button>
                ) : (
                  <button
                    type="button"
                    onClick={handlePickNativeFolder}
                    className="text-[var(--sidebar-item-active-fg)] hover:underline"
                  >
                    挂载目录
                  </button>
                )}
              </div>
            )
          )}
        </div>

        {/* 分组二：独立对话（default 默认工作区） */}
        <div className="space-y-1">
          {!isCollapsed && (
            <div className="px-1 py-0.5 flex items-center justify-between text-[11px] font-semibold text-[var(--sidebar-section-fg)]">
              <span>对话 ({standaloneConvs.length})</span>
              <div className="flex items-center gap-0.5">
                {onCleanupDuplicates && standaloneConvs.length > 3 && (
                  <button
                    type="button"
                    onClick={onCleanupDuplicates}
                    className="text-[10px] font-normal px-1.5 py-0.5 rounded hover:bg-[var(--sidebar-item-hover)] text-[var(--sidebar-section-fg)] hover:text-[var(--sidebar-item-active-fg)] transition-colors"
                    title="智能去重并清理空白会话"
                  >
                    去重
                  </button>
                )}
                <button
                  type="button"
                  onClick={onOpenSync}
                  className="p-1 rounded hover:bg-[var(--sidebar-item-hover)] text-[var(--sidebar-section-fg)] hover:text-[var(--sidebar-fg)] transition-colors"
                  title="数据导入与导出"
                >
                  <UploadCloud className="w-3.5 h-3.5" />
                </button>
                <button
                  type="button"
                  onClick={() => {
                    if (activeWorkspaceId !== 'default') {
                      onSelectWorkspace('default');
                    }
                    onNewChat('default');
                  }}
                  className="p-1 rounded hover:bg-[var(--sidebar-item-hover)] text-[var(--sidebar-section-fg)] hover:text-[var(--sidebar-item-active-fg)] transition-colors"
                  title="新建独立对话"
                >
                  <Plus className="w-3.5 h-3.5" />
                </button>
              </div>
            </div>
          )}

          {pinnedStandalone.length > 0 && (
            <div className="space-y-0.5">
              {!isCollapsed && (
                <div className="px-2 py-0.5 text-[10px] font-semibold text-amber-500/90 flex items-center gap-1">
                  <Pin className="w-2.5 h-2.5 rotate-45" />
                  <span>置顶</span>
                </div>
              )}
              {pinnedStandalone.map((conv) => (
                <ConversationRow
                  key={conv.id}
                  conv={conv}
                  workspaces={workspaces}
                  isActive={activeConvId === conv.id}
                  isRunning={runningConvIds.includes(conv.id)}
                  hasUnread={unreadConvIds.includes(conv.id)}
                  isCollapsed={isCollapsed}
                  isEditing={editingId === conv.id}
                  editingTitle={editingTitle}
                  setEditingTitle={setEditingTitle}
                  onSelect={() => {
                    if (activeWorkspaceId !== 'default') {
                      onSelectWorkspace('default');
                    }
                    onSelectConv(conv.id);
                  }}
                  onFinishRename={() => handleFinishRename(conv.id)}
                  onStartRename={() => handleStartRename(conv)}
                  onTogglePin={() => onTogglePin(conv.id, !conv.is_pinned)}
                  onDelete={() => onDeleteConv(conv.id)}
                  onShare={() => setShareTarget({ id: conv.id, title: conv.title })}
                  onMoveWorkspace={(targetWsId) => onMoveConvWorkspace?.(conv.id, targetWsId)}
                  menuOpenId={menuOpenId}
                  setMenuOpenId={setMenuOpenId}
                  movingConvId={movingConvId}
                  setMovingConvId={setMovingConvId}
                />
              ))}
            </div>
          )}

          <div className="space-y-0.5">
            {regularStandalone.map((conv) => (
              <ConversationRow
                key={conv.id}
                conv={conv}
                workspaces={workspaces}
                isActive={activeConvId === conv.id}
                isRunning={runningConvIds.includes(conv.id)}
                hasUnread={unreadConvIds.includes(conv.id)}
                isCollapsed={isCollapsed}
                isEditing={editingId === conv.id}
                editingTitle={editingTitle}
                setEditingTitle={setEditingTitle}
                onSelect={() => {
                  if (activeWorkspaceId !== 'default') {
                    onSelectWorkspace('default');
                  }
                  onSelectConv(conv.id);
                }}
                onFinishRename={() => handleFinishRename(conv.id)}
                onStartRename={() => handleStartRename(conv)}
                onTogglePin={() => onTogglePin(conv.id, !conv.is_pinned)}
                onDelete={() => onDeleteConv(conv.id)}
                onShare={() => setShareTarget({ id: conv.id, title: conv.title })}
                onMoveWorkspace={(targetWsId) => onMoveConvWorkspace?.(conv.id, targetWsId)}
                menuOpenId={menuOpenId}
                setMenuOpenId={setMenuOpenId}
                movingConvId={movingConvId}
                setMovingConvId={setMovingConvId}
              />
            ))}

            {standaloneConvs.length === 0 && !isCollapsed && (
              <div className="px-3 py-3 text-center text-xs text-[var(--sidebar-section-fg)] border border-dashed border-[var(--sidebar-border)] rounded-xl space-y-1">
                <p>{normalizedFilter ? '无匹配对话' : '暂无独立对话'}</p>
                {!normalizedFilter && (
                  <button
                    onClick={() => onNewChat('default')}
                    className="text-[var(--sidebar-item-active-fg)] hover:underline text-xs"
                  >
                    点击新建对话
                  </button>
                )}
              </div>
            )}
          </div>
        </div>
      </div>

      {/* ④ 底部极简状态与设置入口（用量分析 / 系统监控 / 今日调用收进二级菜单） */}
      <div className="relative px-3 pt-2 pb-3 border-t border-[var(--sidebar-border)]">
        {isSystemMenuOpen && (
          <div className="absolute left-3 right-3 bottom-full mb-2 rounded-2xl glass-modal p-1.5 shadow-2xl border border-border z-50 text-xs space-y-0.5">
            <button
              type="button"
              onClick={() => {
                setIsSystemMenuOpen(false);
                onOpenAccounts();
              }}
              className="w-full flex items-center justify-between px-2.5 py-2 rounded-xl hover:bg-[var(--sidebar-item-hover)] text-[var(--sidebar-fg)] transition-colors"
            >
              <span className="flex items-center gap-2 truncate">
                <span className={`w-2 h-2 rounded-full shrink-0 ${accountDotClass}`} />
                <span className="truncate font-medium">
                  {statusPill?.active_account_name || '算力账号池'}
                </span>
              </span>
              {statusPill && (
                <span className="text-[10px] text-[var(--sidebar-section-fg)] font-mono shrink-0">
                  今日 {statusPill.today_used} 次
                </span>
              )}
            </button>

            {onOpenTokenStats && (
              <button
                type="button"
                onClick={() => {
                  setIsSystemMenuOpen(false);
                  onOpenTokenStats();
                }}
                className="w-full flex items-center gap-2 px-2.5 py-2 rounded-xl hover:bg-[var(--sidebar-item-hover)] text-[var(--sidebar-fg)] transition-colors"
              >
                <BarChart3 className="w-3.5 h-3.5 text-[var(--sidebar-section-fg)] shrink-0" />
                <span>用量分析</span>
              </button>
            )}

            {onOpenSystemMonitor && (
              <button
                type="button"
                onClick={() => {
                  setIsSystemMenuOpen(false);
                  onOpenSystemMonitor();
                }}
                className="w-full flex items-center justify-between px-2.5 py-2 rounded-xl hover:bg-[var(--sidebar-item-hover)] text-[var(--sidebar-fg)] transition-colors"
              >
                <span className="flex items-center gap-2">
                  <Activity className="w-3.5 h-3.5 text-[var(--sidebar-section-fg)] shrink-0" />
                  <span>系统监控</span>
                </span>
                {pendingProposalCount > 0 && (
                  <span className="w-1.5 h-1.5 rounded-full bg-amber-500 shrink-0" />
                )}
              </button>
            )}

            <button
              type="button"
              onClick={() => {
                setIsSystemMenuOpen(false);
                onOpenSettings();
              }}
              className="w-full flex items-center justify-between px-2.5 py-2 rounded-xl hover:bg-[var(--sidebar-item-hover)] text-[var(--sidebar-fg)] transition-colors"
            >
              <span className="flex items-center gap-2">
                <Sliders className="w-3.5 h-3.5 text-[var(--sidebar-section-fg)] shrink-0" />
                <span>系统偏好设置</span>
              </span>
              {hasUpdate && (
                <span className="w-1.5 h-1.5 rounded-full bg-[var(--sidebar-indicator)] animate-pulse shrink-0" />
              )}
            </button>
          </div>
        )}

        {isCollapsed ? (
          <div className="flex flex-col items-center gap-1">
            <button
              type="button"
              onClick={() => setIsSystemMenuOpen((prev) => !prev)}
              className="relative p-2 rounded-xl hover:bg-[var(--sidebar-item-hover)] text-[var(--sidebar-section-fg)] hover:text-[var(--sidebar-fg)] transition-colors"
              title="设置与系统状态"
            >
              <Sliders className="w-4 h-4" />
              {(hasUpdate || pendingProposalCount > 0) && (
                <span className="absolute top-1.5 right-1.5 w-1.5 h-1.5 rounded-full bg-[var(--sidebar-indicator)]" />
              )}
            </button>
          </div>
        ) : (
          <div className="flex items-center justify-between gap-1.5">
            <button
              type="button"
              onClick={onOpenSettings}
              className="flex-1 flex items-center gap-2 px-2.5 py-2 rounded-xl hover:bg-[var(--sidebar-item-hover)] text-xs text-[var(--sidebar-fg)] transition-colors min-w-0"
              title="系统偏好、外观与模型路由设置"
            >
              <Sliders className="w-3.5 h-3.5 text-[var(--sidebar-section-fg)] shrink-0" />
              <span className="truncate font-medium">设置</span>
              {hasUpdate && (
                <span className="w-1.5 h-1.5 rounded-full bg-[var(--sidebar-indicator)] animate-pulse shrink-0" />
              )}
            </button>

            <button
              type="button"
              onClick={() => setIsSystemMenuOpen((prev) => !prev)}
              className={`flex items-center gap-1.5 px-2.5 py-2 rounded-xl text-[11px] transition-colors shrink-0 ${
                isSystemMenuOpen
                  ? 'bg-[var(--sidebar-item-active)] text-[var(--sidebar-item-active-fg)]'
                  : 'hover:bg-[var(--sidebar-item-hover)] text-[var(--sidebar-section-fg)] hover:text-[var(--sidebar-fg)]'
              }`}
              title="系统状态、用量分析与算力账号"
            >
              <span className={`w-2 h-2 rounded-full shrink-0 ${accountDotClass}`} />
              <span>系统状态</span>
              {pendingProposalCount > 0 && (
                <span className="w-1.5 h-1.5 rounded-full bg-amber-500 shrink-0" />
              )}
            </button>
          </div>
        )}
      </div>

      {/* 会话只读分享弹窗 */}
      <ShareConversationModal
        conversationId={shareTarget?.id || null}
        conversationTitle={shareTarget?.title || ''}
        onClose={() => setShareTarget(null)}
      />

      {/* 挂载本地工程目录弹窗 */}
      {isMountingModalOpen && (
        <div 
          onClick={() => setIsMountingModalOpen(false)}
          className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/70 animate-fade-in"
        >
          <div 
            onClick={(e) => e.stopPropagation()}
            className="bg-surface-card border border-border w-full max-w-md rounded-2xl p-5 shadow-2xl space-y-4 animate-scale-in"
          >
            <div className="flex items-center justify-between">
              <div className="flex items-center space-x-2">
                <FolderPlus className="w-5 h-5 text-foreground" />
                <h3 className="text-sm font-bold text-foreground">挂载本地已有工程项目</h3>
              </div>
              <button
                onClick={() => setIsMountingModalOpen(false)}
                className="p-1 rounded-lg hover:bg-surface-100 text-muted-foreground hover:text-foreground"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <div className="space-y-3">
              <div>
                <label className="text-xs font-semibold text-foreground block mb-1">物理绝对路径</label>
                <input
                  type="text"
                  value={mountPath}
                  onChange={(e) => setMountPath(e.target.value)}
                  className="w-full bg-surface-200 border border-border rounded-xl px-3 py-2 text-xs font-mono text-foreground outline-none focus:border-foreground/40"
                />
              </div>

              {isRemoteFolderMode && (
                <div>
                  <label className="text-[11px] font-medium text-muted-foreground block mb-1">
                    服务器 / 容器目录浏览（点击进入并自动选中路径）
                  </label>
                  <ServerFolderBrowser
                    currentPath={mountPath}
                    onSelectPath={(selected) => {
                      setMountPath(selected);
                      const parts = selected.split(/[\\/]/).filter(Boolean);
                      setMountName(parts[parts.length - 1] || '工作区目录');
                    }}
                  />
                </div>
              )}

              <div>
                <label className="text-xs font-semibold text-foreground block mb-1">项目名称</label>
                <input
                  type="text"
                  value={mountName}
                  onChange={(e) => setMountName(e.target.value)}
                  placeholder="例如: 病例研究 / 全栈开发"
                  className="w-full bg-surface-200 border border-border rounded-xl px-3 py-2 text-xs text-foreground outline-none focus:border-foreground/40"
                />
              </div>

              <div>
                <label className="text-xs font-semibold text-foreground block mb-1">
                  专属背景契约 (可选 · WORKSPACE.md)
                </label>
                <textarea
                  value={mountContext}
                  onChange={(e) => setMountContext(e.target.value)}
                  placeholder="可在此输入该项目的专属规范或指令。"
                  rows={3}
                  className="w-full bg-surface-200 border border-border rounded-xl p-2.5 text-xs text-foreground outline-none focus:border-foreground/40 resize-none"
                />
              </div>

              {wsErrorMsg && (
                <div className="p-2.5 rounded-xl bg-surface-100 border border-border text-rose-400 text-xs flex items-center space-x-2">
                  <AlertCircle className="w-4 h-4 shrink-0" />
                  <span>{wsErrorMsg}</span>
                </div>
              )}
            </div>

            <div className="flex items-center justify-end space-x-2 pt-2">
              <button
                onClick={() => setIsMountingModalOpen(false)}
                className="px-4 py-2 rounded-xl hover:bg-surface-100 text-xs text-muted-foreground hover:text-foreground transition-colors"
              >
                取消
              </button>
              <button
                onClick={handleConfirmMount}
                className="px-4 py-2 rounded-xl bg-foreground text-background hover:opacity-90 text-xs font-semibold transition-opacity shadow-sm"
              >
                立即挂载
              </button>
            </div>
          </div>
        </div>
      )}

      {/* 新建托管沙盒工作区弹窗 */}
      {isCreatingVirtual && (
        <div 
          onClick={() => setIsCreatingVirtual(false)}
          className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/70 animate-fade-in"
        >
          <div 
            onClick={(e) => e.stopPropagation()}
            className="bg-surface-card border border-border w-full max-w-sm rounded-2xl p-5 shadow-2xl space-y-4 animate-scale-in"
          >
            <div className="flex items-center justify-between">
              <div className="flex items-center space-x-2">
                <Box className="w-5 h-5 text-foreground" />
                <h3 className="text-sm font-bold text-foreground">新建沙盒托管项目</h3>
              </div>
              <button
                onClick={() => setIsCreatingVirtual(false)}
                className="p-1 rounded-lg hover:bg-surface-100 text-muted-foreground hover:text-foreground"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <div className="space-y-3">
              <div>
                <label className="text-xs font-semibold text-foreground block mb-1">项目名称</label>
                <input
                  type="text"
                  value={virtualName}
                  onChange={(e) => setVirtualName(e.target.value)}
                  placeholder="例如: 文献整理 / 临时沙盒"
                  className="w-full bg-surface-200 border border-border rounded-xl px-3 py-2 text-xs text-foreground outline-none focus:border-foreground/40"
                  autoFocus
                />
              </div>

              {wsErrorMsg && (
                <div className="p-2.5 rounded-xl bg-surface-100 border border-border text-rose-400 text-xs flex items-center space-x-2">
                  <AlertCircle className="w-4 h-4 shrink-0" />
                  <span>{wsErrorMsg}</span>
                </div>
              )}
            </div>

            <div className="flex items-center justify-end space-x-2 pt-2">
              <button
                onClick={() => setIsCreatingVirtual(false)}
                className="px-4 py-2 rounded-xl hover:bg-surface-100 text-xs text-muted-foreground hover:text-foreground transition-colors"
              >
                取消
              </button>
              <button
                onClick={handleConfirmVirtual}
                className="px-4 py-2 rounded-xl bg-foreground text-background hover:opacity-90 text-xs font-semibold transition-opacity shadow-sm"
              >
                确认创建
              </button>
            </div>
          </div>
        </div>
      )}
    </aside>
  );
}

function ConversationRow({
  conv,
  workspaces,
  isActive,
  isRunning = false,
  hasUnread = false,
  isCollapsed,
  isEditing,
  editingTitle,
  setEditingTitle,
  onSelect,
  onFinishRename,
  onStartRename,
  onTogglePin,
  onDelete,
  onShare,
  onMoveWorkspace,
  menuOpenId,
  setMenuOpenId,
  movingConvId,
  setMovingConvId,
}: {
  conv: Conversation;
  workspaces: Workspace[];
  isActive: boolean;
  isRunning?: boolean;
  hasUnread?: boolean;
  isCollapsed: boolean;
  isEditing: boolean;
  editingTitle: string;
  setEditingTitle: (v: string) => void;
  onSelect: () => void;
  onFinishRename: () => void;
  onStartRename: () => void;
  onTogglePin: () => void;
  onDelete: () => void;
  onShare: () => void;
  onMoveWorkspace?: (targetWsId: string) => void;
  menuOpenId: string | null;
  setMenuOpenId: (id: string | null) => void;
  movingConvId: string | null;
  setMovingConvId: (id: string | null) => void;
}) {
  const [menuAnchor, setMenuAnchor] = useState<{ top: number; left: number }>({ top: 0, left: 0 });
  const isMenuOpen = menuOpenId === conv.id;
  const isMoving = movingConvId === conv.id;
  const isBranch = isBranchedConversation(conv);
  const relAge = formatRelativeAge(conv.updated_at || conv.created_at);

  if (isCollapsed) {
    return (
      <button
        onClick={onSelect}
        className={`w-9 h-9 mx-auto rounded-xl flex items-center justify-center transition-colors ${
          isActive
            ? 'bg-[var(--sidebar-item-active)] text-[var(--sidebar-item-active-fg)] border border-[var(--sidebar-item-active-border)]'
            : 'hover:bg-[var(--sidebar-item-hover)] text-[var(--sidebar-section-fg)]'
        }`}
        title={conv.title}
      >
        {isBranch ? <GitBranch className="w-4 h-4" /> : <MessageSquare className="w-4 h-4" />}
      </button>
    );
  }

  return (
    <div
      onClick={onSelect}
      className={`group relative flex items-center justify-between px-2.5 py-1.5 rounded-xl cursor-pointer text-xs transition-all ${
        isActive
          ? 'bg-[var(--sidebar-item-active)] text-[var(--sidebar-item-active-fg)] font-semibold border border-[var(--sidebar-item-active-border)]'
          : 'hover:bg-[var(--sidebar-item-hover)] text-[var(--sidebar-fg)] border border-transparent'
      }`}
    >
      <div className="flex items-center space-x-1.5 truncate flex-1 pr-1 min-w-0">
        {isRunning ? (
          <Loader2
            className="w-3.5 h-3.5 text-emerald-500 animate-spin shrink-0"
            aria-label="正在执行中"
          />
        ) : hasUnread ? (
          <span
            className="w-2 h-2 rounded-full bg-emerald-500 shrink-0 shadow-[0_0_6px_rgba(16,185,129,0.7)]"
            title="有新结果待查看"
            aria-label="有新结果待查看"
          />
        ) : null}
        {Boolean(conv.is_pinned) && <Pin className="w-3 h-3 text-amber-500 shrink-0 rotate-45" />}
        {isBranch && (
          <GitBranch
            className="w-3 h-3 text-emerald-500 shrink-0"
            aria-label="多版本分支会话"
          />
        )}
        {isEditing ? (
          <input
            type="text"
            value={editingTitle}
            onChange={(e) => setEditingTitle(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') onFinishRename();
              if (e.key === 'Escape') setEditingTitle(conv.title);
            }}
            onBlur={onFinishRename}
            autoFocus
            className="w-full bg-surface-200 border border-emerald-500 rounded px-1.5 py-0.5 text-xs text-foreground outline-none"
          />
        ) : (
          <span className="truncate" title={conv.title}>
            {conv.title}
          </span>
        )}
      </div>

      {/* 右侧相对时间 & 悬浮「⋮」菜单（Portal 固定定位在按钮右侧外缘，避免遮挡下方标题或被滚动容器裁切） */}
      {!isEditing && (
        <div className="relative flex items-center shrink-0">
          {relAge && !isMenuOpen && (
            <span className="text-[10px] text-muted-foreground/75 font-mono group-hover:hidden pl-1">
              {relAge}
            </span>
          )}
          <button
            type="button"
            onMouseDown={(e) => e.stopPropagation()}
            onClick={(e) => {
              e.stopPropagation();
              if (isMenuOpen) {
                setMenuOpenId(null);
                setMovingConvId(null);
              } else {
                const rect = e.currentTarget.getBoundingClientRect();
                setMenuAnchor({
                  top: Math.min(rect.top, window.innerHeight - 240),
                  left: Math.min(rect.right + 8, window.innerWidth - 200),
                });
                setMenuOpenId(conv.id);
                setMovingConvId(null);
              }
            }}
            className={`p-0.5 rounded-full hover:bg-surface-200 transition-opacity ${
              isMenuOpen ? 'opacity-100 block' : 'hidden group-hover:block'
            }`}
          >
            <MoreVertical className="w-3.5 h-3.5 text-muted-foreground" />
          </button>

          {isMenuOpen &&
            typeof document !== 'undefined' &&
            createPortal(
              <div
                style={{ top: `${menuAnchor.top}px`, left: `${menuAnchor.left}px` }}
                className="fixed w-44 rounded-2xl bg-white dark:bg-[#282a2c] text-foreground p-1.5 shadow-xl z-[90] animate-scale-in text-xs font-normal"
                onMouseDown={(e) => e.stopPropagation()}
                onClick={(e) => e.stopPropagation()}
              >
                <button
                  type="button"
                  onClick={() => {
                    onShare();
                    setMenuOpenId(null);
                  }}
                  className="w-full flex items-center space-x-2.5 px-2.5 py-2 rounded-xl hover:bg-black/5 dark:hover:bg-white/[0.07] transition-colors"
                >
                  <Share2 className="w-3.5 h-3.5 text-muted-foreground shrink-0" strokeWidth={1.75} />
                  <span>分享对话内容</span>
                </button>
                <button
                  type="button"
                  onClick={() => {
                    onTogglePin();
                    setMenuOpenId(null);
                  }}
                  className="w-full flex items-center space-x-2.5 px-2.5 py-2 rounded-xl hover:bg-black/5 dark:hover:bg-white/[0.07] transition-colors"
                >
                  <Pin className="w-3.5 h-3.5 text-muted-foreground shrink-0" strokeWidth={1.75} />
                  <span>{conv.is_pinned ? '取消置顶' : '置顶'}</span>
                </button>
                <button
                  type="button"
                  onClick={() => onStartRename()}
                  className="w-full flex items-center space-x-2.5 px-2.5 py-2 rounded-xl hover:bg-black/5 dark:hover:bg-white/[0.07] transition-colors"
                >
                  <Edit2 className="w-3.5 h-3.5 text-muted-foreground shrink-0" strokeWidth={1.75} />
                  <span>重命名</span>
                </button>

                {/* 移动到其他工作区（精简紧凑） */}
                <div>
                  <button
                    type="button"
                    onClick={() => setMovingConvId(isMoving ? null : conv.id)}
                    className="w-full flex items-center justify-between px-2.5 py-2 rounded-xl hover:bg-black/5 dark:hover:bg-white/[0.07] transition-colors"
                  >
                    <div className="flex items-center space-x-2.5">
                      <FolderInput className="w-3.5 h-3.5 text-muted-foreground shrink-0" strokeWidth={1.75} />
                      <span>移至项目...</span>
                    </div>
                    <ChevronRight
                      className={`w-3 h-3 text-muted-foreground transition-transform ${
                        isMoving ? 'rotate-90' : ''
                      }`}
                    />
                  </button>

                  {isMoving && (
                    <div className="mt-1 px-1 py-1 bg-black/[0.04] dark:bg-black/25 rounded-xl space-y-0.5 max-h-32 overflow-y-auto">
                      {workspaces.map((w) => (
                        <button
                          key={w.id}
                          type="button"
                          onClick={() => {
                            onMoveWorkspace?.(w.id);
                            setMenuOpenId(null);
                            setMovingConvId(null);
                          }}
                          className={`w-full text-left px-2 py-1 rounded-lg text-[11px] truncate ${
                            conv.workspace_id === w.id
                              ? 'text-emerald-500 font-semibold'
                              : 'text-foreground hover:bg-black/5 dark:hover:bg-white/[0.06]'
                          }`}
                        >
                          {w.name}
                        </button>
                      ))}
                    </div>
                  )}
                </div>

                <button
                  type="button"
                  onClick={() => {
                    onDelete();
                    setMenuOpenId(null);
                  }}
                  className="w-full flex items-center space-x-2.5 px-2.5 py-2 mt-1 rounded-xl hover:bg-rose-500/15 text-rose-500 transition-colors"
                >
                  <Trash2 className="w-3.5 h-3.5 shrink-0" strokeWidth={1.75} />
                  <span>删除</span>
                </button>
              </div>,
              document.body
            )}
        </div>
      )}
    </div>
  );
}
