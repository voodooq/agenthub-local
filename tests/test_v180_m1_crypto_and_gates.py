"""v1.8.0 M1 密码学底座、双域网关与双阶段零信任门禁攻防单测。"""
from __future__ import annotations

import asyncio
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
from app.service.edge.policy_guard import (  # noqa: E402
    KeystoreDriftError,
    edge_policy_guard,
    edge_secret_vault,
)
from app.service.master.crypto_issuer import crypto_issuer  # noqa: E402
from app.service.master.edge_auth_guard import edge_nonce_cache  # noqa: E402

MASTER_HOST = "master.enterprise.example.com"
ADMIN_TOKEN = "test-master-admin-token-v180"


def _admin_headers() -> dict[str, str]:
    return {
        "Host": MASTER_HOST,
        "Authorization": f"Bearer {ADMIN_TOKEN}",
    }


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[Path, None, None]:
    """为每条用例构造隔离的 SQLite 库、密钥与 Nonce 缓存。"""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_file = data_dir / "agenthub_test.db"

    monkeypatch.setattr(settings, "db_path", str(db_file))
    monkeypatch.setattr(db_manager, "db_path", str(db_file))
    monkeypatch.setattr(settings, "master_admin_token", ADMIN_TOKEN)
    monkeypatch.setattr(settings, "agenthub_role", "master")
    monkeypatch.setattr(settings, "min_safe_client_version", "1.7.6")
    monkeypatch.setattr(settings, "edge_lease_ttl_seconds", 259200)

    crypto_issuer.reset_caches()
    edge_nonce_cache.clear()
    edge_secret_vault.wipe_all()
    asyncio.run(db_manager.init_db())
    yield data_dir
    edge_secret_vault.wipe_all()
    edge_nonce_cache.clear()
    crypto_issuer.reset_caches()


def _create_and_activate_node(
    client: TestClient,
    *,
    node_name: str,
    fingerprint_hash: str,
    client_version: str = "1.8.0",
    reset_keystore: bool = True,
) -> tuple[str, dict[str, str]]:
    """辅助方法：由主控生成激活码并用边缘密钥盒完成 PoP 激活。"""
    create_resp = client.post(
        "/api/v1/master/admin/nodes",
        headers=_admin_headers(),
        json={
            "node_name": node_name,
            "org_name": "TestOrg",
            "bound_role": "province_admin",
            "bound_scope": {"region_code": "310000"},
        },
    )
    assert create_resp.status_code == 200, create_resp.text
    activation_token = create_resp.json()["data"]["activation_token"]

    keystore = edge_policy_guard.load_or_create_keystore(
        fingerprint_hash=fingerprint_hash,
        reset=reset_keystore,
    )
    body_obj = {
        "activation_token": activation_token,
        "device_fingerprint_hash": fingerprint_hash,
        "node_sign_pubkey_b64": keystore["sign_pub_b64"],
        "node_enc_pubkey_b64": keystore["enc_pub_b64"],
        "client_version": client_version,
    }
    body_bytes = json.dumps(body_obj).encode("utf-8")
    signed_headers = edge_policy_guard.build_signed_edge_headers(
        node_id="activating",
        method="POST",
        path="/api/v1/master/edge/activate",
        body_bytes=body_bytes,
        fingerprint_hash=fingerprint_hash,
    )
    signed_headers["Host"] = MASTER_HOST
    signed_headers["Content-Type"] = "application/json"

    act_resp = client.post(
        "/api/v1/master/edge/activate",
        headers=signed_headers,
        content=body_bytes,
    )
    assert act_resp.status_code == 200, act_resp.text
    node_id = act_resp.json()["data"]["node_id"]
    return node_id, keystore


def test_master_8_tables_and_revoked_device_reactivation() -> None:
    """验证主控 8 表 + 边缘 3 表创建，以及 REVOKED 节点吊销后同设备指纹可重新激活。"""

    async def _check_tables() -> tuple[set[str], set[str]]:
        async with db_manager.get_connection() as conn:
            cur = await conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            tables = {str(r[0]) for r in await cur.fetchall()}
            idx_cur = await conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND name='idx_master_active_device_fp'"
            )
            indexes = {str(r[0]) for r in await idx_cur.fetchall()}
            return tables, indexes

    tables, indexes = asyncio.run(_check_tables())
    expected_master_tables = {
        "master_client_nodes",
        "master_market_requests",
        "master_capabilities",
        "master_capability_versions",
        "master_readonly_vault",
        "master_node_entitlements",
        "master_edge_audit_logs",
        "master_retrospectives",
    }
    expected_edge_tables = {
        "edge_master_state",
        "schema_local_overrides",
        "edge_telemetry_queue",
    }
    assert expected_master_tables.issubset(tables)
    assert expected_edge_tables.issubset(tables)
    assert "idx_master_active_device_fp" in indexes

    with TestClient(app) as client:
        fp = "fp_device_same_machine_001"
        node_id_1, _ = _create_and_activate_node(client, node_name="node-1", fingerprint_hash=fp)

        # 未吊销时同一设备指纹再次激活必须冲突（409）
        dup_resp = client.post(
            "/api/v1/master/admin/nodes",
            headers=_admin_headers(),
            json={"node_name": "node-dup", "bound_role": "guest"},
        )
        assert dup_resp.status_code == 200
        dup_token = dup_resp.json()["data"]["activation_token"]
        ks_dup = edge_policy_guard.load_or_create_keystore(fingerprint_hash=fp, reset=False)
        dup_body = json.dumps(
            {
                "activation_token": dup_token,
                "device_fingerprint_hash": fp,
                "node_sign_pubkey_b64": ks_dup["sign_pub_b64"],
                "node_enc_pubkey_b64": ks_dup["enc_pub_b64"],
                "client_version": "1.8.0",
            }
        ).encode("utf-8")
        dup_headers = edge_policy_guard.build_signed_edge_headers(
            node_id="activating",
            method="POST",
            path="/api/v1/master/edge/activate",
            body_bytes=dup_body,
            fingerprint_hash=fp,
        )
        dup_headers["Host"] = MASTER_HOST
        dup_headers["Content-Type"] = "application/json"
        conflict_resp = client.post("/api/v1/master/edge/activate", headers=dup_headers, content=dup_body)
        assert conflict_resp.status_code == 409

        # 管理员触发 Kill-Switch REVOKE 后，同设备指纹允许重新激活
        revoke_resp = client.post(
            f"/api/v1/master/admin/nodes/{node_id_1}/kill-switch",
            headers=_admin_headers(),
            json={"action": "REVOKE", "reason": "设备交接重建"},
        )
        assert revoke_resp.status_code == 200
        assert revoke_resp.json()["data"]["status"] == "REVOKED"

        node_id_2, _ = _create_and_activate_node(
            client,
            node_name="node-reborn",
            fingerprint_hash=fp,
            reset_keystore=True,
        )
        assert node_id_2 != node_id_1


def test_x25519_sealed_secrets_and_keystore_drift() -> None:
    """验证 X25519 密封信封跨节点不可解、以及硬件指纹漂移触发 KEYSTORE_FINGERPRINT_DRIFT。"""
    fp_a = "fp_node_a_hardware_001"
    fp_b = "fp_node_b_hardware_002"
    ks_a = edge_policy_guard.load_or_create_keystore(fingerprint_hash=fp_a, reset=True)
    enc_priv_a = ks_a["enc_priv_b64"]

    # 用节点 A 的 X25519 公钥密封机密凭据
    sealed_box = crypto_issuer.seal_secrets_for_node(
        node_id="node-a",
        node_enc_pubkey_b64=ks_a["enc_pub_b64"],
        secrets_dict={"cap_test": {"dsn": "postgres://ro_user:super_secret@10.0.0.8/prod"}},
    )

    # 重建为节点 B 的密钥盒，验证无法解开节点 A 的信封
    ks_b = edge_policy_guard.load_or_create_keystore(fingerprint_hash=fp_b, reset=True)
    with pytest.raises(Exception):
        edge_policy_guard.unseal_secrets(
            node_id="node-a",
            sealed_box=sealed_box,
            enc_priv_b64=ks_b["enc_priv_b64"],
        )

    # 节点 A 自己可正常解开并写入纯内存 EdgeSecretVault
    unsealed = edge_policy_guard.unseal_secrets(
        node_id="node-a",
        sealed_box=sealed_box,
        enc_priv_b64=enc_priv_a,
    )
    assert "super_secret" in unsealed["cap_test"]["dsn"]
    edge_secret_vault.replace_all(unsealed)
    assert edge_secret_vault.get_secret("cap_test") == unsealed["cap_test"]

    # 模拟硬件指纹变化读取原密钥盒：触发 KEYSTORE_FINGERPRINT_DRIFT
    with pytest.raises(KeystoreDriftError) as exc_info:
        edge_policy_guard.load_or_create_keystore(fingerprint_hash="fp_changed_hardware_999", reset=False)
    assert str(exc_info.value) == "KEYSTORE_FINGERPRINT_DRIFT"


def test_edge_gateway_ed25519_auth_and_nonce_replay_defense() -> None:
    """验证外部 Host 放行 + Ed25519 验签、篡改拒绝、时间窗超时与 Nonce 重放拦截。"""
    with TestClient(app) as client:
        # 1. 无管理员 Token 的外部 Host 访问 /master/admin/* 必须被拦截（403）
        unauth_admin = client.get("/api/v1/master/admin/nodes", headers={"Host": MASTER_HOST})
        assert unauth_admin.status_code == 403

        fp = "fp_auth_gateway_001"
        node_id, _ = _create_and_activate_node(client, node_name="auth-node", fingerprint_hash=fp)

        hb_body = json.dumps(
            {
                "device_fingerprint_hash": fp,
                "client_version": "1.8.0",
                "policy_version": 0,
            }
        ).encode("utf-8")

        # 2. 正常 Ed25519 签名 + 外部 Host 心跳成功
        valid_headers = edge_policy_guard.build_signed_edge_headers(
            node_id=node_id,
            method="POST",
            path="/api/v1/master/edge/heartbeat",
            body_bytes=hb_body,
            fingerprint_hash=fp,
        )
        valid_headers["Host"] = MASTER_HOST
        valid_headers["Content-Type"] = "application/json"
        ok_resp = client.post("/api/v1/master/edge/heartbeat", headers=valid_headers, content=hb_body)
        assert ok_resp.status_code == 200, ok_resp.text

        # 3. 原封不动重放同一个 Nonce 必须被 NonceTTLCache 拦截（401）
        replay_resp = client.post("/api/v1/master/edge/heartbeat", headers=valid_headers, content=hb_body)
        assert replay_resp.status_code == 401
        assert "NONCE_REPLAY_DETECTED" in replay_resp.text

        # 4. 篡改请求体后签名校验失败（401）
        tamper_headers = edge_policy_guard.build_signed_edge_headers(
            node_id=node_id,
            method="POST",
            path="/api/v1/master/edge/heartbeat",
            body_bytes=hb_body,
            fingerprint_hash=fp,
        )
        tamper_headers["Host"] = MASTER_HOST
        tamper_headers["Content-Type"] = "application/json"
        tampered_body = hb_body.replace(b"1.8.0", b"9.9.9")
        tamper_resp = client.post("/api/v1/master/edge/heartbeat", headers=tamper_headers, content=tampered_body)
        assert tamper_resp.status_code == 401

        # 5. 超出 ±300s 时间窗被拒绝（401）
        expired_headers = edge_policy_guard.build_signed_edge_headers(
            node_id=node_id,
            method="POST",
            path="/api/v1/master/edge/heartbeat",
            body_bytes=hb_body,
            fingerprint_hash=fp,
            timestamp_override=int(time.time()) - 600,
        )
        expired_headers["Host"] = MASTER_HOST
        expired_headers["Content-Type"] = "application/json"
        expired_resp = client.post("/api/v1/master/edge/heartbeat", headers=expired_headers, content=hb_body)
        assert expired_resp.status_code == 401


def test_lease_expiry_and_clock_rollback_detection() -> None:
    """验证 72h 租约过期锁死与系统时钟回拨触发 CLOCK_ROLLBACK_DETECTED 并清空内存凭据。"""
    with TestClient(app) as client:
        fp = "fp_lease_clock_001"
        node_id, _ = _create_and_activate_node(client, node_name="lease-node", fingerprint_hash=fp)

        bundle = asyncio.run(crypto_issuer.issue_policy_bundle(node_id))
        base_wall = int(time.time())
        asyncio.run(
            edge_policy_guard.verify_and_apply_bundle(
                bundle=bundle,
                master_base_url=f"https://{MASTER_HOST}",
                fingerprint_hash=fp,
                now_wall_override=base_wall,
            )
        )
        edge_secret_vault.replace_all({"cap_lease_check": {"token": "live-secret"}})

        # 租约期内正常放行
        ok_gate = asyncio.run(
            edge_policy_guard.evaluate_edge_runtime_gate(
                now_wall_override=base_wall + 100,
                mono_elapsed_override=100,
                fingerprint_hash=fp,
            )
        )
        assert ok_gate.valid is True
        assert edge_secret_vault.get_secret("cap_lease_check") is not None

        # 时钟回拨超过 300s：触发 CLOCK_ROLLBACK_DETECTED 并擦除内存凭据
        rollback_gate = asyncio.run(
            edge_policy_guard.evaluate_edge_runtime_gate(
                now_wall_override=base_wall - 400,
                mono_elapsed_override=120,
                fingerprint_hash=fp,
            )
        )
        assert rollback_gate.valid is False
        assert rollback_gate.lock_reason == "CLOCK_ROLLBACK_DETECTED"
        assert edge_secret_vault.get_secret("cap_lease_check") is None

        # 恢复正常时间并重新应用策略包后，模拟超过 72h 租约：触发 LEASE_EXPIRED_FAIL_CLOSED
        asyncio.run(
            edge_policy_guard.verify_and_apply_bundle(
                bundle=bundle,
                master_base_url=f"https://{MASTER_HOST}",
                fingerprint_hash=fp,
                now_wall_override=base_wall,
            )
        )
        expired_gate = asyncio.run(
            edge_policy_guard.evaluate_edge_runtime_gate(
                now_wall_override=base_wall + settings.edge_lease_ttl_seconds + 10,
                mono_elapsed_override=settings.edge_lease_ttl_seconds + 10,
                fingerprint_hash=fp,
            )
        )
        assert expired_gate.valid is False
        assert expired_gate.lock_reason == "LEASE_EXPIRED_FAIL_CLOSED"


def test_market_gate_anti_enumeration_and_4_auto_checks() -> None:
    """验证第一道门：未授权节点访问目录/申请统一返回 403，版本过低体检拦截，管理员审批后解锁。"""
    with TestClient(app) as client:
        cap_resp = client.post(
            "/api/v1/master/admin/capabilities",
            headers=_admin_headers(),
            json={
                "cap_id": "cap_ops_kb",
                "cap_type": "kb",
                "name": "运维知识库",
                "domain": "ops",
                "version": "1.0.0",
                "sanitized_meta": {"summary": "脱敏运维文档"},
                "access_policies": {"allowed_roles": ["province_admin"]},
            },
        )
        assert cap_resp.status_code == 200
        assert (
            client.post(
                "/api/v1/master/admin/capabilities/cap_ops_kb/versions/1.0.0/test",
                headers=_admin_headers(),
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/master/admin/capabilities/cap_ops_kb/publish",
                headers=_admin_headers(),
                json={"version": "1.0.0"},
            ).status_code
            == 200
        )

        # 节点未开启市场前：枚举 /market/catalog 与 /market/apply 均返回 403（使用独立探针节点以免污染后续 7 天无 L3 体检）
        probe_fp = "fp_market_probe_001"
        probe_node_id, _ = _create_and_activate_node(
            client,
            node_name="probe-node",
            fingerprint_hash=probe_fp,
            client_version="1.8.0",
        )

        cat_headers = edge_policy_guard.build_signed_edge_headers(
            node_id=probe_node_id,
            method="GET",
            path="/api/v1/master/edge/market/catalog",
            body_bytes=b"",
            fingerprint_hash=probe_fp,
        )
        cat_headers["Host"] = MASTER_HOST
        locked_cat = client.get("/api/v1/master/edge/market/catalog", headers=cat_headers)
        assert locked_cat.status_code == 403

        apply_cap_body = json.dumps({"cap_id": "cap_ops_kb", "reason": "probe"}).encode("utf-8")
        apply_cap_headers = edge_policy_guard.build_signed_edge_headers(
            node_id=probe_node_id,
            method="POST",
            path="/api/v1/master/edge/market/apply",
            body_bytes=apply_cap_body,
            fingerprint_hash=probe_fp,
        )
        apply_cap_headers["Host"] = MASTER_HOST
        apply_cap_headers["Content-Type"] = "application/json"
        locked_apply = client.post(
            "/api/v1/master/edge/market/apply",
            headers=apply_cap_headers,
            content=apply_cap_body,
        )
        assert locked_apply.status_code == 403

        # 创建正常节点，先以过低版本申请市场准入：自动体检不通过 -> AUTO_REJECTED
        fp = "fp_market_gate_001"
        node_id, _ = _create_and_activate_node(
            client,
            node_name="market-node",
            fingerprint_hash=fp,
            client_version="1.7.0",
        )

        # 申请市场准入时客户端版本过低：自动体检不通过 -> AUTO_REJECTED
        req_body_low = json.dumps(
            {"device_fingerprint_hash": fp, "client_version": "1.7.0", "reason": "申请开通"}
        ).encode("utf-8")
        req_headers_low = edge_policy_guard.build_signed_edge_headers(
            node_id=node_id,
            method="POST",
            path="/api/v1/master/edge/market/access-request",
            body_bytes=req_body_low,
            fingerprint_hash=fp,
        )
        req_headers_low["Host"] = MASTER_HOST
        req_headers_low["Content-Type"] = "application/json"
        low_ver_resp = client.post(
            "/api/v1/master/edge/market/access-request",
            headers=req_headers_low,
            content=req_body_low,
        )
        assert low_ver_resp.status_code == 200
        low_data = low_ver_resp.json()["data"]
        assert low_data["auto_check_passed"] is False
        assert low_data["status"] == "AUTO_REJECTED"
        assert low_data["checks"]["version_compliant"] is False

        # 升级版本并重发申请：4 项体检全部通过 -> PENDING
        req_body_ok = json.dumps(
            {"device_fingerprint_hash": fp, "client_version": "1.8.0", "reason": "升级后申请"}
        ).encode("utf-8")
        req_headers_ok = edge_policy_guard.build_signed_edge_headers(
            node_id=node_id,
            method="POST",
            path="/api/v1/master/edge/market/access-request",
            body_bytes=req_body_ok,
            fingerprint_hash=fp,
        )
        req_headers_ok["Host"] = MASTER_HOST
        req_headers_ok["Content-Type"] = "application/json"
        pass_req_resp = client.post(
            "/api/v1/master/edge/market/access-request",
            headers=req_headers_ok,
            content=req_body_ok,
        )
        assert pass_req_resp.status_code == 200, pass_req_resp.text
        pass_data = pass_req_resp.json()["data"]
        assert pass_data["auto_check_passed"] is True
        request_id = pass_data["request"]["request_id"]

        # 管理员审批通过后，节点可正常访问能力目录
        review_resp = client.post(
            f"/api/v1/master/admin/market/requests/{request_id}/review",
            headers=_admin_headers(),
            json={"approved": True, "catalog_scope": ["ops"], "expires_days": 90},
        )
        assert review_resp.status_code == 200

        cat_headers_2 = edge_policy_guard.build_signed_edge_headers(
            node_id=node_id,
            method="GET",
            path="/api/v1/master/edge/market/catalog",
            body_bytes=b"",
            fingerprint_hash=fp,
        )
        cat_headers_2["Host"] = MASTER_HOST
        unlocked_cat = client.get("/api/v1/master/edge/market/catalog", headers=cat_headers_2)
        assert unlocked_cat.status_code == 200
        caps = unlocked_cat.json()["data"]
        assert len(caps) == 1
        assert caps[0]["cap_id"] == "cap_ops_kb"
        assert caps[0]["published_version"] == "1.0.0"


def test_capability_multi_version_draft_isolation_and_rollback() -> None:
    """验证第二道门：线上 v1.0.0 运行期间新建 v1.1.0 DRAFT 互不干扰、未测禁止发布及一键回滚。"""
    with TestClient(app) as client:
        assert (
            client.post(
                "/api/v1/master/admin/capabilities",
                headers=_admin_headers(),
                json={
                    "cap_id": "cap_sql_expert",
                    "cap_type": "expert",
                    "name": "数据查询专家",
                    "domain": "general",
                    "version": "1.0.0",
                    "sanitized_meta": {
                        "description": "v1.0.0",
                        "system_prompt": "你是数据查询专家",
                    },
                },
            ).status_code
            == 200
        )
        # 未通过 Test Gate 直接发布必须拒绝（400）
        untested_pub = client.post(
            "/api/v1/master/admin/capabilities/cap_sql_expert/publish",
            headers=_admin_headers(),
            json={"version": "1.0.0"},
        )
        assert untested_pub.status_code == 400

        test_v1 = client.post(
            "/api/v1/master/admin/capabilities/cap_sql_expert/versions/1.0.0/test",
            headers=_admin_headers(),
        )
        assert test_v1.status_code == 200
        assert test_v1.json()["data"]["passed"] is True

        assert (
            client.post(
                "/api/v1/master/admin/capabilities/cap_sql_expert/publish",
                headers=_admin_headers(),
                json={"version": "1.0.0"},
            ).status_code
            == 200
        )

        # 新建 v1.1.0 DRAFT 草稿，验证线上 active published_version 依然是 1.0.0
        assert (
            client.post(
                "/api/v1/master/admin/capabilities/cap_sql_expert/versions",
                headers=_admin_headers(),
                json={
                    "version": "1.1.0",
                    "sanitized_meta": {
                        "description": "v1.1.0 draft",
                        "system_prompt": "你是升级版数据查询专家",
                    },
                    "change_log": "复盘补丁",
                },
            ).status_code
            == 200
        )
        list_resp = client.get("/api/v1/master/admin/capabilities", headers=_admin_headers())
        assert list_resp.status_code == 200
        cap = list_resp.json()["data"][0]
        assert cap["published_version"] == "1.0.0"
        assert {v["version"] for v in cap["versions"]} == {"1.0.0", "1.1.0"}

        # 测试通过并发布 v1.1.0，随后一键回滚至 v1.0.0
        assert (
            client.post(
                "/api/v1/master/admin/capabilities/cap_sql_expert/versions/1.1.0/test",
                headers=_admin_headers(),
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/master/admin/capabilities/cap_sql_expert/publish",
                headers=_admin_headers(),
                json={"version": "1.1.0"},
            ).status_code
            == 200
        )
        rollback_resp = client.post(
            "/api/v1/master/admin/capabilities/cap_sql_expert/publish",
            headers=_admin_headers(),
            json={"version": "1.0.0"},
        )
        assert rollback_resp.status_code == 200
        assert rollback_resp.json()["data"]["published_version"] == "1.0.0"
