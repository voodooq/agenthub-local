'use client';

import React, { useState } from 'react';
import {
  Check,
  Copy,
  Loader2,
  Pencil,
  Play,
  RefreshCw,
  Rocket,
  Trash2,
} from 'lucide-react';
import {
  extractPlaceholders,
  parseJsonObject,
  parseTestIssues,
  RunbookCapabilityItem,
  RunbookSpec,
} from './runbook-utils';

export interface RunbookListSectionProps {
  runbooks: RunbookCapabilityItem[];
  showRefreshButton: boolean;
  busyActionKey: string;
  copiedKey: string;
  onRefresh: () => void;
  onOpenTestExecute: (cap: RunbookCapabilityItem) => void;
  onCopyText: (key: string, text: string) => void;
  onTestAndPublish: (capId: string, version: string) => void;
  onRevise: (cap: RunbookCapabilityItem) => void;
  onDelete: (capId: string) => void;
}

/**
 * 已保存的托管 Runbook 运维剧本列表子组件
 */
export function RunbookListSection({
  runbooks,
  showRefreshButton,
  busyActionKey,
  copiedKey,
  onRefresh,
  onOpenTestExecute,
  onCopyText,
  onTestAndPublish,
  onRevise,
  onDelete,
}: RunbookListSectionProps) {
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);

  return (
    <div className="mt-4 space-y-2.5">
      <div className="flex items-center justify-between">
        <span className="font-semibold text-zinc-800 dark:text-zinc-200">
          已保存的托管运维剧本（{runbooks.length}）
        </span>
        {showRefreshButton && (
          <button
            type="button"
            onClick={onRefresh}
            className="inline-flex items-center gap-1 text-[11px] text-zinc-500 hover:text-zinc-800 dark:hover:text-zinc-200"
          >
            <RefreshCw className="h-3 w-3" />
            <span>刷新列表</span>
          </button>
        )}
      </div>

      {runbooks.length === 0 ? (
        <div className="rounded-lg border border-dashed border-zinc-300 p-4 text-center text-zinc-500 dark:border-zinc-700">
          暂无已保存的 Runbook 运维剧本，请使用下方配置向导创建第一条。
        </div>
      ) : (
        <div className="space-y-2.5">
          {runbooks.map((rb) => {
            const pubVer = rb.published_version;
            const latestDraft = rb.latest_draft_version;
            const activeVerObj =
              (rb.versions || []).find((v) => v.version === latestDraft) ||
              (rb.versions || []).find((v) => v.version === pubVer) ||
              rb.versions?.[0];
            const spec = parseJsonObject<RunbookSpec>(activeVerObj?.sanitized_meta_json);
            const tpl = spec?.ssh_ops_spec?.command_template || '';
            const phs = extractPlaceholders(tpl);
            const issues = parseTestIssues(activeVerObj?.test_report_json);
            const hasUnpublishedVer = Boolean(activeVerObj && activeVerObj.status !== 'PUBLISHED');
            const sampleArgs = phs.map((p) => `${p}=示例值`).join(' ');
            const imCmd = `/runbook ${rb.cap_id}${sampleArgs ? ` ${sampleArgs}` : ''}`;
            const vault = rb.vault_summary;

            return (
              <div
                key={rb.cap_id}
                className="rounded-xl border border-zinc-200 bg-zinc-50/70 p-3 dark:border-zinc-800 dark:bg-zinc-950/70"
              >
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div className="space-y-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="text-sm font-semibold text-zinc-900 dark:text-zinc-100">
                        {rb.name}
                      </span>
                      <span className="rounded border border-zinc-300 px-1.5 py-0.5 font-mono text-[10px] dark:border-zinc-700">
                        {rb.cap_id}
                      </span>
                      <span
                        className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${
                          spec?.risk_level === 'mutation'
                            ? 'bg-amber-500/15 text-amber-600 dark:text-amber-300'
                            : 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-300'
                        }`}
                      >
                        {spec?.risk_level === 'mutation' ? '高危变更 · 强制二次确认' : '只读巡检'}
                      </span>
                      <span className="rounded border border-zinc-300 px-1.5 py-0.5 font-mono text-[10px] dark:border-zinc-700">
                        {pubVer ? `线上 v${pubVer}` : '尚未发布'}
                        {latestDraft && latestDraft !== pubVer ? ` · 草稿 v${latestDraft}` : ''}
                      </span>
                    </div>

                    {vault?.has_secret && vault.host && (
                      <div className="flex flex-wrap items-center gap-2 font-mono text-[11px] text-zinc-600 dark:text-zinc-400">
                        <span>
                          目标：{vault.username}@{vault.host}:{vault.port || 22}
                        </span>
                        {vault.auth_mode === 'token_gateway' && (
                          <span className="rounded bg-sky-500/15 px-1.5 py-0.5 font-sans text-[10px] text-sky-600 dark:text-sky-300">
                            Token 无私钥网关
                          </span>
                        )}
                        {vault.host_key_fingerprint && (
                          <span className="text-[10px] opacity-80">
                            指纹 {vault.host_key_fingerprint}
                          </span>
                        )}
                      </div>
                    )}

                    {tpl && (
                      <div className="font-mono text-[11px] text-zinc-800 dark:text-zinc-200">
                        命令模板：
                        <code className="rounded bg-zinc-200/70 px-1.5 py-0.5 dark:bg-zinc-800">
                          {tpl}
                        </code>
                        {phs.length > 0 && (
                          <span className="ml-2 text-zinc-500">参数：{phs.join(', ')}</span>
                        )}
                      </div>
                    )}

                    {issues.length > 0 && (
                      <div className="text-[11px] text-rose-500">
                        最近 Test Gate 拦截：{issues.join('；')}
                      </div>
                    )}
                  </div>

                  <div className="flex flex-wrap items-center gap-1.5">
                    {spec?.runbook_kind === 'ssh_ops' && (
                      <button
                        type="button"
                        onClick={() => onOpenTestExecute(rb)}
                        className="inline-flex items-center gap-1 rounded-lg bg-zinc-900 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-zinc-800 dark:bg-zinc-100 dark:text-zinc-900"
                      >
                        <Play className="h-3 w-3" />
                        <span>测试 / 运行</span>
                      </button>
                    )}
                    {spec?.runbook_kind === 'ssh_ops' && (
                      <button
                        type="button"
                        onClick={() => onCopyText(`im:${rb.cap_id}`, imCmd)}
                        className="inline-flex items-center gap-1 rounded-lg border border-zinc-300 px-2 py-1 text-[11px] hover:bg-zinc-100 dark:border-zinc-700 dark:hover:bg-zinc-800"
                        title={`复制微信指令：${imCmd}`}
                      >
                        {copiedKey === `im:${rb.cap_id}` ? (
                          <Check className="h-3 w-3 text-emerald-500" />
                        ) : (
                          <Copy className="h-3 w-3" />
                        )}
                        <span>复制 IM 指令</span>
                      </button>
                    )}
                    {hasUnpublishedVer && activeVerObj && (
                      <button
                        type="button"
                        disabled={busyActionKey === `pub:${rb.cap_id}:${activeVerObj.version}`}
                        onClick={() => onTestAndPublish(rb.cap_id, activeVerObj.version)}
                        className="inline-flex items-center gap-1 rounded-lg bg-emerald-600 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-emerald-500 disabled:opacity-60"
                      >
                        {busyActionKey === `pub:${rb.cap_id}:${activeVerObj.version}` ? (
                          <Loader2 className="h-3 w-3 animate-spin" />
                        ) : (
                          <Rocket className="h-3 w-3" />
                        )}
                        <span>Test Gate 并发布 v{activeVerObj.version}</span>
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => onRevise(rb)}
                      className="inline-flex items-center gap-1 rounded-lg border border-zinc-300 px-2 py-1 text-[11px] hover:bg-zinc-100 dark:border-zinc-700 dark:hover:bg-zinc-800"
                      title="基于此剧本修订命令或参数生成新版本（默认沿用原保险箱加密凭据）"
                    >
                      <Pencil className="h-3 w-3" />
                      <span>修订新版</span>
                    </button>
                    {confirmDeleteId === rb.cap_id ? (
                      <span className="inline-flex items-center gap-1">
                        <button
                          type="button"
                          disabled={busyActionKey === `del:${rb.cap_id}`}
                          onClick={() => {
                            setConfirmDeleteId(null);
                            onDelete(rb.cap_id);
                          }}
                          className="rounded-lg bg-rose-600 px-2 py-1 text-[11px] font-medium text-white hover:bg-rose-500"
                        >
                          确认删除
                        </button>
                        <button
                          type="button"
                          onClick={() => setConfirmDeleteId(null)}
                          className="rounded-lg border border-zinc-300 px-2 py-1 text-[11px] dark:border-zinc-700"
                        >
                          取消
                        </button>
                      </span>
                    ) : (
                      <button
                        type="button"
                        onClick={() => setConfirmDeleteId(rb.cap_id)}
                        className="inline-flex items-center gap-1 rounded-lg border border-rose-500/40 px-2 py-1 text-[11px] text-rose-500 hover:bg-rose-500/10"
                      >
                        <Trash2 className="h-3 w-3" />
                        <span>删除</span>
                      </button>
                    )}
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

