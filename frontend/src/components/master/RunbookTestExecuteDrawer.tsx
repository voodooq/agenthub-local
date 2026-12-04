'use client';

import React, { useEffect, useMemo, useState } from 'react';
import { Loader2, Play, ShieldAlert, X } from 'lucide-react';
import { apiFetch } from '@/utils/apiClient';
import {
  extractPlaceholders,
  parseJsonObject,
  renderCommandPreview,
  RunbookCapabilityItem,
  RunbookSpec,
} from './runbook-utils';

export interface RunbookTestExecuteDrawerProps {
  target: RunbookCapabilityItem;
  onClose: () => void;
  onExecuted?: () => void;
}

interface TestExecResult {
  success: boolean;
  blocked?: boolean;
  version?: string;
  risk_level?: string;
  returncode?: number;
  stdout?: string;
  stderr?: string;
  error?: string;
}

/**
 * 主控管理员在线试跑 Runbook 抽屉（DRAFT 前置过 Test Gate，mutation 强二次确认）
 */
export function RunbookTestExecuteDrawer({
  target,
  onClose,
  onExecuted,
}: RunbookTestExecuteDrawerProps) {
  const defaultVer =
    target.published_version || target.latest_draft_version || target.versions?.[0]?.version || '1.0.0';
  const [version, setVersion] = useState(defaultVer);
  const [params, setParams] = useState<Record<string, string>>({});
  const [running, setRunning] = useState(false);
  const [confirmPending, setConfirmPending] = useState(false);
  const [result, setResult] = useState<TestExecResult | null>(null);

  const activeSpecInfo = useMemo(() => {
    const verObj =
      (target.versions || []).find((v) => v.version === version) || target.versions?.[0];
    return {
      verObj,
      spec: parseJsonObject<RunbookSpec>(verObj?.sanitized_meta_json),
    };
  }, [target, version]);

  useEffect(() => {
    const tpl = activeSpecInfo.spec?.ssh_ops_spec?.command_template || '';
    const phs = extractPlaceholders(tpl);
    setParams((prev) => {
      const next: Record<string, string> = {};
      for (const ph of phs) {
        next[ph] = prev[ph] ?? '';
      }
      return next;
    });
    setConfirmPending(false);
    setResult(null);
  }, [target.cap_id, version, activeSpecInfo.spec?.ssh_ops_spec?.command_template]);

  const sshSpec = activeSpecInfo.spec?.ssh_ops_spec;
  if (!activeSpecInfo.spec || !sshSpec) return null;

  const isMutation = activeSpecInfo.spec.risk_level === 'mutation';
  const previewCmd = renderCommandPreview(sshSpec.command_template, params);

  const handleRun = async (confirmedMutation: boolean) => {
    if (isMutation && !confirmedMutation) {
      setConfirmPending(true);
      return;
    }
    setRunning(true);
    setResult(null);
    try {
      const res = await apiFetch(
        `/api/v1/master/admin/capabilities/${target.cap_id}/runbook/test-execute`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ version, params }),
        }
      );
      const json = await res.json().catch(() => ({}));
      if (!res.ok) {
        setResult({
          success: false,
          blocked: true,
          error: String(json?.detail || res.statusText),
        });
        return;
      }
      setConfirmPending(false);
      setResult(json?.data as TestExecResult);
      onExecuted?.();
    } catch (err) {
      setResult({
        success: false,
        error: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setRunning(false);
    }
  };

  return (
    <div className="space-y-3 rounded-xl border border-sky-500/40 bg-white p-4 dark:bg-zinc-900">
      <div className="flex items-center justify-between border-b border-zinc-200 pb-2 dark:border-zinc-800">
        <div className="flex items-center gap-2">
          <Play className="h-4 w-4 text-sky-600 dark:text-sky-400" />
          <span className="text-sm font-semibold">
            在线试跑：{target.name} ({target.cap_id})
          </span>
        </div>
        <button
          type="button"
          onClick={onClose}
          className="rounded p-1 text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-800"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      <div className="grid grid-cols-1 gap-2 md:grid-cols-3">
        <label className="space-y-1">
          <span className="text-[11px] text-zinc-500">试跑版本</span>
          <select
            value={version}
            onChange={(e) => setVersion(e.target.value)}
            className="w-full rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 font-mono dark:border-zinc-700 dark:bg-zinc-950"
          >
            {(target.versions || []).map((v) => (
              <option key={v.version} value={v.version}>
                v{v.version} ({v.status}
                {v.test_passed ? ' · Test通过' : ' · 试跑前将自动过Test Gate'})
              </option>
            ))}
          </select>
        </label>
        {extractPlaceholders(sshSpec.command_template).map((pKey) => (
          <label key={pKey} className="space-y-1">
            <span className="font-mono text-[11px] text-zinc-500">
              参数 {pKey}
              {sshSpec.params_schema?.[pKey]?.description
                ? `（${sshSpec.params_schema[pKey].description}）`
                : ''}
            </span>
            <input
              value={params[pKey] || ''}
              onChange={(e) => {
                setParams((prev) => ({ ...prev, [pKey]: e.target.value }));
                setConfirmPending(false);
              }}
              placeholder={`输入 ${pKey}`}
              className="w-full rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 font-mono dark:border-zinc-700 dark:bg-zinc-950"
            />
          </label>
        ))}
      </div>

      <div className="rounded-lg border border-zinc-200 bg-zinc-50 p-2.5 font-mono text-[11px] dark:border-zinc-800 dark:bg-zinc-950">
        渲染命令预览：
        <span className="ml-1.5 text-emerald-600 dark:text-emerald-400">{previewCmd}</span>
      </div>

      {activeSpecInfo.verObj?.status === 'DRAFT' && (
        <div className="text-[11px] text-amber-600 dark:text-amber-300">
          当前所选为 DRAFT 草稿版：点击运行后服务端会先强制执行 Test Gate 静态参数与正则安全校验，通过后才建立 SSH 连接。
        </div>
      )}

      {confirmPending ? (
        <div className="space-y-2 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3">
          <div className="flex items-center gap-1.5 font-semibold text-amber-700 dark:text-amber-300">
            <ShieldAlert className="h-4 w-4" />
            <span>高危变更命令二次确认</span>
          </div>
          <div className="text-[11px]">
            即将向目标机器 {target.vault_summary?.host || '受控主机'} 发送变更指令：
            <code className="ml-1 rounded bg-black/10 px-1.5 py-0.5 font-mono dark:bg-white/10">
              {previewCmd}
            </code>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={running}
              onClick={() => handleRun(true)}
              className="rounded-lg bg-rose-600 px-3 py-1.5 font-medium text-white hover:bg-rose-500 disabled:opacity-60"
            >
              {running ? '正在执行...' : '确认执行此变更命令'}
            </button>
            <button
              type="button"
              onClick={() => setConfirmPending(false)}
              className="rounded-lg border border-zinc-300 px-3 py-1.5 dark:border-zinc-700"
            >
              取消
            </button>
          </div>
        </div>
      ) : (
        <button
          type="button"
          disabled={running}
          onClick={() => handleRun(false)}
          className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3.5 py-1.5 font-medium text-white hover:bg-sky-500 disabled:opacity-60"
        >
          {running ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Play className="h-3.5 w-3.5" />}
          <span>{isMutation ? '预览并确认执行变更命令' : '立即试跑校验'}</span>
        </button>
      )}

      {result && (
        <div
          className={`space-y-1.5 rounded-lg border p-3 font-mono text-[11px] ${
            result.success
              ? 'border-emerald-500/40 bg-emerald-500/10'
              : 'border-rose-500/40 bg-rose-500/10'
          }`}
        >
          <div className="font-sans font-semibold">
            {result.success
              ? `✅ 执行成功（退出码 ${result.returncode ?? 0}）`
              : `⛔ 执行失败 / 被拦截：${result.error || `退出码 ${result.returncode ?? -1}`}`}
          </div>
          {result.stdout && (
            <pre className="max-h-48 overflow-auto whitespace-pre-wrap rounded bg-black/5 p-2 dark:bg-black/30">
              {result.stdout}
            </pre>
          )}
          {result.stderr && (
            <pre className="max-h-36 overflow-auto whitespace-pre-wrap rounded bg-rose-500/10 p-2 text-rose-600 dark:text-rose-300">
              {result.stderr}
            </pre>
          )}
        </div>
      )}
    </div>
  );
}

