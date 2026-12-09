'use client';

import React, { useEffect, useState } from 'react';
import { SkillCategoryTabs, ALL_CATEGORY, filterSkillsByCategory } from './SkillCategoryTabs';
import {
  Layers,
  Sparkles,
  Plus,
  Search,
  BookOpen,
  Terminal,
  Database,
  RotateCw,
  Trash2,
  Puzzle,
  Upload,
} from 'lucide-react';
import { Workspace, SkillItem } from '@/types';
import { apiFetch } from '@/utils/apiClient';
import { useAgentHubRole } from '@/utils/roleAccess';
import { useLanguage } from '@/context/LanguageContext';
import {
  fetchWorkspaceSkills,
  getCachedWorkspaceSkills,
  invalidateWorkspaceSkills,
  subscribeSkillsUpdated,
} from '@/utils/skillCache';
import { SopDrawer } from './SopDrawer';
import { McpServerManager } from './McpServerManager';
import {
  CapabilityPublishWizardModal,
  PublishWizardInitialAsset,
} from './market/CapabilityPublishWizardModal';

interface SkillsViewProps {
  workspace: Workspace | undefined;
}

export function SkillsView({ workspace }: SkillsViewProps) {
  const { t } = useLanguage();
  const { canEdgeClient } = useAgentHubRole();
  const [activeTab, setActiveTab] = useState<'explore' | 'mcp' | 'skills'>('skills');
  const [searchQuery, setSearchQuery] = useState('');
  const [activeCategory, setActiveCategory] = useState(ALL_CATEGORY);
  const [skills, setSkills] = useState<SkillItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [selectedSkill, setSelectedSkill] = useState<SkillItem | null>(null);
  const [isCreating, setIsCreating] = useState(false);
  const [publishWizardAsset, setPublishWizardAsset] = useState<PublishWizardInitialAsset | null>(null);

  // 创建 L2 技能的表单状态
  const [newSkillName, setNewSkillName] = useState('');
  const [newSkillCommand, setNewSkillCommand] = useState('');
  const [newSkillDesc, setNewSkillDesc] = useState('');
  const [newSkillSop, setNewSkillSop] = useState('');
  const [newSkillMcpServers, setNewSkillMcpServers] = useState<string[]>([]);
  const [availableMcpServers, setAvailableMcpServers] = useState<
    Array<{ name: string; description: string; transport: string; enabled: boolean }>
  >([]);

  const fetchAvailableMcps = async () => {
    try {
      const res = await apiFetch('/api/v1/extensions/mcp');
      if (!res.ok) return;
      const data = await res.json();
      const rawMap = data?.mcpServers || {};
      const list = Object.entries(rawMap).map(([srvName, cfg]: [string, any]) => ({
        name: srvName,
        description: String(cfg?.description || ''),
        transport: String(cfg?.transport || cfg?.type || (cfg?.url ? 'streamable-http' : 'stdio')),
        enabled: cfg?.enabled !== false,
      }));
      setAvailableMcpServers(list);
    } catch {
      // 容错忽略
    }
  };

  const fetchSkills = async (forceRefresh = false) => {
    const wsId = workspace?.id;
    if (forceRefresh) {
      invalidateWorkspaceSkills(wsId);
      setLoading(true);
    } else {
      const cached = getCachedWorkspaceSkills(wsId);
      if (cached) {
        setSkills(cached);
        setLoading(false);
      } else {
        setLoading(true);
      }
    }

    try {
      const list = await fetchWorkspaceSkills(wsId, {
        force: true,
        refreshBackend: forceRefresh,
      });
      setSkills(list);
    } catch (e) {
      console.error('拉取技能失败:', e);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (isCreating) {
      void fetchAvailableMcps();
    }
  }, [isCreating]);

  useEffect(() => {
    fetchSkills(false);
    void fetchAvailableMcps();
  }, [workspace?.id]);

  // 订阅技能热更新/回滚广播，同步更新技能列表与当前打开的 SOP 抽屉
  useEffect(() => {
    return subscribeSkillsUpdated(() => {
      const wsId = workspace?.id;
      const latest = getCachedWorkspaceSkills(wsId);
      if (latest) {
        setSkills(latest);
        setSelectedSkill((prev) => {
          if (!prev) return null;
          return (
            latest.find(
              (item) =>
                item.name.toLowerCase() === prev.name.toLowerCase() &&
                item.scope === prev.scope
            ) ||
            latest.find((item) => item.name.toLowerCase() === prev.name.toLowerCase()) ||
            prev
          );
        });
      } else {
        void fetchSkills(false);
      }
    });
  }, [workspace?.id]);

  const handleCreateSkill = async () => {
    if (!workspace || !newSkillName.trim()) return;
    try {
      const res = await apiFetch('/api/v1/skills', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          workspace_id: workspace.id,
          name: newSkillName.trim(),
          command: newSkillCommand.trim() || `/${newSkillName.trim()}`,
          description: newSkillDesc.trim(),
          sop_content: newSkillSop.trim() || '# SOP 执行规程\n\n1. 检查输入契约\n2. 受控执行',
          mcp_servers: newSkillMcpServers,
        }),
      });
      if (res.ok) {
        setIsCreating(false);
        setNewSkillName('');
        setNewSkillCommand('');
        setNewSkillDesc('');
        setNewSkillSop('');
        setNewSkillMcpServers([]);
        await fetchSkills(true);
      }
    } catch (e) {
      console.error('创建技能失败:', e);
    }
  };

  const handleDeleteSkill = async (e: React.MouseEvent, skill: SkillItem) => {
    e.stopPropagation();
    if (!workspace || skill.scope !== 'workspace') return;
    if (!window.confirm(t(`确定要在当前工作区永久删除技能「${skill.name}」吗？相关物理文件将被移除。`))) {
      return;
    }
    try {
      const res = await apiFetch(`/api/v1/skills/${encodeURIComponent(skill.name)}?workspace_id=${workspace.id}`, {
        method: 'DELETE',
      });
      if (res.ok) {
        if (selectedSkill?.name === skill.name) {
          setSelectedSkill(null);
        }
        await fetchSkills(true);
      } else {
        const data = await res.json().catch(() => ({}));
        alert(data.detail || t('删除技能失败'));
      }
    } catch (err) {
      console.error('删除技能失败:', err);
    }
  };

  const filteredSkills = filterSkillsByCategory(skills, activeCategory).filter(
    (s) =>
      s.name.toLowerCase().includes(searchQuery.toLowerCase()) ||
      (s.command && s.command.toLowerCase().includes(searchQuery.toLowerCase())) ||
      (s.description && s.description.toLowerCase().includes(searchQuery.toLowerCase()))
  );

  return (
    <div className="flex-1 flex flex-col h-full bg-background overflow-hidden">
      {/* 第一层：图标，功能名称，功能描述，全局的功能按钮 放在页面顶部右侧 */}
      <div className="p-6 border-b border-border flex items-center justify-between shrink-0 bg-background">
        <div className="flex items-center space-x-2.5">
          <div className="p-2.5 rounded-xl bg-emerald-500/10 text-emerald-500 border border-emerald-500/20">
            <Puzzle className="w-5 h-5" />
          </div>
          <div>
            <h1 className="text-lg font-bold text-foreground flex items-center space-x-2">
              <span>{t('技能与应用 (Skills & MCP)')}</span>
              <span className="px-2 py-0.5 rounded-full text-[11px] bg-emerald-500/10 text-emerald-500 font-mono">
                {skills.length}
              </span>
            </h1>
            <p className="text-xs text-muted-foreground mt-0.5">
              {t('装配标准化执行规程 SOP 技能包与多源外部 MCP 工具链，为智能体赋予确定性行动力。')}
            </p>
          </div>
        </div>

        {/* 全局的功能按钮 放在页面顶部右侧 */}
        <div className="flex items-center space-x-2.5">
          <button
            onClick={() => fetchSkills(true)}
            disabled={loading}
            title={t('重新扫描工作区与全局底座技能')}
            className="flex items-center space-x-1.5 px-3 py-2 rounded-xl border border-border bg-surface-100 hover:bg-surface-200 text-foreground text-xs font-medium transition-all disabled:opacity-50"
          >
            <RotateCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin text-emerald-500' : ''}`} />
            <span>{t('扫描同步')}</span>
          </button>

          {workspace && (
            <button
              onClick={() => {
                setActiveTab('skills');
                setIsCreating(!isCreating);
              }}
              className="flex items-center space-x-1.5 px-4 py-2 rounded-xl bg-emerald-500 hover:bg-emerald-600 text-white text-xs font-semibold shadow-md transition-all active:scale-95"
            >
              <Plus className="w-4 h-4" />
              <span>{isCreating ? t('取消') : t('创建专属技能')}</span>
            </button>
          )}
        </div>
      </div>

      {/* 第二层：功能区切换居右对齐 */}
      <div className="px-6 py-3 border-b border-border bg-surface-100/40 flex items-center justify-between shrink-0">
        <div className="relative w-72">
          <Search className="w-3.5 h-3.5 text-muted-foreground absolute left-3 top-1/2 -translate-y-1/2" />
          <input
            type="text"
            placeholder={t('搜索技能名称或描述...')}
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            className="w-full pl-9 pr-3 py-1.5 rounded-lg bg-surface-200 border border-border text-xs text-foreground placeholder:text-muted-foreground focus:outline-none focus:border-emerald-500 transition-colors"
          />
        </div>

        {/* 功能区切换居右对齐 */}
        <div className="flex items-center space-x-1 p-1 rounded-lg bg-surface-200 border border-border text-xs">
          <button
            onClick={() => setActiveTab('explore')}
            className={`px-3 py-1 rounded-md transition-colors ${
              activeTab === 'explore'
                ? 'bg-surface-card text-foreground font-semibold shadow-sm'
                : 'text-muted-foreground hover:text-foreground'
            }`}
          >
            {t('探索')}
          </button>
          <button
            onClick={() => setActiveTab('mcp')}
            className={`px-3 py-1 rounded-md transition-colors ${
              activeTab === 'mcp'
                ? 'bg-surface-card text-foreground font-semibold shadow-sm'
                : 'text-muted-foreground hover:text-foreground'
            }`}
          >
            {t('关联应用 (MCP)')}
          </button>
          <button
            onClick={() => setActiveTab('skills')}
            className={`px-3 py-1 rounded-md transition-colors ${
              activeTab === 'skills'
                ? 'bg-surface-card text-foreground font-semibold shadow-sm'
                : 'text-muted-foreground hover:text-foreground'
            }`}
          >
            {t('技能 (Skills)')} ({skills.length})
          </button>
        </div>
      </div>

      {/* 第三层：功能操作区 */}
      <div className="flex-1 overflow-y-auto p-6 space-y-6 select-text">

        {/* 新建工作区专属技能表单 */}
        {isCreating && (
          <div className="p-5 rounded-2xl border border-border bg-surface-card shadow-md space-y-4 animate-in fade-in duration-200">
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-semibold text-emerald-600 dark:text-emerald-400">
                {t('在当前工作区定义 L2 专属技能')} (<code>skills/&lt;name&gt;/SKILL.md</code>)
              </h3>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div>
                <label className="block text-xs text-muted-foreground mb-1">{t('技能英文标识 (Folder Name)')}</label>
                <input
                  type="text"
                  value={newSkillName}
                  onChange={(e) => setNewSkillName(e.target.value)}
                  placeholder="e.g. email-assistant"
                  className="w-full text-xs font-mono px-3 py-2 bg-surface-200 border border-border rounded-lg text-foreground focus:outline-none focus:border-accent"
                />
              </div>
              <div>
                <label className="block text-xs text-muted-foreground mb-1">{t('呼出指令 (Command)')}</label>
                <input
                  type="text"
                  value={newSkillCommand}
                  onChange={(e) => setNewSkillCommand(e.target.value)}
                  placeholder="e.g. /mail-assistant"
                  className="w-full text-xs font-mono px-3 py-2 bg-surface-200 border border-border rounded-lg text-foreground focus:outline-none focus:border-accent"
                />
              </div>
            </div>

            <div>
              <label className="block text-xs text-muted-foreground mb-1">{t('功能简述')}</label>
              <input
                type="text"
                value={newSkillDesc}
                onChange={(e) => setNewSkillDesc(e.target.value)}
                placeholder={t('说明该技能在何时触发与解决什么问题...')}
                className="w-full text-xs px-3 py-2 bg-surface-200 border border-border rounded-lg text-foreground focus:outline-none focus:border-accent"
              />
            </div>

            <div>
              <div className="flex items-center justify-between mb-1">
                <label className="block text-xs text-muted-foreground">
                  {t('关联 MCP 服务（可选，支持多选 · 激活技能时自动挂载并放行工具）')}
                </label>
                {newSkillMcpServers.length > 0 && (
                  <button
                    type="button"
                    onClick={() => setNewSkillMcpServers([])}
                    className="text-[11px] text-muted-foreground hover:text-foreground underline"
                  >
                    {t('清空')} ({newSkillMcpServers.length})
                  </button>
                )}
              </div>
              {availableMcpServers.length === 0 ? (
                <div className="text-[11px] text-muted-foreground px-3 py-2 rounded-lg bg-surface-200/60 border border-border">
                  {t('暂未配置 MCP 服务，可先在「关联应用 (MCP)」页签中绑定')}
                </div>
              ) : (
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-1.5 max-h-36 overflow-y-auto p-2 rounded-lg bg-surface-200/50 border border-border">
                  {availableMcpServers.map((srv) => {
                    const checked = newSkillMcpServers.includes(srv.name);
                    return (
                      <label
                        key={srv.name}
                        className={`flex items-center justify-between gap-2 px-2.5 py-1.5 rounded-lg border text-xs cursor-pointer transition-colors ${
                          checked
                            ? 'bg-emerald-500/12 border-emerald-500/50 text-foreground'
                            : 'bg-surface-card border-border/70 text-muted-foreground hover:text-foreground'
                        }`}
                      >
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center gap-1.5">
                            <span className="font-mono font-semibold text-foreground truncate">{srv.name}</span>
                            <span className="text-[9px] px-1 py-0.2 rounded bg-surface-200 border border-border text-muted-foreground shrink-0">
                              {srv.transport}
                            </span>
                            {!srv.enabled && (
                              <span className="text-[9px] px-1 py-0.2 rounded bg-amber-500/15 text-amber-500 shrink-0">
                                已停用
                              </span>
                            )}
                          </div>
                          {srv.description && (
                            <div className="text-[10px] text-muted-foreground truncate mt-0.5">
                              {srv.description}
                            </div>
                          )}
                        </div>
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={(e) => {
                            if (e.target.checked) {
                              setNewSkillMcpServers((prev) =>
                                prev.includes(srv.name) ? prev : [...prev, srv.name]
                              );
                            } else {
                              setNewSkillMcpServers((prev) => prev.filter((item) => item !== srv.name));
                            }
                          }}
                          className="rounded border-border accent-emerald-600 shrink-0"
                        />
                      </label>
                    );
                  })}
                </div>
              )}
            </div>

            <div>
              <label className="block text-xs text-muted-foreground mb-1">{t('SOP 明文执行规程 (Markdown)')}</label>
              <textarea
                value={newSkillSop}
                onChange={(e) => setNewSkillSop(e.target.value)}
                placeholder="# 技能执行规程&#10;&#10;1. 检查环境变量...&#10;2. 调取数据并输出差异报告..."
                rows={4}
                className="w-full text-xs font-mono p-3 bg-surface-200 border border-border rounded-lg text-foreground focus:outline-none focus:border-accent"
              />
            </div>

            <div className="flex justify-end space-x-2 pt-2">
              <button
                onClick={() => setIsCreating(false)}
                className="px-3 py-1.5 rounded-lg bg-surface-100 hover:bg-surface-200 text-xs text-foreground border border-border transition"
              >
                {t('取消')}
              </button>
              <button
                onClick={handleCreateSkill}
                disabled={!newSkillName.trim()}
                className="px-4 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-xs font-medium text-white disabled:opacity-50 transition shadow-sm"
              >
                {t('确认创建')}
              </button>
            </div>
          </div>
        )}

        {/* 技能卡片列表 */}
        {activeTab === 'skills' && (
          <div className="space-y-6">
            <div className="flex items-center justify-between">
              <div>
                <h2 className="text-xl font-bold text-foreground">{t('技能中枢')}</h2>
                <p className="text-xs text-muted-foreground mt-0.5">
                  {t('已加载 L1 全局底座技能与当前工作区 L2 专属技能 (支持同名高优覆盖)')}
                </p>
              </div>

              <div className="relative">
                <Search className="w-3.5 h-3.5 absolute left-3 top-1/2 -translate-y-1/2 text-muted-foreground" />
                <input
                  type="text"
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  placeholder={t('搜索技能或指令...')}
                  className="pl-8 pr-3 py-1.5 text-xs bg-surface-card border border-border rounded-lg text-foreground placeholder-muted-foreground focus:outline-none focus:border-accent w-52 transition"
                />
              </div>
            </div>

            {skills.length > 0 && (
              <SkillCategoryTabs skills={skills} active={activeCategory} onChange={setActiveCategory} />
            )}

            {loading ? (
              <div className="text-center py-12 text-muted-foreground text-xs flex items-center justify-center space-x-2">
                <RotateCw className="w-4 h-4 animate-spin text-emerald-500" />
                <span>{t('正在同步与加载技能列表...')}</span>
              </div>
            ) : filteredSkills.length === 0 ? (
              <div className="text-center py-16 border border-dashed border-border rounded-2xl text-muted-foreground text-xs bg-surface-card/40">
                {t('暂未检索到技能')}
              </div>
            ) : (
              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                {filteredSkills.map((sk) => {
                  const displayCmd = sk.command?.trim()
                    ? (sk.command.startsWith('/') ? sk.command : `/${sk.command}`)
                    : `/${sk.name}`;
                  return (
                    <div
                      key={sk.id}
                      onClick={() => setSelectedSkill(sk)}
                      className="group p-4 rounded-xl border border-border bg-surface-card hover:bg-surface-50 hover:border-border-hover transition flex items-start justify-between cursor-pointer relative shadow-sm"
                    >
                      <div className="flex items-start space-x-3 min-w-0 flex-1 pr-2">
                        <div className="p-2.5 rounded-lg bg-surface-200 text-foreground flex-shrink-0 group-hover:text-emerald-500 transition">
                          <BookOpen className="w-5 h-5" />
                        </div>
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center space-x-2">
                            <h4 className="text-sm font-semibold text-foreground truncate group-hover:text-emerald-600 dark:group-hover:text-emerald-400 transition">
                              {sk.name}
                            </h4>
                            <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-surface-200 text-muted-foreground border border-border/70 flex-shrink-0">
                              v{sk.version || '1.0.0'}
                            </span>
                            {sk.scope === 'workspace' ? (
                              <span className="text-[10px] px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-600 dark:text-emerald-400 border border-emerald-500/30 flex-shrink-0 font-medium">
                                {sk.is_override ? t('工作区重写') : t('工作区专属')}
                              </span>
                            ) : (
                              <span className="text-[10px] px-1.5 py-0.5 rounded bg-surface-200 text-muted-foreground border border-border flex-shrink-0">
                                {t('全局底座')}
                              </span>
                            )}
                          </div>

                          <p className="text-xs text-muted-foreground mt-1 line-clamp-2">
                            {sk.description || t('暂无描述')}
                          </p>
                          {sk.mcp_servers && sk.mcp_servers.length > 0 && (
                            <div className="flex flex-wrap gap-1 mt-1.5">
                              {sk.mcp_servers.map((srv) => (
                                <span
                                  key={srv}
                                  className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-sky-500/10 border border-sky-500/30 text-sky-600 dark:text-sky-400 text-[10px] font-mono"
                                  title={`已关联 MCP 服务: ${srv}`}
                                >
                                  <Puzzle className="w-2.5 h-2.5 shrink-0" />
                                  <span>{srv}</span>
                                </span>
                              ))}
                            </div>
                          )}
                        </div>
                      </div>

                      <div className="flex flex-col items-end space-y-2 flex-shrink-0">
                        <span className="px-2 py-0.5 rounded font-mono text-xs font-semibold bg-surface-200 text-emerald-600 dark:text-emerald-400 border border-border group-hover:border-emerald-500/50 transition">
                          {displayCmd}
                        </span>

                        <div className="flex items-center gap-1 opacity-0 group-hover:opacity-100 transition">
                          {canEdgeClient && !sk.managed_by_master && (
                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation();
                                setPublishWizardAsset({
                                  cap_type: 'skill',
                                  local_id: sk.name,
                                  name: sk.name,
                                  description: sk.description || '',
                                });
                              }}
                              title={t('打包推送此技能至主控能力市场')}
                              className="p-1 rounded hover:bg-emerald-500/15 text-muted-foreground hover:text-emerald-600 transition"
                            >
                              <Upload className="w-3.5 h-3.5" />
                            </button>
                          )}
                          {sk.scope === 'workspace' && workspace && (
                            <button
                              onClick={(e) => handleDeleteSkill(e, sk)}
                              title={t('从工作区删除此技能')}
                              className="p-1 rounded hover:bg-rose-500/15 text-muted-foreground hover:text-rose-600 transition"
                            >
                              <Trash2 className="w-3.5 h-3.5" />
                            </button>
                          )}
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        )}

        {/* MCP 关联应用与服务中枢 */}
        {activeTab === 'mcp' && (
          <McpServerManager
            workspaceId={workspace?.id}
            onServersUpdated={() => {
              invalidateWorkspaceSkills(workspace?.id);
              void fetchAvailableMcps();
            }}
          />
        )}

        {/* 探索市场 */}
        {activeTab === 'explore' && (
          <div className="space-y-4">
            <h2 className="text-xl font-bold text-foreground">{t('探索与扩展技能')}</h2>
            <p className="text-xs text-muted-foreground">
              {t('在当前工作区自定义技能或扩展 MCP 工具链')}
            </p>
            <div className="p-8 border border-dashed border-border rounded-2xl text-center bg-surface-card/40">
              <Sparkles className="w-8 h-8 text-emerald-500 mx-auto mb-2" />
              <p className="text-sm text-foreground font-medium">
                {t('支持导入 Cursor / Claude 格式的 Skill 与 MCP')}
              </p>
              <p className="text-xs text-muted-foreground mt-1">
                {t('在设置页面中可一键载入外部规则或扩展包')}
              </p>
            </div>
          </div>
        )}
      </div>

      {/* SOP 明文抽屉 */}
      <SopDrawer
        skill={selectedSkill}
        workspaceId={workspace?.id}
        onClose={() => setSelectedSkill(null)}
        onSkillDeleted={() => fetchSkills(true)}
        onSkillUpdated={(updated) => {
          setSelectedSkill(updated);
          setSkills((prev) =>
            prev.map((item) =>
              item.name.toLowerCase() === updated.name.toLowerCase() ? { ...item, ...updated } : item
            )
          );
        }}
      />

      {canEdgeClient && (
        <CapabilityPublishWizardModal
          open={Boolean(publishWizardAsset)}
          initialAsset={publishWizardAsset}
          onClose={() => setPublishWizardAsset(null)}
        />
      )}
    </div>
  );
}
