"""
主控端（Master Hub）纯异步 SQLite 仓储层（8 张核心表 + 部分唯一索引）。
严格遵循分层规范：仅封装数据库 DDL 与纯 CRUD，不含鉴权或密码学编排逻辑。
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from typing import Any

from .db import db_manager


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
    ) -> dict[str, Any]:
        now = time.time()
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            await conn.execute(
                """
                INSERT INTO master_client_nodes (
                    node_id, node_name, org_name, activation_token_hash,
                    bound_role, bound_scope_json, status, market_access_status,
                    policy_version, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'PENDING_ACTIVATE', 'LOCKED', 1, ?, ?)
                """,
                (
                    node_id,
                    node_name,
                    org_name,
                    activation_token_hash,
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
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            cur = await conn.execute(
                """
                SELECT * FROM master_client_nodes
                WHERE activation_token_hash = ? AND status = 'PENDING_ACTIVATE'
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
        device_fingerprint_hash: str,
        node_sign_pubkey: str,
        node_enc_pubkey: str,
        client_version: str,
    ) -> dict[str, Any]:
        """核销激活码并绑定设备指纹与双公钥；若设备已绑活跃节点则返回明确业务错误。"""
        now = time.time()
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            try:
                cur = await conn.execute(
                    """
                    UPDATE master_client_nodes
                    SET activation_token_hash = '',
                        device_fingerprint_hash = ?,
                        node_sign_pubkey = ?,
                        node_enc_pubkey = ?,
                        client_version = ?,
                        status = 'ACTIVE',
                        last_heartbeat_at = ?,
                        updated_at = ?
                    WHERE node_id = ? AND status = 'PENDING_ACTIVATE'
                    """,
                    (
                        device_fingerprint_hash,
                        node_sign_pubkey,
                        node_enc_pubkey,
                        client_version,
                        now,
                        now,
                        node_id,
                    ),
                )
                if cur.rowcount == 0:
                    raise ValueError("激活码无效或已被使用")
                await conn.commit()
            except sqlite3.IntegrityError as exc:
                raise ValueError("该物理设备已绑定其他活跃节点，请先吊销旧节点后再重新激活") from exc
        return await MasterRepository.get_node_by_id(node_id) or {}

    @staticmethod
    async def touch_node_heartbeat(node_id: str, client_version: str) -> None:
        now = time.time()
        async with db_manager.get_connection() as conn:
            await conn.execute(
                """
                UPDATE master_client_nodes
                SET client_version = ?, last_heartbeat_at = ?, updated_at = ?
                WHERE node_id = ?
                """,
                (client_version, now, now, node_id),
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
    ) -> dict[str, Any]:
        now = time.time()
        ver_id = f"cver_{uuid.uuid4().hex[:12]}"
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            await conn.execute(
                """
                INSERT INTO master_capabilities (
                    cap_id, cap_type, name, domain, description,
                    published_version, latest_draft_version, readonly_vault_ref,
                    status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, '', ?, ?, 'DRAFT', ?, ?)
                """,
                (
                    cap_id,
                    cap_type,
                    name,
                    domain,
                    description,
                    version,
                    readonly_vault_ref,
                    now,
                    now,
                ),
            )
            await conn.execute(
                """
                INSERT INTO master_capability_versions (
                    version_id, cap_id, version, status, test_passed,
                    oss_object_key, artifact_sha256, sanitized_meta_json,
                    access_policies_json, change_log, created_at
                ) VALUES (?, ?, ?, 'DRAFT', 0, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ver_id,
                    cap_id,
                    version,
                    oss_object_key,
                    artifact_sha256,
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
            try:
                await conn.execute(
                    """
                    INSERT INTO master_capability_versions (
                        version_id, cap_id, version, status, test_passed,
                        oss_object_key, artifact_sha256, sanitized_meta_json,
                        access_policies_json, source_retro_ids_json, change_log, created_at
                    ) VALUES (?, ?, ?, 'DRAFT', 0, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ver_id,
                        cap_id,
                        version,
                        oss_object_key,
                        artifact_sha256,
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
    async def list_capabilities() -> list[dict[str, Any]]:
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            cur = await conn.execute("SELECT * FROM master_capabilities ORDER BY updated_at DESC")
            rows = await cur.fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                d = dict(r)
                ver_cur = await conn.execute(
                    "SELECT * FROM master_capability_versions WHERE cap_id = ? ORDER BY created_at DESC",
                    (d["cap_id"],),
                )
                d["versions"] = [dict(v) for v in await ver_cur.fetchall()]
                out.append(d)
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
                SELECT DISTINCT node_id FROM master_node_entitlements
                WHERE cap_id = ? AND status = 'ACTIVE' AND pin_version = 0
                """,
                (cap_id,),
            )
            affected_nodes = [str(r["node_id"]) for r in await cur_ent.fetchall()]
            await conn.execute(
                """
                UPDATE master_node_entitlements
                SET granted_version = ?, updated_at = ?
                WHERE cap_id = ? AND status = 'ACTIVE' AND pin_version = 0
                """,
                (target_version, now, cap_id),
            )
            for nid in affected_nodes:
                await conn.execute(
                    "UPDATE master_client_nodes SET policy_version = policy_version + 1, updated_at = ? WHERE node_id = ?",
                    (now, nid),
                )
            await conn.commit()
        return await MasterRepository.get_capability(cap_id) or {}

    @staticmethod
    async def list_published_catalog_for_domains(domains: list[str]) -> list[dict[str, Any]]:
        async with db_manager.get_connection() as conn:
            await MasterRepository.ensure_tables(conn)
            cur = await conn.execute(
                """
                SELECT c.cap_id, c.cap_type, c.name, c.domain, c.description, c.published_version,
                       v.oss_object_key, v.artifact_sha256, v.sanitized_meta_json, v.published_at
                FROM master_capabilities c
                JOIN master_capability_versions v
                  ON c.cap_id = v.cap_id AND c.published_version = v.version
                WHERE c.status = 'PUBLISHED' AND v.status = 'PUBLISHED' AND v.test_passed = 1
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
        return dict(row) if row else {}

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
                       v.oss_object_key, v.artifact_sha256, v.sanitized_meta_json, v.access_policies_json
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

