'use client';

import React, { useCallback, useEffect, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  ChevronRight,
  Loader2,
  Lock,
  PackageCheck,
  Rocket,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Upload,
  X,
} from 'lucide-react';
import { apiFetch } from '@/utils/apiClient';

export interface LocalAssetDep {
  cap_type: 'wiki' | 'kb' | 'schema' | 'expert' | 'skill' | 'mcp' | 'runbook';
  local_id: string;
  name: string;
  cap_id?: string;
  has_secret?: boolean;
  master_cap_id?: string;
  master_published_version?: string;
  master_version_watermark?: string;
  suggested_next_version?: string;
}

export interface LocalPublishableAsset {
  cap_type: 'wiki' | 'kb' | 'schema' | 'expert' | 'skill' | 'mcp';
  local_id: string;
  name: string;
  domain: string;
  description: string;
  distilled_description?: string;
  ownership?: string;
  current_version?: string;
  master_cap_id?: string;
  master_published_version?: string;
  master_version_watermark?: string;
  master_status?: string;
  suggested_next_version?: string;
  has_secret: boolean;
  dependencies: LocalAssetDep[];
}

export interface PublishWizardInitialAsset {
  cap_type: 'wiki' | 'kb' | 'schema' | 'expert' | 'skill' | 'mcp' | 'runbook';
  local_id?: string;
  cap_id?: string;
  name?: string;
  domain?: string;
  description?: string;
  version?: string;
  source_feedback_ids?: string[];
}

interface LintFinding {
  field: string;
  rule_id: string;
  severity: 'BLOCK' | 'WARN';
  label: string;
  masked_sample: string;
}

interface PreviewPackageData {
  cap_type: string;
  local_id: string;
  name: string;
  description: string;
  distilled_description?: string;
  distill_source?: 'llm' | 'rule';
  version: string;
  suggested_cap_id?: string;
  sanitized_meta: Record<string, unknown>;
  bundle_filename: string;
  artifact_sha256: string;
  artifact_size_bytes: number;
  has_readonly_secret: boolean;
  lint_report: {
    passed_hard_gate: boolean;
    block_count: number;
    warn_count: number;
    findings: LintFinding[];
  };
}

interface CapabilityPublishWizardModalProps {
  open: boolean;
  initialAsset?: PublishWizardInitialAsset | null;
  autoPublishAllowed?: boolean;
  onClose: () => void;
  onPublished?: (capId: string, version: string) => void;
}

const CAP_TYPE_LABELS: Record<string, string> = {
  expert: '数字专家 (expert)',
  skill: '领域技能包 (skill)',
  kb: '向量知识库 (.ahkb)',
  wiki: 'LLM Wiki 空间 (.ahwiki)',
  schema: '数据结构图谱 (schema)',
  mcp: 'MCP 工具服务 (mcp)',
  runbook: '运维对账剧本 (runbook)',
};

function suggestNextVersion(cur?: string): string {
  const clean = (cur || '').trim().replace(/^v/i, '');
  if (!clean) return '1.0.0';
  const match = clean.match(/^(\d+)(?:\.(\d+))?(?:\.(\d+))?$/);
  if (match) {
    const major = parseInt(match[1], 10);
    const minor = parseInt(match[2] ?? '0', 10);
    const patch = parseInt(match[3] ?? '0', 10);
    return `${major}.${minor}.${patch + 1}`;
  }
  return `${clean}.1`;
}

function compareLooseSemver(a: string, b: string): number {
  const parse = (v: string): [number, number, number] | null => {
    const m = v.trim().replace(/^v/i, '').match(/^(\d+)(?:\.(\d+))?(?:\.(\d+))?/);
    if (!m) return null;
    return [parseInt(m[1], 10), parseInt(m[2] ?? '0', 10), parseInt(m[3] ?? '0', 10)];
  };
  const pa = parse(a);
  const pb = parse(b);
  if (pa && pb) {
    for (let i = 0; i < 3; i += 1) {
      if (pa[i] !== pb[i]) return pa[i] > pb[i] ? 1 : -1;
    }
    return 0;
  }
  return a.localeCompare(b);
}

function resolveDepTargetVersion(dep: LocalAssetDep, mainVersion: string): string {
  const cleanMain = mainVersion.trim() || '1.0.0';
  const depSuggested =
    dep.suggested_next_version ||
    (dep.master_version_watermark || dep.master_published_version
      ? suggestNextVersion(dep.master_version_watermark || dep.master_published_version)
      : '');
  if (!depSuggested) return cleanMain;
  return compareLooseSemver(depSuggested, cleanMain) >= 0 ? depSuggested : cleanMain;
}

function buildSyncedDependenciesPayload(
  asset: LocalPublishableAsset,
  selectedDeps: Record<string, boolean>,
  mainVersion: string,
  domain: string
) {
  return asset.dependencies
    .filter((d) => selectedDeps[`${d.cap_type}:${d.local_id}`])
    .map((d) => ({
      cap_type: d.cap_type,
      local_id: d.local_id,
      version: resolveDepTargetVersion(d, mainVersion),
      domain: domain.trim() || 'general',
    }));
}

function formatApiErrorDetail(detail: unknown, fallback: string): string {
  if (!detail) return fallback;
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) {
    const msgs = detail.slice(0, 4).map((item) => {
      if (item && typeof item === 'object') {
        const obj = item as { loc?: unknown[]; msg?: string };
        const locStr = Array.isArray(obj.loc) ? obj.loc.join('.') : '';
        return locStr ? `${locStr}: ${obj.msg || '校验失败'}` : String(obj.msg || '校验失败');
      }
      return String(item);
    });
    return `参数校验失败：${msgs.join('；')}`;
  }
  return String(detail);
}

export function CapabilityPublishWizardModal({
  open,
  initialAsset,
  autoPublishAllowed = false,
  onClose,
  onPublished,
}: CapabilityPublishWizardModalProps) {
  const [step, setStep] = useState<1 | 2 | 3 | 4>(1);
  const [assets, setAssets] = useState<LocalPublishableAsset[]>([]);
  const [loadingAssets, setLoadingAssets] = useState(false);
  const [filterType, setFilterType] = useState<string>('all');

  const [selectedAsset, setSelectedAsset] = useState<LocalPublishableAsset | null>(null);
  const [selectedDeps, setSelectedDeps] = useState<Record<string, boolean>>({});
  const [capIdInput, setCapIdInput] = useState('');
  const [nameInput, setNameInput] = useState('');
  const [domainInput, setDomainInput] = useState('general');
  const [descInput, setDescInput] = useState('');
  const [versionInput, setVersionInput] = useState('1.0.0');
  const [changeLogInput, setChangeLogInput] = useState('');
  const [autoSanitize, setAutoSanitize] = useState(false);
  const [confirmWarnLint, setConfirmWarnLint] = useState(false);
  const [includeSecret, setIncludeSecret] = useState(false);

  const [previewing, setPreviewing] = useState(false);
  const [previewData, setPreviewData] = useState<PreviewPackageData | null>(null);
  const [showMetaJson, setShowMetaJson] = useState(false);
  const [distillingDesc, setDistillingDesc] = useState(false);
  const [descSourceTag, setDescSourceTag] = useState<'llm' | 'rule' | ''>('');
  const descEditedRef = React.useRef(false);

  const [runTestGate, setRunTestGate] = useState(true);
  const [publishImmediately, setPublishImmediately] = useState(false);

  const [submitting, setSubmitting] = useState(false);
  const [pushPercent, setPushPercent] = useState(0);
  const [pushStage, setPushStage] = useState('');
  const [errorMsg, setErrorMsg] = useState('');
  const [pushResult, setPushResult] = useState<Record<string, unknown> | null>(null);

  const loadAssets = useCallback(async () => {
    setLoadingAssets(true);
    setErrorMsg('');
    try {
      const res = await apiFetch('/api/v1/edge/publisher/local-assets');
      const json = await res.json().catch(() => ({}));
      if (res.ok && json.success) {
        const list: LocalPublishableAsset[] = json.data || [];
        setAssets(list);
        if (initialAsset) {
          const matched = list.find(
            (a) =>
              a.cap_type === initialAsset.cap_type &&
              (a.local_id === initialAsset.local_id || a.name === initialAsset.name)
          );
          if (matched) {
            setSelectedAsset(matched);
            const depMap: Record<string, boolean> = {};
            matched.dependencies.forEach((d) => {
              depMap[`${d.cap_type}:${d.local_id}`] = true;
            });
            setSelectedDeps(depMap);
            setCapIdInput(initialAsset.cap_id || '');
            setNameInput(initialAsset.name || matched.name);
            setDomainInput(initialAsset.domain || matched.domain || 'general');
            descEditedRef.current = false;
            setDescSourceTag('');
            setDescInput(
              matched.distilled_description || initialAsset.description || matched.description || ''
            );
            setVersionInput(
              initialAsset.version ||
                matched.suggested_next_version ||
                suggestNextVersion(
                  matched.master_version_watermark ||
                    matched.master_published_version ||
                    matched.current_version
                )
            );
            setStep(2);
          } else if (initialAsset.cap_id) {
            setCapIdInput(initialAsset.cap_id);
            setNameInput(initialAsset.name || initialAsset.cap_id);
            setDomainInput(initialAsset.domain || 'general');
            descEditedRef.current = false;
            setDescSourceTag('');
            setDescInput(initialAsset.description || '');
            setVersionInput(initialAsset.version || '1.0.1');
          }
        }
      } else {
        setErrorMsg(String(json?.detail || '拉取本地可发布资产失败'));
      }
    } catch (e) {
      setErrorMsg(e instanceof Error ? e.message : '网络请求失败');
    } finally {
      setLoadingAssets(false);
    }
  }, [initialAsset]);

  useEffect(() => {
    if (!open) return;
    setStep(1);
    setSelectedAsset(null);
    setSelectedDeps({});
    setPreviewData(null);
    setPushResult(null);
    setPushPercent(0);
    setPushStage('');
    setErrorMsg('');
    setAutoSanitize(false);
    setConfirmWarnLint(false);
    setIncludeSecret(false);
    setPublishImmediately(autoPublishAllowed);
    descEditedRef.current = false;
    setDescSourceTag('');
    loadAssets();
  }, [open, autoPublishAllowed, loadAssets]);

  const runPreview = useCallback(
    async (overrideAutoSanitize?: boolean) => {
      if (!selectedAsset) return;
      setPreviewing(true);
      setErrorMsg('');
      const deps = buildSyncedDependenciesPayload(
        selectedAsset,
        selectedDeps,
        versionInput,
        domainInput
      );

      try {
        const res = await apiFetch('/api/v1/edge/publisher/preview', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            cap_type: selectedAsset.cap_type,
            local_id: selectedAsset.local_id,
            version: versionInput.trim() || '1.0.0',
            auto_sanitize: overrideAutoSanitize ?? autoSanitize,
            include_secret: includeSecret,
            dependencies: deps,
          }),
        });
        const json = await res.json().catch(() => ({}));
        if (res.ok && json.success) {
          setPreviewData(json.data);
          if (!descEditedRef.current && json.data?.distilled_description) {
            setDescInput(String(json.data.distilled_description));
            if (json.data?.distill_source === 'llm' || json.data?.distill_source === 'rule') {
              setDescSourceTag(json.data.distill_source);
            }
          }
        } else {
          setErrorMsg(String(json?.detail || '打包预览与静态扫描失败'));
        }
      } catch (e) {
        setErrorMsg(e instanceof Error ? e.message : '预览异常');
      } finally {
        setPreviewing(false);
      }
    },
    [selectedAsset, selectedDeps, domainInput, versionInput, autoSanitize, includeSecret]
  );

  const handleDistillDescription = async () => {
    if (!selectedAsset) return;
    setDistillingDesc(true);
    setErrorMsg('');
    try {
      const res = await apiFetch('/api/v1/edge/publisher/distill-description', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          cap_type: selectedAsset.cap_type,
          local_id: selectedAsset.local_id,
          name: nameInput.trim() || selectedAsset.name,
          domain: domainInput.trim() || 'general',
          raw_description: selectedAsset.description || descInput,
          sanitized_meta: previewData?.sanitized_meta || {},
        }),
      });
      const json = await res.json().catch(() => ({}));
      if (res.ok && json.success && json.data?.distilled_description) {
        descEditedRef.current = false;
        setDescInput(String(json.data.distilled_description));
        setDescSourceTag(json.data.source === 'llm' ? 'llm' : 'rule');
      } else {
        setErrorMsg(String(json?.detail || '自然语言简介提炼失败'));
      }
    } catch (e) {
      setErrorMsg(e instanceof Error ? e.message : '简介提炼请求失败');
    } finally {
      setDistillingDesc(false);
    }
  };

  useEffect(() => {
    if (open && step === 2 && selectedAsset) {
      runPreview();
    }
  }, [open, step, selectedAsset, runPreview]);

  if (!open) return null;

  const handleSelectAsset = (asset: LocalPublishableAsset) => {
    setSelectedAsset(asset);
    const depMap: Record<string, boolean> = {};
    asset.dependencies.forEach((d) => {
      depMap[`${d.cap_type}:${d.local_id}`] = true;
    });
    setSelectedDeps(depMap);
    if (!initialAsset?.cap_id) {
      setCapIdInput('');
    }
    setNameInput(asset.name);
    setDomainInput(asset.domain || 'general');
    descEditedRef.current = false;
    setDescSourceTag('');
    setDescInput(asset.distilled_description || asset.description || '');
    setVersionInput(
      initialAsset?.version ||
        asset.suggested_next_version ||
        suggestNextVersion(
          asset.master_version_watermark || asset.master_published_version || asset.current_version
        )
    );
    setPreviewData(null);
    setConfirmWarnLint(false);
    setIncludeSecret(
      asset.cap_type === 'schema' ||
        asset.cap_type === 'mcp' ||
        (asset.cap_type === 'expert' && Boolean(asset.has_secret))
    );
    setErrorMsg('');
  };

  const trimmedCapId = capIdInput.trim();
  const isCapIdValid =
    !trimmedCapId ||
    (/^[A-Za-z0-9._-]+$/.test(trimmedCapId) &&
      !trimmedCapId.includes('..') &&
      trimmedCapId.length <= 64);

  const canProceedToStep3 = Boolean(
    selectedAsset &&
      nameInput.trim() &&
      versionInput.trim() &&
      isCapIdValid &&
      previewData &&
      previewData.lint_report.passed_hard_gate &&
      (previewData.lint_report.warn_count === 0 || confirmWarnLint || autoSanitize)
  );

  const handlePush = async () => {
    if (!selectedAsset) return;
    setSubmitting(true);
    setPushPercent(2);
    setPushStage('准备打包...');
    setErrorMsg('');
    const deps = buildSyncedDependenciesPayload(
      selectedAsset,
      selectedDeps,
      versionInput,
      domainInput
    );

    try {
      const res = await apiFetch('/api/v1/edge/publisher/push-stream', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          cap_id: capIdInput.trim() || undefined,
          cap_type: selectedAsset.cap_type,
          local_id: selectedAsset.local_id,
          name: nameInput.trim(),
          domain: domainInput.trim() || 'general',
          description: descInput.trim(),
          version: versionInput.trim() || '1.0.0',
          change_log: changeLogInput.trim(),
          auto_sanitize: autoSanitize,
          confirm_warn_lint: confirmWarnLint,
          include_secret: includeSecret,
          run_test_gate: runTestGate,
          publish_immediately: publishImmediately,
          source_feedback_ids: initialAsset?.source_feedback_ids || [],
          dependencies: deps,
        }),
      });

      const contentType = res.headers.get('content-type') || '';
      if (!res.ok || !contentType.includes('text/event-stream') || !res.body) {
        const json = await res.json().catch(() => ({}));
        setErrorMsg(formatApiErrorDetail(json?.detail, '推送主控市场失败'));
        return;
      }

      const reader = res.body.getReader();
      const decoder = new TextDecoder('utf-8');
      let buffer = '';
      let finalResult: Record<string, unknown> | null = null;
      let streamError = '';

      const processLine = (rawLine: string) => {
        const trimmed = rawLine.trim();
        if (!trimmed.startsWith('data:')) return;
        const jsonStr = trimmed.slice(5).trim();
        if (!jsonStr) return;
        try {
          const evt = JSON.parse(jsonStr) as {
            type?: string;
            percent?: number;
            stage?: string;
            detail?: unknown;
            result?: { success?: boolean; data?: Record<string, unknown>; detail?: unknown };
          };
          if (typeof evt.percent === 'number') {
            setPushPercent((prev) => Math.max(prev, Math.min(100, evt.percent ?? 0)));
          }
          if (evt.stage) {
            setPushStage(evt.stage);
          }
          if (evt.type === 'done' && evt.result) {
            if (evt.result.success === false) {
              streamError = formatApiErrorDetail(evt.result.detail, '推送主控市场失败');
            } else {
              finalResult = evt.result.data || {};
            }
          } else if (evt.type === 'error') {
            streamError = formatApiErrorDetail(evt.detail, '推送主控市场失败');
          }
        } catch {
          // 忽略非 JSON 心跳注释或残片
        }
      };

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split(/\r?\n/);
        buffer = lines.pop() ?? '';
        for (const line of lines) {
          processLine(line);
        }
      }
      if (buffer.trim()) {
        processLine(buffer);
      }

      if (streamError) {
        setErrorMsg(streamError);
        return;
      }
      if (!finalResult) {
        setErrorMsg('上传连接意外中断，未收到主控回执，请检查主控状态后重试');
        return;
      }

      setPushPercent(100);
      setPushResult(finalResult);
      setStep(4);
      onPublished?.(
        String((finalResult as Record<string, unknown>).cap_id || ''),
        String((finalResult as Record<string, unknown>).version || versionInput)
      );
    } catch (e) {
      setErrorMsg(e instanceof Error ? e.message : '网络上传异常');
    } finally {
      setSubmitting(false);
    }
  };

  const filteredAssets =
    filterType === 'all' ? assets : assets.filter((a) => a.cap_type === filterType);

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 dark:bg-black/75 p-4">
      <div
        className="w-full max-w-3xl max-h-[88vh] flex flex-col rounded-2xl border border-[var(--border-subtle)] bg-[var(--card-bg)] bg-surface-modal text-[var(--fg-primary)] shadow-2xl overflow-hidden"
        style={{ opacity: 1 }}
      >
        {/* 顶栏 */}
        <div className="flex items-center justify-between px-5 py-3.5 border-b border-[var(--border-subtle)]">
          <div className="flex items-center gap-2.5">
            <Upload className="w-4 h-4 text-emerald-500" />
            <div>
              <h2 className="text-sm font-semibold">推送本地能力至主控市场向导</h2>
              <p className="text-[11px] text-[var(--fg-secondary)]">
                自动脱敏打包 · 正则 Secret/PII 静态扫描 · Ed25519 签名流式直传
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="p-1.5 rounded-lg text-[var(--fg-secondary)] hover:text-[var(--fg-primary)] hover:bg-[var(--surface-hover)]"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* 步骤指示条 */}
        <div className="px-5 py-2.5 border-b border-[var(--border-subtle)] bg-[var(--bg-primary)] flex items-center gap-2 text-xs">
          {[
            { num: 1, label: '1. 选择能力资产' },
            { num: 2, label: '2. 脱敏与安全扫描' },
            { num: 3, label: '3. Test Gate 与上传策略' },
            { num: 4, label: '4. 上架结果回执' },
          ].map((s, idx) => (
            <React.Fragment key={s.num}>
              <span
                className={`px-2.5 py-1 rounded-lg font-medium ${
                  step === s.num
                    ? 'bg-[var(--fg-primary)] text-[var(--bg-primary)]'
                    : step > s.num
                      ? 'text-emerald-600 dark:text-emerald-400'
                      : 'text-[var(--fg-secondary)]'
                }`}
              >
                {s.label}
              </span>
              {idx < 3 && <ChevronRight className="w-3.5 h-3.5 text-[var(--fg-secondary)]" />}
            </React.Fragment>
          ))}
        </div>

        {/* 主体区域 */}
        <div className="flex-1 overflow-y-auto p-5 space-y-4 text-xs">
          {errorMsg && (
            <div className="p-3 rounded-xl border border-rose-500/40 bg-rose-500/10 text-rose-500 flex items-start gap-2">
              <ShieldAlert className="w-4 h-4 mt-0.5 shrink-0" />
              <span>{errorMsg}</span>
            </div>
          )}

          {/* Step 1: 资产与依赖选择 */}
          {step === 1 && (
            <div className="space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-1.5">
                  {[
                    { id: 'all', label: '全部' },
                    { id: 'expert', label: '数字专家' },
                    { id: 'skill', label: '技能包' },
                    { id: 'kb', label: '知识库' },
                    { id: 'wiki', label: 'Wiki' },
                    { id: 'schema', label: 'Schema' },
                    { id: 'mcp', label: 'MCP' },
                  ].map((t) => (
                    <button
                      key={t.id}
                      type="button"
                      onClick={() => setFilterType(t.id)}
                      className={`px-2.5 py-1 rounded-lg border transition-colors ${
                        filterType === t.id
                          ? 'bg-[var(--fg-primary)] text-[var(--bg-primary)] border-transparent font-medium'
                          : 'border-[var(--border-subtle)] text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]'
                      }`}
                    >
                      {t.label}
                    </button>
                  ))}
                </div>
                <span className="text-[11px] text-[var(--fg-secondary)]">
                  共发现 {filteredAssets.length} 项自建可发布资产（已自动过滤系统自带与托管资产）
                </span>
              </div>

              {loadingAssets ? (
                <div className="py-10 text-center text-[var(--fg-secondary)]">正在扫描本地工作区与资产库...</div>
              ) : filteredAssets.length === 0 ? (
                <div className="py-10 text-center rounded-xl border border-dashed border-[var(--border-subtle)] text-[var(--fg-secondary)]">
                  暂无符合条件的自建本地资产（系统默认内置专家/技能/MCP 及主控下发只读托管资产无需上传）
                </div>
              ) : (
                <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
                  {filteredAssets.map((asset) => {
                    const isSelected =
                      selectedAsset?.cap_type === asset.cap_type &&
                      selectedAsset?.local_id === asset.local_id;
                    return (
                      <button
                        key={`${asset.cap_type}:${asset.local_id}`}
                        type="button"
                        onClick={() => handleSelectAsset(asset)}
                        className={`text-left p-3 rounded-xl border transition-all space-y-1 ${
                          isSelected
                            ? 'border-emerald-500 bg-emerald-500/10'
                            : 'border-[var(--border-subtle)] bg-[var(--bg-primary)] hover:border-[var(--fg-secondary)]'
                        }`}
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-semibold truncate">{asset.name}</span>
                          <div className="flex items-center gap-1 shrink-0">
                            {(asset.master_published_version || asset.master_version_watermark) && (
                              <span className="px-1.5 py-0.5 rounded bg-sky-500/10 text-sky-600 dark:text-sky-400 font-mono text-[10px]">
                                线上 v{asset.master_published_version || asset.master_version_watermark} → v
                                {asset.suggested_next_version || suggestNextVersion(asset.master_version_watermark)}
                              </span>
                            )}
                            <span className="px-1.5 py-0.5 rounded border border-[var(--border-subtle)] font-mono text-[10px]">
                              {asset.cap_type}
                            </span>
                          </div>
                        </div>
                        <p className="text-[11px] text-[var(--fg-secondary)] line-clamp-2">
                          {asset.distilled_description || asset.description || asset.local_id}
                        </p>
                        {asset.dependencies.length > 0 && (
                          <div className="text-[10px] text-emerald-600 dark:text-emerald-400">
                            检测到 {asset.dependencies.length} 项关联依赖可连带上架
                          </div>
                        )}
                      </button>
                    );
                  })}
                </div>
              )}

              {selectedAsset && selectedAsset.dependencies.length > 0 && (
                <div className="p-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)] space-y-2">
                  <div className="font-semibold flex items-center gap-1.5">
                    <PackageCheck className="w-3.5 h-3.5 text-emerald-500" />
                    <span>勾选随「{selectedAsset.name}」联动打包上架的底层依赖</span>
                  </div>
                  {selectedAsset.cap_type === 'expert' && (
                    <div className="p-2 rounded-lg border border-emerald-500/30 bg-emerald-500/10 text-[11px] text-emerald-600 dark:text-emerald-400 leading-relaxed">
                      上传数字专家将自动打包全套配套能力（人设、规则、Wiki 空间、知识库、数据结构及 Auto Ontology 连接凭据），并在客户端零配置开箱即用。随专家打包的子组件默认设为“仅随专家交付”不在市场主目录刷屏；开发机绝对路径与本地 STDIO 命令型 MCP 将自动安全隔离。
                    </div>
                  )}
                  <div className="flex flex-wrap gap-2">
                    {selectedAsset.dependencies.map((dep) => {
                      const key = `${dep.cap_type}:${dep.local_id}`;
                      return (
                        <label
                          key={key}
                          className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--card-bg)] cursor-pointer"
                        >
                          <input
                            type="checkbox"
                            checked={Boolean(selectedDeps[key])}
                            onChange={(e) =>
                              setSelectedDeps((prev) => ({ ...prev, [key]: e.target.checked }))
                            }
                          />
                          <span className="font-mono text-[10px] text-[var(--fg-secondary)]">
                            {dep.cap_type}
                          </span>
                          <span>{dep.name}</span>
                          <span className="font-mono text-[10px] text-emerald-600 dark:text-emerald-400">
                            → v{resolveDepTargetVersion(dep, versionInput)}
                          </span>
                          {dep.has_secret && (
                            <span
                              className="inline-flex items-center gap-0.5 text-[10px] text-amber-500"
                              title="包含连接地址/密钥，将自动加密写入主控保险箱"
                            >
                              <Lock className="w-2.5 h-2.5" />
                              <span>零明文托管</span>
                            </span>
                          )}
                        </label>
                      );
                    })}
                  </div>
                </div>
              )}
            </div>
          )}

          {/* Step 2: 元数据与静态扫描 */}
          {step === 2 && selectedAsset && (
            <div className="space-y-3">
              <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                <div className="space-y-1">
                  <label className="text-[11px] font-medium text-[var(--fg-secondary)]">能力名称</label>
                  <input
                    value={nameInput}
                    onChange={(e) => setNameInput(e.target.value)}
                    className="w-full px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)]"
                  />
                </div>
                <div className="space-y-1">
                  <label className="text-[11px] font-medium text-[var(--fg-secondary)]">
                    能力 ID（留空自动生成，升级请保持一致）
                  </label>
                  <input
                    value={capIdInput}
                    onChange={(e) => setCapIdInput(e.target.value)}
                    placeholder={
                      previewData?.suggested_cap_id
                        ? `留空自动生成：${previewData.suggested_cap_id}`
                        : `${selectedAsset.cap_type}_...（仅限英文/数字/_/-）`
                    }
                    disabled={Boolean(initialAsset?.cap_id)}
                    className={`w-full px-3 py-1.5 rounded-xl border bg-[var(--bg-primary)] font-mono disabled:opacity-60 ${
                      isCapIdValid ? 'border-[var(--border-subtle)]' : 'border-rose-500 text-rose-500'
                    }`}
                  />
                  {!isCapIdValid && (
                    <p className="text-[10px] text-rose-500">
                      能力 ID 仅支持英文字母、数字、点(.)、下划线(_)和连字符(-)，不可包含中文、空格或 ..（长度 ≤ 64）
                    </p>
                  )}
                </div>
                <div className="space-y-1">
                  <label className="text-[11px] font-medium text-[var(--fg-secondary)]">业务领域 (domain)</label>
                  <input
                    value={domainInput}
                    onChange={(e) => setDomainInput(e.target.value)}
                    placeholder="general / fencing / ops"
                    className="w-full px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)]"
                  />
                </div>
                <div className="space-y-1">
                  <div className="flex items-center justify-between gap-2">
                    <label className="text-[11px] font-medium text-[var(--fg-secondary)]">发布版本号</label>
                    {(selectedAsset.master_published_version || selectedAsset.master_version_watermark) && (
                      <span className="text-[10px] font-mono text-sky-600 dark:text-sky-400">
                        {selectedAsset.master_published_version
                          ? `主控线上当前 v${selectedAsset.master_published_version}`
                          : `主控历史最高 v${selectedAsset.master_version_watermark}`}
                        {selectedAsset.suggested_next_version
                          ? ` · 已推荐递增 v${selectedAsset.suggested_next_version}`
                          : ''}
                      </span>
                    )}
                  </div>
                  <input
                    value={versionInput}
                    onChange={(e) => setVersionInput(e.target.value)}
                    placeholder={selectedAsset.suggested_next_version || '1.0.0'}
                    className="w-full px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)] font-mono"
                  />
                </div>
              </div>

              <div className="space-y-1">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <label className="text-[11px] font-medium text-[var(--fg-secondary)]">
                      市场展示简介（自然语言）与变更日志
                    </label>
                    {descSourceTag && (
                      <span className="px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-500 text-[10px]">
                        {descSourceTag === 'llm' ? 'AI 已提炼自然语言' : '已自动清洗摘要'}
                      </span>
                    )}
                  </div>
                  <div className="flex items-center gap-2">
                    {descInput.trim().length > 980 && (
                      <span className="text-[10px] text-amber-500">
                        当前介绍 {descInput.trim().length} 字，将自动摘要至市场卡片并在元数据中保留全文
                      </span>
                    )}
                    <button
                      type="button"
                      disabled={distillingDesc || previewing}
                      onClick={handleDistillDescription}
                      className="px-2 py-0.5 rounded-lg border border-emerald-500/40 bg-emerald-500/10 text-emerald-500 hover:bg-emerald-500/15 text-[11px] flex items-center gap-1 disabled:opacity-50"
                    >
                      <Sparkles className={`w-3 h-3 ${distillingDesc ? 'animate-spin' : ''}`} />
                      <span>{distillingDesc ? '提炼中...' : 'AI 提炼自然语言简介'}</span>
                    </button>
                  </div>
                </div>
                <textarea
                  rows={3}
                  value={descInput}
                  onChange={(e) => {
                    descEditedRef.current = true;
                    setDescSourceTag('');
                    setDescInput(e.target.value);
                  }}
                  placeholder="简要描述能力适用场景（将作为能力市场卡片介绍，建议保持通顺简洁的自然语言）"
                  className="w-full px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)] mb-1.5 resize-y"
                />
                <input
                  value={changeLogInput}
                  onChange={(e) => setChangeLogInput(e.target.value)}
                  placeholder="本版本更新说明（如：针对客户端反馈补全了 U10 竞赛规则）"
                  className="w-full px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)]"
                />
              </div>

              {(selectedAsset.cap_type === 'schema' ||
                selectedAsset.cap_type === 'mcp' ||
                (selectedAsset.cap_type === 'expert' && selectedAsset.has_secret)) && (
                <label className="flex items-center gap-2 p-2.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)] cursor-pointer">
                  <input
                    type="checkbox"
                    checked={includeSecret}
                    onChange={(e) => setIncludeSecret(e.target.checked)}
                  />
                  <Lock className="w-3.5 h-3.5 text-amber-500" />
                  <span>
                    {selectedAsset.cap_type === 'expert'
                      ? '同步将专家关联的 Auto Ontology / 远程 MCP 连接凭据交由主控保险箱零明文密封托管（客户端免配置内存直连）'
                      : '同步将该能力的连接凭据交由主控保险箱密封托管（AES-256-GCM 入库，仅 X25519 密传授权节点内存）'}
                  </span>
                </label>
              )}

              {/* 静态扫描报告 */}
              <div className="p-3.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)] space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="font-semibold flex items-center gap-1.5">
                    {previewing ? (
                      <span>正在打包并执行正则静态密钥/PII 扫描...</span>
                    ) : previewData?.lint_report.passed_hard_gate ? (
                      <>
                        <ShieldCheck className="w-4 h-4 text-emerald-500" />
                        <span>
                          静态安全扫描：高危硬拦截 0 处 · 风险提示 {previewData.lint_report.warn_count} 处
                        </span>
                      </>
                    ) : (
                      <>
                        <ShieldAlert className="w-4 h-4 text-rose-500" />
                        <span>
                          静态扫描拦截：检测到 {previewData?.lint_report.block_count || 0} 处高危密钥/私钥/含密 URI！
                        </span>
                      </>
                    )}
                  </div>

                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => {
                        const next = !autoSanitize;
                        setAutoSanitize(next);
                        runPreview(next);
                      }}
                      className={`px-2.5 py-1 rounded-lg border text-[11px] flex items-center gap-1 ${
                        autoSanitize
                          ? 'bg-emerald-600 text-white border-transparent'
                          : 'border-[var(--border-subtle)] hover:bg-[var(--surface-hover)]'
                      }`}
                    >
                      <Sparkles className="w-3 h-3" />
                      <span>{autoSanitize ? '已启用自动脱敏替换' : '一键安全脱敏'}</span>
                    </button>
                    <button
                      type="button"
                      onClick={() => setShowMetaJson((v) => !v)}
                      className="px-2.5 py-1 rounded-lg border border-[var(--border-subtle)] text-[11px] hover:bg-[var(--surface-hover)]"
                    >
                      {showMetaJson ? '收起脱敏 JSON' : '预览脱敏清单'}
                    </button>
                  </div>
                </div>

                {previewData && previewData.artifact_size_bytes > 0 && (
                  <div className="text-[11px] font-mono text-[var(--fg-secondary)]">
                    归档包：{previewData.bundle_filename} · 大小：
                    {(previewData.artifact_size_bytes / 1024).toFixed(1)} KB · SHA256：
                    {previewData.artifact_sha256.slice(0, 16)}...
                  </div>
                )}

                {previewData && previewData.lint_report.findings.length > 0 && (
                  <div className="space-y-1.5 max-h-36 overflow-y-auto">
                    {previewData.lint_report.findings.map((f, idx) => (
                      <div
                        key={`${f.field}-${f.rule_id}-${idx}`}
                        className={`px-2.5 py-1.5 rounded-lg border text-[11px] flex items-center justify-between gap-2 ${
                          f.severity === 'BLOCK'
                            ? 'border-rose-500/40 bg-rose-500/10 text-rose-500'
                            : 'border-amber-500/40 bg-amber-500/10 text-amber-600 dark:text-amber-400'
                        }`}
                      >
                        <div>
                          <span className="font-mono font-semibold mr-1.5">[{f.severity}]</span>
                          <span>{f.label}</span>
                          <span className="ml-1.5 opacity-80 font-mono">({f.field})</span>
                        </div>
                        <span className="font-mono">{f.masked_sample}</span>
                      </div>
                    ))}
                  </div>
                )}

                {previewData && previewData.lint_report.warn_count > 0 && !autoSanitize && (
                  <label className="flex items-center gap-2 pt-1 text-[11px] text-amber-600 dark:text-amber-400 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={confirmWarnLint}
                      onChange={(e) => setConfirmWarnLint(e.target.checked)}
                    />
                    <AlertTriangle className="w-3.5 h-3.5" />
                    <span>我已核对以上内网地址/PII 提示，确认不含机密并继续提交</span>
                  </label>
                )}

                {showMetaJson && previewData && (
                  <pre className="p-2.5 rounded-lg bg-[var(--card-bg)] border border-[var(--border-subtle)] text-[10px] font-mono max-h-40 overflow-auto">
                    {JSON.stringify(previewData.sanitized_meta, null, 2)}
                  </pre>
                )}
              </div>
            </div>
          )}

          {/* Step 3: 上传策略与发布门禁 */}
          {step === 3 && selectedAsset && (
            <div className="space-y-3">
              <div className="p-3.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)] space-y-2">
                <div className="font-semibold">推送确认清单</div>
                <div className="grid grid-cols-2 gap-2 text-[11px] text-[var(--fg-secondary)]">
                  <div>类型：{CAP_TYPE_LABELS[selectedAsset.cap_type] || selectedAsset.cap_type}</div>
                  <div>名称：{nameInput}</div>
                  <div className="font-mono">
                    能力 ID：{trimmedCapId || previewData?.suggested_cap_id || '自动生成'}
                  </div>
                  <div>领域：{domainInput}</div>
                  <div>版本：v{versionInput}</div>
                </div>
              </div>

              <label className="flex items-start gap-2.5 p-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)] cursor-pointer">
                <input
                  type="checkbox"
                  checked={runTestGate}
                  onChange={(e) => setRunTestGate(e.target.checked)}
                  className="mt-0.5"
                />
                <div>
                  <div className="font-medium">提交后立即执行主控自动化 Test Gate 合规检查</div>
                  <div className="text-[11px] text-[var(--fg-secondary)]">
                    校验归档包 SHA-256 完整性、人设/Schema/Runbook 字段结构完整性
                  </div>
                </div>
              </label>

              <label className="flex items-start gap-2.5 p-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-primary)] cursor-pointer">
                <input
                  type="checkbox"
                  checked={publishImmediately}
                  onChange={(e) => setPublishImmediately(e.target.checked)}
                  className="mt-0.5"
                />
                <div>
                  <div className="font-medium">
                    Test Gate 通过后尝试直接上架发布上线
                    {!autoPublishAllowed && (
                      <span className="ml-2 px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-600 dark:text-amber-400 text-[10px]">
                        当前节点仅具草稿提交权，将进入待主控终审态
                      </span>
                    )}
                  </div>
                  <div className="text-[11px] text-[var(--fg-secondary)]">
                    若本节点在主控开启「直通上架白名单」或属于总部管理员节点，将立即原子发布给市场授权客户端；否则保留为已过检草稿等待主控点发布
                  </div>
                </div>
              </label>
            </div>
          )}

          {/* Step 4: 结果回执 */}
          {step === 4 && pushResult && (
            <div className="p-5 rounded-2xl border border-emerald-500/40 bg-emerald-500/10 space-y-3 text-center">
              <CheckCircle2 className="w-9 h-9 text-emerald-500 mx-auto" />
              <div className="text-sm font-semibold">
                {pushResult.published
                  ? `能力 ${String(pushResult.cap_id)}@v${String(pushResult.effective_version || pushResult.version)} 已通过 Test Gate 并发布上线！`
                  : `能力草稿 ${String(pushResult.cap_id)}@v${String(pushResult.effective_version || pushResult.version)} 已推送至主控端！`}
              </div>
              {Boolean(pushResult.auto_bumped_from) && (
                <div className="text-[11px] text-emerald-700 dark:text-emerald-300">
                  系统已自动将版本号从 v{String(pushResult.auto_bumped_from)} 递增至 v
                  {String(pushResult.effective_version || pushResult.version)}，所有已授权客户端将在同步策略后收到新版本更新提醒。
                </div>
              )}
              <p className="text-[11px] text-[var(--fg-secondary)]">
                {pushResult.requires_admin_review
                  ? '提示：Test Gate 已处理，因当前节点未开启直通上架白名单，请在主控台「多版本能力发布中心」点击最终上架。'
                  : '你可在「我的发布与观测」页签实时查看该能力的下载量、调用统计、操作日志与智能体使用反馈。'}
              </p>
            </div>
          )}
        </div>

        {/* 底栏动作 */}
        <div className="px-5 py-3.5 border-t border-[var(--border-subtle)] flex items-center justify-between text-xs">
          <div>
            {step > 1 && step < 4 && (
              <button
                type="button"
                disabled={submitting}
                onClick={() => setStep((prev) => (prev === 3 ? 2 : 1))}
                className="px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] hover:bg-[var(--surface-hover)] disabled:opacity-40"
              >
                上一步
              </button>
            )}
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={onClose}
              className="px-3 py-1.5 rounded-xl border border-[var(--border-subtle)] hover:bg-[var(--surface-hover)]"
            >
              {step === 4 ? '完成关闭' : '取消'}
            </button>
            {step === 1 && (
              <button
                type="button"
                disabled={!selectedAsset}
                onClick={() => setStep(2)}
                className="px-4 py-1.5 rounded-xl bg-[var(--fg-primary)] text-[var(--bg-primary)] font-semibold disabled:opacity-40"
              >
                下一步：脱敏与扫描
              </button>
            )}
            {step === 2 && (
              <button
                type="button"
                disabled={!canProceedToStep3 || previewing}
                onClick={() => setStep(3)}
                className="px-4 py-1.5 rounded-xl bg-[var(--fg-primary)] text-[var(--bg-primary)] font-semibold disabled:opacity-40"
              >
                下一步：确认上传策略
              </button>
            )}
            {step === 3 && (
              <button
                type="button"
                disabled={submitting}
                onClick={handlePush}
                title={submitting && pushStage ? `${pushStage} (${pushPercent}%)` : '打包并推送能力至主控市场'}
                className={`relative overflow-hidden px-4 py-1.5 rounded-xl font-semibold text-white flex items-center justify-center gap-1.5 min-w-[184px] transition-colors ${
                  submitting
                    ? 'bg-emerald-900/90 border border-emerald-500/40 cursor-wait'
                    : 'bg-emerald-600 hover:bg-emerald-500'
                }`}
              >
                {submitting && (
                  <span
                    className="absolute inset-y-0 left-0 bg-emerald-500/85 transition-all duration-200 ease-out"
                    style={{ width: `${Math.max(4, Math.min(100, pushPercent))}%` }}
                  />
                )}
                <span className="relative z-10 flex items-center gap-1.5 tabular-nums">
                  {submitting ? (
                    <>
                      <Loader2 className="w-3.5 h-3.5 animate-spin" />
                      <span>
                        {pushPercent < 20
                          ? `打包扫描 ${pushPercent}%`
                          : pushPercent < 88
                            ? `上传中 ${pushPercent}%`
                            : `合规校验 ${pushPercent}%`}
                      </span>
                    </>
                  ) : (
                    <>
                      <Rocket className="w-3.5 h-3.5" />
                      <span>立即推送至主控市场</span>
                    </>
                  )}
                </span>
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

