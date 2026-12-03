'use client';

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Activity,
  ArrowLeft,
  CheckCircle2,
  Clock,
  Cpu,
  Eye,
  EyeOff,
  KeyRound,
  Lock,
  Maximize2,
  Minimize2,
  RefreshCw,
  Server,
  ShieldAlert,
  ShieldCheck,
  Unlock,
} from 'lucide-react';
import {
  apiFetch,
  getMasterAdminToken,
  setMasterAdminToken,
} from '@/utils/apiClient';
import {
  DashboardMessageItem,
  DashboardNodeItem,
  NodeEntitlementDetail,
  ScreenDetailDrawer,
} from './ScreenDetailDrawer';

interface DashboardTrendPoint {
  hour: string;
  events: number;
  l3_alerts: number;
}

interface DashboardSummary {
  total_nodes: number;
  online_nodes: number;
  delayed_nodes: number;
  offline_nodes: number;
  pending_nodes: number;
  suspended_nodes: number;
  active_sessions_total: number;
  pending_approvals: number;
  pending_market_requests: number;
  pending_entitlements: number;
  l3_alerts_24h: number;
  audit_events_24h: number;
  open_retro_and_feedback: number;
  total_capabilities: number;
  total_downloads: number;
  total_invocations: number;
}

interface DashboardOverviewData {
  server_version: string;
  server_unix_ts: number;
  summary: DashboardSummary;
  nodes: DashboardNodeItem[];
  messages: DashboardMessageItem[];
  trend_24h: DashboardTrendPoint[];
}

interface MasterCommandScreenProps {
  onBack: () => void;
}

const NODE_STATE_META: Record<
  DashboardNodeItem['live_state'],
  { label: string; dotClass: string; badgeClass: string }
> = {
  online: {
    label: '在线',
    dotClass: 'bg-emerald-400 shadow-[0_0_8px_rgba(16,185,129,0.85)] animate-pulse',
    badgeClass: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30',
  },
  delayed: {
    label: '延迟',
    dotClass: 'bg-amber-400 shadow-[0_0_8px_rgba(245,158,11,0.75)]',
    badgeClass: 'bg-amber-500/15 text-amber-300 border-amber-500/30',
  },
  offline: {
    label: '离线',
    dotClass: 'bg-slate-400',
    badgeClass: 'bg-slate-500/15 text-slate-300 border-slate-500/30',
  },
  pending: {
    label: '待激活',
    dotClass: 'bg-cyan-400',
    badgeClass: 'bg-cyan-500/15 text-cyan-300 border-cyan-500/30',
  },
  suspended: {
    label: '已暂停',
    dotClass: 'bg-rose-400',
    badgeClass: 'bg-rose-500/15 text-rose-300 border-rose-500/30',
  },
  revoked: {
    label: '已吊销',
    dotClass: 'bg-rose-600',
    badgeClass: 'bg-rose-500/20 text-rose-400 border-rose-500/40',
  },
};

const ACTIVITY_SHORT_MAP: Record<string, string> = {
  idle: '空闲',
  chat_active: '对话中',
  task_running: '任务执行',
  waiting_approval: '待人审批',
  scheduled_running: '定时运行',
};

function formatAgeText(sec: number | null): string {
  if (sec === null || sec === undefined) return '无心跳';
  if (sec < 60) return `${sec}s 前`;
  if (sec < 3600) return `${Math.floor(sec / 60)}m 前`;
  return `${Math.floor(sec / 3600)}h 前`;
}

/**
 * AgentHub 主控端全局态势大屏（v1.9.0 Strata Night 版）：
 * - 独立全屏监控视图，汇总全部边缘客户端三态健康度与四类消息详细载荷；
 * - 默认处于「只读投屏态」，仅经管理员解锁并校验 MASTER_ADMIN_TOKEN 后才展示审批与熔断动作。
 */
export function MasterCommandScreen({ onBack }: MasterCommandScreenProps) {
  const [data, setData] = useState<DashboardOverviewData | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [autoRefresh, setAutoRefresh] = useState(true);
  const [isFullscreen, setIsFullscreen] = useState(false);

  // 认证网关态（仅当需要访问接口输入 token）与大屏只读投屏锁定态（默认锁定为只读）
  const [authRequired, setAuthRequired] = useState(false);
  const [authTokenInput, setAuthTokenInput] = useState('');
  const [authError, setAuthError] = useState('');
  const [isControlUnlocked, setIsControlUnlocked] = useState(false);
  const [showUnlockModal, setShowUnlockModal] = useState(false);
  const [unlockTokenInput, setUnlockTokenInput] = useState('');
  const [showUnlockSecret, setShowUnlockSecret] = useState(false);
  const [unlockError, setUnlockError] = useState('');
  const [unlockBusy, setUnlockBusy] = useState(false);

  // 筛选与抽屉检查态
  const [nodeFilter, setNodeFilter] = useState<'all' | 'online' | 'delayed' | 'offline' | 'abnormal'>('all');
  const [msgCategory, setMsgCategory] = useState<'all' | 'audit' | 'approval' | 'feedback' | 'publish'>('all');
  const [l3Only, setL3Only] = useState(false);
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);

  const [drawerOpen, setDrawerOpen] = useState(false);
  const [drawerMode, setDrawerMode] = useState<'message' | 'node' | null>(null);
  const [activeMessage, setActiveMessage] = useState<DashboardMessageItem | null>(null);
  const [activeNode, setActiveNode] = useState<DashboardNodeItem | null>(null);
  const [nodeEntitlements, setNodeEntitlements] = useState<NodeEntitlementDetail[]>([]);
  const [loadingNodeDetail, setLoadingNodeDetail] = useState(false);
  const [toastNotice, setToastNotice] = useState('');

  const loadOverview = useCallback(async (silent: boolean = false) => {
    if (!silent) setRefreshing(true);
    try {
      const res = await apiFetch('/api/v1/master/admin/dashboard/overview?limit=100');
      if (res.status === 401 || res.status === 403) {
        setAuthRequired(true);
        return;
      }
      const json = await res.json().catch(() => ({}));
      if (res.ok && json.success) {
        setAuthRequired(false);
        setData(json.data);
      }
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    loadOverview();
  }, [loadOverview]);

  useEffect(() => {
    if (!autoRefresh || authRequired) return;
    const timer = setInterval(() => {
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
      void loadOverview(true);
    }, 15000);
    return () => clearInterval(timer);
  }, [autoRefresh, authRequired, loadOverview]);

  useEffect(() => {
    const onFsChange = () => setIsFullscreen(Boolean(document.fullscreenElement));
    document.addEventListener('fullscreenchange', onFsChange);
    return () => document.removeEventListener('fullscreenchange', onFsChange);
  }, []);

  const handleToggleFullscreen = async () => {
    try {
      if (!document.fullscreenElement) {
        await document.documentElement.requestFullscreen();
      } else {
        await document.exitFullscreen();
      }
    } catch {
      // 忽略浏览器权限拦截
    }
  };

  const handleInitialAuthSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const clean = authTokenInput.trim();
    if (!clean) return;
    setAuthError('');
    try {
      const res = await fetch('/api/v1/master/admin/auth/session', {
        headers: { 'X-Master-Admin-Token': clean },
      });
      if (!res.ok) {
        setAuthError('主控管理密钥校验失败，请核对 MASTER_ADMIN_TOKEN');
        return;
      }
      setMasterAdminToken(clean);
      setAuthTokenInput('');
      setAuthRequired(false);
      await loadOverview();
    } catch (err) {
      setAuthError(err instanceof Error ? err.message : '网络异常');
    }
  };

  const handleOpenUnlockModal = () => {
    if (isControlUnlocked) {
      setIsControlUnlocked(false);
      setToastNotice('已切换回「只读投屏态」');
      return;
    }
    setUnlockTokenInput(getMasterAdminToken() || '');
    setUnlockError('');
    setShowUnlockModal(true);
  };

  const handleConfirmUnlock = async (e: React.FormEvent) => {
    e.preventDefault();
    setUnlockBusy(true);
    setUnlockError('');
    const candidate = unlockTokenInput.trim();
    try {
      const headers: Record<string, string> = {};
      if (candidate) headers['X-Master-Admin-Token'] = candidate;
      const res = await apiFetch('/api/v1/master/admin/auth/session', { headers });
      if (!res.ok) {
        setUnlockError('MASTER_ADMIN_TOKEN 校验失败，无法解锁管控操作');
        return;
      }
      if (candidate) setMasterAdminToken(candidate);
      setIsControlUnlocked(true);
      setShowUnlockModal(false);
      setToastNotice('已验证密钥并解锁大屏审批与熔断权限');
    } catch (err) {
      setUnlockError(err instanceof Error ? err.message : '验证请求异常');
    } finally {
      setUnlockBusy(false);
    }
  };

  const handleInspectNode = async (node: DashboardNodeItem) => {
    const toggleClear = selectedNodeId === node.node_id && drawerOpen && drawerMode === 'node';
    if (toggleClear) {
      setSelectedNodeId(null);
      setDrawerOpen(false);
      return;
    }
    setSelectedNodeId(node.node_id);
    setActiveNode(node);
    setActiveMessage(null);
    setDrawerMode('node');
    setDrawerOpen(true);
    setLoadingNodeDetail(true);
    try {
      const res = await apiFetch(`/api/v1/master/admin/dashboard/nodes/${encodeURIComponent(node.node_id)}`);
      const json = await res.json().catch(() => ({}));
      if (res.ok && json.success) {
        setNodeEntitlements(json.data?.entitlements || []);
        if (json.data?.node) setActiveNode(json.data.node);
      } else {
        setNodeEntitlements([]);
      }
    } finally {
      setLoadingNodeDetail(false);
    }
  };

  const handleInspectMessage = (msg: DashboardMessageItem) => {
    setActiveMessage(msg);
    setActiveNode(null);
    setDrawerMode('message');
    setDrawerOpen(true);
  };

  const filteredNodes = useMemo(() => {
    const list = data?.nodes || [];
    return list.filter((n) => {
      if (nodeFilter === 'all') return true;
      if (nodeFilter === 'abnormal') {
        return n.live_state === 'pending' || n.live_state === 'suspended' || n.live_state === 'revoked';
      }
      return n.live_state === nodeFilter;
    });
  }, [data?.nodes, nodeFilter]);

  const filteredMessages = useMemo(() => {
    const list = data?.messages || [];
    return list.filter((m) => {
      if (selectedNodeId && m.node_id !== selectedNodeId) return false;
      if (msgCategory !== 'all' && m.category !== msgCategory) return false;
      if (l3Only && m.level !== 'L3') return false;
      return true;
    });
  }, [data?.messages, selectedNodeId, msgCategory, l3Only]);

  const maxTrendVal = useMemo(() => {
    const pts = data?.trend_24h || [];
    return Math.max(1, ...pts.map((p) => p.events));
  }, [data?.trend_24h]);

  if (authRequired) {
    return (
      <div className="w-screen h-screen bg-[#070b12] text-[#edf2f7] flex items-center justify-center p-4">
        <div className="w-full max-w-md rounded-2xl border border-cyan-500/25 bg-[#0e1523]/90 p-6 space-y-4 shadow-2xl">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2.5">
              <KeyRound className="w-5 h-5 text-emerald-400" />
              <div>
                <h2 className="text-sm font-semibold">主控大屏访问验证</h2>
                <p className="text-[11px] text-slate-400">请输入服务端 MASTER_ADMIN_TOKEN 加载全网态势</p>
              </div>
            </div>
            <button
              type="button"
              onClick={onBack}
              className="text-xs text-slate-400 hover:text-white flex items-center gap-1"
            >
              <ArrowLeft className="w-3.5 h-3.5" />
              <span>返回</span>
            </button>
          </div>

          <form onSubmit={handleInitialAuthSubmit} className="space-y-3 text-xs">
            <input
              type="password"
              required
              value={authTokenInput}
              onChange={(e) => setAuthTokenInput(e.target.value)}
              placeholder="输入 MASTER_ADMIN_TOKEN..."
              className="w-full px-3 py-2 rounded-xl bg-[#070b12] border border-slate-700 text-white font-mono"
            />
            {authError && <div className="text-rose-400 text-[11px]">{authError}</div>}
            <button
              type="submit"
              className="w-full py-2 rounded-xl bg-emerald-600 hover:bg-emerald-500 text-white font-semibold"
            >
              进入全局态势大屏（只读投屏态）
            </button>
          </form>
        </div>
      </div>
    );
  }

  const summary = data?.summary;

  return (
    <div
      className="w-screen h-screen overflow-hidden flex flex-col bg-[#070b12] text-[#edf2f7] relative select-none"
      style={{
        backgroundImage:
          'radial-gradient(circle at 14% 10%, rgba(56,189,248,0.09), transparent 36%), radial-gradient(circle at 86% 90%, rgba(16,185,129,0.08), transparent 38%), radial-gradient(rgba(148,163,184,0.14) 1px, transparent 1px)',
        backgroundSize: '100% 100%, 100% 100%, 24px 24px',
      }}
    >
      {/* 顶部全局态势命令栏 */}
      <header className="h-14 shrink-0 px-4 md:px-6 border-b border-slate-800/80 bg-[#0b111d]/85 backdrop-blur-md flex items-center justify-between gap-4">
        <div className="flex items-center gap-3 min-w-0">
          <button
            type="button"
            onClick={onBack}
            className="px-2.5 py-1.5 rounded-lg border border-slate-700/80 bg-slate-900/70 hover:border-cyan-400/50 text-xs text-slate-300 hover:text-white flex items-center gap-1.5 transition-colors shrink-0"
          >
            <ArrowLeft className="w-3.5 h-3.5" />
            <span>返回控制台</span>
          </button>

          <div className="flex items-center gap-2.5 min-w-0">
            <span className="w-2.5 h-2.5 rounded-full bg-emerald-400 shadow-[0_0_10px_#10b981] animate-pulse shrink-0" />
            <div className="min-w-0">
              <div className="text-sm font-bold tracking-wide truncate flex items-center gap-2">
                <span>AgentHub Master · 全局态势大屏</span>
                {data?.server_version && (
                  <span className="px-1.5 py-0.5 rounded bg-slate-800 border border-slate-700 text-[10px] font-mono text-cyan-300">
                    v{data.server_version}
                  </span>
                )}
              </div>
            </div>
          </div>
        </div>

        {/* 核心 4 维 KPI（tabular-nums 防抖动） */}
        <div className="hidden lg:flex items-center gap-6 tabular-nums">
          <div className="flex items-baseline gap-2 text-xs">
            <span className="text-slate-400">客户端</span>
            <strong className="text-base font-bold text-emerald-400">{summary?.online_nodes ?? 0}</strong>
            <span className="text-slate-500">在线</span>
            {(summary?.delayed_nodes ?? 0) > 0 && (
              <span className="text-amber-400 font-semibold">{summary?.delayed_nodes} 延迟</span>
            )}
            <span className="text-slate-500">/ {summary?.total_nodes ?? 0}</span>
          </div>
          <div className="h-4 w-px bg-slate-800" />
          <div className="flex items-baseline gap-2 text-xs">
            <span className="text-slate-400">待审门禁</span>
            <strong className={`text-base font-bold ${(summary?.pending_approvals ?? 0) > 0 ? 'text-amber-400' : 'text-slate-200'}`}>
              {summary?.pending_approvals ?? 0}
            </strong>
          </div>
          <div className="h-4 w-px bg-slate-800" />
          <div className="flex items-baseline gap-2 text-xs">
            <span className="text-slate-400">24h L3 告警</span>
            <strong className={`text-base font-bold ${(summary?.l3_alerts_24h ?? 0) > 0 ? 'text-rose-400' : 'text-emerald-400'}`}>
              {summary?.l3_alerts_24h ?? 0}
            </strong>
          </div>
          <div className="h-4 w-px bg-slate-800" />
          <div className="flex items-baseline gap-2 text-xs">
            <span className="text-slate-400">全网活跃会话</span>
            <strong className="text-base font-bold text-cyan-400">{summary?.active_sessions_total ?? 0}</strong>
          </div>
        </div>

        {/* 右侧控制按钮组 */}
        <div className="flex items-center gap-2 shrink-0">
          <button
            type="button"
            onClick={() => setAutoRefresh((v) => !v)}
            className={`px-2.5 py-1.5 rounded-lg border text-[11px] font-medium flex items-center gap-1.5 transition-colors ${
              autoRefresh
                ? 'border-emerald-500/35 bg-emerald-500/10 text-emerald-300'
                : 'border-slate-700 bg-slate-900/60 text-slate-400'
            }`}
            title="开启/暂停 15 秒自动刷新"
          >
            <Activity className="w-3.5 h-3.5" />
            <span className="hidden sm:inline">{autoRefresh ? '15s 同步中' : '已暂停同步'}</span>
          </button>

          <button
            type="button"
            onClick={() => loadOverview()}
            disabled={refreshing}
            className="p-1.5 rounded-lg border border-slate-700 bg-slate-900/70 hover:border-cyan-400/50 text-slate-300 hover:text-white"
            title="立即刷新"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${refreshing ? 'animate-spin' : ''}`} />
          </button>

          <button
            type="button"
            onClick={handleOpenUnlockModal}
            className={`px-2.5 py-1.5 rounded-lg border text-[11px] font-semibold flex items-center gap-1.5 transition-colors ${
              isControlUnlocked
                ? 'border-emerald-500/45 bg-emerald-500/15 text-emerald-300 hover:bg-emerald-500/25'
                : 'border-amber-500/40 bg-amber-500/10 text-amber-300 hover:bg-amber-500/20'
            }`}
            title={isControlUnlocked ? '点击重新锁定为只读投屏态' : '解锁后可在抽屉内直接审批与熔断'}
          >
            {isControlUnlocked ? <Unlock className="w-3.5 h-3.5" /> : <Lock className="w-3.5 h-3.5" />}
            <span>{isControlUnlocked ? '已解锁管控' : '只读投屏态'}</span>
          </button>

          <button
            type="button"
            onClick={handleToggleFullscreen}
            className="p-1.5 rounded-lg border border-slate-700 bg-slate-900/70 hover:border-cyan-400/50 text-slate-300 hover:text-white"
            title={isFullscreen ? '退出全屏' : '全屏投屏'}
          >
            {isFullscreen ? <Minimize2 className="w-3.5 h-3.5" /> : <Maximize2 className="w-3.5 h-3.5" />}
          </button>
        </div>
      </header>

      {toastNotice && (
        <div className="mx-6 mt-2 px-3.5 py-2 rounded-xl border border-emerald-500/35 bg-emerald-500/10 text-emerald-300 text-xs flex items-center justify-between">
          <span>{toastNotice}</span>
          <button type="button" onClick={() => setToastNotice('')} className="text-emerald-200 hover:text-white">
            关闭
          </button>
        </div>
      )}

      {/* 主体两栏结构（左 60% 客户端矩阵 + 趋势图，右 40% 消息汇总流） */}
      <main className="flex-1 min-h-0 grid grid-cols-1 lg:grid-cols-12 overflow-hidden">
        {/* 左区：客户端节点状态矩阵 */}
        <section className="lg:col-span-7 border-b lg:border-b-0 lg:border-r border-slate-800/80 p-4 md:p-5 flex flex-col gap-3.5 min-h-0 overflow-hidden">
          <div className="flex flex-wrap items-center justify-between gap-2 shrink-0">
            <div className="flex items-center gap-2 text-xs font-semibold text-slate-200">
              <Server className="w-4 h-4 text-cyan-400" />
              <span>全网注册客户端矩阵</span>
              <span className="text-[11px] font-normal text-slate-400">
                （≤90s 在线 · 90~180s 延迟 · &gt;180s 离线）
              </span>
            </div>
            <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
              {[
                { id: 'all', label: `全部 (${summary?.total_nodes ?? 0})` },
                { id: 'online', label: `在线 (${summary?.online_nodes ?? 0})` },
                { id: 'delayed', label: `延迟 (${summary?.delayed_nodes ?? 0})` },
                { id: 'offline', label: `离线 (${summary?.offline_nodes ?? 0})` },
                { id: 'abnormal', label: `待激活/熔断 (${(summary?.pending_nodes ?? 0) + (summary?.suspended_nodes ?? 0)})` },
              ].map((f) => (
                <button
                  key={f.id}
                  type="button"
                  onClick={() => setNodeFilter(f.id as typeof nodeFilter)}
                  className={`px-2.5 py-1 rounded-lg border transition-colors ${
                    nodeFilter === f.id
                      ? 'bg-emerald-500/15 border-emerald-500/40 text-emerald-300 font-semibold'
                      : 'border-slate-800 text-slate-400 hover:text-slate-200'
                  }`}
                >
                  {f.label}
                </button>
              ))}
            </div>
          </div>

          {/* 客户端卡片列表 */}
          <div className="flex-1 min-h-0 overflow-y-auto pr-1">
            {loading ? (
              <div className="h-full flex items-center justify-center text-xs text-slate-400">
                正在同步主控节点与全网事件流...
              </div>
            ) : filteredNodes.length === 0 ? (
              <div className="h-44 rounded-2xl border border-dashed border-slate-800 flex items-center justify-center text-xs text-slate-500">
                当前筛选条件下暂无边缘客户端节点
              </div>
            ) : (
              <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                {filteredNodes.map((n) => {
                  const meta = NODE_STATE_META[n.live_state] || NODE_STATE_META.offline;
                  const isSel = selectedNodeId === n.node_id;
                  return (
                    <button
                      key={n.node_id}
                      type="button"
                      onClick={() => handleInspectNode(n)}
                      className={`text-left p-3.5 rounded-2xl border transition-all bg-[#0e1523]/80 backdrop-blur-sm space-y-2.5 ${
                        isSel
                          ? 'border-emerald-400 shadow-[0_0_0_1px_rgba(16,185,129,0.5)]'
                          : 'border-slate-800/90 hover:border-cyan-400/50'
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex items-center gap-2 min-w-0">
                          <span className={`w-2 h-2 rounded-full shrink-0 ${meta.dotClass}`} />
                          <span className="font-semibold text-sm text-white truncate">{n.node_name}</span>
                        </div>
                        <span className={`px-2 py-0.5 rounded-full border text-[10px] font-semibold shrink-0 ${meta.badgeClass}`}>
                          {meta.label}
                        </span>
                      </div>

                      <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1 text-[11px] text-slate-400 tabular-nums">
                        <span>{n.org_name || '未分组'}</span>
                        <span>· {n.bound_role}</span>
                        <span className={n.version_outdated ? 'text-amber-300' : ''}>
                          · v{n.client_version}
                          {n.version_outdated ? ' ↑' : ''}
                        </span>
                        <span className="flex items-center gap-1 text-slate-300">
                          · <Clock className="w-3 h-3 text-slate-500" />
                          {formatAgeText(n.heartbeat_age_seconds)}
                        </span>
                      </div>

                      <div className="flex items-center justify-between gap-2 text-[11px] tabular-nums">
                        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-slate-900 border border-slate-800 text-cyan-300">
                          <Cpu className="w-3 h-3" />
                          <span>
                            {ACTIVITY_SHORT_MAP[n.current_activity_type] || n.current_activity_type}
                            {n.active_sessions_count > 0 ? ` (${n.active_sessions_count})` : ''}
                          </span>
                        </span>
                        <span className="text-slate-400 truncate">
                          {n.last_activity ? n.last_activity.title : '暂无近期事件'}
                        </span>
                      </div>

                      <div className="pt-2 border-t border-slate-800/70 flex items-center justify-between text-[11px] text-slate-400 tabular-nums">
                        <span>
                          能力 <strong className="text-slate-200">{n.active_cap_count}</strong> · 策略 v{n.policy_version}
                        </span>
                        <span className={n.l3_24h_count > 0 ? 'text-rose-400 font-semibold' : 'text-emerald-400'}>
                          {n.l3_24h_count > 0
                            ? `24h L3 告警: ${n.l3_24h_count}`
                            : n.market_access_status === 'APPROVED'
                              ? '门禁已解锁'
                              : n.market_access_status}
                        </span>
                      </div>
                    </button>
                  );
                })}
              </div>
            )}
          </div>

          {/* 精简 24 小时全网审计/告警趋势图 */}
          <div className="shrink-0 rounded-2xl border border-slate-800/90 bg-[#0b111d]/85 px-4 py-3 space-y-2">
            <div className="flex items-center justify-between text-[11px]">
              <span className="font-semibold text-slate-300">近 24 小时全网安全审计与 L3 告警分布</span>
              <span className="font-mono text-slate-400 tabular-nums">
                24h 审计 {summary?.audit_events_24h ?? 0} · 累计调用 {summary?.total_invocations ?? 0}
              </span>
            </div>
            <div className="h-14 flex items-end gap-1 pt-1">
              {(data?.trend_24h || []).map((pt, idx) => {
                const hPct = Math.max(8, Math.round((pt.events / maxTrendVal) * 100));
                const hasL3 = pt.l3_alerts > 0;
                return (
                  <div
                    key={`${pt.hour}-${idx}`}
                    className="flex-1 h-full flex flex-col justify-end group relative"
                    title={`${pt.hour} · 审计事件 ${pt.events} · L3 告警 ${pt.l3_alerts}`}
                  >
                    <div
                      className={`w-full rounded-t transition-all ${
                        hasL3
                          ? 'bg-rose-500/80 group-hover:bg-rose-400'
                          : pt.events > 0
                            ? 'bg-cyan-500/55 group-hover:bg-cyan-400'
                            : 'bg-slate-800/70'
                      }`}
                      style={{ height: `${hPct}%` }}
                    />
                  </div>
                );
              })}
            </div>
          </div>
        </section>

        {/* 右区：四类汇总消息流 */}
        <section className="lg:col-span-5 bg-[#090e18]/75 p-4 md:p-5 flex flex-col gap-3 min-h-0 overflow-hidden">
          <div className="flex items-center justify-between gap-2 shrink-0">
            <div className="flex items-center gap-2 text-xs font-semibold text-slate-200">
              <ShieldAlert className="w-4 h-4 text-emerald-400" />
              <span>客户端汇总消息流</span>
            </div>
            <div className="flex items-center gap-2 text-[11px]">
              {selectedNodeId && (
                <button
                  type="button"
                  onClick={() => setSelectedNodeId(null)}
                  className="px-2 py-0.5 rounded bg-cyan-500/15 border border-cyan-500/30 text-cyan-300 hover:bg-cyan-500/25"
                >
                  清除节点筛选 ✕
                </button>
              )}
              <button
                type="button"
                onClick={() => setL3Only((v) => !v)}
                className={`px-2 py-0.5 rounded border transition-colors ${
                  l3Only
                    ? 'bg-rose-500/20 border-rose-500/40 text-rose-300 font-semibold'
                    : 'border-slate-800 text-slate-400 hover:text-slate-200'
                }`}
              >
                仅看 L3 高危
              </button>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-1.5 text-[11px] shrink-0">
            {[
              { id: 'all', label: '全部消息' },
              { id: 'audit', label: '审计告警' },
              { id: 'approval', label: '门禁审批' },
              { id: 'feedback', label: '反馈/复盘' },
              { id: 'publish', label: '上架动态' },
            ].map((c) => (
              <button
                key={c.id}
                type="button"
                onClick={() => setMsgCategory(c.id as typeof msgCategory)}
                className={`px-2.5 py-1 rounded-lg border transition-colors ${
                  msgCategory === c.id
                    ? 'bg-cyan-500/15 border-cyan-500/40 text-cyan-300 font-semibold'
                    : 'border-slate-800 text-slate-400 hover:text-slate-200'
                }`}
              >
                {c.label}
              </button>
            ))}
          </div>

          <div className="flex-1 min-h-0 overflow-y-auto space-y-2 pr-1">
            {filteredMessages.length === 0 ? (
              <div className="h-44 rounded-2xl border border-dashed border-slate-800 flex items-center justify-center text-xs text-slate-500 gap-2">
                <CheckCircle2 className="w-4 h-4 text-emerald-500" />
                <span>当前筛选下暂无上报消息</span>
              </div>
            ) : (
              filteredMessages.map((m) => {
                const isSelected = activeMessage?.id === m.id && drawerOpen;
                const badgeStyle =
                  m.level === 'L3'
                    ? 'bg-rose-500/15 text-rose-300 border-rose-500/35'
                    : m.level === 'WARN'
                      ? 'bg-amber-500/15 text-amber-300 border-amber-500/35'
                      : 'bg-cyan-500/15 text-cyan-300 border-cyan-500/35';

                return (
                  <button
                    key={m.id}
                    type="button"
                    onClick={() => handleInspectMessage(m)}
                    className={`w-full text-left p-3 rounded-xl border transition-all space-y-1.5 ${
                      isSelected
                        ? 'border-emerald-400 bg-emerald-500/10'
                        : 'border-slate-800/90 bg-[#0e1523]/75 hover:border-cyan-400/50'
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2 text-[11px]">
                      <span className={`px-2 py-0.5 rounded-full border font-semibold ${badgeStyle}`}>
                        {m.level} · {m.node_name}
                      </span>
                      <span className="font-mono text-slate-400 tabular-nums shrink-0">{m.time_str}</span>
                    </div>
                    <div className="text-xs font-semibold text-white line-clamp-1">{m.title}</div>
                    <div className="text-[11px] text-slate-400 line-clamp-2 leading-relaxed">{m.summary}</div>
                    <div className="flex items-center justify-between text-[10px] text-slate-500 font-mono pt-0.5">
                      <span>{m.node_id}</span>
                      <span className="text-cyan-400">查看详细内容 →</span>
                    </div>
                  </button>
                );
              })
            )}
          </div>
        </section>
      </main>

      {/* 解锁管控校验弹窗（仅解锁时才显露审批与熔断动作） */}
      {showUnlockModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4">
          <div className="w-full max-w-sm rounded-2xl border border-amber-500/35 bg-[#0e1523] p-5 space-y-4 shadow-2xl">
            <div className="flex items-center gap-2.5">
              <ShieldCheck className="w-5 h-5 text-amber-400" />
              <div>
                <h3 className="text-sm font-semibold text-white">解锁大屏管控操作权限</h3>
                <p className="text-[11px] text-slate-400">
                  校验 MASTER_ADMIN_TOKEN 后即可在抽屉中审批或熔断节点
                </p>
              </div>
            </div>

            <form onSubmit={handleConfirmUnlock} className="space-y-3 text-xs">
              <div className="relative">
                <input
                  type={showUnlockSecret ? 'text' : 'password'}
                  value={unlockTokenInput}
                  onChange={(e) => setUnlockTokenInput(e.target.value)}
                  placeholder="输入 MASTER_ADMIN_TOKEN（本机直连未配置密钥可直接提交）"
                  className="w-full px-3 py-2 pr-9 rounded-xl bg-[#070b12] border border-slate-700 text-white font-mono"
                />
                <button
                  type="button"
                  onClick={() => setShowUnlockSecret((v) => !v)}
                  className="absolute right-2.5 top-2 text-slate-400 hover:text-white"
                >
                  {showUnlockSecret ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                </button>
              </div>
              {unlockError && <div className="text-rose-400 text-[11px]">{unlockError}</div>}
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => setShowUnlockModal(false)}
                  className="flex-1 py-2 rounded-xl border border-slate-700 text-slate-300 hover:bg-slate-800"
                >
                  保持只读
                </button>
                <button
                  type="submit"
                  disabled={unlockBusy}
                  className="flex-1 py-2 rounded-xl bg-amber-600 hover:bg-amber-500 disabled:opacity-50 text-white font-semibold"
                >
                  {unlockBusy ? '校验中...' : '验证并解锁'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* 右侧滑出详细内容检查抽屉 */}
      <ScreenDetailDrawer
        open={drawerOpen}
        mode={drawerMode}
        message={activeMessage}
        node={activeNode}
        nodeEntitlements={nodeEntitlements}
        nodeMessages={(data?.messages || []).filter((m) => activeNode && m.node_id === activeNode.node_id)}
        loadingNodeDetail={loadingNodeDetail}
        isControlUnlocked={isControlUnlocked}
        onRequestUnlock={() => setShowUnlockModal(true)}
        onClose={() => setDrawerOpen(false)}
        onActionCompleted={(notice) => {
          setToastNotice(notice);
          void loadOverview();
          if (drawerMode === 'message') {
            setDrawerOpen(false);
          } else if (drawerMode === 'node' && activeNode) {
            void apiFetch(`/api/v1/master/admin/dashboard/nodes/${encodeURIComponent(activeNode.node_id)}`)
              .then((r) => r.json())
              .then((j) => {
                if (j?.success) {
                  setNodeEntitlements(j.data?.entitlements || []);
                  if (j.data?.node) setActiveNode(j.data.node);
                }
              })
              .catch(() => {});
          }
        }}
      />
    </div>
  );
}

