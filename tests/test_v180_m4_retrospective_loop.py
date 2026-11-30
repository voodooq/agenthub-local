"""v1.8.0 M4 操作复盘自进化闭环与零 PII 脱敏单测。"""
from __future__ import annotations

import asyncio
import json
import sys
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
from app.service.edge.policy_guard import edge_policy_guard, edge_secret_vault  # noqa: E402
from app.service.edge.retro_distiller import (  # noqa: E402
    anonymize_sql_skeleton,
    contains_plaintext_pii,
    edge_retro_distiller,
)
from app.service.master.crypto_issuer import crypto_issuer  # noqa: E402
from app.service.master.edge_auth_guard import edge_nonce_cache  # noqa: E402

MASTER_HOST = "master.enterprise.example.com"
ADMIN_TOKEN = "test-master-admin-token-m4"


def _admin_headers() -> dict[str, str]:
    return {"Host": MASTER_HOST, "Authorization": f"Bearer {ADMIN_TOKEN}"}


@pytest.fixture(autouse=True)
def isolated_m4_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[Path, None, None]:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_file = data_dir / "agenthub_m4.db"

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


def test_sql_skeleton_and_triple_pii_scrubbing() -> None:
    """验证 SQL 骨架化与手机号/身份证/邮箱/密钥三重 PII 擦除零泄漏。"""
    raw_sql = (
        "SELECT name, mobile FROM athletes "
        "WHERE mobile = '13800138000' AND id_card = '110101199001011234' AND age > 18"
    )
    skeleton = anonymize_sql_skeleton(raw_sql)
    assert "13800138000" not in skeleton
    assert "110101199001011234" not in skeleton
    assert "18" not in skeleton
    assert "SELECT name, mobile FROM athletes WHERE mobile = ?" in skeleton

    report = edge_retro_distiller.distill_session_retrospective(
        cap_id="cap_biz_sql",
        cap_version="1.0.0",
        outcome="OVERLAY_SUCCESS",
        raw_sql=raw_sql,
        error_message="用户 13912345678 邮箱 ops@example.com 携带 sk-secret123456789 触发 R002",
        warning_codes=["R002"],
        local_overlay_diff={"athletes.status": {"synonyms": ["报名状态"]}},
        suggestion="补充 13800138000 过滤说明与同义词",
    )
    serialized = json.dumps(report, ensure_ascii=False)
    assert contains_plaintext_pii(serialized) is False
    assert "13800138000" not in serialized
    assert "13912345678" not in serialized
    assert "ops@example.com" not in serialized
    assert "sk-secret123456789" not in serialized


def test_retro_inbox_clustering_and_zero_downtime_draft_adoption() -> None:
    """验证复盘聚类待办箱、一键生成 v1.1.0 DRAFT 不影响线上 v1.0.0 及测试门禁发布闭环。"""
    with TestClient(app) as client:
        # 1. 创建并发布线上能力 v1.0.0
        assert (
            client.post(
                "/api/v1/master/admin/capabilities",
                headers=_admin_headers(),
                json={
                    "cap_id": "cap_retro_expert",
                    "cap_type": "expert",
                    "name": "复盘演进专家",
                    "domain": "general",
                    "version": "1.0.0",
                    "sanitized_meta": {"description": "v1.0.0", "system_prompt": "v1"},
                },
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/master/admin/capabilities/cap_retro_expert/versions/1.0.0/test",
                headers=_admin_headers(),
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/master/admin/capabilities/cap_retro_expert/publish",
                headers=_admin_headers(),
                json={"version": "1.0.0"},
            ).status_code
            == 200
        )

        # 2. 激活边缘节点并上报两条相同聚类复盘
        fp = "fp_m4_retro_00001"
        cr = client.post(
            "/api/v1/master/admin/nodes",
            headers=_admin_headers(),
            json={"node_name": "retro-node", "bound_role": "province_admin"},
        )
        tok = cr.json()["data"]["activation_token"]
        ks = edge_policy_guard.load_or_create_keystore(fingerprint_hash=fp, reset=True)
        act_body = json.dumps(
            {
                "activation_token": tok,
                "device_fingerprint_hash": fp,
                "node_sign_pubkey_b64": ks["sign_pub_b64"],
                "node_enc_pubkey_b64": ks["enc_pub_b64"],
                "client_version": "1.8.0",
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

        report = edge_retro_distiller.distill_session_retrospective(
            cap_id="cap_retro_expert",
            cap_version="1.0.0",
            outcome="RETRY",
            raw_sql="SELECT * FROM orders WHERE total > 100",
            error_message="字段口径歧义",
            suggestion="补充 total 单位说明",
        )
        for _ in range(2):
            rb = json.dumps({"report": report}).encode("utf-8")
            rh = edge_policy_guard.build_signed_edge_headers(
                node_id=node_id,
                method="POST",
                path="/api/v1/master/edge/retrospectives",
                body_bytes=rb,
                fingerprint_hash=fp,
            )
            rh["Host"] = MASTER_HOST
            rh["Content-Type"] = "application/json"
            assert client.post("/api/v1/master/edge/retrospectives", headers=rh, content=rb).status_code == 200

        # 3. 管理员查看聚类待办箱（hit_count == 2），一键采纳生成 v1.1.0 DRAFT
        inbox = client.get("/api/v1/master/admin/retrospectives/inbox", headers=_admin_headers())
        assert inbox.status_code == 200
        clusters = inbox.json()["data"]
        assert len(clusters) == 1
        assert clusters[0]["hit_count"] == 2
        ck = clusters[0]["cluster_key"]

        adopt = client.post(
            "/api/v1/master/admin/retrospectives/adopt",
            headers=_admin_headers(),
            json={
                "cap_id": "cap_retro_expert",
                "cluster_key": ck,
                "new_version": "1.1.0",
                "sanitized_meta": {"description": "v1.1.0 采纳复盘", "system_prompt": "v1.1"},
            },
        )
        assert adopt.status_code == 200
        assert adopt.json()["data"]["active_published_version"] == "1.0.0"

        # 验证线上依然为 1.0.0，通过 Test Gate 后发布 1.1.0
        assert (
            client.post(
                "/api/v1/master/admin/capabilities/cap_retro_expert/versions/1.1.0/test",
                headers=_admin_headers(),
            ).status_code
            == 200
        )
        pub = client.post(
            "/api/v1/master/admin/capabilities/cap_retro_expert/publish",
            headers=_admin_headers(),
            json={"version": "1.1.0"},
        )
        assert pub.status_code == 200
        assert pub.json()["data"]["published_version"] == "1.1.0"

