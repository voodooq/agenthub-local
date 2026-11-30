'use client';

import React, { useCallback, useEffect, useState } from 'react';
import { AlertTriangle, RefreshCw, ShieldAlert, ShieldCheck } from 'lucide-react';
import { apiFetch } from '@/utils/apiClient';

interface AuditLogEntry {
  id?: number;
  node_id: string;
  chain_seq: number;
  level: string;
  event_type: string;
  payload_json: string;
  curr_hash: string;
  received_at: number;
}

interface SecurityAuditDashboardProps {
  masterToken: string;
}

export function SecurityAuditDashboard({ masterToken }: SecurityAuditDashboardProps) {
  const [logs, setLogs] = useState<AuditLogEntry[]>([]);
  const [loading, setLoading] = useState(false);

  const loadLogs = useCallback(async () => {
    setLoading(true);
    try {
      const headers: Record<string, string> = {};
      if (masterToken.trim()) {
        headers['Authorization'] = `Bearer ${masterToken.trim()}`;
      }
      const res = await apiFetch('/api/v1/master/admin/audit/logs?limit=100', { headers });
      const json = await res.json();
      if (json.success) {
        setLogs(json.data || []);
      }
    } finally {
      setLoading(false);
    }
  }, [masterToken]);

  useEffect(() => {
    loadLogs();
  }, [loadLogs]);

  const l3Count = logs.filter((l) => l.level === 'L3').length;

  return (
    <div className="rounded-xl border border-zinc-200 bg-white p-4 dark:border-zinc-800 dark:bg-zinc-900">
      <div className="mb-3 flex items-center justify-between border-b border-zinc-200 pb-2.5 dark:border-zinc-800">
        <div className="flex items-center gap-2">
          <ShieldAlert className="h-4 w-4 text-rose-600 dark:text-rose-400" />
          <h3 className="text-sm font-semibold text-zinc-900 dark:text-zinc-100">
            防篡改安全审计与实时风控中心
          </h3>
          <span className="rounded-md bg-rose-500/10 px-2 py-0.5 text-[11px] font-medium text-rose-600 dark:text-rose-400">
            L3 告警: {l3Count}
          </span>
        </div>
        <button
          onClick={loadLogs}
          disabled={loading}
          className="inline-flex items-center gap-1 rounded-lg border border-zinc-300 bg-white px-2.5 py-1 text-xs text-zinc-700 hover:bg-zinc-100 dark:border-zinc-700 dark:bg-zinc-950 dark:text-zinc-200"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
          刷新审计流
        </button>
      </div>

      {logs.length === 0 ? (
        <div className="flex items-center justify-center gap-2 py-8 text-xs text-zinc-500">
          <ShieldCheck className="h-4 w-4 text-emerald-500" />
          暂无异常或审计上报帧
        </div>
      ) : (
        <div className="max-h-72 space-y-1.5 overflow-y-auto">
          {logs.map((log, idx) => (
            <div
              key={`${log.node_id}-${log.chain_seq}-${idx}`}
              className="flex items-start justify-between rounded-lg border border-zinc-200 bg-zinc-50 px-3 py-2 text-xs dark:border-zinc-800 dark:bg-zinc-950"
            >
              <div className="space-y-0.5">
                <div className="flex items-center gap-2 font-medium text-zinc-900 dark:text-zinc-100">
                  {log.level === 'L3' ? (
                    <AlertTriangle className="h-3.5 w-3.5 text-rose-500" />
                  ) : (
                    <ShieldCheck className="h-3.5 w-3.5 text-emerald-500" />
                  )}
                  <span>[{log.level}]</span>
                  <span>{log.event_type}</span>
                  <span className="text-[11px] text-zinc-500">
                    节点 {log.node_id} · seq#{log.chain_seq}
                  </span>
                </div>
                <p className="font-mono text-[11px] text-zinc-500 dark:text-zinc-400">
                  {log.payload_json}
                </p>
              </div>
              <span className="font-mono text-[10px] text-zinc-400">
                {log.curr_hash ? log.curr_hash.slice(0, 10) : '旁路快报'}
              </span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

