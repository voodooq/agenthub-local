"""v1.8.1 Phase A: 统一 Runbook 内核、ops_admin 隔离与跨库定时对账单测。"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any, Generator

import pytest
from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT_DIR / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from main import app  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.repository.db import db_manager  # noqa: E402
from app.schema.access_control import (  # noqa: E402
    CallerIdentity,
    DEFAULT_ROLE_POLICIES,
    audit_sql_access_control,
)
from app.schema.master_edge_schema import RunbookSpec  # noqa: E402
from app.service.edge.policy_guard import edge_policy_guard, edge_secret_vault  # noqa: E402
from app.service.edge.runbook_runner import runbook_runner  # noqa: E402
from app.service.master.crypto_issuer import crypto_issuer  # noqa: E402
from app.service.master.edge_auth_guard import edge_nonce_cache  # noqa: E402

MASTER_HOST = "master.enterprise.example.com"
ADMIN_TOKEN = "test-master-admin-token-v181a"


def _admin_headers() -> dict[str, str]:
    return {"Host": MASTER_HOST, "Authorization": f"Bearer {ADMIN_TOKEN}"}


@pytest.fixture(autouse=True)
def isolated_v181a_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[Path, None, None]:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_file = data_dir / "agenthub_v181a.db"

    monkeypatch.setattr(settings, "db_path", str(db_file))
    monkeypatch.setattr(db_manager, "db_path", str(db_file))
    monkeypatch.setattr(settings, "master_admin_token", ADMIN_TOKEN)
    monkeypatch.setattr(settings, "agenthub_role", "hybrid")

    crypto_issuer.reset_caches()
    edge_nonce_cache.clear()
    edge_secret_vault.wipe_all()
    asyncio.run(db_manager.init_db())
    yield tmp_path
    edge_secret_vault.wipe_all()
    edge_nonce_cache.clear()
    crypto_issuer.reset_caches()


def test_ops_admin_isolated_from_biz_sql_and_runbook_test_gate() -> None:
    """验证 ops_admin 禁止查询业务明细，以及 Runbook Test Gate 拦截 mutation+Cron 与宽泛正则。"""
    # 1. ops_admin 业务数据隔离校验
    assert DEFAULT_ROLE_POLICIES["ops_admin"]["allow_biz_sql"] is False
    ops_caller = CallerIdentity(channel="im_bot", role="ops_admin", scope={})
    violations = audit_sql_access_control("SELECT * FROM orders", ops_caller)
    assert len(violations) >= 1
    assert violations[0]["rule_code"] == "P001"

    with TestClient(app) as client:
        # 2. mutation 类 Runbook 开启定时 Cron：Test Gate 必须拒绝
        assert (
            client.post(
                "/api/v1/master/admin/capabilities",
                headers=_admin_headers(),
                json={
                    "cap_id": "rb_bad_mut_cron",
                    "cap_type": "runbook",
                    "name": "非法定时变更剧本",
                    "domain": "ops",
                    "version": "1.0.0",
                    "sanitized_meta": {
                        "runbook_id": "rb_bad_mut_cron",
                        "runbook_kind": "ssh_ops",
                        "risk_level": "mutation",
                        "schedule": {"enabled": True, "cron": "0 8 * * *"},
                        "ssh_ops_spec": {
                            "vault_ref": "vault_1",
                            "command_template": "docker restart {{svc}}",
                            "params_schema": {"svc": {"type": "string", "pattern": ".*"}},
                        },
                    },
                },
            ).status_code
            == 200
        )
        bad_test = client.post(
            "/api/v1/master/admin/capabilities/rb_bad_mut_cron/versions/1.0.0/test",
            headers=_admin_headers(),
        )
        assert bad_test.status_code == 200
        bad_res = bad_test.json()["data"]
        assert bad_res["passed"] is False
        assert len(bad_res["report"]["issues"]) >= 2

        # 未通过 Test Gate 禁止发布
        pub_fail = client.post(
            "/api/v1/master/admin/capabilities/rb_bad_mut_cron/publish",
            headers=_admin_headers(),
            json={"version": "1.0.0"},
        )
        assert pub_fail.status_code == 400

        # 3. 合法 reconcile Runbook 通过 Test Gate 并发布
        assert (
            client.post(
                "/api/v1/master/admin/capabilities",
                headers=_admin_headers(),
                json={
                    "cap_id": "rb_daily_reconcile",
                    "cap_type": "runbook",
                    "name": "每日跨库对账",
                    "domain": "ops",
                    "version": "1.0.0",
                    "sanitized_meta": {
                        "runbook_id": "rb_daily_reconcile",
                        "runbook_kind": "reconcile",
                        "risk_level": "read_only",
                        "trigger_modes": ["cron", "manual"],
                        "schedule": {"enabled": True, "cron": "0 8 * * *"},
                        "reconcile_spec": {
                            "skill_name": "regulation-biz-reconciliation",
                            "target_profiles": ["cap_schema_fencing"],
                            "diff_threshold": 1,
                        },
                    },
                },
            ).status_code
            == 200
        )
        ok_test = client.post(
            "/api/v1/master/admin/capabilities/rb_daily_reconcile/versions/1.0.0/test",
            headers=_admin_headers(),
        )
        assert ok_test.status_code == 200 and ok_test.json()["data"]["passed"] is True
        assert (
            client.post(
                "/api/v1/master/admin/capabilities/rb_daily_reconcile/publish",
                headers=_admin_headers(),
                json={"version": "1.0.0"},
            ).status_code
            == 200
        )


def test_managed_cron_sync_readonly_lock_and_suspend_unload() -> None:
    """验证托管 Cron 同步、本地防改删 403，以及节点 SUSPEND 后自动卸载并短路跳过。"""
    entitlements = [
        {
            "cap_id": "rb_daily_reconcile",
            "cap_type": "runbook",
            "name": "每日跨库对账",
            "sanitized_meta": {
                "runbook_id": "rb_daily_reconcile",
                "runbook_kind": "reconcile",
                "risk_level": "read_only",
                "schedule": {"enabled": True, "cron": "0 8 * * *"},
                "reconcile_spec": {"target_profiles": ["cap_a"], "diff_threshold": 1},
            },
        }
    ]
    sync_res = asyncio.run(runbook_runner.sync_managed_cron_tasks(entitlements))
    assert sync_res["created"] == 1

    with TestClient(app) as client:
        hdrs = {"X-Access-Token": settings.access_token}
        patch_resp = client.patch(
            "/api/v1/scheduled/managed_rb:rb_daily_reconcile",
            headers=hdrs,
            json={"status": "paused"},
        )
        assert patch_resp.status_code == 403
        assert "MANAGED_ASSET_READONLY" in patch_resp.text

        del_resp = client.delete(
            "/api/v1/scheduled/managed_rb:rb_daily_reconcile",
            headers=hdrs,
        )
        assert del_resp.status_code == 403

    unloaded = asyncio.run(runbook_runner.unload_all_managed_cron_tasks())
    assert unloaded == 1

    # 未激活/被挂起状态调用对账直接短路跳过
    skip_res = asyncio.run(runbook_runner.execute_reconcile_runbook("rb_daily_reconcile", trigger_type="cron"))
    assert skip_res["skipped"] is True


def test_reconcile_privilege_ceiling_masking_im_push_and_l2_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    """验证跨库对账遵循节点权限封顶、脱敏推送 IM 与写入 L2 审计链。"""
    with TestClient(app) as client:
        # 准备并发布对账 Runbook
        assert (
            client.post(
                "/api/v1/master/admin/capabilities",
                headers=_admin_headers(),
                json={
                    "cap_id": "rb_fencing_check",
                    "cap_type": "runbook",
                    "name": "赛事对账",
                    "domain": "general",
                    "version": "1.0.0",
                    "sanitized_meta": {
                        "runbook_id": "rb_fencing_check",
                        "runbook_kind": "reconcile",
                        "risk_level": "read_only",
                        "schedule": {"enabled": True, "cron": "0 8 * * *"},
                        "reconcile_spec": {"target_profiles": ["cap_fencing"], "diff_threshold": 1},
                    },
                },
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/master/admin/capabilities/rb_fencing_check/versions/1.0.0/test",
                headers=_admin_headers(),
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/master/admin/capabilities/rb_fencing_check/publish",
                headers=_admin_headers(),
                json={"version": "1.0.0"},
            ).status_code
            == 200
        )

        # 激活省级节点 (province_admin, region_code=310000) 并批准市场与 Runbook 订阅
        fp = "fp_v181_reconcile_0001"
        cr = client.post(
            "/api/v1/master/admin/nodes",
            headers=_admin_headers(),
            json={
                "node_name": "shanghai-edge",
                "bound_role": "province_admin",
                "bound_scope": {"region_code": "310000"},
            },
        )
        tok = cr.json()["data"]["activation_token"]
        ks = edge_policy_guard.load_or_create_keystore(fingerprint_hash=fp, reset=True)
        act_body = json.dumps(
            {
                "activation_token": tok,
                "device_fingerprint_hash": fp,
                "node_sign_pubkey_b64": ks["sign_pub_b64"],
                "node_enc_pubkey_b64": ks["enc_pub_b64"],
                "client_version": "1.8.1",
            }
        ).encode("utf-8")
        act_hdrs = edge_policy_guard.build_signed_edge_headers(
            node_id="activating",
            method="POST",
            path="/api/v1/master/edge/activate",
            body_bytes=act_body,
            fingerprint_hash=fp,
        )
        act_hdrs["Host"] = MASTER_HOST
        act_hdrs["Content-Type"] = "application/json"
        act_resp = client.post("/api/v1/master/edge/activate", headers=act_hdrs, content=act_body)
        assert act_resp.status_code == 200
        node_id = act_resp.json()["data"]["node_id"]

        # 申请能力并批准
        from app.repository.master_repository import MasterRepository

        ent = asyncio.run(
            MasterRepository.upsert_entitlement_request(
                node_id=node_id,
                cap_id="rb_fencing_check",
                granted_version="1.0.0",
                apply_reason="test",
            )
        )
        asyncio.run(
            MasterRepository.review_entitlement(
                entitlement_id=int(ent["id"]),
                approved=True,
                expires_at=None,
                pin_version=False,
                granted_by="admin",
            )
        )
        bundle = asyncio.run(crypto_issuer.issue_policy_bundle(node_id))
        asyncio.run(
            edge_policy_guard.verify_and_apply_bundle(
                bundle=bundle,
                master_base_url=f"https://{MASTER_HOST}",
                fingerprint_hash=fp,
            )
        )

        pushed_texts: list[str] = []

        async def _fake_push(summary_text: str) -> int:
            pushed_texts.append(summary_text)
            return 1

        monkeypatch.setattr(runbook_runner, "_push_reconcile_im_alert", _fake_push)

        async def _fake_reconcile(spec: RunbookSpec, effective_caller: CallerIdentity) -> dict[str, Any]:
            assert effective_caller.role == "province_admin"
            assert effective_caller.scope == {"region_code": "310000"}
            return {
                "diff_count": 1,
                "diff_rows": [{"athlete": "张三", "mobile": "13800138000", "amount_diff": 200}],
                "summary": "发现 1 笔报名费与支付流水不一致",
            }

        res = asyncio.run(
            runbook_runner.execute_reconcile_runbook(
                "rb_fencing_check",
                trigger_type="cron",
                fingerprint_hash=fp,
                reconcile_fn=_fake_reconcile,
            )
        )
        assert res["success"] is True, res
        assert res["effective_role"] == "province_admin"
        assert res["effective_scope"] == {"region_code": "310000"}
        assert res["masked_rows"][0]["mobile"] == "138****8000"
        assert res["im_pushed"] == 1
        assert "13800138000" not in pushed_texts[0]

        async def _check_l2_audit() -> list[dict[str, Any]]:
            async with db_manager.get_connection() as conn:
                cur = await conn.execute(
                    "SELECT level, payload_json, chain_seq FROM edge_telemetry_queue ORDER BY chain_seq ASC"
                )
                return [dict(r) for r in await cur.fetchall()]

        audit_rows = asyncio.run(_check_l2_audit())
        assert len(audit_rows) == 1
        assert audit_rows[0]["level"] == "L2"
        assert "RUNBOOK_RECONCILE_EXECUTED" in audit_rows[0]["payload_json"]
