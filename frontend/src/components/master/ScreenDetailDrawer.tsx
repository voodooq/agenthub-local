'use client';

import React, { useState } from 'react';
import {
  AlertTriangle,
  Ban,
  CheckCircle2,
  Clock,
  Cpu,
  Lock,
  Play,
  ShieldAlert,
  ShieldCheck,
  X,
  XCircle,
} from 'lucide-react';
import { apiFetch } from '@/utils/apiClient';

export interface DashboardNodeItem {
  node_id: string;
  node_name: string;
  org_name: string;
  bound_role: string;
  bound_scope: Record<string, unknown>;
  status: string;
  live_state: 'online' | 'delayed' | 'offline' | 'pending' | 'suspended' | 'revoked';
  heartbeat_age_seconds: number | null;
  last_heartbeat_at: number | null;
  last_heartbeat_str: string;
  client_version: string;
  version_outdated: boolean;
  market_access_status: string;
  policy_version: number;
  can_publish_market: boolean;
  auto_publish_market: boolean;
  active_sessions_count: number;
  current_activity_type: string;
  active_cap_count: number;
  pending_cap_count: number;
  audit_24h_count: number;
  l3_24h_count: number;
  chain_broken_count: number;
  last_audit_seq: number;
  device_fingerprint_prefix: string;
  last_activity?: {
    title: string;
    timestamp: number;
    time_str: string;
    level: string;
  } | null;
}

export interface DashboardMessageItem {
  id: string;
  category: 'audit' | 'approval' | 'feedback' | 'publish';
  level: string;
  timestamp: number;
  time_str: string;
  node_id: string;
  node_name: string;
  title: string;
  summary: string;
  action_type: 'market_request' | 'entitlement' | null;
  action_target_id: string | null;
  actionable: boolean;
  detail: Record<string, unknown>;
}

export interface NodeEntitlementDetail {
  id: number;
  cap_id: string;
  cap_name?: string;
  cap_type?: string;
  granted_version: string;
  installed_version?: string;
  status: string;
  apply_reason?: string;
  updated_at?: number;
}

interface ScreenDetailDrawerProps {
  open: boolean;
  mode: 'message' | 'node' | null;
  message: DashboardMessageItem | null;
  node: DashboardNodeItem | null;
  nodeEntitlements: NodeEntitlementDetail[];
  nodeMessages: DashboardMessageItem[];
  loadingNodeDetail?: boolean;
  isControlUnlocked: boolean;
  onRequestUnlock: () => void;
  onClose: () => void;
  onActionCompleted: (notice: string) => void;
}

const ACTIVITY_LABELS: Record<string, string> = {
  idle: '空闲待命',
  chat_active: '实时对话中',
  task_running: '自主任务执行中',
  waiting_approval: '等待人工审批',
  scheduled_running: '定时任务运行中',
};

function formatHeartbeatAge(age: number | null): string {
  if (age === null || age === undefined) return '未上报';
  if (age < 60) return `${age}s 前`;
  if (age < 3600) return `${Math.floor(age / 60)}m 前`;
  return `${Math.floor(age / 3600)}h 前`;
}

/**
 * 主控全局态势大屏右侧详细内容检查抽屉：
 * 展示任意消息完整脱敏载荷或客户端全息细节；仅在解锁并校验 MASTER_ADMIN_TOKEN 后开放审批/熔断操作。
 */
export function ScreenDetailDrawer({
  open,
  mode,
  message,
  node,
  nodeEntitlements,
  nodeMessages,
  loadingNodeDetail = false,
  isControlUnlocked,
  onRequestUnlock,
  onClose,
  onActionCompleted,
}: ScreenDetailDrawerProps) {
  const [actionBusy, setActionBusy] = useState(false);
  const [actionNote, setActionNote] = useState('');
  const [actionError, setActionError] = useState('');

  if (!open || !mode) return null;

  const handleReviewApproval = async (approved: boolean) => {
    if (!message || !message.action_type || !message.action_target_id) return;
    setActionBusy(true);
    setActionError('');
    try {
      const endpoint =
        message.action_type === 'market_request'
          ? `/api/v1/master/admin/market/requests/${encodeURIComponent(message.action_target_id)}/review`
          : `/api/v1/master/admin/entitlements/${encodeURIComponent(message.action_target_id)}/review`;

      const body =
        message.action_type === 'market_request'
          ? { approved, note: actionNote.trim() || (approved ? '大屏确认通过' : '大屏驳回申请'), expires_days: 30 }
          : { approved, pin_version: false, expires_days: 90 };

      const res = await apiFetch(endpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      const json = await res.json().catch(() => ({}));
      if (!res.ok) {
        setActionError(String(json?.detail || '审批操作失败，请检查管理密钥状态'));
        return;
      }
      setActionNote('');
      onActionCompleted(approved ? '已批准该申请并下发最新策略' : '已驳回该申请');
    } catch (e) {
      setActionError(e instanceof Error ? e.message : '网络请求异常');
    } finally {
      setActionBusy(false);
    }
  };

  const handleForceUninstallEntitlement = async (ent: NodeEntitlementDetail) => {
    if (!isControlUnlocked) {
      onRequestUnlock();
      return;
    }
    const label = ent.cap_name || ent.cap_id;
    if (
      !confirm(
        `确定要强制卸载该节点上的能力「${label}」吗？\n客户端将在下次同步/心跳时彻底卸载该能力及其专属捆绑依赖。`
      )
    ) {
      return;
    }
    setActionBusy(true);
    setActionError('');
    try {
      const res = await apiFetch(`/api/v1/master/admin/entitlements/${ent.id}/revoke`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ reason: '态势大屏手动强制卸载' }),
      });
      const json = await res.json().catch(() => ({}));
      if (!res.ok) {
        setActionError(String(json?.detail || '强制卸载失败，请检查管理密钥状态'));
        return;
      }
      onActionCompleted(`已下发「${label}」强制卸载指令`);
    } catch (e) {
      setActionError(e instanceof Error ? e.message : '网络请求异常');
    } finally {
      setActionBusy(false);
    }
  };

  const handleKillSwitch = async (targetAction: 'SUSPEND' | 'RESTORE') => {
    if (!node) return;
    setActionBusy(true);
    setActionError('');
    try {
      const res = await apiFetch(
        `/api/v1/master/admin/nodes/${encodeURIComponent(node.node_id)}/kill-switch`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            action: targetAction,
            reason: actionNote.trim() || (targetAction === 'SUSPEND' ? '大屏紧急暂停' : '大屏恢复节点运行'),
          }),
        }
      );
      const json = await res.json().catch(() => ({}));
      if (!res.ok) {
        setActionError(String(json?.detail || '节点处置操作失败'));
        return;
      }
      setActionNote('');
      onActionCompleted(
        targetAction === 'SUSPEND'
          ? `节点 [${node.node_name}] 已触发暂停熔断`
          : `节点 [${node.node_name}] 已恢复正常运行`
      );
    } catch (e) {
      setActionError(e instanceof Error ? e.message : '网络请求异常');
    } finally {
      setActionBusy(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/60 backdrop-blur-[2px]">
      <div
        className="w-full max-w-lg h-full bg-[#0b101b]/95 border-l border-cyan-500/30 text-[#edf2f7] shadow-2xl flex flex-col overflow-hidden"
        role="dialog"
        aria-label="主控大屏详情检查抽屉"
      >
        {/* 顶栏 */}
        <div className="px-5 py-4 border-b border-slate-800/80 flex items-start justify-between gap-3">
          <div className="space-y-1 min-w-0">
            <div className="flex items-center gap-2">
              {mode === 'message' && message ? (
                <span
                  className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-semibold ${
                    message.level === 'L3'
                      ? 'bg-rose-500/15 text-rose-400 border border-rose-500/30'
                      : message.level === 'WARN'
                        ? 'bg-amber-500/15 text-amber-400 border border-amber-500/30'
                        : 'bg-cyan-500/15 text-cyan-300 border border-cyan-500/30'
                  }`}
                >
                  {message.level === 'L3' ? <ShieldAlert className="w-3 h-3" /> : <ShieldCheck className="w-3 h-3" />}
                  <span>
                    {message.category.toUpperCase()} · {message.level}
                  </span>
                </span>
              ) : (
                <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-semibold bg-emerald-500/15 text-emerald-400 border border-emerald-500/30">
                  <Cpu className="w-3 h-3" />
                  <span>客户端全息档案</span>
                </span>
              )}
              {!isControlUnlocked && (
                <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] bg-slate-800 text-slate-300 border border-slate-700">
                  <Lock className="w-2.5 h-2.5" />
                  <span>只读态</span>
                </span>
              )}
            </div>
            <h3 className="text-sm font-semibold text-white truncate">
              {mode === 'message' && message ? message.title : node?.node_name || '-'}
            </h3>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="关闭详情抽屉"
            className="p-1.5 rounded-lg text-slate-400 hover:text-white hover:bg-slate-800 transition-colors"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* 主体内容 */}
        <div className="flex-1 overflow-y-auto p-5 space-y-4 text-xs">
          {actionError && (
            <div className="p-2.5 rounded-xl border border-rose-500/40 bg-rose-500/10 text-rose-300 flex items-start gap-2">
              <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
              <span>{actionError}</span>
            </div>
          )}

          {mode === 'message' && message && (
            <>
              <div className="rounded-xl border border-slate-800 bg-[#0f1624] p-3.5 space-y-1.5">
                <div className="flex items-center justify-between text-slate-400">
                  <span>
                    来源客户端：<strong className="text-slate-100">{message.node_name}</strong>
                  </span>
                  <span className="font-mono text-[11px]">{message.time_str}</span>
                </div>
                <div className="font-mono text-[11px] text-cyan-400">node_id: {message.node_id}</div>
                <p className="text-slate-200 leading-relaxed pt-1">{message.summary}</p>
              </div>

              {typeof message.detail.sql_text === 'string' && message.detail.sql_text && (
                <div className="space-y-1.5">
                  <div className="text-[11px] font-semibold text-rose-400">拦截的 SQL 语句原文</div>
                  <pre className="p-3 rounded-xl bg-[#05080f] border border-rose-500/30 text-rose-200 font-mono text-[11px] whitespace-pre-wrap break-all">
                    {message.detail.sql_text}
                  </pre>
                </div>
              )}

              {typeof message.detail.apply_reason === 'string' && message.detail.apply_reason && (
                <div className="space-y-1.5">
                  <div className="text-[11px] font-semibold text-amber-400">申请理由全文</div>
                  <div className="p-3 rounded-xl bg-[#0f1624] border border-amber-500/30 text-slate-200 leading-relaxed">
                    {message.detail.apply_reason}
                  </div>
                </div>
              )}

              <div className="space-y-1.5">
                <div className="text-[11px] font-semibold text-slate-400">完整消息详细载荷 (JSON)</div>
                <pre className="p-3.5 rounded-xl bg-[#05080f] border border-slate-800 text-slate-300 font-mono text-[11px] leading-relaxed whitespace-pre-wrap break-words max-h-[360px] overflow-y-auto">
                  {JSON.stringify(message.detail, null, 2)}
                </pre>
              </div>

              {message.actionable && (
                <div className="rounded-xl border border-slate-800 bg-[#0f1624] p-3.5 space-y-3">
                  {!isControlUnlocked ? (
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-slate-400 text-[11px]">
                        当前处于「只读投屏态」，解锁管理密钥后可在此直接审批
                      </span>
                      <button
                        type="button"
                        onClick={onRequestUnlock}
                        className="px-3 py-1.5 rounded-lg border border-amber-500/40 bg-amber-500/15 text-amber-300 hover:bg-amber-500/25 font-medium shrink-0"
                      >
                        解锁管理审批
                      </button>
                    </div>
                  ) : (
                    <>
                      <input
                        type="text"
                        value={actionNote}
                        onChange={(e) => setActionNote(e.target.value)}
                        placeholder="可选填写审批备注（如：已核对设备与规则版本）"
                        className="w-full px-3 py-2 rounded-lg bg-[#05080f] border border-slate-700 text-slate-100 placeholder:text-slate-500"
                      />
                      <div className="flex items-center gap-2">
                        <button
                          type="button"
                          disabled={actionBusy}
                          onClick={() => handleReviewApproval(true)}
                          className="flex-1 py-2 rounded-lg bg-emerald-600 hover:bg-emerald-500 disabled:opacity-50 text-white font-semibold flex items-center justify-center gap-1.5"
                        >
                          <CheckCircle2 className="w-3.5 h-3.5" />
                          <span>批准通过</span>
                        </button>
                        <button
                          type="button"
                          disabled={actionBusy}
                          onClick={() => handleReviewApproval(false)}
                          className="flex-1 py-2 rounded-lg bg-rose-600/80 hover:bg-rose-600 disabled:opacity-50 text-white font-semibold flex items-center justify-center gap-1.5"
                        >
                          <XCircle className="w-3.5 h-3.5" />
                          <span>驳回申请</span>
                        </button>
                      </div>
                    </>
                  )}
                </div>
              )}
            </>
          )}

          {mode === 'node' && node && (
            <>
              <div className="grid grid-cols-2 gap-2.5 tabular-nums">
                <div className="p-3 rounded-xl bg-[#0f1624] border border-slate-800">
                  <div className="text-[11px] text-slate-400">客户端版本</div>
                  <div className="text-sm font-semibold text-white mt-0.5">
                    v{node.client_version}
                    {node.version_outdated && (
                      <span className="ml-1.5 text-[10px] text-amber-400">待升级</span>
                    )}
                  </div>
                </div>
                <div className="p-3 rounded-xl bg-[#0f1624] border border-slate-800">
                  <div className="text-[11px] text-slate-400">最近心跳</div>
                  <div className="text-sm font-semibold text-emerald-400 mt-0.5 flex items-center gap-1">
                    <Clock className="w-3.5 h-3.5" />
                    <span>{formatHeartbeatAge(node.heartbeat_age_seconds)}</span>
                  </div>
                </div>
                <div className="p-3 rounded-xl bg-[#0f1624] border border-slate-800">
                  <div className="text-[11px] text-slate-400">实时运行态（脱敏）</div>
                  <div className="text-sm font-semibold text-cyan-300 mt-0.5">
                    {ACTIVITY_LABELS[node.current_activity_type] || node.current_activity_type} ·{' '}
                    {node.active_sessions_count} 会话
                  </div>
                </div>
                <div className="p-3 rounded-xl bg-[#0f1624] border border-slate-800">
                  <div className="text-[11px] text-slate-400">门禁 / 策略 / 告警</div>
                  <div className="text-sm font-semibold text-white mt-0.5">
                    {node.market_access_status} · v{node.policy_version} ·{' '}
                    <span className={node.l3_24h_count > 0 ? 'text-rose-400' : 'text-emerald-400'}>
                      L3:{node.l3_24h_count}
                    </span>
                  </div>
                </div>
              </div>

              <div className="p-3.5 rounded-xl bg-[#0f1624] border border-slate-800 space-y-1 text-[11px] text-slate-300">
                <div>节点 ID：<span className="font-mono text-cyan-300">{node.node_id}</span></div>
                <div>所属机构：{node.org_name || '-'} · 角色：{node.bound_role}</div>
                <div>硬件指纹：<span className="font-mono">{node.device_fingerprint_prefix || '尚未激活绑定'}</span></div>
                <div>上架权限：{node.can_publish_market ? (node.auto_publish_market ? '直通上架白名单' : '草稿提交权') : '仅消费授权'}</div>
              </div>

              {/* 管控动作：仅解锁后显示 */}
              {node.status !== 'REVOKED' && (
                <div className="p-3.5 rounded-xl bg-[#0f1624] border border-slate-800 space-y-2.5">
                  {!isControlUnlocked ? (
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-slate-400 text-[11px]">
                        「只读投屏态」已隐藏熔断与恢复按钮，解锁后可执行处置
                      </span>
                      <button
                        type="button"
                        onClick={onRequestUnlock}
                        className="px-3 py-1.5 rounded-lg border border-amber-500/40 bg-amber-500/15 text-amber-300 hover:bg-amber-500/25 font-medium shrink-0"
                      >
                        解锁管控
                      </button>
                    </div>
                  ) : (
                    <>
                      <input
                        type="text"
                        value={actionNote}
                        onChange={(e) => setActionNote(e.target.value)}
                        placeholder="输入暂停或恢复原因（写入审计账本）"
                        className="w-full px-3 py-2 rounded-lg bg-[#05080f] border border-slate-700 text-slate-100 placeholder:text-slate-500"
                      />
                      <div className="flex items-center gap-2">
                        {node.status === 'SUSPENDED' ? (
                          <button
                            type="button"
                            disabled={actionBusy}
                            onClick={() => handleKillSwitch('RESTORE')}
                            className="flex-1 py-2 rounded-lg bg-emerald-600 hover:bg-emerald-500 disabled:opacity-50 text-white font-semibold flex items-center justify-center gap-1.5"
                          >
                            <Play className="w-3.5 h-3.5" />
                            <span>恢复该节点运行</span>
                          </button>
                        ) : (
                          <button
                            type="button"
                            disabled={actionBusy}
                            onClick={() => handleKillSwitch('SUSPEND')}
                            className="flex-1 py-2 rounded-lg bg-rose-600/85 hover:bg-rose-600 disabled:opacity-50 text-white font-semibold flex items-center justify-center gap-1.5"
                          >
                            <Ban className="w-3.5 h-3.5" />
                            <span>紧急暂停 / 熔断节点</span>
                          </button>
                        )}
                      </div>
                    </>
                  )}
                </div>
              )}

              {/* 已授能力清单 */}
              <div className="space-y-2">
                <div className="text-[11px] font-semibold text-slate-400">
                  已授权/申请能力清单 ({nodeEntitlements.length})
                </div>
                {loadingNodeDetail ? (
                  <div className="text-[11px] text-slate-500">正在加载节点明细...</div>
                ) : nodeEntitlements.length === 0 ? (
                  <div className="p-3 rounded-xl border border-dashed border-slate-800 text-slate-500 text-[11px]">
                    暂无已授权能力记录
                  </div>
                ) : (
                  <div className="space-y-1.5">
                    {nodeEntitlements.map((ent) => (
                      <div
                        key={ent.id}
                        className="px-3 py-2 rounded-lg bg-[#0f1624] border border-slate-800 flex items-center justify-between gap-2"
                      >
                        <div className="min-w-0">
                          <div className="font-medium text-slate-100 truncate">
                            {ent.cap_name || ent.cap_id}
                          </div>
                          <div className="text-[10px] font-mono text-slate-400">
                            {ent.cap_type || 'cap'} · 授权 v{ent.granted_version}
                            {ent.installed_version ? ` · 已装 v${ent.installed_version}` : ''}
                          </div>
                        </div>
                        <div className="flex items-center gap-1.5 shrink-0">
                          {ent.status === 'ACTIVE' && (
                            <button
                              type="button"
                              disabled={actionBusy}
                              onClick={() => handleForceUninstallEntitlement(ent)}
                              className="px-2 py-0.5 rounded bg-rose-500/15 hover:bg-rose-500/25 border border-rose-500/40 text-rose-400 text-[10px] font-medium disabled:opacity-50"
                            >
                              强制卸载
                            </button>
                          )}
                          <span
                            className={`px-2 py-0.5 rounded-full text-[10px] font-semibold ${
                              ent.status === 'ACTIVE'
                                ? 'bg-emerald-500/15 text-emerald-400'
                                : ent.status === 'PENDING'
                                  ? 'bg-amber-500/15 text-amber-400'
                                  : 'bg-slate-700/60 text-slate-300'
                            }`}
                          >
                            {ent.status}
                          </span>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>

              {/* 该客户端最近消息 */}
              <div className="space-y-2">
                <div className="text-[11px] font-semibold text-slate-400">
                  该客户端最近上报消息 ({nodeMessages.length})
                </div>
                <pre className="p-3 rounded-xl bg-[#05080f] border border-slate-800 text-slate-300 font-mono text-[11px] leading-relaxed whitespace-pre-wrap break-words max-h-52 overflow-y-auto">
                  {nodeMessages.length > 0
                    ? nodeMessages
                        .slice(0, 12)
                        .map((m) => `[${m.time_str}] ${m.title}\n  └ ${m.summary}`)
                        .join('\n\n')
                    : '暂无近期上报消息'}
                </pre>
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
}

