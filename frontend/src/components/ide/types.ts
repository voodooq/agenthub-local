/**
 * IDE 模式共享类型定义
 */

export interface IdeTreeEntry {
  name: string;
  rel_path: string;
  type: 'dir' | 'file';
  size: number;
  mtime: number;
}

export interface IdeEditorTab {
  relPath: string;
  name: string;
  language: string;
  content: string;
  savedContent: string;
  mtime: number;
  readonly: boolean;
  isBinary: boolean;
  encodingWarning: string | null;
  isLoading?: boolean;
  isSaving?: boolean;
  /** 当文件存在未保存修改且外部/Agent 更新了磁盘文件时，暂存外部版本以弹出 Diff 确认 */
  externalConflict?: {
    content: string;
    mtime: number;
  } | null;
}

export interface IdeSelectionPayload {
  relPath: string;
  startLine: number;
  endLine: number;
  selectedText: string;
}
