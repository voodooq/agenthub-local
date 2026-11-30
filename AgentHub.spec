# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_submodules
from PyInstaller.utils.hooks import collect_all

datas = [('E:/work/geminihub-local/frontend/out', 'static'), ('E:/work/geminihub-local/build/_clean_backend', 'backend'), ('E:/work/geminihub-local/version.json', '.'), ('E:/work/geminihub-local/build/_clean_skills', 'skills'), ('E:/work/geminihub-local/assets', 'assets'), ('E:/work/geminihub-local/build/_clean_mcp/mcp_servers.json', '.')]
binaries = []
hiddenimports = ['openpyxl', 'backend.main', 'backend.app.api.router', 'backend.app.api.v1.artifacts', 'backend.app.api.v1.experiences', 'backend.app.api.v1.memories', 'backend.app.api.v1.skills', 'backend.app.api.v1.system', 'backend.app.api.v1.loop', 'backend.app.api.v1.kb_lifecycle', 'backend.app.api.v1.external_expert_gateway', 'backend.app.api.v1.wiki', 'backend.app.api.v1.audio', 'backend.app.api.v1.mobile', 'backend.app.api.v1.swarms', 'backend.app.api.v1.conversations', 'backend.app.api.v1.biz_sql', 'backend.app.sql', 'backend.app.sql.auto_ontology_client', 'backend.app.agent.runtime', 'backend.app.agent.context_builder', 'backend.app.agent.policy_interceptor', 'backend.app.agent.tool_protocol', 'backend.app.agent.shell_executor', 'backend.app.agent.ui_operator', 'backend.app.core.runtime_paths', 'backend.app.repository.db', 'backend.app.repository.artifact_repository', 'backend.app.repository.conversation_repository', 'backend.app.repository.message_repository', 'backend.app.repository.workspace_repository', 'backend.app.repository.loop_run_repository', 'backend.app.repository.scheduled_repository', 'backend.app.repository.search_repository', 'backend.app.service.engine_pool', 'backend.app.service.audit_service', 'backend.app.service.attachment_service', 'backend.app.service.enrichment_queue', 'backend.app.repository.master_repository', 'backend.app.repository.edge_repository', 'backend.app.schema.master_edge_schema', 'backend.app.service.master.crypto_issuer', 'backend.app.service.master.edge_auth_guard', 'backend.app.service.master.market_gate_service', 'backend.app.service.master.audit_risk_service', 'backend.app.service.master.retro_inbox_service', 'backend.app.service.edge.policy_guard', 'backend.app.service.edge.schema_overlay_service', 'backend.app.service.edge.heartbeat_agent', 'backend.app.service.edge.telemetry_flusher', 'backend.app.service.edge.retro_distiller', 'backend.app.service.edge.runbook_runner', 'backend.app.service.edge.ssh_ops_executor', 'backend.app.api.v1.master_edge', 'backend.app.api.v1.master_admin', 'backend.app.api.v1.edge', 'cryptography', 'backend.app.wiki', 'backend.app.wiki.storage_manager', 'backend.app.wiki.incremental_compiler', 'backend.app.memory', 'backend.app.memory.long_term', 'backend.app.memory.policy_guard', 'backend.app.memory.ledger', 'backend.app.memory.fact_manager', 'backend.app.memory.session_summary', 'backend.app.memory.workspace_fts', 'backend.app.skills', 'backend.app.skills.skill_service', 'backend.app.skills.experience_distiller', 'backend.app.extensions.skill_loader', 'backend.app.extensions.mcp_manager', 'backend.app.schema.chat_schema', 'backend.app.schema.loop_schema', 'backend.app.providers', 'backend.app.providers.light_llm_router', 'backend.app.kb.version_helper', 'backend.app.kb.manager', 'backend.app.kb.storage', 'backend.app.kb.package', 'backend.app.kb.exchange', 'backend.app.kb.upgrade_service', 'backend.app.search.query_rewriter', 'backend.app.search.text_quality_gate', 'backend.app.search.raptor_tree', 'backend.app.search.intent_router', 'backend.app.search.rule_extractor', 'backend.app.search.rule_profiles', 'backend.app.search.expert_kb_router', 'backend.app.search.multi_kb_router', 'backend.app.search.hype_worker', 'backend.app.search.temporal_reranker']
hiddenimports += collect_submodules('openpyxl')
hiddenimports += collect_submodules('et_xmlfile')
tmp_ret = collect_all('webview')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('uvicorn')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('fastapi')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('starlette')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('pydantic')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('pydantic_settings')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('psutil')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('aiosqlite')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('httpx')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('requests')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('clr_loader')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('pythonnet')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]


a = Analysis(
    ['E:/work/geminihub-local/desktop_app.py'],
    pathex=['E:/work/geminihub-local/backend'],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['pandas', 'numpy', 'scipy', 'matplotlib', 'pytest', '_pytest', 'tkinter', 'IPython', 'jupyter', 'notebook', 'setuptools.tests'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='AgentHub',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['E:/work/geminihub-local/assets/app_icon.ico'],
)
