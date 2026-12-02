'use client';

import React, { useCallback, useEffect, useState } from 'react';
import {
  Activity,
  ArrowUpCircle,
  CheckCircle2,
  Download,
  MessageSquareWarning,
  Package,
  Play,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  ThumbsDown,
  ThumbsUp,
  Upload,
} from 'lucide-react';
import { apiFetch } from '@/utils/apiClient';
import { PublishWizardInitialAsset } from './CapabilityPublishWizardModal';

interface CapabilityStats {
  download_count: number;
  invocation_count: number;
  success_count: number;
  error_count: number;
  positive_feedback_count: number;
  negative_feedback_count: number;
  active_grants: number;
  pending_grants?: number;
  open_feedbacks: number;
  last_used_at?: number | null;
}

interface PublishedCapVersion {
  version_id: string;
  version: string;
  status: string;
  test_passed: number;
  test_report_json?: string;
  artifact_size_bytes?: number;
  artifact_pruned?: number;
  change_log: string;
  created_at: number;
}

function parseVersionTestIssues(raw?: string): string[] {
  if (!raw) return [];
  try {
    const parsed = JSON.parse(raw) as { issues?: unknown };
    return Array.isArray(parsed?.issues)
      ? parsed.issues.map((item) => String(item)).filter(Boolean)
      : [];
  } catch {
    return [];
  }
}

interface PublishedCapItem {
  cap_id: string;
  cap_type: string;
  name: string;
  domain: string;
  description: string;
  published_version: string;
  latest_draft_version: string;
  status: string;
  versions: PublishedCapVersion[];
  stats?: CapabilityStats;
}

interface NodeDeploymentRow {
  node_id: string;
  node_name?: string;
  org_name?: string;
  status: string;
  granted_version: string;
  installed_version?: string;
  pin_version: number;
  last_installed_at?: number | null;
}

interface CapAuditLogRow {
  log_id: string;
  node_id: string;
  node_name?: string;
  org_name?: string;
  level: string;
  event_type: string;
  cap_version: string;
  summary_json: string;
  ingested_at: number;
}

interface CapFeedbackRow {
  feedback_id: string;
  cap_id: string;
  cap_version: string;
  node_id: string;
  node_name?: string;
  org_name?: string;
  source_type: string;
  rating: number;
  category: string;
  comment: string;
  context_digest: string;
  triage_status: string;
  adopted_version: string;
  created_at: number;
}

interface CapabilityInsightsData {
  capability: PublishedCapItem;
  totals: CapabilityStats;
  version_metrics: Array<Record<string, unknown>>;
  node_deployments: NodeDeploymentRow[];
  audit_logs: CapAuditLogRow[];
  feedbacks: CapFeedbackRow[];
}

interface MyPublishedCapabilitiesPanelProps {
  onOpenWizard: (initial?: PublishWizardInitialAsset) => void;
  onPermissionDetected?: (autoPublish: boolean) => void;
  refreshSignal?: number;
}

type InsightTab = 'versions' | 'logs' | 'feedbacks';

export function MyPublishedCapabilitiesPanel({
  onOpenWizard,
  onPermissionDetected,
  refreshSignal = 0,
}: MyPublishedCapabilitiesPanelProps) {
  const [items, setItems] = useState<PublishedCapItem[]>([]);
  const [autoPublishAllowed, setAutoPublishAllowed] = useState(false);
  const [permissionError, setPermissionError] = useState('');
  const [errorTitle, setErrorTitle] = useState('开发发布权限受限');
  const [loading, setLoading] = useState(false);

  const [selectedCapId, setSelectedCapId] = useState<string>('');
  const [insights, setInsights] = useState<CapabilityInsightsData | null>(null);
  const [loadingInsights, setLoadingInsights] = useState(false);
  const [insightTab, setInsightTab] = useState<InsightTab>('versions');
  const [logEventFilter, setLogEventFilter] = useState<string>('ALL');
  const [actionBanner, setActionBanner] = useState('');
  const [confirmWithdrawKey, setConfirmWithdrawKey] = useState<string | null>(null);
  const [withdrawingKey, setWithdrawingKey] = useState<string | null>(null);
  const [retestingKey, setRetestingKey] = useState<string | null>(null);

  const loadList = useCallback(async () => {
    setLoading(true);
    setPermissionError('');
    try {
      const res = await apiFetch('/api/v1/edge/publisher/capabilities');
      const json = await res.json().catch(() => ({}));
      if (!res.ok) {
        if (res.status === 403) {
          setErrorTitle('开发发布权限受限');
          setPermissionError('当前节点尚未获主控授予「开发上架权限 (can_publish_market)」，请联系主控管理员在节点管理开启。');
        } else if (res.status === 404) {
          setErrorTitle('主控端暂未升级至 v1.8.9');
          setPermissionError(
            String(
              json?.detail ||
                '远程主控端尚未包含开发发布观测接口 (404)，请先在 Linux 主控服务端网页升级至 v1.8.9 并重启。'
            )
          );
        } else {
          setErrorTitle('无法获取主控发布状态');
          const rawDetail = String(json?.detail || '获取已发布能力列表失败');
          setPermissionError(
            rawDetail.toLowerCase().includes('<html')
              ? `远程主控端返回异常网页响应 (HTTP ${res.status})，请确认主控服务状态与版本。`
              : rawDetail
          );
        }
        setItems([]);
        setInsights(null);
        return;
      }
      const data = json.data || {};
      const list: PublishedCapItem[] = data.items || [];
      const canAuto = Boolean(data.auto_publish_market);
      setAutoPublishAllowed(canAuto);
      onPermissionDetected?.(canAuto);
      setItems(list);
      if (list.length === 0) {
        setSelectedCapId('');
        setInsights(null);
      } else if (!selectedCapId || !list.some((it) => it.cap_id === selectedCapId)) {
        setSelectedCapId(list[0].cap_id);
      }
    } finally {
      setLoading(false);
    }
  }, [onPermissionDetected, selectedCapId]);

  const loadInsights = useCallback(async (capId: string) => {
    if (!capId) return;
    setLoadingInsights(true);
    try {
      const res = await apiFetch(`/api/v1/edge/publisher/capabilities/${capId}/insights`);
      const json = await res.json().catch(() => ({}));
      if (res.ok && json.success) {
        setInsights(json.data);
      }
    } finally {
      setLoadingInsights(false);
    }
  }, []);

  useEffect(() => {
    loadList();
  }, [loadList, refreshSignal]);

  useEffect(() => {
    if (selectedCapId) {
      loadInsights(selectedCapId);
    }
  }, [selectedCapId, loadInsights, refreshSignal]);

  const handleUpgradeFromFeedback = (cap: PublishedCapItem, fb?: CapFeedbackRow) => {
    const baseVer = cap.published_version || cap.latest_draft_version || '1.0.0';
    const parts = baseVer.replace(/^v/i, '').split('.').map((x) => parseInt(x, 10));
    const nextVer =
      parts.length === 3 && parts.every((n) => !Number.isNaN(n))
        ? `${parts[0]}.${parts[1]}.${parts[2] + 1}`
        : `${baseVer}.1`;
    onOpenWizard({
      cap_type: cap.cap_type as PublishWizardInitialAsset['cap_type'],
      cap_id: cap.cap_id,
      name: cap.name,
      domain: cap.domain,
      description: cap.description,
      version: nextVer,
      source_feedback_ids: fb ? [fb.feedback_id] : [],
    });
  };

  const handleWithdrawVersion = async (cap: PublishedCapItem, version: string) => {
    const key = `${cap.cap_id}:::${version}`;
    setWithdrawingKey(key);
    setActionBanner('');
    try {
      const res = await apiFetch(
        `/api/v1/edge/publisher/capabilities/${cap.cap_id}/versions/${encodeURIComponent(version)}`,
        { method: 'DELETE' }
      );
      const json = await res.json().catch(() => ({}));
      if (!res.ok) {
        setActionBanner(String(json?.detail || `撤回版本 v${version} 失败`));
        return;
      }
      setConfirmWithdrawKey(null);
      setActionBanner(
        `已撤回「${cap.name}」待审核/测试版本 v${version} 并清理主控草稿包，您现在可以直接重新打包上传`
      );
      await loadList();
      if (!json?.data?.capability_removed && selectedCapId === cap.cap_id) {
        await loadInsights(cap.cap_id);
      }
    } finally {
      setWithdrawingKey(null);
    }
  };

  const handleRetestVersion = async (cap: PublishedCapItem, version: string) => {
    const key = `${cap.cap_id}:::${version}`;
    setRetestingKey(key);
    setActionBanner('');
    try {
      const res = await apiFetch(
        `/api/v1/edge/publisher/capabilities/${cap.cap_id}/versions/${encodeURIComponent(version)}/test`,
        { method: 'POST' }
      );
      const json = await res.json().catch(() => ({}));
      if (!res.ok) {
        setActionBanner(String(json?.detail || `版本 v${version} 触发 Test Gate 失败`));
        return;
      }
      const passed = Boolean(json?.data?.passed);
      const issues: string[] = Array.isArray(json?.data?.report?.issues)
        ? json.data.report.issues.map((x: unknown) => String(x)).filter(Boolean)
        : [];
      setActionBanner(
        passed
          ? `版本 v${version} Test Gate 校验通过`
          : `版本 v${version} 测试未通过${issues.length > 0 ? `：${issues.join('；')}` : ''}`
      );
      await loadList();
      if (selectedCapId === cap.cap_id) {
        await loadInsights(cap.cap_id);
      }
    } finally {
      setRetestingKey(null);
    }
  };

  const handleReuploadVersion = (cap: PublishedCapItem, version: string) => {
    onOpenWizard({
      cap_type: cap.cap_type as PublishWizardInitialAsset['cap_type'],
      cap_id: cap.cap_id,
      name: cap.name,
      domain: cap.domain,
      description: cap.description,
      version,
    });
  };

  if (permissionError) {
    return (
      <div className="p-6 rounded-2xl border border-amber-500/40 bg-amber-500/10 text-xs space-y-3">
        <div className="flex items-center justify-between gap-2">
          <div className="font-semibold text-amber-600 dark:text-amber-400">{errorTitle}</div>
          <button
            type="button"
            onClick={loadList}
            disabled={loading}
            className="px-2.5 py-1 rounded-lg border border-amber-500/40 hover:bg-amber-500/15 text-amber-600 dark:text-amber-400 flex items-center gap-1"
          >
            <RefreshCw className={`w-3 h-3 ${loading ? 'animate-spin' : ''}`} />
            <span>重新检测</span>
          </button>
        </div>
        <p className="text-[var(--fg-secondary)]">{permissionError}</p>
      </div>
    );
  }

  const filteredLogs = (insights?.audit_logs || []).filter(
    (l) => logEventFilter === 'ALL' || l.event_type === logEventFilter
  );

  return (
    <div className="space-y-4 text-xs">
      {/* 顶部权限与操作栏 */}
      <div className="p-3.5 rounded-2xl border border-[var(--border-subtle)] bg-[var(--card-bg)] flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-emerald-500/30 bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 font-medium">
            <ShieldCheck className="w-3.5 h-3.5" />
            <span>开发上架权限已激活</span>
          </span>
          <span className="px-2.5 py-1 rounded-lg border border-[var(--border-subtle)] text-[var(--fg-secondary)]">
            {autoPublishAllowed ? '直通上架白名单（过检可直发）' : '双人复核模式（传草稿待主控审批）'}
          </span>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => {
              loadList();
              if (selectedCapId) loadInsights(selectedCapId);
            }}
            className="px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] hover:bg-[var(--surface-hover)] flex items-center gap-1"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
            <span>刷新观测</span>
          </button>
          <button
            type="button"
            onClick={() => onOpenWizard()}
            className="px-3.5 py-1.5 rounded-xl bg-emerald-600 hover:bg-emerald-500 text-white font-semibold flex items-center gap-1.5"
          >
            <Upload className="w-3.5 h-3.5" />
            <span>推送本地能力上架</span>
          </button>
        </div>
      </div>

      {actionBanner && (
        <div className="p-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--card-bg)] flex items-center justify-between gap-2 text-xs">
          <span>{actionBanner}</span>
          <button
            type="button"
            onClick={() => setActionBanner('')}
            className="text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
          >
            关闭
          </button>
        </div>
      )}

      {/* 主区域：左列表 + 右洞察 */}
      {items.length === 0 ? (
        <div className="p-8 rounded-2xl border border-dashed border-[var(--border-subtle)] bg-[var(--card-bg)] text-center space-y-2">
          <Package className="w-7 h-7 mx-auto text-[var(--fg-secondary)]" />
          <div className="font-semibold">尚未从本开发端向主控市场推送过能力</div>
          <p className="text-[var(--fg-secondary)]">
            点击上方「推送本地能力上架」，即可将本地调试好的专家、技能包、知识库、Schema 或 MCP 一键推送到主控市场。
          </p>
        </div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
          {/* 左侧：己方能力列表 */}
          <div className="lg:col-span-5 space-y-2.5">
            {items.map((cap) => {
              const isSelected = selectedCapId === cap.cap_id;
              const st = cap.stats;
              return (
                <button
                  key={cap.cap_id}
                  type="button"
                  onClick={() => setSelectedCapId(cap.cap_id)}
                  className={`w-full text-left p-3.5 rounded-xl border transition-all space-y-2 ${
                    isSelected
                      ? 'border-emerald-500 bg-emerald-500/10'
                      : 'border-[var(--border-subtle)] bg-[var(--card-bg)] hover:border-[var(--fg-secondary)]'
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="font-semibold truncate">{cap.name}</div>
                    <span className="px-1.5 py-0.5 rounded border border-[var(--border-subtle)] font-mono text-[10px]">
                      {cap.status}
                    </span>
                  </div>
                  <div className="text-[11px] text-[var(--fg-secondary)] flex items-center justify-between">
                    <span className="font-mono">
                      {cap.cap_type} · {cap.domain}
                    </span>
                    <span className="font-mono">
                      线上：{cap.published_version ? `v${cap.published_version}` : '未发布'}
                    </span>
                  </div>
                  {st && (
                    <div className="grid grid-cols-4 gap-1.5 pt-1.5 border-t border-[var(--border-subtle)] text-[10px] text-[var(--fg-secondary)]">
                      <div>授权 {st.active_grants}</div>
                      <div>下载 {st.download_count}</div>
                      <div>调用 {st.invocation_count}</div>
                      <div className={st.open_feedbacks > 0 ? 'text-amber-500 font-medium' : ''}>
                        反馈 {st.open_feedbacks}
                      </div>
                    </div>
                  )}
                </button>
              );
            })}
          </div>

          {/* 右侧：详细观测面板 */}
          <div className="lg:col-span-7 rounded-2xl border border-[var(--border-subtle)] bg-[var(--card-bg)] p-4 space-y-4">
            {loadingInsights || !insights ? (
              <div className="py-12 text-center text-[var(--fg-secondary)]">正在加载主控端统计与日志...</div>
            ) : (
              <>
                <div className="flex flex-wrap items-start justify-between gap-2 pb-3 border-b border-[var(--border-subtle)]">
                  <div>
                    <div className="text-sm font-semibold flex items-center gap-2">
                      <span>{insights.capability.name}</span>
                      <span className="px-1.5 py-0.5 rounded border border-[var(--border-subtle)] font-mono text-[10px]">
                        {insights.capability.cap_id}
                      </span>
                    </div>
                    <p className="text-[11px] text-[var(--fg-secondary)] mt-0.5">
                      {insights.capability.description || '无描述'}
                    </p>
                  </div>
                  <button
                    type="button"
                    onClick={() => handleUpgradeFromFeedback(insights.capability)}
                    className="px-3 py-1.5 rounded-xl bg-[var(--fg-primary)] text-[var(--bg-primary)] font-semibold flex items-center gap-1"
                  >
                    <ArrowUpCircle className="w-3.5 h-3.5" />
                    <span>发布迭代新版</span>
                  </button>
                </div>

                {/* 核心汇总指标卡 */}
                <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
                  <div className="p-2.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)]">
                    <div className="text-[10px] text-[var(--fg-secondary)] flex items-center gap-1">
                      <Download className="w-3 h-3" />
                      <span>总下载安装次数</span>
                    </div>
                    <div className="text-base font-semibold mt-0.5">{insights.totals.download_count}</div>
                  </div>
                  <div className="p-2.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)]">
                    <div className="text-[10px] text-[var(--fg-secondary)] flex items-center gap-1">
                      <Activity className="w-3 h-3" />
                      <span>累计调用次数</span>
                    </div>
                    <div className="text-base font-semibold mt-0.5">{insights.totals.invocation_count}</div>
                  </div>
                  <div className="p-2.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)]">
                    <div className="text-[10px] text-[var(--fg-secondary)] flex items-center gap-1">
                      <CheckCircle2 className="w-3 h-3" />
                      <span>调用成功率</span>
                    </div>
                    <div className="text-base font-semibold mt-0.5">
                      {insights.totals.invocation_count > 0
                        ? `${Math.round((insights.totals.success_count / insights.totals.invocation_count) * 100)}%`
                        : '-'}
                    </div>
                  </div>
                  <div className="p-2.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)]">
                    <div className="text-[10px] text-[var(--fg-secondary)] flex items-center gap-1">
                      <ThumbsUp className="w-3 h-3" />
                      <span>赞 / 踩反馈</span>
                    </div>
                    <div className="text-base font-semibold mt-0.5">
                      {insights.totals.positive_feedback_count} / {insights.totals.negative_feedback_count}
                    </div>
                  </div>
                </div>

                {/* 观测子页签 */}
                <div className="flex items-center gap-1.5 border-b border-[var(--border-subtle)] pb-2">
                  {[
                    { id: 'versions', label: `版本与节点分布 (${insights.node_deployments.length})` },
                    { id: 'logs', label: `客户端操作日志 (${insights.audit_logs.length})` },
                    { id: 'feedbacks', label: `智能体/用户反馈 (${insights.feedbacks.length})` },
                  ].map((t) => (
                    <button
                      key={t.id}
                      type="button"
                      onClick={() => setInsightTab(t.id as InsightTab)}
                      className={`px-3 py-1 rounded-lg font-medium ${
                        insightTab === t.id
                          ? 'bg-[var(--fg-primary)] text-[var(--bg-primary)]'
                          : 'text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]'
                      }`}
                    >
                      {t.label}
                    </button>
                  ))}
                </div>

                {/* Tab 1: 版本与下游节点安装分布 */}
                {insightTab === 'versions' && (
                  <div className="space-y-3">
                    <div className="space-y-1.5">
                      <div className="font-semibold text-[11px] text-[var(--fg-secondary)]">多版本记录</div>
                      {(insights.capability.versions || []).map((v) => {
                        const issues = parseVersionTestIssues(v.test_report_json);
                        const verKey = `${insights.capability.cap_id}:::${v.version}`;
                        const isPublished =
                          v.status === 'PUBLISHED' ||
                          v.version === insights.capability.published_version;
                        return (
                          <div
                            key={v.version_id}
                            className="p-2.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)] space-y-1.5 text-[11px]"
                          >
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <div className="font-mono flex flex-wrap items-center gap-2">
                                <span>v{v.version}</span>
                                <span className="px-1.5 py-0.5 rounded border border-[var(--border-subtle)]">
                                  {v.status}
                                </span>
                                <span
                                  className={
                                    v.test_passed
                                      ? 'text-emerald-500'
                                      : issues.length > 0
                                        ? 'text-rose-500'
                                        : ''
                                  }
                                >
                                  {v.test_passed
                                    ? '✓ Test Passed'
                                    : issues.length > 0
                                      ? '✗ Test Failed'
                                      : '待测试/审核'}
                                </span>
                                {v.artifact_pruned === 1 && (
                                  <span className="text-[10px] text-[var(--fg-secondary)]">(旧大包已按配额清理)</span>
                                )}
                              </div>
                              <div className="flex flex-wrap items-center gap-1.5">
                                <span className="text-[var(--fg-secondary)] mr-1">{v.change_log || '无变更备注'}</span>
                                {!isPublished && (
                                  <>
                                    <button
                                      type="button"
                                      disabled={retestingKey === verKey}
                                      onClick={() => handleRetestVersion(insights.capability, v.version)}
                                      className="px-2 py-0.5 rounded border border-[var(--border-subtle)] hover:bg-[var(--surface-hover)] flex items-center gap-1 disabled:opacity-50"
                                    >
                                      <Play className="w-3 h-3" />
                                      <span>{retestingKey === verKey ? '测试中...' : '重测'}</span>
                                    </button>
                                    <button
                                      type="button"
                                      onClick={() => handleReuploadVersion(insights.capability, v.version)}
                                      title="使用当前版本号重新打包并覆盖上传此待审草稿"
                                      className="px-2 py-0.5 rounded border border-emerald-500/40 text-emerald-500 hover:bg-emerald-500/10 flex items-center gap-1"
                                    >
                                      <Upload className="w-3 h-3" />
                                      <span>重传</span>
                                    </button>
                                    {confirmWithdrawKey === verKey ? (
                                      <span className="inline-flex items-center gap-1">
                                        <button
                                          type="button"
                                          disabled={withdrawingKey === verKey}
                                          onClick={() => handleWithdrawVersion(insights.capability, v.version)}
                                          className="px-2 py-0.5 rounded bg-rose-600 hover:bg-rose-500 text-white font-medium disabled:opacity-50"
                                        >
                                          {withdrawingKey === verKey ? '撤回中...' : '确认撤回'}
                                        </button>
                                        <button
                                          type="button"
                                          onClick={() => setConfirmWithdrawKey(null)}
                                          className="px-1.5 py-0.5 rounded border border-[var(--border-subtle)] hover:bg-[var(--surface-hover)]"
                                        >
                                          取消
                                        </button>
                                      </span>
                                    ) : (
                                      <button
                                        type="button"
                                        onClick={() => setConfirmWithdrawKey(verKey)}
                                        title="主动撤回等待审核/测试的版本，撤回后可直接重新上传"
                                        className="px-2 py-0.5 rounded border border-rose-500/40 text-rose-500 hover:bg-rose-500/10 flex items-center gap-1"
                                      >
                                        <RotateCcw className="w-3 h-3" />
                                        <span>撤回</span>
                                      </button>
                                    )}
                                  </>
                                )}
                              </div>
                            </div>
                            {!v.test_passed && issues.length > 0 && (
                              <div className="px-2.5 py-1 rounded-lg border border-rose-500/30 bg-rose-500/10 text-[10px] text-rose-500 font-mono break-all">
                                未通过原因：{issues.join('；')}
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>

                    <div className="space-y-1.5">
                      <div className="font-semibold text-[11px] text-[var(--fg-secondary)]">下游节点授权与版本安装现状</div>
                      {insights.node_deployments.length === 0 ? (
                        <div className="p-3 rounded-xl border border-[var(--border-subtle)] text-[var(--fg-secondary)]">
                          暂无其他客户端订阅此能力
                        </div>
                      ) : (
                        insights.node_deployments.map((d) => (
                          <div
                            key={d.node_id}
                            className="p-2.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)] flex flex-wrap items-center justify-between gap-2 text-[11px]"
                          >
                            <div>
                              <span className="font-semibold">{d.node_name || d.node_id}</span>
                              {d.org_name && (
                                <span className="ml-1.5 text-[var(--fg-secondary)]">({d.org_name})</span>
                              )}
                            </div>
                            <div className="font-mono flex items-center gap-2">
                              <span>授权：{d.status}</span>
                              <span>目标：v{d.granted_version}</span>
                              <span
                                className={
                                  d.installed_version === d.granted_version
                                    ? 'text-emerald-500'
                                    : 'text-amber-500'
                                }
                              >
                                已装：{d.installed_version ? `v${d.installed_version}` : '待心跳拉取'}
                              </span>
                            </div>
                          </div>
                        ))
                      )}
                    </div>
                  </div>
                )}

                {/* Tab 2: 跨客户端操作日志 */}
                {insightTab === 'logs' && (
                  <div className="space-y-2">
                    <div className="flex flex-wrap items-center gap-1.5">
                      {['ALL', 'CAP_DOWNLOADED', 'CAP_INSTALLED', 'CAP_UPGRADED', 'CAP_INVOKED', 'CAP_EXEC_ERROR'].map(
                        (ev) => (
                          <button
                            key={ev}
                            type="button"
                            onClick={() => setLogEventFilter(ev)}
                            className={`px-2 py-0.5 rounded border text-[10px] font-mono ${
                              logEventFilter === ev
                                ? 'bg-[var(--fg-primary)] text-[var(--bg-primary)] border-transparent'
                                : 'border-[var(--border-subtle)] text-[var(--fg-secondary)]'
                            }`}
                          >
                            {ev}
                          </button>
                        )
                      )}
                    </div>

                    {filteredLogs.length === 0 ? (
                      <div className="py-8 text-center text-[var(--fg-secondary)]">暂无匹配操作日志</div>
                    ) : (
                      <div className="max-h-72 overflow-y-auto space-y-1.5">
                        {filteredLogs.map((log) => (
                          <div
                            key={log.log_id}
                            className="p-2.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)] space-y-1 text-[11px]"
                          >
                            <div className="flex items-center justify-between gap-2">
                              <div className="font-semibold flex items-center gap-1.5">
                                <span className="font-mono px-1.5 py-0.5 rounded border border-[var(--border-subtle)] text-[10px]">
                                  {log.event_type}
                                </span>
                                <span>{log.node_name || log.node_id}</span>
                                {log.cap_version && (
                                  <span className="font-mono text-[var(--fg-secondary)]">v{log.cap_version}</span>
                                )}
                              </div>
                              <span className="font-mono text-[10px] text-[var(--fg-secondary)]">
                                {new Date(log.ingested_at * 1000).toLocaleString()}
                              </span>
                            </div>
                            <div className="font-mono text-[10px] text-[var(--fg-secondary)] break-all">
                              {log.summary_json}
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}

                {/* Tab 3: 智能体反馈与人工吐槽 */}
                {insightTab === 'feedbacks' && (
                  <div className="space-y-2 max-h-80 overflow-y-auto">
                    {insights.feedbacks.length === 0 ? (
                      <div className="py-8 text-center text-[var(--fg-secondary)]">
                        暂未收到其他客户端的评分或智能体自动反馈
                      </div>
                    ) : (
                      insights.feedbacks.map((fb) => (
                        <div
                          key={fb.feedback_id}
                          className="p-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)] space-y-1.5 text-[11px]"
                        >
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <div className="flex items-center gap-1.5 font-semibold">
                              {fb.rating > 0 ? (
                                <ThumbsUp className="w-3.5 h-3.5 text-emerald-500" />
                              ) : fb.rating < 0 ? (
                                <ThumbsDown className="w-3.5 h-3.5 text-rose-500" />
                              ) : (
                                <MessageSquareWarning className="w-3.5 h-3.5 text-amber-500" />
                              )}
                              <span>{fb.node_name || fb.node_id}</span>
                              <span className="px-1.5 py-0.5 rounded border border-[var(--border-subtle)] font-mono text-[10px]">
                                {fb.source_type} · {fb.category}
                              </span>
                              <span className="font-mono text-[var(--fg-secondary)]">v{fb.cap_version}</span>
                            </div>
                            {fb.triage_status === 'ADOPTED' ? (
                              <span className="px-2 py-0.5 rounded bg-emerald-500/15 text-emerald-600 dark:text-emerald-400 text-[10px]">
                                已在 v{fb.adopted_version} 采纳修复
                              </span>
                            ) : (
                              <button
                                type="button"
                                onClick={() => handleUpgradeFromFeedback(insights.capability, fb)}
                                className="px-2.5 py-0.5 rounded-lg bg-[var(--fg-primary)] text-[var(--bg-primary)] text-[10px] font-medium"
                              >
                                基于此反馈升级新版
                              </button>
                            )}
                          </div>
                          {fb.comment && <p className="text-[var(--fg-primary)]">{fb.comment}</p>}
                          {fb.context_digest && (
                            <div className="font-mono text-[10px] text-[var(--fg-secondary)] bg-[var(--card-bg)] px-2 py-1 rounded border border-[var(--border-subtle)]">
                              触发语境：{fb.context_digest}
                            </div>
                          )}
                        </div>
                      ))
                    )}
                  </div>
                )}
              </>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

