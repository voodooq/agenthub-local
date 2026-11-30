'use client';

import React, { useState } from 'react';
import { KeyRound, Play, Plus, Rocket, Terminal } from 'lucide-react';
import { apiFetch } from '@/utils/apiClient';

interface RunbookOpsPanelProps {
  onUpdated?: () => void;
}

export function RunbookOpsPanel({ onUpdated }: RunbookOpsPanelProps) {
  const [name, setName] = useState('');
  const [kind, setKind] = useState<'reconcile' | 'ssh_ops'>('ssh_ops');
  const [riskLevel, setRiskLevel] = useState<'read_only' | 'mutation'>('read_only');
  const [host, setHost] = useState('');
  const [port, setPort] = useState('22');
  const [username, setUsername] = useState('ops_readonly');
  const [hostPubKey, setHostPubKey] = useState('');
  const [privKeyPem, setPrivKeyPem] = useState('');
  const [cmdTemplate, setCmdTemplate] = useState('docker ps --filter name={{container_name}}');
  const [paramPattern, setParamPattern] = useState('^(agenthub-backend|nginx|redis-cache)$');
  const [cronExpr, setCronExpr] = useState('0 8 * * *');
  const [statusMsg, setStatusMsg] = useState('');
  const [createdCapId, setCreatedCapId] = useState('');

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    setStatusMsg('');
    const rbId = `rb_${Date.now().toString(36)}`;
    const sanitizedMeta =
      kind === 'reconcile'
        ? {
            runbook_id: rbId,
            runbook_kind: 'reconcile',
            risk_level: 'read_only',
            trigger_modes: ['cron', 'manual'],
            schedule: { enabled: true, cron: cronExpr.trim() },
            reconcile_spec: {
              skill_name: 'regulation-biz-reconciliation',
              target_profiles: ['default'],
              diff_threshold: 1,
            },
          }
        : {
            runbook_id: rbId,
            runbook_kind: 'ssh_ops',
            risk_level: riskLevel,
            trigger_modes: riskLevel === 'mutation' ? ['im', 'manual'] : ['manual', 'im'],
            schedule: { enabled: false, cron: '' },
            ssh_ops_spec: {
              vault_ref: `vault_${rbId}`,
              command_template: cmdTemplate.trim(),
              timeout_seconds: 30,
              max_output_bytes: 8192,
              params_schema: {
                container_name: {
                  type: 'string',
                  pattern: paramPattern.trim(),
                  description: '受控参数白名单',
                },
              },
            },
          };

    const body: Record<string, unknown> = {
      cap_id: rbId,
      cap_type: 'runbook',
      name: name.trim(),
      domain: 'ops',
      version: '1.0.0',
      sanitized_meta: sanitizedMeta,
      conn_type: kind === 'ssh_ops' ? 'ssh_ops' : 'ontology_api',
    };
    if (kind === 'ssh_ops') {
      body.readonly_conn_secret = {
        host: host.trim(),
        port: Number(port) || 22,
        username: username.trim(),
        private_key_pem: privKeyPem,
        host_public_key: hostPubKey.trim(),
      };
    }

    const res = await apiFetch('/api/v1/master/admin/capabilities', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const json = await res.json().catch(() => ({}));
    if (!res.ok) {
      setStatusMsg(`创建失败：${json.detail || res.statusText}`);
      return;
    }
    setCreatedCapId(rbId);
    setStatusMsg(`已创建托管 Runbook 草稿 ${rbId}（凭据已静态加密入库）`);
    onUpdated?.();
  };

  const handleTestAndPublish = async () => {
    if (!createdCapId) return;
    const tRes = await apiFetch(`/api/v1/master/admin/capabilities/${createdCapId}/versions/1.0.0/test`, {
      method: 'POST',
    });
    const tJson = await tRes.json().catch(() => ({}));
    if (!tRes.ok || !tJson.data?.passed) {
      setStatusMsg(`Test Gate 拦截：${JSON.stringify(tJson.data?.report?.issues || tJson.detail)}`);
      return;
    }
    const pRes = await apiFetch(`/api/v1/master/admin/capabilities/${createdCapId}/publish`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ version: '1.0.0' }),
    });
    if (pRes.ok) {
      setStatusMsg(`Runbook ${createdCapId}@1.0.0 已通过 Test Gate 并发布上线`);
      onUpdated?.();
    }
  };

  return (
    <div className="rounded-xl border border-zinc-200 bg-white p-4 text-xs dark:border-zinc-800 dark:bg-zinc-900">
      <div className="mb-3 flex items-center justify-between border-b border-zinc-200 pb-2.5 dark:border-zinc-800">
        <div className="flex items-center gap-2">
          <Terminal className="h-4 w-4 text-emerald-600 dark:text-emerald-400" />
          <h3 className="text-sm font-semibold text-zinc-900 dark:text-zinc-100">
            Runbook 定时对账与远程 SSH 运维编排台
          </h3>
        </div>
        {createdCapId && (
          <button
            type="button"
            onClick={handleTestAndPublish}
            className="inline-flex items-center gap-1 rounded-lg bg-emerald-600 px-3 py-1 text-xs font-medium text-white hover:bg-emerald-500"
          >
            <Play className="h-3.5 w-3.5" />
            <Rocket className="h-3.5 w-3.5" />
            <span>Test Gate 并发布 {createdCapId}</span>
          </button>
        )}
      </div>

      {statusMsg && (
        <div className="mb-3 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-700 dark:text-emerald-300">
          {statusMsg}
        </div>
      )}

      <form onSubmit={handleCreate} className="space-y-3">
        <div className="grid grid-cols-1 gap-2 md:grid-cols-3">
          <input
            required
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="Runbook 名称（如：重启生产 Nginx）"
            className="rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 dark:border-zinc-700 dark:bg-zinc-950"
          />
          <select
            value={kind}
            onChange={(e) => setKind(e.target.value as 'reconcile' | 'ssh_ops')}
            className="rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 dark:border-zinc-700 dark:bg-zinc-950"
          >
            <option value="ssh_ops">ssh_ops（远程 SSH 运维）</option>
            <option value="reconcile">reconcile（跨库定时对账）</option>
          </select>
          <select
            value={riskLevel}
            onChange={(e) => setRiskLevel(e.target.value as 'read_only' | 'mutation')}
            disabled={kind === 'reconcile'}
            className="rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 dark:border-zinc-700 dark:bg-zinc-950"
          >
            <option value="read_only">read_only（只读巡检/对账）</option>
            <option value="mutation">mutation（变更操作 · 强制 IM 二次确认）</option>
          </select>
        </div>

        {kind === 'reconcile' ? (
          <input
            value={cronExpr}
            onChange={(e) => setCronExpr(e.target.value)}
            placeholder="Cron 表达式（如 0 8 * * *）"
            className="w-full rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 font-mono dark:border-zinc-700 dark:bg-zinc-950"
          />
        ) : (
          <div className="space-y-2 rounded-lg border border-zinc-200 bg-zinc-50 p-3 dark:border-zinc-800 dark:bg-zinc-950">
            <div className="flex items-center gap-1.5 font-medium text-zinc-700 dark:text-zinc-300">
              <KeyRound className="h-3.5 w-3.5" />
              <span>SSH 受限凭据保险箱（禁止明文密码，强制公钥指纹）</span>
            </div>
            <div className="grid grid-cols-1 gap-2 md:grid-cols-3">
              <input
                required
                value={host}
                onChange={(e) => setHost(e.target.value)}
                placeholder="目标 Host / IP"
                className="rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 dark:border-zinc-700 dark:bg-zinc-900"
              />
              <input
                required
                value={port}
                onChange={(e) => setPort(e.target.value)}
                placeholder="SSH 端口（默认 22）"
                className="rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 font-mono dark:border-zinc-700 dark:bg-zinc-900"
              />
              <input
                required
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                placeholder="受限运维用户名"
                className="rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 dark:border-zinc-700 dark:bg-zinc-900"
              />
            </div>
            <input
              required
              value={hostPubKey}
              onChange={(e) => setHostPubKey(e.target.value)}
              placeholder="host_public_key（如：ssh-ed25519 AAAAC3NzaC1lZDI1NTE5...）"
              className="w-full rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 font-mono dark:border-zinc-700 dark:bg-zinc-900"
            />
            <textarea
              required
              rows={2}
              value={privKeyPem}
              onChange={(e) => setPrivKeyPem(e.target.value)}
              placeholder="粘贴 OpenSSH 私钥 PEM（仅存主控保险箱密文，经 X25519 信封下发至纯内存）"
              className="w-full rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 font-mono dark:border-zinc-700 dark:bg-zinc-900"
            />
            <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
              <input
                required
                value={cmdTemplate}
                onChange={(e) => setCmdTemplate(e.target.value)}
                placeholder="命令模板（如：docker restart {{container_name}}）"
                className="rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 font-mono dark:border-zinc-700 dark:bg-zinc-900"
              />
              <input
                required
                value={paramPattern}
                onChange={(e) => setParamPattern(e.target.value)}
                placeholder="参数正则白名单（禁止 .*）"
                className="rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 font-mono dark:border-zinc-700 dark:bg-zinc-900"
              />
            </div>
          </div>
        )}

        <button
          type="submit"
          className="inline-flex items-center gap-1 rounded-lg bg-zinc-900 px-3.5 py-1.5 font-medium text-white hover:bg-zinc-800 dark:bg-zinc-100 dark:text-zinc-900"
        >
          <Plus className="h-3.5 w-3.5" />
          <span>创建 Runbook 草稿</span>
        </button>
      </form>
    </div>
  );
}

