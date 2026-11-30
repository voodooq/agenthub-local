'use client';

import React, { useState, useEffect, useCallback } from 'react';
import { ShieldCheck, Lock, Clock, RefreshCw, KeyRound, Send, CheckCircle2 } from 'lucide-react';
import { apiFetch, isLoopbackHostname } from '@/utils/apiClient';
import { EdgeActivationModal } from './EdgeActivationModal';
import { NodeGateAdminPanel } from '../master/NodeGateAdminPanel';

interface EdgeStatusData {
  connected: boolean;
  valid: boolean;
  lock_reason: string;
  node_id: string;
  policy_version: number;
  lease_remaining_seconds: number;
  identity_role: string;
  market_status: string;
  master_base_url: string;
  agenthub_role: string;
}

interface CatalogItem {
  cap_id: string;
  cap_type: string;
  name: string;
  domain: string;
  description: string;
  published_version: string;
  entitlement_status: string;
}

/**
 * 能力发布市场与零信任主控中枢视图（v1.8.0）
 */
export function CapabilityMarketView() {
  const [viewMode, setViewMode] = useState<'edge' | 'master'>(() =>
    !isLoopbackHostname() ? 'master' : 'edge'
  );
  const [edgeStatus, setEdgeStatus] = useState<EdgeStatusData | null>(null);
  const [catalog, setCatalog] = useState<CatalogItem[]>([]);
  const [applyReason, setApplyReason] = useState('');
  const [banner, setBanner] = useState('');
  const [showActivateModal, setShowActivateModal] = useState(false);
  const [busy, setBusy] = useState(false);

  const loadEdgeStatusAndCatalog = useCallback(async () => {
    setBusy(true);
    try {
      const hRes = await fetch('/api/v1/health').catch(() => null);
      if (hRes && hRes.ok) {
        const hJson = await hRes.json().catch(() => null);
        const role = String(hJson?.agenthub_role || '');
        if (role === 'master' || !isLoopbackHostname()) {
          setViewMode('master');
          if (!isLoopbackHostname()) {
            return;
          }
        }
      }
      const stRes = await apiFetch('/api/v1/edge/status');
      if (stRes.ok) {
        const stJson = await stRes.json();
        const st: EdgeStatusData = stJson.data;
        setEdgeStatus(st);
        if (st.connected && st.valid && st.market_status === 'APPROVED') {
          const catRes = await apiFetch('/api/v1/edge/market/catalog');
          if (catRes.ok) {
            setCatalog((await catRes.json()).data || []);
          }
        } else {
          setCatalog([]);
        }
      }
    } finally {
      setBusy(false);
    }
  }, []);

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
        setBanner(`策略同步完成（${json.action || 'NOOP'}）`);
        await loadEdgeStatusAndCatalog();
      } else {
        setBanner(String(json?.detail || '心跳同步失败'));
      }
    } finally {
      setBusy(false);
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
      setBanner(`已提交能力 ${capId} 授权申请`);
      loadEdgeStatusAndCatalog();
    }
  };

  const leaseHours = edgeStatus ? Math.floor((edgeStatus.lease_remaining_seconds || 0) / 3600) : 0;

  return (
    <div className="flex-1 h-full overflow-y-auto bg-[var(--bg-primary)] text-[var(--fg-primary)] p-5 md:p-7">
      <div className="max-w-5xl mx-auto space-y-5">
        {/* 顶栏 */}
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-subtle)] pb-4">
          <div className="flex items-center gap-2.5">
            <ShieldCheck className="w-5 h-5" />
            <div>
              <h1 className="text-base font-semibold">能力发布市场与零信任主控中枢</h1>
              <p className="text-xs text-[var(--fg-secondary)]">
                纯控制面签名许可 · 双阶段门禁 · 零业务流量中转
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <div className="inline-flex rounded-xl border border-[var(--border-subtle)] p-0.5 bg-[var(--card-bg)] text-xs">
              <button
                type="button"
                onClick={() => setViewMode('edge')}
                className={`px-3 py-1 rounded-lg font-medium ${
                  viewMode === 'edge'
                    ? 'bg-[var(--fg-primary)] text-[var(--bg-primary)]'
                    : 'text-[var(--fg-secondary)]'
                }`}
              >
                边缘能力市场
              </button>
              <button
                type="button"
                onClick={() => setViewMode('master')}
                className={`px-3 py-1 rounded-lg font-medium ${
                  viewMode === 'master'
                    ? 'bg-[var(--fg-primary)] text-[var(--bg-primary)]'
                    : 'text-[var(--fg-secondary)]'
                }`}
              >
                主控审批与发布台
              </button>
            </div>
          </div>
        </div>

        {banner && (
          <div className="px-3.5 py-2.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--card-bg)] text-xs">
            {banner}
          </div>
        )}

        {viewMode === 'master' ? (
          <NodeGateAdminPanel />
        ) : (
          <div className="space-y-4">
            {/* 节点租约与连接状态卡 */}
            <div className="p-4 rounded-2xl border border-[var(--border-subtle)] bg-[var(--card-bg)] flex flex-wrap items-center justify-between gap-3 text-xs">
              <div className="space-y-1">
                <div className="font-semibold flex items-center gap-2">
                  <span>{edgeStatus?.connected ? `已绑定节点：${edgeStatus.node_id}` : '尚未连接主控端'}</span>
                  {edgeStatus?.connected && (
                    <span className="px-2 py-0.5 rounded-full border border-[var(--border-subtle)] font-mono text-[10px]">
                      {edgeStatus.valid ? `租约有效 (${leaseHours}h)` : edgeStatus.lock_reason}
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
                    className="px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] hover:bg-[var(--surface-hover)] flex items-center gap-1.5"
                  >
                    <RefreshCw className={`w-3.5 h-3.5 ${busy ? 'animate-spin' : ''}`} />
                    <span>同步策略</span>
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
              <div className="p-6 rounded-2xl border border-rose-500/40 bg-rose-500/10 text-xs space-y-2">
                <div className="text-sm font-semibold text-rose-500">边缘安全门禁已锁定：{edgeStatus.lock_reason}</div>
                <p className="text-[var(--fg-secondary)]">
                  受管能力已触发 Fail-Closed 保护并清空内存凭据。请同步策略续租或联系管理员重置节点绑定。
                </p>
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
              <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                {catalog.length === 0 ? (
                  <div className="col-span-2 p-6 rounded-2xl border border-[var(--border-subtle)] bg-[var(--card-bg)] text-xs text-center text-[var(--fg-secondary)]">
                    当前可见域内暂无已通过测试发布的能力
                  </div>
                ) : (
                  catalog.map((item) => (
                    <div
                      key={item.cap_id}
                      className="p-4 rounded-2xl border border-[var(--border-subtle)] bg-[var(--card-bg)] flex flex-col justify-between gap-3 text-xs"
                    >
                      <div className="space-y-1">
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-semibold text-sm">{item.name}</span>
                          <span className="px-2 py-0.5 rounded border border-[var(--border-subtle)] font-mono text-[10px]">
                            {item.cap_type} · v{item.published_version}
                          </span>
                        </div>
                        <div className="text-[11px] text-[var(--fg-secondary)]">
                          领域：{item.domain} · {item.description || '已通过主控 Test Gate 校验'}
                        </div>
                      </div>
                      <div className="flex items-center justify-between pt-2 border-t border-[var(--border-subtle)]">
                        <span className="text-[11px] text-[var(--fg-secondary)]">
                          授权状态：{item.entitlement_status}
                        </span>
                        {item.entitlement_status === 'ACTIVE' ? (
                          <span className="text-emerald-500 font-medium flex items-center gap-1">
                            <CheckCircle2 className="w-3.5 h-3.5" />
                            <span>已授权</span>
                          </span>
                        ) : item.entitlement_status === 'PENDING' ? (
                          <span className="text-amber-500 font-medium">审批中</span>
                        ) : (
                          <button
                            type="button"
                            onClick={() => handleSubscribeCap(item.cap_id)}
                            className="px-3 py-1 rounded-lg bg-[var(--fg-primary)] text-[var(--bg-primary)] font-medium"
                          >
                            申请使用
                          </button>
                        )}
                      </div>
                    </div>
                  ))
                )}
              </div>
            )}
          </div>
        )}
      </div>

      <EdgeActivationModal
        isOpen={showActivateModal}
        initialMasterUrl={edgeStatus?.master_base_url || ''}
        lockReason={edgeStatus?.lock_reason || ''}
        onClose={() => setShowActivateModal(false)}
        onActivated={loadEdgeStatusAndCatalog}
      />
    </div>
  );
}

