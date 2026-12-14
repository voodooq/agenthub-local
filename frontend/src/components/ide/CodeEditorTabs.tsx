'use client';

import React, { useRef, useState, useEffect } from 'react';
import Editor, { DiffEditor, loader, type OnMount } from '@monaco-editor/react';
import type * as MonacoNS from 'monaco-editor';
import {
  X,
  Save,
  Sparkles,
  AlertTriangle,
  Lock,
  Loader2,
  GitCompare,
  Code2,
} from 'lucide-react';
import { useTheme } from '@/context/ThemeContext';
import { IdeEditorTab, IdeSelectionPayload } from './types';

// 强制配置 Monaco 从同源本地静态资源加载，严禁访问外部 CDN
if (typeof window !== 'undefined') {
  loader.config({ paths: { vs: '/monaco/vs' } });
}

interface CodeEditorTabsProps {
  tabs: IdeEditorTab[];
  activePath: string | null;
  onSelectTab: (relPath: string) => void;
  onCloseTab: (relPath: string) => void;
  onChangeContent: (relPath: string, nextValue: string) => void;
  onSaveTab: (relPath: string, forceOverwrite?: boolean) => void;
  onResolveConflict: (relPath: string, resolution: 'accept_external' | 'keep_local') => void;
  onSendSelection: (selection: IdeSelectionPayload) => void;
}

export function CodeEditorTabs({
  tabs,
  activePath,
  onSelectTab,
  onCloseTab,
  onChangeContent,
  onSaveTab,
  onResolveConflict,
  onSendSelection,
}: CodeEditorTabsProps) {
  const { resolvedTheme } = useTheme();
  const monacoTheme = resolvedTheme === 'dark' ? 'vs-dark' : 'vs';

  const editorRef = useRef<MonacoNS.editor.IStandaloneCodeEditor | null>(null);
  const monacoRef = useRef<typeof MonacoNS | null>(null);
  const activeTabRef = useRef<IdeEditorTab | null>(null);
  const onSaveTabRef = useRef(onSaveTab);
  const onSendSelectionRef = useRef(onSendSelection);

  const [hasSelection, setHasSelection] = useState(false);

  const activeTab = tabs.find((t) => t.relPath === activePath) || null;
  activeTabRef.current = activeTab;
  onSaveTabRef.current = onSaveTab;
  onSendSelectionRef.current = onSendSelection;

  // 清理已关闭标签页对应的 Monaco Model，释放内存与撤销栈
  const prevTabPathsRef = useRef<string[]>([]);
  useEffect(() => {
    const curSet = new Set(tabs.map((t) => t.relPath));
    const removed = prevTabPathsRef.current.filter((p) => !curSet.has(p));
    prevTabPathsRef.current = tabs.map((t) => t.relPath);

    if (removed.length > 0 && monacoRef.current) {
      const models = monacoRef.current.editor.getModels();
      for (const relPath of removed) {
        const normalizedTarget = relPath.startsWith('/') ? relPath : `/${relPath}`;
        for (const m of models) {
          if (m.uri.path === normalizedTarget || m.uri.path.endsWith(`/${relPath}`)) {
            m.dispose();
          }
        }
      }
    }
  }, [tabs]);

  const emitCurrentSelection = () => {
    const editor = editorRef.current;
    const tab = activeTabRef.current;
    if (!editor || !tab) return;
    const sel = editor.getSelection();
    const model = editor.getModel();
    if (!sel || !model || sel.isEmpty()) return;
    const selectedText = model.getValueInRange(sel);
    if (!selectedText.trim()) return;
    onSendSelectionRef.current({
      relPath: tab.relPath,
      startLine: sel.startLineNumber,
      endLine: sel.endLineNumber,
      selectedText,
    });
  };

  const handleEditorMount: OnMount = (editor, monaco) => {
    editorRef.current = editor;
    monacoRef.current = monaco;

    // 绑定编辑器内部 Ctrl+S / Cmd+S 保存快捷键
    editor.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyS, () => {
      const tab = activeTabRef.current;
      if (tab && !tab.readonly) {
        onSaveTabRef.current(tab.relPath);
      }
    });

    // 右键菜单加入「发送选中代码给 Agent」
    editor.addAction({
      id: 'agenthub-send-selection-to-agent',
      label: '发送选中代码给 Agent',
      contextMenuGroupId: 'navigation',
      contextMenuOrder: 1.5,
      run: () => {
        emitCurrentSelection();
      },
    });

    editor.onDidChangeCursorSelection((e) => {
      setHasSelection(!e.selection.isEmpty());
    });
  };

  const isDirty = (tab: IdeEditorTab) => !tab.readonly && tab.content !== tab.savedContent;

  const handleRequestClose = (tab: IdeEditorTab, e: React.MouseEvent) => {
    e.stopPropagation();
    if (isDirty(tab)) {
      const ok = window.confirm(`文件「${tab.name}」有未保存修改，确定放弃修改并关闭吗？`);
      if (!ok) return;
    }
    onCloseTab(tab.relPath);
  };

  if (tabs.length === 0) {
    return (
      <div className="h-full flex flex-col items-center justify-center bg-background text-muted-foreground px-6 text-center select-none">
        <Code2 className="w-10 h-10 mb-3 text-emerald-500/50" />
        <p className="text-sm font-medium text-foreground/80">工作区代码编辑器已就绪</p>
        <p className="text-xs mt-1.5 max-w-sm leading-relaxed">
          从左侧文件树点击文件打开编辑，支持多标签页、`Ctrl+S` 保存、右键选中代码发送给右侧 Agent 协同修改。
        </p>
      </div>
    );
  }

  return (
    <div className="h-full flex flex-col bg-background overflow-hidden">
      {/* 多标签页栏 */}
      <div className="flex items-center border-b border-border bg-surface-50 dark:bg-[#11161b] overflow-x-auto shrink-0">
        <div className="flex items-center flex-1 min-w-0 overflow-x-auto">
          {tabs.map((tab) => {
            const active = tab.relPath === activePath;
            const dirty = isDirty(tab);
            return (
              <div
                key={tab.relPath}
                onClick={() => onSelectTab(tab.relPath)}
                title={tab.relPath}
                className={`group flex items-center gap-1.5 px-3 py-2 text-xs border-r border-border cursor-pointer select-none shrink-0 max-w-[200px] transition-colors ${
                  active
                    ? 'bg-background text-foreground font-medium border-t-2 border-t-emerald-500'
                    : 'text-muted-foreground hover:text-foreground hover:bg-surface-100/60'
                }`}
              >
                {tab.readonly && <Lock className="w-3 h-3 text-amber-500 shrink-0" />}
                <span className="truncate">{tab.name}</span>
                {dirty && (
                  <span
                    className="w-2 h-2 rounded-full bg-amber-500 shrink-0"
                    title="有未保存更改"
                  />
                )}
                <button
                  type="button"
                  onClick={(e) => handleRequestClose(tab, e)}
                  title="关闭标签页"
                  className="ml-0.5 p-0.5 rounded hover:bg-surface-200 text-muted-foreground hover:text-foreground opacity-70 group-hover:opacity-100"
                >
                  <X className="w-3 h-3" />
                </button>
              </div>
            );
          })}
        </div>

        {/* 右侧快捷工具按钮 */}
        {activeTab && (
          <div className="flex items-center gap-1.5 px-2.5 shrink-0 border-l border-border">
            {hasSelection && !activeTab.isBinary && (
              <button
                type="button"
                onClick={emitCurrentSelection}
                className="inline-flex items-center gap-1 px-2 py-1 rounded-md text-[11px] font-medium bg-emerald-500/15 hover:bg-emerald-500/25 text-emerald-700 dark:text-emerald-300 border border-emerald-500/30 transition-colors"
                title="将当前选中代码发送给右侧 Agent"
              >
                <Sparkles className="w-3 h-3" />
                <span>发送选区给 Agent</span>
              </button>
            )}
            <button
              type="button"
              disabled={activeTab.readonly || !isDirty(activeTab) || Boolean(activeTab.isSaving)}
              onClick={() => onSaveTab(activeTab.relPath)}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md text-[11px] font-medium bg-surface-100 hover:bg-surface-200 disabled:opacity-45 text-foreground border border-border transition-colors"
              title="保存文件 (Ctrl+S)"
            >
              {activeTab.isSaving ? (
                <Loader2 className="w-3 h-3 animate-spin" />
              ) : (
                <Save className="w-3 h-3" />
              )}
              <span>保存</span>
            </button>
          </div>
        )}
      </div>

      {/* 只读 / 编码提示条 */}
      {activeTab && activeTab.encodingWarning && (
        <div className="px-3 py-1.5 bg-amber-500/12 border-b border-amber-500/30 text-amber-700 dark:text-amber-300 text-[11px] flex items-center gap-2 shrink-0">
          <AlertTriangle className="w-3.5 h-3.5 shrink-0" />
          <span>{activeTab.encodingWarning}</span>
        </div>
      )}

      {/* 外部/Agent 修改冲突 Diff 确认条 */}
      {activeTab && activeTab.externalConflict && (
        <div className="px-3 py-2 bg-sky-500/12 border-b border-sky-500/30 text-sky-800 dark:text-sky-200 text-xs flex flex-wrap items-center justify-between gap-2 shrink-0">
          <div className="flex items-center gap-2">
            <GitCompare className="w-4 h-4 text-sky-500 shrink-0" />
            <span>
              磁盘文件已被 Agent 或外部程序修改，左侧为最新磁盘版本，右侧为您的未保存修改：
            </span>
          </div>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={() => onResolveConflict(activeTab.relPath, 'accept_external')}
              className="px-2.5 py-1 rounded-md bg-emerald-600 hover:bg-emerald-700 text-white text-[11px] font-medium transition-colors"
            >
              采用最新版本
            </button>
            <button
              type="button"
              onClick={() => onResolveConflict(activeTab.relPath, 'keep_local')}
              className="px-2.5 py-1 rounded-md bg-surface-100 hover:bg-surface-200 border border-border text-foreground text-[11px] font-medium transition-colors"
            >
              保留我的修改并覆盖保存
            </button>
          </div>
        </div>
      )}

      {/* 编辑主体区 */}
      <div className="flex-1 min-h-0 relative">
        {!activeTab ? null : activeTab.isLoading ? (
          <div className="h-full flex items-center justify-center text-xs text-muted-foreground gap-2">
            <Loader2 className="w-4 h-4 animate-spin text-emerald-500" />
            <span>正在读取文件...</span>
          </div>
        ) : activeTab.isBinary ? (
          <div className="h-full flex flex-col items-center justify-center text-xs text-muted-foreground px-6 text-center">
            <Lock className="w-8 h-8 mb-2 text-amber-500/70" />
            <p className="font-medium text-foreground/80">二进制文件暂不支持文本编辑</p>
            <p className="mt-1">{activeTab.relPath}</p>
          </div>
        ) : activeTab.externalConflict ? (
          <DiffEditor
            height="100%"
            language={activeTab.language}
            theme={monacoTheme}
            original={activeTab.externalConflict.content}
            modified={activeTab.content}
            options={{
              readOnly: true,
              renderSideBySide: true,
              automaticLayout: true,
              minimap: { enabled: false },
              fontSize: 13,
              scrollBeyondLastLine: false,
            }}
          />
        ) : (
          <Editor
            height="100%"
            path={activeTab.relPath}
            language={activeTab.language}
            theme={monacoTheme}
            value={activeTab.content}
            onMount={handleEditorMount}
            onChange={(val) => {
              if (!activeTab.readonly && val !== undefined) {
                onChangeContent(activeTab.relPath, val);
              }
            }}
            options={{
              readOnly: activeTab.readonly,
              automaticLayout: true,
              minimap: { enabled: false },
              fontSize: 13,
              tabSize: 2,
              wordWrap: 'off',
              scrollBeyondLastLine: false,
              smoothScrolling: true,
              cursorBlinking: 'smooth',
            }}
          />
        )}
      </div>
    </div>
  );
}
