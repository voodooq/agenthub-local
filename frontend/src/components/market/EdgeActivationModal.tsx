'use client';

import React, { useEffect, useState } from 'react';
import { X, Shield, KeyRound, AlertTriangle, Loader2 } from 'lucide-react';
import { apiFetch } from '@/utils/apiClient';

interface EdgeActivationModalProps {
  isOpen: boolean;
  initialMasterUrl?: string;
  lockReason?: string;
  onClose: () => void;
  onActivated: () => void;
}

const RESET_RECOMMENDED_LOCK_REASONS = new Set([
  'KEYSTORE_FINGERPRINT_DRIFT',
  'CLOCK_ROLLBACK_DETECTED',
  'POLICY_SIGNATURE_INVALID',
]);

/**
 * 客户端连接主控端并提交一次性激活码弹窗（Strata 纯实底规范，无毛玻璃）
 */
export function EdgeActivationModal({
  isOpen,
  initialMasterUrl = '',
  lockReason = '',
  onClose,
  onActivated,
}: EdgeActivationModalProps) {
  const defaultOrigin = typeof window !== 'undefined' ? window.location.origin : 'http://127.0.0.1:8686';
  const [masterBaseUrl, setMasterBaseUrl] = useState(initialMasterUrl || defaultOrigin);
  const [activationToken, setActivationToken] = useState('');
  const [gatewayUsername, setGatewayUsername] = useState('');
  const [gatewayPassword, setGatewayPassword] = useState('');
  const [showGatewayAuth, setShowGatewayAuth] = useState(false);
  const [resetKeystore, setResetKeystore] = useState(RESET_RECOMMENDED_LOCK_REASONS.has(lockReason));
  const [submitting, setSubmitting] = useState(false);
  const [errorMsg, setErrorMsg] = useState('');

  // 弹窗复用同一挂载实例：每次打开时同步最新锁定原因，确保错误态自动默认勾选重置并清空旧报错
  useEffect(() => {
    if (!isOpen) return;
    setErrorMsg('');
    setResetKeystore(RESET_RECOMMENDED_LOCK_REASONS.has(lockReason));
    if (initialMasterUrl) {
      setMasterBaseUrl((prev) => prev || initialMasterUrl);
    }
  }, [isOpen, lockReason, initialMasterUrl]);

  if (!isOpen) return null;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!masterBaseUrl.trim() || !activationToken.trim()) {
      setErrorMsg('请完整填写主控端地址与一次性激活码');
      return;
    }
    setSubmitting(true);
    setErrorMsg('');
    try {
      const res = await apiFetch('/api/v1/edge/activate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          master_base_url: masterBaseUrl.trim(),
          activation_token: activationToken.trim(),
          reset_keystore: resetKeystore,
          gateway_username: gatewayUsername.trim(),
          gateway_password: gatewayPassword,
        }),
      });
      const json = await res.json().catch(() => ({}));
      if (!res.ok) {
        if (res.status === 401) {
          setShowGatewayAuth(true);
        }
        setErrorMsg(String(json?.detail || '激活失败，请检查激活码或网络连通性'));
        return;
      }
      setActivationToken('');
      onActivated();
      onClose();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : '网络请求异常');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-black/45 dark:bg-black/75 flex items-center justify-center p-4">
      <div
        className="w-full max-w-md rounded-2xl border border-[var(--border-subtle)] bg-[var(--card-bg)] bg-surface-modal text-[var(--fg-primary)] shadow-2xl p-5 space-y-4"
        style={{ opacity: 1 }}
      >
        <div className="flex items-center justify-between border-b border-[var(--border-subtle)] pb-3">
          <div className="flex items-center gap-2">
            <Shield className="w-4 h-4 text-[var(--fg-primary)]" />
            <h3 className="text-sm font-semibold">连接主控端并激活边缘节点</h3>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="p-1 rounded-lg hover:bg-[var(--surface-hover)] text-[var(--fg-secondary)]"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {RESET_RECOMMENDED_LOCK_REASONS.has(lockReason) && (
          <div className="p-3 rounded-xl border border-amber-500/40 bg-amber-500/10 text-xs flex items-start gap-2">
            <AlertTriangle className="w-4 h-4 shrink-0 text-amber-500 mt-0.5" />
            <div>
              <div className="font-semibold text-amber-500">
                {lockReason === 'KEYSTORE_FINGERPRINT_DRIFT'
                  ? '检测到设备指纹漂移'
                  : lockReason === 'CLOCK_ROLLBACK_DETECTED'
                    ? '检测到本地安全门禁时钟异常锁定'
                    : '检测到主控公钥签名不匹配'}
              </div>
              <div className="text-[var(--fg-secondary)] mt-0.5">
                已为您默认勾选下方「重置本地安全密钥箱并重新绑定」，请使用新的激活码完成重绑以重建主控信任。
              </div>
            </div>
          </div>
        )}

        <form onSubmit={handleSubmit} className="space-y-3 text-xs">
          <div className="space-y-1">
            <label className="block font-medium text-[var(--fg-secondary)]">主控端地址 (Master Hub URL)</label>
            <input
              type="url"
              required
              value={masterBaseUrl}
              onChange={(e) => setMasterBaseUrl(e.target.value)}
              placeholder="http://127.0.0.1:8686"
              className="w-full px-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)] text-[var(--fg-primary)] font-mono focus:outline-none focus:border-[var(--color-primary)]"
            />
          </div>

          <div className="space-y-1">
            <label className="block font-medium text-[var(--fg-secondary)]">一次性激活码 (Activation Token)</label>
            <div className="relative">
              <KeyRound className="w-3.5 h-3.5 text-[var(--fg-secondary)] absolute left-3 top-2.5" />
              <input
                type="text"
                required
                value={activationToken}
                onChange={(e) => setActivationToken(e.target.value)}
                placeholder="ah_act_... 或 ah_re_..."
                className="w-full pl-8 pr-3 py-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)] text-[var(--fg-primary)] font-mono focus:outline-none focus:border-[var(--color-primary)]"
              />
            </div>
            <p className="text-[10px] text-[var(--fg-secondary)] pt-0.5">
              提示：使用管理后台为原节点新签发的重绑码（24h 有效）重绑后，既有市场权限与本地已下载资产将无缝保留，无需重新下载。
            </p>
          </div>

          <label className="flex items-center gap-2 pt-1 cursor-pointer select-none">
            <input
              type="checkbox"
              checked={resetKeystore}
              onChange={(e) => setResetKeystore(e.target.checked)}
              className="rounded border-[var(--border-subtle)]"
            />
            <span className="text-[var(--fg-secondary)]">重置本地 Ed25519 + X25519 安全密钥箱并重新绑定</span>
          </label>

          <div className="pt-1">
            <button
              type="button"
              onClick={() => setShowGatewayAuth((v) => !v)}
              className="text-[11px] text-[var(--color-primary)] hover:text-[var(--color-primary-hover)] underline font-medium"
            >
              {showGatewayAuth ? '收起反代网关认证' : '反代网关 Basic Auth 认证（可选 · 遇 Nginx 401 时填写）'}
            </button>
            {showGatewayAuth && (
              <div className="mt-2 grid grid-cols-2 gap-2 p-2.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)]">
                <input
                  type="text"
                  value={gatewayUsername}
                  onChange={(e) => setGatewayUsername(e.target.value)}
                  placeholder="网关用户名 (如 user)"
                  className="px-2.5 py-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--card-bg)] text-[var(--fg-primary)] font-mono"
                />
                <input
                  type="password"
                  value={gatewayPassword}
                  onChange={(e) => setGatewayPassword(e.target.value)}
                  placeholder="网关密码"
                  className="px-2.5 py-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--card-bg)] text-[var(--fg-primary)] font-mono"
                />
              </div>
            )}
          </div>

          {errorMsg && (
            <div className="p-2.5 rounded-xl border border-rose-500/40 bg-rose-500/10 text-rose-500">
              {errorMsg}
            </div>
          )}

          <div className="flex items-center justify-end gap-2 pt-2 border-t border-[var(--border-subtle)]">
            <button
              type="button"
              onClick={onClose}
              className="px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] hover:bg-[var(--surface-hover)]"
            >
              取消
            </button>
            <button
              type="submit"
              disabled={submitting}
              className="px-4 py-1.5 rounded-xl bg-[var(--fg-primary)] text-[var(--bg-primary)] font-semibold flex items-center gap-1.5 disabled:opacity-50"
            >
              {submitting && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
              <span>激活并绑定节点</span>
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

