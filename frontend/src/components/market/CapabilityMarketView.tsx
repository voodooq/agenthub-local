'use client';

import React, { useState, useEffect, useCallback, useMemo } from 'react';
import {
  ShieldCheck,
  Lock,
  Clock,
  RefreshCw,
  KeyRound,
  Send,
  CheckCircle2,
  Upload,
  ThumbsUp,
  ThumbsDown,
  Search,
  X,
  Info,
  RotateCcw,
  Download,
  Sparkles,
  AlertCircle,
  Loader2,
  Play,
  Terminal,
  ShieldAlert,
} from 'lucide-react';
import { apiFetch } from '@/utils/apiClient';
import { useAgentHubRole } from '@/utils/roleAccess';
import { EdgeActivationModal } from './EdgeActivationModal';
import { NodeGateAdminPanel } from '../master/NodeGateAdminPanel';
import {
  extractPlaceholders,
  renderCommandPreview,
  RunbookSpec,
} from '../master/runbook-utils';
import {
  CapabilityPublishWizardModal,
  PublishWizardInitialAsset,
} from './CapabilityPublishWizardModal';
import { MyPublishedCapabilitiesPanel } from './MyPublishedCapabilitiesPanel';

interface EdgeStatusData {
  connected: boolean;
  valid: boolean;
  lock_reason: string;
  node_id: string;
  policy_version: number;
  lease_remaining_seconds: number;
  lease_ttl_seconds?: number;
  identity_role: string;
  market_status: string;
  master_base_url: string;
  agenthub_role: string;
}

interface CatalogDependencyItem {
  cap_id?: string;
  cap_type?: string;
  version?: string;
}

interface BundleComponentItem {
  cap_id?: string;
  cap_type?: string;
  name?: string;
  has_secret?: boolean;
}

interface BundleSummaryInfo {
  total_dependencies?: number;
  has_ontology_secret?: boolean;
  counts?: Record<string, number>;
  components?: BundleComponentItem[];
}

interface UpdatableComponentItem {
  cap_id: string;
  name: string;
  cap_type: string;
  from_version: string;
  to_version: string;
}

interface InstallProgressState {
  cap_id: string;
  name?: string;
  status: 'idle' | 'syncing_policy' | 'downloading' | 'verifying' | 'installing' | 'completed' | 'failed';
  percent: number;
  stage?: string;
  current_item_index?: number;
  total_items?: number;
  current_cap_id?: string;
  current_cap_name?: string;
  downloaded_bytes?: number;
  total_bytes?: number;
  speed_bps?: number;
  error?: string;
}

interface CatalogItem {
  cap_id: string;
  cap_type: string;
  name: string;
  domain: string;
  description: string;
  summary?: string;
  full_description?: string;
  dependencies?: CatalogDependencyItem[];
  bundle_summary?: BundleSummaryInfo;
  catalog_visibility?: string;
  published_version: string;
  granted_version?: string;
  installed_version?: string;
  install_state?: 'NONE' | 'NOT_INSTALLED' | 'INSTALLED' | 'UPDATE_AVAILABLE';
  artifact_size_bytes?: number;
  change_log?: string;
  updatable_components?: UpdatableComponentItem[];
  entitlement_status: string;
}

interface EdgeRunbookEntry {
  cap_id: string;
  name: string;
  version: string;
  domain: string;
  sanitized_meta?: RunbookSpec;
}

function formatByteSize(bytes?: number): string {
  const b = Number(bytes || 0);
  if (b <= 0) return '';
  if (b < 1024) return `${b} B`;
  if (b < 1024 * 1024) return `${(b / 1024).toFixed(1)} KB`;
  if (b < 1024 * 1024 * 1024) return `${(b / (1024 * 1024)).toFixed(2)} MB`;
  return `${(b / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

function formatTransferSpeed(bps?: number): string {
  const s = Number(bps || 0);
  if (s <= 0) return '';
  if (s < 1024) return `${s} B/s`;
  if (s < 1024 * 1024) return `${(s / 1024).toFixed(1)} KB/s`;
  return `${(s / (1024 * 1024)).toFixed(2)} MB/s`;
}

const CAP_TYPE_LABELS: Record<string, string> = {
  all: '全部类型',
  expert: '数字专家',
  skill: '技能包',
  schema: '数据结构',
  kb: '知识库',
  wiki: 'Wiki',
  mcp: 'MCP',
  runbook: '运维剧本',
};

function cleanPlainCardSummary(item: CatalogItem): string {
  const preferred = (item.summary || '').trim();
  if (preferred) return preferred;
  const raw = (item.description || '').trim();
  if (!raw) return '已通过主控 Test Gate 合规校验，可用于工作区按需挂载。';
  const cleaned = raw
    .replace(/```[\s\S]*?```/g, ' ')
    .replace(/`([^`\n]{1,80})`/g, '$1')
    .replace(/[`*#>_]/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
  return cleaned.length > 160 ? `${cleaned.slice(0, 157)}...` : cleaned;
}

/**
 * 能力发布市场与零信任主控中枢视图（v1.8.9+ / v1.8.10 按角色垂直隔离）
 */
export function CapabilityMarketView() {
  const { loaded: roleLoaded, canMasterControl, canEdgeClient } = useAgentHubRole();
  const [viewMode, setViewMode] = useState<'edge' | 'publisher' | 'master'>('edge');
  const [edgeStatus, setEdgeStatus] = useState<EdgeStatusData | null>(null);
  const [catalog, setCatalog] = useState<CatalogItem[]>([]);
  const [applyReason, setApplyReason] = useState('');
  const [banner, setBanner] = useState('');
  const [showActivateModal, setShowActivateModal] = useState(false);
  const [showPublishWizard, setShowPublishWizard] = useState(false);
  const [wizardInitialAsset, setWizardInitialAsset] = useState<PublishWizardInitialAsset | null>(null);
  const [autoPublishAllowed, setAutoPublishAllowed] = useState(false);
  const [publisherRefreshSig, setPublisherRefreshSig] = useState(0);
  const [feedbackTargetCap, setFeedbackTargetCap] = useState<CatalogItem | null>(null);
  const [feedbackComment, setFeedbackComment] = useState('');
  const [feedbackRating, setFeedbackRating] = useState<1 | -1>(1);
  const [busy, setBusy] = useState(false);
  const [pendingInstallCount, setPendingInstallCount] = useState(0);
  const [updateAvailableCount, setUpdateAvailableCount] = useState(0);
  const [installProgressByCap, setInstallProgressByCap] = useState<Record<string, InstallProgressState>>({});

  // 市场搜索与多维筛选状态
  const [searchQuery, setSearchQuery] = useState('');
  const [typeFilter, setTypeFilter] = useState<string>('all');
  const [domainFilter, setDomainFilter] = useState<string>('all');
  const [authFilter, setAuthFilter] = useState<string>('all');
  const [detailTargetCap, setDetailTargetCap] = useState<CatalogItem | null>(null);
  const [edgeRunbooksByCap, setEdgeRunbooksByCap] = useState<Record<string, EdgeRunbookEntry>>({});
  const [execRunbookTarget, setExecRunbookTarget] = useState<CatalogItem | null>(null);
  const [execRunbookParams, setExecRunbookParams] = useState<Record<string, string>>({});
  const [execRunbookPendingOtp, setExecRunbookPendingOtp] = useState<{
    code: string;
    confirmCardText: string;
  } | null>(null);
  const [execRunbookMutationPreviewAck, setExecRunbookMutationPreviewAck] = useState(false);
  const [execRunbookResult, setExecRunbookResult] = useState<{
    success: boolean;
    blocked?: boolean;
    returncode?: number;
    stdout?: string;
    stderr?: string;
    error?: string;
    reason?: string;
  } | null>(null);
  const [execRunbookBusy, setExecRunbookBusy] = useState(false);

  const availableDomains = useMemo(() => {
    const set = new Set<string>();
    catalog.forEach((item) => {
      const d = (item.domain || 'general').trim();
      if (d) set.add(d);
    });
    return Array.from(set).sort();
  }, [catalog]);

  const typeCounts = useMemo(() => {
    const counts: Record<string, number> = { all: catalog.length };
    catalog.forEach((item) => {
      const t = item.cap_type || 'other';
      counts[t] = (counts[t] || 0) + 1;
    });
    return counts;
  }, [catalog]);

  const filteredCatalog = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return catalog.filter((item) => {
      if (typeFilter !== 'all' && item.cap_type !== typeFilter) return false;
      if (domainFilter !== 'all' && (item.domain || 'general') !== domainFilter) return false;
      if (authFilter === 'UPDATE_AVAILABLE') {
        if (item.install_state !== 'UPDATE_AVAILABLE') return false;
      } else if (authFilter !== 'all' && item.entitlement_status !== authFilter) {
        return false;
      }
      if (!q) return true;
      const haystack = [
        item.name,
        item.cap_id,
        item.domain,
        item.cap_type,
        item.summary || '',
        item.description || '',
        item.full_description || '',
      ]
        .join(' ')
        .toLowerCase();
      return haystack.includes(q);
    });
  }, [catalog, searchQuery, typeFilter, domainFilter, authFilter]);

  const hasActiveFilter =
    searchQuery.trim() !== '' ||
    typeFilter !== 'all' ||
    domainFilter !== 'all' ||
    authFilter !== 'all';

  useEffect(() => {
    if (!roleLoaded) return;
    if (canMasterControl && !canEdgeClient) {
      setViewMode('master');
    } else if (!canMasterControl && viewMode === 'master') {
      setViewMode('edge');
    }
  }, [roleLoaded, canMasterControl, canEdgeClient, viewMode]);

  const loadEdgeStatusAndCatalog = useCallback(async () => {
    if (!roleLoaded || !canEdgeClient) {
      return;
    }
    setBusy(true);
    try {
      const stRes = await apiFetch('/api/v1/edge/status');
      if (stRes.ok) {
        const stJson = await stRes.json();
        const st: EdgeStatusData = stJson.data;
        setEdgeStatus(st);
        if (st.connected && st.valid && st.market_status === 'APPROVED') {
          const [catRes, progRes, rbRes] = await Promise.all([
            apiFetch('/api/v1/edge/market/catalog'),
            apiFetch('/api/v1/edge/install-progress'),
            apiFetch('/api/v1/edge/runbooks'),
          ]);
          if (catRes.ok) {
            const catJson = await catRes.json();
            setCatalog(catJson.data || []);
            setPendingInstallCount(Number(catJson.pending_install_count || 0));
            setUpdateAvailableCount(Number(catJson.update_available_count || 0));
          }
          if (progRes.ok) {
            const progJson = await progRes.json();
            const snap = progJson?.data as InstallProgressState | undefined;
            if (snap?.cap_id && snap.status && snap.status !== 'idle' && snap.status !== 'completed') {
              setInstallProgressByCap((prev) => ({ ...prev, [snap.cap_id]: snap }));
            }
          }
          if (rbRes.ok) {
            const rbJson = await rbRes.json().catch(() => ({}));
            const rbMap: Record<string, EdgeRunbookEntry> = {};
            for (const entry of (rbJson?.data || []) as EdgeRunbookEntry[]) {
              if (entry?.cap_id) {
                rbMap[entry.cap_id] = entry;
              }
            }
            setEdgeRunbooksByCap(rbMap);
          }
        } else {
          setCatalog([]);
          setPendingInstallCount(0);
          setUpdateAvailableCount(0);
          setEdgeRunbooksByCap({});
        }
        window.dispatchEvent(new CustomEvent('agenthub:edge-status-changed'));
      }
    } finally {
      setBusy(false);
    }
  }, [roleLoaded, canEdgeClient]);

  useEffect(() => {
    loadEdgeStatusAndCatalog();
  }, [loadEdgeStatusAndCatalog]);

  const handleHeartbeatNow = async () => {
    setBusy(true);
    setBanner('');
    try {
      const res = await apiFetch('/api/v1/edge/heartbeat-now', { method: 'POST' });
      const json = await res.json().catch(() => ({}));
      if (res.ok) {
        if (json.action === 'RENEW_LEASE') {
          const nextTtlH = Math.round(Number(json?.data?.lease_ttl_seconds || 259200) / 3600);
          setBanner(`租约续签成功！已重置为满额 ${nextTtlH}h 有效期并重新加载安全凭据`);
        } else if (json.lease_cooldown_remaining_seconds) {
          setBanner(
            `当前策略已是最新，近期已续租（防高频冷却剩余 ${json.lease_cooldown_remaining_seconds} 秒）`
          );
        } else {
          setBanner(`策略同步完成（${json.action || 'NOOP'}）`);
        }
        await loadEdgeStatusAndCatalog();
      } else {
        setBanner(String(json?.detail || '心跳同步失败'));
      }
    } finally {
      setBusy(false);
    }
  };

  const handleOpenEdgeRunbook = async (item: CatalogItem) => {
    let rbEntry = edgeRunbooksByCap[item.cap_id];
    if (!rbEntry) {
      setBusy(true);
      try {
        await apiFetch('/api/v1/edge/heartbeat-now', { method: 'POST' });
        const rbRes = await apiFetch('/api/v1/edge/runbooks');
        if (rbRes.ok) {
          const rbJson = await rbRes.json().catch(() => ({}));
          const rbMap: Record<string, EdgeRunbookEntry> = {};
          for (const entry of (rbJson?.data || []) as EdgeRunbookEntry[]) {
            if (entry?.cap_id) rbMap[entry.cap_id] = entry;
          }
          setEdgeRunbooksByCap(rbMap);
          rbEntry = rbMap[item.cap_id];
        }
      } finally {
        setBusy(false);
      }
    }
    if (!rbEntry) {
      setBanner(`尚未同步到剧本 ${item.cap_id} 的授权策略，请稍后重试「同步策略 / 续租」。`);
      return;
    }
    const tpl = rbEntry.sanitized_meta?.ssh_ops_spec?.command_template || '';
    const phs = extractPlaceholders(tpl);
    const initParams: Record<string, string> = {};
    for (const ph of phs) {
      initParams[ph] = '';
    }
    setExecRunbookTarget(item);
    setExecRunbookParams(initParams);
    setExecRunbookPendingOtp(null);
    setExecRunbookMutationPreviewAck(false);
    setExecRunbookResult(null);
  };

  const handleExecuteEdgeRunbook = async () => {
    if (!execRunbookTarget) return;
    const rbSpec = edgeRunbooksByCap[execRunbookTarget.cap_id]?.sanitized_meta;
    if (rbSpec?.risk_level === 'mutation' && !execRunbookMutationPreviewAck) {
      setExecRunbookMutationPreviewAck(true);
      return;
    }
    setExecRunbookBusy(true);
    setExecRunbookResult(null);
    try {
      const res = await apiFetch(`/api/v1/edge/runbooks/${execRunbookTarget.cap_id}/execute`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ params: execRunbookParams }),
      });
      const json = await res.json().catch(() => ({}));
      if (!res.ok) {
        setExecRunbookResult({
          success: false,
          error: String(json?.detail || res.statusText),
        });
        return;
      }
      const data = json?.data || {};
      if (data.status === 'PENDING_CONFIRMATION') {
        setExecRunbookPendingOtp({
          code: String(data.confirm_code || ''),
          confirmCardText: String(data.confirm_card_text || ''),
        });
        return;
      }
      setExecRunbookMutationPreviewAck(false);
      setExecRunbookResult(data);
    } catch (err) {
      setExecRunbookResult({
        success: false,
        error: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setExecRunbookBusy(false);
    }
  };

  const handleConfirmEdgeRunbookOtp = async () => {
    if (!execRunbookTarget || !execRunbookPendingOtp) return;
    setExecRunbookBusy(true);
    try {
      const res = await apiFetch(`/api/v1/edge/runbooks/${execRunbookTarget.cap_id}/confirm`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ code: execRunbookPendingOtp.code }),
      });
      const json = await res.json().catch(() => ({}));
      if (!res.ok) {
        setExecRunbookResult({
          success: false,
          error: String(json?.detail || res.statusText),
        });
        return;
      }
      setExecRunbookPendingOtp(null);
      setExecRunbookMutationPreviewAck(false);
      setExecRunbookResult(json?.data || {});
    } catch (err) {
      setExecRunbookResult({
        success: false,
        error: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setExecRunbookBusy(false);
    }
  };

  const handleApplyMarket = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setBanner('');
    try {
      const res = await apiFetch('/api/v1/edge/market/access-request', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ reason: applyReason.trim() || '申请开启企业能力市场' }),
      });
      const json = await res.json().catch(() => ({}));
      if (res.ok) {
        const st = json.data?.status;
        setBanner(
          st === 'PENDING'
            ? '4 项安全体检全部通过，已提交主控管理员终审'
            : `自动体检未通过 (${st})，请核查客户端版本与设备环境`
        );
        await handleHeartbeatNow();
      } else {
        setBanner(String(json?.detail || '提交准入申请失败'));
      }
    } finally {
      setBusy(false);
    }
  };

  const handleSubscribeCap = async (capId: string) => {
    const res = await apiFetch('/api/v1/edge/market/apply', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ cap_id: capId, reason: '业务工作区申请使用' }),
    });
    if (res.ok) {
      setBanner(`已提交能力 ${capId} 授权申请，主控管理员审批通过后即可在下方点击下载部署`);
      loadEdgeStatusAndCatalog();
    }
  };

  const handleInstallOrUpdateCap = async (item: CatalogItem, forceReinstall = false) => {
    const capId = item.cap_id;
    setBanner('');
    setInstallProgressByCap((prev) => ({
      ...prev,
      [capId]: {
        cap_id: capId,
        name: item.name,
        status: 'syncing_policy',
        percent: 1,
        stage: '正在连接主控校验最新授权与包信息...',
      },
    }));

    try {
      const res = await apiFetch(`/api/v1/edge/capabilities/${encodeURIComponent(capId)}/install/stream`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ force_reinstall: forceReinstall }),
      });
      if (!res.ok || !res.body) {
        const errJson = await res.json().catch(() => ({}));
        throw new Error(String(errJson?.detail || `安装请求失败 (HTTP ${res.status})`));
      }

      const reader = res.body.getReader();
      const decoder = new TextDecoder('utf-8');
      let buffer = '';
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const parts = buffer.split('\n\n');
        buffer = parts.pop() || '';
        for (const chunk of parts) {
          const line = chunk
            .split('\n')
            .find((l) => l.startsWith('data:'));
          if (!line) continue;
          const rawJson = line.slice(5).trim();
          if (!rawJson) continue;
          let evt: Record<string, unknown> | null = null;
          try {
            evt = JSON.parse(rawJson);
          } catch {
            continue;
          }
          if (!evt) continue;
          if (evt.type === 'progress') {
            setInstallProgressByCap((prev) => ({
              ...prev,
              [capId]: {
                ...(prev[capId] || { cap_id: capId }),
                ...(evt as unknown as InstallProgressState),
              },
            }));
          } else if (evt.type === 'done') {
            setInstallProgressByCap((prev) => ({
              ...prev,
              [capId]: {
                cap_id: capId,
                name: item.name,
                status: 'completed',
                percent: 100,
                stage: String(evt.stage || '下载并部署完成'),
              },
            }));
            setBanner(`能力「${item.name}」已成功下载并部署到本地（v${item.granted_version || item.published_version}）`);
            await loadEdgeStatusAndCatalog();
          } else if (evt.type === 'error') {
            throw new Error(String(evt.detail || '下载或部署异常'));
          }
        }
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : '下载过程中出现网络异常';
      setInstallProgressByCap((prev) => ({
        ...prev,
        [capId]: {
          ...(prev[capId] || { cap_id: capId, percent: 0 }),
          cap_id: capId,
          name: item.name,
          status: 'failed',
          stage: '下载或部署失败',
          error: msg,
        },
      }));
      setBanner(`能力「${item.name}」下载失败：${msg}（支持点击断点续传重试）`);
    }
  };

  const handleSubmitCapFeedback = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!feedbackTargetCap) return;
    const res = await apiFetch('/api/v1/edge/capabilities/feedback', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        cap_id: feedbackTargetCap.cap_id,
        cap_version: feedbackTargetCap.published_version,
        source_type: 'user_rating',
        rating: feedbackRating,
        category: feedbackRating > 0 ? 'praise' : 'prompt_issue',
        comment: feedbackComment.trim() || (feedbackRating > 0 ? '使用效果良好' : '建议进一步补充优化'),
      }),
    });
    const json = await res.json().catch(() => ({}));
    if (res.ok) {
      setBanner(String(json.message || '反馈已提交主控市场'));
      setFeedbackTargetCap(null);
      setFeedbackComment('');
    } else {
      setBanner(String(json.detail || '提交反馈失败'));
    }
  };

  const effectiveViewMode: 'edge' | 'publisher' | 'master' =
    !roleLoaded
      ? 'edge'
      : canMasterControl && !canEdgeClient
        ? 'master'
        : !canMasterControl && viewMode === 'master'
          ? 'edge'
          : viewMode;

  const isMasterOnly = canMasterControl && !canEdgeClient;
  const headerTitle = isMasterOnly
    ? '零信任主控审批与发布台'
    : canMasterControl
      ? '能力发布市场与零信任主控中枢'
      : '能力发布市场与远程协作';
  const headerSubtitle = isMasterOnly
    ? '纯控制面签名许可 · 节点准入审批 · 全网能力分发治理'
    : canMasterControl
      ? '混合一体机模式 · 主控审批治理与边缘市场双域协同'
      : '端云零信任对接 · 本地能力上架推送与跨端遥测观测';

  const leaseHours = edgeStatus ? Math.floor((edgeStatus.lease_remaining_seconds || 0) / 3600) : 0;
  const leaseTtlHours = edgeStatus?.lease_ttl_seconds
    ? Math.max(1, Math.round(edgeStatus.lease_ttl_seconds / 3600))
    : 72;
  const isLeaseExpired = edgeStatus?.lock_reason === 'LEASE_EXPIRED_FAIL_CLOSED';

  return (
    <div className="flex-1 h-full overflow-y-auto bg-[var(--bg-primary)] text-[var(--fg-primary)] p-5 md:p-7">
      <div className="max-w-5xl mx-auto space-y-5">
        {/* 顶栏 */}
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-subtle)] pb-4">
          <div className="flex items-center gap-2.5">
            <ShieldCheck className="w-5 h-5" />
            <div>
              <h1 className="text-base font-semibold">{headerTitle}</h1>
              <p className="text-xs text-[var(--fg-secondary)]">{headerSubtitle}</p>
            </div>
          </div>

          {roleLoaded && (
            <div className="flex items-center gap-2">
              {canEdgeClient && edgeStatus?.connected && edgeStatus.valid && (
                <button
                  type="button"
                  onClick={() => {
                    setWizardInitialAsset(null);
                    setShowPublishWizard(true);
                  }}
                  className="px-3 py-1.5 rounded-xl bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-semibold flex items-center gap-1.5"
                >
                  <Upload className="w-3.5 h-3.5" />
                  <span>推送能力上架</span>
                </button>
              )}
              {canEdgeClient && (
                <div className="inline-flex rounded-xl border border-[var(--border-subtle)] p-0.5 bg-[var(--card-bg)] text-xs">
                  <button
                    type="button"
                    onClick={() => setViewMode('edge')}
                    className={`px-3 py-1 rounded-lg font-medium ${
                      effectiveViewMode === 'edge'
                        ? 'bg-[var(--fg-primary)] text-[var(--bg-primary)]'
                        : 'text-[var(--fg-secondary)]'
                    }`}
                  >
                    边缘能力市场
                  </button>
                  <button
                    type="button"
                    onClick={() => setViewMode('publisher')}
                    className={`px-3 py-1 rounded-lg font-medium ${
                      effectiveViewMode === 'publisher'
                        ? 'bg-[var(--fg-primary)] text-[var(--bg-primary)]'
                        : 'text-[var(--fg-secondary)]'
                    }`}
                  >
                    我的发布与观测
                  </button>
                  {canMasterControl && (
                    <button
                      type="button"
                      onClick={() => setViewMode('master')}
                      className={`px-3 py-1 rounded-lg font-medium ${
                        effectiveViewMode === 'master'
                          ? 'bg-[var(--fg-primary)] text-[var(--bg-primary)]'
                          : 'text-[var(--fg-secondary)]'
                      }`}
                    >
                      主控审批与发布台
                    </button>
                  )}
                </div>
              )}
            </div>
          )}
        </div>

        {banner && (
          <div className="px-3.5 py-2.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--card-bg)] text-xs">
            {banner}
          </div>
        )}

        {!roleLoaded ? (
          <div className="p-8 rounded-2xl border border-[var(--border-subtle)] bg-[var(--card-bg)] text-center text-xs text-[var(--fg-secondary)]">
            正在验证当前节点运行角色与权限边界...
          </div>
        ) : canMasterControl && effectiveViewMode === 'master' ? (
          <NodeGateAdminPanel />
        ) : canEdgeClient && effectiveViewMode === 'publisher' ? (
          !edgeStatus?.connected ? (
            <div className="p-8 rounded-2xl border border-[var(--border-subtle)] bg-[var(--card-bg)] text-center space-y-2 text-xs">
              <Lock className="w-7 h-7 mx-auto text-[var(--fg-secondary)]" />
              <div className="text-sm font-semibold">尚未连接远程主控端</div>
              <p className="text-[var(--fg-secondary)]">
                请先在「边缘能力市场」连接并激活主控节点，获授开发上架权限后即可推送本地能力并查看观测日志。
              </p>
            </div>
          ) : (
            <MyPublishedCapabilitiesPanel
              refreshSignal={publisherRefreshSig}
              onPermissionDetected={setAutoPublishAllowed}
              onOpenWizard={(initial) => {
                setWizardInitialAsset(initial || null);
                setShowPublishWizard(true);
              }}
            />
          )
        ) : (
          <div className="space-y-4">
            {/* 节点租约与连接状态卡 */}
            <div className="p-4 rounded-2xl border border-[var(--border-subtle)] bg-[var(--card-bg)] flex flex-wrap items-center justify-between gap-3 text-xs">
              <div className="space-y-1">
                <div className="font-semibold flex items-center gap-2">
                  <span>{edgeStatus?.connected ? `已绑定节点：${edgeStatus.node_id}` : '尚未连接主控端'}</span>
                  {edgeStatus?.connected && (
                    <span
                      className={`px-2 py-0.5 rounded-full border font-mono text-[10px] ${
                        isLeaseExpired
                          ? 'border-rose-500/40 bg-rose-500/10 text-rose-500'
                          : 'border-[var(--border-subtle)]'
                      }`}
                    >
                      {edgeStatus.valid
                        ? `租约有效 (${leaseHours}h / 配额 ${leaseTtlHours}h)`
                        : isLeaseExpired
                          ? '离线租约已过期'
                          : edgeStatus.lock_reason}
                    </span>
                  )}
                </div>
                <div className="text-[var(--fg-secondary)] flex items-center gap-3">
                  <span className="flex items-center gap-1">
                    <Clock className="w-3.5 h-3.5" />
                    <span>角色：{edgeStatus?.identity_role || 'guest'}</span>
                  </span>
                  <span>市场门禁：{edgeStatus?.market_status || 'LOCKED'}</span>
                  <span>策略版本：v{edgeStatus?.policy_version || 0}</span>
                </div>
              </div>

              <div className="flex items-center gap-2">
                {edgeStatus?.connected && (
                  <button
                    type="button"
                    onClick={handleHeartbeatNow}
                    disabled={busy}
                    className={`px-3 py-1.5 rounded-xl flex items-center gap-1.5 ${
                      isLeaseExpired
                        ? 'bg-amber-600 hover:bg-amber-500 text-white font-semibold'
                        : 'border border-[var(--border-subtle)] hover:bg-[var(--surface-hover)]'
                    }`}
                  >
                    <RefreshCw className={`w-3.5 h-3.5 ${busy ? 'animate-spin' : ''}`} />
                    <span>{isLeaseExpired ? '联网续租恢复' : '同步策略 / 续租'}</span>
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => setShowActivateModal(true)}
                  className="px-3 py-1.5 rounded-xl bg-[var(--fg-primary)] text-[var(--bg-primary)] font-semibold flex items-center gap-1.5"
                >
                  <KeyRound className="w-3.5 h-3.5" />
                  <span>{edgeStatus?.connected ? '重绑 / 切换主控' : '连接主控激活'}</span>
                </button>
              </div>
            </div>

            {/* 三态市场门禁视图 */}
            {!edgeStatus?.connected ? (
              <div className="p-8 rounded-2xl border border-[var(--border-subtle)] bg-[var(--card-bg)] text-center space-y-2">
                <Lock className="w-7 h-7 mx-auto text-[var(--fg-secondary)]" />
                <div className="text-sm font-semibold">当前处于单机自治模式</div>
                <p className="text-xs text-[var(--fg-secondary)]">
                  若需接入企业主控端获取受控知识库、数据结构图谱与只读查数权限，请点击右上角「连接主控激活」。
                </p>
              </div>
            ) : !edgeStatus.valid ? (
              <div className="p-6 rounded-2xl border border-rose-500/40 bg-rose-500/10 text-xs space-y-2.5">
                <div className="text-sm font-semibold text-rose-500">
                  {isLeaseExpired
                    ? '离线租约已到期，受管能力已暂停 (LEASE_EXPIRED_FAIL_CLOSED)'
                    : `边缘安全门禁已锁定：${edgeStatus.lock_reason}`}
                </div>
                <p className="text-[var(--fg-secondary)]">
                  {isLeaseExpired
                    ? '节点已安全锁定并清空内存凭据。无需删号或重绑，点击下方按钮即可联网向主控续签新租约并无缝恢复使用。'
                    : '受管能力已触发 Fail-Closed 保护并清空内存凭据。请同步策略续租或使用管理后台新签发的绑定码原地重绑（保留既有能力）。'}
                </p>
                {isLeaseExpired && (
                  <button
                    type="button"
                    disabled={busy}
                    onClick={handleHeartbeatNow}
                    className="px-3.5 py-1.5 rounded-xl bg-amber-600 hover:bg-amber-500 text-white font-semibold inline-flex items-center gap-1.5"
                  >
                    <RefreshCw className={`w-3.5 h-3.5 ${busy ? 'animate-spin' : ''}`} />
                    <span>立即联网续租恢复</span>
                  </button>
                )}
              </div>
            ) : edgeStatus.market_status !== 'APPROVED' ? (
              <form
                onSubmit={handleApplyMarket}
                className="p-5 rounded-2xl border border-[var(--border-subtle)] bg-[var(--card-bg)] space-y-3 text-xs"
              >
                <div className="flex items-center gap-2 font-semibold text-sm">
                  <Lock className="w-4 h-4" />
                  <span>第一道门：能力市场准入锁定 ({edgeStatus.market_status})</span>
                </div>
                <p className="text-[var(--fg-secondary)]">
                  在浏览和申请主控端能力目录前，需完成 4 项安全前置自动体检（设备指纹、安全版本、审计链连续性、L3 零告警）并经主控管理员终审。
                </p>
                {edgeStatus.market_status !== 'PENDING_AUDIT' && (
                  <div className="flex flex-wrap gap-2">
                    <input
                      type="text"
                      value={applyReason}
                      onChange={(e) => setApplyReason(e.target.value)}
                      placeholder="填写申请说明（如：开启无锡赛区规程与数据查数能力）"
                      className="flex-1 min-w-[240px] px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)]"
                    />
                    <button
                      type="submit"
                      disabled={busy}
                      className="px-4 py-1.5 rounded-xl bg-[var(--fg-primary)] text-[var(--bg-primary)] font-semibold flex items-center gap-1.5"
                    >
                      <Send className="w-3.5 h-3.5" />
                      <span>提交入场体检与申请</span>
                    </button>
                  </div>
                )}
              </form>
            ) : (
              <div className="space-y-3">
                {(pendingInstallCount > 0 || updateAvailableCount > 0) && (
                  <div className="px-4 py-2.5 rounded-2xl border border-sky-500/40 bg-sky-500/10 text-xs flex flex-wrap items-center justify-between gap-2 text-sky-700 dark:text-sky-300">
                    <div className="flex items-center gap-2">
                      <Sparkles className="w-4 h-4 shrink-0" />
                      <span>
                        {updateAvailableCount > 0
                          ? `检测到 ${updateAvailableCount} 项已装能力有新版本更新，共有 ${pendingInstallCount} 项待下载/更新部署，请点击对应卡片更新。`
                          : `您有 ${pendingInstallCount} 项主控已审批通过的能力待下载安装，点击下方卡片「下载并安装」即可开始部署。`}
                      </span>
                    </div>
                    {updateAvailableCount > 0 && (
                      <button
                        type="button"
                        onClick={() =>
                          setAuthFilter((prev) => (prev === 'UPDATE_AVAILABLE' ? 'all' : 'UPDATE_AVAILABLE'))
                        }
                        className="px-2.5 py-1 rounded-lg border border-sky-500/40 bg-sky-500/15 hover:bg-sky-500/25 font-medium text-[11px] shrink-0"
                      >
                        {authFilter === 'UPDATE_AVAILABLE' ? '查看全部能力' : `仅看待更新 (${updateAvailableCount})`}
                      </button>
                    )}
                  </div>
                )}

                {/* 市场搜索与多维筛选工具栏 */}
                <div className="p-3.5 rounded-2xl border border-[var(--border-subtle)] bg-[var(--card-bg)] space-y-2.5 text-xs">
                  <div className="flex flex-wrap items-center gap-2">
                    <div className="relative flex-1 min-w-[220px]">
                      <Search className="w-3.5 h-3.5 text-[var(--fg-secondary)] absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
                      <input
                        type="text"
                        value={searchQuery}
                        onChange={(e) => setSearchQuery(e.target.value)}
                        placeholder="搜索能力名称、ID、业务领域或用途关键词..."
                        className="w-full pl-8 pr-7 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)] text-[var(--fg-primary)]"
                      />
                      {searchQuery && (
                        <button
                          type="button"
                          onClick={() => setSearchQuery('')}
                          aria-label="清空搜索"
                          className="absolute right-2.5 top-1/2 -translate-y-1/2 text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
                        >
                          <X className="w-3.5 h-3.5" />
                        </button>
                      )}
                    </div>

                    <select
                      value={domainFilter}
                      onChange={(e) => setDomainFilter(e.target.value)}
                      className="px-2.5 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)] text-[var(--fg-primary)]"
                    >
                      <option value="all">全部领域 ({catalog.length})</option>
                      {availableDomains.map((d) => (
                        <option key={d} value={d}>
                          领域：{d}
                        </option>
                      ))}
                    </select>

                    <select
                      value={authFilter}
                      onChange={(e) => setAuthFilter(e.target.value)}
                      className="px-2.5 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)] text-[var(--fg-primary)]"
                    >
                      <option value="all">全部授权状态</option>
                      {updateAvailableCount > 0 && (
                        <option value="UPDATE_AVAILABLE">有新版本可更新 ({updateAvailableCount})</option>
                      )}
                      <option value="ACTIVE">已授权</option>
                      <option value="PENDING">审批中</option>
                      <option value="NONE">未申请</option>
                    </select>

                    {hasActiveFilter && (
                      <button
                        type="button"
                        onClick={() => {
                          setSearchQuery('');
                          setTypeFilter('all');
                          setDomainFilter('all');
                          setAuthFilter('all');
                        }}
                        className="px-2.5 py-1.5 rounded-xl border border-[var(--border-subtle)] text-[var(--fg-secondary)] hover:text-[var(--fg-primary)] flex items-center gap-1"
                      >
                        <RotateCcw className="w-3 h-3" />
                        <span>重置</span>
                      </button>
                    )}
                  </div>

                  <div className="flex flex-wrap items-center justify-between gap-2 pt-0.5">
                    <div className="flex flex-wrap items-center gap-1.5">
                      {Object.entries(CAP_TYPE_LABELS).map(([tKey, tLabel]) => {
                        const cnt = typeCounts[tKey] || 0;
                        if (tKey !== 'all' && cnt === 0) return null;
                        const active = typeFilter === tKey;
                        return (
                          <button
                            key={tKey}
                            type="button"
                            onClick={() => setTypeFilter(tKey)}
                            className={`px-2.5 py-1 rounded-lg border text-[11px] transition-colors ${
                              active
                                ? 'bg-[var(--fg-primary)] text-[var(--bg-primary)] border-transparent font-medium'
                                : 'border-[var(--border-subtle)] text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]'
                            }`}
                          >
                            {tLabel} ({cnt})
                          </button>
                        );
                      })}
                    </div>
                    <span className="text-[11px] text-[var(--fg-secondary)] font-mono">
                      显示 {filteredCatalog.length} / {catalog.length} 项
                    </span>
                  </div>
                </div>

                {/* 能力卡片网格 */}
                <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                  {catalog.length === 0 ? (
                    <div className="col-span-2 p-6 rounded-2xl border border-[var(--border-subtle)] bg-[var(--card-bg)] text-xs text-center text-[var(--fg-secondary)]">
                      当前可见域内暂无已通过测试发布的能力
                    </div>
                  ) : filteredCatalog.length === 0 ? (
                    <div className="col-span-2 p-6 rounded-2xl border border-dashed border-[var(--border-subtle)] bg-[var(--card-bg)] text-xs text-center space-y-2 text-[var(--fg-secondary)]">
                      <div>未找到符合当前搜索或筛选条件的能力</div>
                      <button
                        type="button"
                        onClick={() => {
                          setSearchQuery('');
                          setTypeFilter('all');
                          setDomainFilter('all');
                          setAuthFilter('all');
                        }}
                        className="px-3 py-1 rounded-lg border border-[var(--border-subtle)] text-[var(--fg-primary)] hover:bg-[var(--surface-hover)]"
                      >
                        清空全部筛选条件
                      </button>
                    </div>
                  ) : (
                    filteredCatalog.map((item) => {
                      const summaryText = cleanPlainCardSummary(item);
                      const prog = installProgressByCap[item.cap_id];
                      const isInstallingNow =
                        prog && ['syncing_policy', 'downloading', 'verifying', 'installing'].includes(prog.status);
                      const isFailedNow = prog && prog.status === 'failed';
                      const sizeLabel = formatByteSize(item.artifact_size_bytes);
                      const targetVer = item.granted_version || item.published_version;
                      const isUpdateAvail = item.install_state === 'UPDATE_AVAILABLE';
                      const isInstalled = item.install_state === 'INSTALLED';

                      return (
                        <div
                          key={item.cap_id}
                          className="p-4 rounded-2xl border border-[var(--border-subtle)] bg-[var(--card-bg)] flex flex-col justify-between gap-3 text-xs hover:border-[var(--fg-secondary)]/50 transition-colors"
                        >
                          <div className="space-y-2">
                            <div className="flex items-start justify-between gap-2">
                              <div className="space-y-0.5 min-w-0">
                                <div className="font-semibold text-sm truncate">{item.name}</div>
                                <div className="text-[11px] text-[var(--fg-secondary)] font-mono truncate">
                                  领域：{item.domain || 'general'} · {item.cap_id}
                                  {sizeLabel ? ` · 约 ${sizeLabel}` : ''}
                                </div>
                              </div>
                              <div className="flex items-center gap-1.5 shrink-0">
                                {isUpdateAvail && (
                                  <span className="px-2 py-0.5 rounded bg-amber-500/15 border border-amber-500/40 text-amber-600 dark:text-amber-300 font-semibold text-[10px]">
                                    发现更新 v{targetVer}
                                  </span>
                                )}
                                <span className="px-2 py-0.5 rounded border border-[var(--border-subtle)] font-mono text-[10px]">
                                  {CAP_TYPE_LABELS[item.cap_type] || item.cap_type} · v{targetVer}
                                </span>
                              </div>
                            </div>
                            <p className="text-xs leading-relaxed text-[var(--fg-secondary)] line-clamp-3">
                              {summaryText}
                            </p>
                            {isUpdateAvail && (
                              <div className="px-2.5 py-2 rounded-xl border border-amber-500/30 bg-amber-500/10 text-[11px] text-amber-700 dark:text-amber-300 space-y-1">
                                <div className="font-medium flex items-center gap-1.5">
                                  <Sparkles className="w-3.5 h-3.5 shrink-0" />
                                  <span>
                                    本地版本 v{item.installed_version} → 主控新版 v{targetVer}
                                    {item.updatable_components && item.updatable_components.length > 0
                                      ? `（含 ${item.updatable_components.length} 项组件更新）`
                                      : ''}
                                  </span>
                                </div>
                                {item.change_log && (
                                  <div className="text-[10px] opacity-90 line-clamp-2">
                                    更新说明：{item.change_log}
                                  </div>
                                )}
                              </div>
                            )}
                            {item.cap_type === 'expert' &&
                              (Number(item.bundle_summary?.total_dependencies || 0) > 0 ||
                                (item.dependencies && item.dependencies.length > 0)) && (
                                <div className="flex flex-wrap items-center gap-1.5 pt-0.5 text-[10px]">
                                  <span className="px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-600 dark:text-emerald-400 font-medium">
                                    开箱即用套件
                                  </span>
                                  {Object.entries(item.bundle_summary?.counts || {}).map(([cType, cnt]) => (
                                    <span
                                      key={cType}
                                      className="px-1.5 py-0.5 rounded border border-[var(--border-subtle)] bg-[var(--bg-primary)] text-[var(--fg-secondary)]"
                                    >
                                      {CAP_TYPE_LABELS[cType] || cType} ×{cnt}
                                    </span>
                                  ))}
                                  {item.bundle_summary?.has_ontology_secret && (
                                    <span className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded border border-amber-500/40 bg-amber-500/10 text-amber-600 dark:text-amber-400">
                                      <Lock className="w-2.5 h-2.5" />
                                      <span>含加密直连凭据</span>
                                    </span>
                                  )}
                                </div>
                              )}

                            {/* 实时下载与装配进度条 */}
                            {isInstallingNow && prog && (
                              <div className="p-2.5 rounded-xl border border-sky-500/40 bg-sky-500/10 space-y-1.5">
                                <div className="flex items-center justify-between text-[11px] font-medium text-sky-700 dark:text-sky-300">
                                  <span className="flex items-center gap-1.5 truncate">
                                    <Loader2 className="w-3.5 h-3.5 animate-spin shrink-0" />
                                    <span className="truncate">{prog.stage || '正在准备下载...'}</span>
                                  </span>
                                  <span className="font-mono shrink-0 ml-2">{prog.percent || 0}%</span>
                                </div>
                                <div className="h-1.5 w-full rounded-full bg-sky-500/20 overflow-hidden">
                                  <div
                                    className="h-full rounded-full bg-sky-500 transition-all duration-200"
                                    style={{ width: `${Math.max(3, Math.min(100, Number(prog.percent || 0)))}%` }}
                                  />
                                </div>
                                {(Number(prog.total_bytes || 0) > 0 || Number(prog.downloaded_bytes || 0) > 0) && (
                                  <div className="flex items-center justify-between text-[10px] font-mono text-[var(--fg-secondary)]">
                                    <span>
                                      {formatByteSize(prog.downloaded_bytes) || '0 B'}
                                      {Number(prog.total_bytes || 0) > 0 ? ` / ${formatByteSize(prog.total_bytes)}` : ''}
                                    </span>
                                    <span>{formatTransferSpeed(prog.speed_bps)}</span>
                                  </div>
                                )}
                              </div>
                            )}

                            {isFailedNow && prog && (
                              <div className="p-2.5 rounded-xl border border-rose-500/40 bg-rose-500/10 text-[11px] text-rose-600 dark:text-rose-300 flex items-start gap-1.5">
                                <AlertCircle className="w-3.5 h-3.5 shrink-0 mt-0.5" />
                                <span className="break-words">{prog.error || prog.stage || '下载安装失败'}</span>
                              </div>
                            )}
                          </div>
                          <div className="flex items-center justify-between pt-2 border-t border-[var(--border-subtle)] gap-2">
                            <div className="flex items-center gap-2 min-w-0">
                              <span className="text-[11px] text-[var(--fg-secondary)] truncate">
                                {item.cap_type === 'runbook' && item.entitlement_status === 'ACTIVE'
                                  ? edgeRunbooksByCap[item.cap_id]
                                    ? '策略已签名授权（免下载）'
                                    : '已批准，同步策略后可执行'
                                  : isInstalled
                                    ? `已装 v${item.installed_version}`
                                    : isUpdateAvail
                                      ? `可更新 v${targetVer}`
                                      : item.entitlement_status === 'ACTIVE'
                                        ? '已审批待下载'
                                        : `授权：${item.entitlement_status}`}
                              </span>
                              <button
                                type="button"
                                onClick={() => setDetailTargetCap(item)}
                                className="px-2 py-0.5 rounded-lg border border-[var(--border-subtle)] text-[11px] text-[var(--fg-secondary)] hover:text-[var(--fg-primary)] flex items-center gap-1 shrink-0"
                              >
                                <Info className="w-3 h-3" />
                                <span>详情</span>
                              </button>
                            </div>
                            {item.entitlement_status === 'ACTIVE' ? (
                              <div className="flex items-center gap-1.5 shrink-0">
                                {item.cap_type === 'runbook' ? (
                                  <>
                                    <button
                                      type="button"
                                      onClick={() => {
                                        setFeedbackTargetCap(item);
                                        setFeedbackRating(1);
                                        setFeedbackComment('');
                                      }}
                                      className="px-2 py-1 rounded-lg border border-[var(--border-subtle)] text-[11px] text-[var(--fg-secondary)] hover:text-[var(--fg-primary)] flex items-center gap-1"
                                    >
                                      <ThumbsUp className="w-3 h-3" />
                                      <span>评价</span>
                                    </button>
                                    <button
                                      type="button"
                                      onClick={() => handleOpenEdgeRunbook(item)}
                                      className="px-3 py-1 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white font-medium flex items-center gap-1.5"
                                    >
                                      <Play className="w-3.5 h-3.5" />
                                      <span>
                                        {edgeRunbooksByCap[item.cap_id] ? '运行运维剧本' : '同步并运行'}
                                      </span>
                                    </button>
                                  </>
                                ) : isInstalled && !isInstallingNow ? (
                                  <>
                                    <button
                                      type="button"
                                      onClick={() => {
                                        setFeedbackTargetCap(item);
                                        setFeedbackRating(1);
                                        setFeedbackComment('');
                                      }}
                                      className="px-2 py-1 rounded-lg border border-[var(--border-subtle)] text-[11px] text-[var(--fg-secondary)] hover:text-[var(--fg-primary)] flex items-center gap-1"
                                      title="向主控与能力开发者发送使用评价"
                                    >
                                      <ThumbsUp className="w-3 h-3" />
                                      <span>评价</span>
                                    </button>
                                    <button
                                      type="button"
                                      onClick={() => handleInstallOrUpdateCap(item, true)}
                                      className="px-2 py-1 rounded-lg border border-[var(--border-subtle)] text-[11px] text-[var(--fg-secondary)] hover:text-[var(--fg-primary)] flex items-center gap-1"
                                      title="强制重新下载并覆盖本地部署"
                                    >
                                      <RotateCcw className="w-3 h-3" />
                                      <span>重装</span>
                                    </button>
                                    <span className="text-emerald-500 font-medium flex items-center gap-1 pl-0.5">
                                      <CheckCircle2 className="w-3.5 h-3.5" />
                                      <span>已安装</span>
                                    </span>
                                  </>
                                ) : null}
                                {item.cap_type !== 'runbook' && !isInstalled && !isInstallingNow && (
                                  <button
                                    type="button"
                                    onClick={() => handleInstallOrUpdateCap(item, isFailedNow || isUpdateAvail)}
                                    className={`px-3 py-1 rounded-lg font-medium flex items-center gap-1.5 ${
                                      isUpdateAvail
                                        ? 'bg-amber-600 hover:bg-amber-500 text-white'
                                        : 'bg-sky-600 hover:bg-sky-500 text-white'
                                    }`}
                                  >
                                    <Download className="w-3.5 h-3.5" />
                                    <span>
                                      {isFailedNow
                                        ? '断点续传重试'
                                        : isUpdateAvail
                                          ? `更新至 v${targetVer}`
                                          : sizeLabel
                                            ? `下载并安装 (${sizeLabel})`
                                            : '下载并安装'}
                                    </span>
                                  </button>
                                )}
                                {isInstallingNow && (
                                  <span className="text-sky-500 font-medium flex items-center gap-1">
                                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                                    <span>部署中...</span>
                                  </span>
                                )}
                              </div>
                            ) : item.entitlement_status === 'PENDING' ? (
                              <span className="text-amber-500 font-medium shrink-0">审批中</span>
                            ) : (
                              <button
                                type="button"
                                onClick={() => handleSubscribeCap(item.cap_id)}
                                className="px-3 py-1 rounded-lg bg-[var(--fg-primary)] text-[var(--bg-primary)] font-medium shrink-0"
                              >
                                申请使用
                              </button>
                            )}
                          </div>
                        </div>
                      );
                    })
                  )}
                </div>
              </div>
            )}

            {feedbackTargetCap && (
              <form
                onSubmit={handleSubmitCapFeedback}
                className="p-4 rounded-2xl border border-[var(--border-subtle)] bg-[var(--card-bg)] space-y-2.5 text-xs"
              >
                <div className="flex items-center justify-between">
                  <div className="font-semibold">
                    为能力「{feedbackTargetCap.name}」提交使用反馈（v{feedbackTargetCap.published_version}）
                  </div>
                  <div className="flex items-center gap-1.5">
                    <button
                      type="button"
                      onClick={() => setFeedbackRating(1)}
                      className={`px-2.5 py-1 rounded-lg border flex items-center gap-1 ${
                        feedbackRating === 1
                          ? 'bg-emerald-600 text-white border-transparent'
                          : 'border-[var(--border-subtle)]'
                      }`}
                    >
                      <ThumbsUp className="w-3 h-3" />
                      <span>好用</span>
                    </button>
                    <button
                      type="button"
                      onClick={() => setFeedbackRating(-1)}
                      className={`px-2.5 py-1 rounded-lg border flex items-center gap-1 ${
                        feedbackRating === -1
                          ? 'bg-rose-600 text-white border-transparent'
                          : 'border-[var(--border-subtle)]'
                      }`}
                    >
                      <ThumbsDown className="w-3 h-3" />
                      <span>待改进</span>
                    </button>
                  </div>
                </div>
                <div className="flex gap-2">
                  <input
                    value={feedbackComment}
                    onChange={(e) => setFeedbackComment(e.target.value)}
                    placeholder="填写具体建议或未命中的场景（提交前自动执行 PII 脱敏）"
                    className="flex-1 px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)]"
                  />
                  <button
                    type="submit"
                    className="px-3.5 py-1.5 rounded-xl bg-[var(--fg-primary)] text-[var(--bg-primary)] font-semibold"
                  >
                    提交主控
                  </button>
                  <button
                    type="button"
                    onClick={() => setFeedbackTargetCap(null)}
                    className="px-3 py-1.5 rounded-xl border border-[var(--border-subtle)]"
                  >
                    取消
                  </button>
                </div>
              </form>
            )}
          </div>
        )}
      </div>

      {canEdgeClient && (
        <>
          <EdgeActivationModal
            isOpen={showActivateModal}
            initialMasterUrl={edgeStatus?.master_base_url || ''}
            lockReason={edgeStatus?.lock_reason || ''}
            onClose={() => setShowActivateModal(false)}
            onActivated={loadEdgeStatusAndCatalog}
          />

          <CapabilityPublishWizardModal
            open={showPublishWizard}
            initialAsset={wizardInitialAsset}
            autoPublishAllowed={autoPublishAllowed}
            onClose={() => setShowPublishWizard(false)}
            onPublished={() => {
              setPublisherRefreshSig((n) => n + 1);
              setViewMode('publisher');
            }}
          />

          {execRunbookTarget && edgeRunbooksByCap[execRunbookTarget.cap_id] && (() => {
            const rbMeta = edgeRunbooksByCap[execRunbookTarget.cap_id].sanitized_meta;
            const isSsh = rbMeta?.runbook_kind === 'ssh_ops' && rbMeta?.ssh_ops_spec;
            const tpl = rbMeta?.ssh_ops_spec?.command_template || '';
            const phs = extractPlaceholders(tpl);
            const isMut = rbMeta?.risk_level === 'mutation';
            return (
              <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 dark:bg-black/75 p-4">
                <div
                  className="w-full max-w-xl max-h-[85vh] flex flex-col rounded-2xl border border-[var(--border-subtle)] bg-[var(--card-bg)] bg-surface-modal text-[var(--fg-primary)] shadow-2xl overflow-hidden"
                  style={{ opacity: 1 }}
                >
                  <div className="flex items-center justify-between gap-2 px-5 py-3.5 border-b border-[var(--border-subtle)]">
                    <div className="flex items-center gap-2">
                      <Terminal className="w-4 h-4 text-emerald-500" />
                      <div>
                        <div className="text-sm font-semibold">{execRunbookTarget.name}</div>
                        <div className="text-[11px] font-mono text-[var(--fg-secondary)]">
                          {execRunbookTarget.cap_id} · {isMut ? '高危变更（需二次确认）' : '只读巡检'}
                        </div>
                      </div>
                    </div>
                    <button
                      type="button"
                      onClick={() => setExecRunbookTarget(null)}
                      className="p-1 rounded-lg hover:bg-[var(--surface-hover)] text-[var(--fg-secondary)]"
                    >
                      <X className="w-4 h-4" />
                    </button>
                  </div>

                  <div className="p-5 overflow-y-auto space-y-3 text-xs">
                    {isSsh ? (
                      <>
                        {phs.map((pKey) => (
                          <label key={pKey} className="block space-y-1">
                            <span className="text-[11px] font-mono text-[var(--fg-secondary)]">
                              参数 {pKey}
                              {rbMeta?.ssh_ops_spec?.params_schema?.[pKey]?.description
                                ? `（${rbMeta.ssh_ops_spec.params_schema[pKey].description}）`
                                : ''}
                            </span>
                            <input
                              value={execRunbookParams[pKey] || ''}
                              onChange={(e) => {
                                setExecRunbookParams((prev) => ({ ...prev, [pKey]: e.target.value }));
                                setExecRunbookMutationPreviewAck(false);
                                setExecRunbookPendingOtp(null);
                              }}
                              placeholder={`请输入 ${pKey}`}
                              className="w-full px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)] font-mono"
                            />
                          </label>
                        ))}
                        <div className="p-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)] font-mono text-[11px]">
                          <div className="text-[var(--fg-secondary)] mb-1">命令渲染预览：</div>
                          <div className="text-emerald-600 dark:text-emerald-400 break-all">
                            {renderCommandPreview(tpl, execRunbookParams)}
                          </div>
                        </div>
                      </>
                    ) : (
                      <div className="p-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)]">
                        跨库定时对账剧本：点击下方按钮立即触发一次手工对账检查。
                      </div>
                    )}

                    {execRunbookPendingOtp ? (
                      <div className="p-3 rounded-xl border border-amber-500/40 bg-amber-500/10 space-y-2">
                        <div className="font-semibold text-amber-600 dark:text-amber-300 flex items-center gap-1.5">
                          <ShieldAlert className="w-4 h-4" />
                          <span>60 秒高危变更确认（验证码：{execRunbookPendingOtp.code}）</span>
                        </div>
                        <pre className="whitespace-pre-wrap font-mono text-[11px]">
                          {execRunbookPendingOtp.confirmCardText}
                        </pre>
                        <div className="flex items-center gap-2">
                          <button
                            type="button"
                            disabled={execRunbookBusy}
                            onClick={handleConfirmEdgeRunbookOtp}
                            className="px-3.5 py-1.5 rounded-xl bg-rose-600 hover:bg-rose-500 text-white font-semibold"
                          >
                            {execRunbookBusy ? '执行中...' : `确认 ${execRunbookPendingOtp.code} 并执行`}
                          </button>
                          <button
                            type="button"
                            onClick={() => setExecRunbookPendingOtp(null)}
                            className="px-3 py-1.5 rounded-xl border border-[var(--border-subtle)]"
                          >
                            取消
                          </button>
                        </div>
                      </div>
                    ) : isMut && execRunbookMutationPreviewAck ? (
                      <div className="p-3 rounded-xl border border-amber-500/40 bg-amber-500/10 space-y-2">
                        <div className="font-semibold text-amber-600 dark:text-amber-300 flex items-center gap-1.5">
                          <ShieldAlert className="w-4 h-4" />
                          <span>请再次核对上方渲染命令无误后发起执行</span>
                        </div>
                        <div className="flex items-center gap-2">
                          <button
                            type="button"
                            disabled={execRunbookBusy}
                            onClick={handleExecuteEdgeRunbook}
                            className="px-3.5 py-1.5 rounded-xl bg-amber-600 hover:bg-amber-500 text-white font-semibold"
                          >
                            {execRunbookBusy ? '发起中...' : '确认预览无误，继续执行'}
                          </button>
                          <button
                            type="button"
                            onClick={() => setExecRunbookMutationPreviewAck(false)}
                            className="px-3 py-1.5 rounded-xl border border-[var(--border-subtle)]"
                          >
                            返回修改
                          </button>
                        </div>
                      </div>
                    ) : (
                      <button
                        type="button"
                        disabled={execRunbookBusy}
                        onClick={handleExecuteEdgeRunbook}
                        className="px-4 py-2 rounded-xl bg-emerald-600 hover:bg-emerald-500 text-white font-semibold inline-flex items-center gap-1.5 disabled:opacity-60"
                      >
                        {execRunbookBusy ? (
                          <Loader2 className="w-3.5 h-3.5 animate-spin" />
                        ) : (
                          <Play className="w-3.5 h-3.5" />
                        )}
                        <span>{isMut ? '预览并确认执行' : '立即执行剧本'}</span>
                      </button>
                    )}

                    {execRunbookResult && (
                      <div
                        className={`p-3 rounded-xl border font-mono text-[11px] space-y-1.5 ${
                          execRunbookResult.success
                            ? 'border-emerald-500/40 bg-emerald-500/10'
                            : 'border-rose-500/40 bg-rose-500/10'
                        }`}
                      >
                        <div className="font-sans font-semibold">
                          {execRunbookResult.success
                            ? `✅ 执行成功（退出码 ${execRunbookResult.returncode ?? 0}）`
                            : `⛔ 执行失败 / 被拦截：${
                                execRunbookResult.reason ||
                                execRunbookResult.error ||
                                `退出码 ${execRunbookResult.returncode ?? -1}`
                              }`}
                        </div>
                        {execRunbookResult.stdout && (
                          <pre className="max-h-48 overflow-auto whitespace-pre-wrap rounded bg-black/5 p-2 dark:bg-black/30">
                            {execRunbookResult.stdout}
                          </pre>
                        )}
                        {execRunbookResult.stderr && (
                          <pre className="max-h-36 overflow-auto whitespace-pre-wrap rounded bg-rose-500/10 p-2 text-rose-500">
                            {execRunbookResult.stderr}
                          </pre>
                        )}
                      </div>
                    )}
                  </div>
                </div>
              </div>
            );
          })()}

          {detailTargetCap && (
            <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 dark:bg-black/75 p-4">
              <div
                className="w-full max-w-2xl max-h-[84vh] flex flex-col rounded-2xl border border-[var(--border-subtle)] bg-[var(--card-bg)] bg-surface-modal text-[var(--fg-primary)] shadow-2xl overflow-hidden"
                style={{ opacity: 1 }}
              >
                <div className="flex items-start justify-between gap-3 px-5 py-3.5 border-b border-[var(--border-subtle)]">
                  <div className="space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <h3 className="text-sm font-semibold">{detailTargetCap.name}</h3>
                      <span className="px-2 py-0.5 rounded border border-[var(--border-subtle)] font-mono text-[10px]">
                        {CAP_TYPE_LABELS[detailTargetCap.cap_type] || detailTargetCap.cap_type} · v
                        {detailTargetCap.published_version}
                      </span>
                    </div>
                    <div className="text-[11px] font-mono text-[var(--fg-secondary)]">
                      {detailTargetCap.cap_id} · 领域：{detailTargetCap.domain || 'general'} · 授权状态：
                      {detailTargetCap.entitlement_status}
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={() => setDetailTargetCap(null)}
                    className="p-1 rounded-lg hover:bg-[var(--surface-hover)] text-[var(--fg-secondary)]"
                  >
                    <X className="w-4 h-4" />
                  </button>
                </div>

                <div className="flex-1 overflow-y-auto p-5 space-y-4 text-xs">
                  <div className="p-3 rounded-xl border border-emerald-500/30 bg-emerald-500/10 space-y-1">
                    <div className="text-[11px] font-semibold text-emerald-500">核心摘要（自然语言简介）</div>
                    <p className="leading-relaxed text-[var(--fg-primary)]">
                      {cleanPlainCardSummary(detailTargetCap)}
                    </p>
                  </div>

                  {(detailTargetCap.bundle_summary?.components &&
                    detailTargetCap.bundle_summary.components.length > 0) ||
                  (detailTargetCap.dependencies && detailTargetCap.dependencies.length > 0) ? (
                    <div className="space-y-1.5">
                      <div className="text-[11px] font-semibold text-[var(--fg-secondary)] flex items-center justify-between">
                        <span>
                          {detailTargetCap.cap_type === 'expert'
                            ? '一站式随包自动装配组件（申请一次即全套部署就绪）'
                            : '联动关联依赖'}
                        </span>
                        {detailTargetCap.bundle_summary?.has_ontology_secret && (
                          <span className="inline-flex items-center gap-1 text-[10px] text-amber-500 font-normal">
                            <Lock className="w-3 h-3" />
                            <span>Ontology/远程服务凭据已零明文加密托管</span>
                          </span>
                        )}
                      </div>
                      <div className="flex flex-wrap gap-1.5">
                        {detailTargetCap.bundle_summary?.components &&
                        detailTargetCap.bundle_summary.components.length > 0
                          ? detailTargetCap.bundle_summary.components.map((comp, idx) => (
                              <span
                                key={`${comp.cap_id || idx}`}
                                className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-primary)] text-[11px]"
                              >
                                <span className="font-mono text-[10px] text-[var(--fg-secondary)]">
                                  {CAP_TYPE_LABELS[comp.cap_type || ''] || comp.cap_type || 'cap'}
                                </span>
                                <span className="font-medium">{comp.name || comp.cap_id}</span>
                                {comp.has_secret && (
                                  <Lock className="w-3 h-3 text-amber-500" aria-label="零明文密钥托管直连" />
                                )}
                              </span>
                            ))
                          : detailTargetCap.dependencies?.map((dep, idx) => (
                              <span
                                key={`${dep.cap_id || idx}`}
                                className="px-2 py-0.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-primary)] font-mono text-[11px]"
                              >
                                {dep.cap_type || 'cap'}:{dep.cap_id}
                                {dep.version ? `@v${dep.version}` : ''}
                              </span>
                            ))}
                      </div>
                    </div>
                  ) : null}

                  <div className="space-y-1.5">
                    <div className="text-[11px] font-semibold text-[var(--fg-secondary)]">完整业务规范与详细说明</div>
                    <pre className="p-3.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)] text-[11px] whitespace-pre-wrap break-words leading-relaxed font-sans max-h-72 overflow-y-auto">
                      {detailTargetCap.full_description || detailTargetCap.description || '暂无更多详细说明'}
                    </pre>
                  </div>
                </div>

                <div className="flex items-center justify-end gap-2 px-5 py-3 border-t border-[var(--border-subtle)]">
                  <button
                    type="button"
                    onClick={() => setDetailTargetCap(null)}
                    className="px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] hover:bg-[var(--surface-hover)] text-xs"
                  >
                    关闭
                  </button>
                  {detailTargetCap.entitlement_status === 'ACTIVE' &&
                    detailTargetCap.install_state !== 'INSTALLED' && (
                      <button
                        type="button"
                        onClick={() => {
                          const targetItem = detailTargetCap;
                          setDetailTargetCap(null);
                          void handleInstallOrUpdateCap(
                            targetItem,
                            targetItem.install_state === 'UPDATE_AVAILABLE'
                          );
                        }}
                        className="px-4 py-1.5 rounded-xl bg-sky-600 hover:bg-sky-500 text-white font-semibold text-xs flex items-center gap-1.5"
                      >
                        <Download className="w-3.5 h-3.5" />
                        <span>
                          {detailTargetCap.install_state === 'UPDATE_AVAILABLE'
                            ? `立即更新至 v${detailTargetCap.granted_version || detailTargetCap.published_version}`
                            : '立即下载并安装'}
                        </span>
                      </button>
                    )}
                  {detailTargetCap.entitlement_status !== 'ACTIVE' &&
                    detailTargetCap.entitlement_status !== 'PENDING' && (
                      <button
                        type="button"
                        onClick={() => {
                          const targetId = detailTargetCap.cap_id;
                          setDetailTargetCap(null);
                          handleSubscribeCap(targetId);
                        }}
                        className="px-4 py-1.5 rounded-xl bg-[var(--fg-primary)] text-[var(--bg-primary)] font-semibold text-xs"
                      >
                        立即申请使用
                      </button>
                    )}
                </div>
              </div>
            </div>
          )}
        </>
      )}
    </div>
  );
}

