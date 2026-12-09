'use client';

import React, { useState } from 'react';
import {
  Terminal,
  FileCode,
  FileText,
  FileSearch,
  Globe,
  CheckCircle2,
  AlertTriangle,
  ChevronDown,
  ChevronRight,
  ChevronUp,
  Loader2,
  ShieldAlert,
  Copy,
  Check,
  Wrench,
} from 'lucide-react';
import { ToolExecutionCardItem } from '@/types';
import { DiffViewerCard } from './DiffViewerCard';
import { formatToolNaturalDescription } from '@/utils/turnTimeline';

interface InlineToolCardProps {
  events: ToolExecutionCardItem[];
  onApprove: (callId: string, approved: boolean) => void;
  debugMode?: boolean;
  /** 分层展示模式：process_only 仅渲染顶部无框常规步骤胶囊；approval_only 仅渲染底部待人工审批卡 */
  mode?: 'all' | 'process_only' | 'approval_only';
}

/**
 * 智能解析工具调用类型、显示标题与图标色彩
 */
function resolveToolMeta(ev: ToolExecutionCardItem) {
  const name = (ev.name || '').toLowerCase();
  const cmd = (ev.command || '').trim();
  const comp = (ev.compressed || '').trim();

  // 1.0 精准代码局部补丁 (replace_in_file)
  if (
    name.includes('replace_in_file') ||
    comp.includes('局部修改') ||
    comp.includes('补丁') ||
    cmd.startsWith('replace_in_file')
  ) {
    let filePath = ev.file_path || '';
    if (!filePath) {
      const match = comp.match(/[`'"]([^`'"]+)[`'"]/);
      if (match) filePath = match[1];
      else if (cmd && !cmd.includes(' ')) filePath = cmd.replace('replace_in_file(', '').replace(')', '');
    }
    return {
      type: 'replace_in_file',
      label: '局部补丁',
      target: filePath,
      Icon: Wrench,
      colorClass: 'text-emerald-500 dark:text-emerald-400',
      badgeBg: 'bg-emerald-500/10 border-emerald-500/25 text-emerald-700 dark:text-emerald-300',
      actionText: comp || `已应用局部补丁 ${filePath}`,
    };
  }

  // 1.1 代码骨架提取 (get_repo_skeleton)
  if (name.includes('get_repo_skeleton') || comp.includes('骨架')) {
    const target = cmd.replace('get_repo_skeleton(', '').replace(')', '') || '.';
    return {
      type: 'get_repo_skeleton',
      label: '代码骨架',
      target: target,
      Icon: FileSearch,
      colorClass: 'text-indigo-500 dark:text-indigo-400',
      badgeBg: 'bg-indigo-500/10 border-indigo-500/25 text-indigo-700 dark:text-indigo-300',
      actionText: comp || `提取代码骨架: ${target}`,
    };
  }

  // 1.2 物理文件落盘 / 写入
  if (
    name.includes('write_local_file') ||
    comp.includes('落盘') ||
    comp.includes('写入') ||
    cmd.startsWith('write_local_file')
  ) {
    let filePath = '';
    const match = comp.match(/['"]([^'"]+)['"]/);
    if (match) {
      filePath = match[1];
    } else if (cmd && !cmd.includes(' ')) {
      filePath = cmd;
    }
    return {
      type: 'write_file',
      label: '文件落盘',
      target: filePath,
      Icon: FileCode,
      colorClass: 'text-sky-500 dark:text-sky-400',
      badgeBg: 'bg-sky-500/10 border-sky-500/25 text-sky-700 dark:text-sky-300',
      actionText: comp || `已落盘文件 ${cmd}`,
    };
  }

  // 2. 本地文件读取
  if (
    name.includes('read_local_file') ||
    name.includes('read_tool_ref') ||
    comp.includes('读取') ||
    cmd.startsWith('read_local_file')
  ) {
    let filePath = '';
    const match = comp.match(/['"]([^'"]+)['"]/);
    if (match) {
      filePath = match[1];
    } else if (cmd && !cmd.includes(' ')) {
      filePath = cmd;
    }
    return {
      type: 'read_file',
      label: '文件读取',
      target: filePath,
      Icon: FileText,
      colorClass: 'text-amber-500 dark:text-amber-400',
      badgeBg: 'bg-amber-500/10 border-amber-500/25 text-amber-700 dark:text-amber-300',
      actionText: comp || `读取文件 ${cmd}`,
    };
  }

  // 3. 知识库或技能检索
  if (
    name.includes('search') ||
    name.includes('find') ||
    comp.includes('检索') ||
    comp.includes('搜索')
  ) {
    return {
      type: 'search',
      label: '检索查询',
      target: '',
      Icon: FileSearch,
      colorClass: 'text-purple-500 dark:text-purple-400',
      badgeBg: 'bg-purple-500/10 border-purple-500/25 text-purple-700 dark:text-purple-300',
      actionText: comp || cmd,
    };
  }

  // 4. 网络抓取
  if (name.includes('web') || comp.includes('网络') || cmd.startsWith('http')) {
    return {
      type: 'web',
      label: '网络请求',
      target: '',
      Icon: Globe,
      colorClass: 'text-indigo-500 dark:text-indigo-400',
      badgeBg: 'bg-indigo-500/10 border-indigo-500/25 text-indigo-700 dark:text-indigo-300',
      actionText: comp || cmd,
    };
  }

  // 5. 本地终端命令 (默认)
  return {
    type: 'command',
    label: '终端命令',
    target: '',
    Icon: Terminal,
    colorClass: 'text-emerald-600 dark:text-emerald-400',
    badgeBg: 'bg-emerald-500/10 border-emerald-500/25 text-emerald-700 dark:text-emerald-300',
    actionText: comp || (cmd ? `$ ${cmd}` : '执行命令'),
  };
}

/**
 * 单步工具调用卡片（默认自然语言单行呈现，点击或开启调试视图时展开原始命令与输出）
 */
function SingleEventCard({
  ev,
  debugMode = false,
}: {
  ev: ToolExecutionCardItem;
  debugMode?: boolean;
}) {
  const [isDetailsExpanded, setIsDetailsExpanded] = useState(false);
  const [isOutputExpanded, setIsOutputExpanded] = useState(false);
  const [copied, setCopied] = useState(false);

  const meta = resolveToolMeta(ev);
  const { Icon } = meta;

  const isRunning = ev.status === 'running';
  const isDenied = ev.status === 'denied' || ev.status === 'rejected';
  const isCompleted = ev.status === 'completed';

  const rawOutput = (ev.output || '').trim();
  const outputLines = rawOutput ? rawOutput.split('\n') : [];
  const isLongOutput = outputLines.length > 4 || rawOutput.length > 280;
  const visibleOutput = !isLongOutput || isOutputExpanded ? rawOutput : outputLines.slice(0, 4).join('\n');

  const naturalActionText = formatToolNaturalDescription({
    name: ev.name,
    command: ev.command,
    compressed: ev.compressed,
  });
  const hasDiff = Boolean(ev.unified_diff || (rawOutput.includes('```diff\n') && rawOutput.includes('@@')));
  const hasRawDetails = Boolean(
    (ev.command && (meta.type === 'command' || ev.command !== meta.target)) || rawOutput || ev.compressed
  );
  const showRawDetails = debugMode || isDetailsExpanded || hasDiff;

  const handleCopy = (e: React.MouseEvent) => {
    e.stopPropagation();
    if (!ev.command) return;
    navigator.clipboard.writeText(ev.command).catch(() => {});
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  };

  return (
    <div className="text-[12px] transition-colors">
      {/* 极简时间轴步骤行（对标附件 4：无大矩形边框，微图标 + 紧凑文案 + 右侧状态/耗时） */}
      <button
        type="button"
        onClick={() => hasRawDetails && setIsDetailsExpanded((prev) => !prev)}
        className={`w-full px-2 py-1 rounded-md flex items-center justify-between text-left ${
          hasRawDetails
            ? 'cursor-pointer hover:bg-slate-100/80 dark:hover:bg-white/[0.04]'
            : 'cursor-default'
        } transition-colors`}
      >
        <div className="flex items-center space-x-2 min-w-0 flex-1">
          <Icon className={`w-3.5 h-3.5 shrink-0 ${isDenied ? 'text-rose-500' : 'text-slate-400 dark:text-zinc-500'}`} />
          <span
            className={`text-[12px] truncate ${
              isDenied
                ? 'text-rose-600 dark:text-rose-400 font-medium'
                : isRunning
                  ? 'text-slate-800 dark:text-zinc-200 font-medium'
                  : 'text-slate-600 dark:text-zinc-400'
            }`}
          >
            {naturalActionText}
          </span>
          {debugMode && meta.target && (
            <code className="font-mono text-[10.5px] px-1.5 py-0.2 rounded bg-sky-500/10 text-sky-600 dark:text-sky-400 truncate max-w-[200px]">
              {meta.target}
            </code>
          )}
        </div>

        {/* 右侧极简状态与详情折叠箭头 */}
        <div className="flex items-center space-x-2 shrink-0 ml-2">
          {isRunning ? (
            <span className="inline-flex items-center space-x-1 text-emerald-600 dark:text-emerald-400 text-[11px]">
              <Loader2 className="w-3 h-3 animate-spin" />
              <span>运行中</span>
            </span>
          ) : isDenied ? (
            <span className="inline-flex items-center space-x-1 text-rose-500 dark:text-rose-400 text-[11px] font-medium">
              <ShieldAlert className="w-3 h-3" />
              <span>× 拦截</span>
            </span>
          ) : isCompleted && typeof ev.exit_code === 'number' && ev.exit_code !== 0 ? (
            <span className="text-[10.5px] font-mono text-rose-500 dark:text-rose-400">
              × 退出码 {ev.exit_code}
            </span>
          ) : null}
          {hasRawDetails && !debugMode && (
            <span className="text-slate-400 dark:text-zinc-500">
              {isDetailsExpanded ? <ChevronUp className="w-3 h-3" /> : <ChevronDown className="w-3 h-3" />}
            </span>
          )}
        </div>
      </button>

      {/* 命令行区 (仅调试视图或用户点击展开时显示，适配深浅色) */}
      {showRawDetails && ev.command && (meta.type === 'command' || ev.command !== meta.target) && (
        <div className="ml-5 mr-1 mt-1 mb-1 rounded-lg border border-slate-200/80 dark:border-zinc-800/80 bg-slate-50 dark:bg-zinc-900/75 px-2.5 py-1.5 text-slate-700 dark:text-zinc-200 font-mono text-[11px] flex items-center justify-between">
          <div className="flex items-center space-x-1.5 truncate flex-1 min-w-0 mr-1.5">
            <span className="text-sky-600 dark:text-sky-400 font-bold select-none text-[10.5px]">$</span>
            <span className="truncate select-all">{ev.command}</span>
          </div>
          <button
            type="button"
            onClick={handleCopy}
            className="text-slate-400 hover:text-slate-700 dark:text-zinc-500 dark:hover:text-zinc-300 p-0.5 rounded transition-colors shrink-0"
            title="复制命令行"
          >
            {copied ? <Check className="w-3 h-3 text-emerald-500" /> : <Copy className="w-3 h-3" />}
          </button>
        </div>
      )}

      {/* 代码补丁红绿 Diff 呈现区 */}
      {hasDiff && (
        <div className="ml-5 mr-1 mt-1 mb-1 rounded-lg overflow-hidden border border-slate-200/80 dark:border-zinc-800/70 px-3 py-1.5 bg-slate-900 dark:bg-zinc-950/90">
          <DiffViewerCard
            filePath={meta.target || ev.file_path || 'file'}
            unifiedDiff={ev.unified_diff || (rawOutput.match(/```diff\n([\s\S]*?)\n```/)?.[1] || '')}
            snapshotTreeHash={ev.snapshot_tree_hash || (rawOutput.match(/快照 Hash:\s*([a-f0-9]{40})/i)?.[1])}
          />
        </div>
      )}

      {/* 输出内容呈现区 (仅调试视图或用户点击展开时显示，适配深浅色) */}
      {showRawDetails && rawOutput && !hasDiff ? (
        <div className="ml-5 mr-1 mt-1 mb-1.5 rounded-lg border border-slate-200/80 dark:border-zinc-800/70 px-2.5 py-1.5 bg-slate-50/90 dark:bg-zinc-900/60 text-slate-700 dark:text-zinc-300 font-mono text-[11px] leading-relaxed">
          <div className="whitespace-pre-wrap break-all max-h-48 overflow-y-auto selection:bg-sky-500/20">
            {visibleOutput}
          </div>
          {isLongOutput && (
            <button
              type="button"
              onClick={() => setIsOutputExpanded(!isOutputExpanded)}
              className="mt-1 text-[10.5px] text-sky-600 dark:text-sky-400 hover:underline inline-flex items-center space-x-1 font-sans font-medium"
            >
              {isOutputExpanded ? <ChevronUp className="w-3 h-3" /> : <ChevronDown className="w-3 h-3" />}
              <span>{isOutputExpanded ? '收起输出' : `展开完整输出 (共 ${outputLines.length} 行)`}</span>
            </button>
          )}
        </div>
      ) : showRawDetails && ev.compressed && meta.type !== 'command' && !hasDiff ? (
        <div className="ml-5 mr-1 mt-1 mb-1.5 rounded-lg border border-slate-200/80 dark:border-zinc-800/70 px-2.5 py-1 bg-slate-50/80 dark:bg-zinc-900/50 text-[11px] text-slate-600 dark:text-zinc-400 font-mono">
          {ev.compressed}
        </div>
      ) : null}
    </div>
  );
}

export function InlineToolCard({
  events,
  onApprove,
  debugMode = false,
  mode = 'all',
}: InlineToolCardProps) {
  if (!events || events.length === 0) return null;

  // 待用户审批的高危命令始终独立高亮展示
  const pendingApprovals = events.filter((e) => e.status === 'require_approval');
  const regularEvents = events.filter((e) => e.status !== 'require_approval');

  const showApprovals = mode !== 'process_only' && pendingApprovals.length > 0;
  const showRegular = mode !== 'approval_only' && regularEvents.length > 0;

  const runningCount = regularEvents.filter((e) => e.status === 'running').length;
  const deniedCount = regularEvents.filter(
    (e) => e.status === 'denied' || e.status === 'rejected'
  ).length;

  // 多事件时：若有正在运行中或被拦截的步骤，默认展开；否则由用户按需展开
  const [isGroupExpanded, setIsGroupExpanded] = useState<boolean>(
    runningCount > 0 || deniedCount > 0
  );

  if (!showApprovals && !showRegular) return null;

  const lastRegular = regularEvents[regularEvents.length - 1];
  const singleStepSummary =
    regularEvents.length === 1 && lastRegular
      ? formatToolNaturalDescription({
          name: lastRegular.name,
          command: lastRegular.command,
          compressed: lastRegular.compressed,
        })
      : '';

  return (
    <div className="w-full max-w-[94%] md:max-w-[88%] space-y-1.5 my-0.5">
      {/* 1. 待人工审批项：独立显眼高危警告卡片（始终留在视口下方确保可交互） */}
      {showApprovals &&
        pendingApprovals.map((ev) => (
          <div
            key={ev.call_id}
            className="rounded-xl border border-amber-500/40 bg-amber-500/10 p-3.5 space-y-2.5 shadow-sm animate-fade-in"
          >
            <div className="flex items-center justify-between">
              <div className="flex items-center space-x-2 text-amber-600 dark:text-amber-400 text-xs font-bold">
                <AlertTriangle className="w-4 h-4 shrink-0" />
                <span>安全沙箱拦截：Agent 申请执行本机终端命令</span>
              </div>
              {ev.cwd && (
                <span className="text-[11px] text-muted-foreground font-mono truncate max-w-[220px]">
                  目录: {ev.cwd}
                </span>
              )}
            </div>

            {ev.reason && (
              <p className="text-xs text-foreground/90">
                <span className="text-muted-foreground">执行目的：</span>
                {ev.reason}
              </p>
            )}

            <div className="px-3 py-2 rounded-lg bg-black/80 text-emerald-400 font-mono text-xs break-all">
              $ {ev.command}
            </div>

            <div className="flex items-center justify-end space-x-2 pt-1">
              <button
                type="button"
                onClick={() => onApprove(ev.call_id, false)}
                className="px-3 py-1.5 rounded-lg bg-rose-500/15 hover:bg-rose-500/25 text-rose-600 dark:text-rose-400 text-xs font-semibold transition-colors"
              >
                拒绝执行
              </button>
              <button
                type="button"
                onClick={() => onApprove(ev.call_id, true)}
                className="px-3.5 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-semibold transition-colors shadow-sm"
              >
                允许执行
              </button>
            </div>
          </div>
        ))}

      {/* 2. 常规执行步骤：Gemini 式无边框、无底色单行触发条（点击展开明细） */}
      {showRegular && (
        <div>
          <button
            type="button"
            onClick={() => setIsGroupExpanded((prev) => !prev)}
            className="inline-flex items-center gap-1.5 py-0.5 text-[12.5px] text-slate-500 dark:text-zinc-400 hover:text-slate-900 dark:hover:text-zinc-200 transition-colors text-left max-w-full select-none"
          >
            {runningCount > 0 ? (
              <Loader2 className="w-3.5 h-3.5 text-emerald-500 animate-spin shrink-0" />
            ) : deniedCount > 0 ? (
              <ShieldAlert className="w-3.5 h-3.5 text-rose-500 shrink-0" />
            ) : (
              <span className="w-1.5 h-1.5 rounded-full bg-slate-400/70 dark:bg-zinc-500/70 shrink-0" />
            )}

            <span className="truncate font-medium">
              {runningCount > 0
                ? `正在执行 ${regularEvents.length} 个步骤...`
                : regularEvents.length === 1
                ? singleStepSummary
                : `${regularEvents.length} 个步骤`}
              {deniedCount > 0 ? ` · 拦截 ${deniedCount}` : ''}
            </span>

            {isGroupExpanded ? (
              <ChevronDown className="w-3.5 h-3.5 shrink-0 text-slate-400 dark:text-zinc-500" />
            ) : (
              <ChevronRight className="w-3.5 h-3.5 shrink-0 text-slate-400 dark:text-zinc-500" />
            )}
          </button>

          {isGroupExpanded && (
            <div className="mt-1 ml-1 space-y-0.5 pl-3 border-l border-slate-200 dark:border-zinc-800 max-h-[420px] overflow-y-auto">
              {regularEvents.map((ev, stepIdx) => (
                <SingleEventCard
                  key={ev.call_id || stepIdx}
                  ev={ev}
                  debugMode={debugMode}
                />
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
