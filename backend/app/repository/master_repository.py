"""
主控端（Master Hub）纯异步 SQLite 仓储层（8 张核心表 + 部分唯一索引）。
严格遵循分层规范：仅封装数据库 DDL 与纯 CRUD，不含鉴权或密码学编排逻辑。
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid
from typing import Any

from .db import db_manager

_SEMVER_RE = re.compile(r"^\s*v?(\d+)(?:\.(\d+))?(?:\.(\d+))?")


def parse_semver_tuple(ver: str) -> tuple[int, int, int] | None:
    """将宽松 SemVer（如 v1.0.2 / 1.0 / 1.0.0）解析为三元组，无法解析返回 None。"""
    clean = (ver or "").strip()
    if not clean:
        return None
    m = _SEMVER_RE.match(clean)
    if not m:
        return None
    return (
        int(m.group(1)),
        int(m.group(2) or 0),
        int(m.group(3) or 0),
    )


def compare_semver(ver_a: str, ver_b: str) -> int:
    """比较两个版本号大小：a > b 返回 1，a < b 返回 -1，相等或不可比时退化字符串比对。"""
    ta = parse_semver_tuple(ver_a)
    tb = parse_semver_tuple(ver_b)
    if ta is not None and tb is not None:
        return (ta > tb) - (ta < tb)
    sa = (ver_a or "").strip().lstrip("vV")
    sb = (ver_b or "").strip().lstrip("vV")
    return (sa > sb) - (sa < sb)


def bump_semver_patch(ver: str) -> str:
    """将版本号规范递增补丁位（如 1.0.0 -> 1.0.1；空串返回 1.0.0）。"""
    clean = (ver or "").strip()
    if not clean:
        return "1.0.0"
    tup = parse_semver_tuple(clean)
    if tup is not None:
        return f"{tup[0]}.{tup[1]}.{tup[2] + 1}"
    return f"{clean.lstrip('vV')}.1"


def max_semver(versions: list[str]) -> str:
    """从一组版本号中选出最大 SemVer（全部为空则返回空字符串）。"""
    best = ""
    for raw in versions:
        cand = (raw or "").strip().lstrip("vV")
        if not cand:
            continue
        if not best or compare_semver(cand, best) > 0:
            best = cand
    return best


class MasterRepository:
    """主控端控制面异步数据仓储（8 表结构）。"""

    @staticmethod
    async def ensure_tables(conn: Any) -> None:
        """幂等创建主控端 8 张核心表及部分唯一索引。"""
        # 1. 客户端节点与双门禁状态表（移除列级 UNIQUE，改用部分唯一索引支持吊销后同机重新激活）
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS master_client_nodes (
                node_id                   TEXT PRIMARY KEY,
                node_name                 TEXT NOT NULL,
                org_name                  TEXT NOT NULL DEFAULT '',
                activation_token_hash     TEXT NOT NULL DEFAULT '',
                device_fingerprint_hash   TEXT NOT NULL DEFAULT '',
                node_sign_pubkey          TEXT NOT NULL DEFAULT '',
                node_enc_pubkey           TEXT NOT NULL DEFAULT '',
                client_version            TEXT NOT NULL DEFAULT '1.8.0',
                bound_role                TEXT NOT NULL DEFAULT 'guest',
                bound_scope_json          TEXT NOT NULL DEFAULT '{}',
                status                    TEXT NOT NULL DEFAULT 'PENDING_ACTIVATE',
                market_access_status      TEXT NOT NULL DEFAULT 'LOCKED',
                market_access_expires_at  REAL,
                catalog_scope_json        TEXT NOT NULL DEFAULT '[]',
                policy_version            INTEGER NOT NULL DEFAULT 1,
                last_audit_seq            INTEGER NOT NULL DEFAULT 0,
                last_audit_hash           TEXT NOT NULL DEFAULT '',
                last_heartbeat_at         REAL,
                created_at                REAL NOT NULL,
                updated_at                REAL NOT NULL
            )
            """
        )
        await conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_master_active_device_fp
                ON master_client_nodes(device_fingerprint_hash)
                WHERE status != 'REVOKED' AND device_fingerprint_hash != ''
            """
        )

        # 2. 市场准入申请与 4 项自动体检记录表
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS master_market_requests (
                request_id                TEXT PRIMARY KEY,
                node_id                   TEXT NOT NULL,
                device_fingerprint_hash   TEXT NOT NULL,
                client_version            TEXT NOT NULL,
                auto_check_passed         INTEGER NOT NULL DEFAULT 0,
                auto_check_report_json    TEXT NOT NULL DEFAULT '{}',
                apply_reason              TEXT NOT NULL DEFAULT '',
                status                    TEXT NOT NULL DEFAULT 'PENDING',
                reviewed_by               TEXT NOT NULL DEFAULT '',
                review_note               TEXT NOT NULL DEFAULT '',
                reviewed_at               REAL,
                created_at                REAL NOT NULL
            )
            """
        )

        # 3. 能力目录元信息主表（元信息与多版本快照物理分离）
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS master_capabilities (
                cap_id                    TEXT PRIMARY KEY,
                cap_type                  TEXT NOT NULL,
                name                      TEXT NOT NULL,
                domain                    TEXT NOT NULL DEFAULT 'general',
                description               TEXT NOT NULL DEFAULT '',
                published_version         TEXT NOT NULL DEFAULT '',
                latest_draft_version      TEXT NOT NULL DEFAULT '',
                readonly_vault_ref        TEXT NOT NULL DEFAULT '',
                owner_node_id             TEXT NOT NULL DEFAULT '',
                catalog_visibility        TEXT NOT NULL DEFAULT 'PUBLIC',
                bundle_summary_json       TEXT NOT NULL DEFAULT '{}',
                status                    TEXT NOT NULL DEFAULT 'DRAFT',
                created_at                REAL NOT NULL,
                updated_at                REAL NOT NULL
            )
            """
        )

        # 4. 能力多版本不可变快照与测试门禁表
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS master_capability_versions (
                version_id                TEXT PRIMARY KEY,
                cap_id                    TEXT NOT NULL,
                version                   TEXT NOT NULL,
                status                    TEXT NOT NULL DEFAULT 'DRAFT',
                test_passed               INTEGER NOT NULL DEFAULT 0,
                test_report_json          TEXT NOT NULL DEFAULT '{}',
                oss_object_key            TEXT NOT NULL DEFAULT '',
                artifact_sha256           TEXT NOT NULL DEFAULT '',
                sanitized_meta_json       TEXT NOT NULL DEFAULT '{}',
                access_policies_json      TEXT NOT NULL DEFAULT '{}',
                source_retro_ids_json     TEXT NOT NULL DEFAULT '[]',
                change_log                TEXT NOT NULL DEFAULT '',
                created_at                REAL NOT NULL,
                published_at              REAL,
                UNIQUE(cap_id, version)
            )
            """
        )
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_master_cap_ver_lookup ON master_capability_versions(cap_id, status)"
        )

        # 5. 主控只读凭据保险箱表
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS master_readonly_vault (
                vault_id                  TEXT PRIMARY KEY,
                cap_id                    TEXT NOT NULL,
                node_id                   TEXT NOT NULL DEFAULT '*',
                conn_type                 TEXT NOT NULL,
                encrypted_conn_json       TEXT NOT NULL,
                status                    TEXT NOT NULL DEFAULT 'ACTIVE',
                updated_at                REAL NOT NULL
            )
            """
        )

        # 6. 节点能力单项授权表
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS master_node_entitlements (
                id                        INTEGER PRIMARY KEY AUTOINCREMENT,
                node_id                   TEXT NOT NULL,
                cap_id                    TEXT NOT NULL,
                granted_version           TEXT NOT NULL,
                pin_version               INTEGER NOT NULL DEFAULT 0,
                status                    TEXT NOT NULL DEFAULT 'PENDING',
                apply_reason              TEXT NOT NULL DEFAULT '',
                expires_at                REAL,
                granted_by                TEXT NOT NULL DEFAULT '',
                updated_at                REAL NOT NULL,
                UNIQUE(node_id, cap_id)
            )
            """
        )

        # 7. 边缘审计上报与哈希链核验表
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS master_edge_audit_logs (
                log_id                    TEXT PRIMARY KEY,
                node_id                   TEXT NOT NULL,
                chain_seq                 INTEGER NOT NULL,
                level                     TEXT NOT NULL,
                event_type                TEXT NOT NULL,
                summary_json              TEXT NOT NULL,
                sql_text                  TEXT NOT NULL DEFAULT '',
                rule_hits_json            TEXT NOT NULL DEFAULT '[]',
                prev_hash                 TEXT NOT NULL,
                curr_hash                 TEXT NOT NULL,
                chain_valid               INTEGER NOT NULL DEFAULT 1,
                client_created_at         REAL NOT NULL,
                ingested_at               REAL NOT NULL,
                UNIQUE(node_id, chain_seq)
            )
            """
        )
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_master_audit_node_time ON master_edge_audit_logs(node_id, ingested_at DESC)"
        )
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_master_audit_level ON master_edge_audit_logs(level, ingested_at DESC)"
        )

        # 8. 边缘操作复盘回传与优化待办表
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS master_retrospectives (
                retro_id                  TEXT PRIMARY KEY,
                node_id                   TEXT NOT NULL,
                cap_id                    TEXT NOT NULL DEFAULT '',
                intent_category           TEXT NOT NULL,
                outcome                   TEXT NOT NULL,
                root_cause_tags_json      TEXT NOT NULL DEFAULT '[]',
                sql_skeleton              TEXT NOT NULL DEFAULT '',
                tool_trace_json           TEXT NOT NULL DEFAULT '[]',
                local_overlay_diff_json   TEXT NOT NULL DEFAULT '[]',
                improvement_suggestion    TEXT NOT NULL DEFAULT '',
                cluster_key               TEXT NOT NULL DEFAULT '',
                triage_status             TEXT NOT NULL DEFAULT 'OPEN',
                created_at                REAL NOT NULL
            )
            """
        )
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_master_retro_cluster ON master_retrospectives(cap_id, triage_status, cluster_key)"
        )

        # 9. 能力与版本多维指标聚合表
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS master_capability_metrics (
                cap_id                    TEXT NOT NULL,
                version                   TEXT NOT NULL,
                download_count            INTEGER NOT NULL DEFAULT 0,
                invocation_count        INTEGER NOT NULL DEFAULT 0,
                success_count             INTEGER NOT NULL DEFAULT 0,
                error_count               INTEGER NOT NULL DEFAULT 0,
                positive_feedback_count   INTEGER NOT NULL DEFAULT 0,
                negative_feedback_count   INTEGER NOT NULL DEFAULT 0,
                last_used_at              REAL,
                updated_at                REAL NOT NULL,
                PRIMARY KEY(cap_id, version)
            )
            """
        )

        # 10. 客户端显式评价与智能体自动脱敏反馈表
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS master_capability_feedbacks (
                feedback_id               TEXT PRIMARY KEY,
                cap_id                    TEXT NOT NULL,
                cap_version               TEXT NOT NULL DEFAULT '',
                node_id                   TEXT NOT NULL,
                source_type               TEXT NOT NULL DEFAULT 'user_rating',
                rating                    INTEGER NOT NULL DEFAULT 0,
                category                  TEXT NOT NULL DEFAULT 'general',
                comment                   TEXT NOT NULL DEFAULT '',
                context_digest            TEXT NOT NULL DEFAULT '',
                cluster_key               TEXT NOT NULL DEFAULT '',
                triage_status             TEXT NOT NULL DEFAULT 'OPEN',
                adopted_version           TEXT NOT NULL DEFAULT '',
                created_at                REAL NOT NULL
            )
            """
        )
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_master_cap_fb_lookup ON master_capability_feedbacks(cap_id, triage_status, created_at DESC)"
        )

        # 幂等迁移：为既有的核心主控表补充发布权限、所属节点、包体积及版本追踪列
        migrations: dict[str, list[tuple[str, str]]] = {
            "master_client_nodes": [
                ("can_publish_market", "INTEGER NOT NULL DEFAULT 0"),
                ("auto_publish_market", "INTEGER NOT NULL DEFAULT 0"),
                ("active_sessions_count", "INTEGER NOT NULL DEFAULT 0"),
                ("current_activity_type", "TEXT NOT NULL DEFAULT 'idle'"),
                ("lease_ttl_hours", "INTEGER NOT NULL DEFAULT 72"),
                ("activation_token_expires_at", "REAL NOT NULL DEFAULT 0"),
                ("last_lease_renewed_at", "REAL NOT NULL DEFAULT 0"),
            ],
            "master_capabilities": [
                ("owner_node_id", "TEXT NOT NULL DEFAULT ''"),
                ("catalog_visibility", "TEXT NOT NULL DEFAULT 'PUBLIC'"),
                ("bundle_summary_json", "TEXT NOT NULL DEFAULT '{}'"),
            ],
            "master_capability_versions": [
                ("artifact_size_bytes", "INTEGER NOT NULL DEFAULT 0"),
                ("artifact_pruned", "INTEGER NOT NULL DEFAULT 0"),
            ],
            "master_node_entitlements": [
                ("installed_version", "TEXT NOT NULL DEFAULT ''"),
                ("last_installed_at", "REAL"),
            ],
            "master_edge_audit_logs": [
                ("cap_id", "TEXT NOT NULL DEFAULT ''"),
                ("cap_version", "TEXT NOT NULL DEFAULT ''"),
            ],
        }
        for tbl, cols_spec in migrations.items():
            col_cur = await conn.execute(f"PRAGMA table_info({tbl})")
            existing_cols = {str(r["name"]) for r in await col_cur.fetchall()}
            for col_name, col_ddl in cols_spec:
                if col_name not in existing_cols:
                    await conn.execute(f"ALTER TABLE {tbl} ADD COLUMN {col_name} {col_ddl}")

        dashboard_indexes = (
            "CREATE INDEX IF NOT EXISTS idx_master_audit_cap_time ON master_edge_audit_logs(cap_id, ingested_at DESC)",
            "CREATE INDEX IF NOT EXISTS idx_master_nodes_heartbeat ON master_client_nodes(last_heartbeat_at DESC)",
            "CREATE INDEX IF NOT EXISTS idx_master_audit_ingested ON master_edge_audit_logs(ingested_at DESC)",
            "CREATE INDEX IF NOT EXISTS idx_master_market_req_created ON master_market_requests(created_at DESC)",
            "CREATE INDEX IF NOT EXISTS idx_master_entitlements_updated ON master_node_entitlements(updated_at DESC)",
            "CREATE INDEX IF NOT EXISTS idx_master_cap_fb_created ON master_capability_feedbacks(created_at DESC)",
            "CREATE INDEX IF NOT EXISTS idx_master_retro_created ON master_retrospectives(created_at DESC)",
            "CREATE INDEX IF NOT EXISTS idx_master_cap_ver_created ON master_capability_versions(created_at DESC)",
        )
        for idx_sql in dashboard_indexes:
            await conn.execute(idx_sql)
        await conn.commit()

    # ────────────────────────── 节点管理 CRUD ──────────────────────────

    @staticmethod
    async def create_node_record(
        *,
        node_id: str,
        node_name: str,
        org_name: str,
        activation_token_hash: str,
        bound_role: str,
        bound_scope_json: str,
        lease_ttl_hours: int = 72,
        activation_token_expires_at: float = 0.0,
    ) -> dict[str, Any]:
        now = time.time()
        eff_lease_hours = max(24, min(720, lease_ttl_hours or 72))
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            await conn.execute(
                """
                INSERT INTO master_client_nodes (
                    node_id, node_name, org_name, activation_token_hash,
                    activation_token_expires_at, lease_ttl_hours,
                    bound_role, bound_scope_json, status, market_access_status,
                    policy_version, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'PENDING_ACTIVATE', 'LOCKED', 1, ?, ?)
                """,
                (
                    node_id,
                    node_name,
                    org_name,
                    activation_token_hash,
                    float(activation_token_expires_at or 0.0),
                    eff_lease_hours,
                    bound_role,
                    bound_scope_json,
                    now,
                    now,
                ),
            )
            await conn.commit()
        return await MasterRepository.get_node_by_id(node_id) or {}

    @staticmethod
    async def get_node_by_id(node_id: str) -> dict[str, Any] | None:
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            cur = await conn.execute(
                "SELECT * FROM master_client_nodes WHERE node_id = ? LIMIT 1",
                (node_id,),
            )
            row = await cur.fetchone()
        return dict(row) if row else None

    @staticmethod
    async def get_node_by_token_hash(token_hash: str) -> dict[str, Any] | None:
        if not token_hash:
            return None
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            cur = await conn.execute(
                """
                SELECT * FROM master_client_nodes
                WHERE activation_token_hash = ?
                  AND activation_token_hash != ''
                  AND status != 'REVOKED'
                LIMIT 1
                """,
                (token_hash,),
            )
            row = await cur.fetchone()
        return dict(row) if row else None

    @staticmethod
    async def list_nodes(limit: int = 200) -> list[dict[str, Any]]:
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            cur = await conn.execute(
                "SELECT * FROM master_client_nodes ORDER BY created_at DESC LIMIT ?",
                (max(1, min(500, limit)),),
            )
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    async def bind_activated_node(
        *,
        node_id: str,
        expected_token_hash: str,
        device_fingerprint_hash: str,
        node_sign_pubkey: str,
        node_enc_pubkey: str,
        client_version: str,
        bump_policy: bool = False,
    ) -> dict[str, Any]:
        """核销一次性绑定码（即刻置空防双花）并绑定/重绑设备指纹与双公钥，保留既定市场状态与能力授权。"""
        now = time.time()
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            try:
                cur = await conn.execute(
                    """
                    UPDATE master_client_nodes
                    SET activation_token_hash = '',
                        activation_token_expires_at = 0,
                        device_fingerprint_hash = ?,
                        node_sign_pubkey = ?,
                        node_enc_pubkey = ?,
                        client_version = ?,
                        status = 'ACTIVE',
                        policy_version = CASE WHEN ? THEN policy_version + 1 ELSE policy_version END,
                        last_lease_renewed_at = ?,
                        last_heartbeat_at = ?,
                        updated_at = ?
                    WHERE node_id = ?
                      AND activation_token_hash = ?
                      AND activation_token_hash != ''
                      AND status != 'REVOKED'
                    """,
                    (
                        device_fingerprint_hash,
                        node_sign_pubkey,
                        node_enc_pubkey,
                        client_version,
                        1 if bump_policy else 0,
                        now,
                        now,
                        now,
                        node_id,
                        expected_token_hash,
                    ),
                )
                if cur.rowcount == 0:
                    raise ValueError("激活码无效、已过期或已被核销")
                await conn.commit()
            except sqlite3.IntegrityError as exc:
                raise ValueError("该物理设备已绑定其他活跃节点，请先吊销旧节点后再重新激活") from exc
        return await MasterRepository.get_node_by_id(node_id) or {}

    @staticmethod
    async def set_reissued_activation_token(
        node_id: str,
        *,
        token_hash: str,
        expires_at: float,
    ) -> dict[str, Any] | None:
        """为已有节点设置新的重绑一次性令牌哈希与有效期（保留原有 status 与已获批能力授权）。"""
        now = time.time()
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            await conn.execute(
                """
                UPDATE master_client_nodes
                SET activation_token_hash = ?,
                    activation_token_expires_at = ?,
                    updated_at = ?
                WHERE node_id = ? AND status != 'REVOKED'
                """,
                (token_hash, float(expires_at), now, node_id),
            )
            await conn.commit()
        return await MasterRepository.get_node_by_id(node_id)

    @staticmethod
    async def touch_node_lease_renewed(node_id: str, renewed_at: float | None = None) -> None:
        """更新最近一次主动/自动续签时间（用于 5 分钟防刷冷却控制）。"""
        ts = float(renewed_at if renewed_at is not None else time.time())
        async with db_manager.get_connection() as conn:
            await conn.execute(
                "UPDATE master_client_nodes SET last_lease_renewed_at = ?, updated_at = ? WHERE node_id = ?",
                (ts, ts, node_id),
            )
            await conn.commit()

    @staticmethod
    async def update_node_config(
        node_id: str,
        *,
        updates: dict[str, Any],
        bump_policy: bool = True,
    ) -> dict[str, Any] | None:
        """按白名单增量更新节点配置并递增 policy_version，保留原有权限与授权关系。"""
        if not updates:
            return await MasterRepository.get_node_by_id(node_id)
        allowed_cols = {
            "node_name",
            "org_name",
            "bound_role",
            "bound_scope_json",
            "catalog_scope_json",
            "market_access_expires_at",
            "lease_ttl_hours",
            "can_publish_market",
            "auto_publish_market",
        }
        now = time.time()
        set_clauses: list[str] = []
        params: list[Any] = []
        for col, val in updates.items():
            if col not in allowed_cols:
                continue
            set_clauses.append(f"{col} = ?")
            params.append(val)
        if not set_clauses:
            return await MasterRepository.get_node_by_id(node_id)
        set_clauses.append("updated_at = ?")
        params.append(now)
        if bump_policy:
            set_clauses.append("policy_version = policy_version + 1")
        params.append(node_id)
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            await conn.execute(
                f"UPDATE master_client_nodes SET {', '.join(set_clauses)} WHERE node_id = ?",
                tuple(params),
            )
            await conn.commit()
        return await MasterRepository.get_node_by_id(node_id)

    @staticmethod
    async def count_active_entitlements(node_id: str) -> int:
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            cur = await conn.execute(
                "SELECT COUNT(*) AS cnt FROM master_node_entitlements WHERE node_id = ? AND status = 'ACTIVE'",
                (node_id,),
            )
            row = await cur.fetchone()
        return int(row["cnt"]) if row else 0

    @staticmethod
    async def touch_node_heartbeat(
        node_id: str,
        client_version: str,
        *,
        active_sessions_count: int = 0,
        current_activity_type: str = "idle",
    ) -> None:
        now = time.time()
        clean_sessions = max(0, min(9999, active_sessions_count or 0))
        clean_activity = (current_activity_type or "idle").strip()[:32] or "idle"
        async with db_manager.get_connection() as conn:
            await conn.execute(
                """
                UPDATE master_client_nodes
                SET client_version = ?,
                    active_sessions_count = ?,
                    current_activity_type = ?,
                    last_heartbeat_at = ?,
                    updated_at = ?
                WHERE node_id = ?
                """,
                (client_version, clean_sessions, clean_activity, now, now, node_id),
            )
            await conn.commit()

    @staticmethod
    async def update_node_status(
        node_id: str,
        *,
        status: str,
        market_access_status: str | None = None,
        bump_policy: bool = True,
    ) -> dict[str, Any] | None:
        now = time.time()
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            fields = ["status = ?", "updated_at = ?"]
            params: list[Any] = [status, now]
            if market_access_status is not None:
                fields.append("market_access_status = ?")
                params.append(market_access_status)
            if bump_policy:
                fields.append("policy_version = policy_version + 1")
            params.append(node_id)
            try:
                await conn.execute(
                    f"UPDATE master_client_nodes SET {', '.join(fields)} WHERE node_id = ?",
                    tuple(params),
                )
                await conn.commit()
            except sqlite3.IntegrityError as exc:
                raise ValueError("该物理设备已绑定其他活跃节点，无法恢复此节点") from exc
        return await MasterRepository.get_node_by_id(node_id)

    @staticmethod
    async def delete_node_cascade(node_id: str) -> bool:
        """删除节点记录及其附属准入申请、能力授权与专属凭据（保留审计与复盘历史）。"""
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            await conn.execute("DELETE FROM master_market_requests WHERE node_id = ?", (node_id,))
            await conn.execute("DELETE FROM master_node_entitlements WHERE node_id = ?", (node_id,))
            await conn.execute(
                "DELETE FROM master_readonly_vault WHERE node_id = ? AND node_id != '*'",
                (node_id,),
            )
            cur = await conn.execute("DELETE FROM master_client_nodes WHERE node_id = ?", (node_id,))
            await conn.commit()
        return cur.rowcount > 0

    @staticmethod
    async def bump_node_policy_version(node_id: str) -> None:
        now = time.time()
        async with db_manager.get_connection() as conn:
            await conn.execute(
                """
                UPDATE master_client_nodes
                SET policy_version = policy_version + 1, updated_at = ?
                WHERE node_id = ?
                """,
                (now, node_id),
            )
            await conn.commit()

    # ────────────────────────── 市场准入 & 审计辅助 ──────────────────────────

    @staticmethod
    async def has_broken_audit_chain(node_id: str) -> bool:
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            cur = await conn.execute(
                "SELECT 1 FROM master_edge_audit_logs WHERE node_id = ? AND chain_valid = 0 LIMIT 1",
                (node_id,),
            )
            return (await cur.fetchone()) is not None

    @staticmethod
    async def count_recent_l3_events(node_id: str, days: int = 7) -> int:
        cutoff = time.time() - max(1, days) * 86400.0
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            cur = await conn.execute(
                """
                SELECT COUNT(*) AS cnt FROM master_edge_audit_logs
                WHERE node_id = ? AND level = 'L3' AND ingested_at >= ?
                """,
                (node_id, cutoff),
            )
            row = await cur.fetchone()
        return int(row["cnt"]) if row else 0

    @staticmethod
    async def record_security_audit_event(
        *,
        node_id: str,
        level: str,
        event_type: str,
        summary: dict[str, Any],
    ) -> None:
        """主控端记录安全探测或门禁拦截事件（使用负数 chain_seq 区分主控侧直记事件）。"""
        now = time.time()
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            cur = await conn.execute(
                "SELECT COALESCE(MIN(chain_seq), 0) AS min_seq FROM master_edge_audit_logs WHERE node_id = ?",
                (node_id,),
            )
            row = await cur.fetchone()
            next_neg_seq = min(-1, int(row["min_seq"]) - 1) if row else -1
            await conn.execute(
                """
                INSERT INTO master_edge_audit_logs (
                    log_id, node_id, chain_seq, level, event_type, summary_json,
                    sql_text, rule_hits_json, prev_hash, curr_hash, chain_valid,
                    client_created_at, ingested_at
                ) VALUES (?, ?, ?, ?, ?, ?, '', '[]', 'MASTER_EVENT', '', 1, ?, ?)
                """,
                (
                    f"maud_{uuid.uuid4().hex[:12]}",
                    node_id,
                    next_neg_seq,
                    level,
                    event_type,
                    json.dumps(summary, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            await conn.commit()

    @staticmethod
    async def list_security_audit_logs(node_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            if node_id:
                cur = await conn.execute(
                    """
                    SELECT * FROM master_edge_audit_logs
                    WHERE node_id = ?
                    ORDER BY ingested_at DESC LIMIT ?
                    """,
                    (node_id, max(1, min(500, limit))),
                )
            else:
                cur = await conn.execute(
                    "SELECT * FROM master_edge_audit_logs ORDER BY ingested_at DESC LIMIT ?",
                    (max(1, min(500, limit)),),
                )
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    async def create_market_request(
        *,
        node_id: str,
        device_fingerprint_hash: str,
        client_version: str,
        auto_check_passed: bool,
        auto_check_report_json: str,
        apply_reason: str,
        status: str,
    ) -> dict[str, Any]:
        req_id = f"mreq_{uuid.uuid4().hex[:12]}"
        now = time.time()
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            await conn.execute(
                """
                INSERT INTO master_market_requests (
                    request_id, node_id, device_fingerprint_hash, client_version,
                    auto_check_passed, auto_check_report_json, apply_reason, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    req_id,
                    node_id,
                    device_fingerprint_hash,
                    client_version,
                    1 if auto_check_passed else 0,
                    auto_check_report_json,
                    apply_reason,
                    status,
                    now,
                ),
            )
            if status == "PENDING":
                await conn.execute(
                    """
                    UPDATE master_client_nodes
                    SET market_access_status = 'PENDING_AUDIT', updated_at = ?
                    WHERE node_id = ?
                    """,
                    (now, node_id),
                )
            await conn.commit()
            cur = await conn.execute(
                "SELECT * FROM master_market_requests WHERE request_id = ? LIMIT 1",
                (req_id,),
            )
            row = await cur.fetchone()
        return dict(row) if row else {"request_id": req_id, "status": status}

    @staticmethod
    async def list_market_requests(status: str | None = None) -> list[dict[str, Any]]:
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            if status:
                cur = await conn.execute(
                    "SELECT * FROM master_market_requests WHERE status = ? ORDER BY created_at DESC LIMIT 100",
                    (status,),
                )
            else:
                cur = await conn.execute(
                    "SELECT * FROM master_market_requests ORDER BY created_at DESC LIMIT 100"
                )
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    async def review_market_request(
        *,
        request_id: str,
        approved: bool,
        catalog_scope: list[str],
        expires_at: float | None,
        review_note: str,
        reviewed_by: str,
    ) -> dict[str, Any]:
        now = time.time()
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            cur = await conn.execute(
                "SELECT * FROM master_market_requests WHERE request_id = ? LIMIT 1",
                (request_id,),
            )
            req_row = await cur.fetchone()
            if not req_row:
                raise ValueError("市场准入申请单不存在")
            req_dict = dict(req_row)
            if req_dict["status"] != "PENDING":
                raise ValueError(f"申请单当前状态为 {req_dict['status']}，不可重复审批")

            new_req_status = "APPROVED" if approved else "REJECTED"
            new_market_status = "APPROVED" if approved else "REJECTED"
            await conn.execute(
                """
                UPDATE master_market_requests
                SET status = ?, reviewed_by = ?, review_note = ?, reviewed_at = ?
                WHERE request_id = ?
                """,
                (new_req_status, reviewed_by, review_note, now, request_id),
            )
            await conn.execute(
                """
                UPDATE master_client_nodes
                SET market_access_status = ?,
                    market_access_expires_at = ?,
                    catalog_scope_json = ?,
                    policy_version = policy_version + 1,
                    updated_at = ?
                WHERE node_id = ?
                """,
                (
                    new_market_status,
                    expires_at if approved else None,
                    json.dumps(catalog_scope or ["general"], ensure_ascii=False),
                    now,
                    req_dict["node_id"],
                ),
            )
            await conn.commit()
            cur2 = await conn.execute(
                "SELECT * FROM master_market_requests WHERE request_id = ? LIMIT 1",
                (request_id,),
            )
            updated = await cur2.fetchone()
        return dict(updated) if updated else req_dict

    # ────────────────────────── 能力多版本 & 保险箱 CRUD ──────────────────────────

    @staticmethod
    async def upsert_readonly_vault(
        *,
        vault_id: str,
        cap_id: str,
        node_id: str,
        conn_type: str,
        encrypted_conn_json: str,
    ) -> None:
        now = time.time()
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            await conn.execute(
                """
                INSERT INTO master_readonly_vault (
                    vault_id, cap_id, node_id, conn_type, encrypted_conn_json, status, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'ACTIVE', ?)
                ON CONFLICT(vault_id) DO UPDATE SET
                    encrypted_conn_json = excluded.encrypted_conn_json,
                    conn_type = excluded.conn_type,
                    status = 'ACTIVE',
                    updated_at = excluded.updated_at
                """,
                (vault_id, cap_id, node_id, conn_type, encrypted_conn_json, now),
            )
            await conn.commit()

    @staticmethod
    async def get_active_vault_for_cap(cap_id: str, node_id: str) -> dict[str, Any] | None:
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            cur = await conn.execute(
                """
                SELECT * FROM master_readonly_vault
                WHERE cap_id = ? AND status = 'ACTIVE' AND (node_id = ? OR node_id = '*')
                ORDER BY CASE WHEN node_id = ? THEN 0 ELSE 1 END, updated_at DESC
                LIMIT 1
                """,
                (cap_id, node_id, node_id),
            )
            row = await cur.fetchone()
        return dict(row) if row else None

    @staticmethod
    async def list_active_vaults_map() -> dict[str, dict[str, Any]]:
        """批量读取全部 ACTIVE 状态的通用（node_id='*'）保险箱记录映射。"""
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            cur = await conn.execute(
                """
                SELECT * FROM master_readonly_vault
                WHERE status = 'ACTIVE' AND node_id = '*'
                ORDER BY updated_at DESC
                """
            )
            rows = await cur.fetchall()
        out: dict[str, dict[str, Any]] = {}
        for r in rows:
            cid = str(r["cap_id"])
            if cid not in out:
                out[cid] = dict(r)
        return out

    @staticmethod
    async def revoke_node_vault_secrets(node_id: str) -> None:
        now = time.time()
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            await conn.execute(
                "UPDATE master_readonly_vault SET status = 'REVOKED', updated_at = ? WHERE node_id = ?",
                (now, node_id),
            )
            await conn.commit()

    @staticmethod
    async def create_capability_and_initial_version(
        *,
        cap_id: str,
        cap_type: str,
        name: str,
        domain: str,
        description: str,
        version: str,
        oss_object_key: str,
        artifact_sha256: str,
        sanitized_meta_json: str,
        access_policies_json: str,
        readonly_vault_ref: str,
        change_log: str,
        owner_node_id: str = "",
        artifact_size_bytes: int = 0,
        catalog_visibility: str = "PUBLIC",
        bundle_summary_json: str = "{}",
    ) -> dict[str, Any]:
        now = time.time()
        ver_id = f"cver_{uuid.uuid4().hex[:12]}"
        eff_visibility = "BUNDLED_ONLY" if (catalog_visibility or "").upper() == "BUNDLED_ONLY" else "PUBLIC"
        eff_bundle_summary = bundle_summary_json or "{}"
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            await conn.execute(
                """
                INSERT INTO master_capabilities (
                    cap_id, cap_type, name, domain, description,
                    published_version, latest_draft_version, readonly_vault_ref,
                    owner_node_id, catalog_visibility, bundle_summary_json,
                    status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, '', ?, ?, ?, ?, ?, 'DRAFT', ?, ?)
                """,
                (
                    cap_id,
                    cap_type,
                    name,
                    domain,
                    description,
                    version,
                    readonly_vault_ref,
                    owner_node_id,
                    eff_visibility,
                    eff_bundle_summary,
                    now,
                    now,
                ),
            )
            await conn.execute(
                """
                INSERT INTO master_capability_versions (
                    version_id, cap_id, version, status, test_passed,
                    oss_object_key, artifact_sha256, artifact_size_bytes, sanitized_meta_json,
                    access_policies_json, change_log, created_at
                ) VALUES (?, ?, ?, 'DRAFT', 0, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ver_id,
                    cap_id,
                    version,
                    oss_object_key,
                    artifact_sha256,
                    artifact_size_bytes or 0,
                    sanitized_meta_json,
                    access_policies_json,
                    change_log,
                    now,
                ),
            )
            await conn.commit()
        return await MasterRepository.get_capability(cap_id) or {}

    @staticmethod
    async def add_capability_version(
        *,
        cap_id: str,
        version: str,
        oss_object_key: str,
        artifact_sha256: str,
        sanitized_meta_json: str,
        access_policies_json: str,
        source_retro_ids_json: str,
        change_log: str,
        artifact_size_bytes: int = 0,
        overwrite_draft: bool = False,
    ) -> dict[str, Any]:
        now = time.time()
        ver_id = f"cver_{uuid.uuid4().hex[:12]}"
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            cur = await conn.execute(
                "SELECT cap_id FROM master_capabilities WHERE cap_id = ? LIMIT 1",
                (cap_id,),
            )
            if not await cur.fetchone():
                raise ValueError(f"能力 {cap_id} 不存在")
            existing_cur = await conn.execute(
                "SELECT version_id, status FROM master_capability_versions WHERE cap_id = ? AND version = ? LIMIT 1",
                (cap_id, version),
            )
            existing_ver = await existing_cur.fetchone()
            if existing_ver:
                if overwrite_draft and str(existing_ver["status"]) != "PUBLISHED":
                    await conn.execute(
                        """
                        UPDATE master_capability_versions
                        SET oss_object_key = ?, artifact_sha256 = ?, artifact_size_bytes = ?,
                            artifact_pruned = 0, sanitized_meta_json = ?, access_policies_json = ?,
                            source_retro_ids_json = ?, change_log = ?, test_passed = 0,
                            test_report_json = '{}', status = 'DRAFT'
                        WHERE cap_id = ? AND version = ?
                        """,
                        (
                            oss_object_key,
                            artifact_sha256,
                            artifact_size_bytes or 0,
                            sanitized_meta_json,
                            access_policies_json,
                            source_retro_ids_json,
                            change_log,
                            cap_id,
                            version,
                        ),
                    )
                else:
                    raise ValueError(f"能力 {cap_id} 的版本 {version} 已存在")
            else:
                try:
                    await conn.execute(
                        """
                        INSERT INTO master_capability_versions (
                            version_id, cap_id, version, status, test_passed,
                            oss_object_key, artifact_sha256, artifact_size_bytes, sanitized_meta_json,
                            access_policies_json, source_retro_ids_json, change_log, created_at
                        ) VALUES (?, ?, ?, 'DRAFT', 0, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            ver_id,
                            cap_id,
                            version,
                            oss_object_key,
                            artifact_sha256,
                            artifact_size_bytes or 0,
                            sanitized_meta_json,
                            access_policies_json,
                            source_retro_ids_json,
                            change_log,
                            now,
                        ),
                    )
                except sqlite3.IntegrityError as exc:
                    raise ValueError(f"能力 {cap_id} 的版本 {version} 已存在") from exc
            await conn.execute(
                "UPDATE master_capabilities SET latest_draft_version = ?, updated_at = ? WHERE cap_id = ?",
                (version, now, cap_id),
            )
            await conn.commit()
        return await MasterRepository.get_capability_version(cap_id, version) or {}

    @staticmethod
    async def update_capability_bundle_meta(
        cap_id: str,
        *,
        catalog_visibility: str | None = None,
        bundle_summary_json: str | None = None,
    ) -> None:
        """更新能力目录可见性（已有 PUBLIC 永不降级）及服务包摘要。"""
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            if catalog_visibility is not None:
                req_vis = (
                    "BUNDLED_ONLY"
                    if (catalog_visibility or "").upper() == "BUNDLED_ONLY"
                    else "PUBLIC"
                )
                if req_vis == "PUBLIC":
                    await conn.execute(
                        "UPDATE master_capabilities SET catalog_visibility = 'PUBLIC', updated_at = ? WHERE cap_id = ?",
                        (time.time(), cap_id),
                    )
                else:
                    # 硬约束：已独立公开发布为 PUBLIC 的能力不得被父专家打包降级为 BUNDLED_ONLY
                    await conn.execute(
                        """
                        UPDATE master_capabilities
                        SET catalog_visibility = CASE
                                WHEN COALESCE(catalog_visibility, 'PUBLIC') = 'PUBLIC' THEN 'PUBLIC'
                                ELSE 'BUNDLED_ONLY'
                            END,
                            updated_at = ?
                        WHERE cap_id = ?
                        """,
                        (time.time(), cap_id),
                    )
            if bundle_summary_json is not None and bundle_summary_json.strip():
                await conn.execute(
                    "UPDATE master_capabilities SET bundle_summary_json = ?, updated_at = ? WHERE cap_id = ?",
                    (bundle_summary_json, time.time(), cap_id),
                )
            await conn.commit()

    @staticmethod
    async def get_capability(cap_id: str) -> dict[str, Any] | None:
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            cur = await conn.execute(
                "SELECT * FROM master_capabilities WHERE cap_id = ? LIMIT 1",
                (cap_id,),
            )
            row = await cur.fetchone()
            if not row:
                return None
            cap = dict(row)
            ver_cur = await conn.execute(
                "SELECT * FROM master_capability_versions WHERE cap_id = ? ORDER BY created_at DESC",
                (cap_id,),
            )
            cap["versions"] = [dict(v) for v in await ver_cur.fetchall()]
        return cap

    @staticmethod
    async def list_capabilities(owner_node_id: str | None = None) -> list[dict[str, Any]]:
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            if owner_node_id:
                cur = await conn.execute(
                    "SELECT * FROM master_capabilities WHERE owner_node_id = ? ORDER BY updated_at DESC",
                    (owner_node_id,),
                )
            else:
                cur = await conn.execute("SELECT * FROM master_capabilities ORDER BY updated_at DESC")
            rows = await cur.fetchall()

            # 预聚合并发安全读出所有能力指标与授权数
            met_cur = await conn.execute(
                """
                SELECT cap_id,
                       COALESCE(SUM(download_count), 0) AS total_downloads,
                       COALESCE(SUM(invocation_count), 0) AS total_invocations,
                       COALESCE(SUM(success_count), 0) AS total_success,
                       COALESCE(SUM(error_count), 0) AS total_errors,
                       COALESCE(SUM(positive_feedback_count), 0) AS total_positive,
                       COALESCE(SUM(negative_feedback_count), 0) AS total_negative,
                       MAX(last_used_at) AS last_used_at
                FROM master_capability_metrics
                GROUP BY cap_id
                """
            )
            metrics_map = {str(m["cap_id"]): dict(m) for m in await met_cur.fetchall()}

            ent_cur = await conn.execute(
                """
                SELECT cap_id,
                       SUM(CASE WHEN status = 'ACTIVE' THEN 1 ELSE 0 END) AS active_grants,
                       SUM(CASE WHEN status = 'PENDING' THEN 1 ELSE 0 END) AS pending_grants
                FROM master_node_entitlements
                GROUP BY cap_id
                """
            )
            grants_map = {str(g["cap_id"]): dict(g) for g in await ent_cur.fetchall()}

            fb_cur = await conn.execute(
                """
                SELECT cap_id, COUNT(*) AS open_feedbacks
                FROM master_capability_feedbacks
                WHERE triage_status = 'OPEN'
                GROUP BY cap_id
                """
            )
            fb_map = {str(f["cap_id"]): int(f["open_feedbacks"]) for f in await fb_cur.fetchall()}

            out: list[dict[str, Any]] = []
            for r in rows:
                d = dict(r)
                cid = str(d["cap_id"])
                ver_cur = await conn.execute(
                    "SELECT * FROM master_capability_versions WHERE cap_id = ? ORDER BY created_at DESC",
                    (cid,),
                )
                d["versions"] = [dict(v) for v in await ver_cur.fetchall()]
                m = metrics_map.get(cid) or {}
                g = grants_map.get(cid) or {}
                d["stats"] = {
                    "download_count": int(m.get("total_downloads") or 0),
                    "invocation_count": int(m.get("total_invocations") or 0),
                    "success_count": int(m.get("total_success") or 0),
                    "error_count": int(m.get("total_errors") or 0),
                    "positive_feedback_count": int(m.get("total_positive") or 0),
                    "negative_feedback_count": int(m.get("total_negative") or 0),
                    "active_grants": int(g.get("active_grants") or 0),
                    "pending_grants": int(g.get("pending_grants") or 0),
                    "open_feedbacks": fb_map.get(cid, 0),
                    "last_used_at": m.get("last_used_at"),
                }
                d["version_watermark"] = max_semver(
                    [
                        str(d.get("published_version") or ""),
                        str(d.get("latest_draft_version") or ""),
                        *[str(v.get("version") or "") for v in d["versions"]],
                    ]
                )
                out.append(d)
        watermarks = await MasterRepository.get_version_watermarks_map()
        for item in out:
            cid = str(item.get("cap_id") or "")
            item["version_watermark"] = max_semver(
                [str(item.get("version_watermark") or ""), watermarks.get(cid, "")]
            )
        return out

    @staticmethod
    async def get_capability_version(cap_id: str, version: str) -> dict[str, Any] | None:
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            cur = await conn.execute(
                "SELECT * FROM master_capability_versions WHERE cap_id = ? AND version = ? LIMIT 1",
                (cap_id, version),
            )
            row = await cur.fetchone()
        return dict(row) if row else None

    @staticmethod
    async def update_capability_version_test_result(
        *,
        cap_id: str,
        version: str,
        test_passed: bool,
        test_report_json: str,
    ) -> dict[str, Any] | None:
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            new_status = "TESTING" if test_passed else "DRAFT"
            await conn.execute(
                """
                UPDATE master_capability_versions
                SET test_passed = ?, test_report_json = ?,
                    status = CASE WHEN status = 'PUBLISHED' THEN 'PUBLISHED' ELSE ? END
                WHERE cap_id = ? AND version = ?
                """,
                (1 if test_passed else 0, test_report_json, new_status, cap_id, version),
            )
            await conn.commit()
        return await MasterRepository.get_capability_version(cap_id, version)

    @staticmethod
    async def publish_capability_version(cap_id: str, target_version: str) -> dict[str, Any]:
        """原子切换线上发布版本（支持首发、升级与回滚至历史稳定版）。"""
        now = time.time()
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            cur = await conn.execute(
                "SELECT * FROM master_capability_versions WHERE cap_id = ? AND version = ? LIMIT 1",
                (cap_id, target_version),
            )
            ver_row = await cur.fetchone()
            if not ver_row:
                raise ValueError(f"未找到能力 {cap_id} 的版本 {target_version}")
            ver_dict = dict(ver_row)
            if int(ver_dict.get("test_passed") or 0) != 1:
                raise ValueError("CAPABILITY_TEST_NOT_PASSED")

            await conn.execute(
                """
                UPDATE master_capability_versions
                SET status = 'ARCHIVED'
                WHERE cap_id = ? AND status = 'PUBLISHED' AND version != ?
                """,
                (cap_id, target_version),
            )
            await conn.execute(
                """
                UPDATE master_capability_versions
                SET status = 'PUBLISHED', published_at = COALESCE(published_at, ?)
                WHERE cap_id = ? AND version = ?
                """,
                (now, cap_id, target_version),
            )
            await conn.execute(
                """
                UPDATE master_capabilities
                SET published_version = ?, status = 'PUBLISHED', updated_at = ?
                WHERE cap_id = ?
                """,
                (target_version, now, cap_id),
            )
            # 对未固定版本的活跃授权同步最新版本号并递增节点 policy_version
            cur_ent = await conn.execute(
                """
                SELECT DISTINCT node_id, expires_at, granted_by FROM master_node_entitlements
                WHERE cap_id = ? AND status = 'ACTIVE' AND pin_version = 0
                """,
                (cap_id,),
            )
            affected_rows = [dict(r) for r in await cur_ent.fetchall()]
            affected_nodes = [str(r["node_id"]) for r in affected_rows]
            await conn.execute(
                """
                UPDATE master_node_entitlements
                SET granted_version = ?, updated_at = ?
                WHERE cap_id = ? AND status = 'ACTIVE' AND pin_version = 0
                """,
                (target_version, now, cap_id),
            )
            # 若新版声明了新增关联子依赖（如专家升级新增知识库/Wiki/技能），自动为已获批节点补全激活授权
            try:
                ver_meta = json.loads(ver_dict.get("sanitized_meta_json") or "{}")
            except (json.JSONDecodeError, TypeError):
                ver_meta = {}
            ver_deps = ver_meta.get("dependencies") if isinstance(ver_meta, dict) else []
            if isinstance(ver_deps, list) and affected_rows:
                for dep in ver_deps:
                    dep_id = str(dep.get("cap_id") if isinstance(dep, dict) else dep).strip()
                    if not dep_id or dep_id == cap_id:
                        continue
                    dep_cap_cur = await conn.execute(
                        "SELECT published_version FROM master_capabilities WHERE cap_id = ? AND status = 'PUBLISHED' LIMIT 1",
                        (dep_id,),
                    )
                    dep_cap_row = await dep_cap_cur.fetchone()
                    dep_pub_ver = str((dep_cap_row["published_version"] if dep_cap_row else "") or "").strip()
                    if not dep_pub_ver:
                        continue
                    for aff in affected_rows:
                        nid = str(aff["node_id"])
                        await conn.execute(
                            """
                            INSERT INTO master_node_entitlements (
                                node_id, cap_id, granted_version, pin_version, status,
                                apply_reason, expires_at, granted_by, updated_at
                            ) VALUES (?, ?, ?, 0, 'ACTIVE', '主能力升级连带依赖授权', ?, ?, ?)
                            ON CONFLICT(node_id, cap_id) DO UPDATE SET
                                granted_version = CASE
                                    WHEN master_node_entitlements.pin_version = 1 THEN master_node_entitlements.granted_version
                                    ELSE excluded.granted_version
                                END,
                                status = 'ACTIVE',
                                expires_at = COALESCE(excluded.expires_at, master_node_entitlements.expires_at),
                                updated_at = excluded.updated_at
                            """,
                            (nid, dep_id, dep_pub_ver, aff.get("expires_at"), str(aff.get("granted_by") or "master_publish"), now),
                        )

            for nid in affected_nodes:
                await conn.execute(
                    "UPDATE master_client_nodes SET policy_version = policy_version + 1, updated_at = ? WHERE node_id = ?",
                    (now, nid),
                )
            await conn.commit()
        return await MasterRepository.get_capability(cap_id) or {}

    @staticmethod
    async def delete_capability_cascade(cap_id: str) -> dict[str, Any] | None:
        """彻底删除能力主记录及其全部版本、授权、托管凭据、统计指标与反馈。"""
        now = time.time()
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            cur = await conn.execute(
                "SELECT cap_id, name, cap_type, published_version FROM master_capabilities WHERE cap_id = ? LIMIT 1",
                (cap_id,),
            )
            cap_row = await cur.fetchone()
            if not cap_row:
                return None
            cap_info = dict(cap_row)

            ent_cur = await conn.execute(
                "SELECT DISTINCT node_id FROM master_node_entitlements WHERE cap_id = ? AND status = 'ACTIVE'",
                (cap_id,),
            )
            affected_nodes = [str(r["node_id"]) for r in await ent_cur.fetchall()]

            await conn.execute("DELETE FROM master_node_entitlements WHERE cap_id = ?", (cap_id,))
            await conn.execute("DELETE FROM master_readonly_vault WHERE cap_id = ?", (cap_id,))
            await conn.execute("DELETE FROM master_capability_metrics WHERE cap_id = ?", (cap_id,))
            await conn.execute("DELETE FROM master_capability_feedbacks WHERE cap_id = ?", (cap_id,))
            await conn.execute("DELETE FROM master_capability_versions WHERE cap_id = ?", (cap_id,))
            await conn.execute("DELETE FROM master_capabilities WHERE cap_id = ?", (cap_id,))

            for nid in affected_nodes:
                await conn.execute(
                    "UPDATE master_client_nodes SET policy_version = policy_version + 1, updated_at = ? WHERE node_id = ?",
                    (now, nid),
                )
            await conn.commit()
        cap_info["affected_nodes"] = affected_nodes
        return cap_info

    @staticmethod
    async def delete_capability_version(cap_id: str, version: str) -> dict[str, Any] | None:
        """删除能力指定版本快照（若删掉的是线上版本则自动下架回到 DRAFT 状态以便重传）。"""
        now = time.time()
        clean_ver = version.strip()
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            cap_cur = await conn.execute(
                "SELECT * FROM master_capabilities WHERE cap_id = ? LIMIT 1",
                (cap_id,),
            )
            cap_row = await cap_cur.fetchone()
            if not cap_row:
                return None
            cap_dict = dict(cap_row)

            ver_cur = await conn.execute(
                "SELECT * FROM master_capability_versions WHERE cap_id = ? AND version = ? LIMIT 1",
                (cap_id, clean_ver),
            )
            ver_row = await ver_cur.fetchone()
            if not ver_row:
                return None
            ver_dict = dict(ver_row)

            await conn.execute(
                "DELETE FROM master_capability_versions WHERE cap_id = ? AND version = ?",
                (cap_id, clean_ver),
            )
            await conn.execute(
                "DELETE FROM master_capability_metrics WHERE cap_id = ? AND version = ?",
                (cap_id, clean_ver),
            )

            rem_cur = await conn.execute(
                "SELECT version, status FROM master_capability_versions WHERE cap_id = ? ORDER BY created_at DESC",
                (cap_id,),
            )
            remaining = [dict(r) for r in await rem_cur.fetchall()]
            next_latest = str(remaining[0]["version"]) if remaining else ""
            was_published = str(cap_dict.get("published_version") or "") == clean_ver or str(ver_dict.get("status") or "") == "PUBLISHED"

            next_published = "" if was_published else str(cap_dict.get("published_version") or "")
            next_cap_status = "PUBLISHED" if next_published else "DRAFT"

            await conn.execute(
                """
                UPDATE master_capabilities
                SET published_version = ?, latest_draft_version = ?, status = ?, updated_at = ?
                WHERE cap_id = ?
                """,
                (next_published, next_latest, next_cap_status, now, cap_id),
            )

            affected_nodes: list[str] = []
            if was_published:
                ent_cur = await conn.execute(
                    "SELECT DISTINCT node_id FROM master_node_entitlements WHERE cap_id = ? AND status = 'ACTIVE'",
                    (cap_id,),
                )
                affected_nodes = [str(r["node_id"]) for r in await ent_cur.fetchall()]
                # NOTE: 同步刷新停留在已删版本上的 ACTIVE 授权版本号，避免客户端继续请求不存在的包触发 404
                await conn.execute(
                    """
                    UPDATE master_node_entitlements
                    SET granted_version = ?, updated_at = ?
                    WHERE cap_id = ? AND status = 'ACTIVE' AND granted_version = ?
                    """,
                    (next_published, now, cap_id, clean_ver),
                )
                for nid in affected_nodes:
                    await conn.execute(
                        "UPDATE master_client_nodes SET policy_version = policy_version + 1, updated_at = ? WHERE node_id = ?",
                        (now, nid),
                    )
            await conn.commit()

        cap_after = await MasterRepository.get_capability(cap_id)
        return {
            "cap_id": cap_id,
            "deleted_version": clean_ver,
            "was_published": was_published,
            "remaining_versions_count": len(remaining),
            "affected_nodes": affected_nodes,
            "capability": cap_after,
        }

    @staticmethod
    async def get_version_watermarks_map() -> dict[str, str]:
        """汇总全部能力（含曾删除版本与已删除能力）的历史最高 SemVer 水位线。"""
        watermarks: dict[str, str] = {}

        def _acc(cid: str, ver: str) -> None:
            clean_cid = (cid or "").strip()
            clean_ver = (ver or "").strip()
            if not clean_cid or not clean_ver:
                return
            watermarks[clean_cid] = max_semver([watermarks.get(clean_cid, ""), clean_ver])

        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            cur = await conn.execute(
                "SELECT cap_id, published_version, latest_draft_version FROM master_capabilities"
            )
            for r in await cur.fetchall():
                _acc(r["cap_id"], r["published_version"])
                _acc(r["cap_id"], r["latest_draft_version"])

            vcur = await conn.execute("SELECT cap_id, version FROM master_capability_versions")
            for r in await vcur.fetchall():
                _acc(r["cap_id"], r["version"])

            ecur = await conn.execute(
                "SELECT cap_id, granted_version FROM master_node_entitlements WHERE granted_version != ''"
            )
            for r in await ecur.fetchall():
                _acc(r["cap_id"], r["granted_version"])

            acur = await conn.execute(
                """
                SELECT summary_json FROM master_edge_audit_logs
                WHERE event_type IN ('CAPABILITY_VERSION_DELETED', 'CAPABILITY_DELETED', 'CAPABILITY_PUBLISHED')
                ORDER BY ingested_at DESC LIMIT 1000
                """
            )
            for r in await acur.fetchall():
                try:
                    s = json.loads(r["summary_json"] or "{}")
                except (json.JSONDecodeError, TypeError):
                    continue
                if isinstance(s, dict):
                    cid = str(s.get("cap_id") or "")
                    for field in ("version", "prev_published_version", "deleted_version", "published_version"):
                        if s.get(field):
                            _acc(cid, str(s.get(field)))
        return watermarks

    @staticmethod
    async def get_capability_version_watermark(cap_id: str) -> str:
        """获取指定能力（即使历史版本已被删除）的最高 SemVer 水位线。"""
        m = await MasterRepository.get_version_watermarks_map()
        return m.get((cap_id or "").strip(), "")

    @staticmethod
    async def list_orphaned_bundled_dependency_ids(parent_cap_id: str) -> list[str]:
        """查找仅服务于当前能力、设为 BUNDLED_ONLY 且无其他能力引用的专属子依赖 cap_id。"""
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            vcur = await conn.execute(
                "SELECT sanitized_meta_json FROM master_capability_versions WHERE cap_id = ?",
                (parent_cap_id,),
            )
            cand_ids: set[str] = set()
            for r in await vcur.fetchall():
                try:
                    meta = json.loads(r["sanitized_meta_json"] or "{}")
                except (json.JSONDecodeError, TypeError):
                    meta = {}
                deps = meta.get("dependencies") if isinstance(meta, dict) else []
                if isinstance(deps, list):
                    for dep in deps:
                        did = str(dep.get("cap_id") if isinstance(dep, dict) else dep).strip()
                        if did and did != parent_cap_id:
                            cand_ids.add(did)
            if not cand_ids:
                return []

            other_refs: set[str] = set()
            other_cur = await conn.execute(
                "SELECT cap_id, sanitized_meta_json FROM master_capability_versions WHERE cap_id != ?",
                (parent_cap_id,),
            )
            for r in await other_cur.fetchall():
                try:
                    meta = json.loads(r["sanitized_meta_json"] or "{}")
                except (json.JSONDecodeError, TypeError):
                    meta = {}
                deps = meta.get("dependencies") if isinstance(meta, dict) else []
                if isinstance(deps, list):
                    for dep in deps:
                        did = str(dep.get("cap_id") if isinstance(dep, dict) else dep).strip()
                        if did:
                            other_refs.add(did)

            placeholders = ",".join("?" for _ in cand_ids)
            bcur = await conn.execute(
                f"""
                SELECT cap_id FROM master_capabilities
                WHERE cap_id IN ({placeholders})
                  AND COALESCE(catalog_visibility, 'PUBLIC') = 'BUNDLED_ONLY'
                """,
                tuple(cand_ids),
            )
            return [str(r["cap_id"]) for r in await bcur.fetchall() if str(r["cap_id"]) not in other_refs]

    @staticmethod
    async def list_published_catalog_for_domains(
        domains: list[str],
        include_bundled: bool = False,
    ) -> list[dict[str, Any]]:
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            visibility_clause = "" if include_bundled else "AND COALESCE(c.catalog_visibility, 'PUBLIC') != 'BUNDLED_ONLY'"
            cur = await conn.execute(
                f"""
                SELECT c.cap_id, c.cap_type, c.name, c.domain, c.description, c.published_version,
                       COALESCE(c.catalog_visibility, 'PUBLIC') AS catalog_visibility,
                       COALESCE(c.bundle_summary_json, '{{}}') AS bundle_summary_json,
                       v.oss_object_key, v.artifact_sha256,
                       COALESCE(v.artifact_size_bytes, 0) AS artifact_size_bytes,
                       COALESCE(v.change_log, '') AS change_log,
                       v.sanitized_meta_json, v.published_at
                FROM master_capabilities c
                JOIN master_capability_versions v
                  ON c.cap_id = v.cap_id AND c.published_version = v.version
                WHERE c.status = 'PUBLISHED' AND v.status = 'PUBLISHED' AND v.test_passed = 1
                  {visibility_clause}
                ORDER BY c.updated_at DESC
                """
            )
            rows = [dict(r) for r in await cur.fetchall()]
        if not domains or "*" in domains:
            return rows
        allowed = {d.strip().lower() for d in domains if d.strip()}
        return [r for r in rows if str(r.get("domain") or "").lower() in allowed]

    # ────────────────────────── 单项能力授权 CRUD ──────────────────────────

    @staticmethod
    async def upsert_entitlement_request(
        *,
        node_id: str,
        cap_id: str,
        granted_version: str,
        apply_reason: str,
    ) -> dict[str, Any]:
        now = time.time()
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            prev_cur = await conn.execute(
                "SELECT id, status, granted_version FROM master_node_entitlements WHERE node_id = ? AND cap_id = ? LIMIT 1",
                (node_id, cap_id),
            )
            prev_row = await prev_cur.fetchone()
            was_already_pending = bool(
                prev_row
                and str(prev_row["status"] or "") == "PENDING"
                and str(prev_row["granted_version"] or "") == granted_version
            )
            await conn.execute(
                """
                INSERT INTO master_node_entitlements (
                    node_id, cap_id, granted_version, pin_version, status, apply_reason, updated_at
                ) VALUES (?, ?, ?, 0, 'PENDING', ?, ?)
                ON CONFLICT(node_id, cap_id) DO UPDATE SET
                    granted_version = excluded.granted_version,
                    apply_reason = excluded.apply_reason,
                    status = CASE WHEN master_node_entitlements.status = 'ACTIVE' THEN 'ACTIVE' ELSE 'PENDING' END,
                    updated_at = excluded.updated_at
                """,
                (node_id, cap_id, granted_version, apply_reason, now),
            )
            await conn.commit()
            cur = await conn.execute(
                "SELECT * FROM master_node_entitlements WHERE node_id = ? AND cap_id = ? LIMIT 1",
                (node_id, cap_id),
            )
            row = await cur.fetchone()
        res = dict(row) if row else {}
        if res:
            res["_was_already_pending"] = was_already_pending
        return res

    @staticmethod
    async def list_entitlements(node_id: str | None = None, status: str | None = None) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if node_id:
            clauses.append("e.node_id = ?")
            params.append(node_id)
        if status:
            clauses.append("e.status = ?")
            params.append(status)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            cur = await conn.execute(
                f"""
                SELECT e.*, c.name AS cap_name, c.cap_type, c.domain
                FROM master_node_entitlements e
                LEFT JOIN master_capabilities c ON e.cap_id = c.cap_id
                {where_sql}
                ORDER BY e.updated_at DESC LIMIT 200
                """,
                tuple(params),
            )
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    async def list_active_entitlements_with_versions(node_id: str) -> list[dict[str, Any]]:
        now = time.time()
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            cur = await conn.execute(
                """
                SELECT e.*, c.cap_type, c.name, c.domain, c.readonly_vault_ref,
                       v.oss_object_key, v.artifact_sha256,
                       COALESCE(v.artifact_size_bytes, 0) AS artifact_size_bytes,
                       COALESCE(v.change_log, '') AS change_log,
                       v.sanitized_meta_json, v.access_policies_json
                FROM master_node_entitlements e
                JOIN master_capabilities c ON e.cap_id = c.cap_id
                JOIN master_capability_versions v
                  ON e.cap_id = v.cap_id AND e.granted_version = v.version
                WHERE e.node_id = ?
                  AND e.status = 'ACTIVE'
                  AND c.status = 'PUBLISHED'
                  AND v.test_passed = 1
                  AND (e.expires_at IS NULL OR e.expires_at >= ?)
                """,
                (node_id, now),
            )
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    async def review_entitlement(
        *,
        entitlement_id: int,
        approved: bool,
        expires_at: float | None,
        pin_version: bool,
        granted_by: str,
    ) -> dict[str, Any]:
        now = time.time()
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            cur = await conn.execute(
                "SELECT * FROM master_node_entitlements WHERE id = ? LIMIT 1",
                (entitlement_id,),
            )
            row = await cur.fetchone()
            if not row:
                raise ValueError("授权申请记录不存在")
            ent = dict(row)
            new_status = "ACTIVE" if approved else "REVOKED"
            await conn.execute(
                """
                UPDATE master_node_entitlements
                SET status = ?, expires_at = ?, pin_version = ?, granted_by = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    new_status,
                    expires_at if approved else None,
                    1 if pin_version else 0,
                    granted_by,
                    now,
                    entitlement_id,
                ),
            )
            await conn.execute(
                "UPDATE master_client_nodes SET policy_version = policy_version + 1, updated_at = ? WHERE node_id = ?",
                (now, ent["node_id"]),
            )
            await conn.commit()
            cur2 = await conn.execute(
                "SELECT * FROM master_node_entitlements WHERE id = ? LIMIT 1",
                (entitlement_id,),
            )
            updated = await cur2.fetchone()
        return dict(updated) if updated else ent

    # ────────────────────────── v1.9.0 发布权限、观测统计、日志与反馈 CRUD ──────────────────────────

    @staticmethod
    async def update_node_publisher_role(
        node_id: str,
        *,
        can_publish_market: bool,
        auto_publish_market: bool,
    ) -> dict[str, Any] | None:
        """更新边缘节点向主控能力市场推送草稿与直通上架权限。"""
        now = time.time()
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            cur = await conn.execute(
                """
                UPDATE master_client_nodes
                SET can_publish_market = ?, auto_publish_market = ?, updated_at = ?
                WHERE node_id = ?
                """,
                (1 if can_publish_market else 0, 1 if auto_publish_market else 0, now, node_id),
            )
            if cur.rowcount == 0:
                return None
            await conn.commit()
        return await MasterRepository.get_node_by_id(node_id)

    @staticmethod
    async def mark_versions_artifact_pruned(cap_id: str, pruned_versions: list[str]) -> None:
        """记录历史废弃版本二进制包已被清理，保留版本元信息快照。"""
        if not pruned_versions:
            return
        placeholders = ",".join("?" for _ in pruned_versions)
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            await conn.execute(
                f"""
                UPDATE master_capability_versions
                SET artifact_pruned = 1
                WHERE cap_id = ? AND version IN ({placeholders})
                """,
                (cap_id, *pruned_versions),
            )
            await conn.commit()

    @staticmethod
    async def grant_entitlement_direct(
        *,
        node_id: str,
        cap_id: str,
        granted_version: str,
        granted_by: str,
        expires_at: float | None,
    ) -> dict[str, Any]:
        """直接为节点授予或激活指定能力权限（供专家依赖连带授权使用）。"""
        now = time.time()
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            await conn.execute(
                """
                INSERT INTO master_node_entitlements (
                    node_id, cap_id, granted_version, pin_version, status,
                    apply_reason, expires_at, granted_by, updated_at
                ) VALUES (?, ?, ?, 0, 'ACTIVE', '主能力连带依赖授权', ?, ?, ?)
                ON CONFLICT(node_id, cap_id) DO UPDATE SET
                    granted_version = CASE
                        WHEN master_node_entitlements.pin_version = 1 THEN master_node_entitlements.granted_version
                        ELSE excluded.granted_version
                    END,
                    status = 'ACTIVE',
                    expires_at = COALESCE(excluded.expires_at, master_node_entitlements.expires_at),
                    granted_by = excluded.granted_by,
                    updated_at = excluded.updated_at
                """,
                (node_id, cap_id, granted_version, expires_at, granted_by, now),
            )
            await conn.execute(
                "UPDATE master_client_nodes SET policy_version = policy_version + 1, updated_at = ? WHERE node_id = ?",
                (now, node_id),
            )
            await conn.commit()
            cur = await conn.execute(
                "SELECT * FROM master_node_entitlements WHERE node_id = ? AND cap_id = ? LIMIT 1",
                (node_id, cap_id),
            )
            row = await cur.fetchone()
        return dict(row) if row else {}

    @staticmethod
    async def batch_ingest_audit_and_metrics(
        *,
        node_id: str,
        audit_rows: list[tuple[Any, ...]],
        last_seq: int,
        last_hash: str,
        metric_deltas: dict[tuple[str, str], dict[str, Any]],
        installed_updates: dict[str, tuple[str, float]],
    ) -> None:
        """单一 SQLite 事务内批量落盘审计帧、更新节点高水位并一次性聚合刷新能力统计指标。"""
        now = time.time()
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            if audit_rows:
                await conn.executemany(
                    """
                    INSERT INTO master_edge_audit_logs (
                        log_id, node_id, chain_seq, level, event_type,
                        cap_id, cap_version, summary_json, prev_hash, curr_hash,
                        chain_valid, client_created_at, ingested_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                    """,
                    audit_rows,
                )
            await conn.execute(
                """
                UPDATE master_client_nodes
                SET last_audit_seq = ?, last_audit_hash = ?, updated_at = ?
                WHERE node_id = ?
                """,
                (last_seq, last_hash, now, node_id),
            )
            for (cap_id, version), delta in metric_deltas.items():
                if not cap_id:
                    continue
                ver_key = version or "unknown"
                await conn.execute(
                    """
                    INSERT INTO master_capability_metrics (
                        cap_id, version, download_count, invocation_count,
                        success_count, error_count, last_used_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(cap_id, version) DO UPDATE SET
                        download_count = master_capability_metrics.download_count + excluded.download_count,
                        invocation_count = master_capability_metrics.invocation_count + excluded.invocation_count,
                        success_count = master_capability_metrics.success_count + excluded.success_count,
                        error_count = master_capability_metrics.error_count + excluded.error_count,
                        last_used_at = CASE
                            WHEN excluded.last_used_at IS NULL THEN master_capability_metrics.last_used_at
                            WHEN master_capability_metrics.last_used_at IS NULL THEN excluded.last_used_at
                            ELSE MAX(master_capability_metrics.last_used_at, excluded.last_used_at)
                        END,
                        updated_at = excluded.updated_at
                    """,
                    (
                        cap_id,
                        ver_key,
                        int(delta.get("downloads", 0)),
                        int(delta.get("invocations", 0)),
                        int(delta.get("success", 0)),
                        int(delta.get("errors", 0)),
                        delta.get("last_used_at"),
                        now,
                    ),
                )
            for cap_id, (inst_ver, inst_ts) in installed_updates.items():
                if not cap_id or not inst_ver:
                    continue
                await conn.execute(
                    """
                    UPDATE master_node_entitlements
                    SET installed_version = ?, last_installed_at = ?
                    WHERE node_id = ? AND cap_id = ?
                    """,
                    (inst_ver, inst_ts, node_id, cap_id),
                )
            await conn.commit()

    @staticmethod
    async def record_capability_feedback(
        *,
        cap_id: str,
        cap_version: str,
        node_id: str,
        source_type: str,
        rating: int,
        category: str,
        comment: str,
        context_digest: str,
        cluster_key: str,
    ) -> dict[str, Any]:
        """落盘客户端显式评分或智能体使用反馈并同步聚合点赞/踩指标。"""
        fb_id = f"fb_{uuid.uuid4().hex[:12]}"
        now = time.time()
        ver_key = (cap_version or "").strip() or "unknown"
        pos_delta = 1 if rating > 0 else 0
        neg_delta = 1 if rating < 0 else 0
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            await conn.execute(
                """
                INSERT INTO master_capability_feedbacks (
                    feedback_id, cap_id, cap_version, node_id, source_type,
                    rating, category, comment, context_digest, cluster_key,
                    triage_status, adopted_version, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', '', ?)
                """,
                (
                    fb_id,
                    cap_id,
                    ver_key,
                    node_id,
                    source_type,
                    rating,
                    category,
                    comment,
                    context_digest,
                    cluster_key,
                    now,
                ),
            )
            if pos_delta or neg_delta:
                await conn.execute(
                    """
                    INSERT INTO master_capability_metrics (
                        cap_id, version, positive_feedback_count, negative_feedback_count, updated_at
                    ) VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(cap_id, version) DO UPDATE SET
                        positive_feedback_count = master_capability_metrics.positive_feedback_count + excluded.positive_feedback_count,
                        negative_feedback_count = master_capability_metrics.negative_feedback_count + excluded.negative_feedback_count,
                        updated_at = excluded.updated_at
                    """,
                    (cap_id, ver_key, pos_delta, neg_delta, now),
                )
            await conn.commit()
            cur = await conn.execute(
                "SELECT * FROM master_capability_feedbacks WHERE feedback_id = ? LIMIT 1",
                (fb_id,),
            )
            row = await cur.fetchone()
        return dict(row) if row else {"feedback_id": fb_id}

    @staticmethod
    async def mark_feedbacks_adopted(cap_id: str, feedback_ids: list[str], adopted_version: str) -> None:
        """将已针对性迭代的反馈条目标记为 ADOPTED。"""
        if not feedback_ids:
            return
        placeholders = ",".join("?" for _ in feedback_ids)
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            await conn.execute(
                f"""
                UPDATE master_capability_feedbacks
                SET triage_status = 'ADOPTED', adopted_version = ?
                WHERE cap_id = ? AND feedback_id IN ({placeholders})
                """,
                (adopted_version, cap_id, *feedback_ids),
            )
            await conn.commit()

    @staticmethod
    async def list_capability_audit_logs(
        cap_id: str,
        *,
        node_id: str | None = None,
        event_type: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """按能力 ID 查询客户端下载/升级/调用/报错操作日志流水（关联脱敏节点名）。"""
        clauses = ["l.cap_id = ?"]
        params: list[Any] = [cap_id]
        if node_id:
            clauses.append("l.node_id = ?")
            params.append(node_id)
        if event_type:
            clauses.append("l.event_type = ?")
            params.append(event_type)
        params.append(max(1, min(300, limit)))
        where_sql = " AND ".join(clauses)
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            cur = await conn.execute(
                f"""
                SELECT l.log_id, l.node_id, n.node_name, n.org_name, l.chain_seq,
                       l.level, l.event_type, l.cap_id, l.cap_version, l.summary_json,
                       l.client_created_at, l.ingested_at
                FROM master_edge_audit_logs l
                LEFT JOIN master_client_nodes n ON l.node_id = n.node_id
                WHERE {where_sql}
                ORDER BY l.ingested_at DESC
                LIMIT ?
                """,
                tuple(params),
            )
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    async def list_capability_feedbacks(
        cap_id: str,
        *,
        triage_status: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """查询指定能力的客户端用户评价与智能体反馈。"""
        clauses = ["f.cap_id = ?"]
        params: list[Any] = [cap_id]
        if triage_status:
            clauses.append("f.triage_status = ?")
            params.append(triage_status)
        params.append(max(1, min(300, limit)))
        where_sql = " AND ".join(clauses)
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            cur = await conn.execute(
                f"""
                SELECT f.*, n.node_name, n.org_name
                FROM master_capability_feedbacks f
                LEFT JOIN master_client_nodes n ON f.node_id = n.node_id
                WHERE {where_sql}
                ORDER BY f.created_at DESC
                LIMIT ?
                """,
                tuple(params),
            )
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    async def get_capability_insights(cap_id: str) -> dict[str, Any] | None:
        """获取单能力的版本指标、下游安装分布、客户端操作日志与聚合反馈全貌。"""
        cap = await MasterRepository.get_capability(cap_id)
        if not cap:
            return None

        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            met_cur = await conn.execute(
                "SELECT * FROM master_capability_metrics WHERE cap_id = ? ORDER BY updated_at DESC",
                (cap_id,),
            )
            version_metrics = [dict(m) for m in await met_cur.fetchall()]

            ent_cur = await conn.execute(
                """
                SELECT e.node_id, n.node_name, n.org_name, e.status,
                       e.granted_version, e.installed_version, e.pin_version,
                       e.last_installed_at, e.updated_at
                FROM master_node_entitlements e
                LEFT JOIN master_client_nodes n ON e.node_id = n.node_id
                WHERE e.cap_id = ?
                ORDER BY e.updated_at DESC
                """,
                (cap_id,),
            )
            node_deployments = [dict(r) for r in await ent_cur.fetchall()]

        audit_logs = await MasterRepository.list_capability_audit_logs(cap_id, limit=100)
        feedbacks = await MasterRepository.list_capability_feedbacks(cap_id, limit=100)
        totals = {
            "download_count": sum(int(m.get("download_count") or 0) for m in version_metrics),
            "invocation_count": sum(int(m.get("invocation_count") or 0) for m in version_metrics),
            "success_count": sum(int(m.get("success_count") or 0) for m in version_metrics),
            "error_count": sum(int(m.get("error_count") or 0) for m in version_metrics),
            "positive_feedback_count": sum(int(m.get("positive_feedback_count") or 0) for m in version_metrics),
            "negative_feedback_count": sum(int(m.get("negative_feedback_count") or 0) for m in version_metrics),
            "active_grants": sum(1 for d in node_deployments if d.get("status") == "ACTIVE"),
        }
        return {
            "capability": cap,
            "totals": totals,
            "version_metrics": version_metrics,
            "node_deployments": node_deployments,
            "audit_logs": audit_logs,
            "feedbacks": feedbacks,
        }

    @staticmethod
    async def fetch_dashboard_raw_snapshot(
        *,
        node_id: str | None = None,
        per_table_limit: int = 60,
        since_ts: float = 0.0,
    ) -> dict[str, Any]:
        """为全局态势大屏单次批量提取各核心主控表限流切片数据（强制单表 ORDER BY DESC + LIMIT 防慢查）。"""
        safe_limit = max(1, min(150, per_table_limit or 60))
        clean_node = (node_id or "").strip() or None
        node_alias_l = " WHERE l.node_id = ?" if clean_node else ""
        node_alias_r = " WHERE r.node_id = ?" if clean_node else ""
        node_alias_e = " WHERE e.node_id = ?" if clean_node else ""
        node_alias_f = " WHERE f.node_id = ?" if clean_node else ""
        node_alias_c = " WHERE c.owner_node_id = ?" if clean_node else ""

        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)

            # 1. 客户端节点清单（剥离 activation_token_hash 与非必要大公钥）
            n_cur = await conn.execute(
                """
                SELECT node_id, node_name, org_name, device_fingerprint_hash, client_version,
                       bound_role, bound_scope_json, status, market_access_status,
                       market_access_expires_at, catalog_scope_json, policy_version,
                       can_publish_market, auto_publish_market, active_sessions_count,
                       current_activity_type, last_audit_seq, last_audit_hash,
                       last_heartbeat_at, created_at, updated_at
                FROM master_client_nodes
                ORDER BY last_heartbeat_at DESC, created_at DESC
                LIMIT 500
                """
            )
            nodes = [dict(r) for r in await n_cur.fetchall()]

            # 2. 各节点授权与近 24h 审计汇总
            ent_agg_cur = await conn.execute(
                """
                SELECT node_id,
                       SUM(CASE WHEN status = 'ACTIVE' THEN 1 ELSE 0 END) AS active_cap_cnt,
                       SUM(CASE WHEN status = 'PENDING' THEN 1 ELSE 0 END) AS pending_cap_cnt
                FROM master_node_entitlements
                GROUP BY node_id
                """
            )
            entitlement_counts = [dict(r) for r in await ent_agg_cur.fetchall()]

            aud_agg_cur = await conn.execute(
                """
                SELECT node_id,
                       COUNT(*) AS total_24h_cnt,
                       SUM(CASE WHEN level = 'L3' THEN 1 ELSE 0 END) AS l3_24h_cnt,
                       SUM(CASE WHEN chain_valid = 0 THEN 1 ELSE 0 END) AS broken_24h_cnt
                FROM master_edge_audit_logs
                WHERE ingested_at >= ?
                GROUP BY node_id
                """,
                (since_ts,),
            )
            audit_counts = [dict(r) for r in await aud_agg_cur.fetchall()]

            # 3. 四类限流明细切片（全部走索引倒序 LIMIT）
            audit_params: tuple[Any, ...] = (clean_node, safe_limit) if clean_node else (safe_limit,)
            audit_cur = await conn.execute(
                f"""
                SELECT l.log_id, l.node_id, n.node_name, n.org_name, l.chain_seq,
                       l.level, l.event_type, l.cap_id, l.cap_version, l.summary_json,
                       l.sql_text, l.rule_hits_json, l.prev_hash, l.curr_hash,
                       l.chain_valid, l.client_created_at, l.ingested_at
                FROM master_edge_audit_logs l
                LEFT JOIN master_client_nodes n ON l.node_id = n.node_id
                {node_alias_l}
                ORDER BY l.ingested_at DESC
                LIMIT ?
                """,
                audit_params,
            )
            audit_logs = [dict(r) for r in await audit_cur.fetchall()]

            mr_cur = await conn.execute(
                f"""
                SELECT r.*, n.node_name, n.org_name
                FROM master_market_requests r
                LEFT JOIN master_client_nodes n ON r.node_id = n.node_id
                {node_alias_r}
                ORDER BY r.created_at DESC
                LIMIT ?
                """,
                audit_params,
            )
            market_requests = [dict(r) for r in await mr_cur.fetchall()]

            ent_cur = await conn.execute(
                f"""
                SELECT e.*, n.node_name, n.org_name, c.name AS cap_name, c.cap_type
                FROM master_node_entitlements e
                LEFT JOIN master_client_nodes n ON e.node_id = n.node_id
                LEFT JOIN master_capabilities c ON e.cap_id = c.cap_id
                {node_alias_e}
                ORDER BY e.updated_at DESC
                LIMIT ?
                """,
                audit_params,
            )
            entitlements = [dict(r) for r in await ent_cur.fetchall()]

            fb_cur = await conn.execute(
                f"""
                SELECT f.*, n.node_name, n.org_name, c.name AS cap_name
                FROM master_capability_feedbacks f
                LEFT JOIN master_client_nodes n ON f.node_id = n.node_id
                LEFT JOIN master_capabilities c ON f.cap_id = c.cap_id
                {node_alias_f}
                ORDER BY f.created_at DESC
                LIMIT ?
                """,
                audit_params,
            )
            feedbacks = [dict(r) for r in await fb_cur.fetchall()]

            retro_cur = await conn.execute(
                f"""
                SELECT r.*, n.node_name, n.org_name, c.name AS cap_name
                FROM master_retrospectives r
                LEFT JOIN master_client_nodes n ON r.node_id = n.node_id
                LEFT JOIN master_capabilities c ON r.cap_id = c.cap_id
                {node_alias_r}
                ORDER BY r.created_at DESC
                LIMIT ?
                """,
                audit_params,
            )
            retrospectives = [dict(r) for r in await retro_cur.fetchall()]

            ver_cur = await conn.execute(
                f"""
                SELECT v.version_id, v.cap_id, v.version, v.status, v.test_passed,
                       v.test_report_json, v.artifact_sha256, v.artifact_size_bytes,
                       v.change_log, v.created_at, v.published_at,
                       c.name AS cap_name, c.cap_type, c.domain, c.owner_node_id,
                       n.node_name AS owner_node_name
                FROM master_capability_versions v
                JOIN master_capabilities c ON v.cap_id = c.cap_id
                LEFT JOIN master_client_nodes n ON c.owner_node_id = n.node_id
                {node_alias_c}
                ORDER BY v.created_at DESC
                LIMIT ?
                """,
                audit_params,
            )
            cap_versions = [dict(r) for r in await ver_cur.fetchall()]

            # 4. 近 24h 小时级趋势桶（走 idx_master_audit_ingested 索引）
            trend_cur = await conn.execute(
                f"""
                SELECT CAST(ingested_at / 3600 AS INTEGER) AS hour_bucket,
                       COUNT(*) AS total_cnt,
                       SUM(CASE WHEN level = 'L3' THEN 1 ELSE 0 END) AS l3_cnt
                FROM master_edge_audit_logs
                WHERE ingested_at >= ?{(' AND node_id = ?' if clean_node else '')}
                GROUP BY hour_bucket
                ORDER BY hour_bucket ASC
                LIMIT 48
                """,
                (since_ts, clean_node) if clean_node else (since_ts,),
            )
            trend_buckets = [dict(r) for r in await trend_cur.fetchall()]

            # 5. 全局聚合精确计数
            async def _scalar_count(sql: str) -> int:
                cur_cnt = await conn.execute(sql)
                row_cnt = await cur_cnt.fetchone()
                return int(row_cnt[0]) if row_cnt is not None else 0

            pending_mr_cnt = await _scalar_count("SELECT COUNT(*) FROM master_market_requests WHERE status = 'PENDING'")
            pending_ent_cnt = await _scalar_count("SELECT COUNT(*) FROM master_node_entitlements WHERE status = 'PENDING'")
            open_retro_cnt = await _scalar_count("SELECT COUNT(*) FROM master_retrospectives WHERE triage_status = 'OPEN'")
            open_fb_cnt = await _scalar_count("SELECT COUNT(*) FROM master_capability_feedbacks WHERE triage_status = 'OPEN'")
            cap_total_cnt = await _scalar_count("SELECT COUNT(*) FROM master_capabilities")
            metrics_row = await (
                await conn.execute(
                    "SELECT COALESCE(SUM(download_count), 0) AS dl, COALESCE(SUM(invocation_count), 0) AS inv FROM master_capability_metrics"
                )
            ).fetchone()

        return {
            "nodes": nodes,
            "entitlement_counts": entitlement_counts,
            "audit_counts": audit_counts,
            "audit_logs": audit_logs,
            "market_requests": market_requests,
            "entitlements": entitlements,
            "feedbacks": feedbacks,
            "retrospectives": retrospectives,
            "cap_versions": cap_versions,
            "trend_buckets": trend_buckets,
            "totals": {
                "pending_market_requests": pending_mr_cnt,
                "pending_entitlements": pending_ent_cnt,
                "open_retrospectives": open_retro_cnt,
                "open_feedbacks": open_fb_cnt,
                "total_capabilities": cap_total_cnt,
                "total_downloads": int(metrics_row["dl"] if metrics_row else 0),
                "total_invocations": int(metrics_row["inv"] if metrics_row else 0),
            },
        }

    @staticmethod
    async def fetch_node_entitlements(node_id: str, *, limit: int = 100) -> list[dict[str, Any]]:
        """获取指定客户端节点的能力授权清单（受 LIMIT 保护）。"""
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            cur = await conn.execute(
                """
                SELECT e.id, e.node_id, e.cap_id, e.granted_version, e.installed_version,
                       e.pin_version, e.status, e.apply_reason, e.granted_by,
                       e.last_installed_at, e.updated_at,
                       c.name AS cap_name, c.cap_type, c.domain
                FROM master_node_entitlements e
                LEFT JOIN master_capabilities c ON e.cap_id = c.cap_id
                WHERE e.node_id = ?
                ORDER BY e.updated_at DESC
                LIMIT ?
                """,
                (node_id, max(1, min(200, limit or 100))),
            )
            rows = await cur.fetchall()
        return [dict(r) for r in rows]


