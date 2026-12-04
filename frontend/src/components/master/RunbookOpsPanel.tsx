'use client';

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertCircle,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Copy,
  KeyRound,
  Loader2,
  Plus,
  RefreshCw,
  Rocket,
  Terminal,
} from 'lucide-react';
import { apiFetch } from '@/utils/apiClient';
import {
  bumpPatchSemver,
  DEFAULT_SAFE_PARAM_PATTERN,
  extractPlaceholders,
  PARAM_PATTERN_PRESETS,
  parseJsonObject,
  parseSshConnectString,
  RunbookCapabilityItem,
  RunbookSpec,
  SSH_CMD_PRESETS,
  SshCmdPreset,
} from './runbook-utils';
import { RunbookListSection } from './RunbookListSection';
import { RunbookTestExecuteDrawer } from './RunbookTestExecuteDrawer';

interface RunbookOpsPanelProps {
  capabilities?: RunbookCapabilityItem[];
  onUpdated?: () => void;
}

interface ParamDraftConfig {
  pattern: string;
  description: string;
}

/**
 * 主控端 Runbook 定时对账与远程 SSH 运维编排台（含配置向导、列表管理、修订与试跑）
 */
export function RunbookOpsPanel({ capabilities: propCapabilities, onUpdated }: RunbookOpsPanelProps) {
  const [localCapabilities, setLocalCapabilities] = useState<RunbookCapabilityItem[]>([]);
  const [name, setName] = useState('');
  const [kind, setKind] = useState<'reconcile' | 'ssh_ops'>('ssh_ops');
  const [riskLevel, setRiskLevel] = useState<'read_only' | 'mutation'>('read_only');
  const [authMode, setAuthMode] = useState<'private_key' | 'token_gateway'>('private_key');
  const [pasteConnectStr, setPasteConnectStr] = useState('');
  const [host, setHost] = useState('');
  const [port, setPort] = useState('22');
  const [username, setUsername] = useState('ops_readonly');
  const [hostPubKey, setHostPubKey] = useState('');
  const [hostKeyFp, setHostKeyFp] = useState('');
  const [privKeyPem, setPrivKeyPem] = useState('');
  const [generatedPubKey, setGeneratedPubKey] = useState('');
  const [cmdTemplate, setCmdTemplate] = useState('ps -ef | grep {{proc_name}}');
  const [paramConfigs, setParamConfigs] = useState<Record<string, ParamDraftConfig>>({
    proc_name: {
      pattern: DEFAULT_SAFE_PARAM_PATTERN,
      description: '受控参数白名单',
    },
  });
  const [cronExpr, setCronExpr] = useState('0 8 * * *');
  const [cronEnabled, setCronEnabled] = useState(false);

  // 修订模式状态
  const [editingCap, setEditingCap] = useState<RunbookCapabilityItem | null>(null);
  const [revisionVersion, setRevisionVersion] = useState('1.0.1');
  const [revisionChangeLog, setRevisionChangeLog] = useState('');
  const [reuseVaultSecret, setReuseVaultSecret] = useState(false);
  const [vaultOriginHost, setVaultOriginHost] = useState('');
  const [vaultOriginPort, setVaultOriginPort] = useState('22');

  // 界面状态
  const [showForm, setShowForm] = useState(false);
  const [showManualHostGuide, setShowManualHostGuide] = useState(false);
  const [showManualKeyGuide, setShowManualKeyGuide] = useState(false);
  const [guideOsTab, setGuideOsTab] = useState<'linux' | 'windows'>('linux');
  const [probingHostKey, setProbingHostKey] = useState(false);
  const [generatingKey, setGeneratingKey] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [busyActionKey, setBusyActionKey] = useState('');
  const [copiedKey, setCopiedKey] = useState('');

  const [statusMsg, setStatusMsg] = useState('');
  const [statusIsError, setStatusIsError] = useState(false);
  const [createdCapId, setCreatedCapId] = useState('');
  const [createdVersion, setCreatedVersion] = useState('1.0.0');

  // 管理员试跑面板目标
  const [testExecTarget, setTestExecTarget] = useState<RunbookCapabilityItem | null>(null);

  const loadSelfCapabilities = useCallback(async () => {
    try {
      const res = await apiFetch('/api/v1/master/admin/capabilities');
      if (res.ok) {
        const json = await res.json().catch(() => ({}));
        setLocalCapabilities(Array.isArray(json?.data) ? json.data : []);
      }
    } catch {
      // 忽略拉取异常，保留当前视图
    }
  }, []);

  useEffect(() => {
    if (propCapabilities === undefined) {
      loadSelfCapabilities();
    }
  }, [propCapabilities, loadSelfCapabilities]);

  const allCapabilities = propCapabilities ?? localCapabilities;
  const runbooks = useMemo(
    () => allCapabilities.filter((c) => c.cap_type === 'runbook'),
    [allCapabilities]
  );

  // 当列表为空时默认展开新建表单
  useEffect(() => {
    if (runbooks.length === 0 && !editingCap) {
      setShowForm(true);
    }
  }, [runbooks.length, editingCap]);

  // 自动跟随 command_template 中的 {{var}} 维护参数配置字典
  const detectedPlaceholders = useMemo(() => extractPlaceholders(cmdTemplate), [cmdTemplate]);

  useEffect(() => {
    setParamConfigs((prev) => {
      const next: Record<string, ParamDraftConfig> = {};
      for (const ph of detectedPlaceholders) {
        next[ph] = prev[ph] ?? {
          pattern: DEFAULT_SAFE_PARAM_PATTERN,
          description: `参数 ${ph} 白名单`,
        };
      }
      return next;
    });
  }, [detectedPlaceholders]);

  // 若在修订模式且用户改动了 Host 或 Port，强制取消沿用原密文并要求重新获取 Host 公钥
  useEffect(() => {
    if (!editingCap || !reuseVaultSecret) return;
    if (host.trim() !== vaultOriginHost.trim() || port.trim() !== vaultOriginPort.trim()) {
      setReuseVaultSecret(false);
      setHostPubKey('');
      setHostKeyFp('');
      setStatusIsError(false);
      setStatusMsg('检测到目标 Host 或端口已变更，已自动取消凭据沿用，请重新探测 Host 公钥并填写凭据。');
    }
  }, [editingCap, reuseVaultSecret, host, port, vaultOriginHost, vaultOriginPort]);

  const setBanner = (msg: string, isError = false) => {
    setStatusMsg(msg);
    setStatusIsError(isError);
  };

  const handleCopyText = async (key: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedKey(key);
      setTimeout(() => setCopiedKey(''), 1800);
    } catch {
      setBanner('浏览器剪贴板写入受限，请手动选中复制。', true);
    }
  };

  const refreshAll = () => {
    if (onUpdated) {
      onUpdated();
    } else {
      void loadSelfCapabilities();
    }
  };

  const handleParseConnectString = (rawVal: string) => {
    setPasteConnectStr(rawVal);
    const parsed = parseSshConnectString(rawVal);
    if (!parsed) return;
    if (parsed.host) setHost(parsed.host);
    if (parsed.port) setPort(parsed.port);
    if (parsed.username) setUsername(parsed.username);
    if (parsed.authMode) setAuthMode(parsed.authMode);
    setBanner(
      `已自动拆解连接串：Host=${parsed.host || ''}，端口=${parsed.port || '22'}，用户名=${parsed.username || ''}${
        parsed.authMode === 'token_gateway' ? '（已识别为 Token 无私钥网关）' : ''
      }`
    );
  };

  const handleApplyCmdPreset = (preset: SshCmdPreset) => {
    setKind('ssh_ops');
    setRiskLevel(preset.riskLevel);
    setCmdTemplate(preset.commandTemplate);
    if (!name.trim()) {
      setName(preset.defaultName);
    }
    const nextParams: Record<string, ParamDraftConfig> = {};
    for (const [k, v] of Object.entries(preset.defaultParams)) {
      nextParams[k] = { pattern: v.pattern, description: v.description };
    }
    setParamConfigs(nextParams);
  };

  const handleProbeHostKey = async () => {
    const cleanHost = host.trim();
    const portNum = Number.parseInt(port.trim() || '22', 10);
    if (!cleanHost) {
      setBanner('请先填写目标 Host / IP（或粘贴连接串自动拆解）', true);
      return;
    }
    if (!Number.isFinite(portNum) || portNum < 1 || portNum > 65535) {
      setBanner('SSH 端口必须为 1–65535 之间的整数', true);
      return;
    }
    setProbingHostKey(true);
    try {
      const res = await apiFetch('/api/v1/master/admin/runbooks/ssh/probe-host-key', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ host: cleanHost, port: portNum }),
      });
      const json = await res.json().catch(() => ({}));
      if (!res.ok) {
        setBanner(`探测 Host 公钥失败：${String(json?.detail || res.statusText)}`, true);
        return;
      }
      const pub = String(json?.data?.host_public_key || '');
      const fp = String(json?.data?.fingerprint_sha256 || '');
      setHostPubKey(pub);
      setHostKeyFp(fp);
      setBanner(`已成功获取 ${cleanHost}:${portNum} 的 Host 公钥（${fp || '已校验'}）`);
    } catch (err) {
      setBanner(`探测网络异常：${err instanceof Error ? err.message : String(err)}`, true);
    } finally {
      setProbingHostKey(false);
    }
  };

  const handleGenerateKeypair = async () => {
    setGeneratingKey(true);
    try {
      const res = await apiFetch('/api/v1/master/admin/runbooks/ssh/generate-keypair', {
        method: 'POST',
      });
      const json = await res.json().catch(() => ({}));
      if (!res.ok) {
        setBanner(`生成运维密钥失败：${String(json?.detail || res.statusText)}`, true);
        return;
      }
      setPrivKeyPem(String(json?.data?.private_key_pem || ''));
      setGeneratedPubKey(String(json?.data?.public_key_openssh || ''));
      setBanner(
        authMode === 'token_gateway'
          ? '已生成合规 Ed25519 门禁占位私钥（Token 网关模式无需向目标平台上传公钥）'
          : '已生成专用 Ed25519 私钥并自动填入；请复制下方公钥授权命令到目标服务器执行'
      );
    } catch (err) {
      setBanner(`生成密钥异常：${err instanceof Error ? err.message : String(err)}`, true);
    } finally {
      setGeneratingKey(false);
    }
  };

  const buildRunbookMeta = (rbId: string): Record<string, unknown> => {
    if (kind === 'reconcile') {
      return {
        runbook_id: rbId,
        runbook_kind: 'reconcile',
        risk_level: 'read_only',
        trigger_modes: ['cron', 'manual'],
        schedule: { enabled: true, cron: cronExpr.trim(), timezone: 'Asia/Shanghai' },
        reconcile_spec: {
          skill_name: 'regulation-biz-reconciliation',
          target_profiles: ['default'],
          diff_threshold: 1,
        },
      };
    }

    const paramsSchema: Record<string, { type: 'string'; pattern: string; description: string }> = {};
    for (const ph of detectedPlaceholders) {
      const cfg = paramConfigs[ph];
      paramsSchema[ph] = {
        type: 'string',
        pattern: (cfg?.pattern || DEFAULT_SAFE_PARAM_PATTERN).trim(),
        description: (cfg?.description || `参数 ${ph}`).trim(),
      };
    }

    return {
      runbook_id: rbId,
      runbook_kind: 'ssh_ops',
      risk_level: riskLevel,
      trigger_modes: ['im', 'manual'],
      schedule: {
        enabled: riskLevel === 'read_only' && cronEnabled,
        cron: riskLevel === 'read_only' && cronEnabled ? cronExpr.trim() : '',
      },
      ssh_ops_spec: {
        vault_ref: `vault_${rbId}`,
        command_template: cmdTemplate.trim(),
        timeout_seconds: 30,
        max_output_bytes: 8192,
        params_schema: paramsSchema,
      },
    };
  };

  const startReviseRunbook = (cap: RunbookCapabilityItem) => {
    const targetVerObj =
      (cap.versions || []).find((v) => v.version === cap.latest_draft_version) ||
      (cap.versions || []).find((v) => v.version === cap.published_version) ||
      cap.versions?.[0];
    const spec = parseJsonObject<RunbookSpec>(targetVerObj?.sanitized_meta_json);
    const hasVault = Boolean(cap.vault_summary?.has_secret);
    const curHost = String(cap.vault_summary?.host || '');
    const curPort = String(cap.vault_summary?.port || 22);
    const curUser = String(cap.vault_summary?.username || 'ops_readonly');
    const curAuth = cap.vault_summary?.auth_mode === 'token_gateway' ? 'token_gateway' : 'private_key';

    setEditingCap(cap);
    setShowForm(true);
    setName(cap.name);
    setKind(spec?.runbook_kind === 'reconcile' ? 'reconcile' : 'ssh_ops');
    setRiskLevel(spec?.risk_level === 'mutation' ? 'mutation' : 'read_only');
    setRevisionVersion(bumpPatchSemver(targetVerObj?.version || cap.published_version || '1.0.0'));
    setRevisionChangeLog('');

    setHost(curHost);
    setPort(curPort);
    setUsername(curUser);
    setAuthMode(curAuth);
    setVaultOriginHost(curHost);
    setVaultOriginPort(curPort);
    setReuseVaultSecret(hasVault);
    setHostPubKey('');
    setHostKeyFp(cap.vault_summary?.host_key_fingerprint || '');
    setPrivKeyPem('');
    setGeneratedPubKey('');

    if (spec?.ssh_ops_spec) {
      setCmdTemplate(spec.ssh_ops_spec.command_template || '');
      const nextParams: Record<string, ParamDraftConfig> = {};
      const phs = extractPlaceholders(spec.ssh_ops_spec.command_template || '');
      for (const ph of phs) {
        const existingP = spec.ssh_ops_spec.params_schema?.[ph];
        nextParams[ph] = {
          pattern: existingP?.pattern || DEFAULT_SAFE_PARAM_PATTERN,
          description: existingP?.description || `参数 ${ph}`,
        };
      }
      setParamConfigs(nextParams);
    }
    setCronEnabled(Boolean(spec?.schedule?.enabled));
    if (spec?.schedule?.cron) setCronExpr(spec.schedule.cron);
    setBanner(`正在基于 ${cap.cap_id} 创建修订版本，可直接修改命令或参数；默认安全沿用原加密凭据。`);
  };

  const resetCreateMode = () => {
    setEditingCap(null);
    setReuseVaultSecret(false);
    setVaultOriginHost('');
    setVaultOriginPort('22');
    setHostPubKey('');
    setHostKeyFp('');
    setPrivKeyPem('');
    setGeneratedPubKey('');
    setRevisionChangeLog('');
  };

  const handleSubmitForm = async (e: React.FormEvent) => {
    e.preventDefault();
    setSubmitting(true);
    setBanner('');
    try {
      const rbId = editingCap ? editingCap.cap_id : `rb_${Math.random().toString(36).slice(2, 10)}`;
      const sanitizedMeta = buildRunbookMeta(rbId);

      const needNewSecret = kind === 'ssh_ops' && (!editingCap || !reuseVaultSecret);
      const sshSecretPayload = needNewSecret
        ? {
            host: host.trim(),
            port: Number(port) || 22,
            username: username.trim(),
            auth_mode: authMode,
            host_public_key: hostPubKey.trim(),
            private_key_pem: privKeyPem.trim(),
          }
        : undefined;

      if (editingCap) {
        const nextVer = revisionVersion.trim();
        const res = await apiFetch(`/api/v1/master/admin/capabilities/${editingCap.cap_id}/versions`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            version: nextVer,
            sanitized_meta: sanitizedMeta,
            change_log: revisionChangeLog.trim() || '在线修订 Runbook 配置',
            reuse_vault_secret: kind === 'ssh_ops' && reuseVaultSecret,
            expected_host: kind === 'ssh_ops' ? host.trim() : '',
            expected_port: kind === 'ssh_ops' ? Number(port) || 22 : null,
            readonly_conn_secret: sshSecretPayload ?? null,
            conn_type: kind === 'ssh_ops' ? 'ssh_ops' : 'ontology_api',
          }),
        });
        const json = await res.json().catch(() => ({}));
        if (!res.ok) {
          setBanner(`创建修订版失败：${String(json?.detail || res.statusText)}`, true);
          return;
        }
        setCreatedCapId(editingCap.cap_id);
        setCreatedVersion(nextVer);
        setBanner(
          `已创建 ${editingCap.cap_id}@${nextVer} 草稿${
            reuseVaultSecret ? '（已安全沿用原保险箱密文凭据）' : ''
          }，请点击「Test Gate 并发布」。`
        );
        resetCreateMode();
        setShowForm(false);
        refreshAll();
        return;
      }

      const res = await apiFetch('/api/v1/master/admin/capabilities', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          cap_id: rbId,
          cap_type: 'runbook',
          name: name.trim(),
          domain: 'ops',
          description:
            kind === 'reconcile'
              ? `跨库定时对账剧本 (${cronExpr})`
              : `受限 SSH 远程运维剧本 (${username.trim()}@${host.trim()}:${port.trim() || '22'})`,
          version: '1.0.0',
          conn_type: kind === 'ssh_ops' ? 'ssh_ops' : 'ontology_api',
          readonly_conn_secret: sshSecretPayload ?? null,
          sanitized_meta: sanitizedMeta,
        }),
      });
      const json = await res.json().catch(() => ({}));
      if (!res.ok) {
        setBanner(`创建失败：${String(json?.detail || res.statusText)}`, true);
        return;
      }
      setCreatedCapId(rbId);
      setCreatedVersion('1.0.0');
      setPrivKeyPem('');
      setGeneratedPubKey('');
      setShowForm(false);
      setBanner(`已创建托管 Runbook 草稿 ${rbId}@1.0.0（凭据已静态加密入库），请点击右侧「Test Gate 并发布」。`);
      refreshAll();
    } catch (err) {
      setBanner(`请求异常：${err instanceof Error ? err.message : String(err)}`, true);
    } finally {
      setSubmitting(false);
    }
  };

  const handleTestAndPublish = async (capId: string, version: string) => {
    const key = `pub:${capId}:${version}`;
    setBusyActionKey(key);
    try {
      const tRes = await apiFetch(
        `/api/v1/master/admin/capabilities/${capId}/versions/${encodeURIComponent(version)}/test`,
        { method: 'POST' }
      );
      const tJson = await tRes.json().catch(() => ({}));
      if (!tRes.ok || !tJson?.data?.passed) {
        const issues: string[] = Array.isArray(tJson?.data?.report?.issues)
          ? tJson.data.report.issues.map((x: unknown) => String(x))
          : [];
        setBanner(
          `Test Gate 拦截：${issues.length > 0 ? issues.join('；') : String(tJson?.detail || tRes.statusText)}`,
          true
        );
        refreshAll();
        return;
      }
      const pRes = await apiFetch(`/api/v1/master/admin/capabilities/${capId}/publish`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ version }),
      });
      const pJson = await pRes.json().catch(() => ({}));
      if (!pRes.ok) {
        setBanner(`发布失败：${String(pJson?.detail || pRes.statusText)}`, true);
        return;
      }
      if (capId === createdCapId) {
        setCreatedCapId('');
      }
      setBanner(`Runbook ${capId}@${version} 已通过 Test Gate 并发布上线！`);
      refreshAll();
    } catch (err) {
      setBanner(`发布异常：${err instanceof Error ? err.message : String(err)}`, true);
    } finally {
      setBusyActionKey('');
    }
  };

  const handleDeleteRunbook = async (capId: string) => {
    setBusyActionKey(`del:${capId}`);
    try {
      const res = await apiFetch(`/api/v1/master/admin/capabilities/${capId}`, {
        method: 'DELETE',
      });
      const json = await res.json().catch(() => ({}));
      if (!res.ok) {
        setBanner(`删除失败：${String(json?.detail || res.statusText)}`, true);
        return;
      }
      if (testExecTarget?.cap_id === capId) setTestExecTarget(null);
      setBanner(`已彻底删除运维剧本 ${capId}`);
      refreshAll();
    } catch (err) {
      setBanner(`删除异常：${err instanceof Error ? err.message : String(err)}`, true);
    } finally {
      setBusyActionKey('');
    }
  };

  return (
    <div className="space-y-4 text-xs">
      {/* 顶部标题与快捷入口 */}
      <div className="rounded-xl border border-zinc-200 bg-white p-4 dark:border-zinc-800 dark:bg-zinc-900">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-zinc-200 pb-3 dark:border-zinc-800">
          <div className="flex items-center gap-2">
            <Terminal className="h-4 w-4 text-emerald-600 dark:text-emerald-400" />
            <div>
              <h3 className="text-sm font-semibold text-zinc-900 dark:text-zinc-100">
                Runbook 定时对账与远程 SSH 运维编排台
              </h3>
              <p className="text-[11px] text-zinc-500 dark:text-zinc-400">
                配置已加密持久化保存；支持傻瓜式公钥探测、自动拆解连接串、修订沿用密文及在线试跑
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {createdCapId && (
              <button
                type="button"
                disabled={busyActionKey === `pub:${createdCapId}:${createdVersion}`}
                onClick={() => handleTestAndPublish(createdCapId, createdVersion)}
                className="inline-flex items-center gap-1 rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-500 disabled:opacity-60"
              >
                {busyActionKey === `pub:${createdCapId}:${createdVersion}` ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Rocket className="h-3.5 w-3.5" />
                )}
                <span>Test Gate 并发布 {createdCapId}</span>
              </button>
            )}
            <button
              type="button"
              onClick={() => {
                if (editingCap) resetCreateMode();
                setShowForm((prev) => !prev);
              }}
              className="inline-flex items-center gap-1 rounded-lg border border-zinc-300 px-3 py-1.5 font-medium text-zinc-800 hover:bg-zinc-100 dark:border-zinc-700 dark:text-zinc-100 dark:hover:bg-zinc-800"
            >
              {showForm ? <ChevronUp className="h-3.5 w-3.5" /> : <Plus className="h-3.5 w-3.5" />}
              <span>{editingCap ? '取消修订' : showForm ? '收起新建表单' : '新建运维剧本'}</span>
            </button>
          </div>
        </div>

        {statusMsg && (
          <div
            className={`mt-3 flex items-start gap-2 rounded-lg border px-3 py-2 text-xs ${
              statusIsError
                ? 'border-rose-500/40 bg-rose-500/10 text-rose-600 dark:text-rose-300'
                : 'border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
            }`}
          >
            {statusIsError ? (
              <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            ) : (
              <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            )}
            <span className="break-all">{statusMsg}</span>
          </div>
        )}

        {/* 已保存的 Runbook 列表 */}
        <RunbookListSection
          runbooks={runbooks}
          showRefreshButton={propCapabilities === undefined}
          busyActionKey={busyActionKey}
          copiedKey={copiedKey}
          onRefresh={loadSelfCapabilities}
          onOpenTestExecute={setTestExecTarget}
          onCopyText={handleCopyText}
          onTestAndPublish={handleTestAndPublish}
          onRevise={startReviseRunbook}
          onDelete={handleDeleteRunbook}
        />
      </div>

      {/* 管理员在线试跑抽屉 */}
      {testExecTarget && (
        <RunbookTestExecuteDrawer
          target={testExecTarget}
          onClose={() => setTestExecTarget(null)}
          onExecuted={refreshAll}
        />
      )}

      {/* 新建 / 修订 Runbook 编排表单 */}
      {showForm && (
        <form
          onSubmit={handleSubmitForm}
          className="rounded-xl border border-zinc-200 bg-white p-4 space-y-3 dark:border-zinc-800 dark:bg-zinc-900"
        >
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-zinc-200 pb-2 dark:border-zinc-800">
            <span className="text-sm font-semibold text-zinc-900 dark:text-zinc-100">
              {editingCap
                ? `修订运维剧本：${editingCap.name} (${editingCap.cap_id})`
                : '创建新 Runbook 运维剧本（一步步引导）'}
            </span>
            {editingCap && (
              <div className="flex items-center gap-2">
                <span className="text-[11px] text-zinc-500">新版本号：</span>
                <input
                  required
                  value={revisionVersion}
                  onChange={(e) => setRevisionVersion(e.target.value)}
                  className="w-24 rounded-lg border border-zinc-300 bg-white px-2 py-1 font-mono dark:border-zinc-700 dark:bg-zinc-950"
                />
              </div>
            )}
          </div>

          <div className="grid grid-cols-1 gap-2 md:grid-cols-3">
            <label className="space-y-1">
              <span className="text-[11px] text-zinc-500">1. 剧本名称</span>
              <input
                required
                disabled={Boolean(editingCap)}
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="如：检查容器或后台进程状态"
                className="w-full rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 disabled:opacity-60 dark:border-zinc-700 dark:bg-zinc-950"
              />
            </label>
            <label className="space-y-1">
              <span className="text-[11px] text-zinc-500">2. 剧本类型</span>
              <select
                value={kind}
                disabled={Boolean(editingCap)}
                onChange={(e) => setKind(e.target.value as 'reconcile' | 'ssh_ops')}
                className="w-full rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 disabled:opacity-60 dark:border-zinc-700 dark:bg-zinc-950"
              >
                <option value="ssh_ops">ssh_ops（远程 SSH 运维）</option>
                <option value="reconcile">reconcile（跨库定时对账）</option>
              </select>
            </label>
            <label className="space-y-1">
              <span className="text-[11px] text-zinc-500">3. 风险等级</span>
              <select
                value={riskLevel}
                onChange={(e) => setRiskLevel(e.target.value as 'read_only' | 'mutation')}
                disabled={kind === 'reconcile'}
                className="w-full rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 dark:border-zinc-700 dark:bg-zinc-950"
              >
                <option value="read_only">read_only（只读巡检/对账，直接出结果）</option>
                <option value="mutation">mutation（变更操作 · 强制二次确认）</option>
              </select>
            </label>
          </div>

          {kind === 'reconcile' ? (
            <label className="block space-y-1">
              <span className="text-[11px] text-zinc-500">定时调度 Cron 表达式</span>
              <input
                value={cronExpr}
                onChange={(e) => setCronExpr(e.target.value)}
                placeholder="Cron 表达式（如 0 8 * * *）"
                className="w-full rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 font-mono dark:border-zinc-700 dark:bg-zinc-950"
              />
            </label>
          ) : (
            <div className="space-y-3 rounded-lg border border-zinc-200 bg-zinc-50 p-3 dark:border-zinc-800 dark:bg-zinc-950">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-1.5 font-medium text-zinc-800 dark:text-zinc-200">
                  <KeyRound className="h-3.5 w-3.5" />
                  <span>SSH 受限凭据保险箱（禁止明文密码，强制主机公钥指纹）</span>
                </div>
                {editingCap && editingCap.vault_summary?.has_secret && (
                  <label className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-2.5 py-1 text-[11px] text-emerald-700 dark:text-emerald-300">
                    <input
                      type="checkbox"
                      checked={reuseVaultSecret}
                      onChange={(e) => setReuseVaultSecret(e.target.checked)}
                    />
                    <span>沿用原加密凭据（无需重填私钥；改 Host/端口自动取消）</span>
                  </label>
                )}
              </div>

              {/* 智能粘贴拆解区 */}
              {(!editingCap || !reuseVaultSecret) && (
                <div className="rounded-lg border border-dashed border-sky-500/40 bg-sky-500/5 p-2.5 space-y-1.5">
                  <div className="text-[11px] font-medium text-sky-700 dark:text-sky-300">
                    新手快捷填写：直接把云面板的 SSH 连接命令粘到这里（自动拆出 Host / 端口 / 用户名）
                  </div>
                  <input
                    value={pasteConnectStr}
                    onChange={(e) => handleParseConnectString(e.target.value)}
                    placeholder="例如粘贴：ssh -p 2222 ibssh_zf4f...@ssh.instabox.sh 或 root@10.0.0.12"
                    className="w-full rounded-lg border border-sky-500/30 bg-white px-2.5 py-1.5 font-mono dark:bg-zinc-900"
                  />
                </div>
              )}

              {/* 认证方式切换 */}
              {(!editingCap || !reuseVaultSecret) && (
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-[11px] text-zinc-500">网关认证方式：</span>
                  <button
                    type="button"
                    onClick={() => setAuthMode('private_key')}
                    className={`rounded-lg border px-2.5 py-1 text-[11px] ${
                      authMode === 'private_key'
                        ? 'border-zinc-900 bg-zinc-900 text-white dark:border-zinc-100 dark:bg-zinc-100 dark:text-zinc-900'
                        : 'border-zinc-300 dark:border-zinc-700'
                    }`}
                  >
                    标准 SSH 私钥认证（普通 VPS / 云服务器）
                  </button>
                  <button
                    type="button"
                    onClick={() => setAuthMode('token_gateway')}
                    className={`rounded-lg border px-2.5 py-1 text-[11px] ${
                      authMode === 'token_gateway'
                        ? 'border-sky-600 bg-sky-600 text-white'
                        : 'border-zinc-300 dark:border-zinc-700'
                    }`}
                  >
                    无私钥 Token 网关（如 InstaBox `ibssh_xxx`）
                  </button>
                </div>
              )}

              {/* Host / Port / Username */}
              <div className="grid grid-cols-1 gap-2 md:grid-cols-3">
                <label className="space-y-1">
                  <span className="text-[11px] text-zinc-500">目标 Host / IP（勿含用户名@）</span>
                  <input
                    required
                    value={host}
                    onChange={(e) => setHost(e.target.value)}
                    placeholder="如：ssh.instabox.sh 或 10.0.0.12"
                    className="w-full rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 font-mono dark:border-zinc-700 dark:bg-zinc-900"
                  />
                </label>
                <label className="space-y-1">
                  <span className="text-[11px] text-zinc-500">SSH 端口</span>
                  <input
                    required
                    value={port}
                    onChange={(e) => setPort(e.target.value)}
                    placeholder="默认 22，InstaBox 为 2222"
                    className="w-full rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 font-mono dark:border-zinc-700 dark:bg-zinc-900"
                  />
                </label>
                <label className="space-y-1">
                  <span className="text-[11px] text-zinc-500">运维用户名（或网关 Token）</span>
                  <input
                    required
                    disabled={Boolean(editingCap && reuseVaultSecret)}
                    value={username}
                    onChange={(e) => setUsername(e.target.value)}
                    placeholder="如：ops_readonly 或 ibssh_..."
                    className="w-full rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 font-mono disabled:opacity-60 dark:border-zinc-700 dark:bg-zinc-900"
                  />
                </label>
              </div>

              {editingCap && reuseVaultSecret ? (
                <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-[11px] text-emerald-700 dark:text-emerald-300">
                  已锁定安全沿用保险箱现有密文凭据（目标 {vaultOriginHost}:{vaultOriginPort}
                  {hostKeyFp ? ` · 主机指纹 ${hostKeyFp}` : ''}）。仅当你需要更换机器或密钥时才需取消上方勾选。
                </div>
              ) : (
                <>
                  {/* Host 公钥探测 */}
                  <div className="space-y-1.5">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="text-[11px] text-zinc-500">
                        服务器主机公钥（防止中间人劫持{hostKeyFp ? ` · 当前指纹 ${hostKeyFp}` : ''}）
                      </span>
                      <div className="flex items-center gap-2">
                        <button
                          type="button"
                          disabled={probingHostKey}
                          onClick={handleProbeHostKey}
                          className="inline-flex items-center gap-1 rounded-lg bg-emerald-600 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-emerald-500 disabled:opacity-60"
                        >
                          {probingHostKey ? (
                            <Loader2 className="h-3 w-3 animate-spin" />
                          ) : (
                            <RefreshCw className="h-3 w-3" />
                          )}
                          <span>自动探测 Host 公钥</span>
                        </button>
                        <button
                          type="button"
                          onClick={() => setShowManualHostGuide((prev) => !prev)}
                          className="inline-flex items-center gap-0.5 text-[11px] text-zinc-500 hover:text-zinc-800 dark:hover:text-zinc-200"
                        >
                          <span>手动获取方法</span>
                          {showManualHostGuide ? (
                            <ChevronUp className="h-3 w-3" />
                          ) : (
                            <ChevronDown className="h-3 w-3" />
                          )}
                        </button>
                      </div>
                    </div>
                    <input
                      required
                      value={hostPubKey}
                      onChange={(e) => setHostPubKey(e.target.value)}
                      placeholder="点击右侧「自动探测 Host 公钥」，或手动粘贴 ssh-ed25519 AAAAC3Nza..."
                      className="w-full rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 font-mono dark:border-zinc-700 dark:bg-zinc-900"
                    />
                    {showManualHostGuide && (
                      <div className="flex items-center justify-between gap-2 rounded-lg border border-zinc-200 bg-white p-2 font-mono text-[11px] dark:border-zinc-800 dark:bg-zinc-900">
                        <span>
                          ssh-keyscan -t ed25519 -p {port.trim() || '22'} {host.trim() || '目标Host'}
                        </span>
                        <button
                          type="button"
                          onClick={() =>
                            handleCopyText(
                              'keyscan',
                              `ssh-keyscan -t ed25519 -p ${port.trim() || '22'} ${host.trim() || '目标Host'}`
                            )
                          }
                          className="inline-flex items-center gap-1 rounded border border-zinc-300 px-2 py-0.5 font-sans dark:border-zinc-700"
                        >
                          {copiedKey === 'keyscan' ? (
                            <Check className="h-3 w-3 text-emerald-500" />
                          ) : (
                            <Copy className="h-3 w-3" />
                          )}
                          <span>复制命令</span>
                        </button>
                      </div>
                    )}
                  </div>

                  {/* 私钥生成与指引 */}
                  <div className="space-y-1.5">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="text-[11px] text-zinc-500">
                        {authMode === 'token_gateway'
                          ? '门禁占位私钥（Token 网关靠用户名认证，点击右侧一键生成即可）'
                          : 'SSH 私钥（OpenSSH Ed25519 格式，加密入库不落明文）'}
                      </span>
                      <div className="flex items-center gap-2">
                        <button
                          type="button"
                          disabled={generatingKey}
                          onClick={handleGenerateKeypair}
                          className="inline-flex items-center gap-1 rounded-lg bg-zinc-900 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-zinc-800 dark:bg-zinc-100 dark:text-zinc-900"
                        >
                          {generatingKey ? (
                            <Loader2 className="h-3 w-3 animate-spin" />
                          ) : (
                            <KeyRound className="h-3 w-3" />
                          )}
                          <span>一键生成专用 Ed25519 密钥</span>
                        </button>
                        <button
                          type="button"
                          onClick={() => setShowManualKeyGuide((prev) => !prev)}
                          className="inline-flex items-center gap-0.5 text-[11px] text-zinc-500 hover:text-zinc-800 dark:hover:text-zinc-200"
                        >
                          <span>手动命令指南</span>
                          {showManualKeyGuide ? (
                            <ChevronUp className="h-3 w-3" />
                          ) : (
                            <ChevronDown className="h-3 w-3" />
                          )}
                        </button>
                      </div>
                    </div>

                    <textarea
                      required
                      rows={3}
                      value={privKeyPem}
                      onChange={(e) => setPrivKeyPem(e.target.value)}
                      placeholder="点击上方「一键生成专用 Ed25519 密钥」，或粘贴 -----BEGIN OPENSSH PRIVATE KEY----- 完整私钥块"
                      className="w-full rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 font-mono dark:border-zinc-700 dark:bg-zinc-900"
                    />

                    {generatedPubKey && authMode === 'private_key' && (
                      <div className="space-y-1 rounded-lg border border-emerald-500/40 bg-emerald-500/10 p-2 text-[11px]">
                        <div className="font-medium text-emerald-700 dark:text-emerald-300">
                          最后一步：在目标服务器终端执行以下命令写入公钥授权（只需做一次）：
                        </div>
                        <div className="flex items-center justify-between gap-2 font-mono">
                          <code className="break-all">
                            mkdir -p ~/.ssh && chmod 700 ~/.ssh && echo &quot;{generatedPubKey}&quot; &gt;&gt; ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys
                          </code>
                          <button
                            type="button"
                            onClick={() =>
                              handleCopyText(
                                'authkeys',
                                `mkdir -p ~/.ssh && chmod 700 ~/.ssh && echo "${generatedPubKey}" >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys`
                              )
                            }
                            className="shrink-0 rounded border border-emerald-600/40 px-2 py-0.5 font-sans"
                          >
                            {copiedKey === 'authkeys' ? '已复制' : '复制'}
                          </button>
                        </div>
                      </div>
                    )}

                    {showManualKeyGuide && (
                      <div className="space-y-2 rounded-lg border border-zinc-200 bg-white p-2.5 dark:border-zinc-800 dark:bg-zinc-900">
                        <div className="flex items-center gap-2">
                          <button
                            type="button"
                            onClick={() => setGuideOsTab('linux')}
                            className={`rounded px-2 py-0.5 text-[11px] ${
                              guideOsTab === 'linux'
                                ? 'bg-zinc-900 text-white dark:bg-zinc-100 dark:text-zinc-900'
                                : 'border border-zinc-300 dark:border-zinc-700'
                            }`}
                          >
                            Linux / macOS (Bash)
                          </button>
                          <button
                            type="button"
                            onClick={() => setGuideOsTab('windows')}
                            className={`rounded px-2 py-0.5 text-[11px] ${
                              guideOsTab === 'windows'
                                ? 'bg-zinc-900 text-white dark:bg-zinc-100 dark:text-zinc-900'
                                : 'border border-zinc-300 dark:border-zinc-700'
                            }`}
                          >
                            Windows PowerShell
                          </button>
                        </div>
                        <pre className="whitespace-pre-wrap font-mono text-[11px] text-zinc-700 dark:text-zinc-300">
                          {guideOsTab === 'linux'
                            ? 'ssh-keygen -t ed25519 -N "" -f /tmp/agenthub_ops_key\ncat /tmp/agenthub_ops_key\n# 粘贴完后删除本地临时私钥：rm -f /tmp/agenthub_ops_key'
                            : 'ssh-keygen -t ed25519 -N "" -f "$env:TEMP\\agenthub_ops_key"\nGet-Content "$env:TEMP\\agenthub_ops_key"\n# 粘贴完后删除：Remove-Item "$env:TEMP\\agenthub_ops_key*"'}
                        </pre>
                      </div>
                    )}
                  </div>
                </>
              )}

              {/* 常用运维预设 & 命令模板 */}
              <div className="space-y-2 border-t border-zinc-200 pt-2.5 dark:border-zinc-800">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="text-[11px] text-zinc-500">常用安全预设：</span>
                  {SSH_CMD_PRESETS.map((preset) => (
                    <button
                      key={preset.id}
                      type="button"
                      onClick={() => handleApplyCmdPreset(preset)}
                      className="rounded-lg border border-zinc-300 bg-white px-2 py-0.5 text-[11px] hover:bg-zinc-100 dark:border-zinc-700 dark:bg-zinc-900 dark:hover:bg-zinc-800"
                    >
                      {preset.label}
                    </button>
                  ))}
                </div>

                <label className="block space-y-1">
                  <span className="text-[11px] text-zinc-500">
                    远程执行命令模板（动态变量用 <code className="font-mono">{'{{变量名}}'}</code> 包裹）
                  </span>
                  <input
                    required
                    value={cmdTemplate}
                    onChange={(e) => setCmdTemplate(e.target.value)}
                    placeholder="如：ps -ef | grep {{proc_name}}"
                    className="w-full rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 font-mono dark:border-zinc-700 dark:bg-zinc-900"
                  />
                </label>

                {detectedPlaceholders.length > 0 && (
                  <div className="space-y-1.5">
                    <div className="text-[11px] text-zinc-500">
                      自动识别到 {detectedPlaceholders.length} 个模板参数（预设正则均强制首字符为字母/数字并拦截 `..`）：
                    </div>
                    {detectedPlaceholders.map((ph) => {
                      const cfg = paramConfigs[ph] ?? {
                        pattern: DEFAULT_SAFE_PARAM_PATTERN,
                        description: `参数 ${ph}`,
                      };
                      const matchedPreset = PARAM_PATTERN_PRESETS.find((p) => p.pattern === cfg.pattern);
                      return (
                        <div
                          key={ph}
                          className="grid grid-cols-1 gap-2 rounded-lg border border-zinc-200 bg-white p-2 md:grid-cols-4 dark:border-zinc-800 dark:bg-zinc-900"
                        >
                          <div className="flex items-center font-mono font-semibold text-emerald-700 dark:text-emerald-300">
                            {`{{${ph}}}`}
                          </div>
                          <select
                            value={matchedPreset ? matchedPreset.id : 'custom'}
                            onChange={(e) => {
                              const found = PARAM_PATTERN_PRESETS.find((p) => p.id === e.target.value);
                              if (found) {
                                setParamConfigs((prev) => ({
                                  ...prev,
                                  [ph]: { ...(prev[ph] || { description: `参数 ${ph}` }), pattern: found.pattern },
                                }));
                              }
                            }}
                            className="rounded border border-zinc-300 bg-white px-2 py-1 text-[11px] dark:border-zinc-700 dark:bg-zinc-950"
                          >
                            {PARAM_PATTERN_PRESETS.map((p) => (
                              <option key={p.id} value={p.id}>
                                {p.label}
                              </option>
                            ))}
                            <option value="custom">自定义高级正则</option>
                          </select>
                          <input
                            required
                            value={cfg.pattern}
                            onChange={(e) =>
                              setParamConfigs((prev) => ({
                                ...prev,
                                [ph]: { ...(prev[ph] || { description: '' }), pattern: e.target.value },
                              }))
                            }
                            placeholder="参数校验正则（禁止 .*）"
                            className="rounded border border-zinc-300 bg-white px-2 py-1 font-mono text-[11px] dark:border-zinc-700 dark:bg-zinc-950"
                          />
                          <input
                            value={cfg.description}
                            onChange={(e) =>
                              setParamConfigs((prev) => ({
                                ...prev,
                                [ph]: { ...(prev[ph] || { pattern: DEFAULT_SAFE_PARAM_PATTERN }), description: e.target.value },
                              }))
                            }
                            placeholder="参数填写提示"
                            className="rounded border border-zinc-300 bg-white px-2 py-1 text-[11px] dark:border-zinc-700 dark:bg-zinc-950"
                          />
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            </div>
          )}

          {editingCap && (
            <input
              value={revisionChangeLog}
              onChange={(e) => setRevisionChangeLog(e.target.value)}
              placeholder="本次修订变更说明（可选）"
              className="w-full rounded-lg border border-zinc-300 bg-white px-2.5 py-1.5 dark:border-zinc-700 dark:bg-zinc-950"
            />
          )}

          <div className="flex flex-wrap items-center gap-2 pt-1">
            <button
              type="submit"
              disabled={submitting}
              className="inline-flex items-center gap-1 rounded-lg bg-zinc-900 px-3.5 py-1.5 font-medium text-white hover:bg-zinc-800 disabled:opacity-60 dark:bg-zinc-100 dark:text-zinc-900"
            >
              {submitting ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Plus className="h-3.5 w-3.5" />}
              <span>{editingCap ? `保存修订版 v${revisionVersion}` : '创建 Runbook 草稿'}</span>
            </button>
            {editingCap && (
              <button
                type="button"
                onClick={() => {
                  resetCreateMode();
                  setShowForm(false);
                }}
                className="rounded-lg border border-zinc-300 px-3 py-1.5 dark:border-zinc-700"
              >
                取消修订
              </button>
            )}
          </div>
        </form>
      )}
    </div>
  );
}
