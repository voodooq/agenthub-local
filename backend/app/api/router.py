"""
API 汇总路由分发模块
"""
from fastapi import APIRouter
from .v1 import (
    health, accounts, conversations, chat, search, quota, audit, oauth,
    models, settings, sync, system, memories, workspaces, loop, skills,
    artifacts, scheduled, experiences, agents, swarms, processes, knowledge,
    kb_lifecycle, external_expert_gateway, wiki, audio, mobile, biz_sql, schema_profiles, dialogue_wiki, personal_assistant,
    master_edge, master_admin, edge, desktop, workspace_files
)

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(health.router)
api_router.include_router(knowledge.router)
api_router.include_router(kb_lifecycle.router)
api_router.include_router(external_expert_gateway.router)
api_router.include_router(wiki.router)
api_router.include_router(schema_profiles.router)
api_router.include_router(dialogue_wiki.router)
api_router.include_router(personal_assistant.router)
api_router.include_router(master_edge.router)
api_router.include_router(master_admin.router)
api_router.include_router(edge.router)
api_router.include_router(audio.router)
api_router.include_router(mobile.router)
api_router.include_router(biz_sql.router)
api_router.include_router(processes.router)
api_router.include_router(agents.router)
api_router.include_router(swarms.router)
api_router.include_router(workspaces.router)
api_router.include_router(workspace_files.router)
api_router.include_router(loop.router)
api_router.include_router(skills.router)
api_router.include_router(experiences.router)
api_router.include_router(artifacts.router)
api_router.include_router(scheduled.router)
api_router.include_router(accounts.router)
api_router.include_router(conversations.router)
api_router.include_router(chat.router)
api_router.include_router(search.router)
api_router.include_router(quota.router)
api_router.include_router(audit.router)
api_router.include_router(oauth.router)
api_router.include_router(models.router)
api_router.include_router(settings.router)
api_router.include_router(sync.router)
api_router.include_router(system.router)
api_router.include_router(memories.router)
api_router.include_router(desktop.router)
