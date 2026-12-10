'use client';

import React, { useState, useRef, useEffect } from 'react';
import { ChevronDown, ChevronRight, ChevronUp, Sparkles } from 'lucide-react';

interface ThinkingBlockProps {
  content: string;
  isStreaming?: boolean;
  thinkingLevel?: string;
}

export function ThinkingBlock({ content, isStreaming, thinkingLevel = 'high' }: ThinkingBlockProps) {
  // 默认收起，避免大量推演草稿挤占主要对话视线；支持用户一键展开查看
  const [isExpanded, setIsExpanded] = useState(false);
  const scrollContainerRef = useRef<HTMLDivElement | null>(null);
  // 仅当用户未主动上滑查看历史思考时，才自动贴底显示最新一行
  const shouldAutoScrollRef = useRef(true);

  useEffect(() => {
    if (!isExpanded) {
      shouldAutoScrollRef.current = true;
      return;
    }
    const el = scrollContainerRef.current;
    if (!el || !shouldAutoScrollRef.current) return;
    const rafId = requestAnimationFrame(() => {
      el.scrollTop = el.scrollHeight;
    });
    return () => cancelAnimationFrame(rafId);
  }, [isExpanded, content]);

  const handleScroll = () => {
    const el = scrollContainerRef.current;
    if (!el) return;
    const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
    shouldAutoScrollRef.current = distanceFromBottom <= 32;
  };

  if (!content) return null;

  const levelName =
    thinkingLevel === 'high' ? '深度推演' : thinkingLevel === 'medium' ? '适中思考' : '极速分析';
  const charCount = content.trim().length;

  return (
    <div className="my-1 max-w-[94%] md:max-w-[88%]">
      {/* 极简单行思考触发头（对标参考图 2/3/4，无框轻量） */}
      <button
        type="button"
        onClick={() => setIsExpanded(!isExpanded)}
        className="group inline-flex items-center gap-1.5 py-0.5 text-[12.5px] text-slate-500 dark:text-zinc-400 transition-colors hover:text-slate-900 dark:hover:text-zinc-200 select-none"
      >
        {isStreaming && (
          <Sparkles
            className="h-3.5 w-3.5 shrink-0 text-emerald-500 gemini-sparkle-pulse"
            strokeWidth={1.85}
          />
        )}
        <span className="font-medium tracking-tight">
          {isStreaming ? `正在思考 · ${levelName}` : `思考过程 · ${levelName}`}
        </span>
        <span className="text-[11px] text-slate-400 dark:text-zinc-500 font-mono tabular-nums">
          {charCount} 字
        </span>
        {isExpanded ? (
          <ChevronDown className="h-3.5 w-3.5 text-slate-400 dark:text-zinc-500 transition-transform" />
        ) : (
          <ChevronRight className="h-3.5 w-3.5 text-slate-400 dark:text-zinc-500 transition-transform group-hover:translate-x-0.5" />
        )}
      </button>

      {/* 左侧细竖线时间轴式展开区 */}
      <div className="gemini-accordion-content" data-open={isExpanded ? 'true' : 'false'}>
        <div className="gemini-accordion-inner">
          <div className="mt-1.5 ml-1 pl-3.5 border-l border-slate-200 dark:border-zinc-800 py-1">
            <div
              ref={scrollContainerRef}
              onScroll={handleScroll}
              className="text-[12px] leading-relaxed font-sans text-slate-600 dark:text-zinc-400 max-h-64 overflow-y-auto whitespace-pre-wrap break-anywhere selection:bg-sky-500/20"
            >
              {content}
            </div>
            <div className="mt-1.5 flex justify-end">
              <button
                type="button"
                onClick={() => setIsExpanded(false)}
                className="text-[11px] text-slate-400 hover:text-slate-700 dark:text-zinc-500 dark:hover:text-zinc-300 inline-flex items-center space-x-1 transition-colors"
              >
                <ChevronUp className="w-3 h-3" />
                <span>收起思路</span>
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
