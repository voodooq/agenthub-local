'use client';

import React, { useState, useEffect, useCallback } from 'react';
import {
  Server,
  ShieldCheck,
  PackageCheck,
  CheckCircle2,
  XCircle,
  Copy,
  RefreshCw,
  Plus,
  Play,
  Rocket,
  Ban,
  KeyRound,
  LogOut,
  Eye,
  EyeOff,
  Trash2,
  Monitor,
  Pencil,
} from 'lucide-react';
import {
  apiFetch,
  clearMasterAdminToken,
  getMasterAdminToken,
  setMasterAdminToken,
} from '@/utils/apiClient';
import { SecurityAuditDashboard } from './SecurityAuditDashboard';
import { RetroInboxPanel } from './RetroInboxPanel';
import { RunbookOpsPanel } from './RunbookOpsPanel';
import type { VaultSummary } from './runbook-utils';

interface MasterNodeItem {
  node_id: string;
  node_name: string;
  org_name: string;
  bound_role: string;
  bound_scope_json: string;
  status: string;
  market_access_status: string;
  catalog_scope_json: string;
  policy_version: number;
  last_heartbeat_at?: number | null;
  can_publish_market?: number;
  auto_publish_market?: number;
  lease_ttl_hours?: number;
  market_access_expires_at?: number | null;
}

function formatScopeInputStr(rawJson?: string): string {
  if (!rawJson) return '';
  try {
    const parsed = JSON.parse(rawJson);
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      return Object.entries(parsed)
        .map(([k, v]) => `${k}=${String(v)}`)
        .join(',');
    }
  } catch {
    return rawJson;
  }
  return '';
}

function formatCatalogScopeStr(rawJson?: string): string {
  if (!rawJson) return 'general';
  try {
    const parsed = JSON.parse(rawJson);
    if (Array.isArray(parsed)) {
      return parsed.map((x) => String(x)).filter(Boolean).join(', ');
    }
  } catch {
    return rawJson;
  }
  return 'general';
}

interface MarketRequestItem {
  request_id: string;
  node_id: string;
  client_version: string;
  auto_check_passed: number;
  auto_check_report_json: string;
  apply_reason: string;
  status: string;
}

interface CapabilityVersionItem {
  version_id: string;
  version: string;
  status: string;
  test_passed: number;
  test_report_json?: string;
  sanitized_meta_json?: string;
  oss_object_key?: string;
  change_log: string;
}

function parseTestReportIssues(raw?: string): string[] {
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

interface CapabilityStatsSummary {
  download_count: number;
  invocation_count: number;
  active_grants: number;
  open_feedbacks: number;
}

interface CapabilityItem {
  cap_id: string;
  cap_type: string;
  name: string;
  domain: string;
  description: string;
  published_version: string;
  latest_draft_version: string;
  status: string;
  versions: CapabilityVersionItem[];
  stats?: CapabilityStatsSummary;
  vault_summary?: VaultSummary | null;
}

interface EntitlementItem {
  id: number;
  node_id: string;
  cap_id: string;
  cap_name?: string;
  cap_type?: string;
  granted_version: string;
  status: string;
  apply_reason: string;
}

type AdminSubTab = 'nodes' | 'gates' | 'capabilities' | 'runbooks' | 'audit' | 'retro';

/**
 * 主控端（Master Hub）管理控制台面板：节点激活与熔断 / 双门禁审批 / 多版本能力发布中心
 */
export function NodeGateAdminPanel() {
  const [subTab, setSubTab] = useState<AdminSubTab>('nodes');
  const [nodes, setNodes] = useState<MasterNodeItem[]>([]);
  const [marketReqs, setMarketReqs] = useState<MarketRequestItem[]>([]);
  const [entitlements, setEntitlements] = useState<EntitlementItem[]>([]);
  const [capabilities, setCapabilities] = useState<CapabilityItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [statusBanner, setStatusBanner] = useState('');
  const [authRequired, setAuthRequired] = useState(false);
  const [authChecking, setAuthChecking] = useState(true);
  const [adminTokenInput, setAdminTokenInput] = useState('');
  const [showAdminToken, setShowAdminToken] = useState(false);
  const [authError, setAuthError] = useState('');
  const [authActor, setAuthActor] = useState('');

  // 创建节点表单
  const [nodeName, setNodeName] = useState('');
  const [orgName, setOrgName] = useState('');
  const [boundRole, setBoundRole] = useState('province_admin');
  const [boundScope, setBoundScope] = useState('region_code=310000');
  const [leaseTtlHoursInput, setLeaseTtlHoursInput] = useState('72');
  const [issuedToken, setIssuedToken] = useState('');
  const [reissuedTokenInfo, setReissuedTokenInfo] = useState<{
    nodeId: string;
    nodeName: string;
    token: string;
    expiresAt?: number;
  } | null>(null);
  const [confirmDeleteNodeId, setConfirmDeleteNodeId] = useState<string | null>(null);

  // 编辑既有节点配置模态状态
  const [editingNode, setEditingNode] = useState<MasterNodeItem | null>(null);
  const [editNodeName, setEditNodeName] = useState('');
  const [editOrgName, setEditOrgName] = useState('');
  const [editBoundRole, setEditBoundRole] = useState('province_admin');
  const [editBoundScope, setEditBoundScope] = useState('');
  const [editCatalogScope, setEditCatalogScope] = useState('general');
  const [editLeaseHours, setEditLeaseHours] = useState('72');
  const [editExpiresDays, setEditExpiresDays] = useState('');
  const [editCanPublish, setEditCanPublish] = useState(false);
  const [editAutoPublish, setEditAutoPublish] = useState(false);
  const [savingNodeEdit, setSavingNodeEdit] = useState(false);

  // 新建能力草稿表单
  const [capName, setCapName] = useState('');
  const [capType, setCapType] = useState('schema');
  const [capDomain, setCapDomain] = useState('general');
  const [capVersion, setCapVersion] = useState('1.0.0');
  const [confirmDeleteCapId, setConfirmDeleteCapId] = useState<string | null>(null);
  const [confirmDeleteCapVerKey, setConfirmDeleteCapVerKey] = useState<string | null>(null);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setAuthChecking(true);
    try {
      const sessRes = await apiFetch('/api/v1/master/admin/auth/session');
      if (sessRes.status === 401 || sessRes.status === 403) {
        setAuthRequired(true);
        setAuthActor('');
        return;
      }
      if (sessRes.ok) {
        const sessJson = await sessRes.json().catch(() => ({}));
        setAuthActor(String(sessJson?.data?.actor || ''));
        setAuthRequired(false);
      }

      const [nRes, rRes, eRes, cRes] = await Promise.all([
        apiFetch('/api/v1/master/admin/nodes'),
        apiFetch('/api/v1/master/admin/market/requests'),
        apiFetch('/api/v1/master/admin/entitlements'),
        apiFetch('/api/v1/master/admin/capabilities'),
      ]);
      if (nRes.status === 401 || nRes.status === 403) {
        setAuthRequired(true);
        return;
      }
      if (nRes.ok) setNodes((await nRes.json()).data || []);
      if (rRes.ok) setMarketReqs((await rRes.json()).data || []);
      if (eRes.ok) setEntitlements((await eRes.json()).data || []);
      if (cRes.ok) setCapabilities((await cRes.json()).data || []);
    } finally {
      setLoading(false);
      setAuthChecking(false);
    }
  }, []);

  const handleAdminLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    const candidate = adminTokenInput.trim();
    if (!candidate) {
      setAuthError('请输入主控管理密钥 (MASTER_ADMIN_TOKEN)');
      return;
    }
    setAuthError('');
    setLoading(true);
    try {
      const res = await fetch('/api/v1/master/admin/auth/session', {
        headers: { 'X-Master-Admin-Token': candidate },
      });
      if (!res.ok) {
        clearMasterAdminToken();
        setAuthError('管理密钥校验失败：请核对服务端的 MASTER_ADMIN_TOKEN 是否一致');
        return;
      }
      setMasterAdminToken(candidate);
      setAdminTokenInput('');
      setAuthRequired(false);
      await loadAll();
    } catch (err) {
      setAuthError(err instanceof Error ? err.message : '网络请求异常');
    } finally {
      setLoading(false);
    }
  };

  const handleAdminLogout = () => {
    clearMasterAdminToken();
    setAuthActor('');
    setAuthRequired(true);
    setNodes([]);
    setMarketReqs([]);
    setEntitlements([]);
    setCapabilities([]);
  };

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  const handleCreateNode = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!nodeName.trim()) return;
    const parsedLease = Math.min(720, Math.max(24, Number.parseInt(leaseTtlHoursInput, 10) || 72));
    const res = await apiFetch('/api/v1/master/admin/nodes', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        node_name: nodeName.trim(),
        org_name: orgName.trim(),
        bound_role: boundRole,
        bound_scope: boundScope.trim(),
        lease_ttl_hours: parsedLease,
      }),
    });
    const json = await res.json().catch(() => ({}));
    if (res.ok && json.data?.activation_token) {
      setIssuedToken(String(json.data.activation_token));
      setReissuedTokenInfo(null);
      setNodeName('');
      setOrgName('');
      setLeaseTtlHoursInput('72');
      setStatusBanner(`已生成一次性激活码（24 小时有效，租约 ${parsedLease}h），请复制发送给目标客户端完成绑定`);
      loadAll();
    } else if (!res.ok) {
      setStatusBanner(String(json?.detail || '创建节点或签发激活码失败'));
    }
  };

  const openEditNodeModal = (node: MasterNodeItem) => {
    setEditingNode(node);
    setEditNodeName(node.node_name || '');
    setEditOrgName(node.org_name || '');
    setEditBoundRole(node.bound_role || 'guest');
    setEditBoundScope(formatScopeInputStr(node.bound_scope_json));
    setEditCatalogScope(formatCatalogScopeStr(node.catalog_scope_json));
    setEditLeaseHours(String(node.lease_ttl_hours || 72));
    setEditExpiresDays('');
    setEditCanPublish(Number(node.can_publish_market || 0) === 1);
    setEditAutoPublish(Number(node.auto_publish_market || 0) === 1);
  };

  const handleSaveNodeConfig = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!editingNode || !editNodeName.trim()) return;
    setSavingNodeEdit(true);
    try {
      const parsedLease = Math.min(720, Math.max(24, Number.parseInt(editLeaseHours, 10) || 72));
      const scopeList = editCatalogScope
        .split(/[,，\s]+/)
        .map((s) => s.trim())
        .filter(Boolean);
      const bodyPayload: Record<string, unknown> = {
        node_name: editNodeName.trim(),
        org_name: editOrgName.trim(),
        bound_role: editBoundRole,
        bound_scope: editBoundScope.trim(),
        catalog_scope: scopeList.length > 0 ? scopeList : ['general'],
        lease_ttl_hours: parsedLease,
        can_publish_market: editCanPublish,
        auto_publish_market: editCanPublish ? editAutoPublish : false,
      };
      // 仅当管理员显式输入重设天数时才提交该字段以重算准入到期时间
      const trimmedDays = editExpiresDays.trim();
      if (trimmedDays) {
        const parsedDays = Number.parseInt(trimmedDays, 10);
        if (!Number.isNaN(parsedDays) && parsedDays >= 1 && parsedDays <= 3650) {
          bodyPayload.market_access_expires_days = parsedDays;
        }
      }
      const res = await apiFetch(`/api/v1/master/admin/nodes/${editingNode.node_id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(bodyPayload),
      });
      const json = await res.json().catch(() => ({}));
      if (res.ok) {
        setStatusBanner(
          `已更新节点「${editNodeName.trim()}」配置（策略版本已递增，原授权与已下载能力完整保留）`
        );
        setEditingNode(null);
        loadAll();
      } else {
        setStatusBanner(String(json?.detail || '更新节点配置失败'));
      }
    } finally {
      setSavingNodeEdit(false);
    }
  };

  const handleReissueNodeToken = async (node: MasterNodeItem) => {
    if (node.status === 'REVOKED') {
      setStatusBanner('已吊销 (REVOKED) 节点严禁直接重签绑定码，请先点击「恢复节点」后再生成');
      return;
    }
    const res = await apiFetch(`/api/v1/master/admin/nodes/${node.node_id}/reissue-token`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ttl_hours: 24, reason: '管理后台重签绑定码' }),
    });
    const json = await res.json().catch(() => ({}));
    if (res.ok && json.data?.activation_token) {
      setReissuedTokenInfo({
        nodeId: node.node_id,
        nodeName: node.node_name,
        token: String(json.data.activation_token),
        expiresAt: Number(json.data.activation_token_expires_at || 0),
      });
      setIssuedToken('');
      setStatusBanner(
        `已为节点「${node.node_name}」签发新绑定码（24 小时有效、用后即焚），重绑将保留全部既有授权与本地已下载能力`
      );
      loadAll();
    } else {
      setStatusBanner(String(json?.detail || '签发绑定码失败'));
    }
  };

  const handleKillSwitch = async (nodeId: string, action: 'SUSPEND' | 'REVOKE' | 'RESTORE') => {
    const res = await apiFetch(`/api/v1/master/admin/nodes/${nodeId}/kill-switch`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action, reason: `控制台手动触发 ${action}` }),
    });
    const json = await res.json().catch(() => ({}));
    if (res.ok) {
      setConfirmDeleteNodeId(null);
      setStatusBanner(`已对节点 ${nodeId} 执行 ${action}`);
      loadAll();
    } else {
      setStatusBanner(String(json?.detail || `操作节点 ${nodeId} 失败`));
    }
  };

  const handleDeleteNode = async (nodeId: string) => {
    const res = await apiFetch(`/api/v1/master/admin/nodes/${nodeId}`, {
      method: 'DELETE',
    });
    const json = await res.json().catch(() => ({}));
    if (res.ok) {
      setConfirmDeleteNodeId(null);
      setStatusBanner(`已永久删除节点 ${nodeId}`);
      loadAll();
    } else {
      setStatusBanner(String(json?.detail || `删除节点 ${nodeId} 失败`));
    }
  };

  const handleTogglePublisherRole = async (
    node: MasterNodeItem,
    nextCanPublish: boolean,
    nextAutoPublish: boolean
  ) => {
    const res = await apiFetch(`/api/v1/master/admin/nodes/${node.node_id}/publisher-role`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        can_publish_market: nextCanPublish,
        auto_publish_market: nextCanPublish ? nextAutoPublish : false,
      }),
    });
    const json = await res.json().catch(() => ({}));
    if (res.ok) {
      setStatusBanner(
        nextCanPublish
          ? `已更新节点 ${node.node_name} 权限：允许开发上架${nextAutoPublish ? '（含直通白名单）' : '（仅提交草稿）'}`
          : `已收回节点 ${node.node_name} 开发上架权`
      );
      loadAll();
    } else {
      setStatusBanner(String(json?.detail || '更新开发上架权限失败'));
    }
  };

  const handleReviewMarket = async (reqId: string, approved: boolean) => {
    const res = await apiFetch(`/api/v1/master/admin/market/requests/${reqId}/review`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        approved,
        catalog_scope: ['general', 'fencing', 'equestrian'],
        expires_days: 90,
        review_note: approved ? '管理员核验通过' : '暂不开放',
      }),
    });
    if (res.ok) {
      setStatusBanner(approved ? '已批准该节点开启能力市场' : '已驳回能力市场准入申请');
      loadAll();
    }
  };

  const handleReviewEntitlement = async (entId: number, approved: boolean) => {
    const res = await apiFetch(`/api/v1/master/admin/entitlements/${entId}/review`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ approved, expires_days: 365, pin_version: false }),
    });
    if (res.ok) {
      setStatusBanner(approved ? '已批准能力调用授权，用户端即可点击下载部署' : '已拒绝/吊销能力授权');
      loadAll();
    }
  };

  const handleForceUninstallEntitlement = async (ent: EntitlementItem) => {
    const label = ent.cap_name || ent.cap_id;
    if (
      !confirm(
        `确定要强制卸载节点 ${ent.node_id} 上的能力「${label}」吗？\n操作后将吊销该能力及专属捆绑组件授权，客户端在下次同步/心跳时将自动彻底卸载（历史对话记录保留不受影响）。`
      )
    ) {
      return;
    }
    const res = await apiFetch(`/api/v1/master/admin/entitlements/${ent.id}/revoke`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ reason: '主控后台强制卸载' }),
    });
    const json = await res.json().catch(() => ({}));
    if (res.ok) {
      setStatusBanner(`已对节点 ${ent.node_id} 下发「${label}」强制卸载指令，客户端同步后即刻卸载`);
      loadAll();
    } else {
      setStatusBanner(String(json?.detail || '强制卸载失败'));
    }
  };

  const handleCreateCapability = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!capName.trim()) return;
    const defaultMeta =
      capType === 'schema'
        ? { target_db: 'fencinginfo', entities: ['fe_athlete'] }
        : capType === 'expert'
          ? { system_prompt: '专业业务助手', description: capName.trim() }
          : { oss_hint: 'ready' };
    const res = await apiFetch('/api/v1/master/admin/capabilities', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        cap_type: capType,
        name: capName.trim(),
        domain: capDomain.trim() || 'general',
        version: capVersion.trim() || '1.0.0',
        oss_object_key: '',
        sanitized_meta: defaultMeta,
      }),
    });
    if (res.ok) {
      setCapName('');
      setStatusBanner('能力草稿已创建，请先执行 Test Gate 测试门禁后再发布');
      loadAll();
    }
  };

  const handleTestVersion = async (capId: string, version: string) => {
    const res = await apiFetch(
      `/api/v1/master/admin/capabilities/${capId}/versions/${encodeURIComponent(version)}/test`,
      { method: 'POST' }
    );
    const json = await res.json().catch(() => ({}));
    if (res.ok) {
      const issues: string[] = Array.isArray(json.data?.report?.issues)
        ? json.data.report.issues.map((x: unknown) => String(x)).filter(Boolean)
        : [];
      setStatusBanner(
        json.data?.passed
          ? `版本 ${version} 测试通过`
          : `版本 ${version} 测试未通过${issues.length > 0 ? `：${issues.join('；')}` : ''}`
      );
      loadAll();
    } else {
      setStatusBanner(String(json?.detail || `版本 ${version} 测试请求失败`));
    }
  };

  const handlePublishVersion = async (capId: string, version: string) => {
    const res = await apiFetch(`/api/v1/master/admin/capabilities/${capId}/publish`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ version }),
    });
    const json = await res.json().catch(() => ({}));
    if (res.ok) {
      setStatusBanner(`能力 ${capId} 已切换发布版本为 ${version}`);
      loadAll();
    } else {
      setStatusBanner(String(json?.detail || `发布版本 ${version} 失败`));
    }
  };

  const handleDeleteCapability = async (capId: string, name: string) => {
    const res = await apiFetch(`/api/v1/master/admin/capabilities/${capId}`, {
      method: 'DELETE',
    });
    const json = await res.json().catch(() => ({}));
    if (res.ok) {
      setConfirmDeleteCapId(null);
      setConfirmDeleteCapVerKey(null);
      setStatusBanner(`已彻底删除能力「${name}」(${capId}) 及其全部版本与资产包，客户端现在可重新上传`);
      loadAll();
    } else {
      setStatusBanner(String(json?.detail || `删除能力 ${capId} 失败`));
    }
  };

  const handleDeleteCapabilityVersion = async (capId: string, version: string, wasPublished: boolean) => {
    const res = await apiFetch(
      `/api/v1/master/admin/capabilities/${capId}/versions/${encodeURIComponent(version)}`,
      { method: 'DELETE' }
    );
    const json = await res.json().catch(() => ({}));
    if (res.ok) {
      setConfirmDeleteCapVerKey(null);
      setStatusBanner(
        wasPublished
          ? `已下架并删除版本 v${version}，客户端现在可按 v${version} 重新上传`
          : `已删除版本 v${version}，客户端可重新上传该版本`
      );
      loadAll();
    } else {
      setStatusBanner(String(json?.detail || `删除版本 v${version} 失败`));
    }
  };

  if (authChecking && authRequired) {
    return (
      <div className="p-8 rounded-2xl border border-[var(--border-subtle)] bg-[var(--card-bg)] text-center text-xs text-[var(--fg-secondary)]">
        正在校验主控管理权限...
      </div>
    );
  }

  if (authRequired) {
    return (
      <div className="max-w-md mx-auto my-8 p-6 rounded-2xl border border-[var(--border-subtle)] bg-[var(--card-bg)] space-y-4 shadow-xl">
        <div className="flex items-center gap-2.5 border-b border-[var(--border-subtle)] pb-3">
          <div className="w-8 h-8 rounded-xl bg-emerald-500/15 border border-emerald-500/30 flex items-center justify-center text-emerald-400">
            <KeyRound className="w-4 h-4" />
          </div>
          <div>
            <h3 className="text-sm font-semibold text-[var(--fg-primary)]">主控管理员密钥登录</h3>
            <p className="text-[11px] text-[var(--fg-secondary)]">
              输入 Linux 主控端配置的 MASTER_ADMIN_TOKEN 后即可管理节点、审批与发布能力
            </p>
          </div>
        </div>

        <form onSubmit={handleAdminLogin} className="space-y-3 text-xs">
          <div className="space-y-1.5">
            <label className="block font-medium text-[var(--fg-secondary)]">
              主控管理密钥 (MASTER_ADMIN_TOKEN)
            </label>
            <div className="relative">
              <input
                type={showAdminToken ? 'text' : 'password'}
                required
                value={adminTokenInput}
                onChange={(e) => setAdminTokenInput(e.target.value)}
                placeholder="粘贴 MASTER_ADMIN_TOKEN..."
                className="w-full px-3 py-2 pr-9 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)] text-[var(--fg-primary)] font-mono"
              />
              <button
                type="button"
                onClick={() => setShowAdminToken((v) => !v)}
                className="absolute right-2.5 top-2 text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
                title={showAdminToken ? '隐藏密钥' : '显示密钥'}
              >
                {showAdminToken ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
              </button>
            </div>
          </div>

          {authError && (
            <div className="p-2.5 rounded-xl border border-rose-500/40 bg-rose-500/10 text-rose-400 text-[11px]">
              {authError}
            </div>
          )}

          <button
            type="submit"
            disabled={loading}
            className="w-full py-2 rounded-xl bg-emerald-600 hover:bg-emerald-500 disabled:opacity-50 text-white font-semibold transition-colors"
          >
            {loading ? '正在校验密钥...' : '验证并进入主控审批台'}
          </button>
        </form>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {/* 子页签切换栏 */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1.5">
          {[
            { id: 'nodes', label: '节点许可与熔断', icon: <Server className="w-3.5 h-3.5" /> },
            { id: 'gates', label: '市场准入与授权审批', icon: <ShieldCheck className="w-3.5 h-3.5" /> },
            { id: 'capabilities', label: '多版本能力发布中心', icon: <PackageCheck className="w-3.5 h-3.5" /> },
            { id: 'runbooks', label: 'Runbook & SSH 运维', icon: <Play className="w-3.5 h-3.5" /> },
            { id: 'audit', label: '安全审计与风控', icon: <Ban className="w-3.5 h-3.5" /> },
            { id: 'retro', label: '复盘优化待办箱', icon: <Rocket className="w-3.5 h-3.5" /> },
          ].map((tab) => (
            <button
              key={tab.id}
              type="button"
              onClick={() => setSubTab(tab.id as AdminSubTab)}
              className={`px-3 py-1.5 rounded-xl text-xs font-medium flex items-center gap-1.5 border transition-colors ${
                subTab === tab.id
                  ? 'bg-[var(--fg-primary)] text-[var(--bg-primary)] border-transparent'
                  : 'border-[var(--border-subtle)] bg-[var(--card-bg)] text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]'
              }`}
            >
              {tab.icon}
              <span>{tab.label}</span>
            </button>
          ))}
        </div>

        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={() => window.dispatchEvent(new CustomEvent('agenthub:open-master-screen'))}
            className="px-3 py-1.5 rounded-xl bg-cyan-500/15 hover:bg-cyan-500/25 border border-cyan-500/35 text-cyan-600 dark:text-cyan-300 text-xs font-semibold flex items-center gap-1.5 transition-colors"
            title="切换至主控端独立全屏全局态势大屏（支持 #master-screen 直达投屏）"
          >
            <Monitor className="w-3.5 h-3.5" />
            <span>全局态势大屏</span>
          </button>
          {(authActor === 'remote_master_admin' || Boolean(getMasterAdminToken())) && (
            <button
              type="button"
              onClick={handleAdminLogout}
              className="px-2.5 py-1.5 rounded-xl border border-rose-500/30 text-rose-400 text-xs flex items-center gap-1 hover:bg-rose-500/10"
              title="清除已保存的远程管理密钥"
            >
              <LogOut className="w-3.5 h-3.5" />
              <span>退出登录</span>
            </button>
          )}
          <button
            type="button"
            onClick={loadAll}
            className="px-2.5 py-1.5 rounded-xl border border-[var(--border-subtle)] text-xs flex items-center gap-1 hover:bg-[var(--surface-hover)]"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
            <span>刷新</span>
          </button>
        </div>
      </div>

      {statusBanner && (
        <div className="px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--card-bg)] text-xs text-[var(--fg-secondary)]">
          {statusBanner}
        </div>
      )}

      {/* 1. 节点许可与熔断 */}
      {subTab === 'nodes' && (
        <div className="space-y-4">
          <form
            onSubmit={handleCreateNode}
            className="p-4 rounded-2xl border border-[var(--border-subtle)] bg-[var(--card-bg)] grid grid-cols-1 md:grid-cols-6 gap-2.5 text-xs"
          >
            <input
              type="text"
              required
              value={nodeName}
              onChange={(e) => setNodeName(e.target.value)}
              placeholder="节点名称（如 江苏击剑协会端）"
              className="px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)]"
            />
            <input
              type="text"
              value={orgName}
              onChange={(e) => setOrgName(e.target.value)}
              placeholder="所属单位（选填）"
              className="px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)]"
            />
            <select
              value={boundRole}
              onChange={(e) => setBoundRole(e.target.value)}
              className="px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)]"
            >
              <option value="province_admin">province_admin（省级）</option>
              <option value="club_admin">club_admin（俱乐部）</option>
              <option value="end_user">end_user（个人）</option>
              <option value="hq_admin">hq_admin（总部）</option>
              <option value="guest">guest（访客）</option>
            </select>
            <input
              type="text"
              value={boundScope}
              onChange={(e) => setBoundScope(e.target.value)}
              placeholder="作用域（region_code=310000）"
              className="px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)] font-mono"
            />
            <div className="flex items-center gap-1.5 px-2.5 py-1 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)]">
              <span className="text-[11px] text-[var(--fg-secondary)] shrink-0">租约(h)</span>
              <input
                type="number"
                min={24}
                max={720}
                value={leaseTtlHoursInput}
                onChange={(e) => setLeaseTtlHoursInput(e.target.value)}
                title="离线租约有效期（24-720 小时，默认 72）"
                className="w-full bg-transparent font-mono focus:outline-none"
              />
            </div>
            <button
              type="submit"
              className="px-3 py-1.5 rounded-xl bg-[var(--fg-primary)] text-[var(--bg-primary)] font-semibold flex items-center justify-center gap-1"
            >
              <Plus className="w-3.5 h-3.5" />
              <span>签发激活码</span>
            </button>
          </form>

          {issuedToken && (
            <div className="p-3 rounded-xl border border-emerald-500/40 bg-emerald-500/10 text-xs flex items-center justify-between gap-2">
              <div className="font-mono break-all">
                一次性激活码（24h 有效）：<span className="font-semibold">{issuedToken}</span>
              </div>
              <button
                type="button"
                onClick={() => navigator.clipboard?.writeText(issuedToken)}
                className="px-2.5 py-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--card-bg)] flex items-center gap-1 shrink-0"
              >
                <Copy className="w-3 h-3" />
                <span>复制</span>
              </button>
            </div>
          )}

          {reissuedTokenInfo && (
            <div className="p-3 rounded-xl border border-sky-500/40 bg-sky-500/10 text-xs flex flex-wrap items-center justify-between gap-2">
              <div className="space-y-0.5 min-w-0">
                <div className="font-semibold text-sky-600 dark:text-sky-300">
                  节点「{reissuedTokenInfo.nodeName}」({reissuedTokenInfo.nodeId}) 重绑绑定码（24h 有效 · 核销即焚）
                </div>
                <div className="font-mono break-all">
                  {reissuedTokenInfo.token}
                </div>
                <div className="text-[10px] text-[var(--fg-secondary)]">
                  在目标客户端点击「重绑 / 切换主控」输入此绑定码即可无损保留已批权限及本地已下载资产。
                </div>
              </div>
              <div className="flex items-center gap-1.5 shrink-0">
                <button
                  type="button"
                  onClick={() => navigator.clipboard?.writeText(reissuedTokenInfo.token)}
                  className="px-2.5 py-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--card-bg)] flex items-center gap-1"
                >
                  <Copy className="w-3 h-3" />
                  <span>复制绑定码</span>
                </button>
                <button
                  type="button"
                  onClick={() => setReissuedTokenInfo(null)}
                  className="px-2 py-1 rounded-lg border border-[var(--border-subtle)] text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
                >
                  关闭
                </button>
              </div>
            </div>
          )}

          <div className="space-y-2">
            {nodes.map((n) => (
              <div
                key={n.node_id}
                className="p-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--card-bg)] flex flex-wrap items-center justify-between gap-3 text-xs"
              >
                <div className="space-y-0.5">
                  <div className="font-semibold flex items-center gap-2">
                    <span>{n.node_name}</span>
                    <span className="px-1.5 py-0.5 rounded bg-[var(--bg-primary)] border border-[var(--border-subtle)] font-mono text-[10px]">
                      {n.status}
                    </span>
                    <span className="px-1.5 py-0.5 rounded bg-[var(--bg-primary)] border border-[var(--border-subtle)] font-mono text-[10px]">
                      市场:{n.market_access_status}
                    </span>
                  </div>
                  <div className="text-[11px] text-[var(--fg-secondary)] font-mono">
                    {n.node_id} · {n.bound_role} · 租约 {n.lease_ttl_hours || 72}h · v{n.policy_version}
                  </div>
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() => openEditNodeModal(n)}
                    className="px-2.5 py-1 rounded-lg border border-[var(--border-subtle)] text-[var(--fg-secondary)] hover:text-[var(--fg-primary)] hover:bg-[var(--surface-hover)] flex items-center gap-1"
                    title="在线修改节点名称、角色、作用域、目录范围与租约时长（保留全部授权）"
                  >
                    <Pencil className="w-3 h-3" />
                    <span>编辑配置</span>
                  </button>
                  {n.status !== 'REVOKED' && (
                    <button
                      type="button"
                      onClick={() => handleReissueNodeToken(n)}
                      className="px-2.5 py-1 rounded-lg border border-sky-500/40 text-sky-600 dark:text-sky-400 hover:bg-sky-500/10 flex items-center gap-1"
                      title="为当前节点重新生成 24 小时一次性绑定码，重绑时保留既定授权与已下载能力"
                    >
                      <KeyRound className="w-3 h-3" />
                      <span>生成绑定码</span>
                    </button>
                  )}
                  {n.status === 'ACTIVE' && (
                    <>
                      <button
                        type="button"
                        onClick={() =>
                          handleTogglePublisherRole(
                            n,
                            !(Number(n.can_publish_market || 0) === 1),
                            Number(n.auto_publish_market || 0) === 1
                          )
                        }
                        className={`px-2.5 py-1 rounded-lg border text-[11px] transition-colors ${
                          Number(n.can_publish_market || 0) === 1
                            ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-500'
                            : 'border-[var(--border-subtle)] text-[var(--fg-secondary)] hover:bg-[var(--surface-hover)]'
                        }`}
                      >
                        {Number(n.can_publish_market || 0) === 1 ? '已授上架权' : '允许开发上架'}
                      </button>
                      {Number(n.can_publish_market || 0) === 1 && (
                        <button
                          type="button"
                          onClick={() =>
                            handleTogglePublisherRole(
                              n,
                              true,
                              !(Number(n.auto_publish_market || 0) === 1)
                            )
                          }
                          className={`px-2.5 py-1 rounded-lg border text-[11px] transition-colors ${
                            Number(n.auto_publish_market || 0) === 1
                              ? 'border-indigo-500/40 bg-indigo-500/10 text-indigo-400'
                              : 'border-[var(--border-subtle)] text-[var(--fg-secondary)] hover:bg-[var(--surface-hover)]'
                          }`}
                        >
                          {Number(n.auto_publish_market || 0) === 1 ? '直通上架白名单' : '仅传草稿'}
                        </button>
                      )}
                      <button
                        type="button"
                        onClick={() => handleKillSwitch(n.node_id, 'SUSPEND')}
                        className="px-2.5 py-1 rounded-lg border border-amber-500/40 text-amber-500 hover:bg-amber-500/10"
                      >
                        暂停
                      </button>
                      <button
                        type="button"
                        onClick={() => handleKillSwitch(n.node_id, 'REVOKE')}
                        className="px-2.5 py-1 rounded-lg border border-rose-500/40 text-rose-500 hover:bg-rose-500/10 flex items-center gap-1"
                      >
                        <Ban className="w-3 h-3" />
                        <span>吊销熔断</span>
                      </button>
                    </>
                  )}

                  {n.status === 'SUSPENDED' && (
                    <>
                      <button
                        type="button"
                        onClick={() => handleKillSwitch(n.node_id, 'RESTORE')}
                        className="px-2.5 py-1 rounded-lg border border-[var(--border-subtle)] hover:bg-[var(--surface-hover)]"
                      >
                        恢复节点
                      </button>
                      <button
                        type="button"
                        onClick={() => handleKillSwitch(n.node_id, 'REVOKE')}
                        className="px-2.5 py-1 rounded-lg border border-rose-500/40 text-rose-500 hover:bg-rose-500/10 flex items-center gap-1"
                      >
                        <Ban className="w-3 h-3" />
                        <span>吊销熔断</span>
                      </button>
                    </>
                  )}

                  {n.status === 'REVOKED' && (
                    <button
                      type="button"
                      onClick={() => handleKillSwitch(n.node_id, 'RESTORE')}
                      className="px-2.5 py-1 rounded-lg border border-[var(--border-subtle)] hover:bg-[var(--surface-hover)]"
                    >
                      恢复节点
                    </button>
                  )}

                  {(n.status === 'PENDING_ACTIVATE' || n.status === 'REVOKED') && (
                    confirmDeleteNodeId === n.node_id ? (
                      <div className="flex items-center gap-1">
                        <button
                          type="button"
                          onClick={() => handleDeleteNode(n.node_id)}
                          className="px-2.5 py-1 rounded-lg bg-rose-600 hover:bg-rose-500 text-white font-medium"
                        >
                          确认删除
                        </button>
                        <button
                          type="button"
                          onClick={() => setConfirmDeleteNodeId(null)}
                          className="px-2 py-1 rounded-lg border border-[var(--border-subtle)] hover:bg-[var(--surface-hover)]"
                        >
                          取消
                        </button>
                      </div>
                    ) : (
                      <button
                        type="button"
                        onClick={() => setConfirmDeleteNodeId(n.node_id)}
                        className="px-2.5 py-1 rounded-lg border border-rose-500/40 text-rose-500 hover:bg-rose-500/10 flex items-center gap-1"
                      >
                        <Trash2 className="w-3 h-3" />
                        <span>删除</span>
                      </button>
                    )
                  )}
                </div>
              </div>
            ))}
          </div>

          {editingNode && (
            <div className="fixed inset-0 z-50 bg-black/45 dark:bg-black/75 flex items-center justify-center p-4">
              <form
                onSubmit={handleSaveNodeConfig}
                className="w-full max-w-lg rounded-2xl border border-[var(--border-subtle)] bg-[var(--card-bg)] bg-surface-modal text-[var(--fg-primary)] shadow-2xl p-5 space-y-3 text-xs"
                style={{ opacity: 1 }}
              >
                <div className="flex items-center justify-between border-b border-[var(--border-subtle)] pb-2.5">
                  <div>
                    <div className="text-sm font-semibold">编辑节点配置 · {editingNode.node_name}</div>
                    <div className="text-[11px] text-[var(--fg-secondary)] font-mono">{editingNode.node_id}</div>
                  </div>
                  <button
                    type="button"
                    onClick={() => setEditingNode(null)}
                    className="px-2 py-1 rounded-lg border border-[var(--border-subtle)] text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
                  >
                    关闭
                  </button>
                </div>

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                  <div className="space-y-1">
                    <label className="text-[11px] text-[var(--fg-secondary)]">节点名称</label>
                    <input
                      type="text"
                      required
                      value={editNodeName}
                      onChange={(e) => setEditNodeName(e.target.value)}
                      className="w-full px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)]"
                    />
                  </div>
                  <div className="space-y-1">
                    <label className="text-[11px] text-[var(--fg-secondary)]">所属单位</label>
                    <input
                      type="text"
                      value={editOrgName}
                      onChange={(e) => setEditOrgName(e.target.value)}
                      className="w-full px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)]"
                    />
                  </div>
                  <div className="space-y-1">
                    <label className="text-[11px] text-[var(--fg-secondary)]">绑定角色</label>
                    <select
                      value={editBoundRole}
                      onChange={(e) => setEditBoundRole(e.target.value)}
                      className="w-full px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)]"
                    >
                      <option value="province_admin">province_admin（省级）</option>
                      <option value="club_admin">club_admin（俱乐部）</option>
                      <option value="end_user">end_user（个人）</option>
                      <option value="hq_admin">hq_admin（总部）</option>
                      <option value="ops_admin">ops_admin（运维）</option>
                      <option value="guest">guest（访客）</option>
                    </select>
                  </div>
                  <div className="space-y-1">
                    <label className="text-[11px] text-[var(--fg-secondary)]">离线租约时长（24–720 小时）</label>
                    <input
                      type="number"
                      min={24}
                      max={720}
                      required
                      value={editLeaseHours}
                      onChange={(e) => setEditLeaseHours(e.target.value)}
                      className="w-full px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)] font-mono"
                    />
                  </div>
                  <div className="space-y-1">
                    <label className="text-[11px] text-[var(--fg-secondary)]">数据作用域 (bound_scope)</label>
                    <input
                      type="text"
                      value={editBoundScope}
                      onChange={(e) => setEditBoundScope(e.target.value)}
                      placeholder="region_code=310000"
                      className="w-full px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)] font-mono"
                    />
                  </div>
                  <div className="space-y-1">
                    <label className="text-[11px] text-[var(--fg-secondary)]">市场可见域（逗号分隔）</label>
                    <input
                      type="text"
                      value={editCatalogScope}
                      onChange={(e) => setEditCatalogScope(e.target.value)}
                      placeholder="general, fencing"
                      className="w-full px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)] font-mono"
                    />
                  </div>
                </div>

                <div className="space-y-1">
                  <label className="text-[11px] text-[var(--fg-secondary)]">
                    重设市场准入有效天数（留空则保持原到期时间不变）
                  </label>
                  <input
                    type="number"
                    min={1}
                    max={3650}
                    value={editExpiresDays}
                    onChange={(e) => setEditExpiresDays(e.target.value)}
                    placeholder="留空不更改原有准入到期时间"
                    className="w-full px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)] font-mono"
                  />
                </div>

                <div className="flex flex-wrap items-center gap-4 pt-1">
                  <label className="inline-flex items-center gap-1.5 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={editCanPublish}
                      onChange={(e) => {
                        setEditCanPublish(e.target.checked);
                        if (!e.target.checked) setEditAutoPublish(false);
                      }}
                    />
                    <span>允许向主控开发上架能力</span>
                  </label>
                  {editCanPublish && (
                    <label className="inline-flex items-center gap-1.5 cursor-pointer">
                      <input
                        type="checkbox"
                        checked={editAutoPublish}
                        onChange={(e) => setEditAutoPublish(e.target.checked)}
                      />
                      <span>直通上架白名单</span>
                    </label>
                  )}
                </div>

                <div className="flex items-center justify-end gap-2 pt-2 border-t border-[var(--border-subtle)]">
                  <button
                    type="button"
                    onClick={() => setEditingNode(null)}
                    className="px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] hover:bg-[var(--surface-hover)]"
                  >
                    取消
                  </button>
                  <button
                    type="submit"
                    disabled={savingNodeEdit}
                    className="px-4 py-1.5 rounded-xl bg-[var(--fg-primary)] text-[var(--bg-primary)] font-semibold disabled:opacity-50"
                  >
                    {savingNodeEdit ? '保存中...' : '保存并递增策略版本'}
                  </button>
                </div>
              </form>
            </div>
          )}
        </div>
      )}

      {/* 2. 市场准入与授权审批 */}
      {subTab === 'gates' && (
        <div className="space-y-4 text-xs">
          <div className="space-y-2">
            <h4 className="font-semibold text-[var(--fg-secondary)]">第一道门：能力市场准入待审队列</h4>
            {marketReqs.length === 0 ? (
              <div className="p-3 rounded-xl border border-[var(--border-subtle)] text-[var(--fg-secondary)]">
                暂无市场准入申请
              </div>
            ) : (
              marketReqs.map((req) => (
                <div
                  key={req.request_id}
                  className="p-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--card-bg)] flex flex-wrap items-center justify-between gap-2"
                >
                  <div>
                    <div className="font-semibold flex items-center gap-2">
                      <span className="font-mono">{req.node_id}</span>
                      <span className="px-1.5 py-0.5 rounded border border-[var(--border-subtle)] text-[10px]">
                        {req.status}
                      </span>
                      <span className="text-[11px] text-[var(--fg-secondary)]">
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
                        onClick={() => handleReviewMarket(req.request_id, true)}
                        className="px-2.5 py-1 rounded-lg bg-emerald-600 text-white flex items-center gap-1"
                      >
                        <CheckCircle2 className="w-3.5 h-3.5" />
                        <span>批准入场</span>
                      </button>
                      <button
                        type="button"
                        onClick={() => handleReviewMarket(req.request_id, false)}
                        className="px-2.5 py-1 rounded-lg border border-rose-500/40 text-rose-500 flex items-center gap-1"
                      >
                        <XCircle className="w-3.5 h-3.5" />
                        <span>驳回</span>
                      </button>
                    </div>
                  )}
                </div>
              ))
            )}
          </div>

          <div className="space-y-2">
            <h4 className="font-semibold text-[var(--fg-secondary)]">第二道门：节点单项能力调用申请</h4>
            {entitlements.length === 0 ? (
              <div className="p-3 rounded-xl border border-[var(--border-subtle)] text-[var(--fg-secondary)]">
                暂无能力授权申请
              </div>
            ) : (
              entitlements.map((ent) => (
                <div
                  key={ent.id}
                  className="p-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--card-bg)] flex flex-wrap items-center justify-between gap-2"
                >
                  <div>
                    <div className="font-semibold">
                      {ent.cap_name || ent.cap_id} ({ent.cap_type || 'cap'}) ·{' '}
                      <span className="font-mono text-[11px]">{ent.node_id}</span>
                    </div>
                    <div className="text-[11px] text-[var(--fg-secondary)]">
                      状态：{ent.status} · 版本：v{ent.granted_version} · 说明：{ent.apply_reason || '无'}
                    </div>
                  </div>
                  {ent.status === 'PENDING' ? (
                    <div className="flex items-center gap-1.5">
                      <button
                        type="button"
                        onClick={() => handleReviewEntitlement(ent.id, true)}
                        className="px-2.5 py-1 rounded-lg bg-emerald-600 text-white"
                      >
                        批准授权
                      </button>
                      <button
                        type="button"
                        onClick={() => handleReviewEntitlement(ent.id, false)}
                        className="px-2.5 py-1 rounded-lg border border-rose-500/40 text-rose-500"
                      >
                        拒绝
                      </button>
                    </div>
                  ) : ent.status === 'ACTIVE' ? (
                    <button
                      type="button"
                      onClick={() => handleForceUninstallEntitlement(ent)}
                      className="px-2.5 py-1 rounded-lg border border-rose-500/50 bg-rose-500/10 text-rose-500 hover:bg-rose-500/20 font-medium"
                      title="吊销授权并通知客户端彻底卸载此能力"
                    >
                      强制卸载
                    </button>
                  ) : null}
                </div>
              ))
            )}
          </div>
        </div>
      )}

      {/* 3. 多版本能力发布中心 */}
      {subTab === 'capabilities' && (
        <div className="space-y-4 text-xs">
          <form
            onSubmit={handleCreateCapability}
            className="p-4 rounded-2xl border border-[var(--border-subtle)] bg-[var(--card-bg)] grid grid-cols-1 md:grid-cols-5 gap-2.5"
          >
            <select
              value={capType}
              onChange={(e) => setCapType(e.target.value)}
              className="px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)]"
            >
              <option value="schema">schema（数据结构）</option>
              <option value="kb">kb（知识库）</option>
              <option value="wiki">wiki（百科空间）</option>
              <option value="expert">expert（数字专家）</option>
              <option value="skill">skill（主技能）</option>
              <option value="mcp">mcp（MCP 服务）</option>
            </select>
            <input
              type="text"
              required
              value={capName}
              onChange={(e) => setCapName(e.target.value)}
              placeholder="能力名称"
              className="px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)]"
            />
            <input
              type="text"
              value={capDomain}
              onChange={(e) => setCapDomain(e.target.value)}
              placeholder="领域（general/fencing）"
              className="px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)]"
            />
            <input
              type="text"
              value={capVersion}
              onChange={(e) => setCapVersion(e.target.value)}
              placeholder="版本号（1.0.0）"
              className="px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)] font-mono"
            />
            <button
              type="submit"
              className="px-3 py-1.5 rounded-xl bg-[var(--fg-primary)] text-[var(--bg-primary)] font-semibold flex items-center justify-center gap-1"
            >
              <Plus className="w-3.5 h-3.5" />
              <span>新建草稿</span>
            </button>
          </form>

          <div className="space-y-2.5">
            {capabilities.map((cap) => (
              <div
                key={cap.cap_id}
                className="p-3.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--card-bg)] space-y-2"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="font-semibold flex items-center gap-2">
                    <span>{cap.name}</span>
                    <span className="px-1.5 py-0.5 rounded border border-[var(--border-subtle)] font-mono text-[10px]">
                      {cap.cap_type}
                    </span>
                    <span className="text-[11px] text-[var(--fg-secondary)]">域：{cap.domain}</span>
                  </div>
                  <div className="font-mono text-[11px] text-[var(--fg-secondary)] flex flex-wrap items-center gap-2">
                    {cap.stats && (
                      <span>
                        授权:{cap.stats.active_grants} · 下载:{cap.stats.download_count} · 调用:{cap.stats.invocation_count} · 反馈:{cap.stats.open_feedbacks}
                      </span>
                    )}
                    <span>
                      线上：{cap.published_version ? `v${cap.published_version}` : '未发布'}
                    </span>
                    {confirmDeleteCapId === cap.cap_id ? (
                      <span className="inline-flex items-center gap-1 font-sans">
                        <button
                          type="button"
                          onClick={() => handleDeleteCapability(cap.cap_id, cap.name)}
                          className="px-2 py-0.5 rounded bg-rose-600 hover:bg-rose-500 text-white font-medium text-[11px]"
                        >
                          确认彻底删除
                        </button>
                        <button
                          type="button"
                          onClick={() => setConfirmDeleteCapId(null)}
                          className="px-2 py-0.5 rounded border border-[var(--border-subtle)] hover:bg-[var(--surface-hover)] text-[11px]"
                        >
                          取消
                        </button>
                      </span>
                    ) : (
                      <button
                        type="button"
                        onClick={() => setConfirmDeleteCapId(cap.cap_id)}
                        title="删除整个能力及其全部版本、授权与磁盘包（任意状态均可删除，删后客户端可重新上传）"
                        className="px-2 py-0.5 rounded border border-rose-500/40 text-rose-500 hover:bg-rose-500/10 flex items-center gap-1 font-sans text-[11px]"
                      >
                        <Trash2 className="w-3 h-3" />
                        <span>删除能力</span>
                      </button>
                    )}
                  </div>
                </div>

                <div className="space-y-1.5 pt-1 border-t border-[var(--border-subtle)]">
                  {(cap.versions || []).map((v) => {
                    const issues = parseTestReportIssues(v.test_report_json);
                    const verKey = `${cap.cap_id}:::${v.version}`;
                    const isPublishedVer =
                      v.status === 'PUBLISHED' || v.version === cap.published_version;
                    return (
                      <div key={v.version_id} className="space-y-1">
                        <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
                          <div className="font-mono flex items-center gap-2">
                            <span>v{v.version}</span>
                            <span className="px-1.5 py-0.5 rounded bg-[var(--bg-primary)] border border-[var(--border-subtle)]">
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
                                  : '待测试'}
                            </span>
                          </div>
                          <div className="flex items-center gap-1.5">
                            <button
                              type="button"
                              onClick={() => handleTestVersion(cap.cap_id, v.version)}
                              className="px-2 py-0.5 rounded border border-[var(--border-subtle)] hover:bg-[var(--surface-hover)] flex items-center gap-1"
                            >
                              <Play className="w-3 h-3" />
                              <span>Test Gate</span>
                            </button>
                            {v.test_passed === 1 && v.version !== cap.published_version && (
                              <button
                                type="button"
                                onClick={() => handlePublishVersion(cap.cap_id, v.version)}
                                className="px-2 py-0.5 rounded bg-[var(--fg-primary)] text-[var(--bg-primary)] font-medium flex items-center gap-1"
                              >
                                <Rocket className="w-3 h-3" />
                                <span>{cap.published_version ? '切换/回滚此版' : '发布上线'}</span>
                              </button>
                            )}
                            {confirmDeleteCapVerKey === verKey ? (
                              <span className="inline-flex items-center gap-1">
                                <button
                                  type="button"
                                  onClick={() =>
                                    handleDeleteCapabilityVersion(cap.cap_id, v.version, isPublishedVer)
                                  }
                                  className="px-2 py-0.5 rounded bg-rose-600 hover:bg-rose-500 text-white font-medium"
                                >
                                  {isPublishedVer ? '确认下架并删除' : '确认删除'}
                                </button>
                                <button
                                  type="button"
                                  onClick={() => setConfirmDeleteCapVerKey(null)}
                                  className="px-1.5 py-0.5 rounded border border-[var(--border-subtle)] hover:bg-[var(--surface-hover)]"
                                >
                                  取消
                                </button>
                              </span>
                            ) : (
                              <button
                                type="button"
                                onClick={() => setConfirmDeleteCapVerKey(verKey)}
                                title={
                                  isPublishedVer
                                    ? '下架并删除此线上版本，以便客户端重传'
                                    : '删除此版本草稿，以便客户端重传'
                                }
                                className="px-2 py-0.5 rounded border border-rose-500/40 text-rose-500 hover:bg-rose-500/10 flex items-center gap-1"
                              >
                                <Trash2 className="w-3 h-3" />
                                <span>{isPublishedVer ? '下架删除' : '删除'}</span>
                              </button>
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
              </div>
            ))}
          </div>
        </div>
      )}

      {/* 4. Runbook 定时对账与远程 SSH 运维编排台 */}
      {subTab === 'runbooks' && <RunbookOpsPanel capabilities={capabilities} onUpdated={loadAll} />}

      {/* 5. 安全审计与风控熔断中心 */}
      {subTab === 'audit' && <SecurityAuditDashboard masterToken="" />}

      {/* 5. 复盘聚类优化待办箱 */}
      {subTab === 'retro' && <RetroInboxPanel masterToken="" onAdopted={loadAll} />}
    </div>
  );
}

