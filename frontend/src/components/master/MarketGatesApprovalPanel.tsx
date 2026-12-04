'use client';

import React, { useMemo, useState } from 'react';
import {
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Layers,
  List,
  Search,
  Users,
  X,
  XCircle,
} from 'lucide-react';

export interface GateNodeSummary {
  node_id: string;
  node_name: string;
  org_name: string;
  bound_role: string;
}

export interface GateMarketRequestItem {
  request_id: string;
  node_id: string;
  client_version: string;
  auto_check_passed: number;
  auto_check_report_json: string;
  apply_reason: string;
  status: string;
}

export interface GateEntitlementItem {
  id: number;
  node_id: string;
  cap_id: string;
  cap_name?: string;
  cap_type?: string;
  granted_version: string;
  status: string;
  apply_reason: string;
}

export interface MarketGatesApprovalPanelProps {
  nodes: GateNodeSummary[];
  marketReqs: GateMarketRequestItem[];
  entitlements: GateEntitlementItem[];
  onReviewMarket: (reqId: string, approved: boolean) => void;
  onReviewEntitlement: (entId: number, approved: boolean) => void;
  onForceUninstallEntitlement: (ent: GateEntitlementItem, skipConfirm?: boolean) => void;
}

type GateViewMode = 'by_user' | 'by_cap' | 'flat';

const CAP_TYPE_LABELS: Record<string, string> = {
  runbook: '运维剧本',
  expert: '数字专家',
  wiki: '百科空间',
  kb: '知识库',
  schema: '数据结构',
  skill: '主技能',
  mcp: 'MCP 服务',
};

const STATUS_BADGE_MAP: Record<string, string> = {
  PENDING: 'border-amber-500/40 bg-amber-500/15 text-amber-600 dark:text-amber-300',
  ACTIVE: 'border-emerald-500/40 bg-emerald-500/15 text-emerald-600 dark:text-emerald-300',
  APPROVED: 'border-emerald-500/40 bg-emerald-500/15 text-emerald-600 dark:text-emerald-300',
  REJECTED: 'border-rose-500/40 bg-rose-500/15 text-rose-600 dark:text-rose-300',
  REVOKED: 'border-rose-500/40 bg-rose-500/15 text-rose-600 dark:text-rose-300',
};

/**
 * 市场准入与授权审批工作台：支持按用户/功能/类型/状态筛选与分组视图
 */
export function MarketGatesApprovalPanel({
  nodes,
  marketReqs,
  entitlements,
  onReviewMarket,
  onReviewEntitlement,
  onForceUninstallEntitlement,
}: MarketGatesApprovalPanelProps) {
  const [searchText, setSearchText] = useState('');
  const [nodeFilter, setNodeFilter] = useState('all');
  const [capFilter, setCapFilter] = useState('all');
  const [capTypeFilter, setCapTypeFilter] = useState('all');
  const [statusFilter, setStatusFilter] = useState('all');
  const [hideBundledDeps, setHideBundledDeps] = useState(false);
  const [viewMode, setViewMode] = useState<GateViewMode>('by_user');
  const [gate1Expanded, setGate1Expanded] = useState<boolean | null>(null);
  const [collapsedGroups, setCollapsedGroups] = useState<Record<string, boolean>>({});
  const [confirmRevokeId, setConfirmRevokeId] = useState<number | null>(null);

  const nodeMap = useMemo(() => {
    const map = new Map<string, GateNodeSummary>();
    for (const n of nodes) {
      map.set(n.node_id, n);
    }
    return map;
  }, [nodes]);

  const getNodeLabel = (nodeId: string): string => {
    const n = nodeMap.get(nodeId);
    if (!n) return nodeId;
    return n.org_name ? `${n.node_name} (${n.org_name})` : n.node_name;
  };

  // 下拉选项：涉及的用户列表与能力列表
  const userOptions = useMemo(() => {
    const ids = new Set<string>();
    marketReqs.forEach((r) => ids.add(r.node_id));
    entitlements.forEach((e) => ids.add(e.node_id));
    return Array.from(ids).map((id) => ({
      nodeId: id,
      label: getNodeLabel(id),
    }));
  }, [marketReqs, entitlements, nodeMap]);

  const capOptions = useMemo(() => {
    const map = new Map<string, { capId: string; label: string; capType: string }>();
    for (const e of entitlements) {
      if (!map.has(e.cap_id)) {
        const typeLabel = CAP_TYPE_LABELS[e.cap_type || ''] || e.cap_type || 'cap';
        map.set(e.cap_id, {
          capId: e.cap_id,
          label: `${e.cap_name || e.cap_id} (${typeLabel})`,
          capType: e.cap_type || 'other',
        });
      }
    }
    return Array.from(map.values()).sort((a, b) => a.label.localeCompare(b.label, 'zh-CN'));
  }, [entitlements]);

  const capTypes = useMemo(() => {
    const set = new Set<string>();
    entitlements.forEach((e) => set.add(e.cap_type || 'other'));
    return Array.from(set).sort();
  }, [entitlements]);

  // 统计数字
  const pendingMarketCount = useMemo(
    () => marketReqs.filter((r) => r.status === 'PENDING').length,
    [marketReqs]
  );
  const pendingEntCount = useMemo(
    () => entitlements.filter((e) => e.status === 'PENDING').length,
    [entitlements]
  );
  const activeEntCount = useMemo(
    () => entitlements.filter((e) => e.status === 'ACTIVE').length,
    [entitlements]
  );
  const showGate1List = gate1Expanded !== null ? gate1Expanded : pendingMarketCount > 0;

  // 第一道门筛选
  const filteredMarketReqs = useMemo(() => {
    const q = searchText.trim().toLowerCase();
    return marketReqs
      .filter((req) => {
        if (nodeFilter !== 'all' && req.node_id !== nodeFilter) return false;
        if (statusFilter === 'PENDING' && req.status !== 'PENDING') return false;
        if (statusFilter === 'ACTIVE' && req.status !== 'APPROVED') return false;
        if (statusFilter === 'OTHER' && ['PENDING', 'APPROVED'].includes(req.status)) return false;
        if (!q) return true;
        const n = nodeMap.get(req.node_id);
        const hay = [
          req.node_id,
          n?.node_name || '',
          n?.org_name || '',
          req.apply_reason || '',
          req.status,
        ]
          .join(' ')
          .toLowerCase();
        return hay.includes(q);
      })
      .sort((a, b) => (a.status === 'PENDING' ? -1 : 0) - (b.status === 'PENDING' ? -1 : 0));
  }, [marketReqs, nodeFilter, statusFilter, searchText, nodeMap]);

  // 第二道门筛选
  const filteredEntitlements = useMemo(() => {
    const q = searchText.trim().toLowerCase();
    return entitlements
      .filter((ent) => {
        if (nodeFilter !== 'all' && ent.node_id !== nodeFilter) return false;
        if (capFilter !== 'all' && ent.cap_id !== capFilter) return false;
        if (capTypeFilter !== 'all' && (ent.cap_type || 'other') !== capTypeFilter) return false;
        if (statusFilter === 'PENDING' && ent.status !== 'PENDING') return false;
        if (statusFilter === 'ACTIVE' && ent.status !== 'ACTIVE') return false;
        if (statusFilter === 'OTHER' && ['PENDING', 'ACTIVE'].includes(ent.status)) return false;
        if (hideBundledDeps && (ent.apply_reason || '').includes('连带依赖授权')) return false;
        if (!q) return true;
        const n = nodeMap.get(ent.node_id);
        const hay = [
          ent.node_id,
          n?.node_name || '',
          n?.org_name || '',
          ent.cap_id,
          ent.cap_name || '',
          ent.cap_type || '',
          ent.apply_reason || '',
          ent.status,
        ]
          .join(' ')
          .toLowerCase();
        return hay.includes(q);
      })
      .sort((a, b) => (a.status === 'PENDING' ? -1 : 0) - (b.status === 'PENDING' ? -1 : 0));
  }, [
    entitlements,
    nodeFilter,
    capFilter,
    capTypeFilter,
    statusFilter,
    hideBundledDeps,
    searchText,
    nodeMap,
  ]);

  // 按用户分组
  const groupedByUser = useMemo(() => {
    const map = new Map<string, GateEntitlementItem[]>();
    for (const ent of filteredEntitlements) {
      const list = map.get(ent.node_id) || [];
      list.push(ent);
      map.set(ent.node_id, list);
    }
    return Array.from(map.entries()).map(([nodeId, items]) => ({
      key: nodeId,
      nodeId,
      node: nodeMap.get(nodeId),
      items,
      pendingCnt: items.filter((i) => i.status === 'PENDING').length,
      activeCnt: items.filter((i) => i.status === 'ACTIVE').length,
    }));
  }, [filteredEntitlements, nodeMap]);

  // 按功能分组
  const groupedByCap = useMemo(() => {
    const map = new Map<string, GateEntitlementItem[]>();
    for (const ent of filteredEntitlements) {
      const list = map.get(ent.cap_id) || [];
      list.push(ent);
      map.set(ent.cap_id, list);
    }
    return Array.from(map.entries()).map(([capId, items]) => ({
      key: capId,
      capId,
      capName: items[0]?.cap_name || capId,
      capType: items[0]?.cap_type || 'cap',
      items,
      pendingCnt: items.filter((i) => i.status === 'PENDING').length,
      activeCnt: items.filter((i) => i.status === 'ACTIVE').length,
    }));
  }, [filteredEntitlements]);

  const hasFilters =
    searchText.trim() !== '' ||
    nodeFilter !== 'all' ||
    capFilter !== 'all' ||
    capTypeFilter !== 'all' ||
    statusFilter !== 'all' ||
    hideBundledDeps;

  const clearAllFilters = () => {
    setSearchText('');
    setNodeFilter('all');
    setCapFilter('all');
    setCapTypeFilter('all');
    setStatusFilter('all');
    setHideBundledDeps(false);
  };

  const toggleGroup = (groupKey: string) => {
    setCollapsedGroups((prev) => ({ ...prev, [groupKey]: !prev[groupKey] }));
  };

  const renderEntActions = (ent: GateEntitlementItem) => {
    if (ent.status === 'PENDING') {
      return (
        <div className="flex items-center gap-1.5 shrink-0">
          <button
            type="button"
            onClick={() => onReviewEntitlement(ent.id, true)}
            className="px-2.5 py-1 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white font-medium"
          >
            批准授权
          </button>
          <button
            type="button"
            onClick={() => onReviewEntitlement(ent.id, false)}
            className="px-2.5 py-1 rounded-lg border border-rose-500/40 text-rose-500 hover:bg-rose-500/10"
          >
            拒绝
          </button>
        </div>
      );
    }
    if (ent.status === 'ACTIVE') {
      if (confirmRevokeId === ent.id) {
        return (
          <div className="flex items-center gap-1 shrink-0">
            <button
              type="button"
              onClick={() => {
                setConfirmRevokeId(null);
                onForceUninstallEntitlement(ent, true);
              }}
              className="px-2.5 py-1 rounded-lg bg-rose-600 hover:bg-rose-500 text-white font-medium"
            >
              确认卸载
            </button>
            <button
              type="button"
              onClick={() => setConfirmRevokeId(null)}
              className="px-2 py-1 rounded-lg border border-[var(--border-subtle)] hover:bg-[var(--surface-hover)]"
            >
              取消
            </button>
          </div>
        );
      }
      return (
        <button
          type="button"
          onClick={() => setConfirmRevokeId(ent.id)}
          className="px-2.5 py-1 rounded-lg border border-rose-500/40 bg-rose-500/10 text-rose-500 hover:bg-rose-500/20 font-medium shrink-0"
          title="吊销授权并通知客户端彻底卸载此能力"
        >
          强制卸载
        </button>
      );
    }
    return null;
  };

  return (
    <div className="space-y-4 text-xs">
      {/* 顶部汇总统计卡 */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-2.5">
        <button
          type="button"
          onClick={() => {
            setStatusFilter('PENDING');
            setGate1Expanded(true);
          }}
          className="p-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--card-bg)] text-left hover:border-amber-500/40 transition-colors"
        >
          <div className="text-[11px] text-[var(--fg-secondary)]">待审市场准入</div>
          <div className="text-lg font-bold mt-0.5 text-amber-500">{pendingMarketCount}</div>
        </button>
        <button
          type="button"
          onClick={() => setStatusFilter('PENDING')}
          className="p-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--card-bg)] text-left hover:border-amber-500/40 transition-colors"
        >
          <div className="text-[11px] text-[var(--fg-secondary)]">待审能力授权</div>
          <div className="text-lg font-bold mt-0.5 text-amber-500">{pendingEntCount}</div>
        </button>
        <button
          type="button"
          onClick={() => setStatusFilter('ACTIVE')}
          className="p-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--card-bg)] text-left hover:border-emerald-500/40 transition-colors"
        >
          <div className="text-[11px] text-[var(--fg-secondary)]">已生效能力授权</div>
          <div className="text-lg font-bold mt-0.5 text-emerald-500">{activeEntCount}</div>
        </button>
        <button
          type="button"
          onClick={clearAllFilters}
          className="p-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--card-bg)] text-left hover:border-[var(--fg-secondary)]/50 transition-colors"
        >
          <div className="text-[11px] text-[var(--fg-secondary)]">已接入用户 / 节点</div>
          <div className="text-lg font-bold mt-0.5">{userOptions.length}</div>
        </button>
      </div>

      {/* 多维筛选工具栏 */}
      <div className="p-3.5 rounded-2xl border border-[var(--border-subtle)] bg-[var(--card-bg)] space-y-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative flex-1 min-w-[200px]">
            <Search className="w-3.5 h-3.5 text-[var(--fg-secondary)] absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
            <input
              type="text"
              value={searchText}
              onChange={(e) => setSearchText(e.target.value)}
              placeholder="搜索用户/节点名、单位、能力名称或说明..."
              className="w-full pl-8 pr-7 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)]"
            />
            {searchText && (
              <button
                type="button"
                onClick={() => setSearchText('')}
                className="absolute right-2.5 top-1/2 -translate-y-1/2 text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            )}
          </div>

          <select
            value={nodeFilter}
            onChange={(e) => setNodeFilter(e.target.value)}
            className="px-2.5 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)]"
          >
            <option value="all">全部用户/节点 ({userOptions.length})</option>
            {userOptions.map((u) => (
              <option key={u.nodeId} value={u.nodeId}>
                {u.label}
              </option>
            ))}
          </select>

          <select
            value={capFilter}
            onChange={(e) => setCapFilter(e.target.value)}
            className="px-2.5 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)] max-w-[220px]"
          >
            <option value="all">全部功能/能力 ({capOptions.length})</option>
            {capOptions.map((c) => (
              <option key={c.capId} value={c.capId}>
                {c.label}
              </option>
            ))}
          </select>

          <select
            value={capTypeFilter}
            onChange={(e) => setCapTypeFilter(e.target.value)}
            className="px-2.5 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)]"
          >
            <option value="all">全部类型</option>
            {capTypes.map((t) => (
              <option key={t} value={t}>
                {CAP_TYPE_LABELS[t] || t}
              </option>
            ))}
          </select>

          <select
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
            className="px-2.5 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)]"
          >
            <option value="all">全部状态</option>
            <option value="PENDING">仅看待审批</option>
            <option value="ACTIVE">仅看已生效</option>
            <option value="OTHER">已拒绝 / 吊销</option>
          </select>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 pt-1 border-t border-[var(--border-subtle)] text-[11px]">
          <div className="flex flex-wrap items-center gap-3">
            <label className="inline-flex items-center gap-1.5 text-[var(--fg-secondary)] cursor-pointer">
              <input
                type="checkbox"
                checked={hideBundledDeps}
                onChange={(e) => setHideBundledDeps(e.target.checked)}
              />
              <span>隐藏主能力连带依赖授权</span>
            </label>
            {hasFilters && (
              <button
                type="button"
                onClick={clearAllFilters}
                className="text-sky-500 hover:underline"
              >
                清空全部筛选
              </button>
            )}
          </div>

          <div className="inline-flex items-center rounded-lg border border-[var(--border-subtle)] p-0.5 bg-[var(--bg-primary)]">
            <button
              type="button"
              onClick={() => setViewMode('by_user')}
              className={`px-2 py-1 rounded-md inline-flex items-center gap-1 ${
                viewMode === 'by_user'
                  ? 'bg-[var(--fg-primary)] text-[var(--bg-primary)] font-medium'
                  : 'text-[var(--fg-secondary)]'
              }`}
            >
              <Users className="w-3 h-3" />
              <span>按用户分组</span>
            </button>
            <button
              type="button"
              onClick={() => setViewMode('by_cap')}
              className={`px-2 py-1 rounded-md inline-flex items-center gap-1 ${
                viewMode === 'by_cap'
                  ? 'bg-[var(--fg-primary)] text-[var(--bg-primary)] font-medium'
                  : 'text-[var(--fg-secondary)]'
              }`}
            >
              <Layers className="w-3 h-3" />
              <span>按功能分组</span>
            </button>
            <button
              type="button"
              onClick={() => setViewMode('flat')}
              className={`px-2 py-1 rounded-md inline-flex items-center gap-1 ${
                viewMode === 'flat'
                  ? 'bg-[var(--fg-primary)] text-[var(--bg-primary)] font-medium'
                  : 'text-[var(--fg-secondary)]'
              }`}
            >
              <List className="w-3 h-3" />
              <span>紧凑列表</span>
            </button>
          </div>
        </div>
      </div>

      {/* 第一道门：可收拢汇总栏 */}
      <div className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--card-bg)] overflow-hidden">
        <button
          type="button"
          onClick={() => setGate1Expanded(!showGate1List)}
          className="w-full px-4 py-2.5 flex items-center justify-between text-left hover:bg-[var(--surface-hover)]"
        >
          <div className="flex items-center gap-2">
            <span className="font-semibold">第一道门：市场准入审批</span>
            <span className="px-2 py-0.5 rounded-full border border-[var(--border-subtle)] text-[10px]">
              共 {filteredMarketReqs.length} 条 · 待审 {pendingMarketCount}
            </span>
          </div>
          {showGate1List ? (
            <ChevronUp className="w-4 h-4 text-[var(--fg-secondary)]" />
          ) : (
            <ChevronDown className="w-4 h-4 text-[var(--fg-secondary)]" />
          )}
        </button>

        {showGate1List && (
          <div className="px-4 pb-3 space-y-2 border-t border-[var(--border-subtle)] pt-2.5">
            {filteredMarketReqs.length === 0 ? (
              <div className="text-[var(--fg-secondary)] py-2">暂无匹配的市场准入记录</div>
            ) : (
              filteredMarketReqs.map((req) => {
                const n = nodeMap.get(req.node_id);
                return (
                  <div
                    key={req.request_id}
                    className="p-2.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)] flex flex-wrap items-center justify-between gap-2"
                  >
                    <div>
                      <div className="font-semibold flex flex-wrap items-center gap-2">
                        <span>{n ? n.node_name : req.node_id}</span>
                        {n?.org_name && (
                          <span className="text-[11px] font-normal text-[var(--fg-secondary)]">
                            {n.org_name}
                          </span>
                        )}
                        <span className="font-mono text-[10px] text-[var(--fg-secondary)]">
                          {req.node_id}
                        </span>
                        <span
                          className={`px-1.5 py-0.5 rounded border text-[10px] ${
                            STATUS_BADGE_MAP[req.status] || 'border-[var(--border-subtle)]'
                          }`}
                        >
                          {req.status}
                        </span>
                        <span className="text-[11px] text-[var(--fg-secondary)] font-normal">
                          自动体检：{req.auto_check_passed ? '全部通过' : '未通过'}
                        </span>
                      </div>
                      <div className="text-[11px] text-[var(--fg-secondary)] mt-0.5">
                        申请理由：{req.apply_reason || '无'} · 客户端 v{req.client_version}
                      </div>
                    </div>
                    {req.status === 'PENDING' && (
                      <div className="flex items-center gap-1.5">
                        <button
                          type="button"
                          onClick={() => onReviewMarket(req.request_id, true)}
                          className="px-2.5 py-1 rounded-lg bg-emerald-600 text-white flex items-center gap-1"
                        >
                          <CheckCircle2 className="w-3.5 h-3.5" />
                          <span>批准入场</span>
                        </button>
                        <button
                          type="button"
                          onClick={() => onReviewMarket(req.request_id, false)}
                          className="px-2.5 py-1 rounded-lg border border-rose-500/40 text-rose-500 flex items-center gap-1"
                        >
                          <XCircle className="w-3.5 h-3.5" />
                          <span>驳回</span>
                        </button>
                      </div>
                    )}
                  </div>
                );
              })
            )}
          </div>
        )}
      </div>

      {/* 第二道门：分组 / 列表视图 */}
      <div className="space-y-2.5">
        <div className="flex items-center justify-between">
          <h4 className="font-semibold text-[var(--fg-secondary)]">
            第二道门：能力调用授权（当前显示 {filteredEntitlements.length} / 共 {entitlements.length} 条）
          </h4>
        </div>

        {filteredEntitlements.length === 0 ? (
          <div className="p-6 rounded-2xl border border-[var(--border-subtle)] bg-[var(--card-bg)] text-center text-[var(--fg-secondary)]">
            暂无符合筛选条件的授权记录
          </div>
        ) : viewMode === 'by_user' ? (
          <div className="space-y-2.5">
            {groupedByUser.map((grp) => {
              const isCollapsed = Boolean(collapsedGroups[`u:${grp.key}`]);
              return (
                <div
                  key={grp.key}
                  className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--card-bg)] overflow-hidden"
                >
                  <button
                    type="button"
                    onClick={() => toggleGroup(`u:${grp.key}`)}
                    className="w-full px-4 py-2.5 flex flex-wrap items-center justify-between gap-2 text-left hover:bg-[var(--surface-hover)]"
                  >
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold text-sm">
                        {grp.node ? grp.node.node_name : grp.nodeId}
                      </span>
                      {grp.node?.org_name && (
                        <span className="text-[11px] text-[var(--fg-secondary)]">
                          · {grp.node.org_name}
                        </span>
                      )}
                      {grp.node?.bound_role && (
                        <span className="px-1.5 py-0.5 rounded border border-[var(--border-subtle)] font-mono text-[10px]">
                          {grp.node.bound_role}
                        </span>
                      )}
                      <span className="font-mono text-[10px] text-[var(--fg-secondary)]">
                        {grp.nodeId}
                      </span>
                    </div>
                    <div className="flex items-center gap-2 text-[11px]">
                      {grp.pendingCnt > 0 && (
                        <span className="px-2 py-0.5 rounded-full bg-amber-500/15 text-amber-500 font-medium">
                          待审 {grp.pendingCnt}
                        </span>
                      )}
                      <span className="px-2 py-0.5 rounded-full border border-[var(--border-subtle)] text-[var(--fg-secondary)]">
                        已授权 {grp.activeCnt} / 共 {grp.items.length}
                      </span>
                      {isCollapsed ? (
                        <ChevronDown className="w-4 h-4 text-[var(--fg-secondary)]" />
                      ) : (
                        <ChevronUp className="w-4 h-4 text-[var(--fg-secondary)]" />
                      )}
                    </div>
                  </button>

                  {!isCollapsed && (
                    <div className="divide-y divide-[var(--border-subtle)] border-t border-[var(--border-subtle)]">
                      {grp.items.map((ent) => (
                        <div
                          key={ent.id}
                          className="px-4 py-2.5 flex flex-wrap items-center justify-between gap-2 bg-[var(--bg-primary)]/40"
                        >
                          <div className="min-w-0 space-y-0.5">
                            <div className="flex flex-wrap items-center gap-2 font-medium">
                              <span>{ent.cap_name || ent.cap_id}</span>
                              <span className="px-1.5 py-0.5 rounded border border-[var(--border-subtle)] font-mono text-[10px]">
                                {CAP_TYPE_LABELS[ent.cap_type || ''] || ent.cap_type || 'cap'} · v
                                {ent.granted_version}
                              </span>
                              <span
                                className={`px-1.5 py-0.5 rounded border text-[10px] ${
                                  STATUS_BADGE_MAP[ent.status] || 'border-[var(--border-subtle)]'
                                }`}
                              >
                                {ent.status}
                              </span>
                            </div>
                            <div className="text-[11px] text-[var(--fg-secondary)] truncate">
                              说明：{ent.apply_reason || '无'}
                            </div>
                          </div>
                          {renderEntActions(ent)}
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        ) : viewMode === 'by_cap' ? (
          <div className="space-y-2.5">
            {groupedByCap.map((grp) => {
              const isCollapsed = Boolean(collapsedGroups[`c:${grp.key}`]);
              return (
                <div
                  key={grp.key}
                  className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--card-bg)] overflow-hidden"
                >
                  <button
                    type="button"
                    onClick={() => toggleGroup(`c:${grp.key}`)}
                    className="w-full px-4 py-2.5 flex flex-wrap items-center justify-between gap-2 text-left hover:bg-[var(--surface-hover)]"
                  >
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold text-sm">{grp.capName}</span>
                      <span className="px-1.5 py-0.5 rounded border border-[var(--border-subtle)] font-mono text-[10px]">
                        {CAP_TYPE_LABELS[grp.capType] || grp.capType} · {grp.capId}
                      </span>
                    </div>
                    <div className="flex items-center gap-2 text-[11px]">
                      {grp.pendingCnt > 0 && (
                        <span className="px-2 py-0.5 rounded-full bg-amber-500/15 text-amber-500 font-medium">
                          待审 {grp.pendingCnt}
                        </span>
                      )}
                      <span className="px-2 py-0.5 rounded-full border border-[var(--border-subtle)] text-[var(--fg-secondary)]">
                        已授权 {grp.activeCnt} 个用户
                      </span>
                      {isCollapsed ? (
                        <ChevronDown className="w-4 h-4 text-[var(--fg-secondary)]" />
                      ) : (
                        <ChevronUp className="w-4 h-4 text-[var(--fg-secondary)]" />
                      )}
                    </div>
                  </button>

                  {!isCollapsed && (
                    <div className="divide-y divide-[var(--border-subtle)] border-t border-[var(--border-subtle)]">
                      {grp.items.map((ent) => {
                        const n = nodeMap.get(ent.node_id);
                        return (
                          <div
                            key={ent.id}
                            className="px-4 py-2.5 flex flex-wrap items-center justify-between gap-2 bg-[var(--bg-primary)]/40"
                          >
                            <div className="min-w-0 space-y-0.5">
                              <div className="flex flex-wrap items-center gap-2 font-medium">
                                <span>{n ? n.node_name : ent.node_id}</span>
                                {n?.org_name && (
                                  <span className="text-[11px] font-normal text-[var(--fg-secondary)]">
                                    {n.org_name}
                                  </span>
                                )}
                                <span className="font-mono text-[10px] text-[var(--fg-secondary)]">
                                  {ent.node_id} · v{ent.granted_version}
                                </span>
                                <span
                                  className={`px-1.5 py-0.5 rounded border text-[10px] ${
                                    STATUS_BADGE_MAP[ent.status] || 'border-[var(--border-subtle)]'
                                  }`}
                                >
                                  {ent.status}
                                </span>
                              </div>
                              <div className="text-[11px] text-[var(--fg-secondary)] truncate">
                                说明：{ent.apply_reason || '无'}
                              </div>
                            </div>
                            {renderEntActions(ent)}
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        ) : (
          <div className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--card-bg)] divide-y divide-[var(--border-subtle)]">
            {filteredEntitlements.map((ent) => {
              const n = nodeMap.get(ent.node_id);
              return (
                <div
                  key={ent.id}
                  className="px-4 py-2.5 flex flex-wrap items-center justify-between gap-2"
                >
                  <div className="min-w-0 space-y-0.5">
                    <div className="flex flex-wrap items-center gap-2 font-medium">
                      <span>{ent.cap_name || ent.cap_id}</span>
                      <span className="px-1.5 py-0.5 rounded border border-[var(--border-subtle)] font-mono text-[10px]">
                        {CAP_TYPE_LABELS[ent.cap_type || ''] || ent.cap_type || 'cap'} · v
                        {ent.granted_version}
                      </span>
                      <span>→ {n ? n.node_name : ent.node_id}</span>
                      <span className="font-mono text-[10px] text-[var(--fg-secondary)]">
                        {ent.node_id}
                      </span>
                      <span
                        className={`px-1.5 py-0.5 rounded border text-[10px] ${
                          STATUS_BADGE_MAP[ent.status] || 'border-[var(--border-subtle)]'
                        }`}
                      >
                        {ent.status}
                      </span>
                    </div>
                    <div className="text-[11px] text-[var(--fg-secondary)] truncate">
                      说明：{ent.apply_reason || '无'}
                    </div>
                  </div>
                  {renderEntActions(ent)}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}

