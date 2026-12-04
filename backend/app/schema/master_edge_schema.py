"""
v1.8.0 主控端（Master Hub）与边缘客户端（Edge Client）请求/响应 Pydantic v2 模型。
安全原则：所有响应模型均严格剥离明文密钥与私钥字段。
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class CreateNodeTokenRequest(BaseModel):
    """主控管理员创建边缘节点与一次性激活码请求。"""

    node_name: str = Field(..., min_length=1, max_length=120, description="节点显示名称")
    org_name: str = Field(default="", max_length=120, description="所属单位或分支机构")
    bound_role: Literal["hq_admin", "ops_admin", "province_admin", "club_admin", "end_user", "guest"] = Field(
        default="guest", description="预设数据/运维权限角色"
    )
    bound_scope: dict[str, str] | str = Field(
        default="", description="预设行级数据作用域（如 region_code=310000）"
    )
    lease_ttl_hours: int = Field(
        default=72, ge=24, le=720, description="节点离线租约时长（小时，校验范围 24-720）"
    )


class UpdateMasterNodeConfigRequest(BaseModel):
    """主控管理员在线修改节点配置请求（未显式传入字段保持不变）。"""

    node_name: str | None = Field(default=None, min_length=1, max_length=120)
    org_name: str | None = Field(default=None, max_length=120)
    bound_role: Literal["hq_admin", "ops_admin", "province_admin", "club_admin", "end_user", "guest"] | None = None
    bound_scope: dict[str, str] | str | None = None
    catalog_scope: list[str] | None = None
    market_access_expires_days: int | None = Field(default=None, ge=1, le=3650)
    lease_ttl_hours: int | None = Field(default=None, ge=24, le=720)
    can_publish_market: bool | None = None
    auto_publish_market: bool | None = None


class ReissueNodeTokenRequest(BaseModel):
    """主控管理员为现有节点重新生成一次性绑定码请求（默认 24 小时有效期）。"""

    ttl_hours: int = Field(default=24, ge=1, le=168, description="绑定码有效期（小时）")
    reason: str = Field(default="", max_length=300)


class KillSwitchRequest(BaseModel):
    """主控管理员触发远程节点熔断/吊销/恢复请求。"""

    action: Literal["SUSPEND", "REVOKE", "RESTORE"]
    reason: str = Field(default="", max_length=300)


class ReviewMarketRequest(BaseModel):
    """主控管理员终审节点能力市场准入请求。"""

    approved: bool
    catalog_scope: list[str] = Field(default_factory=lambda: ["general"])
    expires_days: int = Field(default=90, ge=1, le=3650)
    review_note: str = Field(default="", max_length=500)


class CreateCapabilityRequest(BaseModel):
    """主控端创建能力元信息及首个版本草稿请求。"""

    cap_id: str | None = Field(default=None, max_length=64)
    cap_type: Literal["wiki", "kb", "schema", "expert", "skill", "mcp", "runbook"]
    name: str = Field(..., min_length=1, max_length=120)
    domain: str = Field(default="general", min_length=1, max_length=64)
    description: str = Field(default="", max_length=32000)
    version: str = Field(default="1.0.0", min_length=1, max_length=32)
    oss_object_key: str = Field(default="", max_length=512)
    artifact_sha256: str = Field(default="", max_length=128)
    artifact_size_bytes: int = Field(default=0, ge=0)
    sanitized_meta: dict[str, Any] = Field(default_factory=dict)
    access_policies: dict[str, Any] = Field(default_factory=dict)
    readonly_conn_secret: dict[str, Any] | None = Field(default=None)
    conn_type: str = Field(default="ontology_api", max_length=32)
    change_log: str = Field(default="", max_length=4000)
    catalog_visibility: Literal["PUBLIC", "BUNDLED_ONLY"] = "PUBLIC"
    bundle_summary: dict[str, Any] = Field(default_factory=dict)


class CreateCapabilityVersionRequest(BaseModel):
    """为已有能力创建新版本草稿请求（不影响线上已发布版本）。"""

    version: str = Field(..., min_length=1, max_length=32)
    oss_object_key: str = Field(default="", max_length=512)
    artifact_sha256: str = Field(default="", max_length=128)
    artifact_size_bytes: int = Field(default=0, ge=0)
    sanitized_meta: dict[str, Any] = Field(default_factory=dict)
    access_policies: dict[str, Any] = Field(default_factory=dict)
    source_retro_ids: list[str] = Field(default_factory=list)
    change_log: str = Field(default="", max_length=4000)
    reuse_vault_secret: bool = Field(
        default=False,
        description="修订 Runbook 新版时是否在服务端沿用既有保险箱加密凭据（仅 host/port 未变化时允许）",
    )
    expected_host: str = Field(default="", max_length=255)
    expected_port: int | None = Field(default=None, ge=1, le=65535)
    readonly_conn_secret: dict[str, Any] | None = Field(default=None)
    conn_type: str = Field(default="ontology_api", max_length=32)


class ProbeSshHostKeyRequest(BaseModel):
    """管理员只读探测远程 SSH 服务器 Host 公钥请求。"""

    host: str = Field(..., min_length=1, max_length=253)
    port: int = Field(default=22, ge=1, le=65535)


class MasterRunbookTestExecuteRequest(BaseModel):
    """主控管理员试跑托管 SSH Runbook 请求。"""

    version: str = Field(default="", max_length=32)
    params: dict[str, Any] = Field(default_factory=dict)


class ConfirmLocalRunbookRequest(BaseModel):
    """边缘端 Web UI 提交变更类 Runbook 6 位一次性确认码请求。"""

    code: str = Field(..., pattern=r"^\d{6}$", description="6 位一次性数字确认码")


class PublishCapabilityVersionRequest(BaseModel):
    """原子发布指定版本或回滚至历史已通过测试的稳定版本。"""

    version: str = Field(..., min_length=1, max_length=32)


class ReviewEntitlementRequest(BaseModel):
    """审批节点能力调用申请请求。"""

    approved: bool
    expires_days: int = Field(default=365, ge=1, le=3650)
    pin_version: bool = Field(default=False, description="是否锁定当前版本号不随后续发布自动升级")
    grant_dependencies: bool = Field(default=True, description="批准时是否同步连带授权底层依赖能力")


class UpdateNodePublisherRoleRequest(BaseModel):
    """主控管理员配置节点开发上架权与直通上架白名单。"""

    can_publish_market: bool
    auto_publish_market: bool = False


class EdgePublisherPushRequest(BaseModel):
    """开发端推送新能力或升级已有能力版本请求。"""

    cap_id: str | None = Field(default=None, max_length=64)
    cap_type: Literal["wiki", "kb", "schema", "expert", "skill", "mcp", "runbook"]
    name: str = Field(..., min_length=1, max_length=120)
    domain: str = Field(default="general", min_length=1, max_length=64)
    description: str = Field(default="", max_length=32000)
    version: str = Field(default="1.0.0", min_length=1, max_length=32)
    oss_object_key: str = Field(default="", max_length=512)
    artifact_sha256: str = Field(default="", max_length=128)
    artifact_size_bytes: int = Field(default=0, ge=0)
    sanitized_meta: dict[str, Any] = Field(default_factory=dict)
    access_policies: dict[str, Any] = Field(default_factory=dict)
    readonly_conn_secret: dict[str, Any] | None = Field(default=None)
    conn_type: str = Field(default="ontology_api", max_length=32)
    change_log: str = Field(default="", max_length=4000)
    catalog_visibility: Literal["PUBLIC", "BUNDLED_ONLY"] = "PUBLIC"
    bundle_summary: dict[str, Any] = Field(default_factory=dict)
    source_feedback_ids: list[str] = Field(default_factory=list)
    overwrite_draft: bool = True
    run_test_gate: bool = True
    publish_immediately: bool = False


class EdgeCapabilityFeedbackRequest(BaseModel):
    """边缘端提交能力人工评分或智能体使用反馈请求。"""

    cap_id: str = Field(..., min_length=1, max_length=64)
    cap_version: str = Field(default="", max_length=32)
    source_type: Literal["user_rating", "agent_auto_retro", "agent_runtime_error"] = "user_rating"
    rating: int = Field(default=0, ge=-1, le=1)
    category: str = Field(default="general", max_length=64)
    comment: str = Field(default="", max_length=1000)
    context_digest: str = Field(default="", max_length=1000)


class LocalPublishDependencyItem(BaseModel):
    """本地向导预选的关联依赖能力项。"""

    cap_type: Literal["wiki", "kb", "schema", "expert", "skill", "mcp", "runbook"]
    local_id: str = Field(..., min_length=1, max_length=120)
    cap_id: str | None = Field(default=None, max_length=64)
    version: str = Field(default="1.0.0", min_length=1, max_length=32)
    domain: str = Field(default="general", min_length=1, max_length=64)


class LocalPublishPreviewRequest(BaseModel):
    """开发端本地打包预览与静态 Secret/PII 扫描请求。"""

    cap_type: Literal["wiki", "kb", "schema", "expert", "skill", "mcp"]
    local_id: str = Field(..., min_length=1, max_length=120)
    version: str = Field(default="1.0.0", min_length=1, max_length=32)
    auto_sanitize: bool = False
    include_secret: bool = False
    dependencies: list[LocalPublishDependencyItem] = Field(default_factory=list)


class LocalPublishPushRequest(BaseModel):
    """开发端一键打包并推送至远程主控能力市场请求。"""

    cap_id: str | None = Field(default=None, max_length=64)
    cap_type: Literal["wiki", "kb", "schema", "expert", "skill", "mcp", "runbook"]
    local_id: str = Field(default="", max_length=120)
    name: str = Field(..., min_length=1, max_length=120)
    domain: str = Field(default="general", min_length=1, max_length=64)
    description: str = Field(default="", max_length=32000)
    version: str = Field(default="1.0.0", min_length=1, max_length=32)
    change_log: str = Field(default="", max_length=4000)
    auto_sanitize: bool = False
    confirm_warn_lint: bool = False
    include_secret: bool = False
    run_test_gate: bool = True
    publish_immediately: bool = False
    source_feedback_ids: list[str] = Field(default_factory=list)
    dependencies: list[LocalPublishDependencyItem] = Field(default_factory=list)
    catalog_visibility: Literal["PUBLIC", "BUNDLED_ONLY"] = "PUBLIC"
    sanitized_meta_override: dict[str, Any] | None = None
    readonly_conn_secret_override: dict[str, Any] | None = None


class EdgeActivateRequest(BaseModel):
    """客户端向主控提交激活码与设备双公钥请求。"""

    activation_token: str = Field(..., min_length=6, max_length=128)
    device_fingerprint_hash: str = Field(..., min_length=16, max_length=128)
    node_sign_pubkey_b64: str = Field(..., min_length=16, max_length=256)
    node_enc_pubkey_b64: str = Field(..., min_length=16, max_length=256)
    client_version: str = Field(..., min_length=1, max_length=32)


class EdgeHeartbeatRequest(BaseModel):
    """客户端 60 秒轻量心跳请求（仅包含脱敏活跃态摘要，不传对话标题或正文）。"""

    device_fingerprint_hash: str = Field(..., min_length=16, max_length=128)
    client_version: str = Field(..., min_length=1, max_length=32)
    policy_version: int = Field(default=0, ge=0)
    active_sessions_count: int = Field(default=0, ge=0, le=9999)
    current_activity_type: str = Field(default="idle", max_length=32)
    renew_lease: bool = Field(default=False, description="临近租约到期/过期后主动向主控请求续签 PolicyBundle")


class EdgeMarketAccessApplyRequest(BaseModel):
    """客户端申请开启能力市场请求。"""

    device_fingerprint_hash: str = Field(..., min_length=16, max_length=128)
    client_version: str = Field(..., min_length=1, max_length=32)
    reason: str = Field(default="", max_length=500)


class EdgeCapabilityApplyRequest(BaseModel):
    """客户端申请订阅指定能力请求。"""

    cap_id: str = Field(..., min_length=1, max_length=64)
    reason: str = Field(default="", max_length=500)


class LocalConnectMasterRequest(BaseModel):
    """客户端本地 UI 发起连接主控端激活请求。"""

    master_base_url: str = Field(..., min_length=4, max_length=256)
    activation_token: str = Field(..., min_length=6, max_length=128)
    reset_keystore: bool = Field(default=False, description="硬件指纹漂移时允许重建本地密钥箱")
    gateway_username: str = Field(default="", max_length=128, description="可选反代网关 Basic Auth 用户名")
    gateway_password: str = Field(default="", max_length=256, description="可选反代网关 Basic Auth 密码")


class LocalMarketApplyRequest(BaseModel):
    """客户端本地 UI 发起能力市场准入申请。"""

    reason: str = Field(default="", max_length=500)


class LocalCapSubscribeRequest(BaseModel):
    """客户端本地 UI 发起单项能力申请。"""

    cap_id: str = Field(..., min_length=1, max_length=64)
    reason: str = Field(default="", max_length=500)


class RunbookScheduleSpec(BaseModel):
    """Runbook 定时调度配置。"""

    enabled: bool = False
    cron: str = Field(default="", max_length=64)
    timezone: str = Field(default="Asia/Shanghai", max_length=64)


class RunbookReconcileSpec(BaseModel):
    """跨库定时对账剧本规格。"""

    skill_name: str = Field(default="regulation-biz-reconciliation", min_length=1, max_length=120)
    target_profiles: list[str] = Field(default_factory=list)
    diff_threshold: int = Field(default=1, ge=1, le=10000)
    notify_channels: list[str] = Field(default_factory=lambda: ["im_default"])


class RunbookSshParamSpec(BaseModel):
    """SSH 运维命令参数正则白名单定义。"""

    type: Literal["string"] = "string"
    pattern: str = Field(..., min_length=1, max_length=256)
    description: str = Field(default="", max_length=300)


class RunbookSshOpsSpec(BaseModel):
    """远程 SSH 运维剧本规格。"""

    vault_ref: str = Field(..., min_length=1, max_length=128)
    command_template: str = Field(..., min_length=1, max_length=500)
    timeout_seconds: int = Field(default=30, ge=3, le=300)
    max_output_bytes: int = Field(default=8192, ge=256, le=65536)
    params_schema: dict[str, RunbookSshParamSpec] = Field(default_factory=dict)


class RunbookSpec(BaseModel):
    """v1.8.1 统一签名 Runbook JSON Schema 契约。"""

    runbook_id: str = Field(..., min_length=1, max_length=80)
    runbook_kind: Literal["reconcile", "ssh_ops"]
    risk_level: Literal["read_only", "mutation"] = "read_only"
    trigger_modes: list[Literal["cron", "manual", "im"]] = Field(default_factory=lambda: ["manual"])
    schedule: RunbookScheduleSpec = Field(default_factory=RunbookScheduleSpec)
    reconcile_spec: RunbookReconcileSpec | None = None
    ssh_ops_spec: RunbookSshOpsSpec | None = None


class LocalDistillDescriptionRequest(BaseModel):
    """本地能力介绍自然语言提炼请求。"""

    cap_type: str = Field(..., min_length=1, max_length=32)
    local_id: str = Field(default="", max_length=128)
    name: str = Field(default="", max_length=120)
    domain: str = Field(default="general", max_length=64)
    raw_description: str = Field(default="", max_length=32000)
    sanitized_meta: dict[str, Any] = Field(default_factory=dict)


class EdgeArtifactUploadCompleteRequest(BaseModel):
    """分片上传完成合并与整包 SHA-256 校验请求。"""

    upload_id: str = Field(..., min_length=6, max_length=64)
    cap_id: str = Field(..., min_length=1, max_length=64)
    version: str = Field(..., min_length=1, max_length=32)
    filename: str = Field(default="bundle.zip", min_length=1, max_length=180)
    total_parts: int = Field(..., ge=1, le=5000)
    expected_sha256: str = Field(default="", max_length=128)



