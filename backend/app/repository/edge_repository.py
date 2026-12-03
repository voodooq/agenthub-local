"""
边缘客户端（Edge Client）本地异步 SQLite 仓储层（3 张新表 + 存量业务表托管列迁移）。
"""
from __future__ import annotations

import json
import time
from typing import Any

from .db import db_manager


class EdgeRepository:
    """边缘客户端本地托管状态、Overlay 与遥测队列异步仓储。"""

    @staticmethod
    async def ensure_tables(conn: Any) -> None:
        """幂等创建客户端 3 张表，并为存量资产表补充 managed_by_master 托管标识列。"""
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS edge_master_state (
                state_key                 TEXT PRIMARY KEY DEFAULT 'primary',
                master_base_url           TEXT NOT NULL DEFAULT '',
                master_pubkey             TEXT NOT NULL DEFAULT '',
                node_id                   TEXT NOT NULL DEFAULT '',
                policy_version            INTEGER NOT NULL DEFAULT 0,
                signed_bundle_json        TEXT NOT NULL DEFAULT '{}',
                verified_wall_ts          REAL NOT NULL DEFAULT 0,
                lease_ttl_seconds         INTEGER NOT NULL DEFAULT 259200,
                max_observed_wall_ts      REAL NOT NULL DEFAULT 0,
                lock_reason               TEXT NOT NULL DEFAULT '',
                updated_at                REAL NOT NULL
            )
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_local_overrides (
                override_id               TEXT PRIMARY KEY,
                profile_id                TEXT NOT NULL,
                cap_id                    TEXT NOT NULL,
                base_version              TEXT NOT NULL DEFAULT '',
                target_type               TEXT NOT NULL,
                target_key                TEXT NOT NULL,
                override_value_json       TEXT NOT NULL,
                updated_at                REAL NOT NULL,
                UNIQUE(profile_id, target_type, target_key)
            )
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS edge_telemetry_queue (
                seq_id                    INTEGER PRIMARY KEY AUTOINCREMENT,
                queue_type                TEXT NOT NULL,
                chain_seq                 INTEGER NOT NULL DEFAULT 0,
                level                     TEXT NOT NULL,
                payload_json              TEXT NOT NULL,
                prev_hash                 TEXT NOT NULL DEFAULT '',
                curr_hash                 TEXT NOT NULL DEFAULT '',
                sync_status               TEXT NOT NULL DEFAULT 'PENDING',
                retry_count               INTEGER NOT NULL DEFAULT 0,
                created_at                REAL NOT NULL
            )
            """
        )
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_edge_telemetry_pending ON edge_telemetry_queue(queue_type, sync_status, chain_seq ASC)"
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS edge_installed_capabilities (
                cap_id              TEXT PRIMARY KEY,
                cap_type            TEXT NOT NULL,
                installed_version   TEXT NOT NULL DEFAULT '',
                install_dir         TEXT NOT NULL DEFAULT '',
                artifact_sha256     TEXT NOT NULL DEFAULT '',
                local_asset_id      TEXT NOT NULL DEFAULT '',
                prev_version        TEXT NOT NULL DEFAULT '',
                prev_install_dir    TEXT NOT NULL DEFAULT '',
                status              TEXT NOT NULL DEFAULT 'ACTIVE',
                installed_at        REAL NOT NULL,
                updated_at          REAL NOT NULL
            )
            """
        )

        # 对存量表幂等补充托管标记字段
        for tbl in ("schema_profiles", "wiki_spaces", "knowledge_bases", "agent_profiles"):
            cur = await conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1",
                (tbl,),
            )
            if not await cur.fetchone():
                continue
            col_cur = await conn.execute(f"PRAGMA table_info({tbl})")
            cols = {row["name"] for row in await col_cur.fetchall()}
            if "managed_by_master" not in cols:
                await conn.execute(f"ALTER TABLE {tbl} ADD COLUMN managed_by_master INTEGER NOT NULL DEFAULT 0")
            if "source_cap_id" not in cols:
                await conn.execute(f"ALTER TABLE {tbl} ADD COLUMN source_cap_id TEXT NOT NULL DEFAULT ''")
            if "master_version" not in cols:
                await conn.execute(f"ALTER TABLE {tbl} ADD COLUMN master_version TEXT NOT NULL DEFAULT ''")

        await conn.commit()

    @staticmethod
    async def get_edge_state() -> dict[str, Any] | None:
        async with db_manager.get_connection() as conn:
            await EdgeRepository.ensure_tables(conn)
            cur = await conn.execute(
                "SELECT * FROM edge_master_state WHERE state_key = 'primary' LIMIT 1"
            )
            row = await cur.fetchone()
        return dict(row) if row else None

    @staticmethod
    async def save_edge_state(
        *,
        master_base_url: str,
        master_pubkey: str,
        node_id: str,
        policy_version: int,
        signed_bundle_json: str,
        verified_wall_ts: float,
        lease_ttl_seconds: int,
        max_observed_wall_ts: float,
        lock_reason: str = "",
        reset_watermark: bool = False,
        clear_telemetry_queue: bool | None = None,
    ) -> None:
        now = time.time()
        async with db_manager.get_connection() as conn:
            await EdgeRepository.ensure_tables(conn)
            prev_row = await (
                await conn.execute(
                    "SELECT node_id FROM edge_master_state WHERE state_key = 'primary' LIMIT 1"
                )
            ).fetchone()
            prev_node_id = str(prev_row["node_id"] or "") if prev_row else ""
            # 切换新节点或显式要求重建队列时清空旧审计队列；同 node_id 重绑则交由 TelemetryFlusher 按 audit_anchor 重排保留
            should_clear_queue = (
                bool(clear_telemetry_queue)
                if clear_telemetry_queue is not None
                else (reset_watermark or (bool(prev_node_id) and prev_node_id != node_id))
            )
            if should_clear_queue or (prev_node_id and prev_node_id != node_id):
                await conn.execute("DELETE FROM edge_telemetry_queue")
            await conn.execute(
                """
                INSERT INTO edge_master_state (
                    state_key, master_base_url, master_pubkey, node_id, policy_version,
                    signed_bundle_json, verified_wall_ts, lease_ttl_seconds,
                    max_observed_wall_ts, lock_reason, updated_at
                ) VALUES ('primary', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(state_key) DO UPDATE SET
                    master_base_url = CASE WHEN excluded.master_base_url != '' THEN excluded.master_base_url ELSE edge_master_state.master_base_url END,
                    master_pubkey = excluded.master_pubkey,
                    node_id = excluded.node_id,
                    policy_version = excluded.policy_version,
                    signed_bundle_json = excluded.signed_bundle_json,
                    verified_wall_ts = excluded.verified_wall_ts,
                    lease_ttl_seconds = excluded.lease_ttl_seconds,
                    max_observed_wall_ts = CASE
                        WHEN ? THEN excluded.max_observed_wall_ts
                        ELSE MAX(edge_master_state.max_observed_wall_ts, excluded.max_observed_wall_ts)
                    END,
                    lock_reason = excluded.lock_reason,
                    updated_at = excluded.updated_at
                """,
                (
                    master_base_url,
                    master_pubkey,
                    node_id,
                    policy_version,
                    signed_bundle_json,
                    verified_wall_ts,
                    lease_ttl_seconds,
                    max_observed_wall_ts,
                    lock_reason,
                    now,
                    1 if reset_watermark else 0,
                ),
            )
            await conn.commit()

    @staticmethod
    async def update_wall_clock_watermark(new_wall_ts: float) -> None:
        async with db_manager.get_connection() as conn:
            await EdgeRepository.ensure_tables(conn)
            await conn.execute(
                """
                UPDATE edge_master_state
                SET max_observed_wall_ts = MAX(max_observed_wall_ts, ?), updated_at = ?
                WHERE state_key = 'primary'
                """,
                (new_wall_ts, new_wall_ts),
            )
            await conn.commit()

    @staticmethod
    async def set_lock_reason(lock_reason: str, *, wipe_secrets: bool = False) -> None:
        now = time.time()
        async with db_manager.get_connection() as conn:
            await EdgeRepository.ensure_tables(conn)
            if wipe_secrets:
                cur = await conn.execute(
                    "SELECT signed_bundle_json FROM edge_master_state WHERE state_key = 'primary' LIMIT 1"
                )
                row = await cur.fetchone()
                clean_bundle_json = "{}"
                if row and row["signed_bundle_json"]:
                    try:
                        parsed = json.loads(row["signed_bundle_json"])
                        if isinstance(parsed, dict) and isinstance(parsed.get("payload"), dict):
                            parsed["payload"]["encrypted_secrets"] = {}
                        clean_bundle_json = json.dumps(parsed, ensure_ascii=False)
                    except json.JSONDecodeError:
                        clean_bundle_json = "{}"
                await conn.execute(
                    """
                    UPDATE edge_master_state
                    SET lock_reason = ?, signed_bundle_json = ?, updated_at = ?
                    WHERE state_key = 'primary'
                    """,
                    (lock_reason, clean_bundle_json, now),
                )
            else:
                await conn.execute(
                    """
                    UPDATE edge_master_state
                    SET lock_reason = ?, updated_at = ?
                    WHERE state_key = 'primary'
                    """,
                    (lock_reason, now),
                )
            await conn.commit()

    @staticmethod
    async def get_installed_capability(cap_id: str) -> dict[str, Any] | None:
        async with db_manager.get_connection() as conn:
            await EdgeRepository.ensure_tables(conn)
            cur = await conn.execute(
                "SELECT * FROM edge_installed_capabilities WHERE cap_id = ? LIMIT 1",
                (cap_id,),
            )
            row = await cur.fetchone()
        return dict(row) if row else None

    @staticmethod
    async def list_installed_capabilities() -> list[dict[str, Any]]:
        async with db_manager.get_connection() as conn:
            await EdgeRepository.ensure_tables(conn)
            cur = await conn.execute(
                "SELECT * FROM edge_installed_capabilities ORDER BY updated_at DESC"
            )
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    async def upsert_installed_capability(
        *,
        cap_id: str,
        cap_type: str,
        installed_version: str,
        install_dir: str,
        artifact_sha256: str = "",
        local_asset_id: str = "",
        prev_version: str = "",
        prev_install_dir: str = "",
        status: str = "ACTIVE",
    ) -> dict[str, Any]:
        now = time.time()
        async with db_manager.get_connection() as conn:
            await EdgeRepository.ensure_tables(conn)
            await conn.execute(
                """
                INSERT INTO edge_installed_capabilities (
                    cap_id, cap_type, installed_version, install_dir, artifact_sha256,
                    local_asset_id, prev_version, prev_install_dir, status, installed_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cap_id) DO UPDATE SET
                    cap_type = excluded.cap_type,
                    installed_version = excluded.installed_version,
                    install_dir = excluded.install_dir,
                    artifact_sha256 = excluded.artifact_sha256,
                    local_asset_id = excluded.local_asset_id,
                    prev_version = CASE
                        WHEN excluded.prev_version != '' THEN excluded.prev_version
                        ELSE edge_installed_capabilities.prev_version
                    END,
                    prev_install_dir = CASE
                        WHEN excluded.prev_install_dir != '' THEN excluded.prev_install_dir
                        ELSE edge_installed_capabilities.prev_install_dir
                    END,
                    status = excluded.status,
                    updated_at = excluded.updated_at
                """,
                (
                    cap_id,
                    cap_type,
                    installed_version,
                    install_dir,
                    artifact_sha256,
                    local_asset_id,
                    prev_version,
                    prev_install_dir,
                    status,
                    now,
                    now,
                ),
            )
            await conn.commit()
        return await EdgeRepository.get_installed_capability(cap_id) or {}

    @staticmethod
    async def mark_installed_capability_missing(cap_id: str) -> None:
        """当同节点重绑校验发现本地物理文件或数据库载体缺失时，标记为 MISSING 以提示用户重新下载。"""
        now = time.time()
        async with db_manager.get_connection() as conn:
            await EdgeRepository.ensure_tables(conn)
            await conn.execute(
                "UPDATE edge_installed_capabilities SET status = 'MISSING', updated_at = ? WHERE cap_id = ?",
                (now, cap_id),
            )
            await conn.commit()

