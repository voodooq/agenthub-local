'use client';

import React, { useCallback, useEffect, useState } from 'react';
import { CheckCircle2, RefreshCw, Sparkles } from 'lucide-react';
import { apiFetch } from '@/utils/apiClient';

interface RetroClusterItem {
  cap_id: string;
  cluster_key: string;
  sample_version: string;
  outcome: string;
  hit_count: number;
  sql_skeleton: string;
  error_summary: string;
  suggestion: string;
  local_overlay_diff: Record<string, unknown>;
}

interface RetroInboxPanelProps {
  masterToken: string;
  onAdopted?: () => void;
}

export function RetroInboxPanel({ masterToken, onAdopted }: RetroInboxPanelProps) {
  const [items, setItems] = useState<RetroClusterItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [versionInputs, setVersionInputs] = useState<Record<string, string>>({});
  const [statusMsg, setStatusMsg] = useState('');

  const loadInbox = useCallback(async () => {
    setLoading(true);
    try {
      const headers: Record<string, string> = {};
      if (masterToken.trim()) headers['Authorization'] = `Bearer ${masterToken.trim()}`;
      const res = await apiFetch('/api/v1/master/admin/retrospectives/inbox', { headers });
      const json = await res.json();
      if (json.success) {
        setItems(json.data || []);
      }
    } finally {
      setLoading(false);
    }
  }, [masterToken]);

  useEffect(() => {
    loadInbox();
  }, [loadInbox]);

  const handleAdopt = async (item: RetroClusterItem) => {
    const key = `${item.cap_id}:${item.cluster_key}`;
    const newVer = (versionInputs[key] || '').trim() || `${item.sample_version}-patch`;
    const headers: Record<string, string> = { 'Content-Type': 'application/json' };
    if (masterToken.trim()) headers['Authorization'] = `Bearer ${masterToken.trim()}`;

    const res = await apiFetch('/api/v1/master/admin/retrospectives/adopt', {
      method: 'POST',
      headers,
      body: JSON.stringify({
        cap_id: item.cap_id,
        cluster_key: item.cluster_key,
        new_version: newVer,
        change_log: `采纳复盘优化建议 (${item.cluster_key})`,
      }),
    });
    const json = await res.json();
    if (res.ok && json.success) {
      setStatusMsg(`已生成新版草稿 ${item.cap_id}@${newVer}（线上版本零中断）`);
      await loadInbox();
      onAdopted?.();
    } else {
      setStatusMsg(json.detail || '采纳失败');
    }
  };

  return (
    <div className="rounded-xl border border-zinc-200 bg-white p-4 dark:border-zinc-800 dark:bg-zinc-900">
      <div className="mb-3 flex items-center justify-between border-b border-zinc-200 pb-2.5 dark:border-zinc-800">
        <div className="flex items-center gap-2">
          <Sparkles className="h-4 w-4 text-emerald-600 dark:text-emerald-400" />
          <h3 className="text-sm font-semibold text-zinc-900 dark:text-zinc-100">
            复盘聚类「优化待办箱」
          </h3>
        </div>
        <button
          onClick={loadInbox}
          disabled={loading}
          className="inline-flex items-center gap-1 rounded-lg border border-zinc-300 bg-white px-2.5 py-1 text-xs text-zinc-700 hover:bg-zinc-100 dark:border-zinc-700 dark:bg-zinc-950 dark:text-zinc-200"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
          刷新待办
        </button>
      </div>

      {statusMsg && (
        <div className="mb-3 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-600 dark:text-emerald-400">
          {statusMsg}
        </div>
      )}

      {items.length === 0 ? (
        <div className="flex items-center justify-center gap-2 py-8 text-xs text-zinc-500">
          <CheckCircle2 className="h-4 w-4 text-emerald-500" />
          暂无待处理的边缘复盘建议
        </div>
      ) : (
        <div className="space-y-2.5">
          {items.map((it) => {
            const k = `${it.cap_id}:${it.cluster_key}`;
            return (
              <div
                key={k}
                className="rounded-lg border border-zinc-200 bg-zinc-50 p-3 text-xs dark:border-zinc-800 dark:bg-zinc-950"
              >
                <div className="flex items-center justify-between">
                  <div className="font-medium text-zinc-900 dark:text-zinc-100">
                    {it.cap_id} · 聚类 {it.cluster_key}（命中 {it.hit_count} 次 · {it.outcome}）
                  </div>
                  <div className="flex items-center gap-2">
                    <input
                      value={versionInputs[k] || ''}
                      onChange={(e) => setVersionInputs((p) => ({ ...p, [k]: e.target.value }))}
                      placeholder="目标版本号如 1.1.0"
                      className="w-32 rounded border border-zinc-300 bg-white px-2 py-1 text-xs dark:border-zinc-700 dark:bg-zinc-900"
                    />
                    <button
                      onClick={() => handleAdopt(it)}
                      className="rounded-lg bg-zinc-900 px-2.5 py-1 text-xs font-medium text-white hover:bg-zinc-800 dark:bg-zinc-100 dark:text-zinc-900"
                    >
                      一键生成 DRAFT
                    </button>
                  </div>
                </div>
                {it.sql_skeleton && (
                  <p className="mt-1.5 font-mono text-[11px] text-zinc-600 dark:text-zinc-400">
                    SQL 骨架: {it.sql_skeleton}
                  </p>
                )}
                {it.suggestion && (
                  <p className="mt-1 text-zinc-700 dark:text-zinc-300">建议: {it.suggestion}</p>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

