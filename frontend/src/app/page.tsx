'use client';

import React, { useState, useEffect, useRef, useCallback } from 'react';
import ReactMarkdown from 'react-markdown';
import {
  CHAT_REHYPE_PLUGINS,
  CHAT_REMARK_PLUGINS,
  normalizeMathMarkdown,
} from '@/utils/mathNormalizer';
import {
  Send,
  Square,
  PanelRight,
  RefreshCw,
  Plus,
  Paperclip,
  X,
  Sparkles,
  Sliders,
  Brain,
  ClipboardList,
  EyeOff,
  AlertTriangle,
  CheckCircle2,
  Compass,
  UploadCloud,
  FileText,
  FileSpreadsheet,
  Info,
  PackageOpen,
  Maximize2,
  Minimize2,
  ChevronDown,
  ChevronRight,
  GitBranch,
  ArrowUpRight,
  ArrowRight,
  FolderGit2,
  Box,
  Users,
  Bot,
  Cloud,
  Loader2,
  Code2,
  ArrowDown,
  Mic,
  Check,
  Copy,
  Pencil,
} from 'lucide-react';
import { startVoiceRecorder, VoiceRecorderController } from '@/utils/audioRecorder';

import { useDevDebugMode } from '@/hooks/useDevDebugMode';
import { useDeviceProfile } from '@/hooks/useDeviceProfile';
import { groupMessagesByTurn } from '@/utils/turnTimeline';
import { MobileShell } from '@/components/mobile/MobileShell';
import { SaveToWikiModal } from '@/components/wiki/SaveToWikiModal';
import { SchemaWarningCard } from '@/components/chat/SchemaWarningCard';
import { FollowupAndSnapshotBar } from '@/components/chat/FollowupAndSnapshotBar';

import { Sidebar, MainNavHub } from '@/components/Sidebar';
import { AgentsView, AgentItem } from '@/components/AgentsView';
import { CapabilityMarketView } from '@/components/market/CapabilityMarketView';
import { MasterCommandScreen } from '@/components/master/MasterCommandScreen';
import { useAgentHubRole } from '@/utils/roleAccess';
import { LibraryView } from '@/components/LibraryView';
import { LLMWikiView } from '@/components/LLMWikiView';
import { ScheduledView } from '@/components/ScheduledView';
import { SkillsView } from '@/components/SkillsView';
import { StatusPill } from '@/components/StatusPill';
import { ModelSelector, ThinkingLevel, ModelOption } from '@/components/ModelSelector';
import { ThinkingBlock } from '@/components/ThinkingBlock';
import { ChatErrorBoundary } from '@/components/ChatErrorBoundary';
import { MessageActions } from '@/components/MessageActions';
import { PromptStarterCards } from '@/components/PromptStarterCards';
import { CanvasDrawer } from '@/components/CanvasDrawer';
import { SearchModal } from '@/components/SearchModal';
import { AccountModal } from '@/components/AccountModal';
import { SyncModal } from '@/components/SyncModal';
import { SettingsModal, ActiveModelsState } from '@/components/SettingsModal';
import { UpdateModal } from '@/components/UpdateModal';
import { WorkMode } from '@/components/TopModeSwitcher';
import { HardwareHud } from '@/components/HardwareHud';
import { RightActionDrawer } from '@/components/RightActionDrawer';
import { SwarmBoardDrawer } from '@/components/SwarmBoardDrawer';
import { CommandAutocomplete } from '@/components/CommandAutocomplete';
import { ThemeToggle } from '@/components/ThemeToggle';
import { LanguageToggle } from '@/components/LanguageToggle';
import { MemoryHubModal, MemoryHubView, MemoryHubTab } from '@/components/MemoryHubModal';
import { InlineToolCard } from '@/components/InlineToolCard';
import { ImportWizardModal } from '@/components/ImportWizardModal';
import { LoopHUD } from '@/components/LoopHUD';
import { ApprovalCard } from '@/components/ApprovalCard';
import { SkillPickerModal } from '@/components/SkillPickerModal';
import { SopDrawer } from '@/components/SopDrawer';
import { AssistantMarkdownMessage } from '@/components/AssistantMarkdownMessage';
import { TokenMetricsFooterBar } from '@/components/TokenMetricsFooterBar';
import { TokenStatsModal } from '@/components/TokenStatsModal';
import { SessionTimelineRail } from '@/components/SessionTimelineRail';

import { GeneratedFileChip } from '@/components/GeneratedFileChip';
import { EditedFilesCard } from '@/components/EditedFilesCard';
import { IdeWorkspaceShell } from '@/components/ide/IdeWorkspaceShell';
import { IdeSelectionPayload } from '@/components/ide/types';
import { DeliverablesCard } from '@/components/DeliverablesCard';
import { useVerifiedWorkspacePaths } from '@/hooks/useVerifiedWorkspacePaths';
import { buildActiveSystemOverride } from '@/utils/personalityHelper';
import { fetchAgentHubRoleSnapshot } from '@/utils/roleAccess';
import {
  MAX_AUTO_RETRY_ROUNDS,
  getRetryDelaySeconds,
  formatRetryCountdownNotice,
  AutoRetryState,
} from '@/utils/retryHelper';
import { generateScenarioThinking } from '@/utils/scenarioThinking';
import {
  sanitizeAssistantContent,
  splitSingleProcessDeliverable,
  splitTrailingProcessDeliverables,
} from '@/utils/toolTagSanitizer';
import {
  Conversation,
  Message,
  SearchResult,
  StatusPillData,
  SceneMode,
  ToolExecutionCardItem,
  Workspace,
  TaskLoopResponse,
  SkillItem,
  ExecutionStrategy,
  InquirySubmitAction,
  PlanStepItem,
  ConfirmedFactItem,
  MemoryFactItem,
  TurnTokenMetrics,
  EditedFileItem,
  UpdateStatusData,
  SwarmInfo,
  SwarmMember,
  SwarmMessage,
} from '@/types';
import { apiFetch, downloadWorkspaceFile, getAccessToken, isLoopbackHostname } from '@/utils/apiClient';
import {
  cleanFilePathCandidate,
  extractGeneratedFilePaths,
  isAbortedOrErrorMessage,
  isNavigableLocalFilePath,
} from '@/utils/filePathDetector';
import {
  computeInquiryCardLocked,
  hasInteractiveInquiryBlock,
  normalizeInteractiveInquiryMarkdown,
  resolveMessageInquiryKey,
} from '@/utils/inquiryWorkflow';
import {
  fetchExtensionSkills,
  fetchWorkspaceSkills,
  invalidateAndRefreshSkills,
  isSkillFilePath,
  prefetchExtensionSkills,
  prefetchWorkspaceSkills,
  subscribeSkillsUpdated,
} from '@/utils/skillCache';
import {
  AttachmentCategory,
  AttachmentLimitsConfig,
  DEFAULT_ATTACHMENT_LIMITS,
  FILE_INPUT_ACCEPT,
  MAX_ATTACHMENTS_PER_MESSAGE,
  ParsedUserAttachment,
  SUPPORTED_ATTACHMENT_GROUPS,
  buildMessageWithAttachmentsAnchor,
  formatFileSize,
  parseMessageAttachments,
  validateAttachmentCandidate,
} from '@/utils/attachmentPolicy';

export default function Page() {
  const { mode, setForceDesktop } = useDeviceProfile();
  const { loaded: roleLoaded, canMasterControl } = useAgentHubRole();
  const [masterScreenOpen, setMasterScreenOpen] = useState(false);

  useEffect(() => {
    const syncScreenFlag = () => {
      if (typeof window === 'undefined') return;
      const hashHit = window.location.hash === '#master-screen';
      const queryHit = new URLSearchParams(window.location.search).get('view') === 'master-screen';
      setMasterScreenOpen(hashHit || queryHit);
    };
    syncScreenFlag();
    const handleOpenScreen = () => {
      if (window.location.hash !== '#master-screen') {
        window.history.replaceState(null, '', '#master-screen');
      }
      setMasterScreenOpen(true);
    };
    const handleCloseScreen = () => {
      if (window.location.hash === '#master-screen') {
        window.history.replaceState(null, '', `${window.location.pathname}${window.location.search}`);
      }
      setMasterScreenOpen(false);
    };
    window.addEventListener('hashchange', syncScreenFlag);
    window.addEventListener('agenthub:open-master-screen', handleOpenScreen);
    window.addEventListener('agenthub:close-master-screen', handleCloseScreen);
    return () => {
      window.removeEventListener('hashchange', syncScreenFlag);
      window.removeEventListener('agenthub:open-master-screen', handleOpenScreen);
      window.removeEventListener('agenthub:close-master-screen', handleCloseScreen);
    };
  }, []);

  if (masterScreenOpen && roleLoaded && canMasterControl) {
    return (
      <MasterCommandScreen
        onBack={() => window.dispatchEvent(new CustomEvent('agenthub:close-master-screen'))}
      />
    );
  }

  if (mode === 'mobile') {
    return <MobileShell onSwitchToDesktop={() => setForceDesktop(true)} />;
  }

  return <DesktopWorkbench />;
}

function DesktopWorkbench() {
  const { isDevDebug, toggleDevDebug } = useDevDebugMode();

  useEffect(() => {
    const saved = window.localStorage.getItem('agenthub_chat_density');
    if (saved === 'compact' || saved === 'standard' || saved === 'large') {
      document.documentElement.dataset.chatDensity = saved;
    }
  }, []);
  const [saveWikiTarget, setSaveWikiTarget] = useState<{
    content: string;
    sourceType: 'chat_decision' | 'sql_snapshot';
  } | null>(null);
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [activeConvId, setActiveConvId] = useState<string | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [activeLoop, setActiveLoop] = useState<TaskLoopResponse | null>(null);
  const [isLoopHudExpanded, setIsLoopHudExpanded] = useState(false);
  const [sidebarAutoCollapseSignal, setSidebarAutoCollapseSignal] = useState(0);
  const prevCanvasOpenRef = useRef(false);
  const [showScrollToBottomBtn, setShowScrollToBottomBtn] = useState(false);
  const [copiedUserMsgKey, setCopiedUserMsgKey] = useState<string | null>(null);
  const [isIdeMode, setIsIdeMode] = useState(false);
  const [ideHasDirtyTabs, setIdeHasDirtyTabs] = useState(false);
  const ideContextRef = useRef<{ activeFile: string | null; openFiles: string[] }>({
    activeFile: null,
    openFiles: [],
  });
  const [ideExternalChanges, setIdeExternalChanges] = useState<string[]>([]);
  const [ideExternalChangeSeq, setIdeExternalChangeSeq] = useState(0);
  const [ideOpenFileRequest, setIdeOpenFileRequest] = useState<{ relPath: string; seq: number } | null>(null);
  const [isPlusMenuOpen, setIsPlusMenuOpen] = useState(false);
  const plusMenuRef = useRef<HTMLDivElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [canUsePcVoice, setCanUsePcVoice] = useState(false);
  const [isPcVoiceListening, setIsPcVoiceListening] = useState(false);
  const [isPcVoiceTranscribing, setIsPcVoiceTranscribing] = useState(false);
  const [pcVoiceDurationSec, setPcVoiceDurationSec] = useState(0);
  const [pcVoiceLevel, setPcVoiceLevel] = useState(0);
  const [pcVoiceNotice, setPcVoiceNotice] = useState<string | null>(null);
  const pcVoiceRecorderRef = useRef<VoiceRecorderController | null>(null);
  const pcVoiceTimerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const pcVoiceNoticeTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [hasMountedKb, setHasMountedKb] = useState(false);
  const [isSkillPickerOpen, setIsSkillPickerOpen] = useState(false);
  const [selectedSopSkill, setSelectedSopSkill] = useState<SkillItem | null>(null);
  const [inputPrompt, setInputPrompt] = useState('');
  const [isInputExpanded, setIsInputExpanded] = useState(false);
  const [inputCursorPos, setInputCursorPos] = useState<number>(0);
  const [skillCatalog, setSkillCatalog] = useState<
    Array<{ id: string; name: string; command: string; version: string }>
  >([]);
  const [isStreaming, setIsStreaming] = useState(false);
  const isStreamingRef = useRef(false);
  type StreamAbortReason = 'none' | 'user' | 'switch' | 'connect_timeout' | 'idle_timeout';
  interface ActiveStreamMeta {
    controller: AbortController;
    convId: string | null;
    reason: StreamAbortReason;
  }
  const activeStreamMetaRef = useRef<ActiveStreamMeta | null>(null);
  // 按会话隔离的后台活跃流索引，确保会话切换时不中断后台推理与工具执行
  const activeStreamsMapRef = useRef<Map<string, ActiveStreamMeta>>(new Map());
  // 会话消息内存缓存：用于多会话平滑切换保活，彻底杜绝切出会话导致过程数据丢失
  const convMessagesCacheRef = useRef<Map<string, Message[]>>(new Map());
  // 会话长程任务 HUD 状态缓存
  const convLoopCacheRef = useRef<Map<string, TaskLoopResponse | null>>(new Map());

  const lastStreamErrorNoticeRef = useRef<{ convId: string; message: string } | null>(null);
  const pendingRolloverContinueRef = useRef<{ convId: string; prompt: string } | null>(null);
  const lastStatusPillSigRef = useRef<string>('');
  const lastActiveLoopSigRef = useRef<string>('');
  const activeLoopInFlightRef = useRef(false);
  const statusPillInFlightRef = useRef(false);
  const [statusPill, setStatusPill] = useState<StatusPillData | null>(null);

  // 模型未反馈中断：自动等待 9 轮阶梯加长重试状态
  const [autoRetryState, setAutoRetryState] = useState<AutoRetryState | null>(null);
  const autoRetryStateRef = useRef<AutoRetryState | null>(null);
  const autoRetryTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const autoRetryCountdownTimerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const lastSendArgsRef = useRef<{
    customPrompt?: string;
    approvedStepsForRequest?: PlanStepItem[];
    confirmedFactsForRequest?: ConfirmedFactItem[];
    overrideAttachments?: ParsedUserAttachment[];
    options?: any;
  } | null>(null);

  // 当前选中模型及可用模型列表
  const [currentModel, setCurrentModel] = useState<string>('');
  const hasUserSelectedModelRef = useRef(false);
  const [availableModels, setAvailableModels] = useState<ModelOption[]>([]);
  const [modelAccountInfo, setModelAccountInfo] = useState<{
    accountName: string;
    authLabel: string;
    isTested: boolean;
  }>({ accountName: '', authLabel: '', isTested: false });
  const [isSettingsOpen, setIsSettingsOpen] = useState(false);
  const [settingsInitialTab, setSettingsInitialTab] = useState<'models' | 'appearance' | 'personality'>('models');
  const [thinkingLevel, setThinkingLevel] = useState<ThinkingLevel>('high');

  // 工作模式与系统治理
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [activeWorkspaceId, setActiveWorkspaceId] = useState<string>('default');
  const [activeNavHub, setActiveNavHub] = useState<MainNavHub>('chat');
  const activeNavHubRef = useRef<MainNavHub>('chat');
  activeNavHubRef.current = activeNavHub;
  const [runningConvIds, setRunningConvIds] = useState<string[]>([]);
  const [unreadConvIds, setUnreadConvIds] = useState<string[]>([]);

  const markConvRunning = useCallback((cid: string, running: boolean) => {
    if (!cid) return;
    setRunningConvIds((prev) => {
      const exists = prev.includes(cid);
      if (running && !exists) return [...prev, cid];
      if (!running && exists) return prev.filter((x) => x !== cid);
      return prev;
    });
    if (running) {
      setUnreadConvIds((prev) => (prev.includes(cid) ? prev.filter((x) => x !== cid) : prev));
    }
  }, []);

  const markConvUnread = useCallback((cid: string, unread: boolean) => {
    if (!cid) return;
    setUnreadConvIds((prev) => {
      const exists = prev.includes(cid);
      if (unread && !exists) return [...prev, cid];
      if (!unread && exists) return prev.filter((x) => x !== cid);
      return prev;
    });
  }, []);

  // 当用户回到对话视图并查看某会话时，自动清除该会话的未读结果提醒圆点
  useEffect(() => {
    if (activeNavHub === 'chat' && activeConvId) {
      markConvUnread(activeConvId, false);
    }
  }, [activeNavHub, activeConvId, markConvUnread]);
  const [saveFileToast, setSaveFileToast] = useState<string | null>(null);
  const [saveFileToastType, setSaveFileToastType] = useState<'success' | 'warning' | 'error' | 'info'>('success');
  const toastTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const showFloatingToast = useCallback(
    (msg: string, variant: 'success' | 'warning' | 'error' | 'info' = 'success', durationMs = 3800) => {
      if (toastTimerRef.current) {
        clearTimeout(toastTimerRef.current);
      }
      setSaveFileToastType(variant);
      setSaveFileToast(msg);
      toastTimerRef.current = setTimeout(() => {
        setSaveFileToast(null);
        toastTimerRef.current = null;
      }, durationMs);
    },
    []
  );

  const handleSendMessageRef = useRef<any>(null);

  const cancelAutoRetry = useCallback((notify = true) => {
    if (autoRetryTimerRef.current) {
      clearTimeout(autoRetryTimerRef.current);
      autoRetryTimerRef.current = null;
    }
    if (autoRetryCountdownTimerRef.current) {
      clearInterval(autoRetryCountdownTimerRef.current);
      autoRetryCountdownTimerRef.current = null;
    }
    const hadPending = Boolean(autoRetryStateRef.current);
    setAutoRetryState(null);
    autoRetryStateRef.current = null;
    if (notify && hadPending) {
      showFloatingToast('已取消自动重试', 'info', 2000);
    }
  }, [showFloatingToast]);

  const triggerRetryNow = useCallback(() => {
    const currentState = autoRetryStateRef.current;
    if (!currentState || !lastSendArgsRef.current || !handleSendMessageRef.current) return;
    if (autoRetryTimerRef.current) {
      clearTimeout(autoRetryTimerRef.current);
      autoRetryTimerRef.current = null;
    }
    if (autoRetryCountdownTimerRef.current) {
      clearInterval(autoRetryCountdownTimerRef.current);
      autoRetryCountdownTimerRef.current = null;
    }
    const currentRound = currentState.round;
    setAutoRetryState(null);
    autoRetryStateRef.current = null;

    const args = lastSendArgsRef.current;
    void handleSendMessageRef.current(
      args.customPrompt,
      args.approvedStepsForRequest,
      args.confirmedFactsForRequest,
      args.overrideAttachments,
      {
        ...args.options,
        isRetry: true,
        retryRound: currentRound,
      }
    );
  }, []);

  const stopActiveStream = useCallback(
    async (reason: 'user' | 'switch' = 'user', targetConvId?: string) => {
      // 关键：切换视图或会话时绝不中断后台执行，确保生成与过程状态完整保活
      if (reason === 'switch') {
        return;
      }
      if (reason === 'user') {
        cancelAutoRetry(false);
      }
      const cid = targetConvId || activeConvIdRef.current;
      const meta = (cid && activeStreamsMapRef.current.get(cid)) || activeStreamMetaRef.current;
      if (!meta && !isStreamingRef.current) return;
      if (meta) {
        meta.reason = reason;
        meta.controller.abort();
      }
      if (cid) {
        activeStreamsMapRef.current.delete(cid);
        try {
          await apiFetch('/api/v1/chat/stop', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ conversation_id: cid }),
          });
        } catch {
          // 忽略停止接口的瞬时网络波动，前端已先中止读取连接
        }
      }
      if (!cid || cid === activeConvIdRef.current) {
        setIsStreaming(false);
        isStreamingRef.current = false;
      }
      if (reason === 'user') {
        showFloatingToast('已发起停止生成请求', 'warning', 2500);
      }
    },
    [showFloatingToast]
  );

  // 聊天流视口滚动容器与平滑置底控制器
  const messagesContainerRef = useRef<HTMLDivElement>(null);
  const messagesEndRef = useRef<HTMLDivElement>(null);
  const scrollRafRef = useRef<number | null>(null);
  const scrollForceRef = useRef<boolean>(false);
  const shouldForceScrollOnLoadRef = useRef<boolean>(false);
  const forceScrollUntilRef = useRef<number>(0);

  // 强制全量贴底：当切换聊天窗口或加载会话数据时，锁定时间窗口并多阶段触发置底，确保定位到最新最底部内容
  const forceScrollChatToBottom = useCallback(() => {
    forceScrollUntilRef.current = Date.now() + 650;
    shouldForceScrollOnLoadRef.current = true;
    scrollForceRef.current = true;

    const performScroll = () => {
      const container = messagesContainerRef.current;
      if (container) {
        container.scrollTop = container.scrollHeight;
      }
      messagesEndRef.current?.scrollIntoView({ behavior: 'auto' });
    };

    performScroll();
    requestAnimationFrame(performScroll);
    setTimeout(performScroll, 30);
    setTimeout(performScroll, 80);
    setTimeout(performScroll, 160);
    setTimeout(performScroll, 300);
    setTimeout(performScroll, 500);
  }, []);

  // 会话平滑切换：保活原会话内存与过程状态，恢复目标会话最新进度
  const switchConversation = useCallback(
    (targetId: string | null) => {
      // 1. 保活当前离开会话的内存状态
      const currentCid = activeConvIdRef.current;
      if (currentCid) {
        convMessagesCacheRef.current.set(currentCid, messages);
        convLoopCacheRef.current.set(currentCid, activeLoop);
      }

      // 2. 切换当前会话指针与主枢纽
      activeConvIdRef.current = targetId;
      setActiveConvId(targetId);
      setActiveNavHub('chat');
      lastStreamErrorNoticeRef.current = null;
      lastActiveLoopSigRef.current = 'null';

      // 3. 若为新建空会话
      if (!targetId) {
        setActiveLoop(null);
        setMessages([]);
        setIsStreaming(false);
        isStreamingRef.current = false;
        return;
      }

      // 4. 同步目标会话的流式运行态
      const isTargetStreaming = activeStreamsMapRef.current.has(targetId);
      setIsStreaming(isTargetStreaming);
      isStreamingRef.current = isTargetStreaming;

      // 5. 恢复目标会话的长程任务 HUD
      const cachedLoop = convLoopCacheRef.current.get(targetId) || null;
      setActiveLoop(cachedLoop);

      // 6. 优先从内存缓存中恢复目标会话的完整过程数据（包含生成中的步骤、思考与工具卡片）
      if (convMessagesCacheRef.current.has(targetId)) {
        setMessages(convMessagesCacheRef.current.get(targetId)!);
      }
      // 关键体验保障：切换聊天窗口后立即锁定置底，确保第一时间看到最新最下面的对话内容
      forceScrollChatToBottom();
    },
    [messages, activeLoop, forceScrollChatToBottom]
  );
  const [workMode, setWorkMode] = useState<WorkMode>('dev');
  const [isHudOpen, setIsHudOpen] = useState(false);
  const [isActionDrawerOpen, setIsActionDrawerOpen] = useState(false);
  const [pendingActionCount, setPendingActionCount] = useState(0);
  const [swarmMode, setSwarmMode] = useState(false);
  const [isSwarmDrawerOpen, setIsSwarmDrawerOpen] = useState(false);
  const [activeSwarmId, setActiveSwarmId] = useState<string | null>(null);
  const [activeSwarmInfo, setActiveSwarmInfo] = useState<SwarmInfo | null>(null);
  const [activeSwarmMembers, setActiveSwarmMembers] = useState<SwarmMember[]>([]);
  const [activeSwarmMessages, setActiveSwarmMessages] = useState<SwarmMessage[]>([]);
  const [knownAgents, setKnownAgents] = useState<AgentItem[]>([]);
  const [workspacePath, setWorkspacePath] = useState<string>('AgentHub Workspace');

  // 初始化加载专家列表（用于发送时解析 @专家名 -> target_agent_ids）
  useEffect(() => {
    let cancelled = false;
    apiFetch('/api/v1/agents')
      .then(async (res) => {
        if (!res.ok) return;
        const data = await res.json();
        if (!cancelled && Array.isArray(data?.agents)) {
          setKnownAgents(data.agents);
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, []);

  // 切换会话时同步关联的蜂群看板状态
  useEffect(() => {
    if (!activeConvId) {
      setActiveSwarmId(null);
      setActiveSwarmInfo(null);
      setActiveSwarmMembers([]);
      setActiveSwarmMessages([]);
      return;
    }
    let cancelled = false;
    apiFetch(`/api/v1/swarms/by-session/${encodeURIComponent(activeConvId)}`)
      .then(async (res) => {
        if (!res.ok) {
          if (!cancelled) {
            setActiveSwarmId(null);
            setActiveSwarmInfo(null);
            setActiveSwarmMembers([]);
            setActiveSwarmMessages([]);
          }
          return;
        }
        const data = await res.json();
        if (cancelled) return;
        if (data?.swarm && data.swarm.status === 'active') {
          setActiveSwarmId(data.swarm.id || null);
          setActiveSwarmInfo(data.swarm);
          setActiveSwarmMembers(Array.isArray(data.members) ? data.members : []);
          setActiveSwarmMessages(Array.isArray(data.messages) ? data.messages : []);
        } else {
          setActiveSwarmId(null);
          setActiveSwarmInfo(null);
          setActiveSwarmMembers([]);
          setActiveSwarmMessages([]);
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [activeConvId]);
  const { getVerifiedFile, invalidateVerification } = useVerifiedWorkspacePaths(
    activeWorkspaceId,
    messages,
    isStreaming
  );

  // 附件、上传限制提示与拖拽状态
  interface AttachmentItem {
    name: string;
    size: string;
    type: string; // 'image' | 'text' | 'file'
    category?: AttachmentCategory;
    dataUrl?: string;
    filePath?: string;
    relPath?: string;
    url?: string;
    mimeType?: string;
    textContent?: string;
  }
  const [attachments, setAttachments] = useState<AttachmentItem[]>([]);
  const [attachmentRejectionNotices, setAttachmentRejectionNotices] = useState<string[]>([]);
  const [showSupportedFormatsHelp, setShowSupportedFormatsHelp] = useState(false);
  const [isUploadingAttachment, setIsUploadingAttachment] = useState(false);
  const [isDraggingFiles, setIsDraggingFiles] = useState(false);
  const [attachmentLimits, setAttachmentLimits] = useState<AttachmentLimitsConfig>(DEFAULT_ATTACHMENT_LIMITS);
  const dragCounterRef = useRef(0);

  useEffect(() => {
    let active = true;
    apiFetch('/api/v1/settings/attachment-limits')
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (active && data?.config) {
          setAttachmentLimits({ ...DEFAULT_ATTACHMENT_LIMITS, ...data.config });
        }
      })
      .catch(() => {});

    const onUpdated = (ev: Event) => {
      const detail = (ev as CustomEvent<Partial<AttachmentLimitsConfig>>).detail;
      if (detail) {
        setAttachmentLimits((prev) => ({ ...prev, ...detail }));
      }
    };
    window.addEventListener('attachment-limits-updated', onUpdated);
    return () => {
      active = false;
      window.removeEventListener('attachment-limits-updated', onUpdated);
    };
  }, []);
  const [isListening, setIsListening] = useState(false);

  // 抽屉与模态框
  const [isSearchOpen, setIsSearchOpen] = useState(false);
  const [isAccountOpen, setIsAccountOpen] = useState(false);
  const [isSyncOpen, setIsSyncOpen] = useState(false);
  const [isMemoryHubOpen, setIsMemoryHubOpen] = useState(false);
  const [memoryHubInitialTab, setMemoryHubInitialTab] = useState<MemoryHubTab>('memories');
  const [isTokenStatsModalOpen, setIsTokenStatsModalOpen] = useState(false);
  const [isUpdateModalOpen, setIsUpdateModalOpen] = useState(false);
  const [updateState, setUpdateState] = useState<UpdateStatusData | null>(null);

  // 三层记忆与微内核 Agent 状态
  const [sceneMode, setSceneMode] = useState<SceneMode>('agent');
  const [incognito, setIncognito] = useState<boolean>(false);
  const [workingMemory, setWorkingMemory] = useState<Record<string, any>>({});

  // v1.1.2 执行策略与交互对齐状态
  const [executionStrategy, setExecutionStrategy] = useState<ExecutionStrategy>('direct');
  const [clarifyMode, setClarifyMode] = useState<boolean>(false);

  useEffect(() => {
    try {
      const savedStrategy = (localStorage.getItem('agenthub_exec_strategy') || localStorage.getItem('geminihub_exec_strategy')) as ExecutionStrategy;
      if (savedStrategy === 'direct' || savedStrategy === 'plan_first') {
        setExecutionStrategy(savedStrategy);
      }
      const savedClarify = localStorage.getItem('agenthub_clarify_mode') ?? localStorage.getItem('geminihub_clarify_mode');
      if (savedClarify !== null) {
        setClarifyMode(savedClarify === 'true');
      }
    } catch { }
  }, []);

  const handleSwitchExecStrategy = (strategy: ExecutionStrategy) => {
    setExecutionStrategy(strategy);
    try {
      localStorage.setItem('agenthub_exec_strategy', strategy);
    } catch { }
  };

  const handleToggleClarifyMode = () => {
    setClarifyMode((prev) => {
      const next = !prev;
      try {
        localStorage.setItem('agenthub_clarify_mode', String(next));
      } catch { }
      return next;
    });
  };

  // 留空填空模板一键填入并高亮选中第一个占位符 {{...}}
  const handleFillTemplateToInput = (templateText: string) => {
    setInputPrompt(templateText);
    setTimeout(() => {
      if (textareaRef.current) {
        textareaRef.current.focus();
        const match = /\{\{([^}]+)\}\}/.exec(templateText);
        if (match) {
          textareaRef.current.setSelectionRange(match.index, match.index + match[0].length);
        } else {
          textareaRef.current.setSelectionRange(templateText.length, templateText.length);
        }
      }
    }, 50);
  };

  // 复制用户历史消息纯文本到剪贴板
  const handleCopyUserMessage = async (msgKey: string, rawContent: string) => {
    const { cleanContent } = parseMessageAttachments(rawContent || '');
    const textToCopy = (cleanContent || rawContent || '').trim();
    if (!textToCopy) return;
    try {
      await navigator.clipboard.writeText(textToCopy);
      setCopiedUserMsgKey(msgKey);
      showFloatingToast('已复制消息内容', 'success', 1800);
      setTimeout(() => {
        setCopiedUserMsgKey((prev) => (prev === msgKey ? null : prev));
      }, 2000);
    } catch {
      showFloatingToast('复制失败，请手动选中文本复制', 'error', 2400);
    }
  };

  // 将用户历史消息填入底部输入框，方便修改后重新发送
  const handleEditUserMessage = (rawContent: string) => {
    const { cleanContent } = parseMessageAttachments(rawContent || '');
    const textToEdit = (cleanContent || rawContent || '').trim();
    if (!textToEdit) return;
    setInputPrompt(textToEdit);
    showFloatingToast('已填入输入框，可修改后重新发送', 'info', 2000);
    setTimeout(() => {
      if (textareaRef.current) {
        textareaRef.current.focus();
        textareaRef.current.setSelectionRange(textToEdit.length, textToEdit.length);
      }
    }, 50);
  };

  // 桌面客户端窗口隐藏/后台失焦时发送系统原生通知（点击通知可唤起窗口并跳转对应会话）
  const notifyDesktopIfBackground = useCallback(
    (title: string, body: string, conversationId?: string | null, eventType: string = 'info') => {
      const isPageBackground =
        typeof document !== 'undefined' && (document.hidden || !document.hasFocus());
      const cleanBody = body.replace(/\s+/g, ' ').trim().slice(0, 180) || '点击查看执行结果。';
      void apiFetch('/api/v1/desktop/notify', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          title,
          body: cleanBody,
          conversation_id: conversationId || undefined,
          event_type: eventType,
          only_when_hidden: !isPageBackground,
        }),
      }).catch(() => {});
    },
    []
  );

  // 将工具事件或台账中的 Windows/POSIX 路径统一归一化为工作区 POSIX 相对路径
  const normalizeToWorkspaceRelPath = useCallback(
    (rawPath: string, workspaceRootPath?: string): string => {
      let norm = String(rawPath || '').replace(/\\/g, '/').trim();
      const rootNorm = String(workspaceRootPath || '')
        .replace(/\\/g, '/')
        .replace(/\/+$/, '');
      if (rootNorm) {
        const normLow = norm.toLowerCase();
        const rootLow = rootNorm.toLowerCase();
        if (normLow.startsWith(`${rootLow}/`)) {
          norm = norm.slice(rootNorm.length + 1);
        } else if (normLow === rootLow) {
          norm = '';
        }
      }
      return norm.replace(/^\.\//, '').replace(/^\/+/, '');
    },
    []
  );

  // IDE 编辑器「发送选区给 Agent」：仅填充到输入框并聚焦，不自动发送
  const handleSendIdeSelectionToAgent = useCallback(
    (sel: IdeSelectionPayload) => {
      const snippet = `请结合以下工作区代码（\`${sel.relPath}\` 第 ${sel.startLine}-${sel.endLine} 行）协助处理：\n\`\`\`\n${sel.selectedText}\n\`\`\``;
      setInputPrompt((prev) => {
        const nextText = prev.trim() ? `${prev.trimEnd()}\n\n${snippet}\n` : `${snippet}\n`;
        setTimeout(() => {
          if (textareaRef.current) {
            textareaRef.current.focus();
            textareaRef.current.setSelectionRange(nextText.length, nextText.length);
          }
        }, 40);
        return nextText;
      });
      showFloatingToast(`已将 ${sel.relPath} 选区代码填入右侧输入框`, 'info', 2000);
    },
    [showFloatingToast]
  );

  // 用户在方案卡片中确认批准步骤清单并启动自主执行
  const handleApproveAndExecutePlan = async (
    steps: PlanStepItem[],
    feedbackText: string,
    confirmedFacts?: ConfirmedFactItem[],
    loopGoalHint?: string
  ) => {
    // 联动自动将当前会话/界面模式升舱为 'agent'
    if (sceneMode !== 'agent') {
      setSceneMode('agent');
      try {
        localStorage.setItem('agenthub_scene_mode', 'agent');
      } catch { }
    }
    await handleSendMessage(feedbackText, steps, confirmedFacts, undefined, {
      inquiryConfirmed: true,
      inquiryAction: 'execute_now',
      loopGoalOverride: loopGoalHint,
    });
  };

  // 已提交确认卡片持久化锁定键集合（按会话隔离保存在 localStorage）
  const [submittedInquiryKeys, setSubmittedInquiryKeys] = useState<Set<string>>(() => new Set());
  const activeConvIdRef = useRef<string | null>(activeConvId);
  activeConvIdRef.current = activeConvId;

  useEffect(() => {
    if (!activeConvId) {
      setSubmittedInquiryKeys(new Set());
      return;
    }
    try {
      const storageKey = `agenthub_submitted_inquiries_${activeConvId}`;
      const raw = localStorage.getItem(storageKey);
      if (raw) {
        const parsedKeys = JSON.parse(raw);
        if (Array.isArray(parsedKeys)) {
          setSubmittedInquiryKeys(new Set<string>(parsedKeys.map(String)));
          return;
        }
      }
    } catch { }
    setSubmittedInquiryKeys(new Set());
  }, [activeConvId]);

  const handleMarkInquirySubmitted = useCallback((inquiryKey: string) => {
    if (!inquiryKey) return;
    setSubmittedInquiryKeys((prev) => {
      if (prev.has(inquiryKey)) return prev;
      const next = new Set(prev);
      next.add(inquiryKey);
      const cid = activeConvIdRef.current;
      if (cid) {
        try {
          localStorage.setItem(
            `agenthub_submitted_inquiries_${cid}`,
            JSON.stringify(Array.from(next).slice(-100))
          );
        } catch { }
      }
      return next;
    });
  }, []);

  // 流式结束重载数据库消息时，保留最新一轮收到的 fact_refs 溯源状态
  const lastStreamFactRefsRef = useRef<{ convId: string; facts: MemoryFactItem[] } | null>(null);
  // 流式结束重载消息时保活最新一轮实时 token_stats 水表（兼顾无痕模式不闪灭）
  const lastStreamTokenStatsRef = useRef<{ convId: string; stats: TurnTokenMetrics } | null>(null);

  const [canvasState, setCanvasState] = useState<{
    isOpen: boolean;
    title: string;
    content: string;
    type: 'html' | 'mermaid' | 'code' | 'image';
  }>({ isOpen: false, title: '', content: '', type: 'code' });

  // 仅在右侧 Canvas 从关闭变为打开的瞬间自动折叠一次左侧边栏，保留用户后续手动展开自由
  useEffect(() => {
    if (canvasState.isOpen && !prevCanvasOpenRef.current) {
      setSidebarAutoCollapseSignal((n) => n + 1);
    }
    prevCanvasOpenRef.current = canvasState.isOpen;
  }, [canvasState.isOpen]);

  const showPcVoiceNotice = useCallback((msg: string) => {
    setPcVoiceNotice(msg);
    if (pcVoiceNoticeTimerRef.current) {
      clearTimeout(pcVoiceNoticeTimerRef.current);
    }
    pcVoiceNoticeTimerRef.current = setTimeout(() => {
      setPcVoiceNotice((prev) => (prev === msg ? null : prev));
    }, 3800);
  }, []);

  const clearPcVoiceTimer = useCallback(() => {
    if (pcVoiceTimerRef.current) {
      clearInterval(pcVoiceTimerRef.current);
      pcVoiceTimerRef.current = null;
    }
  }, []);

  const stopAndTranscribePcVoice = useCallback(async () => {
    const controller = pcVoiceRecorderRef.current;
    if (!controller) return;
    pcVoiceRecorderRef.current = null;
    clearPcVoiceTimer();
    setIsPcVoiceListening(false);
    setPcVoiceLevel(0);
    setIsPcVoiceTranscribing(true);

    try {
      const wavBlob = await controller.stop();
      if (!wavBlob || wavBlob.size <= 44) {
        showPcVoiceNotice('录音时长过短，请重试');
        return;
      }
      const fd = new FormData();
      fd.append('file', wavBlob, 'voice_input.wav');
      const res = await apiFetch('/api/v1/audio/transcriptions', {
        method: 'POST',
        body: fd,
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        showPcVoiceNotice(data?.detail || '语音转写服务暂不可用，请检查录音或配置 ASR');
        return;
      }
      const transcript = String(data?.text || '').trim();
      if (!transcript) {
        showPcVoiceNotice(data?.detail || '未识别到清晰人声，请靠近麦克风重试');
        return;
      }
      setInputPrompt((prev) => {
        const next = prev ? `${prev.trimEnd()} ${transcript}` : transcript;
        return next;
      });
      requestAnimationFrame(() => {
        textareaRef.current?.focus();
      });
    } catch (err: any) {
      showPcVoiceNotice(err?.message || '语音识别请求失败，请重试');
    } finally {
      setIsPcVoiceTranscribing(false);
      setPcVoiceDurationSec(0);
    }
  }, [clearPcVoiceTimer, showPcVoiceNotice]);

  const cancelPcVoiceRecording = useCallback(() => {
    const controller = pcVoiceRecorderRef.current;
    pcVoiceRecorderRef.current = null;
    clearPcVoiceTimer();
    if (controller) {
      controller.cancel();
    }
    setIsPcVoiceListening(false);
    setPcVoiceLevel(0);
    setPcVoiceDurationSec(0);
  }, [clearPcVoiceTimer]);

  const startPcVoiceRecording = useCallback(async () => {
    if (isPcVoiceListening || isPcVoiceTranscribing) return;
    setPcVoiceNotice(null);
    setPcVoiceDurationSec(0);
    setPcVoiceLevel(0);
    try {
      const controller = await startVoiceRecorder({
        maxDurationSec: 60,
        onLevel: (lv) => setPcVoiceLevel(lv),
        onMaxDurationReached: () => {
          void stopAndTranscribePcVoice();
        },
      });
      pcVoiceRecorderRef.current = controller;
      setIsPcVoiceListening(true);
      clearPcVoiceTimer();
      pcVoiceTimerRef.current = setInterval(() => {
        setPcVoiceDurationSec((sec) => sec + 1);
      }, 1000);
    } catch (err: any) {
      cancelPcVoiceRecording();
      const rawMsg = String(err?.message || err?.name || '');
      if (/NotAllowedError|Permission|denied/i.test(rawMsg)) {
        showPcVoiceNotice('麦克风权限被拒绝，请在系统或浏览器中允许麦克风访问');
      } else if (/NotFoundError|device/i.test(rawMsg)) {
        showPcVoiceNotice('未检测到可用的麦克风输入设备');
      } else {
        showPcVoiceNotice(rawMsg || '无法启动麦克风录音，请检查设备权限');
      }
    }
  }, [
    cancelPcVoiceRecording,
    clearPcVoiceTimer,
    isPcVoiceListening,
    isPcVoiceTranscribing,
    showPcVoiceNotice,
    stopAndTranscribePcVoice,
  ]);

  // 检测 PC 端安全上下文语音输入支持（基于 MediaRecorder / WebAudio WAV 采集，不再依赖谷歌 SpeechRecognition）
  useEffect(() => {
    if (typeof window === 'undefined') return;
    const isLocalOrigin = ['localhost', '127.0.0.1'].includes(window.location.hostname);
    const hasGetUserMedia = Boolean(navigator.mediaDevices?.getUserMedia);
    setCanUsePcVoice(Boolean((window.isSecureContext || isLocalOrigin) && hasGetUserMedia));
    return () => {
      if (pcVoiceRecorderRef.current) {
        pcVoiceRecorderRef.current.cancel();
        pcVoiceRecorderRef.current = null;
      }
      clearPcVoiceTimer();
      if (pcVoiceNoticeTimerRef.current) {
        clearTimeout(pcVoiceNoticeTimerRef.current);
      }
    };
  }, [clearPcVoiceTimer]);

  // 检测是否挂载/发布了知识库，新建对话时默认进入 Task 模式
  useEffect(() => {
    let active = true;
    Promise.all([
      apiFetch('/api/v1/kb/bases?published_only=true').then((r) => (r.ok ? r.json() : null)).catch(() => null),
      apiFetch('/api/v1/knowledge/mounts').then((r) => (r.ok ? r.json() : null)).catch(() => null),
    ]).then(([basesRes, mountsRes]) => {
      if (!active) return;
      const basesList = Array.isArray(basesRes?.data) ? basesRes.data : [];
      const mountsList = Array.isArray(mountsRes?.data) ? mountsRes.data : [];
      const mounted = basesList.length > 0 || mountsList.length > 0;
      setHasMountedKb(mounted);
      if (mounted && !activeConvIdRef.current) {
        setSceneMode('agent');
      }
    });
    return () => {
      active = false;
    };
  }, [activeWorkspaceId]);

  // 点击外部自动关闭左侧「+」弹出菜单
  useEffect(() => {
    if (!isPlusMenuOpen) return;
    const handleClickOutside = (ev: MouseEvent) => {
      if (plusMenuRef.current && !plusMenuRef.current.contains(ev.target as Node)) {
        setIsPlusMenuOpen(false);
      }
    };
    document.addEventListener('mousedown', handleClickOutside);
    return () => document.removeEventListener('mousedown', handleClickOutside);
  }, [isPlusMenuOpen]);

  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const pendingJumpTargetRef = useRef<{ convId: string; messageId?: number } | null>(null);
  const [highlightedMessageId, setHighlightedMessageId] = useState<number | null>(null);
  const highlightTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const scrollToBottom = useCallback((force = false) => {
    const isWithinForceWindow = Date.now() < forceScrollUntilRef.current;
    const shouldForceEffective = force || scrollForceRef.current || isWithinForceWindow;
    scrollForceRef.current = shouldForceEffective;
    if (scrollRafRef.current !== null) return;
    scrollRafRef.current = requestAnimationFrame(() => {
      const shouldForce = scrollForceRef.current;
      scrollForceRef.current = false;
      scrollRafRef.current = null;
      const container = messagesContainerRef.current;
      if (container) {
        const distanceFromBottom =
          container.scrollHeight - container.scrollTop - container.clientHeight;
        // 若在切换会话的置底锁定期内，或显式要求置底，则无条件滚动到底部
        if (!shouldForce && distanceFromBottom > 160) {
          return;
        }
        container.scrollTop = container.scrollHeight;
        return;
      }
      messagesEndRef.current?.scrollIntoView({ behavior: 'auto' });
    });
  }, []);

  // 监听容器内容高度变化：在会话切换锁定期内，无论异步渲染多少图表/代码块，始终动态贴底
  useEffect(() => {
    const container = messagesContainerRef.current;
    if (!container) return;
    const observer = new ResizeObserver(() => {
      if (Date.now() < forceScrollUntilRef.current) {
        container.scrollTop = container.scrollHeight;
      }
    });
    observer.observe(container);
    if (container.firstElementChild) {
      observer.observe(container.firstElementChild);
    }
    return () => observer.disconnect();
  }, [activeConvId]);

  useEffect(() => {
    const handleOpenConvFromDesktop = (event: Event) => {
      const detail = (event as CustomEvent<{ conversationId?: string }>).detail;
      const targetCid = detail?.conversationId;
      if (!targetCid) return;
      setActiveNavHub('chat');
      markConvUnread(targetCid, false);
      if (activeConvIdRef.current !== targetCid) {
        void switchConversation(targetCid);
      }
      requestAnimationFrame(() => scrollToBottom(true));
    };
    window.addEventListener('agenthub-open-conversation', handleOpenConvFromDesktop);
    return () => {
      window.removeEventListener('agenthub-open-conversation', handleOpenConvFromDesktop);
      if (highlightTimerRef.current) {
        clearTimeout(highlightTimerRef.current);
      }
      if (scrollRafRef.current !== null) {
        cancelAnimationFrame(scrollRafRef.current);
        scrollRafRef.current = null;
      }
    };
  }, [switchConversation, markConvUnread, scrollToBottom]);

  useEffect(() => {
    const pendingJump = pendingJumpTargetRef.current;
    if (pendingJump && (!pendingJump.convId || pendingJump.convId === activeConvIdRef.current)) {
      if (pendingJump.messageId) {
        const matchedMsg = messages.find(
          (m) =>
            m.id === pendingJump.messageId ||
            m.merged_tool_message_ids?.includes(pendingJump.messageId as number)
        );
        if (matchedMsg && matchedMsg.id) {
          pendingJumpTargetRef.current = null;
          const hostId = matchedMsg.id;
          const timer = setTimeout(() => {
            const el = document.getElementById(`chat-msg-${hostId}`);
            if (el) {
              el.scrollIntoView({ behavior: 'smooth', block: 'center' });
            }
            setHighlightedMessageId(hostId);
            if (highlightTimerRef.current) clearTimeout(highlightTimerRef.current);
            highlightTimerRef.current = setTimeout(() => setHighlightedMessageId(null), 2800);
          }, 60);
          return () => clearTimeout(timer);
        }
        // 已切换到目标会话并拿到消息列表但未找到该条记录（如已删除），释放标记后回退至底部
        if (messages.length > 0 && messages[0].conversation_id === pendingJump.convId) {
          pendingJumpTargetRef.current = null;
        } else {
          return;
        }
      } else {
        pendingJumpTargetRef.current = null;
      }
    }
    const isWithinForceWindow = Date.now() < forceScrollUntilRef.current;
    const shouldForce = shouldForceScrollOnLoadRef.current || isWithinForceWindow;
    shouldForceScrollOnLoadRef.current = false;
    scrollToBottom(shouldForce);
  }, [messages, scrollToBottom]);

  // 实时捕获当前会话中等待用户确认授权的工具调用（无论页面滚到哪里，始终支持底部直达授权）
  const pendingApprovalEvent = React.useMemo(() => {
    for (let i = messages.length - 1; i >= 0; i--) {
      const m = messages[i];
      if (m.role === 'model' && m.tool_events) {
        const found = m.tool_events.find((ev) => ev.status === 'require_approval');
        if (found) return found;
      }
    }
    return null;
  }, [messages]);

  // 防止文件拖出输入区域外时触发 WebView/浏览器直接导航打开本地文件
  useEffect(() => {
    const preventWindowFileNavigation = (e: DragEvent) => {
      if (e.dataTransfer?.types && Array.from(e.dataTransfer.types).includes('Files')) {
        e.preventDefault();
      }
    };
    window.addEventListener('dragover', preventWindowFileNavigation);
    window.addEventListener('drop', preventWindowFileNavigation);
    return () => {
      window.removeEventListener('dragover', preventWindowFileNavigation);
      window.removeEventListener('drop', preventWindowFileNavigation);
    };
  }, []);

  // 全局 F11 全屏切换快捷键支持
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'F11') {
        e.preventDefault();
        if (!document.fullscreenElement) {
          document.documentElement.requestFullscreen().catch(() => { });
        } else {
          document.exitFullscreen().catch(() => { });
        }
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, []);

  const fetchActiveLoop = useCallback(async () => {
    if (!activeWorkspaceId || !activeConvId) {
      if (lastActiveLoopSigRef.current !== 'null') {
        lastActiveLoopSigRef.current = 'null';
        setActiveLoop(null);
      }
      return;
    }
    if (activeLoopInFlightRef.current) return;
    activeLoopInFlightRef.current = true;
    const reqConvId = activeConvId;
    try {
      const res = await apiFetch(
        `/api/v1/loop/workspace/${activeWorkspaceId}/active?conversation_id=${encodeURIComponent(reqConvId)}`
      );
      // 防止异步拉取竞态：若请求途中用户已切换其他对话，立即丢弃过期数据
      if (activeConvIdRef.current !== reqConvId) return;
      if (res.ok) {
        const data: TaskLoopResponse | null = await res.json();
        if (data && data.conversation_id !== reqConvId) return;
        const sig = JSON.stringify(data);
        if (sig !== lastActiveLoopSigRef.current) {
          lastActiveLoopSigRef.current = sig;
          setActiveLoop(data);
        }
      } else if (lastActiveLoopSigRef.current !== 'null') {
        lastActiveLoopSigRef.current = 'null';
        setActiveLoop(null);
      }
    } catch (e) {
    } finally {
      activeLoopInFlightRef.current = false;
    }
  }, [activeWorkspaceId, activeConvId]);

  useEffect(() => {
    fetchActiveLoop();
    const timer = setInterval(() => {
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
      void fetchActiveLoop();
    }, 4000);
    const handleVisibility = () => {
      if (document.visibilityState === 'visible') {
        void fetchActiveLoop();
      }
    };
    document.addEventListener('visibilitychange', handleVisibility);
    return () => {
      clearInterval(timer);
      document.removeEventListener('visibilitychange', handleVisibility);
    };
  }, [fetchActiveLoop]);


  const fetchWorkspaces = async () => {
    try {
      const res = await apiFetch('/api/v1/workspaces');
      if (res.ok) {
        const data: Workspace[] = await res.json();
        setWorkspaces(data);
        if (data.length > 0 && !data.some((w) => w.id === activeWorkspaceId)) {
          setActiveWorkspaceId(data[0].id);
          setWorkspacePath(data[0].root_path);
        }
      }
    } catch (e) {
      console.warn('获取工作区失败:', e);
    }
  };

  /**
   * 为选中的专家自动创建或定位专属沙盒并进入交互会话（注入真实技能约束）
   */
  const handleLaunchAgentSandbox = async (agent: AgentItem, selectedSkills: SkillItem[] = []) => {
    const sandboxName = `[沙盒] ${agent.name}`;
    let targetWs = workspaces.find((w) => w.name === sandboxName || w.name === agent.name);

    let promptWithSkills = agent.context_prompt || agent.description || '';
    if (selectedSkills && selectedSkills.length > 0) {
      const skillSummary = selectedSkills
        .map((s) => `- ${s.name || s.id} (${s.command || `/${s.id}`}): ${s.description || 'SOP 执行规范'}`)
        .join('\n');
      promptWithSkills += `\n\n【本专家专属挂载技能清单】\n${skillSummary}\n请在收到匹配任务时，严格按照对应技能的专业标准与 SOP 执行流程输出。`;
    }

    if (!targetWs) {
      try {
        const res = await apiFetch('/api/v1/workspaces', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            name: sandboxName,
            type: 'virtual',
            context_prompt: promptWithSkills,
            model_preference: agent.base_model || currentModel,
            security_level: 'standard',
            agent_id: agent.id,
          }),
        });
        if (res.ok) {
          const created: Workspace = await res.json();
          targetWs = created;
          await fetchWorkspaces();
        }
      } catch (err) {
        console.error('动态创建专家沙盒失败:', err);
      }
    }

    if (targetWs) {
      setActiveWorkspaceId(targetWs.id);
      setWorkspacePath(targetWs.root_path);
      if (agent.base_model) {
        setCurrentModel(agent.base_model);
      }
    }

    setActiveNavHub('chat');
    switchConversation(null);
  };

  const fetchConversations = async () => {
    try {
      const res = await apiFetch('/api/v1/conversations?all_workspaces=true');
      if (res.ok) {
        const data = await res.json();
        setConversations(data);
      }
    } catch (e) {
      console.warn('获取会话失败:', e);
    }
  };

  const applyActiveModelsState = (data: ActiveModelsState) => {
    const nextModels = data.models || [];
    setAvailableModels(nextModels);
    setModelAccountInfo({
      accountName: data.account_name,
      authLabel: data.auth_label,
      isTested: data.is_tested,
    });
    if (nextModels.length > 0) {
      setCurrentModel((prev) => {
        const defaultModel = nextModels.find((m) => m.is_default);
        const stillValid = Boolean(prev) && nextModels.some((m) => m.id === prev);
        // 若尚未选定模型、原模型已不在可用列表中，或用户未手动指定且存在明确默认模型，自动切换至用户拥有的默认/首个模型
        if (!stillValid) {
          return defaultModel ? defaultModel.id : nextModels[0].id;
        }
        if (defaultModel && !hasUserSelectedModelRef.current) {
          return defaultModel.id;
        }
        return prev;
      });
    } else {
      hasUserSelectedModelRef.current = false;
      setCurrentModel('');
    }
  };

  const fetchActiveModels = async (forceRefresh: boolean = false) => {
    try {
      const url = forceRefresh ? '/api/v1/models/active?refresh=true' : '/api/v1/models/active';
      const res = await apiFetch(url);
      let loadedModels: ActiveModelsState['models'] = [];
      if (res.ok) {
        const data: ActiveModelsState = await res.json();
        loadedModels = Array.isArray(data.models) ? data.models : [];
        applyActiveModelsState(data);
      }
      try {
        const selRes = await apiFetch('/api/v1/models/active-selection');
        if (selRes.ok) {
          const selData = await selRes.json();
          const matchedModel =
            selData.model && loadedModels.length > 0
              ? loadedModels.find((m) => m.id === selData.model || m.name === selData.model)
              : null;
          if (matchedModel) {
            hasUserSelectedModelRef.current = true;
            setCurrentModel(matchedModel.id);
          } else if (loadedModels.length > 0) {
            const autoDefault = loadedModels.find((m) => m.is_default) || loadedModels[0];
            setCurrentModel(autoDefault.id);
          }
          if (selData.thinking_level) {
            setThinkingLevel(selData.thinking_level);
          }
        }
      } catch (e) {
        // 忽略非关键错误
      }
    } catch (e) {
      console.warn('获取当前账号可用模型失败:', e);
    }
  };

  const fetchStatusPill = async () => {
    if (statusPillInFlightRef.current) return;
    statusPillInFlightRef.current = true;
    try {
      const res = await apiFetch('/api/v1/accounts/status-pill');
      if (res.ok) {
        const data = await res.json();
        const sig = JSON.stringify(data);
        if (sig !== lastStatusPillSigRef.current) {
          lastStatusPillSigRef.current = sig;
          setStatusPill(data);
        }
      }
    } catch (e) {
      console.warn('获取算力状态失败:', e);
    } finally {
      statusPillInFlightRef.current = false;
    }
  };

  useEffect(() => {
    fetchAgentHubRoleSnapshot()
      .then((snap) => {
        if (snap.role === 'master' || (!isLoopbackHostname() && snap.role === 'hybrid')) {
          setActiveNavHub('market');
        }
      })
      .catch(() => {});

    fetchWorkspaces();
    fetchStatusPill();
    fetchActiveModels();
    prefetchExtensionSkills();

    // 监听全局工作区变动事件（如 IM 渠道扫码绑定成功、机器人创建与编辑），自动实时刷新侧边栏
    const handleWorkspacesUpdated = () => {
      fetchWorkspaces();
      fetchConversations();
    };
    window.addEventListener('agenthub:workspaces-updated', handleWorkspacesUpdated);

    const pillTimer = setInterval(() => {
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
      void fetchStatusPill();
    }, 3000);
    const handleVisibility = () => {
      if (document.visibilityState === 'visible') {
        void fetchStatusPill();
      }
    };
    document.addEventListener('visibilitychange', handleVisibility);
    return () => {
      clearInterval(pillTimer);
      document.removeEventListener('visibilitychange', handleVisibility);
      window.removeEventListener('agenthub:workspaces-updated', handleWorkspacesUpdated);
    };
  }, []);

  // 客户端挂载后自动静默检查 GitHub 新版本发布
  useEffect(() => {
    const timer = setTimeout(async () => {
      try {
        const res = await apiFetch('/api/v1/system/update/check');
        if (!res.ok) return;
        const data: UpdateStatusData = await res.json();
        setUpdateState(data);
        if (data?.has_update && data.latest_version) {
          const notifiedKey = 'agenthub_notified_update_ver';
          const lastNotified = sessionStorage.getItem(notifiedKey);
          if (lastNotified !== data.latest_version) {
            sessionStorage.setItem(notifiedKey, data.latest_version);
            showFloatingToast(
              `检测到新版本 v${data.latest_version}，可点击顶部“发现新版本”按钮查看升级日志并升级`,
              'success',
              6000
            );
          }
        }
      } catch {
        // 离线或无网络环境下静默跳过版本检查
      }
    }, 1800);
    return () => clearTimeout(timer);
  }, [showFloatingToast]);

  // 当弹窗关闭但后台仍在下载更新包时，持续轮询刷新外部顶部进度条
  useEffect(() => {
    if (updateState?.status !== 'downloading' || isUpdateModalOpen) {
      return;
    }
    const timer = setInterval(async () => {
      try {
        const res = await apiFetch('/api/v1/system/update/status');
        if (!res.ok) return;
        const data: UpdateStatusData = await res.json();
        setUpdateState(data);
        if (data.status === 'downloaded') {
          showFloatingToast(
            `新版本 v${data.latest_version} 已下载完毕，点击顶部“重启升级”即可加载新版本`,
            'success',
            6000
          );
        } else if (data.status === 'error' && data.error_message) {
          showFloatingToast(data.error_message, 'error', 5000);
        }
      } catch {
        // 忽略后台进度轮询的偶发网络波动
      }
    }, 450);
    return () => clearInterval(timer);
  }, [updateState?.status, isUpdateModalOpen, showFloatingToast]);

  const syncSkillCatalog = useCallback(
    async (wsId?: string, options?: { force?: boolean; refreshBackend?: boolean }) => {
      try {
        const [wsSkills, extSkills] = await Promise.all([
          fetchWorkspaceSkills(wsId, options).catch(() => []),
          fetchExtensionSkills(options).catch(() => []),
        ]);
        const mergedMap = new Map<
          string,
          { id: string; name: string; command: string; version: string }
        >();
        for (const sk of wsSkills) {
          const rawCmd = (sk.command || `/${sk.name}`).trim();
          const cmd = rawCmd.startsWith('/') ? rawCmd : `/${rawCmd}`;
          mergedMap.set(cmd.toLowerCase(), {
            id: sk.id || sk.name,
            name: sk.name,
            command: cmd,
            version: sk.version || '1.0.0',
          });
        }
        for (const ex of extSkills) {
          const rawCmd = (ex.command || `/${ex.id || ex.name}`).trim();
          const cmd = rawCmd.startsWith('/') ? rawCmd : `/${rawCmd}`;
          if (!mergedMap.has(cmd.toLowerCase())) {
            mergedMap.set(cmd.toLowerCase(), {
              id: ex.id || ex.name,
              name: ex.name,
              command: cmd,
              version: ex.version || '1.0.0',
            });
          }
        }
        setSkillCatalog(Array.from(mergedMap.values()));
      } catch {
        // 静默忽略技能目录预取波动
      }
    },
    []
  );

  useEffect(() => {
    prefetchWorkspaceSkills(activeWorkspaceId);
    void syncSkillCatalog(activeWorkspaceId);
  }, [activeWorkspaceId, syncSkillCatalog]);

  // 订阅技能热更新/回滚广播，实时同步输入框技能版本目录
  useEffect(() => {
    return subscribeSkillsUpdated(() => {
      void syncSkillCatalog(activeWorkspaceId);
    });
  }, [activeWorkspaceId, syncSkillCatalog]);

  // 自动适配常态输入框高度（展开态由半屏样式接管高度）
  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    if (isInputExpanded) {
      el.style.height = '';
      return;
    }
    el.style.height = 'auto';
    const nextHeight = Math.min(Math.max(el.scrollHeight, 44), 160);
    el.style.height = `${nextHeight}px`;
  }, [inputPrompt, isInputExpanded]);

  // 实时提取当前消息中串联调用的所有 Skill 协同链（去重且保留输入顺序）
  const mountedChainSkills = React.useMemo(() => {
    if (!inputPrompt || skillCatalog.length === 0) return [];
    const byCmd = new Map<string, (typeof skillCatalog)[number]>();
    const byId = new Map<string, (typeof skillCatalog)[number]>();
    for (const item of skillCatalog) {
      byCmd.set(item.command.toLowerCase(), item);
      byId.set(`/${item.id.toLowerCase()}`, item);
    }
    const regex =
      /(?:^|[\s([{"'（【])(\/[a-zA-Z0-9_\u4e00-\u9fa5][a-zA-Z0-9_.\-\u4e00-\u9fa5]*)/g;
    const result: Array<(typeof skillCatalog)[number]> = [];
    const seen = new Set<string>();
    let match: RegExpExecArray | null;
    while ((match = regex.exec(inputPrompt)) !== null) {
      const token = match[1];
      const key = token.toLowerCase();
      const found = byCmd.get(key) || byId.get(key);
      if (found && !seen.has(found.command.toLowerCase())) {
        seen.add(found.command.toLowerCase());
        result.push(found);
      }
    }
    return result;
  }, [inputPrompt, skillCatalog]);

  const handleInsertCommandAtCursor = useCallback(
    (insertText: string, replaceRange?: { start: number; end: number }) => {
      const textarea = textareaRef.current;
      const fallbackPos = textarea?.selectionStart ?? inputCursorPos ?? inputPrompt.length;
      let start = replaceRange ? replaceRange.start : fallbackPos;
      let end = replaceRange ? replaceRange.end : fallbackPos;

      // 若未指定替换范围且光标紧邻孤立 '/'（例如通过底部「/ 技能」弹窗插入），替换该 '/' 避免重复
      if (!replaceRange && start > 0 && inputPrompt[start - 1] === '/' && (start === 1 || /\s/.test(inputPrompt[start - 2]))) {
        start -= 1;
      }

      const needLeadingSpace =
        start > 0 && !/\s|[([{"'（【]/.test(inputPrompt[start - 1]) && !insertText.startsWith(' ');
      const payloadText = `${needLeadingSpace ? ' ' : ''}${insertText}`;
      const nextValue = `${inputPrompt.slice(0, start)}${payloadText}${inputPrompt.slice(end)}`;
      const nextCursor = start + payloadText.length;

      setInputPrompt(nextValue);
      setInputCursorPos(nextCursor);
      requestAnimationFrame(() => {
        if (textareaRef.current) {
          textareaRef.current.focus();
          textareaRef.current.setSelectionRange(nextCursor, nextCursor);
        }
      });
    },
    [inputPrompt, inputCursorPos]
  );

  const handleRemoveSkillToken = useCallback((cmd: string) => {
    const escaped = cmd.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const removeRe = new RegExp(`(^|[\\s([{"'（【])${escaped}(?=\\s|$|[)\\]}"'）】])`, 'gi');
    setInputPrompt((prev) =>
      prev
        .replace(removeRe, (_m, prefix: string) => prefix)
        .replace(/[ \t]{2,}/g, ' ')
        .replace(/^\s+/, '')
    );
    requestAnimationFrame(() => textareaRef.current?.focus());
  }, []);

  // 顶部输入栏归拢：模式与策略下拉 / 独立思考深度下拉
  const [isStrategyMenuOpen, setIsStrategyMenuOpen] = useState(false);
  const [isThinkingDropdownOpen, setIsThinkingDropdownOpen] = useState(false);
  const strategyDropdownRef = useRef<HTMLDivElement>(null);
  const thinkingDropdownRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const handleOutsideDropdown = (e: MouseEvent) => {
      if (strategyDropdownRef.current && !strategyDropdownRef.current.contains(e.target as Node)) {
        setIsStrategyMenuOpen(false);
      }
      if (thinkingDropdownRef.current && !thinkingDropdownRef.current.contains(e.target as Node)) {
        setIsThinkingDropdownOpen(false);
      }
    };
    document.addEventListener('mousedown', handleOutsideDropdown);
    return () => document.removeEventListener('mousedown', handleOutsideDropdown);
  }, []);

  // 从任意消息或轮次创建多版本分支会话
  const handleBranchConversation = useCallback(
    async (upToMessageId?: number, upToTurnId?: number) => {
      if (!activeConvId) return;
      try {
        const res = await apiFetch(`/api/v1/conversations/${activeConvId}/branch`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            up_to_message_id: upToMessageId ?? null,
            up_to_turn_id: upToTurnId ?? null,
          }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data?.id) {
          showFloatingToast(data?.detail || '创建分支会话失败', 'error', 3600);
          return;
        }
        await fetchConversations();
        switchConversation(data.id);
        showFloatingToast(`已创建分支会话：${data.title}`, 'success', 3800);
      } catch (err: any) {
        showFloatingToast(err?.message || '创建分支会话异常', 'error', 3600);
      }
    },
    [activeConvId, showFloatingToast, switchConversation]
  );

  useEffect(() => {
    fetchConversations();
    const curr = workspaces.find((w) => w.id === activeWorkspaceId);
    if (curr) {
      setWorkspacePath(curr.root_path);
    }
  }, [activeWorkspaceId, workspaces]);

  useEffect(() => {
    if (statusPill?.active_account_name) {
      const isCli = statusPill.auth_type === 'gemini_cli';
      fetchActiveModels(isCli);
    }
  }, [statusPill?.active_account_name, statusPill?.auth_type]);

  const fetchMessagesAndState = useCallback(async (targetConvId?: string) => {
    const cid = targetConvId || activeConvId;
    if (!cid) return;

    try {
      const [msgRes, detailRes] = await Promise.all([
        apiFetch(`/api/v1/conversations/${cid}/messages`),
        apiFetch(`/api/v1/conversations/${cid}`),
      ]);

      if (detailRes.ok) {
        const detail = await detailRes.json();
        if (detail.scene_mode) setSceneMode(detail.scene_mode as SceneMode);
        setIncognito(Boolean(detail.incognito));
        setWorkingMemory(detail.working_memory || {});
      }

      if (msgRes.ok) {
        const rawList: Message[] = await msgRes.json();
        // 将历史 role==='tool' 的输出归并到上一条 model 消息的 tool_events 折叠卡片中
        const merged: Message[] = [];
        for (const m of rawList) {
          if (m.role === 'tool') {
            const prevModel = [...merged].reverse().find((x) => x.role === 'model');
            const toolItem: ToolExecutionCardItem = {
              call_id: m.tool_call_id || `hist_${m.id}`,
              name: 'tool',
              command: m.compressed_content || '历史工具执行输出',
              status: 'completed',
              output: m.content,
              compressed: m.compressed_content || undefined,
            };
            if (prevModel) {
              prevModel.tool_events = [...(prevModel.tool_events || []), toolItem];
              if (typeof m.id === 'number') {
                prevModel.merged_tool_message_ids = [
                  ...(prevModel.merged_tool_message_ids || []),
                  m.id,
                ];
              }
            }
          } else if (m.role === 'user') {
            merged.push(m);
          } else {
            // 统一清洗历史残存的 DSML / XML 工具协议、孤立围栏及正文内嵌 <think> 片段
            const sanitized = sanitizeAssistantContent(m.content || '', { isStreaming: false });
            let strippedContent = sanitized.cleanContent;
            const extractedThinking = sanitized.thinkingParts.join('\n\n').trim();
            const resolvedThinking = m.thinking || extractedThinking || undefined;

            const hasToolCallMeta = Boolean(m.tool_calls_json && m.tool_calls_json !== '[]');

            if (!strippedContent && sanitized.hadToolMarkup && !hasToolCallMeta) {
              strippedContent =
                sanitized.strippedToolNames.length > 0
                  ? `（已折叠内部工具调用：${sanitized.strippedToolNames.join('、')}）`
                  : '（已折叠内部工具调用片段）';
            }

            const cleanContent =
              strippedContent.toLowerCase().includes('interactive_inquiry') ||
              strippedContent.includes('"inquiry_id"')
                ? normalizeInteractiveInquiryMarkdown(strippedContent)
                : strippedContent;
            merged.push({
              ...m,
              content: cleanContent,
              thinking: resolvedThinking,
              is_process_step: Boolean(hasToolCallMeta || sanitized.hadToolMarkup),
            });
          }
        }
        const normalizedMerged = splitTrailingProcessDeliverables(merged, hasInteractiveInquiryBlock);
        // 保活当前会话最新一轮已激活的确定性事实视图引用，防止流结束重载消息时微提示闪灭
        const preservedFacts = lastStreamFactRefsRef.current;
        if (preservedFacts && preservedFacts.convId === cid && preservedFacts.facts.length > 0) {
          for (let i = normalizedMerged.length - 1; i >= 0; i--) {
            if (normalizedMerged[i].role === 'model') {
              normalizedMerged[i].fact_refs = preservedFacts.facts;
              break;
            }
          }
        }
        // 保活当前会话最新一轮实时 Token 水表（在无痕模式未落库时防重载闪灭）
        const preservedStats = lastStreamTokenStatsRef.current;
        if (preservedStats && preservedStats.convId === cid && preservedStats.stats) {
          for (let i = normalizedMerged.length - 1; i >= 0; i--) {
            if (normalizedMerged[i].role === 'model') {
              if (!normalizedMerged[i].token_stats) {
                normalizedMerged[i].token_stats = preservedStats.stats;
              }
              break;
            }
          }
        }
        // 若流式请求在写库前中断（HTTP 异常/超时/手动停止），保活故障或停止提示不被空记录刷没
        const pendingErrNotice = lastStreamErrorNoticeRef.current;
        if (
          pendingErrNotice &&
          pendingErrNotice.convId === cid &&
          (normalizedMerged.length === 0 || normalizedMerged[normalizedMerged.length - 1].role === 'user')
        ) {
          normalizedMerged.push({
            id: Date.now(),
            conversation_id: cid,
            role: 'model',
            content: pendingErrNotice.message,
          });
        }
        convMessagesCacheRef.current.set(cid, normalizedMerged);
        setMessages(normalizedMerged);
        forceScrollChatToBottom();
      }
    } catch (e) {
      console.warn('获取消息失败:', e);
    }
  }, [activeConvId, forceScrollChatToBottom]);

  useEffect(() => {
    if (!activeConvId) {
      setMessages([]);
      setWorkingMemory({});
      return;
    }

    // 关键防冲刷保护：若目标会话正在流式接收中，绝不能拉取未写完的后端空记录覆盖当前正在渲染的内容！
    if (activeConvId && activeStreamsMapRef.current.has(activeConvId)) {
      forceScrollChatToBottom();
      return;
    }

    forceScrollChatToBottom();
    fetchMessagesAndState();
  }, [activeConvId, fetchMessagesAndState, forceScrollChatToBottom]);

  const handleSelectSearchResult = useCallback(
    async (result: SearchResult) => {
      setActiveNavHub('chat');
      if (result.workspace_id && result.workspace_id !== activeWorkspaceId) {
        setActiveWorkspaceId(result.workspace_id);
      }

      pendingJumpTargetRef.current = {
        convId: result.conversation_id,
        messageId: result.message_id,
      };

      if (result.conversation_id === activeConvId) {
        if (!isStreamingRef.current) {
          await fetchMessagesAndState(result.conversation_id);
        } else if (result.message_id) {
          const matchedMsg = messages.find(
            (m) =>
              m.id === result.message_id ||
              m.merged_tool_message_ids?.includes(result.message_id)
          );
          if (matchedMsg?.id) {
            pendingJumpTargetRef.current = null;
            document.getElementById(`chat-msg-${matchedMsg.id}`)?.scrollIntoView({
              behavior: 'smooth',
              block: 'center',
            });
            setHighlightedMessageId(matchedMsg.id);
            if (highlightTimerRef.current) clearTimeout(highlightTimerRef.current);
            highlightTimerRef.current = setTimeout(() => setHighlightedMessageId(null), 2800);
          }
        }
      } else {
        switchConversation(result.conversation_id);
      }
    },
    [activeWorkspaceId, activeConvId, fetchMessagesAndState, messages, switchConversation]
  );

  const handleSwitchSceneMode = async (nextMode: SceneMode) => {
    setSceneMode(nextMode);
    if (activeConvId) {
      try {
        await apiFetch(`/api/v1/conversations/${activeConvId}/agent-state`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ scene_mode: nextMode }),
        });
      } catch (e) { }
    }
  };

  const handleToggleIncognito = async () => {
    const nextVal = !incognito;
    setIncognito(nextVal);
    if (activeConvId) {
      try {
        await apiFetch(`/api/v1/conversations/${activeConvId}/agent-state`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ incognito: nextVal }),
        });
      } catch (e) { }
    }
  };

  const handleClearScratchpad = async () => {
    setWorkingMemory({});
    if (activeConvId) {
      try {
        await apiFetch(`/api/v1/conversations/${activeConvId}/agent-state`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ clear_working_memory: true }),
        });
      } catch (e) { }
    }
  };

  const handleApproveToolCall = async (callId: string, approved: boolean) => {
    // 乐观更新本地状态为 running 或 rejected
    setMessages((prev) => {
      const updated = [...prev];
      for (const msg of updated) {
        if (msg.tool_events) {
          msg.tool_events = msg.tool_events.map((ev) =>
            ev.call_id === callId
              ? { ...ev, status: approved ? 'running' : 'rejected' }
              : ev
          );
        }
      }
      return updated;
    });

    try {
      await apiFetch('/api/v1/chat/tool-approval', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ call_id: callId, approved }),
      });
    } catch (e) {
      console.error('发送命令审批结果失败:', e);
    }
  };

  const handleInspectPortQuick = async (port: number) => {
    try {
      const res = await apiFetch('/api/v1/system/port/inspect', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ port }),
      });
      if (res.ok) {
        const json = await res.json();
        setIsActionDrawerOpen(true);
        if (json.occupied) {
          setPendingActionCount((prev) => prev + 1);
        }
      }
    } catch (e) { }
  };

  const handleProposeProcessKill = async (proc: { pid: number; name: string; memory_mb: number }) => {
    try {
      const res = await apiFetch('/api/v1/system/governance/propose', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          scenario: workMode,
          targets: [proc],
          reason: `用户在硬件仪表盘中勾选终止进程 [${proc.name}] (PID: ${proc.pid})`,
        }),
      });
      if (res.ok) {
        setIsActionDrawerOpen(true);
        setPendingActionCount((prev) => prev + 1);
      }
    } catch (e) { }
  };

  const handleSendMessage = async (
    customPrompt?: string,
    approvedStepsForRequest?: PlanStepItem[],
    confirmedFactsForRequest?: ConfirmedFactItem[],
    overrideAttachments?: ParsedUserAttachment[],
    options?: {
      inquiryConfirmed?: boolean;
      inquiryAction?: InquirySubmitAction;
      loopGoalOverride?: string;
      isRetry?: boolean;
      retryRound?: number;
      overrideSceneMode?: SceneMode;
      forceLive?: boolean;
    }
  ) => {
    handleSendMessageRef.current = handleSendMessage;
    const isRetry = Boolean(options?.isRetry);
    const currentRetryRound = options?.retryRound || 1;
    const currentSendArgs = {
      customPrompt,
      approvedStepsForRequest,
      confirmedFactsForRequest,
      overrideAttachments,
      options,
    };
    lastSendArgsRef.current = currentSendArgs;

    if (!isRetry) {
      if (autoRetryTimerRef.current) {
        clearTimeout(autoRetryTimerRef.current);
        autoRetryTimerRef.current = null;
      }
      if (autoRetryCountdownTimerRef.current) {
        clearInterval(autoRetryCountdownTimerRef.current);
        autoRetryCountdownTimerRef.current = null;
      }
      setAutoRetryState(null);
      autoRetryStateRef.current = null;
    }

    const usingOverrideAttachments = Array.isArray(overrideAttachments);
    const currentAttachments: AttachmentItem[] = usingOverrideAttachments
      ? overrideAttachments.map((att) => ({
        name: att.name,
        size: att.size_str || '',
        type: att.category === 'image' || Boolean(att.mime_type?.startsWith('image/'))
          ? 'image'
          : att.category === 'text'
            ? 'text'
            : 'file',
        category: att.category as AttachmentCategory | undefined,
        filePath: att.file_path,
        relPath: att.rel_path,
        url: att.url,
        mimeType: att.mime_type,
      }))
      : [...attachments];
    const rawPrompt = (customPrompt || inputPrompt).trim()
      || (currentAttachments.length > 0 && !customPrompt ? '请结合附带的文件或图片内容进行分析解答。' : '');
    if (!rawPrompt || isStreaming) return;

    // 静默拦截本地监控看板指令 /stats 与 /tokens，不消耗模型配额直接呼出弹窗
    const lowerSlashCmd = rawPrompt.toLowerCase();
    if (
      lowerSlashCmd === '/stats' ||
      lowerSlashCmd === '/tokens' ||
      lowerSlashCmd.startsWith('/stats ') ||
      lowerSlashCmd.startsWith('/tokens ')
    ) {
      if (!customPrompt) {
        setInputPrompt('');
        setIsInputExpanded(false);
        setInputCursorPos(0);
      }
      setIsTokenStatsModalOpen(true);
      return;
    }

    // 识别 /swarm 指令：纯 /swarm 切换蜂群开关；/swarm <任务> 自动开启蜂群模式并继续发送
    let effectiveSwarmMode = swarmMode;
    let promptToSend = rawPrompt;
    if (lowerSlashCmd === '/swarm') {
      if (!customPrompt) {
        setInputPrompt('');
        setIsInputExpanded(false);
        setInputCursorPos(0);
      }
      setSwarmMode((prev) => !prev);
      return;
    } else if (lowerSlashCmd.startsWith('/swarm ')) {
      effectiveSwarmMode = true;
      if (!swarmMode) setSwarmMode(true);
      promptToSend = rawPrompt.slice(7).trim();
      if (!promptToSend) {
        if (!customPrompt) {
          setInputPrompt('');
          setIsInputExpanded(false);
          setInputCursorPos(0);
        }
        return;
      }
    }

    // 解析 @专家名 映射到 target_agent_ids
    const targetAgentIds: string[] = [];
    if (knownAgents.length > 0 && promptToSend.includes('@')) {
      for (const ag of knownAgents) {
        const byName = ag.name ? `@${ag.name}` : '';
        const byId = ag.id ? `@${ag.id}` : '';
        if ((byName && promptToSend.includes(byName)) || (byId && promptToSend.includes(byId))) {
          if (!targetAgentIds.includes(ag.id)) {
            targetAgentIds.push(ag.id);
          }
        }
      }
    }

    // 若当前工作区为某个专家的专属沙盒（如 [沙盒] 公司财务），自动映射为该专家
    if (targetAgentIds.length === 0 && knownAgents.length > 0) {
      const currentWs = workspaces.find((w) => w.id === activeWorkspaceId);
      if (currentWs) {
        const wsCleanName = (currentWs.name || '').replace('[沙盒]', '').trim();
        const matchedSandboxAgent = knownAgents.find(
          (ag) => ag.name === wsCleanName || currentWs.name === `[沙盒] ${ag.name}`
        );
        if (matchedSandboxAgent) {
          targetAgentIds.push(matchedSandboxAgent.id);
        }
      }
    }

    let effectiveConvId = activeConvId;
    if (!customPrompt) {
      setInputPrompt('');
      setIsInputExpanded(false);
      setInputCursorPos(0);
    }
    setAttachmentRejectionNotices([]);
    // 新一轮提问开始前重置本轮临时 fact_refs 缓存
    if (lastStreamFactRefsRef.current && lastStreamFactRefsRef.current.convId !== activeConvId) {
      lastStreamFactRefsRef.current = null;
    }

    if (!usingOverrideAttachments) {
      setAttachments([]);
    }

    // 与后端持久化保持绝对同构，确保发出瞬间与刷新历史后气泡均可展示图片与文档徽标
    const userDisplayContent = buildMessageWithAttachmentsAnchor(
      rawPrompt,
      currentAttachments.map((att) => ({
        name: att.name,
        file_path: att.filePath,
        rel_path: att.relPath,
        url: att.url || att.dataUrl,
        mime_type: att.mimeType,
        size_str: att.size,
        category: att.category || (att.type === 'image' ? 'image' : 'file'),
      }))
    );

    if (promptToSend.startsWith('/free-port')) {
      const parts = promptToSend.split(/\s+/);
      const portNum = parseInt(parts[1], 10);
      if (!isNaN(portNum)) {
        await handleInspectPortQuick(portNum);
      }
    } else if (promptToSend.startsWith('/optimize-design') || promptToSend.startsWith('/optimize-dev')) {
      const isDesign = promptToSend.startsWith('/optimize-design');
      const scenarioType = isDesign ? 'design' : 'dev';
      try {
        const snapRes = await apiFetch('/api/v1/system/snapshot');
        if (snapRes.ok) {
          const snapJson = await snapRes.json();
          const topList = (snapJson.top_processes || []).filter((p: any) =>
            isDesign
              ? p.category === 'design' || p.category === 'general'
              : p.category === 'dev' || p.category === 'general'
          );
          if (topList.length > 0) {
            await apiFetch('/api/v1/system/governance/propose', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({
                scenario: scenarioType,
                targets: topList.slice(0, 3),
                reason: `${isDesign ? '显存与设计专项' : '开发环境专项'}体检：识别到 ${topList.length} 个后台高占用进程`,
              }),
            });
          }
          setIsActionDrawerOpen(true);
          setPendingActionCount((prev) => prev + 1);

          const userSuffix = promptToSend.replace(/^\/optimize-(design|dev)\s*/, '');
          promptToSend = `【${isDesign ? '设计创意显存护航' : '代码开发环境优化'}体检请求】\n用户需求：${userSuffix || '请全面分析当前系统硬件指标并给出调优建议'}\n\n<system_telemetry_snapshot>\n${JSON.stringify(snapJson, null, 2)}\n</system_telemetry_snapshot>`;
        }
      } catch (e) { }
    }

    if (promptToSend.includes('@hardware') && !promptToSend.includes('<system_telemetry_snapshot>')) {
      try {
        const snapRes = await apiFetch('/api/v1/system/snapshot');
        if (snapRes.ok) {
          const snapJson = await snapRes.json();
          promptToSend += `\n\n<system_telemetry_snapshot>\n${JSON.stringify(snapJson, null, 2)}\n</system_telemetry_snapshot>`;
        }
      } catch (e) { }
    }

    setIsStreaming(true);
    isStreamingRef.current = true;
    const controller = new AbortController();
    const streamMeta: ActiveStreamMeta = {
      controller,
      convId: activeConvId,
      reason: 'none',
    };
    const getAbortReason = (): StreamAbortReason => streamMeta.reason;
    activeStreamMetaRef.current = streamMeta;
    if (activeConvId) {
      activeStreamsMapRef.current.set(activeConvId, streamMeta);
      markConvRunning(activeConvId, true);
    }
    lastStreamErrorNoticeRef.current = null;

    let boundConvId = activeConvId;
    const initialBaseMsgs = (boundConvId && convMessagesCacheRef.current.get(boundConvId)) || messages;

    const tempUserMsg: Message = {
      id: Date.now(),
      conversation_id: activeConvId || '',
      role: 'user',
      content: userDisplayContent,
    };

    const tempAssistantMsg: Message = {
      id: Date.now() + 1,
      conversation_id: activeConvId || '',
      role: 'model',
      content: '',
      thinking: generateScenarioThinking(rawPrompt),
      is_placeholder_thinking: true,
      executed_by_account: statusPill?.active_account_name,
    };

    let currentConvMessages: Message[];
    if (isRetry && initialBaseMsgs.length > 0) {
      const updated = [...initialBaseMsgs];
      const last = updated[updated.length - 1];
      if (last && last.role === 'model') {
        updated[updated.length - 1] = {
          ...last,
          content: '',
          thinking: generateScenarioThinking(rawPrompt),
          is_placeholder_thinking: true,
          executed_by_account: statusPill?.active_account_name,
          tool_events: undefined,
        };
        currentConvMessages = updated;
      } else {
        currentConvMessages = [...initialBaseMsgs, tempAssistantMsg];
      }
    } else {
      currentConvMessages = [...initialBaseMsgs, tempUserMsg, tempAssistantMsg];
    }
    if (boundConvId) {
      convMessagesCacheRef.current.set(boundConvId, currentConvMessages);
    }
    setMessages(currentConvMessages);
    scrollToBottom(true);

    const updateStreamMessages = (updater: (prev: Message[]) => Message[]) => {
      currentConvMessages = updater(currentConvMessages);
      const targetCid = boundConvId || effectiveConvId || activeConvId;
      if (targetCid) {
        convMessagesCacheRef.current.set(targetCid, currentConvMessages);
      }
      if (activeConvIdRef.current === targetCid || (!activeConvIdRef.current && !targetCid)) {
        setMessages(currentConvMessages);
      }
    };

    const isExecuteUnlock = Boolean(
      (approvedStepsForRequest && approvedStepsForRequest.length > 0) ||
      (options?.inquiryConfirmed && options?.inquiryAction === 'execute_now')
    );
    const effectiveSceneMode =
      options?.overrideSceneMode ??
      ((isIdeMode || isExecuteUnlock) && sceneMode === 'chat' ? 'agent' : sceneMode);
    if (effectiveSceneMode === 'agent' && sceneMode !== 'agent') {
      setSceneMode('agent');
      try {
        localStorage.setItem('agenthub_scene_mode', 'agent');
      } catch { }
    }

    const hasPriorUnlockInView = messages.some(
      (m) =>
        (m.role === 'model' && Array.isArray(m.tool_events) && m.tool_events.length > 0) ||
        (m.role === 'user' &&
          (m.content.includes('实施方案已通过用户审批') ||
            m.content.includes('全部确认完毕')))
    );
    const shouldStartLoopHud =
      effectiveSceneMode === 'agent' &&
      options?.inquiryAction !== 'clarify_only' &&
      (executionStrategy !== 'plan_first' ||
        Boolean(approvedStepsForRequest && approvedStepsForRequest.length > 0) ||
        Boolean(options?.inquiryConfirmed && options?.inquiryAction === 'execute_now') ||
        hasPriorUnlockInView);

    const canResumePendingInquiryLoop = Boolean(
      activeLoop &&
        activeLoop.loop_status === 'waiting_approval' &&
        !activeLoop.pending_approval_call &&
        (!activeConvId || activeLoop.conversation_id === activeConvId)
    );

    if (shouldStartLoopHud && !canResumePendingInquiryLoop) {
      const cleanFallbackGoal = rawPrompt.split('\n')[0].slice(0, 120);
      const loopGoalPrompt =
        (options?.loopGoalOverride || '').trim() ||
        (cleanFallbackGoal.startsWith('已确认') || cleanFallbackGoal.startsWith('✅')
          ? '按确认决策执行任务'
          : cleanFallbackGoal);
      try {
        const r = await apiFetch('/api/v1/loop/start', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            workspace_id: activeWorkspaceId,
            conversation_id: activeConvId || 'default',
            goal_prompt: loopGoalPrompt,
          }),
        });
        if (r.ok) {
          const loopData = await r.json();
          setActiveLoop(loopData);
        }
      } catch {
        // 忽略启动阶段网络波动，由 chat/stream 兜底初始化
      }
    }

    let connectTimerId: ReturnType<typeof setTimeout> | null = null;
    let idleTimerId: ReturnType<typeof setTimeout> | null = null;
    let hasReceivedFirstChunk = false;
    let hasReceivedTerminalEvent = false;

    const clearWatchdogs = () => {
      if (connectTimerId) {
        clearTimeout(connectTimerId);
        connectTimerId = null;
      }
      if (idleTimerId) {
        clearTimeout(idleTimerId);
        idleTimerId = null;
      }
    };

    const resetIdleWatchdog = () => {
      if (idleTimerId) clearTimeout(idleTimerId);
      idleTimerId = setTimeout(() => {
        if (getAbortReason() === 'none') {
          streamMeta.reason = 'idle_timeout';
          controller.abort();
        }
      }, 90000);
    };

    let receivedUsefulChunk = false;

    const tryScheduleRetry = (errTxt: string): boolean => {
      if (getAbortReason() === 'user' || receivedUsefulChunk) {
        return false;
      }
      if (currentRetryRound > MAX_AUTO_RETRY_ROUNDS) {
        cancelAutoRetry(false);
        showFloatingToast(`已连续自动重试 ${MAX_AUTO_RETRY_ROUNDS} 轮均未连通，模型服务当前异常，请稍后重试或切换模型`, 'error', 5200);
        return false;
      }

      if (autoRetryTimerRef.current) clearTimeout(autoRetryTimerRef.current);
      if (autoRetryCountdownTimerRef.current) clearInterval(autoRetryCountdownTimerRef.current);

      const waitSeconds = getRetryDelaySeconds(currentRetryRound);
      let remaining = waitSeconds;

      const targetCid = effectiveConvId || activeConvId || '';
      const nextState: AutoRetryState = {
        isWaiting: true,
        round: currentRetryRound,
        maxRounds: MAX_AUTO_RETRY_ROUNDS,
        countdown: remaining,
        totalWaitSeconds: waitSeconds,
        convId: targetCid,
        errorMessage: errTxt,
      };

      autoRetryStateRef.current = nextState;
      setAutoRetryState(nextState);

      const initialNotice = formatRetryCountdownNotice(currentRetryRound, remaining, MAX_AUTO_RETRY_ROUNDS);
      updateStreamMessages((prev) => {
        const updated = [...prev];
        const last = updated[updated.length - 1];
        if (last && last.role === 'model') {
          updated[updated.length - 1] = {
            ...last,
            content: initialNotice,
            thinking: undefined,
            is_placeholder_thinking: false,
          };
        }
        return updated;
      });

      autoRetryCountdownTimerRef.current = setInterval(() => {
        remaining -= 1;
        if (remaining <= 0) {
          if (autoRetryCountdownTimerRef.current) {
            clearInterval(autoRetryCountdownTimerRef.current);
            autoRetryCountdownTimerRef.current = null;
          }
        }
        const safeRemain = Math.max(0, remaining);
        setAutoRetryState((prev) => (prev ? { ...prev, countdown: safeRemain } : null));
        if (autoRetryStateRef.current) {
          autoRetryStateRef.current.countdown = safeRemain;
        }
        const updatedNotice = formatRetryCountdownNotice(currentRetryRound, safeRemain, MAX_AUTO_RETRY_ROUNDS);
        updateStreamMessages((prev) => {
          const updated = [...prev];
          const last = updated[updated.length - 1];
          if (last && last.role === 'model') {
            updated[updated.length - 1] = {
              ...last,
              content: updatedNotice,
            };
          }
          return updated;
        });
      }, 1000);

      autoRetryTimerRef.current = setTimeout(() => {
        if (autoRetryCountdownTimerRef.current) {
          clearInterval(autoRetryCountdownTimerRef.current);
          autoRetryCountdownTimerRef.current = null;
        }
        setAutoRetryState(null);
        autoRetryStateRef.current = null;

        if (handleSendMessageRef.current) {
          void handleSendMessageRef.current(
            currentSendArgs.customPrompt,
            currentSendArgs.approvedStepsForRequest,
            currentSendArgs.confirmedFactsForRequest,
            currentSendArgs.overrideAttachments,
            {
              ...currentSendArgs.options,
              isRetry: true,
              retryRound: currentRetryRound + 1,
            }
          );
        }
      }, waitSeconds * 1000);

      return true;
    };

    try {
      if (controller.signal.aborted) {
        throw new DOMException('Aborted', 'AbortError');
      }

      // 读取用户配置的多轮对话记忆上下文轮数
      let memoryRounds = 10;
      try {
        const savedRounds = localStorage.getItem('agenthub_context_rounds') || localStorage.getItem('geminihub_context_rounds');
        if (savedRounds !== null) memoryRounds = parseInt(savedRounds, 10);
      } catch (e) { }

      const systemOverride = await buildActiveSystemOverride();
      if (controller.signal.aborted) {
        throw new DOMException('Aborted', 'AbortError');
      }

      connectTimerId = setTimeout(() => {
        if (!hasReceivedFirstChunk && getAbortReason() === 'none') {
          streamMeta.reason = 'connect_timeout';
          controller.abort();
        }
      }, 45000);

      const response = await apiFetch('/api/v1/chat/stream', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        signal: controller.signal,
        body: JSON.stringify({
          conversation_id: activeConvId,
          workspace_id: activeWorkspaceId,
          message: promptToSend,
          model_name: currentModel || availableModels[0]?.id || '',
          thinking_level: thinkingLevel,
          system_override: systemOverride,
          context_rounds: memoryRounds,
          scene_mode: effectiveSceneMode,
          incognito: incognito,
          execution_strategy: effectiveSceneMode === 'agent' ? executionStrategy : 'direct',
          clarify_mode: effectiveSceneMode === 'chat' ? clarifyMode : false,
          approved_plan_steps: approvedStepsForRequest || null,
          confirmed_facts: confirmedFactsForRequest && confirmedFactsForRequest.length > 0 ? confirmedFactsForRequest : null,
          inquiry_confirmed: Boolean(options?.inquiryConfirmed),
          inquiry_action: options?.inquiryAction || null,
          swarm_mode: effectiveSwarmMode,
          target_agent_ids: targetAgentIds.length > 0 ? targetAgentIds : undefined,
          agent_id:
            targetAgentIds.length > 0
              ? targetAgentIds[0]
              : (workspaces.find((w) => w.id === activeWorkspaceId)?.agent_id ||
                 workspaces.find((w) => w.id === activeWorkspaceId)?.bound_agent_id ||
                 undefined),
          swarm_id: effectiveSwarmMode ? (activeSwarmId || null) : null,
          ide_context: isIdeMode
            ? {
                enabled: true,
                workspace_name: workspaces.find((w) => w.id === activeWorkspaceId)?.name || '',
                active_file: ideContextRef.current.activeFile,
                open_files: ideContextRef.current.openFiles,
              }
            : null,
          is_retry: isRetry,
          force_live: Boolean(options?.forceLive),
          attachments: currentAttachments.map((a) => ({
            name: a.name,
            file_path: a.filePath,
            rel_path: a.relPath,
            url: a.url,
            mime_type: a.mimeType || 'image/png',
            size_str: a.size,
            category: a.category,
          })),
        }),
      });

      if (!response.ok) {
        let errDetail = `服务端返回错误 (HTTP ${response.status})`;
        try {
          const rawErr = await response.text();
          if (rawErr) {
            try {
              const errJson = JSON.parse(rawErr);
              errDetail = String(errJson?.detail || errJson?.message || rawErr);
            } catch {
              errDetail = rawErr;
            }
          }
        } catch { }

        const scheduled = tryScheduleRetry(errDetail);
        if (scheduled) {
          return;
        }
        throw new Error(errDetail);
      }

      if (!response.body) throw new Error('ReadableStream 不可用');

      const reader = response.body.getReader();
      const decoder = new TextDecoder('utf-8');
      let partialText = '';
      let partialThinking = '';
      let rollbackTargetConvId: string | null = null;
      let rolloverPayload: {
        new_conversation_id: string;
        new_title?: string;
        watermark_pct?: number;
        auto_continue?: boolean;
        continue_prompt?: string;
      } | null = null;
      let currentStreamStepIndex = 0;
      let isRelayed = false;
      let executorAccount = statusPill?.active_account_name || 'AgentHub';

      const stripXmlToolTags = (txt: string) =>
        sanitizeAssistantContent(txt, { isStreaming: true }).cleanContent;

      // SSE 流式合批节流器（~60ms 批量刷新 React 状态，避免高频分片导致 Markdown/KaTeX 重复重绘卡死主线程）
      let streamFlushTimer: ReturnType<typeof setTimeout> | null = null;
      let pendingTextDirty = false;
      let pendingThinkingDirty = false;

      const clearStreamFlushTimer = () => {
        if (streamFlushTimer !== null) {
          clearTimeout(streamFlushTimer);
          streamFlushTimer = null;
        }
      };

      const flushBufferedStreamState = () => {
        clearStreamFlushTimer();
        if (!pendingTextDirty && !pendingThinkingDirty) return;
        const flushText = pendingTextDirty;
        const flushThinking = pendingThinkingDirty;
        pendingTextDirty = false;
        pendingThinkingDirty = false;

        if (flushText) {
          const sanitized = sanitizeAssistantContent(partialText, { isStreaming: true });
          const inlineThinking = sanitized.thinkingParts.join('\n\n').trim();
          updateStreamMessages((prev) => {
            const updated = [...prev];
            const last = updated[updated.length - 1];
            if (last && last.role === 'model') {
              const resolvedThinking = partialThinking || inlineThinking || last.thinking;
              const prevRetry = last.retry_info;
              const updatedRetry = prevRetry?.is_retrying ? { ...prevRetry, is_retrying: false } : prevRetry;
              updated[updated.length - 1] = {
                ...last,
                content: sanitized.cleanContent,
                thinking: resolvedThinking,
                is_placeholder_thinking: Boolean(!partialThinking && !inlineThinking && last.is_placeholder_thinking),
                is_process_step: Boolean(last.is_process_step || sanitized.hadToolMarkup),
                pending_tool_stream:
                  sanitized.pendingToolChars && sanitized.pendingToolChars > 0
                    ? { name: sanitized.pendingToolName, chars: sanitized.pendingToolChars }
                    : undefined,
                executed_by_account: executorAccount,
                is_relayed: isRelayed,
                retry_info: updatedRetry,
              };
            }
            return updated;
          });
          return;
        }

        if (flushThinking) {
          updateStreamMessages((prev) => {
            const updated = [...prev];
            const last = updated[updated.length - 1];
            if (last && last.role === 'model') {
              updated[updated.length - 1] = {
                ...last,
                thinking: partialThinking,
                is_placeholder_thinking: false,
                executed_by_account: executorAccount,
                is_relayed: isRelayed,
              };
            }
            return updated;
          });
        }
      };

      const scheduleBufferedStreamFlush = () => {
        if (streamFlushTimer !== null) return;
        streamFlushTimer = setTimeout(() => {
          streamFlushTimer = null;
          flushBufferedStreamState();
        }, 60);
      };

      let sseBuffer = '';

      const handleSseLine = (line: string) => {
        const trimmed = line.trim();
        if (!trimmed || !trimmed.startsWith('data: ')) return;
        const rawData = trimmed.slice(6).trim();
        if (!rawData) return;

        try {
          const parsed = JSON.parse(rawData);
          if (parsed.type === 'heartbeat') {
            return;
          }
          if (parsed.type === 'conv_init') {
            // 若后端自适应升舱或调整了场景模式，同步刷新前端视图
            if (parsed.scene_mode && parsed.scene_mode !== sceneMode) {
              setSceneMode(parsed.scene_mode);
              try {
                localStorage.setItem('agenthub_scene_mode', parsed.scene_mode);
              } catch { }
            }
            // 关键：收到会话初始化事件，立即绑定 conversation_id，防止后续生成重复会话并保证继承上下文记忆
            if (parsed.conversation_id) {
              const newCid = parsed.conversation_id;
              effectiveConvId = newCid;
              boundConvId = newCid;
              streamMeta.convId = newCid;
              activeStreamsMapRef.current.set(newCid, streamMeta);
              markConvRunning(newCid, true);
              convMessagesCacheRef.current.set(newCid, currentConvMessages);
              if (activeConvIdRef.current === null || activeConvIdRef.current === newCid) {
                activeConvIdRef.current = newCid;
                setActiveConvId(newCid);
              }
              fetchConversations();
            }
          } else if (parsed.type === 'start') {
            if (parsed.account) executorAccount = parsed.account;
            if (typeof parsed.step_index === 'number' && parsed.step_index > currentStreamStepIndex) {
              // ReAct 进入新的一步：冻结上一个过程步骤气泡并实时开辟当前新步骤气泡，消除结束重载跳变
              currentStreamStepIndex = parsed.step_index;
              partialText = '';
              partialThinking = '';
              updateStreamMessages((prev) => {
                const updated = [...prev];
                const prevLast = updated[updated.length - 1];
                const canReusePrevEmptyStep =
                  Boolean(parsed.replace_prev_empty_step) &&
                  Boolean(prevLast && prevLast.role === 'model') &&
                  !prevLast.content?.trim() &&
                  (!prevLast.tool_events || prevLast.tool_events.length === 0) &&
                  (!prevLast.thinking?.trim() || Boolean(prevLast.is_placeholder_thinking));
                if (canReusePrevEmptyStep && prevLast) {
                  // 盘中自愈纠偏且上一步仅产生了空占位气泡时，原地复用以免列表遗留空白步骤
                  updated[updated.length - 1] = {
                    ...prevLast,
                    content: '',
                    thinking: undefined,
                    is_placeholder_thinking: false,
                    is_process_step: false,
                    tool_events: undefined,
                    executed_by_account: executorAccount,
                    model_name: parsed.model,
                  };
                  return updated;
                }
                if (prevLast && prevLast.role === 'model') {
                  if (parsed.clear_prev_process_text) {
                    updated[updated.length - 1] = {
                      ...prevLast,
                      content: '',
                      thinking: prevLast.is_placeholder_thinking ? undefined : prevLast.thinking,
                      is_placeholder_thinking: false,
                      is_process_step: true,
                    };
                  } else if (prevLast.is_placeholder_thinking) {
                    updated[updated.length - 1] = {
                      ...prevLast,
                      thinking: undefined,
                      is_placeholder_thinking: false,
                    };
                  }
                }
                updated.push({
                  id: Date.now() + currentStreamStepIndex * 100 + Math.floor(Math.random() * 99),
                  conversation_id: effectiveConvId || activeConvId || '',
                  role: 'model',
                  content: '',
                  executed_by_account: executorAccount,
                  model_name: parsed.model,
                });
                return updated;
              });
            } else {
              updateStreamMessages((prev) => {
                const updated = [...prev];
                const last = updated[updated.length - 1];
                if (last && last.role === 'model') {
                  updated[updated.length - 1] = {
                    ...last,
                    executed_by_account: executorAccount,
                    model_name: parsed.model || last.model_name,
                  };
                }
                return updated;
              });
            }
          } else if (parsed.type === 'fact_refs') {
            const incomingFacts = (parsed.facts || []) as MemoryFactItem[];
            if (effectiveConvId) {
              lastStreamFactRefsRef.current = { convId: effectiveConvId, facts: incomingFacts };
            }
            updateStreamMessages((prev) => {
              const updated = [...prev];
              const last = updated[updated.length - 1];
              if (last && last.role === 'model') {
                updated[updated.length - 1] = { ...last, fact_refs: incomingFacts };
              }
              return updated;
            });
          } else if (parsed.type === 'memory_refs') {
            updateStreamMessages((prev) => {
              const updated = [...prev];
              const last = updated[updated.length - 1];
              if (last && last.role === 'model') {
                updated[updated.length - 1] = { ...last, memory_refs: parsed.memories || [] };
              }
              return updated;
            });
          } else if (parsed.type === 'clarification') {
            updateStreamMessages((prev) => {
              const updated = [...prev];
              const last = updated[updated.length - 1];
              if (last && last.role === 'model') {
                updated[updated.length - 1] = {
                  ...last,
                  suggestedFollowups: parsed.suggested_followups || [],
                  clarificationHint: parsed.lead_hint || '',
                };
              }
              return updated;
            });
          } else if (parsed.type === 'scratchpad_update') {
            setWorkingMemory(parsed.working_memory || {});
          } else if (parsed.type === 'swarm_update') {
            const nextSwarmId = parsed.swarm_id || parsed.swarm?.id || activeSwarmId;
            if (nextSwarmId) setActiveSwarmId(nextSwarmId);
            if (parsed.swarm) setActiveSwarmInfo(parsed.swarm);
            if (Array.isArray(parsed.members)) setActiveSwarmMembers(parsed.members);
            if (Array.isArray(parsed.messages)) setActiveSwarmMessages(parsed.messages);

            const memberCount = Array.isArray(parsed.members)
              ? parsed.members.length
              : parsed.member_count ?? activeSwarmMembers.length;
            const activeCount = Array.isArray(parsed.members)
              ? parsed.members.filter((m: SwarmMember) => m.status === 'working').length
              : parsed.active_count;

            if (nextSwarmId) {
              updateStreamMessages((prev) => {
                const updated = [...prev];
                const last = updated[updated.length - 1];
                if (last && last.role === 'model') {
                  updated[updated.length - 1] = {
                    ...last,
                    swarm_id: nextSwarmId,
                    swarm_summary: {
                      swarm_id: nextSwarmId,
                      title: parsed.swarm?.title || parsed.title || '蜂群协作任务',
                      status: parsed.swarm?.status || parsed.status || 'running',
                      member_count: memberCount,
                      active_count: activeCount,
                    },
                  };
                }
                return updated;
              });
            }
          } else if (parsed.type === 'agent_turn') {
            const turnAgentId = parsed.agent_id || null;
            const turnAgentName = parsed.agent_name || parsed.name || parsed.agent_id || null;
            updateStreamMessages((prev) => {
              const updated = [...prev];
              const last = updated[updated.length - 1];
              if (last && last.role === 'model') {
                updated[updated.length - 1] = {
                  ...last,
                  agent_id: turnAgentId,
                  agent_name: turnAgentName,
                };
              }
              return updated;
            });
          } else if (parsed.type === 'loop_step') {
            const evtConvId = parsed.conversation_id || effectiveConvId || activeConvId;
            const nextStatus = parsed.status ?? 'executing';
            if (nextStatus === 'waiting_approval') {
              const cmdHint =
                parsed.pending_approval_call?.command ||
                parsed.pending_approval_call?.name ||
                '高危操作等待您的确认';
              notifyDesktopIfBackground(
                'AgentHub 需要您确认操作',
                String(cmdHint),
                evtConvId,
                'approval_required'
              );
            }
            if (nextStatus === 'idle') {
              lastActiveLoopSigRef.current = 'null';
              if (evtConvId) convLoopCacheRef.current.delete(evtConvId);
              if (evtConvId === activeConvIdRef.current) {
                setActiveLoop(null);
              }
              return;
            }
            const updateLoopFn = (prev: TaskLoopResponse | null): TaskLoopResponse => {
              const effStatus = parsed.status ?? prev?.loop_status ?? 'executing';
              const nextPendingApproval =
                'pending_approval_call' in parsed
                  ? parsed.pending_approval_call ?? null
                  : effStatus !== 'waiting_approval'
                    ? null
                    : prev?.pending_approval_call ?? null;
              if (!prev) {
                return {
                  id: parsed.loop_id,
                  workspace_id: activeWorkspaceId || 'default',
                  conversation_id: evtConvId || '',
                  goal_prompt: rawPrompt,
                  scratchpad_md: parsed.scratchpad_md,
                  loop_status: effStatus,
                  current_iteration: parsed.iteration || 0,
                  max_iterations: parsed.max_iterations || 10,
                  pending_approval_call: nextPendingApproval,
                  error_fingerprints: [],
                  distillable: false,
                  distill_reason: null,
                  created_at: new Date().toISOString(),
                  updated_at: new Date().toISOString(),
                };
              }
              return {
                ...prev,
                id: parsed.loop_id ?? prev.id,
                conversation_id: evtConvId || prev.conversation_id,
                current_iteration: parsed.iteration ?? prev.current_iteration,
                loop_status: effStatus,
                pending_approval_call: nextPendingApproval,
                scratchpad_md: parsed.scratchpad_md ?? prev.scratchpad_md,
              };
            };
            const currentLoop = (evtConvId && convLoopCacheRef.current.get(evtConvId)) || activeLoop;
            const updatedLoop = updateLoopFn(currentLoop);
            if (evtConvId) convLoopCacheRef.current.set(evtConvId, updatedLoop);
            if (evtConvId === activeConvIdRef.current) {
              setActiveLoop(updatedLoop);
            }
          } else if (parsed.type === 'loop_completed') {
            const evtConvId = parsed.conversation_id || effectiveConvId || activeConvId;
            const updateCompletedFn = (prev: TaskLoopResponse | null): TaskLoopResponse | null => {
              const nextDistillable =
                typeof parsed.distillable === 'boolean'
                  ? parsed.distillable
                  : (prev?.distillable ?? false);
              const nextDistillReason =
                parsed.distill_reason !== undefined
                  ? parsed.distill_reason
                  : (prev?.distill_reason ?? null);
              if (!prev) {
                if (!parsed.loop_id) return null;
                return {
                  id: parsed.loop_id,
                  workspace_id: activeWorkspaceId || 'default',
                  conversation_id: evtConvId || '',
                  goal_prompt: rawPrompt.split('\n')[0].slice(0, 120),
                  scratchpad_md: parsed.scratchpad_md,
                  loop_status: 'completed',
                  current_iteration: parsed.iteration ?? 0,
                  max_iterations: parsed.max_iterations ?? 10,
                  pending_approval_call: null,
                  error_fingerprints: [],
                  distillable: nextDistillable,
                  distill_reason: nextDistillReason,
                  created_at: new Date().toISOString(),
                  updated_at: new Date().toISOString(),
                };
              }
              return {
                ...prev,
                id: parsed.loop_id ?? prev.id,
                conversation_id: evtConvId || prev.conversation_id,
                loop_status: 'completed',
                current_iteration: parsed.iteration ?? prev.current_iteration,
                max_iterations: parsed.max_iterations ?? prev.max_iterations,
                scratchpad_md: parsed.scratchpad_md ?? prev.scratchpad_md,
                pending_approval_call: null,
                distillable: nextDistillable,
                distill_reason: nextDistillReason,
              };
            };
            const currentLoop = (evtConvId && convLoopCacheRef.current.get(evtConvId)) || activeLoop;
            const updatedLoop = updateCompletedFn(currentLoop);
            if (evtConvId && updatedLoop) convLoopCacheRef.current.set(evtConvId, updatedLoop);
            if (evtConvId === activeConvIdRef.current) {
              setActiveLoop(updatedLoop);
            }
          } else if (parsed.type === 'loop_failed') {
            const evtConvId = parsed.conversation_id || effectiveConvId || activeConvId;
            const updateFailedFn = (prev: TaskLoopResponse | null): TaskLoopResponse | null => {
              if (!prev) {
                if (!parsed.loop_id) return null;
                return {
                  id: parsed.loop_id,
                  workspace_id: activeWorkspaceId || 'default',
                  conversation_id: evtConvId || '',
                  goal_prompt: rawPrompt.split('\n')[0].slice(0, 120),
                  scratchpad_md: parsed.scratchpad_md ?? null,
                  loop_status: 'failed',
                  current_iteration: parsed.iteration ?? 0,
                  max_iterations: parsed.max_iterations ?? 10,
                  pending_approval_call: null,
                  error_fingerprints: [],
                  distillable: false,
                  distill_reason: parsed.error || '流程执行报错',
                  created_at: new Date().toISOString(),
                  updated_at: new Date().toISOString(),
                };
              }
              return {
                ...prev,
                id: parsed.loop_id ?? prev.id,
                conversation_id: evtConvId || prev.conversation_id,
                loop_status: 'failed',
                distillable: false,
                distill_reason: parsed.error || '流程执行报错',
              };
            };
            const currentLoop = (evtConvId && convLoopCacheRef.current.get(evtConvId)) || activeLoop;
            const updatedLoop = updateFailedFn(currentLoop);
            if (evtConvId && updatedLoop) convLoopCacheRef.current.set(evtConvId, updatedLoop);
            if (evtConvId === activeConvIdRef.current) {
              setActiveLoop(updatedLoop);
            }
          } else if (
            parsed.type === 'require_approval' ||
            parsed.type === 'tool_start' ||
            parsed.type === 'tool_end'
          ) {
            if (parsed.type === 'require_approval') {
              const approvalTarget = parsed.command || parsed.name || '高危操作等待您的确认';
              notifyDesktopIfBackground(
                'AgentHub 需要您确认操作',
                String(approvalTarget),
                effectiveConvId || activeConvIdRef.current,
                'approval_required'
              );
            }
            if (
              parsed.type === 'tool_end' &&
              parsed.status !== 'rejected' &&
              parsed.status !== 'denied' &&
              (parsed.name === 'write_local_file' || parsed.name === 'replace_in_file') &&
              parsed.file_path
            ) {
              const wsObj = workspaces.find((w) => w.id === activeWorkspaceId);
              const rel = normalizeToWorkspaceRelPath(String(parsed.file_path), wsObj?.root_path);
              if (rel) {
                setIdeExternalChanges([rel]);
                setIdeExternalChangeSeq((s) => s + 1);
              }
            }
            updateStreamMessages((prev) => {
              const updated = [...prev];
              const last = updated[updated.length - 1];
              if (last && last.role === 'model') {
                const existingEvents = [...(last.tool_events || [])];
                const idx = existingEvents.findIndex((e) => e.call_id === parsed.call_id);
                const nextStatus =
                  parsed.type === 'require_approval'
                    ? 'require_approval'
                    : parsed.type === 'tool_start'
                      ? 'running'
                      : parsed.status || 'completed';

                const nextItem: ToolExecutionCardItem = {
                  call_id: parsed.call_id,
                  name: parsed.name || 'execute_local_command',
                  command: parsed.command || parsed.name || '',
                  reason: parsed.reason,
                  cwd: parsed.cwd,
                  status: nextStatus,
                  exit_code: parsed.exit_code,
                  output: parsed.output,
                  compressed: parsed.compressed,
                  file_path: parsed.file_path,
                  edit_action: parsed.edit_action,
                  file_size: parsed.file_size,
                  edit_time: parsed.edit_time,
                  unified_diff: parsed.unified_diff,
                  snapshot_tree_hash: parsed.snapshot_tree_hash,
                };

                if (idx >= 0) {
                  existingEvents[idx] = { ...existingEvents[idx], ...nextItem };
                } else {
                  existingEvents.push(nextItem);
                }
                updated[updated.length - 1] = {
                  ...last,
                  tool_events: existingEvents,
                  is_process_step: true,
                  content: stripXmlToolTags(partialText),
                };
              }
              return updated;
            });
            // 收到需要审批且当前正停留在该会话时立即自动滚动到底部聚焦卡片
            if (
              parsed.type === 'require_approval' &&
              (activeConvIdRef.current === effectiveConvId || !effectiveConvId)
            ) {
              setTimeout(() => scrollToBottom(true), 50);
            }
            if (parsed.type === 'tool_end') {
              invalidateVerification();
              // 沙盒工具修改 SKILL.md 后自动失效前后端技能缓存并实时热更新
              if (
                (parsed.skill_updated === true || isSkillFilePath(parsed.file_path)) &&
                parsed.status !== 'failed' &&
                parsed.status !== 'error'
              ) {
                void invalidateAndRefreshSkills(activeWorkspaceId, {
                  reason: 'hot_reload',
                  skillName: parsed.skill_name,
                });
              }
            }
          } else if (parsed.type === 'thinking_chunk') {
            partialThinking += parsed.content || '';
            executorAccount = parsed.account || executorAccount;
            pendingThinkingDirty = true;
            scheduleBufferedStreamFlush();
          } else if (parsed.type === 'chunk') {
            if (parsed.content && parsed.content.trim()) {
              receivedUsefulChunk = true;
              if (autoRetryStateRef.current) {
                cancelAutoRetry(false);
              }
            }
            partialText += parsed.content;
            executorAccount = parsed.account || executorAccount;
            pendingTextDirty = true;
            scheduleBufferedStreamFlush();
          } else if (parsed.type === 'model_downgrade') {
            const origModel = parsed.original_model;
            const targetModel = parsed.current_model;
            const downgradeMsg = parsed.message || `检测到原模型「${origModel}」当前配额或容量受限，已自动无缝切换至「${targetModel}」`;

            // 1. 在当前正在生成的 model 消息上挂载降级通知条
            updateStreamMessages((prev) => {
              const updated = [...prev];
              const last = updated[updated.length - 1];
              if (last && last.role === 'model') {
                updated[updated.length - 1] = {
                  ...last,
                  downgrade_info: {
                    original_model: origModel,
                    current_model: targetModel,
                    reason: parsed.reason,
                    message: downgradeMsg,
                  },
                  model_name: targetModel,
                };
              }
              return updated;
            });

            // 2. 右侧（输入框旁）的模型选择器自动联动跳到降级后的正确模型
            if (targetModel) {
              setCurrentModel(targetModel);
            }
          } else if (parsed.type === 'step_extend') {
            const extMsg = parsed.message || `任务正在深度自主推演中，步数已自动扩展至第 ${parsed.max_steps} 步`;
            updateStreamMessages((prev) => {
              const updated = [...prev];
              const last = updated[updated.length - 1];
              if (last && last.role === 'model') {
                updated[updated.length - 1] = {
                  ...last,
                  step_extend_info: {
                    step: parsed.step,
                    max_steps: parsed.max_steps,
                    message: extMsg,
                  },
                };
              }
              return updated;
            });
          } else if (parsed.type === 'stream_reset') {
            clearStreamFlushTimer();
            pendingTextDirty = false;
            pendingThinkingDirty = false;
            partialText = '';
            partialThinking = '';
            updateStreamMessages((prev) => {
              const updated = [...prev];
              const last = updated[updated.length - 1];
              if (last && last.role === 'model') {
                updated[updated.length - 1] = {
                  ...last,
                  content: '',
                  thinking: undefined,
                  is_placeholder_thinking: false,
                  is_process_step: false,
                };
              }
              return updated;
            });
          } else if (parsed.type === 'retry_status') {
            const attempt = Number(parsed.attempt || parsed.retry_attempt || 1);
            const maxRetries = Number(parsed.max_retries || 4);
            const waitSec = typeof parsed.wait_seconds === 'number' ? parsed.wait_seconds : undefined;
            const elapsedSec = typeof parsed.elapsed_seconds === 'number' ? parsed.elapsed_seconds : undefined;
            const retryMsg = parsed.message || `上游网络抖动，正在等待重试（第 ${attempt}/${maxRetries} 次）...`;

            updateStreamMessages((prev) => {
              const updated = [...prev];
              const last = updated[updated.length - 1];
              if (last && last.role === 'model') {
                updated[updated.length - 1] = {
                  ...last,
                  retry_info: {
                    attempt,
                    max_retries: maxRetries,
                    message: retryMsg,
                    reason: parsed.reason,
                    wait_seconds: waitSec,
                    elapsed_seconds: elapsedSec,
                    is_retrying: true,
                  },
                };
              }
              return updated;
            });
          } else if (parsed.type === 'token_stats' && parsed.stats) {
            const turnStats = parsed.stats as TurnTokenMetrics;
            const targetConvId = effectiveConvId || activeConvIdRef.current || '';
            lastStreamTokenStatsRef.current = { convId: targetConvId, stats: turnStats };
            updateStreamMessages((prev) => {
              const updated = [...prev];
              const last = updated[updated.length - 1];
              if (last && last.role === 'model') {
                updated[updated.length - 1] = { ...last, token_stats: turnStats };
              }
              return updated;
            });
          } else if (parsed.type === 'conversation_rollover' && parsed.new_conversation_id) {
            hasReceivedTerminalEvent = true;
            rolloverPayload = {
              new_conversation_id: String(parsed.new_conversation_id),
              new_title: parsed.new_title ? String(parsed.new_title) : undefined,
              watermark_pct: typeof parsed.watermark_pct === 'number' ? parsed.watermark_pct : undefined,
              auto_continue: Boolean(parsed.auto_continue),
              continue_prompt: parsed.continue_prompt ? String(parsed.continue_prompt) : undefined,
            };
          } else if (parsed.type === 'followup_suggestions' && Array.isArray(parsed.suggestions)) {
            updateStreamMessages((prev) => {
              const updated = [...prev];
              const last = updated[updated.length - 1];
              if (last && last.role === 'model') {
                updated[updated.length - 1] = {
                  ...last,
                  followup_suggestions: parsed.suggestions,
                };
              }
              return updated;
            });
          } else if (parsed.type === 'stats_snapshot_offer' && parsed.agent_id) {
            updateStreamMessages((prev) => {
              const updated = [...prev];
              const last = updated[updated.length - 1];
              if (last && last.role === 'model') {
                updated[updated.length - 1] = {
                  ...last,
                  stats_snapshot_offer: {
                    agent_id: String(parsed.agent_id),
                    title: String(parsed.title || '业务统计快照'),
                    query_scope: String(parsed.query_scope || ''),
                    verified_sqls: Array.isArray(parsed.verified_sqls) ? parsed.verified_sqls : [],
                    profile_id: parsed.profile_id ? String(parsed.profile_id) : undefined,
                    has_audit_alert: Boolean(parsed.has_audit_alert),
                    audit_alerts: Array.isArray(parsed.audit_alerts) ? parsed.audit_alerts : [],
                  },
                };
              }
              return updated;
            });
          } else if (parsed.type === 'done') {
            hasReceivedTerminalEvent = true;
            flushBufferedStreamState();
            receivedUsefulChunk = true;
            if (autoRetryStateRef.current) {
              cancelAutoRetry(false);
            }
            const doneRawText =
              typeof parsed.final_step_content === 'string'
                ? parsed.final_step_content
                : (parsed.full_content || partialText);
            partialText = doneRawText;
            if (parsed.model) {
              setCurrentModel(parsed.model);
            }
            const sanitizedDone = sanitizeAssistantContent(doneRawText, { isStreaming: false });
            const strippedDoneText = sanitizedDone.cleanContent;
            const finalDoneText =
              strippedDoneText.toLowerCase().includes('interactive_inquiry') ||
              strippedDoneText.includes('"inquiry_id"')
                ? normalizeInteractiveInquiryMarkdown(strippedDoneText)
                : strippedDoneText;
            updateStreamMessages((prev) => {
              const updated = [...prev];
              const last = updated[updated.length - 1];
              if (last && last.role === 'model') {
                const inlineDoneThinking = sanitizedDone.thinkingParts.join('\n\n').trim();
                const finalThinking = partialThinking || inlineDoneThinking || (last.is_placeholder_thinking ? undefined : last.thinking);
                const updatedLast = {
                  ...last,
                  content: finalDoneText,
                  thinking: finalThinking,
                  is_placeholder_thinking: false,
                  pending_tool_stream: undefined,
                  model_name: parsed.model || last.model_name,
                  is_process_step: Boolean(
                    last.is_process_step || (last.tool_events && last.tool_events.length > 0)
                  ),
                  retry_info: last.retry_info ? { ...last.retry_info, is_retrying: false } : undefined,
                };
                const splitPair = splitSingleProcessDeliverable(updatedLast, hasInteractiveInquiryBlock);
                updated.splice(updated.length - 1, 1, ...splitPair);
              }
              return updated;
            });
            invalidateVerification();
            const doneConvId = effectiveConvId || activeConvIdRef.current;
            if (hasInteractiveInquiryBlock(finalDoneText)) {
              notifyDesktopIfBackground(
                'AgentHub 等待您的交互确认',
                '智能体发起了交互式提问或选项确认，点击打开窗口查看并回复。',
                doneConvId,
                'interactive_inquiry'
              );
            } else {
              notifyDesktopIfBackground(
                'AgentHub 任务已完成',
                finalDoneText || '执行已完成，点击打开窗口查看结果。',
                doneConvId,
                'task_done'
              );
            }
          } else if (parsed.type === 'relay') {
            isRelayed = true;
            executorAccount = parsed.account;
          } else if (parsed.type === 'error') {
            hasReceivedTerminalEvent = true;
            const errTxt = String(parsed.content || '模型或算力通道返回错误，请检查配置');
            const scheduled = tryScheduleRetry(errTxt);
            if (scheduled) {
              return;
            }
            notifyDesktopIfBackground(
              'AgentHub 执行异常中断',
              errTxt,
              effectiveConvId || activeConvIdRef.current,
              'task_error'
            );
            const errNotice = `⚠️ ${errTxt}`;
            if (effectiveConvId) {
              lastStreamErrorNoticeRef.current = { convId: effectiveConvId, message: errNotice };
            }
            partialText = partialText ? `${partialText}\n\n${errNotice}` : errNotice;
            updateStreamMessages((prev) => {
              const updated = [...prev];
              const last = updated[updated.length - 1];
              if (last && last.role === 'model') {
                updated[updated.length - 1] = {
                  ...last,
                  content: partialText,
                  thinking: last.is_placeholder_thinking ? undefined : last.thinking,
                  is_placeholder_thinking: false,
                };
              }
              return updated;
            });
            showFloatingToast(errTxt, 'error', 4800);
            invalidateVerification();
          } else if (parsed.type === 'cancelled') {
            hasReceivedTerminalEvent = true;
            const cancelTxt = String(parsed.content || '已手动停止生成');
            const cancelNotice = `（${cancelTxt}）`;
            if (effectiveConvId) {
              lastStreamErrorNoticeRef.current = { convId: effectiveConvId, message: cancelNotice };
            }
            partialText = partialText ? `${partialText}\n\n${cancelNotice}` : cancelNotice;
            updateStreamMessages((prev) => {
              const updated = [...prev];
              const last = updated[updated.length - 1];
              if (last && last.role === 'model') {
                updated[updated.length - 1] = {
                  ...last,
                  content: partialText,
                  thinking: last.is_placeholder_thinking ? undefined : last.thinking,
                  is_placeholder_thinking: false,
                };
              }
              return updated;
            });
            invalidateVerification();
          } else if (parsed.type === 'skills_updated') {
            // 后端显式推送的技能热更新通知：清空前后端快照并全量拉取最新版本号与描述
            void invalidateAndRefreshSkills(activeWorkspaceId, {
              reason: 'hot_reload',
              skillName: parsed.skill_name,
            });
          } else if (parsed.type === 'control' && parsed.action === 'rollback_completed') {
            const targetCid = String(parsed.conversation_id || effectiveConvId || '').trim();
            if (targetCid) {
              rollbackTargetConvId = targetCid;
            }
            const targetTurn = Number(parsed.target_turn_id ?? 0);
            showFloatingToast(`已回滚至 Turn ${targetTurn}，正在同步会话界面状态...`, 'success', 3600);
            void invalidateAndRefreshSkills(activeWorkspaceId, { reason: 'hot_reload' });
          }
        } catch (err) {
          console.warn('SSE 解析异常:', err, rawData);
        }
      };

      while (true) {
        const { value, done } = await reader.read();
        if (!hasReceivedFirstChunk) {
          hasReceivedFirstChunk = true;
          if (connectTimerId) {
            clearTimeout(connectTimerId);
            connectTimerId = null;
          }
        }
        if (done) break;
        resetIdleWatchdog();

        const chunk = decoder.decode(value, { stream: true });
        sseBuffer += chunk;
        const lines = sseBuffer.split('\n');
        // 将未换行闭合的末尾字符放回 buffer 等待下个分包
        sseBuffer = lines.pop() || '';

        for (const line of lines) {
          handleSseLine(line);
        }
      }

      // 处理流结束时 buffer 中残留的最后一行数据
      if (sseBuffer.trim()) {
        handleSseLine(sseBuffer);
      }
      flushBufferedStreamState();

      if (!hasReceivedTerminalEvent && getAbortReason() === 'none') {
        const earlyCloseNotice =
          '⚠️ 服务端流式连接提前结束，当前执行进度已暂存。请点击顶部「继续」从断点续跑，或刷新查看最新记录。';
        updateStreamMessages((prev) => {
          const updated = [...prev];
          const last = updated[updated.length - 1];
          if (last && last.role === 'model' && !(last.content || '').trim()) {
            updated[updated.length - 1] = {
              ...last,
              content: earlyCloseNotice,
              thinking: last.is_placeholder_thinking ? undefined : last.thinking,
              is_placeholder_thinking: false,
            };
          }
          return updated;
        });
        void fetchActiveLoop();
      }

      clearWatchdogs();
      fetchConversations();
      fetchStatusPill();
      if (rollbackTargetConvId) {
        await fetchMessagesAndState(rollbackTargetConvId);
      }
      const pendingRollover = rolloverPayload as {
        new_conversation_id: string;
        new_title?: string;
        watermark_pct?: number;
        auto_continue?: boolean;
        continue_prompt?: string;
      } | null;
      if (pendingRollover?.new_conversation_id && getAbortReason() !== 'user') {
        const oldCid = effectiveConvId || activeConvIdRef.current;
        if (oldCid) {
          activeStreamsMapRef.current.delete(oldCid);
          markConvRunning(oldCid, false);
        }
        const newCid = pendingRollover.new_conversation_id;
        const wasViewingOld = !oldCid || activeConvIdRef.current === oldCid;
        await fetchConversations();
        if (wasViewingOld) {
          activeConvIdRef.current = newCid;
          setActiveConvId(newCid);
          effectiveConvId = newCid;
          if (pendingRollover.auto_continue && pendingRollover.continue_prompt) {
            pendingRolloverContinueRef.current = {
              convId: newCid,
              prompt: pendingRollover.continue_prompt,
            };
            showFloatingToast(
              `上下文水位达 ${pendingRollover.watermark_pct ?? 90}%，已自动蒸馏并切换至接力新对话继续执行`,
              'success',
              4800
            );
          } else {
            showFloatingToast(
              `上下文水位达 ${pendingRollover.watermark_pct ?? 90}%，已自动蒸馏并创建同工作区接力新对话`,
              'success',
              4200
            );
          }
        }
      }
    } catch (err) {
      clearWatchdogs();
      const reason = getAbortReason();
      if (reason === 'switch') {
        return;
      }

      let notice = '';
      if (reason === 'user') {
        cancelAutoRetry(false);
        notice = '（已手动停止生成）';
      } else {
        const rawErrMsg = err instanceof Error ? err.message : String(err || '未知网络错误');
        const scheduled = tryScheduleRetry(rawErrMsg);
        if (scheduled) {
          return;
        }

        if (reason === 'connect_timeout') {
          notice = '⚠️ 连接超时（45秒内未收到后端首包响应），已自动终止等待。请检查算力池节点或网络连接后重试。';
          showFloatingToast('连接超时（45秒无响应），已自动终止', 'error', 4800);
        } else if (reason === 'idle_timeout') {
          notice = '⚠️ 响应超时（超过90秒未收到上游增量数据），已自动断开连接。您可以重试或切换模型节点。';
          showFloatingToast('响应空闲超时（90秒），已自动断开', 'error', 4800);
        } else {
          notice = `⚠️ 请求异常中断：${rawErrMsg}`;
          showFloatingToast(rawErrMsg, 'error', 4800);
          console.error(err);
        }
      }

      const targetConvId = effectiveConvId || activeConvIdRef.current;
      if (targetConvId && notice) {
        lastStreamErrorNoticeRef.current = { convId: targetConvId, message: notice };
      }
      updateStreamMessages((prev) => {
        const updated = [...prev];
        const last = updated[updated.length - 1];
        if (last && last.role === 'model') {
          const existingContent = (last.content || '').trim();
          const nextContent = existingContent
            ? existingContent.includes(notice)
              ? existingContent
              : `${existingContent}\n\n${notice}`
            : notice;
          updated[updated.length - 1] = {
            ...last,
            content: nextContent,
            thinking: last.is_placeholder_thinking ? undefined : last.thinking,
            is_placeholder_thinking: false,
          };
        }
        return updated;
      });
    } finally {
      clearWatchdogs();
      const finalCid = effectiveConvId || activeConvId;
      if (finalCid) {
        activeStreamsMapRef.current.delete(finalCid);
        markConvRunning(finalCid, false);
      }
      if (activeStreamMetaRef.current === streamMeta) {
        activeStreamMetaRef.current = null;
      }
      const isViewingThisConv =
        activeNavHubRef.current === 'chat' &&
        (Boolean(finalCid && activeConvIdRef.current === finalCid) ||
          (!finalCid && !activeConvIdRef.current));

      const isWaitingAutoRetry = Boolean(autoRetryStateRef.current?.isWaiting);

      // 仅当用户当前还在看这个会话时，才重置前台 isStreaming 并重新校准后端落库消息
      if (isViewingThisConv) {
        setIsStreaming(false);
        isStreamingRef.current = false;
        if (finalCid && !isWaitingAutoRetry) {
          await fetchMessagesAndState(finalCid);
        }
        await fetchActiveLoop();
        setTimeout(() => scrollToBottom(true), 60);
      } else {
        // 用户已切换至其它会话或其它页面：后台完成并标记为未读新结果（显示提醒圆点）
        if (finalCid && !isWaitingAutoRetry) {
          markConvUnread(finalCid, true);
        }
        fetchConversations();
        const currentStillActive = activeConvIdRef.current
          ? activeStreamsMapRef.current.has(activeConvIdRef.current)
          : false;
        setIsStreaming(currentStillActive);
        isStreamingRef.current = currentStillActive;
      }
    }
  };

  useEffect(() => {
    const pending = pendingRolloverContinueRef.current;
    if (!pending || isStreaming || isStreamingRef.current) return;
    if (activeConvId !== pending.convId) return;
    pendingRolloverContinueRef.current = null;
    const timer = window.setTimeout(() => {
      void handleSendMessage(pending.prompt);
    }, 220);
    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isStreaming, activeConvId]);

  const readFileAsDataUrl = (file: File): Promise<string> =>
    new Promise((resolve) => {
      const reader = new FileReader();
      reader.onload = (ev) => resolve((ev.target?.result as string) || '');
      reader.onerror = () => resolve('');
      reader.readAsDataURL(file);
    });

  const handleProcessAttachmentFiles = async (files: File[], extraRejections: string[] = []) => {
    const rejections: string[] = [...extraRejections];
    const maxFilesLimit = attachmentLimits.max_files_per_message || MAX_ATTACHMENTS_PER_MESSAGE;
    let remainingSlots = Math.max(0, maxFilesLimit - attachments.length);
    const validUploadQueue: { file: File; category: AttachmentCategory; canonicalMime: string }[] = [];

    for (const file of files) {
      if (remainingSlots <= 0) {
        rejections.push(
          `已达单条消息附件上限 (${maxFilesLimit} 个)，未添加「${file.name}」。`
        );
        continue;
      }
      const check = validateAttachmentCandidate(file, attachmentLimits);
      if (!check.valid || !check.meta) {
        rejections.push(check.reason || `不支持文件「${file.name}」。`);
        continue;
      }
      remainingSlots -= 1;
      validUploadQueue.push({
        file,
        category: check.meta.category,
        canonicalMime: check.meta.canonicalMime,
      });
    }

    if (validUploadQueue.length > 0) {
      setIsUploadingAttachment(true);
      try {
        const uploadedItems: AttachmentItem[] = [];
        for (const item of validUploadQueue) {
          const { file, category, canonicalMime } = item;
          try {
            const formData = new FormData();
            formData.append('workspace_id', activeWorkspaceId || 'default');
            formData.append('file', file);
            const res = await apiFetch('/api/v1/chat/upload', {
              method: 'POST',
              body: formData,
            });
            if (!res.ok) {
              let errDetail = `文件「${file.name}」上传被服务端拒绝 (HTTP ${res.status})。`;
              try {
                const errJson = await res.json();
                if (errJson?.detail) errDetail = String(errJson.detail);
              } catch { }
              rejections.push(errDetail);
              continue;
            }
            const json = await res.json();
            const isImg = (json.category || category) === 'image';
            const dataUrl = isImg ? await readFileAsDataUrl(file) : undefined;
            uploadedItems.push({
              name: json.name || file.name,
              size: json.size_str || formatFileSize(file.size),
              type: isImg ? 'image' : category === 'text' ? 'text' : 'file',
              category: (json.category || category) as AttachmentCategory,
              dataUrl,
              filePath: json.file_path,
              relPath: json.rel_path,
              url: json.url,
              mimeType: json.mime_type || canonicalMime,
            });
          } catch (uploadErr) {
            console.warn('本地附件上传失败:', uploadErr);
            rejections.push(`文件「${file.name}」上传失败，请检查本地后端服务是否正常运行。`);
          }
        }
        if (uploadedItems.length > 0) {
          setAttachments((prev) => [...prev, ...uploadedItems].slice(0, maxFilesLimit));
        }
      } finally {
        setIsUploadingAttachment(false);
      }
    }

    if (rejections.length > 0) {
      setAttachmentRejectionNotices(rejections);
    } else {
      setAttachmentRejectionNotices([]);
    }
  };

  const handleFileUpload = (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = e.target.files;
    if (files && files.length > 0) {
      void handleProcessAttachmentFiles(Array.from(files));
    }
    e.target.value = '';
  };

  // 支持从微信、截图工具或文件管理器直接复制后粘贴 (Ctrl + V)
  const handlePaste = (e: React.ClipboardEvent<HTMLTextAreaElement>) => {
    const items = e.clipboardData?.items;
    if (!items) return;

    const pastedFiles: File[] = [];
    for (let i = 0; i < items.length; i++) {
      const item = items[i];
      if (item.kind === 'file') {
        const file = item.getAsFile();
        if (file) {
          // 若复制的是微信截图/无名图片，自动赋予易识别的名字；普通文件保留真实扩展名与 MIME
          const isUnnamedImg = file.name === 'image.png' || !file.name;
          const fileName = isUnnamedImg
            ? `微信截图_${new Date().toLocaleTimeString().replace(/:/g, '')}.png`
            : file.name;
          pastedFiles.push(
            new File([file], fileName, {
              type: file.type || (isUnnamedImg ? 'image/png' : ''),
            })
          );
        }
      }
    }

    if (pastedFiles.length > 0) {
      void handleProcessAttachmentFiles(pastedFiles);
    }
  };

  const isFileDragTransfer = (e: React.DragEvent<HTMLElement>): boolean => {
    const types = e.dataTransfer?.types;
    return Boolean(types && Array.from(types).includes('Files'));
  };

  const handleMainDragEnter = (e: React.DragEvent<HTMLElement>) => {
    if (activeNavHub !== 'chat' || !isFileDragTransfer(e)) return;
    e.preventDefault();
    e.stopPropagation();
    dragCounterRef.current += 1;
    setIsDraggingFiles(true);
  };

  const handleMainDragOver = (e: React.DragEvent<HTMLElement>) => {
    if (activeNavHub !== 'chat' || !isFileDragTransfer(e)) return;
    e.preventDefault();
    e.stopPropagation();
    if (e.dataTransfer) {
      e.dataTransfer.dropEffect = 'copy';
    }
  };

  const handleMainDragLeave = (e: React.DragEvent<HTMLElement>) => {
    if (activeNavHub !== 'chat' || !isFileDragTransfer(e)) return;
    e.preventDefault();
    e.stopPropagation();
    dragCounterRef.current = Math.max(0, dragCounterRef.current - 1);
    if (dragCounterRef.current === 0) {
      setIsDraggingFiles(false);
    }
  };

  const handleMainDrop = (e: React.DragEvent<HTMLElement>) => {
    if (activeNavHub !== 'chat') return;
    if (!isFileDragTransfer(e)) return;
    e.preventDefault();
    e.stopPropagation();
    dragCounterRef.current = 0;
    setIsDraggingFiles(false);

    const droppedFiles: File[] = [];
    const dirRejections: string[] = [];

    const items = e.dataTransfer?.items;
    if (items && items.length > 0) {
      for (let i = 0; i < items.length; i++) {
        const item = items[i];
        if (item.kind !== 'file') continue;
        const entry = typeof item.webkitGetAsEntry === 'function' ? item.webkitGetAsEntry() : null;
        if (entry && entry.isDirectory) {
          dirRejections.push(
            `暂不支持直接拖入文件夹「${entry.name}」，请拖拽具体文件，或点击左侧工作区「挂载本地目录」。`
          );
          continue;
        }
        const file = item.getAsFile();
        if (file) droppedFiles.push(file);
      }
    } else if (e.dataTransfer?.files) {
      droppedFiles.push(...Array.from(e.dataTransfer.files));
    }

    if (droppedFiles.length > 0 || dirRejections.length > 0) {
      void handleProcessAttachmentFiles(droppedFiles, dirRejections);
    }
  };

  const handleModifyTone = (tone: 'shorter' | 'longer' | 'simpler' | 'professional') => {
    const toneMap = {
      shorter: '请将上述回复精炼为更简短的核心要点。',
      longer: '请对上述内容进行更详尽的拆解，补充更多实现细节与架构分析。',
      simpler: '请用更通俗浅显的语言解释上述原理。',
      professional: '请从生产级高可用架构的专业视角重新组织上述回答。',
    };
    handleSendMessage(toneMap[tone]);
  };

  const handleOpenCanvas = (code: string, language: string, customTitle?: string) => {
    let canvasType: 'html' | 'mermaid' | 'code' | 'image' = 'code';
    let title = customTitle || 'Artifacts 预览';
    if (language === 'mermaid') {
      canvasType = 'mermaid';
      title = customTitle || 'Mermaid 架构拓扑预览';
    } else if (language === 'html' || language === 'htm') {
      canvasType = 'html';
      title = customTitle || 'HTML 交互画布预览';
    } else if (language === 'image') {
      canvasType = 'image';
      if (customTitle) {
        title = customTitle;
      } else if (code.includes('pollinations.ai') || code.includes('model=turbo')) {
        title = '生成的 AI 画作原图预览';
      } else {
        title = '图片大图预览';
      }
    }
    setCanvasState({
      isOpen: true,
      title,
      content: code,
      type: canvasType,
    });
  };

  const handleSaveCodeToWorkspace = async (code: string, language: string) => {
    const extMap: Record<string, string> = {
      python: 'py',
      javascript: 'js',
      typescript: 'ts',
      json: 'json',
      markdown: 'md',
      html: 'html',
      css: 'css',
      sql: 'sql',
      dockerfile: 'dockerfile',
      yaml: 'yaml',
      sh: 'sh',
    };
    const ext = extMap[language.toLowerCase()] || 'txt';
    const defaultRelPath = `src/snippet_${Date.now()}.${ext}`;
    const targetPath = prompt('请输入落盘到当前工作区的相对文件路径:', defaultRelPath);
    if (!targetPath) return;

    try {
      const res = await apiFetch(`/api/v1/workspaces/${activeWorkspaceId}/files`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          rel_path: targetPath.trim(),
          content: code,
          overwrite: true,
        }),
      });
      if (res.ok) {
        const data = await res.json();
        if (data && data.success) {
          showFloatingToast(`代码文件已成功落盘至: ${data.rel_path}`, 'success', 3500);
        }
      }
    } catch (e: any) {
      alert(e?.message || '文件落盘失败');
    }
  };

  /**
   * 在系统默认应用中直接打开生成文件（或定位到所在文件夹），高危可执行文件由后端自动降级为目录定位
   */
  const handleOpenGeneratedFile = useCallback(
    async (rawPath: string, mode: 'launch' | 'reveal' = 'launch') => {
      const cleaned = cleanFilePathCandidate(rawPath);
      if (!cleaned) return;
      try {
        const res = await apiFetch('/api/v1/artifacts/open-by-path', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            workspace_id: activeWorkspaceId || 'default',
            file_path: cleaned,
            mode,
          }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          showFloatingToast(data?.detail || `无法打开文件: ${cleaned}`, 'error', 4500);
          return;
        }
        if (data.headless_remote) {
          if (mode === 'launch' && !data.is_dir) {
            showFloatingToast(
              `远程容器环境已切换为浏览器内预览 ${data.file_name || cleaned}`,
              'success',
              3200
            );
            await handlePreviewGeneratedFile(cleaned);
          } else if (!data.is_dir) {
            const ok = await downloadWorkspaceFile(
              activeWorkspaceId || 'default',
              cleaned,
              data.file_name
            );
            showFloatingToast(
              ok
                ? `远程容器环境已触发浏览器下载 ${data.file_name || cleaned}`
                : data.message || '当前为远程容器环境，请使用预览或下载查看文件',
              ok ? 'success' : 'warning',
              3800
            );
          } else {
            showFloatingToast(data.message || `服务器目录路径: ${data.path || cleaned}`, 'success', 4200);
          }
          return;
        }
        if (data.downgraded) {
          showFloatingToast(
            data.message || data.downgraded_reason || '出于安全防护已自动打开所在文件夹定位',
            'warning',
            5200
          );
        } else {
          showFloatingToast(
            data.message || (mode === 'launch' ? `已在默认应用中打开 ${data.file_name || cleaned}` : `已定位文件 ${data.file_name || cleaned}`),
            'success',
            3500
          );
        }
      } catch (e: any) {
        showFloatingToast(e?.message || `打开文件失败: ${cleaned}`, 'error', 4500);
      }
    },
    [activeWorkspaceId, showFloatingToast]
  );

  /**
   * 按工作区文件路径在右侧画布抽屉中预览文件内容（文本/HTML/Excel摘要/大图）
   */
  const handlePreviewGeneratedFile = useCallback(
    async (rawPath: string) => {
      const cleaned = cleanFilePathCandidate(rawPath);
      if (!cleaned) return;
      try {
        const res = await apiFetch('/api/v1/artifacts/content-by-path', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            workspace_id: activeWorkspaceId || 'default',
            file_path: cleaned,
          }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          showFloatingToast(data?.detail || `预览文件失败: ${cleaned}`, 'error', 4500);
          return;
        }
        if (data.canvas_type === 'image' && data.raw_url) {
          const token = await getAccessToken();
          const finalUrl = token
            ? `${data.raw_url}${data.raw_url.includes('?') ? '&' : '?'}token=${encodeURIComponent(token)}`
            : data.raw_url;
          handleOpenCanvas(finalUrl, 'image', data.file_name || '图片预览');
          return;
        }
        handleOpenCanvas(
          data.content || '',
          data.canvas_type || 'code',
          data.file_name || cleaned
        );
      } catch (e: any) {
        showFloatingToast(e?.message || `读取预览失败: ${cleaned}`, 'error', 4500);
      }
    },
    [activeWorkspaceId, showFloatingToast]
  );

  // 稳定抽屉与模态框的关闭/刷新回调引用，避免 3 秒状态轮询引发子组件不必要的 Effect 重跑
  const handleCloseCanvas = useCallback(() => setCanvasState((prev) => ({ ...prev, isOpen: false })), []);
  const handleCloseActionDrawer = useCallback(() => setIsActionDrawerOpen(false), []);
  const handleCloseSearch = useCallback(() => setIsSearchOpen(false), []);
  const handleCloseAccount = useCallback(() => setIsAccountOpen(false), []);
  const handleCloseSync = useCallback(() => setIsSyncOpen(false), []);
  const handleCloseSettings = useCallback(() => setIsSettingsOpen(false), []);
  const handleCloseMemoryHub = useCallback(() => setIsMemoryHubOpen(false), []);
  const handleCloseSkillPicker = useCallback(() => setIsSkillPickerOpen(false), []);
  const handleCloseSopDrawer = useCallback(() => setSelectedSopSkill(null), []);

  const handleDisbandSwarm = useCallback(async () => {
    const targetSwarmId = activeSwarmId;
    if (targetSwarmId) {
      try {
        await apiFetch(`/api/v1/swarms/${encodeURIComponent(targetSwarmId)}/disband`, { method: 'POST' });
      } catch {}
    } else if (activeConvId) {
      try {
        await apiFetch(`/api/v1/swarms/by-session/${encodeURIComponent(activeConvId)}/disband`, { method: 'POST' });
      } catch {}
    }
    setActiveSwarmId(null);
    setActiveSwarmInfo(null);
    setActiveSwarmMembers([]);
    setActiveSwarmMessages([]);
    setSwarmMode(false);
    setIsSwarmDrawerOpen(false);
  }, [activeSwarmId, activeConvId]);

  // 稳定 Markdown AI 消息子组件回调引用，配合 React.memo 彻底隔绝外层轮询重绘
  const latestMarkdownActionsRef = useRef({
    markInquirySubmitted: handleMarkInquirySubmitted,
    sendInquiryFeedback: (
      feedback: string,
      confirmedFacts?: ConfirmedFactItem[],
      inquiryAction?: InquirySubmitAction,
      loopGoalHint?: string
    ) => {
      const action = inquiryAction || 'execute_now';
      if (action === 'execute_now' && sceneMode !== 'agent') {
        setSceneMode('agent');
        try {
          localStorage.setItem('agenthub_scene_mode', 'agent');
        } catch { }
      }
      void handleSendMessage(feedback, undefined, confirmedFacts, undefined, {
        inquiryConfirmed: true,
        inquiryAction: action,
        loopGoalOverride: loopGoalHint,
      });
    },
    fillTemplate: handleFillTemplateToInput,
    approvePlan: handleApproveAndExecutePlan,
    openCanvas: handleOpenCanvas,
    saveToWorkspace: handleSaveCodeToWorkspace,
    openGeneratedFile: handleOpenGeneratedFile,
    previewGeneratedFile: handlePreviewGeneratedFile,
  });
  latestMarkdownActionsRef.current = {
    markInquirySubmitted: handleMarkInquirySubmitted,
    sendInquiryFeedback: (
      feedback: string,
      confirmedFacts?: ConfirmedFactItem[],
      inquiryAction?: InquirySubmitAction,
      loopGoalHint?: string
    ) => {
      const action = inquiryAction || 'execute_now';
      if (action === 'execute_now' && sceneMode !== 'agent') {
        setSceneMode('agent');
        try {
          localStorage.setItem('agenthub_scene_mode', 'agent');
        } catch { }
      }
      void handleSendMessage(feedback, undefined, confirmedFacts, undefined, {
        inquiryConfirmed: true,
        inquiryAction: action,
        loopGoalOverride: loopGoalHint,
      });
    },
    fillTemplate: handleFillTemplateToInput,
    approvePlan: handleApproveAndExecutePlan,
    openCanvas: handleOpenCanvas,
    saveToWorkspace: handleSaveCodeToWorkspace,
    openGeneratedFile: handleOpenGeneratedFile,
    previewGeneratedFile: handlePreviewGeneratedFile,
  };

  const stableMarkInquirySubmitted = useCallback((key: string) => {
    latestMarkdownActionsRef.current.markInquirySubmitted(key);
  }, []);
  const stableSendInquiryFeedback = useCallback(
    (
      feedback: string,
      confirmedFacts?: ConfirmedFactItem[],
      inquiryAction?: InquirySubmitAction,
      loopGoalHint?: string
    ) => {
      latestMarkdownActionsRef.current.sendInquiryFeedback(
        feedback,
        confirmedFacts,
        inquiryAction,
        loopGoalHint
      );
    },
    []
  );
  const stableFillTemplate = useCallback((tmpl: string) => {
    latestMarkdownActionsRef.current.fillTemplate(tmpl);
  }, []);
  const stableApprovePlan = useCallback(
    (
      steps: PlanStepItem[],
      feedback: string,
      confirmedFacts?: ConfirmedFactItem[],
      loopGoalHint?: string
    ) => {
      latestMarkdownActionsRef.current.approvePlan(
        steps,
        feedback,
        confirmedFacts,
        loopGoalHint
      );
    },
    []
  );
  const stableOpenCanvas = useCallback(
    (code: string, language: string, customTitle?: string) => {
      latestMarkdownActionsRef.current.openCanvas(code, language, customTitle);
    },
    []
  );
  const stableSaveToWorkspace = useCallback((code: string, language: string) => {
    latestMarkdownActionsRef.current.saveToWorkspace(code, language);
  }, []);
  const stableOpenGeneratedFile = useCallback(
    (rawPath: string, mode: 'launch' | 'reveal') => {
      latestMarkdownActionsRef.current.openGeneratedFile(rawPath, mode);
    },
    []
  );
  const stablePreviewGeneratedFile = useCallback((rawPath: string) => {
    latestMarkdownActionsRef.current.previewGeneratedFile(rawPath);
  }, []);

  return (
    <ChatErrorBoundary mode="global">
      <div className="flex h-screen w-screen overflow-hidden bg-background text-foreground transition-colors duration-200">
      {/* 侧边栏 */}
      <Sidebar
        conversations={conversations}
        collapseSignal={sidebarAutoCollapseSignal}
        activeConvId={activeConvId}
        runningConvIds={runningConvIds}
        unreadConvIds={unreadConvIds}
        workspaces={workspaces}
        activeWorkspaceId={activeWorkspaceId}
        activeNavHub={activeNavHub}
        statusPill={statusPill}
        pendingProposalCount={pendingActionCount}
        onSelectNavHub={(hub) => setActiveNavHub(hub)}
        onOpenCloudWiki={() => setActiveNavHub('llmwiki')}
        onSelectWorkspace={(wsId) => {
          if (wsId !== activeWorkspaceId && ideHasDirtyTabs) {
            const ok = window.confirm(
              'IDE 编辑器中有未保存的文件修改，切换工作区将清空当前标签页，是否继续？'
            );
            if (!ok) return;
          }
          if (activeConvIdRef.current) {
            convMessagesCacheRef.current.set(activeConvIdRef.current, messages);
            convLoopCacheRef.current.set(activeConvIdRef.current, activeLoop);
          }
          lastStreamFactRefsRef.current = null;
          lastStreamErrorNoticeRef.current = null;
          lastActiveLoopSigRef.current = 'null';
          activeConvIdRef.current = null;
          setActiveWorkspaceId(wsId);
          setActiveConvId(null);
          setActiveLoop(null);
          setMessages([]);
          setIsStreaming(false);
          isStreamingRef.current = false;
        }}
        onRefreshWorkspaces={fetchWorkspaces}
        onMoveConvWorkspace={async (convId, targetWsId) => {
          await apiFetch(`/api/v1/conversations/${convId}`, {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ workspace_id: targetWsId }),
          });
          fetchConversations();
        }}
        onSelectConv={(id) => {
          markConvUnread(id, false);
          switchConversation(id);
        }}
        onNewChat={(targetWsId) => {
          if (targetWsId && targetWsId !== activeWorkspaceId) {
            setActiveWorkspaceId(targetWsId);
          }
          switchConversation(null);
        }}
        onDeleteConv={async (id) => {
          if (activeStreamsMapRef.current.has(id)) {
            const meta = activeStreamsMapRef.current.get(id);
            meta?.controller.abort();
            activeStreamsMapRef.current.delete(id);
            try {
              await apiFetch('/api/v1/chat/stop', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ conversation_id: id }),
              });
            } catch { }
          }
          convMessagesCacheRef.current.delete(id);
          convLoopCacheRef.current.delete(id);
          await apiFetch('/api/v1/conversations/' + id, { method: 'DELETE' });
          fetchConversations();
          if (activeConvId === id) {
            switchConversation(null);
          }
        }}
        onTogglePin={async (id, isPinned) => {
          await apiFetch('/api/v1/conversations/' + id, {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ is_pinned: isPinned }),
          });
          fetchConversations();
        }}
        onRenameConv={async (id, newTitle) => {
          await apiFetch('/api/v1/conversations/' + id, {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ title: newTitle }),
          });
          fetchConversations();
        }}
        onOpenSearch={() => setIsSearchOpen(true)}
        onOpenMemoryHub={() => {
          setActiveNavHub('memory');
        }}
        onOpenAccounts={() => setIsAccountOpen(true)}
        onOpenSync={() => setIsSyncOpen(true)}
        onOpenSettings={() => {
          setSettingsInitialTab('models');
          setIsSettingsOpen(true);
        }}
        onOpenTokenStats={() => setIsTokenStatsModalOpen(true)}
        onOpenSystemMonitor={() => setIsActionDrawerOpen((prev) => !prev)}
        hasUpdate={Boolean(updateState?.has_update)}
        latestVersion={updateState?.latest_version}
        onOpenUpdateModal={() => setIsUpdateModalOpen(true)}
        onCleanupDuplicates={async () => {
          await apiFetch('/api/v1/conversations/cleanup-duplicates', { method: 'POST' });
          fetchConversations();
        }}
      />

      {/* 主对话区（支持全域文件拖拽放置上传） */}
      <main
        onDragEnter={handleMainDragEnter}
        onDragOver={handleMainDragOver}
        onDragLeave={handleMainDragLeave}
        onDrop={handleMainDrop}
        className="flex-1 flex flex-col h-full overflow-hidden relative"
      >
        {/* 拖拽放置上传视觉遮罩（实心背景+毛玻璃双主题适配，彻底隔绝底层文字透出） */}
        {activeNavHub === 'chat' && isDraggingFiles && (
          <div className="pointer-events-none absolute inset-0 z-40 flex items-center justify-center p-6 bg-white/85 dark:bg-[#0d1117]/85 backdrop-blur-md animate-fade-in">
            <div className="w-full max-w-xl rounded-3xl border-2 border-dashed border-sky-500/75 dark:border-sky-400/70 bg-white dark:bg-[#161b22] px-8 py-10 flex flex-col items-center text-center shadow-2xl">
              <div className="w-14 h-14 rounded-2xl bg-sky-500/12 dark:bg-sky-400/15 border border-sky-500/30 dark:border-sky-400/30 flex items-center justify-center mb-4">
                <UploadCloud className="w-7 h-7 text-sky-600 dark:text-sky-400 animate-bounce" />
              </div>
              <div className="text-base font-bold text-slate-900 dark:text-zinc-100 mb-1.5">
                松手即可放置上传附件
              </div>
              <div className="text-xs text-slate-500 dark:text-zinc-400 leading-relaxed mb-4">
                不支持的格式、压缩包、可执行程序或超限文件将自动拦截并说明原因
              </div>
              <div className="flex flex-wrap items-center justify-center gap-2 text-[11px]">
                <span className="px-2.5 py-1 rounded-full bg-slate-100 dark:bg-zinc-800/80 border border-slate-200 dark:border-zinc-700 text-slate-700 dark:text-zinc-200">
                  图片 PNG/JPG/WebP/GIF ≤ {attachmentLimits.image_mb} MB
                </span>
                <span className="px-2.5 py-1 rounded-full bg-slate-100 dark:bg-zinc-800/80 border border-slate-200 dark:border-zinc-700 text-slate-700 dark:text-zinc-200">
                  文档 PDF (≤ {attachmentLimits.pdf_mb} MB) · Word/Excel/PPT (≤ {attachmentLimits.office_mb} MB)
                </span>
                <span className="px-2.5 py-1 rounded-full bg-slate-100 dark:bg-zinc-800/80 border border-slate-200 dark:border-zinc-700 text-slate-700 dark:text-zinc-200">
                  TXT/MD/CSV/JSON/代码 ≤ {attachmentLimits.text_mb} MB · 最多 {attachmentLimits.max_files_per_message} 个
                </span>
              </div>
            </div>
          </div>
        )}
        {/* 顶部极简导航栏 (h-12 去底框融入主背景) */}
        <header className="h-12 py-1.5 px-4 md:px-6 flex items-center justify-between bg-background z-10 select-none">
          {(() => {
            const activeWs = workspaces.find((w) => w.id === activeWorkspaceId);
            const activeConvObj = conversations.find((c) => c.id === activeConvId);
            const parentConvObj = activeConvObj?.parent_conversation_id
              ? conversations.find((c) => c.id === activeConvObj.parent_conversation_id)
              : undefined;

            return (
              <div className="flex items-center space-x-2 min-w-0 flex-1 pr-3">
                <div className="inline-flex items-center space-x-1.5 px-2 py-0.5 rounded-lg bg-surface-200/70 border border-border/70 text-[11px] text-muted-foreground shrink-0">
                  {activeWs?.type === 'physical' ? (
                    <FolderGit2 className="w-3 h-3 text-emerald-600 dark:text-emerald-500" />
                  ) : (
                    <Box className="w-3 h-3 text-sky-600 dark:text-sky-400" />
                  )}
                  <span className="max-w-[140px] truncate font-medium text-foreground/90">
                    {activeWs?.name || '默认工作区'}
                  </span>
                </div>

                {activeConvObj && (
                  <>
                    <span className="text-muted-foreground/50 text-xs">/</span>
                    <span className="text-xs font-semibold text-foreground truncate max-w-[260px]" title={activeConvObj.title}>
                      {activeConvObj.title}
                    </span>
                  </>
                )}

                {activeConvObj?.parent_conversation_id && (
                  <button
                    type="button"
                    onClick={() => {
                      const pid = activeConvObj.parent_conversation_id;
                      if (!pid) return;
                      switchConversation(pid);
                    }}
                    className="inline-flex items-center space-x-1 px-2 py-0.5 rounded-full bg-emerald-500/10 hover:bg-emerald-500/20 border border-emerald-500/30 text-[11px] text-emerald-600 dark:text-emerald-400 transition-colors shrink-0"
                    title={`点击返回父会话：${parentConvObj?.title || activeConvObj.parent_conversation_id}`}
                  >
                    <GitBranch className="w-3 h-3" />
                    <span className="max-w-[140px] truncate">
                      源自: {parentConvObj?.title || '主干会话'}
                    </span>
                    <ArrowUpRight className="w-3 h-3" />
                  </button>
                )}
              </div>
            );
          })()}

          <div className="flex items-center space-x-1.5 shrink-0">
            {updateState?.has_update && (
              <button
                type="button"
                onClick={() => setIsUpdateModalOpen(true)}
                className="flex items-center space-x-1.5 px-2.5 py-1 rounded-lg bg-emerald-500/15 hover:bg-emerald-500/25 border border-emerald-500/35 text-[11px] font-semibold text-emerald-700 dark:text-emerald-300 transition-colors animate-fade-in"
                title={`点击查看 v${updateState.latest_version} 升级日志与升级`}
              >
                <Sparkles className="w-3 h-3 text-emerald-500 shrink-0" />
                <span>
                  {updateState.status === 'downloading'
                    ? `下载更新 ${Math.round(updateState.progress_percent || 0)}%`
                    : updateState.status === 'downloaded'
                    ? `重启升级 v${updateState.latest_version}`
                    : `发现新版本 v${updateState.latest_version}`}
                </span>
              </button>
            )}

            {/* 已完成 LOOP 任务的极简状态徽标（点击展开领航舱清单与 Skill 沉淀） */}
            {activeConvId &&
              activeLoop &&
              activeLoop.conversation_id === activeConvId &&
              activeLoop.loop_status === 'completed' &&
              messages.length > 0 && (
                <button
                  type="button"
                  onClick={() => setIsLoopHudExpanded((prev) => !prev)}
                  className={`flex items-center space-x-1.5 px-2.5 py-1 rounded-full text-[11px] transition-colors ${
                    isLoopHudExpanded
                      ? 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-300 font-medium'
                      : 'bg-surface-100 text-muted-foreground hover:text-foreground'
                  }`}
                  title="点击展开/收起 LOOP 领航舱清单与 Skill 沉淀入口"
                >
                  <span className="w-1.5 h-1.5 rounded-full bg-emerald-500" />
                  <span>LOOP 已交付</span>
                </button>
              )}

            {/* IDE 代码工作台模式切换按钮 */}
            <button
              type="button"
              onClick={() => {
                setActiveNavHub('chat');
                setIsIdeMode((v) => {
                  const next = !v;
                  if (next && sceneMode !== 'agent') {
                    void handleSwitchSceneMode('agent');
                  }
                  return next;
                });
              }}
              className={`flex items-center space-x-1 px-2.5 py-1 rounded-lg text-xs transition-all ${
                isIdeMode && activeNavHub === 'chat'
                  ? 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400 font-medium border border-emerald-500/30'
                  : 'text-muted-foreground hover:text-foreground hover:bg-surface-200/70'
              }`}
              title="切换 IDE 代码编辑工作台（左侧文件树 + 中间编辑器 + 右侧 Agent）"
            >
              <FolderGit2 className="w-3.5 h-3.5" />
              <span className="text-[12px]">IDE 模式</span>
            </button>

            {/* Canvas 画布极简入口 */}
            <button
              onClick={() => setCanvasState((prev) => ({ ...prev, isOpen: !prev.isOpen }))}
              className={`flex items-center space-x-1 px-2.5 py-1 rounded-lg text-xs transition-all ${canvasState.isOpen
                  ? 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400 font-medium'
                  : 'text-muted-foreground hover:text-foreground hover:bg-surface-200/70'
                }`}
              title="呼出/隐藏 Canvas 画布"
            >
              <PanelRight className="w-3.5 h-3.5" />
              <span className="text-[12px]">画布</span>
            </button>

            {/* 开发者调试视图开关 */}
            <button
              type="button"
              onClick={toggleDevDebug}
              className={`flex items-center space-x-1 px-2.5 py-1 rounded-md text-xs transition-colors ${
                isDevDebug
                  ? 'bg-blue-500/15 text-blue-600 dark:text-blue-400 font-medium'
                  : 'text-muted-foreground hover:text-foreground hover:bg-surface-200/70'
              }`}
              title="切换是否显示检索得分、切片 ID 等底层开发者调试信息"
            >
              <Code2 className="w-3.5 h-3.5" strokeWidth={1.75} />
              <span className="text-[12px]">调试视图</span>
            </button>
          </div>
        </header>

        {/* 核心主枢纽视图路由 (智能体专家 / 库 / 已安排 / 技能与应用) */}
        {activeNavHub === 'agents' && (
          <AgentsView
            workspace={workspaces.find((w) => w.id === activeWorkspaceId)}
            availableModels={availableModels}
            currentModel={currentModel}
            onLaunchSandboxChat={handleLaunchAgentSandbox}
          />
        )}

        {activeNavHub === 'library' && (
          <LibraryView
            workspace={workspaces.find((w) => w.id === activeWorkspaceId)}
            onOpenCanvas={(title, content, type) => handleOpenCanvas(content, type, title)}
            onOpenCloudWiki={() => setActiveNavHub('llmwiki')}
          />
        )}

        {activeNavHub === 'scheduled' && (
          <ScheduledView
            workspace={workspaces.find((w) => w.id === activeWorkspaceId)}
          />
        )}

        {activeNavHub === 'skills' && (
          <SkillsView
            workspace={workspaces.find((w) => w.id === activeWorkspaceId)}
          />
        )}

        {activeNavHub === 'memory' && (
          <MemoryHubView
            workspaceId={activeWorkspaceId}
          />
        )}

        {activeNavHub === 'llmwiki' && (
          <LLMWikiView
            workspace={workspaces.find((w) => w.id === activeWorkspaceId)}
            onOpenChat={() => setActiveNavHub('chat')}
          />
        )}

        {activeNavHub === 'market' && <CapabilityMarketView />}

        {activeNavHub === 'chat' && (
          <IdeWorkspaceShell
            isIdeMode={isIdeMode}
            workspaceId={activeWorkspaceId}
            workspaceName={workspaces.find((w) => w.id === activeWorkspaceId)?.name}
            workspaces={workspaces}
            externalChangedPaths={ideExternalChanges}
            externalChangeSeq={ideExternalChangeSeq}
            openFileRequest={ideOpenFileRequest}
            onSelectWorkspace={(wsId) => {
              if (wsId !== activeWorkspaceId && ideHasDirtyTabs) {
                const ok = window.confirm(
                  'IDE 编辑器中有未保存的文件修改，切换工作区将清空当前标签页，是否继续？'
                );
                if (!ok) return;
              }
              if (activeConvIdRef.current) {
                convMessagesCacheRef.current.set(activeConvIdRef.current, messages);
                convLoopCacheRef.current.set(activeConvIdRef.current, activeLoop);
              }
              lastStreamFactRefsRef.current = null;
              lastStreamErrorNoticeRef.current = null;
              lastActiveLoopSigRef.current = 'null';
              activeConvIdRef.current = null;
              setActiveWorkspaceId(wsId);
              setActiveConvId(null);
              setActiveLoop(null);
              setMessages([]);
              setIsStreaming(false);
              isStreamingRef.current = false;
            }}
            onWorkspaceMounted={async (newWsId) => {
              await fetchWorkspaces();
              setActiveWorkspaceId(newWsId);
              setActiveConvId(null);
              setActiveLoop(null);
              setMessages([]);
            }}
            onDirtyStateChange={setIdeHasDirtyTabs}
            onIdeContextChange={(ctx) => {
              ideContextRef.current = ctx;
            }}
            onSendSelectionToAgent={handleSendIdeSelectionToAgent}
            onToast={(msg, tp) => showFloatingToast(msg, tp || 'info', 2600)}
          >
            {/* 顶部长程任务领航舱 (Loop HUD)：运行中或等待审批时展示；完成后默认收起至顶栏徽标防遮挡正文 */}
            {activeConvId &&
              activeLoop &&
              activeLoop.conversation_id === activeConvId &&
              activeLoop.loop_status !== 'idle' &&
              (activeLoop.loop_status !== 'completed' || isLoopHudExpanded) &&
              messages.length > 0 && (
                <div className={isIdeMode ? 'px-3 pt-2' : 'px-4 md:px-12 lg:px-24 pt-3'}>
                  <LoopHUD
                    loop={activeLoop}
                    onRefresh={fetchActiveLoop}
                    onResumeRun={() => {
                      if (!isStreamingRef.current) {
                        void handleSendMessage(
                          '请从上方已暂停的断点继续完成尚未完成的任务，避免重复已完成步骤。'
                        );
                      }
                    }}
                  />
                </div>
              )}

            {/* 顶部置顶任务草稿纸条 (Sticky Scratchpad Bar)：仅当 workingMemory 非空时显示 */}
            {workingMemory && Object.keys(workingMemory).length > 0 && (
              <div className="px-4 md:px-12 lg:px-24 py-2 border-b border-amber-500/25 bg-amber-500/5 flex items-center justify-between text-xs animate-fade-in">
                <div className="flex items-center space-x-2 min-w-0 flex-1">
                  <ClipboardList className="w-3.5 h-3.5 text-amber-500 shrink-0" />
                  <span className="font-semibold text-amber-600 dark:text-amber-400 shrink-0">
                    当前任务草稿:
                  </span>
                  <span className="text-foreground truncate font-mono text-[11px]">
                    {workingMemory.goal ? `[目标: ${workingMemory.goal}] ` : ''}
                    {workingMemory.notes ? JSON.stringify(workingMemory.notes) : JSON.stringify(workingMemory)}
                  </span>
                </div>
                <button
                  type="button"
                  onClick={handleClearScratchpad}
                  className="ml-3 px-2 py-0.5 rounded bg-amber-500/15 hover:bg-amber-500/25 text-amber-700 dark:text-amber-300 text-[11px] font-medium shrink-0 transition-colors"
                  title="任务已结束？一键重置清空工作草稿纸"
                >
                  清空草稿
                </button>
              </div>
            )}

            {/* 聊天气泡列表 / 欢迎卡片（带左侧时间轴微缩导航轨） */}
            <div className="relative flex-1 flex flex-col min-h-0 overflow-hidden">
              <SessionTimelineRail messages={messages} containerRef={messagesContainerRef} />
              <div
                ref={messagesContainerRef}
                onScroll={(e) => {
                  const el = e.currentTarget;
                  const distFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
                  setShowScrollToBottomBtn(distFromBottom > 140);
                }}
                className="flex-1 overflow-y-auto px-4 md:px-10 py-6"
              >
                <div className="max-w-[800px] mx-auto w-full space-y-6">
                {messages.length === 0 ? (
                  <PromptStarterCards
                    workspace={workspaces.find((w) => w.id === activeWorkspaceId)}
                    onSelectPrompt={(text) => handleSendMessage(text)}
                  />
                ) : (
                  groupMessagesByTurn(messages, hasInteractiveInquiryBlock).map((turn, index, turnList) => {
                    const isUser = turn.role === 'user' && Boolean(turn.userMessage);
                    const allTurnMessages = isUser
                      ? [turn.userMessage!]
                      : [...turn.processMessages, ...(turn.finalMessage ? [turn.finalMessage] : [])];
                    const msg = isUser
                      ? turn.userMessage!
                      : (turn.finalMessage || turn.processMessages[turn.processMessages.length - 1]);
                    if (!msg) return null;

                    const isCurrentStreamingMsg = isStreaming && index === turnList.length - 1;
                    const isInteractiveCard = !isUser && hasInteractiveInquiryBlock(msg.content || '');
                    const isProcessStep = !isUser && !turn.finalMessage;
                    const isContinuousProcessStep = false;
                    const msgKey = turn.stableKey;
                    const isSearchHighlighted = allTurnMessages.some(
                      (m) => Boolean(m.id && highlightedMessageId === m.id)
                    );
                    const aggregatedThinking = allTurnMessages
                      .map((m) => m.thinking)
                      .filter(Boolean)
                      .join('\n\n---\n\n');
                    const aggregatedToolEvents = allTurnMessages.flatMap((m) => m.tool_events || []);
                    const aggregatedFactRefs = allTurnMessages.flatMap((m) => m.fact_refs || []);
                    const lastFollowupMsg = [...allTurnMessages]
                      .reverse()
                      .find((m) => m.suggestedFollowups && m.suggestedFollowups.length > 0);
                    const aggregatedFollowups = lastFollowupMsg?.suggestedFollowups || [];
                    const aggregatedClarificationHint = lastFollowupMsg?.clarificationHint || msg.clarificationHint || '';
                    const aggregatedFollowupSuggestions =
                      [...allTurnMessages]
                        .reverse()
                        .find((m) => m.followup_suggestions && m.followup_suggestions.length > 0)
                        ?.followup_suggestions || msg.followup_suggestions;
                    const aggregatedMemoryRefs = allTurnMessages.flatMap((m) => m.memory_refs || []);
                    return (
                      <div
                        key={turn.stableKey}
                        id={msg.id ? `chat-msg-${msg.id}` : `chat-msg-${msgKey}`}
                        data-message-id={msg.id ? String(msg.id) : msgKey}
                        className={`flex flex-col group transition-all duration-200 space-y-2.5 ${
                          isUser ? 'items-end' : 'items-start'
                        } ${
                          isSearchHighlighted
                            ? 'ring-2 ring-emerald-500/70 bg-emerald-500/5 rounded-2xl p-2 -m-2'
                            : ''
                        }`}
                      >
                      {/* 发言角色标志：连续过程步骤中隐藏重复的头像与角色头，仅在过程起点与交付答复展示 */}
                      {(!isContinuousProcessStep || isUser) && (
                        <div
                          className={`flex items-center space-x-2 px-1 ${
                            isProcessStep ? 'text-[11px] text-muted-foreground/70' : 'text-xs text-muted-foreground'
                          }`}
                        >
                          {isUser ? (
                            <span className="font-semibold text-foreground">您</span>
                          ) : (
                            <div className="flex items-center space-x-1.5 flex-wrap gap-y-1">
                              <Sparkles
                                className={
                                  isProcessStep
                                    ? 'w-3 h-3 text-emerald-500/70'
                                    : 'w-3.5 h-3.5 text-emerald-500'
                                }
                              />
                              {(() => {
                                const rawModel = msg.downgrade_info?.current_model || msg.model_name || currentModel || '';
                                const isGemini = rawModel.toLowerCase().includes('gemini');
                                const modelDisplayName = isGemini ? `Gemini (${rawModel})` : (rawModel || 'AI Assistant');
                                return (
                                  <span
                                    className={
                                      isProcessStep
                                        ? 'font-medium text-muted-foreground/80'
                                        : 'font-bold text-foreground'
                                    }
                                  >
                                    {modelDisplayName}
                                  </span>
                                );
                              })()}
                              {/* 彻底移除误导性的 过程思考 徽标 */}
                              {msg.downgrade_info && (
                                <span className="text-[10px] px-1.5 py-0.5 rounded-full bg-amber-500/15 text-amber-700 dark:text-amber-300 border border-amber-500/30 font-medium flex items-center space-x-1">
                                  <AlertTriangle className="w-2.5 h-2.5 text-amber-500" />
                                  <span>已自动降级</span>
                                </span>
                              )}
                              {msg.executed_by_account && msg.downgrade_info && (
                                <span
                                  className={`text-[10px] px-1.5 py-0.5 rounded font-mono ${
                                    isProcessStep
                                      ? 'bg-surface-200/45 border border-border/45 text-muted-foreground/60'
                                      : 'bg-surface-200 border border-border'
                                  }`}
                                >
                                  调度: {msg.executed_by_account}
                                </span>
                              )}
                              {(msg.agent_name || msg.agent_id) && (
                                <span className="inline-flex items-center space-x-1 text-[10px] px-2 py-0.5 rounded-full bg-violet-500/15 text-violet-600 dark:text-violet-300 border border-violet-500/30 font-medium">
                                  <Bot className="w-3 h-3 shrink-0" />
                                  <span>{msg.agent_name || msg.agent_id}</span>
                                </span>
                              )}
                              {(msg.swarm_id || msg.swarm_summary) && (
                                <div className="inline-flex items-center space-x-1">
                                  <button
                                    type="button"
                                    onClick={() => {
                                      const sid = msg.swarm_summary?.swarm_id || msg.swarm_id || null;
                                      if (sid) setActiveSwarmId(sid);
                                      setIsSwarmDrawerOpen(true);
                                    }}
                                    className="inline-flex items-center space-x-1.5 text-[10px] px-2 py-0.5 rounded-full bg-emerald-500/12 hover:bg-emerald-500/20 text-emerald-600 dark:text-emerald-300 border border-emerald-500/30 font-medium transition-colors"
                                    title="点击打开实时蜂群协作看板"
                                  >
                                    <Users className="w-3 h-3 shrink-0" />
                                    <span>
                                      蜂群看板
                                      {msg.swarm_summary?.status ? ` · ${msg.swarm_summary.status}` : ''}
                                      {typeof msg.swarm_summary?.member_count === 'number'
                                        ? ` (${msg.swarm_summary.member_count}节点)`
                                        : ''}
                                    </span>
                                  </button>
                                  {activeSwarmId && (
                                    <button
                                      type="button"
                                      onClick={() => void handleDisbandSwarm()}
                                      className="p-0.5 rounded text-muted-foreground hover:text-rose-500 hover:bg-surface-200 transition-colors"
                                      title="一键解散当前蜂群"
                                    >
                                      <X className="w-3 h-3" />
                                    </button>
                                  )}
                                </div>
                              )}
                            </div>
                          )}
                        </div>
                      )}

                      {/* 模型自动降级提示横幅 */}
                      {!isUser && msg.downgrade_info && (
                        <div className="flex items-start space-x-2.5 px-3.5 py-2 rounded-xl bg-amber-500/10 border border-amber-500/30 text-amber-800 dark:text-amber-200 text-xs animate-fade-in shadow-xs max-w-[88%] md:max-w-[82%]">
                          <AlertTriangle className="w-4 h-4 text-amber-500 shrink-0 mt-0.5" />
                          <div className="flex-1 leading-snug">
                            <span className="font-bold text-amber-700 dark:text-amber-300 mr-1.5">[模型自动降级通知]:</span>
                            <span>
                              原模型 <code className="font-mono bg-amber-500/20 px-1.5 py-0.5 rounded text-[11px] font-semibold">{msg.downgrade_info.original_model}</code> 响应受限或配额耗尽，系统已自动无缝降级切换至高可用模型 <code className="font-mono bg-emerald-500/20 text-emerald-800 dark:text-emerald-300 px-1.5 py-0.5 rounded text-[11px] font-bold">{msg.downgrade_info.current_model}</code> 继续生成。右侧模型选择器已自动同步跳至该模型！
                            </span>
                          </div>
                        </div>
                      )}

                      {/* 步数自适应扩展与深度自愈横幅 */}
                      {!isUser && msg.step_extend_info && (
                        <div className="flex items-start space-x-2.5 px-3.5 py-2 rounded-xl bg-indigo-500/10 border border-indigo-500/30 text-indigo-800 dark:text-indigo-200 text-xs animate-fade-in shadow-xs max-w-[88%] md:max-w-[82%]">
                          <Sparkles className="w-4 h-4 text-indigo-600 dark:text-indigo-400 shrink-0 mt-0.5 animate-pulse" />
                          <div className="flex-1 leading-snug">
                            <span className="font-bold text-indigo-600 dark:text-indigo-300 mr-1.5">[自主推演与动态扩展]:</span>
                            <span>{msg.step_extend_info.message}</span>
                          </div>
                        </div>
                      )}

                      {/* 思考过程展开收起卡片（Turn 级聚合） */}
                      {!isUser && aggregatedThinking && (
                        <ThinkingBlock content={aggregatedThinking} isStreaming={isCurrentStreamingMsg} />
                      )}

                      {/* 过程步骤胶囊（Gemini 式置于 AI 正文上方，去框化单行触发，不打断底部操作栏） */}
                      {!isUser && aggregatedToolEvents.length > 0 && (
                        <InlineToolCard
                          events={aggregatedToolEvents}
                          onApprove={handleApproveToolCall}
                          debugMode={isDevDebug}
                          mode="process_only"
                        />
                      )}

                      {/* 确定性事实视图与长期记忆引用溯源微提示（低饱和度极简胶囊） */}
                      {!isUser && (aggregatedFactRefs.length > 0 || aggregatedMemoryRefs.length > 0) && (
                        <div className="flex flex-wrap items-center gap-1.5">
                          {aggregatedFactRefs.length > 0 && (
                            <button
                              type="button"
                              onClick={() => {
                                setMemoryHubInitialTab('facts');
                                setIsMemoryHubOpen(true);
                              }}
                              className="inline-flex items-center space-x-1 px-2 py-0.5 rounded-md bg-slate-100/80 hover:bg-slate-200/70 dark:bg-zinc-800/60 dark:hover:bg-zinc-800 border border-slate-200/70 dark:border-zinc-700/50 text-[11px] text-slate-500 dark:text-zinc-400 transition-colors"
                              title={aggregatedFactRefs.map((f) => `• [${f.scope === 'global' ? '全局' : '工作区'}] ${f.fact_key} = ${f.fact_value}`).join('\n')}
                            >
                              <span>已激活 {aggregatedFactRefs.length} 项工作区事实</span>
                            </button>
                          )}
                          {aggregatedMemoryRefs.length > 0 && (
                            <button
                              type="button"
                              onClick={() => {
                                setMemoryHubInitialTab('memories');
                                setIsMemoryHubOpen(true);
                              }}
                              className="inline-flex items-center space-x-1 px-2 py-0.5 rounded-md bg-slate-100/80 hover:bg-slate-200/70 dark:bg-zinc-800/60 dark:hover:bg-zinc-800 border border-slate-200/70 dark:border-zinc-700/50 text-[11px] text-slate-500 dark:text-zinc-400 transition-colors"
                              title={aggregatedMemoryRefs.map((m) => `• ${m.content}`).join('\n')}
                            >
                              <Brain className="w-3 h-3 text-slate-400 dark:text-zinc-500" />
                              <span>已引用 {aggregatedMemoryRefs.length} 条长期偏好</span>
                            </button>
                          )}
                        </div>
                      )}

                      {/* 若最后一条助手消息无正文且 Loop 已暂停（例如中断或达到断点），展示清晰的可恢复状态提示 */}
                      {!isUser &&
                        !isCurrentStreamingMsg &&
                        index === messages.length - 1 &&
                        !(msg.content || '').trim() &&
                        activeLoop?.loop_status === 'paused' && (
                          <div className="max-w-[92%] md:max-w-[85%] my-1.5 px-3.5 py-2.5 rounded-xl border border-amber-500/30 bg-amber-500/10 text-amber-800 dark:text-amber-200 text-xs flex items-center justify-between gap-3">
                            <span>
                              ⏸️ 任务已暂停在轮次 {activeLoop.current_iteration} / {activeLoop.max_iterations}，当前已完成上方检索与工具步骤。可点击顶部「继续」从断点续跑，或直接发送新指令。
                            </span>
                          </div>
                        )}

                      {/* 消息正文主体：
                          1. 过程步骤（isProcessStep）：去除沉重黑边框与多余二级折叠，作为极简流水旁白点阵呈现
                          2. 正式交付回复与用户消息：保留标准卡片气泡与完整排版
                      */}
                      {(isUser || msg.content || (isCurrentStreamingMsg && (!msg.tool_events || msg.tool_events.length === 0))) && (
                        (() => {
                          const rawTrimmed = (msg.content || '').trim();

                          // 过程步骤分支：轻量无边框自然呈现，保留标准 Markdown 结构与代码块，杜绝强拆散落段落
                          if (isProcessStep) {
                            if (!rawTrimmed) return null;
                            return (
                              <div className="max-w-[94%] md:max-w-[88%] text-[12.5px] text-foreground/85 py-0.5 px-1">
                                <ChatErrorBoundary mode="inline" fallbackText={rawTrimmed}>
                                  <AssistantMarkdownMessage
                                    content={rawTrimmed}
                                    isStreaming={isCurrentStreamingMsg}
                                    muted={true}
                                    inquiryKey={'proc_' + String(msg.id ?? index)}
                                    isInquirySubmitted={false}
                                    isExecutionContext={sceneMode === 'agent'}
                                    onMarkInquirySubmitted={stableMarkInquirySubmitted}
                                    onSendInquiryFeedback={stableSendInquiryFeedback}
                                    onFillTemplate={stableFillTemplate}
                                    onApprovePlan={stableApprovePlan}
                                    onOpenCanvas={stableOpenCanvas}
                                    onSaveToWorkspace={stableSaveToWorkspace}
                                    onOpenGeneratedFile={stableOpenGeneratedFile}
                                    onPreviewGeneratedFile={stablePreviewGeneratedFile}
                                    getVerifiedFile={getVerifiedFile}
                                  />
                                </ChatErrorBoundary>
                              </div>
                            );
                          }

                          // 正式答复与用户发言（AI 回复去框化平铺，对齐 Gemini 极简阅读体验）
                          return (
                            <div
                              className={`max-w-[92%] md:max-w-[85%] break-anywhere gemini-msg-enter ${
                                isUser
                                  ? 'rounded-2xl px-4 py-2.5 text-[14px] leading-[1.68] shadow-2xs bg-slate-100 dark:bg-[#1e242c] text-slate-900 dark:text-zinc-100 border border-slate-200/80 dark:border-zinc-700/50 rounded-tr-sm'
                                  : 'py-1 text-[14.5px] leading-[1.72] text-foreground'
                              }`}
                            >
                          {isUser ? (
                            (() => {
                              const { cleanContent: userBody, parsedAttachments } = parseMessageAttachments(msg.content);
                              return (
                                <div className="text-slate-900 dark:text-zinc-100 break-anywhere space-y-2.5">
                                  {userBody && (
                                    <ReactMarkdown
                                      remarkPlugins={CHAT_REMARK_PLUGINS}
                                      rehypePlugins={CHAT_REHYPE_PLUGINS}
                                      components={{
                                        img({ node, src, alt, ...props }: any) {
                                          if (!src) return null;
                                          return (
                                            <span className="block my-2">
                                              <img
                                                src={src}
                                                alt={alt || '附带图片'}
                                                className="rounded-xl border border-emerald-500/20 max-w-full h-auto object-cover max-h-[360px] cursor-pointer shadow-md hover:opacity-95 transition-opacity"
                                                onClick={() => handleOpenCanvas(src, 'image', alt ? `附带图片: ${alt}` : '上传图片原图预览')}
                                                {...props}
                                              />
                                              {alt && (
                                                <span className="block text-[11px] text-emerald-700 dark:text-emerald-300 mt-1 opacity-80">
                                                  {alt}
                                                </span>
                                              )}
                                            </span>
                                          );
                                        },
                                      }}
                                    >
                                      {normalizeMathMarkdown(userBody)}
                                    </ReactMarkdown>
                                  )}

                                  {parsedAttachments.length > 0 && (
                                    <div className="flex flex-col gap-2 pt-1">
                                      {parsedAttachments.map((att, attIdx) => {
                                        const isImg =
                                          att.category === 'image' ||
                                          Boolean(att.mime_type && att.mime_type.startsWith('image/'));
                                        if (isImg && att.url) {
                                          return (
                                            <div key={attIdx} className="block">
                                              <img
                                                src={att.url}
                                                alt={att.name}
                                                className="rounded-xl border border-emerald-500/25 max-w-full h-auto object-cover max-h-[320px] cursor-pointer shadow-md hover:opacity-95 transition-opacity"
                                                onClick={() =>
                                                  handleOpenCanvas(att.url || '', 'image', `附带图片: ${att.name}`)
                                                }
                                              />
                                              <div className="text-[11px] text-emerald-800 dark:text-emerald-300 mt-1 opacity-80 flex items-center gap-1.5">
                                                <span>{att.name}</span>
                                                {att.size_str && <span>· {att.size_str}</span>}
                                              </div>
                                            </div>
                                          );
                                        }

                                        const isSheet = att.name.toLowerCase().endsWith('.xlsx');
                                        const isPdf = att.name.toLowerCase().endsWith('.pdf') || att.category === 'pdf';
                                        return (
                                          <a
                                            key={attIdx}
                                            href={att.url || '#'}
                                            target="_blank"
                                            rel="noopener noreferrer"
                                            onClick={(ev) => {
                                              if (!att.url) ev.preventDefault();
                                            }}
                                            title={
                                              att.rel_path
                                                ? `工作区沙盒路径: ${att.rel_path}${att.file_path ? `\n物理路径: ${att.file_path}` : ''}`
                                                : att.file_path
                                                  ? `本地路径: ${att.file_path}`
                                                  : att.name
                                            }
                                            className="flex items-center space-x-2.5 px-3 py-2 rounded-xl bg-emerald-500/15 hover:bg-emerald-500/20 border border-emerald-500/30 text-xs text-emerald-950 dark:text-emerald-100 transition-colors max-w-full"
                                          >
                                            {isSheet ? (
                                              <FileSpreadsheet className="w-4 h-4 text-emerald-600 dark:text-emerald-400 shrink-0" />
                                            ) : (
                                              <FileText
                                                className={`w-4 h-4 shrink-0 ${isPdf
                                                    ? 'text-rose-500 dark:text-rose-400'
                                                    : 'text-emerald-600 dark:text-emerald-400'
                                                  }`}
                                              />
                                            )}
                                            <span className="font-medium truncate">{att.name}</span>
                                            {att.size_str && (
                                              <span className="text-[11px] opacity-75 shrink-0 font-mono">
                                                {att.size_str}
                                              </span>
                                            )}
                                          </a>
                                        );
                                      })}
                                    </div>
                                  )}
                                </div>
                              );
                            })()
                          ) : (
                            (() => {
                              const msgInquiryKey = resolveMessageInquiryKey(
                                msg.content || '',
                                msg.id,
                                index
                              );
                              const isMsgInquiryLocked = computeInquiryCardLocked(
                                messages,
                                index,
                                msgInquiryKey,
                                submittedInquiryKeys
                              );
                              return (
                                <ChatErrorBoundary mode="inline" fallbackText={msg.content || ''}>
                                  <AssistantMarkdownMessage
                                    content={msg.content || ''}
                                    isStreaming={isCurrentStreamingMsg}
                                    muted={false}
                                    inquiryKey={msgInquiryKey}
                                    isInquirySubmitted={isMsgInquiryLocked}
                                    isExecutionContext={sceneMode === 'agent'}
                                    onMarkInquirySubmitted={stableMarkInquirySubmitted}
                                    onSendInquiryFeedback={stableSendInquiryFeedback}
                                    onFillTemplate={stableFillTemplate}
                                    onApprovePlan={stableApprovePlan}
                                    onOpenCanvas={stableOpenCanvas}
                                    onSaveToWorkspace={stableSaveToWorkspace}
                                    onOpenGeneratedFile={stableOpenGeneratedFile}
                                    onPreviewGeneratedFile={stablePreviewGeneratedFile}
                                    getVerifiedFile={getVerifiedFile}
                                  />
                                </ChatErrorBoundary>
                              );
                            })()
                          )}
                        </div>
                      );
                    })()
                  )}

                      {/* 用户消息气泡下方快捷操作栏：复制、编辑重新填入输入框 */}
                      {isUser && (msg.content || '').trim() && (
                        <div className="flex items-center justify-end gap-1.5 px-1 opacity-75 group-hover:opacity-100 transition-opacity">
                          <button
                            type="button"
                            onClick={() => void handleCopyUserMessage(msgKey, msg.content || '')}
                            className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] text-slate-500 hover:text-slate-800 hover:bg-slate-200/70 dark:text-zinc-400 dark:hover:text-zinc-200 dark:hover:bg-zinc-800/80 transition-colors"
                            title="复制消息文字"
                          >
                            {copiedUserMsgKey === msgKey ? (
                              <>
                                <Check className="w-3 h-3 text-emerald-500" />
                                <span className="text-emerald-600 dark:text-emerald-400">已复制</span>
                              </>
                            ) : (
                              <>
                                <Copy className="w-3 h-3" />
                                <span>复制</span>
                              </>
                            )}
                          </button>
                          <button
                            type="button"
                            onClick={() => handleEditUserMessage(msg.content || '')}
                            className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] text-slate-500 hover:text-slate-800 hover:bg-slate-200/70 dark:text-zinc-400 dark:hover:text-zinc-200 dark:hover:bg-zinc-800/80 transition-colors"
                            title="填入输入框重新编辑发送"
                          >
                            <Pencil className="w-3 h-3" />
                            <span>编辑</span>
                          </button>
                        </div>
                      )}

                      {/* 文件变更台账卡（• 已编辑 N 个文件 + ↶ 撤销修改）与 本次成果交付卡（打开 / 保存到桌面 / 资源管理器打开） */}
                      {!isUser &&
                        !isProcessStep &&
                        msg.content &&
                        !isCurrentStreamingMsg &&
                        !isInteractiveCard &&
                        (() => {
                          // 从当前轮次（上一条 user 消息之后至当前消息为止）聚合所有 write_local_file / replace_in_file 事件
                          const editedMap = new Map<string, EditedFileItem>();
                          let turnStartIdx = 0;
                          for (let k = index - 1; k >= 0; k--) {
                            if (messages[k]?.role === 'user') {
                              turnStartIdx = k + 1;
                              break;
                            }
                          }
                          const turnSlice = messages.slice(turnStartIdx, index + 1);
                          for (const tm of turnSlice) {
                            // 1) 从实时 tool_events 中提取
                            for (const ev of tm.tool_events || []) {
                              if (ev.status === 'rejected' || ev.status === 'denied') continue;
                              const isWriteTool =
                                ev.name === 'write_local_file' ||
                                ev.name === 'replace_in_file' ||
                                Boolean(ev.file_path && ev.edit_action);
                              let fp = (ev.file_path || '').trim();
                              if (!fp && ev.compressed) {
                                const m = ev.compressed.match(/`([^`]+)`/);
                                if (m && (ev.compressed.includes('落盘') || ev.compressed.includes('局部修改'))) {
                                  fp = m[1].trim();
                                }
                              }
                              if (!fp || (!isWriteTool && !ev.edit_action)) continue;
                              const fileName = fp.split(/[\\/]/).pop() || fp;
                              const prev = editedMap.get(fp);
                              editedMap.set(fp, {
                                filePath: fp,
                                fileName,
                                action:
                                  prev?.action === 'created'
                                    ? 'created'
                                    : ev.edit_action === 'created'
                                      ? 'created'
                                      : 'modified',
                                fileSize: ev.file_size ?? getVerifiedFile(fp)?.fileSize ?? prev?.fileSize,
                                editTime: ev.edit_time || getVerifiedFile(fp)?.mtime || prev?.editTime,
                                snapshotTreeHash: ev.snapshot_tree_hash || prev?.snapshotTreeHash,
                              });
                            }
                            // 2) 从历史入库 tool_calls_json 中兜底还原文件变更台账
                            if (tm.tool_calls_json && tm.tool_calls_json !== '[]') {
                              try {
                                const parsedCalls = JSON.parse(tm.tool_calls_json);
                                if (Array.isArray(parsedCalls)) {
                                  for (const tc of parsedCalls) {
                                    const fn = tc?.function?.name;
                                    if (fn !== 'write_local_file' && fn !== 'replace_in_file') continue;
                                    const rawArgs = tc?.function?.arguments;
                                    const parsedArgs =
                                      typeof rawArgs === 'string' ? JSON.parse(rawArgs || '{}') : (rawArgs || {});
                                    const fp = String(parsedArgs.file_path || parsedArgs.path || '').trim();
                                    if (!fp) continue;
                                    const fileName = fp.split(/[\\/]/).pop() || fp;
                                    const verifiedInfo = getVerifiedFile(fp);
                                    if (!editedMap.has(fp)) {
                                      editedMap.set(fp, {
                                        filePath: fp,
                                        fileName,
                                        action: fn === 'replace_in_file' ? 'modified' : 'created',
                                        fileSize: verifiedInfo?.fileSize,
                                        editTime: verifiedInfo?.mtime || undefined,
                                      });
                                    }
                                  }
                                }
                              } catch {
                                // 忽略历史 JSON 解析容错
                              }
                            }
                          }

                          const editedFiles = Array.from(editedMap.values());
                          const deliverablePaths = !isAbortedOrErrorMessage(msg.content)
                            ? extractGeneratedFilePaths(msg.content)
                            : [];
                          const verifiedMap: Record<string, any> = {};
                          const verifiedDeliverablePaths: string[] = [];
                          const seenPhysicalKeys = new Set<string>();
                          for (const fp of deliverablePaths) {
                            const info = getVerifiedFile(fp);
                            if (info?.exists === true) {
                              // 同一物理文件在正文中同时出现相对路径与绝对路径时，按规范化 relPath 严格去重
                              const dedupKey = String(info.relPath || fp)
                                .replace(/\\/g, '/')
                                .replace(/^\.\//, '')
                                .toLowerCase();
                              if (seenPhysicalKeys.has(dedupKey)) {
                                continue;
                              }
                              seenPhysicalKeys.add(dedupKey);
                              verifiedMap[fp] = info;
                              verifiedDeliverablePaths.push(fp);
                            }
                          }

                          if (editedFiles.length === 0 && verifiedDeliverablePaths.length === 0) {
                            return null;
                          }

                          return (
                            <div className="w-full max-w-[92%] md:max-w-[85%] space-y-2 animate-fade-in">
                              {editedFiles.length > 0 && (
                                <EditedFilesCard
                                  files={editedFiles}
                                  workspaceId={activeWorkspaceId}
                                  conversationId={activeConvId}
                                  turnId={msg.turn_id}
                                  onPreviewFile={(targetPath) => {
                                    if (isIdeMode) {
                                      const wsObj = workspaces.find((w) => w.id === activeWorkspaceId);
                                      const rel = normalizeToWorkspaceRelPath(targetPath, wsObj?.root_path);
                                      if (rel) {
                                        setIdeOpenFileRequest({ relPath: rel, seq: Date.now() });
                                        return;
                                      }
                                    }
                                    handlePreviewGeneratedFile(targetPath);
                                  }}
                                  onReverted={(toastText) => {
                                    invalidateVerification();
                                    showFloatingToast(toastText, 'success', 3600);
                                  }}
                                />
                              )}

                              {verifiedDeliverablePaths.length > 0 && (
                                <DeliverablesCard
                                  filePaths={verifiedDeliverablePaths}
                                  workspaceId={activeWorkspaceId}
                                  verifiedMap={verifiedMap}
                                  onPreviewFile={(targetPath) => {
                                    if (isIdeMode) {
                                      const wsObj = workspaces.find((w) => w.id === activeWorkspaceId);
                                      const rel = normalizeToWorkspaceRelPath(targetPath, wsObj?.root_path);
                                      if (rel) {
                                        setIdeOpenFileRequest({ relPath: rel, seq: Date.now() });
                                        return;
                                      }
                                    }
                                    handlePreviewGeneratedFile(targetPath);
                                  }}
                                  onSavedToast={(toastText) => showFloatingToast(toastText, 'success', 3800)}
                                />
                              )}
                            </div>
                          );
                        })()}

                      {/* 待人工审批高危命令卡（保留在正文底部视口下方，确保不被上方长文本顶走） */}
                      {!isUser && aggregatedToolEvents.length > 0 && (
                        <InlineToolCard
                          events={aggregatedToolEvents}
                          onApprove={handleApproveToolCall}
                          debugMode={isDevDebug}
                          mode="approval_only"
                        />
                      )}

                      {/* 数据结构红线审计告警一键沉淀卡（按规则类型去重，同类只显示 1 条，不同类型分别显示） */}
                      {!isUser &&
                        !isProcessStep &&
                        (() => {
                          const dedupedWarnings = new Map<string, { text: string; count: number }>();
                          for (const ev of aggregatedToolEvents) {
                            if (
                              ev.name !== 'query_biz_data_via_ontology' ||
                              typeof ev.output !== 'string' ||
                              !ev.output.includes('数据结构红线审计告警')
                            ) {
                              continue;
                            }
                            const m = ev.output.match(
                              /数据结构红线审计告警[\s\S]*?：\s*\n([\s\S]*?)(?=\n###|$)/
                            );
                            const warnBlock = (m?.[1] || ev.output || '').trim();
                            // 按行拆分，支持单次返回多条不同规则（如 R002 + R005）
                            const lines = warnBlock
                              .split(/\r?\n/)
                              .map((l) => l.trim())
                              .filter(Boolean);
                            for (const line of lines) {
                              const codeMatch = line.match(/\[(R\d{3})\b/);
                              const dedupKey = codeMatch ? codeMatch[1] : line;
                              const prev = dedupedWarnings.get(dedupKey);
                              if (prev) {
                                prev.count += 1;
                              } else {
                                dedupedWarnings.set(dedupKey, { text: line, count: 1 });
                              }
                            }
                          }
                          return Array.from(dedupedWarnings.entries()).map(([k, item]) => (
                            <SchemaWarningCard
                              key={k}
                              warningText={item.count > 1 ? `${item.text}（本轮同类提醒共合并 ${item.count} 次）` : item.text}
                            />
                          ));
                        })()}

                      {/* 回答底部：统计快照一键沉淀 + 下一步追问引导卡片（点击即自动发问，重查卡片透传原问题 + forceLive） */}
                      {!isUser && !isProcessStep && !isCurrentStreamingMsg && (
                        <FollowupAndSnapshotBar
                          messageContent={msg.content || ''}
                          suggestions={aggregatedFollowupSuggestions}
                          snapshotOffer={msg.stats_snapshot_offer}
                          disabled={isStreaming}
                          onSelectFollowup={(item) => {
                            const targetPrompt = (item.prompt || item.label || '').trim();
                            if (!targetPrompt) return;
                            void handleSendMessage(targetPrompt, undefined, undefined, undefined, {
                              forceLive: Boolean(item.force_live),
                            });
                          }}
                        />
                      )}

                      {/* 单行轻量 Token 与 KV Cache 水表：仅开启「调试视图」时直接外显，平时收进 ··· 更多菜单 */}
                      {!isUser && msg.token_stats && isDevDebug && (
                        <TokenMetricsFooterBar
                          stats={msg.token_stats}
                          onOpenStats={() => setIsTokenStatsModalOpen(true)}
                        />
                      )}

                      {/* 上游网络抖动 / EOF 自动重试中底部小字展示 */}
                      {!isUser && msg.retry_info && msg.retry_info.is_retrying && (
                        <div className="flex items-center gap-1.5 py-1 px-1 text-[11px] text-amber-600 dark:text-amber-400 font-mono select-none animate-fade-in">
                          <RefreshCw className="w-3 h-3 animate-spin text-amber-500 shrink-0" />
                          <span>{msg.retry_info.message}</span>
                          {typeof msg.retry_info.elapsed_seconds === 'number' && msg.retry_info.elapsed_seconds > 0 && (
                            <span className="text-[10px] text-muted-foreground/75">
                              (已耗时 {msg.retry_info.elapsed_seconds.toFixed(1)}s)
                            </span>
                          )}
                        </div>
                      )}

                      {/* 纯对话模式且挂载了知识库时的轻量提示与一键切换重查 */}
                      {!isUser &&
                        !isProcessStep &&
                        !isCurrentStreamingMsg &&
                        msg.content &&
                        sceneMode === 'chat' &&
                        hasMountedKb && (
                          <div className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 rounded-xl bg-surface-100/80 border border-border/60 text-xs text-muted-foreground max-w-[92%] md:max-w-[85%]">
                            <span>当前为纯对话模式，未启用知识库检索</span>
                            <button
                              type="button"
                              onClick={() => {
                                handleSwitchSceneMode('agent');
                                const turnIndex = groupMessagesByTurn(
                                  messages,
                                  hasInteractiveInquiryBlock
                                ).findIndex((t) => t.stableKey === turn.stableKey);
                                const prevTurns = groupMessagesByTurn(
                                  messages,
                                  hasInteractiveInquiryBlock
                                ).slice(0, Math.max(0, turnIndex));
                                const prevUserTurn = [...prevTurns]
                                  .reverse()
                                  .find((t) => t.role === 'user' && t.userMessage);
                                const promptText = prevUserTurn?.userMessage?.content?.trim();
                                if (promptText) {
                                  const { cleanContent } = parseMessageAttachments(promptText);
                                  if (cleanContent) {
                                    void handleSendMessage(cleanContent, undefined, undefined, undefined, {
                                      overrideSceneMode: 'agent',
                                    });
                                  }
                                }
                              }}
                              className="px-2.5 py-1 rounded-full bg-emerald-500/15 hover:bg-emerald-500/25 text-emerald-600 dark:text-emerald-300 font-medium transition-colors shrink-0"
                            >
                              切换至 Task 并重新查询
                            </button>
                          </div>
                        )}

                      {/* 主动追问与延伸方向快捷胶囊 (SPEC-1.5.9)：仅在最终回复输出完成后稳定展示，不在过程步晃动消失 */}
                      {!isUser && !isProcessStep && !isCurrentStreamingMsg && aggregatedFollowups.length > 0 && (
                        <div className="w-full max-w-[92%] md:max-w-[85%] pt-1 pb-1 space-y-1.5 animate-fade-in">
                          {aggregatedClarificationHint && (
                            <div className="text-[11px] text-zinc-500 dark:text-zinc-400 font-medium flex items-center gap-1.5">
                              <Sparkles className="w-3.5 h-3.5 text-amber-500 shrink-0" />
                              <span>{aggregatedClarificationHint}</span>
                            </div>
                          )}
                          <div className="flex flex-wrap gap-2">
                            {aggregatedFollowups.map((item: string, fIdx: number) => (
                              <button
                                key={fIdx}
                                type="button"
                                onClick={() => handleSendMessage(item)}
                                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full text-xs font-medium bg-zinc-100 hover:bg-emerald-50 dark:bg-zinc-800/80 dark:hover:bg-emerald-950/40 text-zinc-700 hover:text-emerald-700 dark:text-zinc-300 dark:hover:text-emerald-400 border border-zinc-200 hover:border-emerald-300 dark:border-zinc-700/60 dark:hover:border-emerald-800/60 transition-all shadow-sm active:scale-95 text-left"
                              >
                                <ArrowRight className="w-3 h-3 text-emerald-500 shrink-0" />
                                <span>{item}</span>
                              </button>
                            ))}
                          </div>
                        </div>
                      )}

                      {/* 流式生成超长工具参数/代码期间的实时动态提示，防止屏幕静止让用户误以为卡死 */}
                      {!isUser &&
                        isCurrentStreamingMsg &&
                        (msg.pending_tool_stream ||
                          (Boolean((msg.content || '').trim()) &&
                            (!msg.tool_events || msg.tool_events.every((ev) => ev.status !== 'running')))) && (
                          <div className="max-w-[92%] md:max-w-[85%] my-1 inline-flex items-center gap-2 px-3 py-1.5 rounded-xl bg-slate-100/80 dark:bg-zinc-800/60 border border-slate-200/70 dark:border-zinc-700/50 text-[12px] text-slate-600 dark:text-zinc-300 animate-fade-in">
                            <Loader2 className="w-3.5 h-3.5 text-emerald-500 animate-spin shrink-0" />
                            <span>
                              {msg.pending_tool_stream
                                ? `正在流式生成「${msg.pending_tool_stream.name || '工具调用'}」内容…（已接收 ${
                                    msg.pending_tool_stream.chars >= 1024
                                      ? `${(msg.pending_tool_stream.chars / 1024).toFixed(1)} KB`
                                      : `${msg.pending_tool_stream.chars} 字符`
                                  }）`
                                : '正在调度执行下一步工具或等待模型响应…'}
                            </span>
                          </div>
                        )}

                      {/* AI 消息交互底栏：过程步骤与流式生成中均不展示操作栏，仅在最终答复完成后展示 */}
                      {!isUser && !isProcessStep && !isCurrentStreamingMsg && msg.content && (
                        <div>
                          <MessageActions
                            content={msg.content}
                            executedByAccount={msg.executed_by_account}
                            turnMetricsSummary={
                              msg.token_stats
                                ? `${(Math.round((msg.token_stats.context_tokens || 0) / 100) / 10)}k 个词元 · 首字 ${Math.round(msg.token_stats.ttft_ms || 0)}ms`
                                : undefined
                            }
                            onModifyTone={handleModifyTone}
                            onSaveToWiki={async () => {
                              const ontologyEvents = aggregatedToolEvents.filter(
                                (ev) => ev.name === 'query_biz_data_via_ontology' && ev.output
                              );
                              let snapshotContent = msg.content;
                              if (ontologyEvents.length > 0) {
                                const sqlBlocks = ontologyEvents
                                  .map((ev) => {
                                    const match = String(ev.output || '').match(/### 执行 SQL\s*```sql\s*([\s\S]*?)```/i);
                                    return match?.[1]?.trim() || '';
                                  })
                                  .filter(Boolean);
                                const tsLabel = new Date().toLocaleString('zh-CN', { hour12: false });
                                const sqlSection = sqlBlocks.length
                                  ? `\n\n---\n### 溯源查询信息（${tsLabel}）\n\`\`\`sql\n${sqlBlocks.join('\n\n-- next query --\n\n')}\n\`\`\``
                                  : `\n\n---\n> 查询时间：${tsLabel}`;
                                snapshotContent = `${msg.content}${sqlSection}`;
                              }
                              const activeWsObj = workspaces.find((w) => w.id === activeWorkspaceId);
                              const boundAgentId =
                                activeWsObj?.agent_id || activeWsObj?.bound_agent_id || '';
                              showFloatingToast('正在自动识别来源并存入当前沙盒 Wiki 空间...', 'info', 2200);
                              try {
                                const res = await apiFetch('/api/v1/wiki/quick-save', {
                                  method: 'POST',
                                  headers: { 'Content-Type': 'application/json' },
                                  body: JSON.stringify({
                                    content: snapshotContent,
                                    workspace_id: activeWorkspaceId || 'default',
                                    workspace_name: activeWsObj?.name || '默认工作区',
                                    agent_id: boundAgentId,
                                    has_sql: ontologyEvents.length > 0,
                                  }),
                                });
                                const json = await res.json();
                                if (!res.ok) {
                                  showFloatingToast(json.detail || '存入 Wiki 失败', 'error', 4000);
                                  return;
                                }
                                const d = json.data || {};
                                showFloatingToast(
                                  `已存入【${d.wiki_space_name || '当前沙盒百科空间'}】（自动识别：${d.source_type_label || '对话决策'} · 《${d.page_title || '新词条'}》）`,
                                  'success',
                                  4500
                                );
                              } catch (err: any) {
                                showFloatingToast(err?.message || '存入 Wiki 发生网络异常', 'error', 4000);
                              }
                            }}
                            onBranchFromHere={
                              !isProcessStep && activeConvId
                                ? () => handleBranchConversation(msg.id, msg.turn_id)
                                : undefined
                            }
                            onRegenerate={() => {
                              const lastUserMsg = [...messages].reverse().find((m) => m.role === 'user');
                              if (lastUserMsg) {
                                const { cleanContent, parsedAttachments } = parseMessageAttachments(lastUserMsg.content);
                                handleSendMessage(
                                  cleanContent || (parsedAttachments.length > 0 ? '请结合附带的文件或图片内容进行分析解答。' : ''),
                                  undefined,
                                  undefined,
                                  parsedAttachments.length > 0 ? parsedAttachments : undefined
                                );
                              }
                            }}
                          />
                        </div>
                      )}
                    </div>
                  );
                })
              )}
              {/* 安全风控审批卡：直接内嵌在对话内容区末尾，红色框醒目提醒（20s 倒计时） */}
              {activeConvId &&
                activeLoop &&
                activeLoop.conversation_id === activeConvId &&
                activeLoop.loop_status === 'waiting_approval' &&
                activeLoop.pending_approval_call && (
                  <div className="max-w-4xl mx-auto w-full px-1">
                    <ApprovalCard
                      loopId={activeLoop.id}
                      approvalCall={activeLoop.pending_approval_call}
                      onResolved={fetchActiveLoop}
                    />
                  </div>
                )}
              <div ref={messagesEndRef} />
                </div>
            </div>
          </div>

            {/* 底部折叠式硬件 HUD 仪表盘 */}
            <HardwareHud
              isOpen={isHudOpen}
              onToggle={() => setIsHudOpen(!isHudOpen)}
              onProposeProcessKill={handleProposeProcessKill}
            />

            {/* 底部悬浮输入中枢（平滑渐变遮罩 + 居中回到底部按钮 + 无硬边框圆角大胶囊） */}
            <div className="relative px-4 pb-4 pt-2 md:px-10 bg-background">
              <div className="pointer-events-none absolute inset-x-0 -top-10 h-10 bg-gradient-to-t from-background via-background/85 to-transparent" />
              {showScrollToBottomBtn && (
                <button
                  type="button"
                  onClick={() => forceScrollChatToBottom()}
                  className="absolute -top-11 left-1/2 -translate-x-1/2 z-20 flex h-8 w-8 items-center justify-center rounded-full bg-surface-100 hover:bg-surface-50 text-foreground shadow-md border border-border transition-transform active:scale-95"
                  title="回到底部最新消息"
                  aria-label="回到底部"
                >
                  <ArrowDown className="w-4 h-4" />
                </button>
              )}
              <div className="max-w-[800px] mx-auto space-y-2 relative">
                {!isSkillPickerOpen && (
                  <CommandAutocomplete
                    input={inputPrompt}
                    cursorPosition={inputCursorPos}
                    onSelect={(text, range) => handleInsertCommandAtCursor(text, range)}
                    onClose={() => { }}
                  />
                )}

                {/* 模型中断自动重试倒数横幅 */}
                {autoRetryState?.isWaiting && (
                  <div className="px-3.5 py-2.5 rounded-2xl bg-amber-500/10 border border-amber-500/35 text-xs text-amber-700 dark:text-amber-300 animate-fade-in shadow-sm flex items-center justify-between gap-3">
                    <div className="flex items-center space-x-2.5 min-w-0">
                      <Loader2 className="w-4 h-4 animate-spin text-amber-500 shrink-0" />
                      <span className="font-medium tracking-wide truncate">
                        {formatRetryCountdownNotice(autoRetryState.round, autoRetryState.countdown, autoRetryState.maxRounds)}
                      </span>
                    </div>
                    <div className="flex items-center space-x-2 shrink-0">
                      <button
                        type="button"
                        onClick={() => triggerRetryNow()}
                        className="px-2.5 py-1 rounded-xl bg-amber-500 hover:bg-amber-600 text-white font-medium text-[11px] shadow-sm transition-colors"
                      >
                        立即重试
                      </button>
                      <button
                        type="button"
                        onClick={() => cancelAutoRetry(true)}
                        className="px-2.5 py-1 rounded-xl bg-surface-200 hover:bg-surface-300 text-muted-foreground hover:text-foreground font-medium text-[11px] transition-colors"
                      >
                        取消
                      </button>
                    </div>
                  </div>
                )}

                {/* 附件格式限制 / 超限 / 拒收说明横幅 */}
                {attachmentRejectionNotices.length > 0 && (
                  <div className="px-3.5 py-2.5 rounded-2xl bg-amber-500/12 border border-amber-500/40 text-xs text-amber-900 dark:text-amber-200 animate-fade-in shadow-sm space-y-2">
                    <div className="flex items-start justify-between gap-2">
                      <div className="flex items-start space-x-2 min-w-0">
                        <AlertTriangle className="w-4 h-4 text-amber-500 shrink-0 mt-0.5" />
                        <div className="space-y-1 min-w-0">
                          <div className="font-semibold text-amber-700 dark:text-amber-300">
                            部分文件未加入附件列表（格式受限或超出大小限制）
                          </div>
                          <ul className="list-disc pl-4 space-y-0.5 text-[11px] leading-relaxed">
                            {attachmentRejectionNotices.map((reason, rIdx) => (
                              <li key={rIdx}>{reason}</li>
                            ))}
                          </ul>
                        </div>
                      </div>
                      <div className="flex items-center space-x-1.5 shrink-0">
                        <button
                          type="button"
                          onClick={() => setShowSupportedFormatsHelp((prev) => !prev)}
                          className="flex items-center space-x-1 px-2 py-1 rounded-lg bg-amber-500/15 hover:bg-amber-500/25 text-amber-800 dark:text-amber-200 text-[11px] font-medium transition-colors"
                        >
                          <Info className="w-3 h-3" />
                          <span>{showSupportedFormatsHelp ? '收起格式说明' : '查看支持格式'}</span>
                        </button>
                        <button
                          type="button"
                          onClick={() => {
                            setAttachmentRejectionNotices([]);
                            setShowSupportedFormatsHelp(false);
                          }}
                          className="p-1 rounded-lg hover:bg-amber-500/20 text-amber-700 dark:text-amber-300 transition-colors"
                          title="关闭提示"
                        >
                          <X className="w-3.5 h-3.5" />
                        </button>
                      </div>
                    </div>

                    {showSupportedFormatsHelp && (
                      <div className="pt-2 border-t border-amber-500/25 grid grid-cols-1 sm:grid-cols-3 gap-2 text-[11px]">
                        {SUPPORTED_ATTACHMENT_GROUPS.map((grp, gIdx) => (
                          <div key={gIdx} className="p-2 rounded-xl bg-surface-100/80 border border-border/70">
                            <div className="font-semibold text-foreground mb-0.5">{grp.title}</div>
                            <div className="text-muted-foreground leading-snug">{grp.items}</div>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}

                {(attachments.length > 0 || isUploadingAttachment) && (
                  <div className="flex items-center flex-wrap gap-2 px-3 pb-1">
                    {attachments.map((att, idx) => {
                      const isSheet = att.name.toLowerCase().endsWith('.xlsx');
                      const isPdf = att.category === 'pdf' || att.name.toLowerCase().endsWith('.pdf');
                      return (
                        <div
                          key={idx}
                          title={att.filePath ? `物理路径: ${att.filePath}` : att.name}
                          className="flex items-center space-x-2 px-2.5 py-1.5 rounded-xl bg-surface-100 border border-border text-xs text-foreground animate-scale-in shadow-sm max-w-[260px]"
                        >
                          {att.type === 'image' && att.dataUrl ? (
                            <img src={att.dataUrl} alt="" className="w-6 h-6 rounded object-cover border border-border shrink-0" />
                          ) : isSheet ? (
                            <FileSpreadsheet className="w-3.5 h-3.5 text-emerald-500 shrink-0" />
                          ) : isPdf ? (
                            <FileText className="w-3.5 h-3.5 text-rose-500 shrink-0" />
                          ) : (
                            <Paperclip className="w-3.5 h-3.5 text-emerald-500 shrink-0" />
                          )}
                          <span className="truncate flex-1">{att.name}</span>
                          <span className="text-[10px] text-muted-foreground shrink-0">{att.size}</span>
                          <button
                            type="button"
                            onClick={() => setAttachments((prev) => prev.filter((_, i) => i !== idx))}
                            className="hover:text-rose-500 p-0.5 rounded transition-colors shrink-0"
                            title="移除附件"
                          >
                            <X className="w-3 h-3" />
                          </button>
                        </div>
                      );
                    })}
                    {isUploadingAttachment && (
                      <div className="flex items-center space-x-1.5 px-2.5 py-1.5 rounded-xl bg-emerald-500/10 border border-emerald-500/30 text-[11px] text-emerald-600 dark:text-emerald-400">
                        <RefreshCw className="w-3 h-3 animate-spin" />
                        <span>正在校验并上传附件...</span>
                      </div>
                    )}
                  </div>
                )}

                {/* 全局常驻待审批卡片：无论页面向上滚动多远或思考过程多长，始终可在输入框正上方一键点击允许或拒绝 */}
                {pendingApprovalEvent && (
                  <div className="px-4 py-3 mb-2 rounded-2xl bg-surface-card border border-border flex items-center justify-between shadow-lg animate-fade-in text-xs">
                    <div className="flex items-center space-x-2.5 min-w-0 mr-3">
                      <div className="w-7 h-7 rounded-lg bg-amber-500/20 border border-amber-500/40 flex items-center justify-center shrink-0">
                        <AlertTriangle className="w-4 h-4 text-amber-500 animate-pulse" />
                      </div>
                      <div className="min-w-0">
                        <div className="font-bold text-amber-600 dark:text-amber-400">
                          安全沙箱拦截：Agent 申请执行操作
                        </div>
                        <div className="text-[11px] text-foreground/80 font-mono truncate max-w-[420px]">
                          {pendingApprovalEvent.command}
                        </div>
                      </div>
                    </div>
                    <div className="flex items-center space-x-2 shrink-0">
                      <button
                        type="button"
                        onClick={() => handleApproveToolCall(pendingApprovalEvent.call_id, false)}
                        className="px-3 py-1.5 rounded-xl bg-surface-200 hover:bg-rose-500/20 text-muted-foreground hover:text-rose-500 font-semibold text-xs transition-colors"
                      >
                        拒绝
                      </button>
                      <button
                        type="button"
                        onClick={() => handleApproveToolCall(pendingApprovalEvent.call_id, true)}
                        className="px-4 py-1.5 rounded-xl bg-emerald-600 hover:bg-emerald-500 text-white font-semibold text-xs shadow-md transition-all active:scale-95 flex items-center space-x-1"
                      >
                        <CheckCircle2 className="w-3.5 h-3.5 mr-1" />
                        <span>允许执行</span>
                      </button>
                    </div>
                  </div>
                )}

                {/* 智能防幻觉意图嗅探胶囊：当检测到写盘需求却处于对话模式时一键引导 */}
                {sceneMode !== 'agent' && /(写入|创建文件|新建文件|写到|落盘|保存到|在.*创建|新建.*目录|写代码到|写入代码)/.test(inputPrompt) && (
                  <div className="px-3.5 py-1.5 mb-2 rounded-xl bg-emerald-500/10 border border-emerald-500/30 flex items-center justify-between text-xs text-emerald-700 dark:text-emerald-300 animate-fade-in shadow-sm">
                    <div className="flex items-center space-x-2">
                      <Sparkles className="w-3.5 h-3.5 text-emerald-500 shrink-0" />
                      <span>
                        检测到本地写盘需求：当前处于<strong>「对话模式」</strong>（仅纯文本生成）。
                        是否一键切换至「任务模式」真实落盘执行？
                      </span>
                    </div>
                    <button
                      type="button"
                      onClick={() => handleSwitchSceneMode('agent')}
                      className="px-2.5 py-1 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white font-medium text-[11px] shrink-0 ml-2 shadow-sm shadow-emerald-600/20 transition-all"
                    >
                      一键切换为任务模式
                    </button>
                  </div>
                )}

                {/* 核心输入大胶囊（无硬边框圆角悬浮态，禁止 overflow-hidden 以免裁切向上弹出菜单） */}
                <div className="relative rounded-[28px] bg-surface-100 p-2.5 shadow-lg focus-within:ring-1 focus-within:ring-white/15 dark:focus-within:ring-white/15 transition-all">
                  {/* 「+」扩展弹出菜单：挂载于无 overflow 裁切的最外层胶囊容器中 */}
                  {isPlusMenuOpen && (
                    <div
                      ref={plusMenuRef}
                      className="absolute left-2 bottom-full mb-2 w-60 rounded-2xl glass-modal p-1.5 shadow-2xl border border-border z-50 animate-scale-in text-xs space-y-0.5"
                    >
                      <button
                        type="button"
                        onClick={() => {
                          setIsPlusMenuOpen(false);
                          fileInputRef.current?.click();
                        }}
                        className="w-full flex items-center gap-2.5 px-2.5 py-2 rounded-xl hover:bg-foreground/5 text-foreground transition-colors"
                      >
                        <Paperclip className="w-3.5 h-3.5 text-muted-foreground" />
                        <span>上传文件或图片</span>
                      </button>

                      <button
                        type="button"
                        onClick={() => {
                          setIsPlusMenuOpen(false);
                          setIsSkillPickerOpen(true);
                        }}
                        className="w-full flex items-center gap-2.5 px-2.5 py-2 rounded-xl hover:bg-foreground/5 text-foreground transition-colors"
                      >
                        <span className="w-3.5 text-center font-mono text-emerald-500 font-bold">/</span>
                        <span>技能与扩展目录</span>
                      </button>

                      <button
                        type="button"
                        onClick={() => handleToggleIncognito()}
                        className="w-full flex items-center justify-between px-2.5 py-2 rounded-xl hover:bg-foreground/5 text-foreground transition-colors"
                      >
                        <span className="flex items-center gap-2.5">
                          <EyeOff className="w-3.5 h-3.5 text-muted-foreground" />
                          <span>无痕对话模式</span>
                        </span>
                        <span className={`text-[10px] px-1.5 py-0.5 rounded-full ${incognito ? 'bg-purple-500/20 text-purple-400' : 'text-muted-foreground'}`}>
                          {incognito ? '已开启' : '关闭'}
                        </span>
                      </button>

                      <button
                        type="button"
                        onClick={() => setSwarmMode((prev) => !prev)}
                        className="w-full flex items-center justify-between px-2.5 py-2 rounded-xl hover:bg-foreground/5 text-foreground transition-colors"
                      >
                        <span className="flex items-center gap-2.5">
                          <Users className="w-3.5 h-3.5 text-muted-foreground" />
                          <span>蜂群协作 (/swarm)</span>
                        </span>
                        <span className={`text-[10px] px-1.5 py-0.5 rounded-full ${swarmMode ? 'bg-violet-500/20 text-violet-300' : 'text-muted-foreground'}`}>
                          {swarmMode ? '已开启' : '关闭'}
                        </span>
                      </button>

                      {sceneMode === 'agent' && (
                        <button
                          type="button"
                          onClick={() =>
                            handleSwitchExecStrategy(
                              executionStrategy === 'plan_first' ? 'direct' : 'plan_first'
                            )
                          }
                          className="w-full flex items-center justify-between px-2.5 py-2 rounded-xl hover:bg-foreground/5 text-foreground transition-colors"
                        >
                          <span className="flex items-center gap-2.5">
                            <ClipboardList className="w-3.5 h-3.5 text-muted-foreground" />
                            <span>执行策略</span>
                          </span>
                          <span
                            className={`text-[10px] px-1.5 py-0.5 rounded-full ${
                              executionStrategy === 'plan_first'
                                ? 'bg-amber-500/20 text-amber-400'
                                : 'bg-emerald-500/20 text-emerald-400'
                            }`}
                          >
                            {executionStrategy === 'plan_first' ? '谋定而动' : '自动执行'}
                          </span>
                        </button>
                      )}

                      {sceneMode === 'chat' && (
                        <button
                          type="button"
                          onClick={() => handleToggleClarifyMode()}
                          className="w-full flex items-center justify-between px-2.5 py-2 rounded-xl hover:bg-foreground/5 text-foreground transition-colors"
                        >
                          <span className="flex items-center gap-2.5">
                            <Compass className="w-3.5 h-3.5 text-muted-foreground" />
                            <span>需求前置澄清</span>
                          </span>
                          <span className={`text-[10px] px-1.5 py-0.5 rounded-full ${clarifyMode ? 'bg-emerald-500/20 text-emerald-400' : 'text-muted-foreground'}`}>
                            {clarifyMode ? '已开启' : '关闭'}
                          </span>
                        </button>
                      )}

                      {(() => {
                        const latestStats = [...messages]
                          .reverse()
                          .find((m) => m.role === 'model' && m.token_stats)?.token_stats;
                        const usagePct = latestStats
                          ? Math.min(100, Math.max(0, Math.round(latestStats.context_usage_pct || 0)))
                          : 0;
                        return (
                          <button
                            type="button"
                            onClick={() => {
                              setIsPlusMenuOpen(false);
                              setIsTokenStatsModalOpen(true);
                            }}
                            className="w-full flex items-center justify-between px-2.5 py-2 mt-1 border-t border-border/60 rounded-xl hover:bg-foreground/5 text-muted-foreground hover:text-foreground transition-colors"
                          >
                            <span>上下文与 Token 统计</span>
                            <span className="font-mono text-[11px]">{usagePct}%</span>
                          </button>
                        );
                      })()}
                    </div>
                  )}
                  {/* 多 Skill 联合协同胶囊条 */}
                  {mountedChainSkills.length > 0 && (
                    <div className="flex flex-wrap items-center gap-1.5 px-3 pt-1 pb-1.5 border-b border-border/50 mb-1 text-[11px]">
                      <span className="text-muted-foreground font-medium shrink-0">
                        {mountedChainSkills.length > 1 ? '联合协同技能:' : '已激活技能:'}
                      </span>
                      {mountedChainSkills.map((sk, idx) => (
                        <React.Fragment key={sk.command}>
                          {idx > 0 && <span className="text-muted-foreground/60">→</span>}
                          <span className="inline-flex items-center space-x-1 px-2 py-0.5 rounded-full bg-emerald-500/12 border border-emerald-500/30 text-emerald-700 dark:text-emerald-300 font-mono">
                            <span>{sk.command}</span>
                            <span className="text-[10px] opacity-75">v{sk.version}</span>
                            <button
                              type="button"
                              onClick={() => handleRemoveSkillToken(sk.command)}
                              className="hover:text-rose-500 transition-colors ml-0.5"
                              title={`移除 ${sk.command}`}
                            >
                              <X className="w-2.5 h-2.5" />
                            </button>
                          </span>
                        </React.Fragment>
                      ))}
                      {mountedChainSkills.length > 1 && (
                        <span className="text-[10px] px-1.5 py-0.5 rounded bg-indigo-500/10 text-indigo-600 dark:text-indigo-300 border border-indigo-500/25">
                          多 Skill 联合编排 ({mountedChainSkills.length})
                        </span>
                      )}
                    </div>
                  )}

                  <div className="relative flex items-start">
                    <textarea
                      ref={textareaRef}
                      value={inputPrompt}
                      onChange={(e) => {
                        const val = e.target.value;
                        const cursor = e.target.selectionStart ?? val.length;
                        setInputPrompt(val);
                        setInputCursorPos(cursor);
                      }}
                      onClick={(e) => {
                        setInputCursorPos(e.currentTarget.selectionStart ?? 0);
                      }}
                      onKeyUp={(e) => {
                        setInputCursorPos(e.currentTarget.selectionStart ?? 0);
                      }}
                      onSelect={(e) => {
                        setInputCursorPos(e.currentTarget.selectionStart ?? 0);
                      }}
                      onPaste={handlePaste}
                      onKeyDown={(e) => {
                        if (e.key === 'Tab') {
                          // 检测输入框中是否存在 {{参数名:默认值}} 形式的填空占位符
                          const text = inputPrompt;
                          const matches: { start: number; end: number; placeholder: string }[] = [];
                          const regex = /\{\{([^}]+)\}\}/g;
                          let m: RegExpExecArray | null;
                          while ((m = regex.exec(text)) !== null) {
                            matches.push({ start: m.index, end: m.index + m[0].length, placeholder: m[1] });
                          }

                          if (matches.length > 0) {
                            e.preventDefault();
                            const textarea = textareaRef.current;
                            if (textarea) {
                              const currentPos = e.shiftKey ? textarea.selectionStart : textarea.selectionEnd;
                              let targetMatch: typeof matches[0];
                              if (e.shiftKey) {
                                const prevMatches = matches.filter((item) => item.end < currentPos);
                                targetMatch = prevMatches.length > 0 ? prevMatches[prevMatches.length - 1] : matches[matches.length - 1];
                              } else {
                                const nextMatches = matches.filter((item) => item.start >= currentPos);
                                targetMatch = nextMatches.length > 0 ? nextMatches[0] : matches[0];
                              }
                              if (targetMatch) {
                                textarea.focus();
                                textarea.setSelectionRange(targetMatch.start, targetMatch.end);
                              }
                            }
                            return;
                          }
                        }

                        if (e.key === 'Enter' && !e.shiftKey) {
                          e.preventDefault();
                          handleSendMessage();
                        }
                      }}
                      rows={isInputExpanded ? 12 : 1}
                      placeholder="输入消息或指令...（支持多次 / 联合协同多个技能，Ctrl+V 粘贴图片，Enter 发送）"
                      className={`w-full bg-transparent border-none outline-none text-[14px] text-foreground placeholder-muted-foreground pl-3 pr-10 py-1.5 resize-none leading-relaxed break-anywhere ${
                        isInputExpanded
                          ? 'h-[46vh] min-h-[260px] max-h-[520px] overflow-y-auto'
                          : 'min-h-[44px] max-h-[160px] overflow-y-auto'
                      }`}
                    />

                    {/* 半屏展开 / 收起长文本编辑框切换按钮 */}
                    <button
                      type="button"
                      onClick={() => {
                        setIsInputExpanded((prev) => !prev);
                        requestAnimationFrame(() => textareaRef.current?.focus());
                      }}
                      title={
                        isInputExpanded
                          ? '收起输入框'
                          : '扩展至半屏高度查看与编辑长文本'
                      }
                      className={`absolute right-1.5 top-1.5 p-1.5 rounded-lg transition-colors ${
                        isInputExpanded
                          ? 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400 border border-emerald-500/30'
                          : inputPrompt.length > 60 || inputPrompt.includes('\n')
                          ? 'bg-surface-200/80 text-emerald-600 dark:text-emerald-400 hover:bg-emerald-500/15'
                          : 'text-muted-foreground/70 hover:text-foreground hover:bg-surface-200/80'
                      }`}
                    >
                      {isInputExpanded ? (
                        <Minimize2 className="w-3.5 h-3.5" />
                      ) : (
                        <Maximize2 className="w-3.5 h-3.5" />
                      )}
                    </button>
                  </div>

                  <div className="flex items-center justify-between pt-1.5 px-1.5 select-none gap-2 flex-nowrap">
                    <div className="flex items-center space-x-2 flex-nowrap min-w-0">
                      {/* 隐藏文件选择器，供 + 菜单触发 */}
                      <input
                        ref={fileInputRef}
                        type="file"
                        accept={FILE_INPUT_ACCEPT}
                        multiple
                        onChange={handleFileUpload}
                        className="hidden"
                      />

                      {/* 左侧「+」触发按钮（阻止 mousedown 冒泡以免触发外层 click-outside 立即关闭） */}
                      <button
                        type="button"
                        onMouseDown={(e) => e.stopPropagation()}
                        onClick={() => setIsPlusMenuOpen((prev) => !prev)}
                        className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-full transition-colors ${
                          isPlusMenuOpen || incognito || swarmMode
                            ? 'bg-surface-50 text-emerald-500'
                            : 'text-muted-foreground hover:text-foreground hover:bg-surface-50'
                        }`}
                        title="添加附件、技能或切换无痕/蜂群模式"
                      >
                        <Plus className="w-4 h-4" />
                      </button>

                      {/* 轻量化 [ Chat | Task ] 直达分段开关（IDE 模式下固定为 Task，不展示切换） */}
                      {!isIdeMode && (
                        <div className="inline-flex items-center rounded-full bg-background/60 p-0.5 shrink-0">
                          <button
                            type="button"
                            onClick={() => handleSwitchSceneMode('chat')}
                            className={`px-3 py-1 rounded-full text-[11px] font-medium transition-all ${
                              sceneMode === 'chat'
                                ? 'bg-surface-50 text-foreground shadow-xs'
                                : 'text-muted-foreground hover:text-foreground'
                            }`}
                            title="纯对话推演（不修改本地磁盘）"
                          >
                            Chat
                          </button>
                          <button
                            type="button"
                            onClick={() => handleSwitchSceneMode('agent')}
                            className={`px-3 py-1 rounded-full text-[11px] font-medium transition-all ${
                              sceneMode === 'agent'
                                ? 'bg-emerald-500/18 text-emerald-500 dark:text-emerald-300 shadow-xs'
                                : 'text-muted-foreground hover:text-foreground'
                            }`}
                            title="任务模式（可执行工具并读写工作区）"
                          >
                            Task
                          </button>
                        </div>
                      )}

                      {/* 仅在 Task + 谋定而动 (plan_first) 时显示紧凑可点击切换微标，默认自动执行不占位 */}
                      {sceneMode === 'agent' && executionStrategy === 'plan_first' && (
                        <button
                          type="button"
                          onClick={() => handleSwitchExecStrategy('direct')}
                          className="inline-flex items-center gap-1 px-2 py-1 rounded-full bg-amber-500/15 text-amber-500 dark:text-amber-300 text-[11px] shrink-0 whitespace-nowrap transition-colors hover:bg-amber-500/25"
                          title="当前为「谋定而动 (plan_first)」，点击切换为「自动执行」"
                        >
                          <ClipboardList className="w-3 h-3" />
                          <span>谋定而动</span>
                        </button>
                      )}

                      {/* 仅在激活时显示紧凑状态徽标（无痕 / 蜂群看板） */}
                      {incognito && (
                        <button
                          type="button"
                          onClick={handleToggleIncognito}
                          className="inline-flex items-center gap-1 px-2 py-1 rounded-full bg-purple-500/15 text-purple-400 text-[11px]"
                          title="无痕模式已开启，点击关闭"
                        >
                          <EyeOff className="w-3 h-3" />
                          <span>无痕</span>
                        </button>
                      )}

                      {(activeSwarmId || swarmMode) && (
                        <div className="flex items-center space-x-0.5 shrink-0 whitespace-nowrap">
                          <button
                            type="button"
                            onClick={() => setIsSwarmDrawerOpen(true)}
                            title="打开右侧实时蜂群协作看板"
                            className="flex items-center space-x-1 px-2 py-1 rounded-l-full text-[11px] bg-emerald-500/15 hover:bg-emerald-500/25 text-emerald-500 dark:text-emerald-300 font-medium transition-all"
                          >
                            <span className="w-1.5 h-1.5 rounded-full bg-emerald-500 animate-pulse" />
                            <span>蜂群看板</span>
                          </button>
                          {activeSwarmId && (
                            <button
                              type="button"
                              onClick={() => void handleDisbandSwarm()}
                              title="解散关闭当前蜂群"
                              className="px-1.5 py-1 rounded-r-full bg-rose-500/15 hover:bg-rose-500/25 text-rose-500 transition-colors"
                            >
                              <X className="w-3 h-3" />
                            </button>
                          )}
                        </div>
                      )}
                    </div>

                    <div className="flex items-center space-x-1.5 shrink-0">
                      {/* 上下文占用 >= 75% 时才在底栏浮现提醒 */}
                      {(() => {
                        const latestStats = [...messages]
                          .reverse()
                          .find((m) => m.role === 'model' && m.token_stats)?.token_stats;
                        const usagePct = latestStats
                          ? Math.min(100, Math.max(0, Math.round(latestStats.context_usage_pct || 0)))
                          : 0;
                        if (usagePct < 75) return null;
                        return (
                          <button
                            type="button"
                            onClick={() => setIsTokenStatsModalOpen(true)}
                            className="px-2 py-1 rounded-full bg-amber-500/15 text-amber-500 text-[11px] font-mono"
                            title="上下文占用较高，点击查看 Token 详情"
                          >
                            上下文 {usagePct}%
                          </button>
                        );
                      })()}

                      {/* 模型 + 思考档位合并选择器 */}
                      <ModelSelector
                        currentModel={currentModel}
                        thinkingLevel={thinkingLevel}
                        models={availableModels}
                        accountName={modelAccountInfo.accountName}
                        authLabel={modelAccountInfo.authLabel}
                        isTested={modelAccountInfo.isTested}
                        compactTrigger={true}
                        onSelectModel={(m) => {
                          hasUserSelectedModelRef.current = true;
                          setCurrentModel(m);
                          apiFetch('/api/v1/models/active-selection', {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ model: m, thinking_level: thinkingLevel }),
                          }).catch(() => {});
                        }}
                        onSelectThinking={(tl) => {
                          setThinkingLevel(tl);
                          apiFetch('/api/v1/models/active-selection', {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ model: currentModel, thinking_level: tl }),
                          }).catch(() => {});
                        }}
                        onOpenModelTest={() => {
                          setSettingsInitialTab('models');
                          setIsSettingsOpen(true);
                        }}
                        onOpenAccountModal={() => setIsAccountOpen(true)}
                      />

                      {/* PC 端语音输入（基于纯内存 16kHz WAV 采集 + 离线/云端多级 ASR，摆脱谷歌 SpeechRecognition 依赖） */}
                      {canUsePcVoice && !isStreaming && (
                        <div className="relative flex items-center gap-1">
                          {pcVoiceNotice && (
                            <div className="absolute bottom-full right-0 mb-2 whitespace-nowrap px-2.5 py-1.5 rounded-lg bg-rose-500/95 text-white text-[11px] shadow-lg z-30 pointer-events-none">
                              {pcVoiceNotice}
                            </div>
                          )}
                          {isPcVoiceListening ? (
                            <div className="flex items-center gap-1.5 pl-2.5 pr-1 py-1 rounded-full bg-emerald-500/15 border border-emerald-500/40 text-emerald-400">
                              <div className="flex items-end gap-0.5 h-3.5" aria-hidden="true">
                                {[0.45, 0.9, 0.65, 1].map((scale, idx) => (
                                  <span
                                    key={idx}
                                    className="w-0.5 rounded-full bg-emerald-400 transition-all duration-75"
                                    style={{
                                      height: `${Math.max(25, Math.min(100, Math.round((0.2 + pcVoiceLevel * 0.8) * scale * 100)))}%`,
                                    }}
                                  />
                                ))}
                              </div>
                              <span className="text-[11px] font-mono tabular-nums">
                                {`${String(Math.floor(pcVoiceDurationSec / 60)).padStart(2, '0')}:${String(pcVoiceDurationSec % 60).padStart(2, '0')}`}
                              </span>
                              <button
                                type="button"
                                onClick={() => void stopAndTranscribePcVoice()}
                                className="p-1 rounded-full bg-emerald-500 hover:bg-emerald-400 text-white transition-colors"
                                title="结束录音并识别文字"
                              >
                                <Check className="w-3 h-3" />
                              </button>
                              <button
                                type="button"
                                onClick={cancelPcVoiceRecording}
                                className="p-1 rounded-full hover:bg-rose-500/20 text-muted-foreground hover:text-rose-400 transition-colors"
                                title="取消录音"
                              >
                                <X className="w-3 h-3" />
                              </button>
                            </div>
                          ) : isPcVoiceTranscribing ? (
                            <div className="flex items-center gap-1.5 px-2.5 py-1.5 rounded-full bg-surface-100 border border-border text-xs text-muted-foreground">
                              <Loader2 className="w-3.5 h-3.5 animate-spin text-emerald-500" />
                              <span>识别中...</span>
                            </div>
                          ) : (
                            <button
                              type="button"
                              onClick={() => void startPcVoiceRecording()}
                              className="p-2 rounded-full transition-colors text-muted-foreground hover:text-foreground hover:bg-surface-50"
                              title="语音输入（点击开始录音）"
                            >
                              <Mic className="w-4 h-4" />
                            </button>
                          )}
                        </div>
                      )}

                      {/* 发送 / 停止生成切换按钮 */}
                      {isStreaming ? (
                        <button
                          type="button"
                          onClick={() => void stopActiveStream('user')}
                          className="px-3 py-2 rounded-full bg-rose-600 hover:bg-rose-500 text-white transition-all shadow-sm flex items-center space-x-1.5"
                          title="立即停止当前生成与终端执行"
                        >
                          <Square className="w-3.5 h-3.5 fill-current" />
                          <span className="text-xs font-semibold hidden sm:inline">停止</span>
                        </button>
                      ) : (
                        <button
                          type="button"
                          onClick={() => handleSendMessage()}
                          disabled={isUploadingAttachment || (!inputPrompt.trim() && attachments.length === 0)}
                          className="p-2 rounded-full bg-emerald-600 hover:bg-emerald-500 text-white transition-all disabled:opacity-30 disabled:cursor-not-allowed shadow-sm"
                          title="发送提问"
                        >
                          <Send className="w-4 h-4" />
                        </button>
                      )}
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </IdeWorkspaceShell>
        )}
      </main>

      {/* 操作与文件落盘浮层通知 */}
      {saveFileToast && (
        <div
          className={`fixed bottom-6 right-6 z-50 px-4 py-2.5 rounded-2xl text-white text-xs font-semibold shadow-2xl flex items-center space-x-2 max-w-md animate-fade-in ${
            saveFileToastType === 'error'
              ? 'bg-rose-600'
              : saveFileToastType === 'warning'
              ? 'bg-amber-600'
              : saveFileToastType === 'info'
              ? 'bg-sky-600'
              : 'bg-emerald-600'
          }`}
        >
          {saveFileToastType === 'error' || saveFileToastType === 'warning' ? (
            <AlertTriangle className="w-4 h-4 shrink-0" />
          ) : saveFileToastType === 'info' ? (
            <Info className="w-4 h-4 shrink-0" />
          ) : (
            <CheckCircle2 className="w-4 h-4 shrink-0" />
          )}
          <span className="leading-snug">{saveFileToast}</span>
        </div>
      )}

      {/* 右侧 Canvas 预览抽屉 */}
      <CanvasDrawer
        isOpen={canvasState.isOpen}
        onClose={handleCloseCanvas}
        title={canvasState.title}
        content={canvasState.content}
        type={canvasState.type}
      />

      {/* 右侧优化验收抽屉 */}
      <RightActionDrawer
        isOpen={isActionDrawerOpen}
        onClose={handleCloseActionDrawer}
        pendingCountChange={(count) => setPendingActionCount(count)}
      />

      {/* 右侧实时蜂群协作看板抽屉 */}
      <SwarmBoardDrawer
        isOpen={isSwarmDrawerOpen}
        onClose={() => setIsSwarmDrawerOpen(false)}
        swarmId={activeSwarmId}
        sessionId={activeConvId}
        initialSwarm={activeSwarmInfo}
        initialMembers={activeSwarmMembers}
        initialMessages={activeSwarmMessages}
        onSwarmUpdated={(nextSwarm, nextMembers) => {
          if (nextSwarm) {
            setActiveSwarmInfo(nextSwarm);
            setActiveSwarmId(nextSwarm.id);
          }
          setActiveSwarmMembers(nextMembers);
        }}
        onDisband={handleDisbandSwarm}
      />

      {/* 全局 Ctrl + K 检索模态框 */}
      <SearchModal
        isOpen={isSearchOpen}
        onClose={handleCloseSearch}
        onSelectResult={handleSelectSearchResult}
      />

      {/* 账号池管理模态框 */}
      <AccountModal
        isOpen={isAccountOpen}
        onClose={handleCloseAccount}
        onRefresh={() => {
          fetchStatusPill();
          fetchActiveModels();
        }}
      />

      {/* 四步跨平台数据迁移与导入向导 (ChatGPT / Claude / GEMINI.md / .cursorrules) */}
      <ImportWizardModal
        isOpen={isSyncOpen}
        onClose={handleCloseSync}
        onSuccess={() => {
          fetchConversations();
        }}
      />

      {/* 设置中心模态框：包含模型自动识别与一键测试、浅色/深色主题外观、回复性格定制 */}
      <SettingsModal
        isOpen={isSettingsOpen}
        onClose={handleCloseSettings}
        initialTab={settingsInitialTab}
        onModelsUpdated={(state) => applyActiveModelsState(state)}
        hasUpdate={Boolean(updateState?.has_update)}
        latestVersion={updateState?.latest_version}
        onOpenUpdateModal={() => setIsUpdateModalOpen(true)}
      />

      {/* 客户端自动版本检测、升级日志与进度条升级弹窗 */}
      <UpdateModal
        isOpen={isUpdateModalOpen}
        onClose={() => setIsUpdateModalOpen(false)}
        initialUpdateState={updateState}
        onUpdateStateChange={(next) => setUpdateState(next)}
      />

      {/* 记忆中枢、多源大模型 API 与 Skill/MCP 扩展管理模态框 */}
      <MemoryHubModal
        isOpen={isMemoryHubOpen}
        onClose={handleCloseMemoryHub}
        onProvidersChanged={() => fetchActiveModels()}
        workspaceId={activeWorkspaceId}
        initialTab={memoryHubInitialTab}
        onSkillsUpdated={() => {
          prefetchWorkspaceSkills(activeWorkspaceId);
          void syncSkillCatalog(activeWorkspaceId);
        }}
      />

      {/* 快捷技能呼出面板与 SOP 明文规程抽屉 */}
      <SkillPickerModal
        workspaceId={activeWorkspaceId}
        isOpen={isSkillPickerOpen}
        onClose={handleCloseSkillPicker}
        onSelectSkill={(cmd) => handleInsertCommandAtCursor(cmd)}
        onViewSop={(sk) => setSelectedSopSkill(sk)}
      />
      <SopDrawer
        skill={selectedSopSkill}
        workspaceId={activeWorkspaceId}
        onClose={handleCloseSopDrawer}
      />

      {/* 会话级 Token 消耗、KV Cache 命中率与本地算力吞吐看板弹窗 */}
      <TokenStatsModal
        isOpen={isTokenStatsModalOpen}
        onClose={() => setIsTokenStatsModalOpen(false)}
        conversationId={activeConvId}
        liveTurnMetrics={messages
          .filter((m) => m.role === 'model' && m.token_stats)
          .map((m) => m.token_stats as TurnTokenMetrics)}
      />

      {/* 「存到Wiki」多源沉淀弹窗 */}
      <SaveToWikiModal
        isOpen={Boolean(saveWikiTarget)}
        onClose={() => setSaveWikiTarget(null)}
        initialContent={saveWikiTarget?.content || ''}
        defaultSourceType={saveWikiTarget?.sourceType || 'chat_decision'}
      />
      </div>
    </ChatErrorBoundary>
  );
}
