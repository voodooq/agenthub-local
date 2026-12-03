/**
 * Runbook & SSH 运维共享解析、预设与类型定义
 */

export interface RunbookParamSpec {
  type?: 'string';
  pattern: string;
  description?: string;
}

export interface RunbookSshOpsSpec {
  vault_ref: string;
  command_template: string;
  timeout_seconds?: number;
  max_output_bytes?: number;
  params_schema?: Record<string, RunbookParamSpec>;
}

export interface RunbookSpec {
  runbook_id: string;
  runbook_kind: 'reconcile' | 'ssh_ops';
  risk_level: 'read_only' | 'mutation';
  trigger_modes?: string[];
  schedule?: {
    enabled: boolean;
    cron: string;
    timezone?: string;
  };
  reconcile_spec?: {
    skill_name?: string;
    target_profiles?: string[];
    diff_threshold?: number;
  } | null;
  ssh_ops_spec?: RunbookSshOpsSpec | null;
}

export interface VaultSummary {
  has_secret: boolean;
  conn_type?: string;
  host?: string;
  port?: number;
  username?: string;
  auth_mode?: 'private_key' | 'token_gateway' | string;
  host_key_fingerprint?: string;
}

export interface RunbookVersionItem {
  version_id: string;
  version: string;
  status: string;
  test_passed: number;
  test_report_json?: string;
  sanitized_meta_json?: string;
  change_log?: string;
}

export interface RunbookCapabilityItem {
  cap_id: string;
  cap_type: string;
  name: string;
  domain: string;
  description: string;
  published_version: string;
  latest_draft_version: string;
  status: string;
  versions: RunbookVersionItem[];
  vault_summary?: VaultSummary | null;
}

export interface ParamPatternPreset {
  id: string;
  label: string;
  pattern: string;
  hint: string;
}

export const DEFAULT_SAFE_PARAM_PATTERN = '^[a-zA-Z0-9][a-zA-Z0-9._-]{1,63}$';

export const PARAM_PATTERN_PRESETS: ParamPatternPreset[] = [
  {
    id: 'safe_ident',
    label: '通用名称（字母/数字开头，含 . _ -）',
    pattern: DEFAULT_SAFE_PARAM_PATTERN,
    hint: '适合进程名、容器名、服务名、日志文件名；运行时自动拦截 ..',
  },
  {
    id: 'alnum',
    label: '纯字母数字',
    pattern: '^[a-zA-Z0-9]{1,64}$',
    hint: '仅允许英文字母与数字，安全性最高',
  },
  {
    id: 'digits',
    label: '纯数字',
    pattern: '^[0-9]{1,12}$',
    hint: '适合 PID、端口号或页码行数参数',
  },
];

export interface SshCmdPreset {
  id: string;
  label: string;
  defaultName: string;
  riskLevel: 'read_only' | 'mutation';
  commandTemplate: string;
  defaultParams: Record<string, { pattern: string; description: string }>;
}

export const SSH_CMD_PRESETS: SshCmdPreset[] = [
  {
    id: 'proc_check',
    label: '进程状态巡检',
    defaultName: '进程运行状态检查',
    riskLevel: 'read_only',
    commandTemplate: 'ps -ef | grep {{proc_name}}',
    defaultParams: {
      proc_name: { pattern: DEFAULT_SAFE_PARAM_PATTERN, description: '待查询进程名称关键词' },
    },
  },
  {
    id: 'docker_ps',
    label: '容器状态查看',
    defaultName: '容器运行状态检查',
    riskLevel: 'read_only',
    commandTemplate: 'docker ps --filter name={{container_name}}',
    defaultParams: {
      container_name: { pattern: DEFAULT_SAFE_PARAM_PATTERN, description: '目标容器名称' },
    },
  },
  {
    id: 'tail_log',
    label: '日志末尾追踪',
    defaultName: '服务最新日志查看',
    riskLevel: 'read_only',
    commandTemplate: 'tail -n 100 /var/log/{{log_name}}.log',
    defaultParams: {
      log_name: { pattern: DEFAULT_SAFE_PARAM_PATTERN, description: '日志文件名（不含后缀与路径）' },
    },
  },
  {
    id: 'docker_restart',
    label: '重启容器（高危变更）',
    defaultName: '受控重启服务容器',
    riskLevel: 'mutation',
    commandTemplate: 'docker restart {{container_name}}',
    defaultParams: {
      container_name: { pattern: DEFAULT_SAFE_PARAM_PATTERN, description: '需重启的容器名（强制二次确认）' },
    },
  },
];

/**
 * 按出现顺序提取命令模板中的所有 {{占位符}} 变量名
 * @param template - SSH 命令模板字符串
 * @returns 去重后的参数名称数组
 */
export function extractPlaceholders(template: string): string[] {
  const re = /\{\{\s*([a-zA-Z0-9_]+)\s*\}\}/g;
  const seen = new Set<string>();
  const out: string[] = [];
  let m: RegExpExecArray | null = re.exec(template || '');
  while (m) {
    const key = (m[1] || '').trim();
    if (key && !seen.has(key)) {
      seen.add(key);
      out.push(key);
    }
    m = re.exec(template || '');
  }
  return out;
}

/**
 * 智能解析用户从云面板复制的 ssh 命令或 user@host 连接串
 * @param rawInput - 粘贴的 ssh 命令、ssh:// URI 或 user@host 字符串
 * @returns 解析出的连接参数对象，未识别返回 null
 */
export function parseSshConnectString(rawInput: string): {
  host?: string;
  port?: string;
  username?: string;
  authMode?: 'private_key' | 'token_gateway';
} | null {
  const text = (rawInput || '').trim();
  if (!text) return null;

  let port: string | undefined;
  const portFlagMatch = text.match(/(?:^|\s)-p\s+(\d{1,5})(?:\s|$)/);
  if (portFlagMatch) {
    port = portFlagMatch[1];
  }

  const uriMatch = text.match(/ssh:\/\/([^@\s/:]+)@([^:\s/]+)(?::(\d{1,5}))?/i);
  if (uriMatch) {
    const username = uriMatch[1];
    return {
      username,
      host: uriMatch[2],
      port: uriMatch[3] || port || '22',
      authMode: username.startsWith('ibssh_') ? 'token_gateway' : undefined,
    };
  }

  const targetMatch = text.match(/([a-zA-Z0-9._-]+)@([a-zA-Z0-9._-]+)(?::(\d{1,5}))?/);
  if (targetMatch) {
    const username = targetMatch[1];
    return {
      username,
      host: targetMatch[2],
      port: targetMatch[3] || port || '22',
      authMode: username.startsWith('ibssh_') ? 'token_gateway' : undefined,
    };
  }
  return null;
}

/**
 * 渲染命令预览字符串用于前端确认提示
 * @param template - 命令模板
 * @param params - 当前用户输入参数映射
 * @returns 替换后的预览命令行
 */
export function renderCommandPreview(template: string, params: Record<string, string>): string {
  return (template || '').replace(/\{\{\s*([a-zA-Z0-9_]+)\s*\}\}/g, (_, key: string) => {
    const val = (params[key] ?? '').trim();
    return val ? val : `{{${key}}}`;
  });
}

/**
 * 自动递增修订补丁版本号（如 1.0.0 -> 1.0.1）
 * @param version - 当前语义版本号
 * @returns 下一修订号
 */
export function bumpPatchSemver(version: string): string {
  const clean = (version || '1.0.0').trim().replace(/^v/i, '');
  const parts = clean.split('.').map((n) => Number.parseInt(n, 10));
  if (parts.length === 3 && parts.every((n) => Number.isFinite(n) && n >= 0)) {
    return `${parts[0]}.${parts[1]}.${parts[2] + 1}`;
  }
  return '1.0.1';
}

/**
 * 安全解析 JSON 字符串对象
 * @param raw - 原始 JSON 文本
 * @returns 解析对象或 null
 */
export function parseJsonObject<T>(raw?: string): T | null {
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw) as unknown;
    return parsed && typeof parsed === 'object' ? (parsed as T) : null;
  } catch {
    return null;
  }
}

/**
 * 安全解析 Test Gate 测试报告中的问题列表
 * @param raw - test_report_json 字符串
 * @returns 问题文本列表
 */
export function parseTestIssues(raw?: string): string[] {
  const obj = parseJsonObject<{ issues?: unknown }>(raw);
  return Array.isArray(obj?.issues) ? obj.issues.map((x) => String(x)).filter(Boolean) : [];
}

