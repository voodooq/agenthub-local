'use client';

import React from 'react';
import { AlertTriangle, RotateCw } from 'lucide-react';

interface ChatErrorBoundaryProps {
  children: React.ReactNode;
  /** global: 整页级兜底恢复面板; inline: 单条消息局部降级展示纯文本 */
  mode?: 'global' | 'inline';
  /** inline 模式下渲染异常时兜底显示的原始文本 */
  fallbackText?: string;
}

interface ChatErrorBoundaryState {
  hasError: boolean;
  errorMessage: string;
}

/**
 * 前端渲染错误隔离边界（ErrorBoundary）
 * 防止单条消息的 Markdown / KaTeX / 图表异常或偶发状态错乱导致整页白屏或桌面端崩溃退出。
 */
export class ChatErrorBoundary extends React.Component<
  ChatErrorBoundaryProps,
  ChatErrorBoundaryState
> {
  constructor(props: ChatErrorBoundaryProps) {
    super(props);
    this.state = { hasError: false, errorMessage: '' };
  }

  static getDerivedStateFromError(error: Error): ChatErrorBoundaryState {
    return {
      hasError: true,
      errorMessage: error?.message || '未知渲染异常',
    };
  }

  componentDidCatch(error: Error, info: React.ErrorInfo): void {
    console.error('[ChatErrorBoundary] 已拦截局部渲染异常，避免整页白屏:', error, info);
  }

  componentDidUpdate(prevProps: ChatErrorBoundaryProps): void {
    if (this.state.hasError && prevProps.fallbackText !== this.props.fallbackText) {
      this.setState({ hasError: false, errorMessage: '' });
    }
  }

  private handleReset = () => {
    this.setState({ hasError: false, errorMessage: '' });
  };

  render() {
    if (!this.state.hasError) {
      return this.props.children;
    }

    if (this.props.mode === 'inline') {
      return (
        <div className="rounded-xl border border-amber-500/35 bg-amber-500/10 px-3 py-2 text-xs space-y-1.5">
          <div className="flex items-center justify-between gap-2 text-amber-600 dark:text-amber-300">
            <span className="inline-flex items-center gap-1.5 font-medium">
              <AlertTriangle className="w-3.5 h-3.5 shrink-0" />
              <span>该条消息富文本渲染异常，已自动切换为纯文本安全视图</span>
            </span>
            <button
              type="button"
              onClick={this.handleReset}
              className="px-2 py-0.5 rounded border border-amber-500/40 hover:bg-amber-500/20 text-[11px] shrink-0"
            >
              重试渲染
            </button>
          </div>
          {this.props.fallbackText && (
            <pre className="whitespace-pre-wrap break-anywhere font-mono text-[11.5px] text-foreground/90 max-h-96 overflow-y-auto bg-black/15 rounded-lg p-2">
              {this.props.fallbackText}
            </pre>
          )}
        </div>
      );
    }

    return (
      <div className="min-h-screen w-full flex items-center justify-center bg-background text-foreground p-6">
        <div className="max-w-md w-full rounded-2xl border border-border bg-surface-card p-6 shadow-xl space-y-4">
          <div className="flex items-center gap-2.5 text-amber-500">
            <AlertTriangle className="w-5 h-5 shrink-0" />
            <h2 className="text-base font-semibold text-foreground">界面遇到局部渲染异常已安全保护</h2>
          </div>
          <p className="text-xs text-muted-foreground leading-relaxed">
            为防止前端页面闪退或工作进度丢失，系统已拦截本次界面异常（{this.state.errorMessage}）。你的对话与后端任务均安全保留。
          </p>
          <div className="flex items-center gap-2 pt-1">
            <button
              type="button"
              onClick={this.handleReset}
              className="px-3.5 py-2 rounded-xl bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-medium inline-flex items-center gap-1.5"
            >
              <RotateCw className="w-3.5 h-3.5" />
              <span>立即恢复工作台</span>
            </button>
            <button
              type="button"
              onClick={() => window.location.reload()}
              className="px-3.5 py-2 rounded-xl border border-border bg-surface-100 hover:bg-surface-200 text-xs text-foreground"
            >
              重新加载页面
            </button>
          </div>
        </div>
      </div>
    );
  }
}

