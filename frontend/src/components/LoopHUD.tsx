'use client';

import React, { useEffect, useState } from 'react';
import {
  TaskLoopResponse,
  LoopStatus,
  ExperienceProposalItem,
  ExperienceProposalTargetSkillOption,
} from '@/types';
import { apiFetch } from '@/utils/apiClient';
import { useLanguage } from '@/context/LanguageContext';
import { ExperienceProposalCard } from '@/components/ExperienceProposalCard';

interface LoopHUDProps {
  loop: TaskLoopResponse | null;
  onRefresh?: () => void;
  onResumeRun?: (loop: TaskLoopResponse) => void;
}

export function LoopHUD({ loop, onRefresh, onResumeRun }: LoopHUDProps) {
  const { t } = useLanguage();
  const [isExpanded, setIsExpanded] = useState(false);
  const [loadingAction, setLoadingAction] = useState<string | null>(null);
  const [distillFeedback, setDistillFeedback] = useState<string | null>(null);
  const [distillProposal, setDistillProposal] = useState<ExperienceProposalItem | null>(null);
  const [distillAvailableSkills, setDistillAvailableSkills] = useState<
    ExperienceProposalTargetSkillOption[]
  >([]);

  useEffect(() => {
    setDistillProposal(null);
    setDistillAvailableSkills([]);
    setDistillFeedback(null);
    setIsExpanded(false);
  }, [loop?.id]);

  useEffect(() => {
    if (loop && loop.loop_status !== 'completed') {
      setDistillProposal(null);
    }
  }, [loop?.loop_status, loop]);

  if (!loop || loop.loop_status === 'idle') {
    return null;
  }

  const handleControl = async (action: 'pause' | 'resume' | 'abort' | 'complete' | 'archive') => {
    setLoadingAction(action);
    try {
      await apiFetch(`/api/v1/loop/${loop.id}/action`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action }),
      });
      if (action === 'archive' || action === 'abort') {
        setDistillProposal(null);
        setDistillFeedback(null);
      }
      if (onRefresh) onRefresh();
      if (action === 'resume' && onResumeRun) {
        onResumeRun(loop);
      }
    } catch (e) {
      console.error('控制任务循环失败:', e);
    } finally {
      setLoadingAction(null);
    }
  };

  const handleDistillSkill = async () => {
    // 若面板已在顶部引擎栏下方原地展开，点击按钮可快速切换收起
    if (distillProposal && distillProposal.loop_id === loop.id) {
      setDistillProposal(null);
      setDistillFeedback(null);
      return;
    }

    setLoadingAction('distill');
    setDistillFeedback(null);
    try {
      const res = await apiFetch(`/api/v1/loop/${loop.id}/distill-skill`, {
        method: 'POST',
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setDistillFeedback(data.detail || t('暂无可提炼的执行轨迹'));
        return;
      }
      if (data.proposal) {
        setIsExpanded(false);
        const prop = data.proposal as ExperienceProposalItem;
        setDistillProposal(prop);
        setDistillAvailableSkills(
          Array.isArray(prop.available_skills)
            ? prop.available_skills
            : Array.isArray(data.available_skills)
            ? data.available_skills
            : []
        );
        setDistillFeedback(null);
      }
    } catch (e) {
      console.error('手动沉淀 Skill 失败:', e);
      setDistillFeedback(t('沉淀请求失败'));
    } finally {
      setLoadingAction(null);
    }
  };

  const getStatusBadge = (status: LoopStatus) => {
    switch (status) {
      case 'planning':
        return { text: t('规划子任务中'), color: 'bg-blue-500/10 text-blue-700 dark:text-blue-400 border-blue-500/20' };
      case 'executing':
        return { text: t('具身执行中'), color: 'bg-emerald-500/10 text-emerald-700 dark:text-emerald-400 border-emerald-500/20' };
      case 'verifying':
        return { text: t('客观验收中 (DoD)'), color: 'bg-purple-500/10 text-purple-700 dark:text-purple-400 border-purple-500/20' };
      case 'reflecting':
        return { text: t('自愈反思中'), color: 'bg-amber-500/10 text-amber-700 dark:text-amber-400 border-amber-500/20' };
      case 'waiting_approval':
        return loop.pending_approval_call
          ? { text: t('等待人工审批'), color: 'bg-rose-500/10 text-rose-700 dark:text-rose-400 border-rose-500/20 animate-pulse' }
          : { text: t('等待确认决策'), color: 'bg-amber-500/10 text-amber-700 dark:text-amber-400 border-amber-500/20 animate-pulse' };
      case 'completed':
        return { text: t('任务已交付并验收'), color: 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 border-emerald-500/30' };
      case 'failed':
        return { text: t('熔断或终止'), color: 'bg-red-500/10 text-red-700 dark:text-red-400 border-red-500/20' };
      case 'paused':
        return { text: t('已暂停'), color: 'bg-surface-200 text-muted-foreground border-border' };
      default:
        return { text: status, color: 'bg-surface-200 text-muted-foreground border-border' };
    }
  };

  const badge = getStatusBadge(loop.loop_status);

  return (
    <div className="w-full mb-3 rounded-xl border border-border bg-surface-card shadow-sm overflow-hidden transition-all duration-200">
      <div className="flex flex-wrap items-center justify-between gap-2 px-3.5 py-2">
        <div className="flex flex-wrap items-center gap-2 min-w-0 flex-1">
          <div className="flex items-center space-x-2 shrink-0 whitespace-nowrap">
            <span className="relative flex h-2.5 w-2.5 shrink-0">
              {['executing', 'planning', 'verifying', 'reflecting'].includes(loop.loop_status) && (
                <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-emerald-400 opacity-75"></span>
              )}
              <span className={`relative inline-flex rounded-full h-2.5 w-2.5 ${
                loop.loop_status === 'waiting_approval'
                  ? loop.pending_approval_call
                    ? 'bg-rose-500'
                    : 'bg-amber-500'
                  : loop.loop_status === 'completed'
                    ? 'bg-emerald-500'
                    : loop.loop_status === 'failed'
                      ? 'bg-red-500'
                      : 'bg-emerald-500'
              }`}></span>
            </span>
            <span className="text-xs font-semibold tracking-wider uppercase text-muted-foreground whitespace-nowrap">
              {t('Loop 自主领航舱')}
            </span>
          </div>

          <span className={`text-[11px] px-2 py-0.5 rounded-full border font-medium whitespace-nowrap shrink-0 ${badge.color}`}>
            {badge.text}
          </span>

          <span className="text-[11px] text-muted-foreground bg-surface-200 px-2 py-0.5 rounded border border-border whitespace-nowrap shrink-0">
            {t('轮次')}: {loop.current_iteration} / {Math.max(loop.max_iterations || 10, loop.current_iteration || 0)}
          </span>

          <span className="text-xs text-foreground truncate min-w-[100px] max-w-[280px] sm:max-w-[420px] font-mono">
            {loop.goal_prompt}
          </span>

          {loop.loop_status === 'executing' && loop.scratchpad_md?.includes('Sub-Agent') && (
            <span className="text-[10px] px-2 py-0.5 rounded-full bg-surface-200 border border-border text-foreground font-mono flex items-center space-x-1 shrink-0 whitespace-nowrap">
              <span className="w-1.5 h-1.5 rounded-full bg-foreground animate-pulse"></span>
              <span>只读侦察兵并发中</span>
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-1.5 flex-shrink-0 whitespace-nowrap">
          {['executing', 'planning', 'verifying', 'reflecting'].includes(loop.loop_status) && (
            <button
              onClick={() => handleControl('complete')}
              disabled={loadingAction !== null}
              className="text-[11px] px-2.5 py-1 rounded bg-emerald-600 hover:bg-emerald-500 text-white font-medium shadow-sm transition flex items-center space-x-1"
              title={t('确认本次任务已满足预期，标记完成并归档')}
            >
              <span>{loadingAction === 'complete' ? '...' : t('验收通过')}</span>
            </button>
          )}

          {loop.loop_status === 'executing' && (
            <button
              onClick={() => handleControl('pause')}
              disabled={loadingAction !== null}
              className="text-[11px] px-2.5 py-1 rounded bg-surface-100 hover:bg-surface-200 text-foreground border border-border transition"
              title={t('暂停循环')}
            >
              {loadingAction === 'pause' ? '...' : t('暂停')}
            </button>
          )}

          {loop.loop_status === 'paused' && (
            <button
              onClick={() => handleControl('resume')}
              disabled={loadingAction !== null}
              className="text-[11px] px-2.5 py-1 rounded bg-emerald-500/15 hover:bg-emerald-500/25 text-emerald-600 dark:text-emerald-400 border border-emerald-500/30 transition"
              title={t('继续执行')}
            >
              {loadingAction === 'resume' ? '...' : t('继续')}
            </button>
          )}

          {['executing', 'planning', 'verifying', 'reflecting', 'paused', 'waiting_approval'].includes(loop.loop_status) && (
            <button
              onClick={() => handleControl('abort')}
              disabled={loadingAction !== null}
              className="text-[11px] px-2.5 py-1 rounded bg-rose-500/10 hover:bg-rose-500/20 text-rose-600 dark:text-rose-400 border border-rose-500/30 transition"
              title={t('强行终止')}
            >
              {loadingAction === 'abort' ? '...' : t('终止')}
            </button>
          )}

          {loop.loop_status === 'completed' && Boolean(loop.distillable) && (
            <button
              onClick={handleDistillSkill}
              disabled={loadingAction !== null}
              className={`text-[11px] px-2.5 py-1 rounded border font-medium transition flex items-center space-x-1 ${
                distillProposal && distillProposal.loop_id === loop.id
                  ? 'bg-emerald-600 text-white border-emerald-500 shadow-sm'
                  : 'bg-emerald-500/15 hover:bg-emerald-500/25 text-emerald-700 dark:text-emerald-300 border-emerald-500/30'
              }`}
              title={t('将该闭环任务提炼为标准化可复用 Skill（先预览 Diff，确认后落盘）')}
            >
              <span>
                {loadingAction === 'distill'
                  ? '...'
                  : distillProposal && distillProposal.loop_id === loop.id
                    ? `🔼 ${t('收起 Skill 预览')}`
                    : `🧩 ${t('沉淀为可复用 Skill')}`}
              </span>
            </button>
          )}

          {['completed', 'failed', 'paused'].includes(loop.loop_status) && (
            <button
              onClick={() => handleControl('archive')}
              disabled={loadingAction !== null}
              className="text-[11px] px-2.5 py-1 rounded bg-surface-100 hover:bg-surface-200 text-foreground border border-border transition flex items-center space-x-1"
              title={t('归档并收起此长程任务领航舱')}
            >
              <span>{loadingAction === 'archive' ? '...' : t('归档收起')}</span>
            </button>
          )}

          <button
            onClick={() => setIsExpanded(!isExpanded)}
            className="text-[11px] px-2 py-1 rounded bg-surface-100 hover:bg-surface-200 text-foreground border border-border transition"
          >
            {isExpanded ? t('收起清单') : t('查看清单')}
          </button>
        </div>
      </div>

      {distillFeedback && (
        <div className="px-4 py-1.5 border-t border-border bg-emerald-500/5 text-[11px] text-emerald-600 dark:text-emerald-300 flex items-center justify-between">
          <span>{distillFeedback}</span>
          <button
            type="button"
            onClick={() => setDistillFeedback(null)}
            className="text-[11px] text-muted-foreground hover:text-foreground ml-3"
          >
            ✕
          </button>
        </div>
      )}

      {isExpanded && loop.scratchpad_md && (
        <div className="px-4 py-3 border-t border-border bg-surface-200/50 text-xs font-mono text-foreground max-h-48 overflow-y-auto whitespace-pre-wrap leading-relaxed select-text">
          {loop.scratchpad_md}
        </div>
      )}

      {distillProposal && loop.loop_status === 'completed' && (
        <div className="max-h-[65vh] overflow-y-auto">
          <ExperienceProposalCard
            key={distillProposal.id}
            proposal={distillProposal}
            availableSkills={distillAvailableSkills}
            embeddedInLoop
            onClose={() => {
              setDistillProposal(null);
              setDistillFeedback(null);
            }}
            onResolved={(_proposalId, action, updated) => {
              setDistillProposal(null);
              if (action === 'applied') {
                const skillIdOrName = updated?.target_skill_id || updated?.proposed_skill_name;
                const skillTag = skillIdOrName ? `/${skillIdOrName}` : 'Skill 知识库';
                const verTag = updated?.applied_version ? ` (v${updated.applied_version})` : '';
                setDistillFeedback(`✨ 经验已确认落盘并热加载至 ${skillTag}${verTag}`);
              } else {
                setDistillFeedback(null);
              }
            }}
          />
        </div>
      )}
    </div>
  );
}

