'use client';

import React, { useCallback, useEffect, useState } from 'react';
import { RotateCcw, Save, ShieldCheck, X } from 'lucide-react';
import { apiFetch } from '@/utils/apiClient';

interface OverlayRecord {
  override_id: string;
  target_type: string;
  target_key: string;
  value: Record<string, unknown>;
  updated_at: number;
}

interface SchemaOverlayModalProps {
  open: boolean;
  profileId: string;
  profileName: string;
  onClose: () => void;
  onChanged: () => void;
}

export function SchemaOverlayModal({
  open,
  profileId,
  profileName,
  onClose,
  onChanged,
}: SchemaOverlayModalProps) {
  const [items, setItems] = useState<OverlayRecord[]>([]);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [targetType, setTargetType] = useState<string>('field_desc');
  const [targetKey, setTargetKey] = useState('');
  const [descText, setDescText] = useState('');
  const [synonymsText, setSynonymsText] = useState('');
  const [errorMsg, setErrorMsg] = useState('');

  const loadOverlays = useCallback(async () => {
    if (!profileId) return;
    setLoading(true);
    setErrorMsg('');
    try {
      const res = await apiFetch(`/api/v1/profiles/${profileId}/overlays`);
      const json = await res.json();
      if (json.success) {
        setItems(json.data || []);
      }
    } catch {
      setErrorMsg('加载本地 Overlay 列表失败');
    } finally {
      setLoading(false);
    }
  }, [profileId]);

  useEffect(() => {
    if (open) loadOverlays();
  }, [open, loadOverlays]);

  if (!open) return null;

  const handleSave = async () => {
    if (!targetKey.trim()) {
      setErrorMsg('请填写目标键（例如 table.column 或规则标识）');
      return;
    }
    setSaving(true);
    setErrorMsg('');
    try {
      const value: Record<string, unknown> =
        targetType === 'biz_rule_append'
          ? { rule: descText.trim() }
          : {
              description: descText.trim(),
              synonyms: synonymsText
                .split(/[,，]/)
                .map((s) => s.trim())
                .filter(Boolean),
            };
      const res = await apiFetch(`/api/v1/profiles/${profileId}/overlays`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          target_type: targetType,
          target_key: targetKey.trim(),
          value,
        }),
      });
      const json = await res.json();
      if (!res.ok || !json.success) {
        setErrorMsg(json.detail || '保存失败');
        return;
      }
      setTargetKey('');
      setDescText('');
      setSynonymsText('');
      await loadOverlays();
      onChanged();
    } catch {
      setErrorMsg('网络请求失败');
    } finally {
      setSaving(false);
    }
  };

  const handleResetAll = async () => {
    setSaving(true);
    setErrorMsg('');
    try {
      const res = await apiFetch(`/api/v1/profiles/${profileId}/overlays`, {
        method: 'DELETE',
      });
      if (res.ok) {
        await loadOverlays();
        onChanged();
      }
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4">
      <div className="w-full max-w-2xl rounded-xl border border-zinc-200 bg-white p-5 shadow-xl dark:border-zinc-800 dark:bg-zinc-900">
        <div className="mb-4 flex items-center justify-between border-b border-zinc-200 pb-3 dark:border-zinc-800">
          <div className="flex items-center gap-2">
            <ShieldCheck className="h-5 w-5 text-emerald-600 dark:text-emerald-400" />
            <div>
              <h3 className="text-base font-semibold text-zinc-900 dark:text-zinc-100">
                本地语义 Overlay 调优 · {profileName}
              </h3>
              <p className="text-xs text-zinc-500 dark:text-zinc-400">
                仅在本地叠加表/字段注释、同义词与业务口径，基线警告边与权限策略由主控签名硬锁定。
              </p>
            </div>
          </div>
          <button
            onClick={onClose}
            className="rounded-lg p-1.5 text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-800"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="grid grid-cols-1 gap-3 rounded-lg border border-zinc-200 bg-zinc-50 p-3 dark:border-zinc-800 dark:bg-zinc-950">
          <div className="grid grid-cols-2 gap-2">
            <select
              value={targetType}
              onChange={(e) => setTargetType(e.target.value)}
              className="rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 text-sm text-zinc-900 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-100"
            >
              <option value="field_desc">字段注释/同义词 (field_desc)</option>
              <option value="table_desc">表备注覆盖 (table_desc)</option>
              <option value="biz_rule_append">本地口径追加 (biz_rule_append)</option>
            </select>
            <input
              value={targetKey}
              onChange={(e) => setTargetKey(e.target.value)}
              placeholder={targetType === 'field_desc' ? '如 orders.status' : '如 orders 或 rule_1'}
              className="rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 text-sm text-zinc-900 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-100"
            />
          </div>
          <input
            value={descText}
            onChange={(e) => setDescText(e.target.value)}
            placeholder={targetType === 'biz_rule_append' ? '输入补充业务口径说明...' : '输入中文语义注释...'}
            className="rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 text-sm text-zinc-900 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-100"
          />
          {targetType === 'field_desc' && (
            <input
              value={synonymsText}
              onChange={(e) => setSynonymsText(e.target.value)}
              placeholder="同义词（逗号分隔，如：订单状态, 支付状态）"
              className="rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 text-sm text-zinc-900 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-100"
            />
          )}
          {errorMsg && <p className="text-xs text-rose-600 dark:text-rose-400">{errorMsg}</p>}
          <div className="flex items-center justify-between pt-1">
            <button
              onClick={handleResetAll}
              disabled={saving || items.length === 0}
              className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-300 bg-white px-3 py-1.5 text-xs font-medium text-zinc-700 hover:bg-zinc-100 disabled:opacity-50 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-200 dark:hover:bg-zinc-800"
            >
              <RotateCcw className="h-3.5 w-3.5" />
              一键重置为主控默认
            </button>
            <button
              onClick={handleSave}
              disabled={saving}
              className="inline-flex items-center gap-1.5 rounded-lg bg-zinc-900 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-zinc-800 disabled:opacity-50 dark:bg-zinc-100 dark:text-zinc-900 dark:hover:bg-zinc-200"
            >
              <Save className="h-3.5 w-3.5" />
              保存本地调优
            </button>
          </div>
        </div>

        <div className="mt-4 max-h-56 space-y-2 overflow-y-auto">
          {loading ? (
            <p className="py-4 text-center text-xs text-zinc-500">加载中...</p>
          ) : items.length === 0 ? (
            <p className="py-4 text-center text-xs text-zinc-500">当前无本地覆盖，完全使用主控基线语义。</p>
          ) : (
            items.map((it) => (
              <div
                key={it.override_id}
                className="rounded-lg border border-zinc-200 bg-white px-3 py-2 text-xs dark:border-zinc-800 dark:bg-zinc-950"
              >
                <div className="flex items-center justify-between font-medium text-zinc-900 dark:text-zinc-100">
                  <span>
                    [{it.target_type}] {it.target_key}
                  </span>
                </div>
                <p className="mt-1 text-zinc-600 dark:text-zinc-400">{JSON.stringify(it.value)}</p>
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  );
}

