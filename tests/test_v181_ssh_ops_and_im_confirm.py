"""v1.8.1 Phase B: 远程 SSH 运维中心、防注入、IM 细粒度二次确认与私钥物理销毁单测。"""
from __future__ import annotations

import asyncio
import base64
import json
import sys
import time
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
from app.repository.master_repository import MasterRepository  # noqa: E402
from app.schema.access_control import CallerIdentity  # noqa: E402
from app.service.edge.policy_guard import edge_policy_guard, edge_secret_vault  # noqa: E402
from app.service.edge.runbook_runner import runbook_runner  # noqa: E402
from app.service.edge.ssh_ops_executor import format_known_hosts_line, ssh_ops_executor  # noqa: E402
from app.service.master.crypto_issuer import crypto_issuer  # noqa: E402
from app.service.master.edge_auth_guard import edge_nonce_cache  # noqa: E402

MASTER_HOST = "master.enterprise.example.com"
ADMIN_TOKEN = "test-master-admin-token-v181b"
VALID_HOST_PUBKEY = "ssh-ed25519 " + base64.b64encode(b"fake-ed25519-host-pubkey-bytes-01").decode("ascii")
FAKE_PRIV_PEM = "-----BEGIN OPENSSH PRIVATE KEY-----\nFAKEKEYDATA\n-----END OPENSSH PRIVATE KEY-----"


def _admin_headers() -> dict[str, str]:
    return {"Host": MASTER_HOST, "Authorization": f"Bearer {ADMIN_TOKEN}"}


@pytest.fixture(autouse=True)
def isolated_v181b_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[Path, None, None]:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_file = data_dir / "agenthub_v181b.db"

    monkeypatch.setattr(settings, "db_path", str(db_file))
    monkeypatch.setattr(db_manager, "db_path", str(db_file))
    monkeypatch.setattr(settings, "master_admin_token", ADMIN_TOKEN)
    monkeypatch.setattr(settings, "agenthub_role", "hybrid")

    crypto_issuer.reset_caches()
    edge_nonce_cache.clear()
    edge_secret_vault.wipe_all()
    runbook_runner.clear_pending_confirmations()
    ssh_ops_executor.set_spawn_hook_for_test(None)
    asyncio.run(db_manager.init_db())
    yield tmp_path
    ssh_ops_executor.set_spawn_hook_for_test(None)
    runbook_runner.clear_pending_confirmations()
    edge_secret_vault.wipe_all()
    edge_nonce_cache.clear()
    crypto_issuer.reset_caches()


def _setup_ssh_runbook_and_node(
    client: TestClient,
    *,
    cap_id: str,
    bound_role: str = "ops_admin",
    fp: str = "fp_v181b_node_0001",
    port: int = 2222,
) -> str:
    resp = client.post(
        "/api/v1/master/admin/capabilities",
        headers=_admin_headers(),
        json={
            "cap_id": cap_id,
            "cap_type": "runbook",
            "name": "重启受控容器",
            "domain": "ops",
            "version": "1.0.0",
            "conn_type": "ssh_ops",
            "readonly_conn_secret": {
                "host": "10.0.0.12",
                "port": port,
                "username": "ops_readonly",
                "private_key_pem": FAKE_PRIV_PEM,
                "host_public_key": VALID_HOST_PUBKEY,
            },
            "sanitized_meta": {
                "runbook_id": cap_id,
                "runbook_kind": "ssh_ops",
                "risk_level": "mutation",
                "trigger_modes": ["im", "manual"],
                "schedule": {"enabled": False, "cron": ""},
                "ssh_ops_spec": {
                    "vault_ref": f"vault_{cap_id}",
                    "command_template": "docker restart {{container_name}}",
                    "timeout_seconds": 30,
                    "max_output_bytes": 4096,
                    "params_schema": {
                        "container_name": {
                            "type": "string",
                            "pattern": "^(agenthub-backend|nginx|redis-cache)$",
                        }
                    },
                },
            },
        },
    )
    assert resp.status_code == 200, resp.text
    assert (
        client.post(
            f"/api/v1/master/admin/capabilities/{cap_id}/versions/1.0.0/test",
            headers=_admin_headers(),
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/master/admin/capabilities/{cap_id}/publish",
            headers=_admin_headers(),
            json={"version": "1.0.0"},
        ).status_code
        == 200
    )

    cr = client.post(
        "/api/v1/master/admin/nodes",
        headers=_admin_headers(),
        json={"node_name": "ops-edge", "bound_role": bound_role},
    )
    assert cr.status_code == 200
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
    act = client.post("/api/v1/master/edge/activate", headers=act_hdrs, content=act_body)
    assert act.status_code == 200
    node_id = str(act.json()["data"]["node_id"])

    ent = asyncio.run(
        MasterRepository.upsert_entitlement_request(
            node_id=node_id,
            cap_id=cap_id,
            granted_version="1.0.0",
            apply_reason="ssh ops",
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
    return node_id


def test_ssh_ops_vault_validation_rejects_plaintext_password_and_bad_pubkey() -> None:
    """验证 ssh_ops 保险箱拒绝明文密码与非法 host_public_key，并正确生成非 22 端口 known_hosts。"""
    assert format_known_hosts_line("10.0.0.12", 22, VALID_HOST_PUBKEY).startswith("10.0.0.12 ssh-ed25519 ")
    assert format_known_hosts_line("10.0.0.12", 2222, VALID_HOST_PUBKEY).startswith("[10.0.0.12]:2222 ssh-ed25519 ")

    with TestClient(app) as client:
        # 1. 明文密码必须被拒绝
        bad_pwd = client.post(
            "/api/v1/master/admin/capabilities",
            headers=_admin_headers(),
            json={
                "cap_id": "rb_bad_pwd",
                "cap_type": "runbook",
                "name": "非法明文密码",
                "conn_type": "ssh_ops",
                "readonly_conn_secret": {
                    "host": "10.0.0.12",
                    "username": "root",
                    "password": "root_plaintext_password",
                    "private_key_pem": FAKE_PRIV_PEM,
                    "host_public_key": VALID_HOST_PUBKEY,
                },
                "sanitized_meta": {"runbook_id": "rb_bad_pwd", "runbook_kind": "ssh_ops"},
            },
        )
        assert bad_pwd.status_code == 400
        assert "SSH_OPS_PLAINTEXT_PASSWORD_FORBIDDEN" in bad_pwd.text

        # 2. SHA256 指纹格式而非 <algo> <base64> 公钥必须被拒绝
        bad_pub = client.post(
            "/api/v1/master/admin/capabilities",
            headers=_admin_headers(),
            json={
                "cap_id": "rb_bad_pub",
                "cap_type": "runbook",
                "name": "非法公钥格式",
                "conn_type": "ssh_ops",
                "readonly_conn_secret": {
                    "host": "10.0.0.12",
                    "username": "ops",
                    "private_key_pem": FAKE_PRIV_PEM,
                    "host_public_key": "SHA256:not-openssh-pubkey-line",
                },
                "sanitized_meta": {"runbook_id": "rb_bad_pub", "runbook_kind": "ssh_ops"},
            },
        )
        assert bad_pub.status_code == 400
        assert "SSH_OPS_HOST_PUBLIC_KEY_INVALID" in bad_pub.text


def test_ssh_command_injection_blocked_and_l3_audit() -> None:
    """验证命令注入参数被正则与元字符双拦截并上报 L3 高危审计。"""
    fp = "fp_v181b_inject_0001"
    with TestClient(app) as client:
        _setup_ssh_runbook_and_node(client, cap_id="rb_ssh_inj", fp=fp)
        ops_caller = CallerIdentity(channel="im_bot", role="ops_admin", caller_id="ops_u1")

        inj_res = asyncio.run(
            runbook_runner.execute_ssh_ops_runbook(
                "rb_ssh_inj",
                caller=ops_caller,
                params={"container_name": "nginx; rm -rf /"},
                fingerprint_hash=fp,
            )
        )
        assert inj_res["success"] is False
        assert inj_res["blocked"] is True
        assert "METACHAR_BLOCKED" in inj_res["reason"]

        async def _check_l3() -> list[dict[str, Any]]:
            async with db_manager.get_connection() as conn:
                cur = await conn.execute(
                    "SELECT level, payload_json FROM edge_telemetry_queue ORDER BY chain_seq DESC LIMIT 1"
                )
                return [dict(r) for r in await cur.fetchall()]

        rows = asyncio.run(_check_l3())
        assert len(rows) == 1
        assert rows[0]["level"] == "L3"
        assert "SSH_COMMAND_INJECTION_BLOCKED" in rows[0]["payload_json"]


def test_im_low_role_and_owner_mode_ceiling_blocked() -> None:
    """验证低权限 IM 角色与受主控低权封顶的本地高权账号均无法触发 SSH 运维。"""
    fp = "fp_v181b_role_0001"
    with TestClient(app) as client:
        # 节点本身被主控签发为 club_admin（低权限节点），即使本地模拟 hq_admin 也必须被封顶拦截
        _setup_ssh_runbook_and_node(client, cap_id="rb_ssh_role", bound_role="club_admin", fp=fp)
        local_root = CallerIdentity(channel="im_bot", role="hq_admin", caller_id="wx_owner")

        denied = asyncio.run(
            runbook_runner.execute_ssh_ops_runbook(
                "rb_ssh_role",
                caller=local_root,
                params={"container_name": "nginx"},
                fingerprint_hash=fp,
            )
        )
        assert denied["success"] is False
        assert denied["blocked"] is True
        assert denied["reason"] == "SSH_OPS_ROLE_FORBIDDEN"


def test_mutation_60s_confirmation_expiry_and_execution_cleanup() -> None:
    """验证变更类 60s 确认码过期失效、确认后成功执行（含非 22 端口 known_hosts）且临时私钥物理销毁。"""
    fp = "fp_v181b_conf_0001"
    captured_paths: list[Path] = []
    captured_kh_lines: list[str] = []

    async def _fake_spawn(cmd: list[str], key_path: Path, kh_path: Path) -> tuple[int, str, str]:
        captured_paths.append(key_path)
        captured_paths.append(kh_path)
        assert key_path.is_file()
        assert kh_path.is_file()
        assert "-p" in cmd and "2222" in cmd
        captured_kh_lines.append(kh_path.read_text(encoding="utf-8"))
        return 0, "restarted nginx ok (13800138000)", ""

    ssh_ops_executor.set_spawn_hook_for_test(_fake_spawn)

    with TestClient(app) as client:
        _setup_ssh_runbook_and_node(client, cap_id="rb_ssh_mut", bound_role="ops_admin", fp=fp, port=2222)
        ops_caller = CallerIdentity(channel="im_bot", role="ops_admin", caller_id="ops_user")
        base_ts = time.time()

        # 1. 发起变更类指令 -> 生成确认码，未确认前不执行
        pending1 = asyncio.run(
            runbook_runner.execute_ssh_ops_runbook(
                "rb_ssh_mut",
                caller=ops_caller,
                params={"container_name": "nginx"},
                link_id="lk_1",
                chat_id="ch_1",
                fingerprint_hash=fp,
                confirm_ttl_seconds=60.0,
                now_override=base_ts,
            )
        )
        assert pending1["status"] == "PENDING_CONFIRMATION"
        assert len(captured_paths) == 0
        code1 = pending1["confirm_code"]

        # 2. 超过 60 秒回复确认码 -> 失效拒绝
        exp_res = asyncio.run(
            runbook_runner.resolve_ssh_confirmation_reply(
                sender_id="ops_user",
                link_id="lk_1",
                text=f"确认 {code1}",
                now_override=base_ts + 61.0,
            )
        )
        assert exp_res["handled"] is True and exp_res["expired"] is True
        assert len(captured_paths) == 0

        # 3. 重新发起并在 60 秒内确认 -> 执行成功 + 输出脱敏 + 临时私钥物理销毁
        pending2 = asyncio.run(
            runbook_runner.execute_ssh_ops_runbook(
                "rb_ssh_mut",
                caller=ops_caller,
                params={"container_name": "nginx"},
                link_id="lk_1",
                chat_id="ch_1",
                fingerprint_hash=fp,
                confirm_ttl_seconds=60.0,
                now_override=base_ts + 100.0,
            )
        )
        code2 = pending2["confirm_code"]
        ok_res = asyncio.run(
            runbook_runner.resolve_ssh_confirmation_reply(
                sender_id="ops_user",
                link_id="lk_1",
                text=f"确认 {code2}",
                now_override=base_ts + 110.0,
            )
        )
        assert ok_res["handled"] is True and ok_res["executed"] is True
        assert "13800138000" not in ok_res["reply_text"]
        assert "<MOBILE>" in ok_res["reply_text"]
        assert captured_kh_lines[0].startswith("[10.0.0.12]:2222 ssh-ed25519 ")
        # 验证临时私钥与 known_hosts 文件已彻底物理删除
        assert all(not p.exists() for p in captured_paths)

