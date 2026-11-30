"""v1.8.0 M3 连续序号防篡改审计、实时风控熔断与远程 Kill-Switch 单测。"""
from __future__ import annotations

import asyncio
import gzip
import json
import sys
import time
from pathlib import Path
from typing import Generator

import pytest
from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT_DIR / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from main import app  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.repository.db import db_manager  # noqa: E402
from app.repository.edge_repository import EdgeRepository  # noqa: E402
from app.repository.master_repository import MasterRepository  # noqa: E402
from app.service.edge.heartbeat_agent import edge_heartbeat_agent  # noqa: E402
from app.service.edge.policy_guard import edge_policy_guard, edge_secret_vault  # noqa: E402
from app.service.edge.telemetry_flusher import telemetry_flusher  # noqa: E402
from app.service.master.crypto_issuer import crypto_issuer  # noqa: E402
from app.service.master.edge_auth_guard import edge_nonce_cache  # noqa: E402

MASTER_HOST = "master.enterprise.example.com"
ADMIN_TOKEN = "test-master-admin-token-m3"


def _admin_headers() -> dict[str, str]:
    return {"Host": MASTER_HOST, "Authorization": f"Bearer {ADMIN_TOKEN}"}


@pytest.fixture(autouse=True)
def isolated_m3_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[Path, None, None]:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_file = data_dir / "agenthub_m3.db"

    monkeypatch.setattr(settings, "db_path", str(db_file))
    monkeypatch.setattr(db_manager, "db_path", str(db_file))
    monkeypatch.setattr(settings, "master_admin_token", ADMIN_TOKEN)
    monkeypatch.setattr(settings, "agenthub_role", "master")

    crypto_issuer.reset_caches()
    edge_nonce_cache.clear()
    edge_secret_vault.wipe_all()
    asyncio.run(db_manager.init_db())
    yield tmp_path
    edge_secret_vault.wipe_all()
    edge_nonce_cache.clear()
    crypto_issuer.reset_caches()


def _activate_node(client: TestClient, *, name: str, fp: str) -> str:
    cr = client.post(
        "/api/v1/master/admin/nodes",
        headers=_admin_headers(),
        json={"node_name": name, "bound_role": "province_admin"},
    )
    assert cr.status_code == 200
    tok = cr.json()["data"]["activation_token"]
    ks = edge_policy_guard.load_or_create_keystore(fingerprint_hash=fp, reset=True)
    body = json.dumps(
        {
            "activation_token": tok,
            "device_fingerprint_hash": fp,
            "node_sign_pubkey_b64": ks["sign_pub_b64"],
            "node_enc_pubkey_b64": ks["enc_pub_b64"],
            "client_version": "1.8.0",
        }
    ).encode("utf-8")
    hdrs = edge_policy_guard.build_signed_edge_headers(
        node_id="activating",
        method="POST",
        path="/api/v1/master/edge/activate",
        body_bytes=body,
        fingerprint_hash=fp,
    )
    hdrs["Host"] = MASTER_HOST
    hdrs["Content-Type"] = "application/json"
    act = client.post("/api/v1/master/edge/activate", headers=hdrs, content=body)
    assert act.status_code == 200, act.text
    return str(act.json()["data"]["node_id"])


def test_l1_l3_interleaved_continuous_chain_and_sent_cleanup() -> None:
    """验证 L1/L3 交错产生不误报断链，且仅清理 SENT>7天记录而不覆盖 PENDING。"""
    with TestClient(app) as client:
        fp = "fp_m3_chain_00001"
        node_id = _activate_node(client, name="chain-node", fp=fp)

        # 交错写入 L1 -> L3 -> L1
        r1 = asyncio.run(telemetry_flusher.record_edge_audit(level="L1", event_type="QUERY_OK", summary={"q": 1}))
        r2 = asyncio.run(telemetry_flusher.record_edge_audit(level="L3", event_type="P001_DENIED", summary={"table": "sys_user"}))
        r3 = asyncio.run(telemetry_flusher.record_edge_audit(level="L1", event_type="QUERY_OK", summary={"q": 2}))
        assert [r1["chain_seq"], r2["chain_seq"], r3["chain_seq"]] == [1, 2, 3]
        assert r2["prev_hash"] == r1["curr_hash"]
        assert r3["prev_hash"] == r2["curr_hash"]

        # 使用 gzip 压缩批量上报至主控
        batch_gz = gzip.compress(json.dumps({"events": [r1, r2, r3]}).encode("utf-8"))
        hdrs = edge_policy_guard.build_signed_edge_headers(
            node_id=node_id,
            method="POST",
            path="/api/v1/master/edge/telemetry/batch",
            body_bytes=batch_gz,
            fingerprint_hash=fp,
        )
        hdrs["Host"] = MASTER_HOST
        hdrs["Content-Type"] = "application/json"
        hdrs["Content-Encoding"] = "gzip"
        resp = client.post("/api/v1/master/edge/telemetry/batch", headers=hdrs, content=batch_gz)
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["accepted"] == 3
        assert data["chain_broken"] is False

        # 幂等重传相同批次不应报错
        hdrs2 = edge_policy_guard.build_signed_edge_headers(
            node_id=node_id,
            method="POST",
            path="/api/v1/master/edge/telemetry/batch",
            body_bytes=batch_gz,
            fingerprint_hash=fp,
        )
        hdrs2["Host"] = MASTER_HOST
        hdrs2["Content-Type"] = "application/json"
        hdrs2["Content-Encoding"] = "gzip"
        dup_resp = client.post("/api/v1/master/edge/telemetry/batch", headers=hdrs2, content=batch_gz)
        assert dup_resp.status_code == 200
        assert dup_resp.json()["data"]["deduplicated"] == 3

        # 标记 1,2 为 SENT 并将其 created_at 设为 10 天前，验证 cleanup 仅清理 SENT>7天且保留 PENDING
        asyncio.run(telemetry_flusher.mark_events_sent([1, 2]))

        async def _age_old_sent() -> None:
            old_ts = time.time() - 10 * 86400.0
            async with db_manager.get_connection() as conn:
                await conn.execute(
                    "UPDATE edge_telemetry_queue SET created_at = ? WHERE chain_seq IN (1, 2)",
                    (old_ts,),
                )
                await conn.commit()

        asyncio.run(_age_old_sent())
        cleaned = asyncio.run(telemetry_flusher.cleanup_old_sent(sent_ttl_days=7))
        assert cleaned == 2
        backlog = asyncio.run(telemetry_flusher.get_backlog_status(max_pending=0))
        assert backlog["pending_count"] == 1
        assert backlog["soft_locked"] is True
        assert backlog["lock_reason"] == "TELEMETRY_BACKLOG_SOFT_LOCK"


def test_tampered_hash_chain_triggers_auto_suspend() -> None:
    """验证篡改审计链哈希立即检出断链并将节点自动挂起（SUSPENDED）。"""
    with TestClient(app) as client:
        fp = "fp_m3_tamper_001"
        node_id = _activate_node(client, name="tamper-node", fp=fp)

        r1 = asyncio.run(telemetry_flusher.record_edge_audit(level="L1", event_type="QUERY_OK"))
        r1["curr_hash"] = "f" * 64  # 恶意篡改哈希

        body = json.dumps({"events": [r1]}).encode("utf-8")
        hdrs = edge_policy_guard.build_signed_edge_headers(
            node_id=node_id,
            method="POST",
            path="/api/v1/master/edge/telemetry/batch",
            body_bytes=body,
            fingerprint_hash=fp,
        )
        hdrs["Host"] = MASTER_HOST
        hdrs["Content-Type"] = "application/json"
        resp = client.post("/api/v1/master/edge/telemetry/batch", headers=hdrs, content=body)
        assert resp.status_code == 200
        assert resp.json()["data"]["chain_broken"] is True
        assert resp.json()["data"]["suspended"] is True

        node = asyncio.run(MasterRepository.get_node_by_id(node_id))
        assert node is not None
        assert node["status"] == "SUSPENDED"


def test_high_freq_violations_and_kill_switch_wipe() -> None:
    """验证 5 分钟内 >=3 次 P001-P003 越权自动熔断，以及 Kill-Switch 双清零内存与本地状态。"""
    with TestClient(app) as client:
        fp = "fp_m3_risk_00001"
        node_id = _activate_node(client, name="risk-node", fp=fp)

        # 连续 3 次 P001 越权事件上报
        events = [
            asyncio.run(telemetry_flusher.record_edge_audit(level="L3", event_type="P001_TABLE_DENIED")),
            asyncio.run(telemetry_flusher.record_edge_audit(level="L3", event_type="P002_RLS_MISSING")),
            asyncio.run(telemetry_flusher.record_edge_audit(level="L3", event_type="P003_OR_TAUTOLOGY")),
        ]
        body = json.dumps({"events": events}).encode("utf-8")
        hdrs = edge_policy_guard.build_signed_edge_headers(
            node_id=node_id,
            method="POST",
            path="/api/v1/master/edge/telemetry/batch",
            body_bytes=body,
            fingerprint_hash=fp,
        )
        hdrs["Host"] = MASTER_HOST
        hdrs["Content-Type"] = "application/json"
        resp = client.post("/api/v1/master/edge/telemetry/batch", headers=hdrs, content=body)
        assert resp.status_code == 200
        assert resp.json()["data"]["suspended"] is True

        # 验证本地收到 SUSPEND 策略包后内存凭据与本地锁定状态双清零
        edge_secret_vault.replace_all({"cap_sensitive": {"api_key": "must-be-wiped"}})
        bundle = asyncio.run(crypto_issuer.issue_policy_bundle(node_id))
        eval_res = asyncio.run(
            edge_policy_guard.verify_and_apply_bundle(
                bundle=bundle,
                master_base_url=f"https://{MASTER_HOST}",
                fingerprint_hash=fp,
            )
        )
        assert eval_res.valid is False
        assert eval_res.lock_reason == "NODE_SUSPENDED"
        assert edge_secret_vault.get_secret("cap_sensitive") is None
        state = asyncio.run(EdgeRepository.get_edge_state())
        assert state is not None
        assert state["lock_reason"] == "NODE_SUSPENDED"
