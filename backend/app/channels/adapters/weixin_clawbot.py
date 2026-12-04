"""
个人微信 ClawBot（官方 iLink 扫码长连接 Sidecar）适配器（Phase 3）。
架构：
- 本地按需运行轻量 Node 桥接进程 `sidecars/weixin-clawbot-bridge/`（默认监听 http://127.0.0.1:18791）；
- 收到个人微信消息后，Sidecar 转发至 AgentHub 统一入站接口 `/api/v1/dialogue-wiki/ingress/weixin_clawbot/{token}`；
- 本适配器负责解析入站消息、调用 Sidecar `/send` 异步回推，并通过 `/status` 向前端暴露扫码二维码与在线心跳。
"""
from __future__ import annotations

import secrets
from typing import Any

import httpx

from ...core.logging_config import logger
from ..base import BaseChannelAdapter, InboundMessage, OutboundMessage

DEFAULT_CLAWBOT_BRIDGE_URL = "http://127.0.0.1:18791"


class WeixinClawbotAdapter(BaseChannelAdapter):
    """个人微信 ClawBot 扫码长连接适配器。"""

    channel_type = "weixin_clawbot"
    display_name = "个人微信 (ClawBot)"
    default_mode = "async_push"
    max_chunk_chars = 1400

    async def parse_inbound(
        self,
        *,
        endpoint_token: str,
        payload: dict[str, Any],
        headers: dict[str, str] | None = None,
        link_config: dict[str, Any] | None = None,
    ) -> InboundMessage:
        text = str(payload.get("text") or payload.get("message") or payload.get("content") or "").strip()
        attachments = payload.get("attachments") or []
        if not text and not attachments:
            raise ValueError("微信入站消息文本与媒体附件不能同时为空")
        if not text and attachments:
            kinds = {str(a.get("kind") or "") for a in attachments if isinstance(a, dict)}
            if "voice" in kinds:
                text = "[收到语音消息]"
            elif "image" in kinds:
                text = "[收到图片消息]"
            else:
                text = "[收到媒体附件]"

        sender_id = str(payload.get("sender_id") or payload.get("from_wxid") or "wx_peer").strip()
        sender_name = str(
            payload.get("sender_name") or (link_config or {}).get("target_user_label") or sender_id
        ).strip()
        chat_id = str(payload.get("chat_id") or payload.get("session_key") or sender_id).strip()
        external_msg_id = str(
            payload.get("external_msg_id") or payload.get("msg_id") or f"wx_{secrets.token_hex(8)}"
        ).strip()

        return InboundMessage(
            channel_type=self.channel_type,
            endpoint_token=endpoint_token,
            external_msg_id=external_msg_id,
            sender_id=sender_id,
            sender_name=sender_name,
            chat_id=chat_id,
            text=text,
            reply_context={
                "to_wxid": sender_id,
                "chat_id": chat_id,
                "session_key": payload.get("session_key") or chat_id,
            },
            raw_payload=payload,
        )

    async def send_reply(
        self,
        *,
        inbound: InboundMessage,
        outbound: OutboundMessage,
        link_config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        cfg = (link_config or {}).get("channel_config") or {}
        bridge_url = str(cfg.get("bridge_url") or DEFAULT_CLAWBOT_BRIDGE_URL).rstrip("/")
        bridge_secret = str(cfg.get("bridge_secret") or "").strip()
        req_headers = {"X-Bridge-Secret": bridge_secret} if bridge_secret else {}

        files_payload = [
            {"file_path": str(att["file_path"]), "file_name": str(att.get("file_name") or "")}
            for att in (outbound.attachments or [])
            if isinstance(att, dict) and att.get("file_path") and att.get("kind") not in ("voice", "image", "video")
        ]
        images_payload = [
            {"file_path": str(att["file_path"])}
            for att in (outbound.attachments or [])
            if isinstance(att, dict) and att.get("file_path") and att.get("kind") == "image"
        ]
        videos_payload = [
            {
                "file_path": str(att["file_path"]),
                "play_length": int(att.get("play_length") or 0),
            }
            for att in (outbound.attachments or [])
            if isinstance(att, dict) and att.get("file_path") and att.get("kind") == "video"
        ]
        voices_payload = [
            {
                "file_path": str(att["file_path"]),
                "playtime_ms": int(att.get("playtime_ms") or 2000),
                "sample_rate": int(att.get("sample_rate") or 24000),
                "bits_per_sample": int(att.get("bits_per_sample") or 16),
                "text": str(att.get("text") or ""),
            }
            for att in (outbound.attachments or [])
            if isinstance(att, dict) and att.get("file_path") and att.get("kind") == "voice"
        ]

        try:
            async with httpx.AsyncClient(timeout=120.0) as client:
                resp = await client.post(
                    f"{bridge_url}/send",
                    headers=req_headers,
                    json={
                        "endpoint_token": inbound.endpoint_token,
                        "to_wxid": inbound.reply_context.get("to_wxid") or inbound.sender_id,
                        "chat_id": inbound.reply_context.get("chat_id") or inbound.chat_id,
                        "chunks": outbound.chunks or [outbound.formatted_text],
                        "files": files_payload,
                        "images": images_payload,
                        "videos": videos_payload,
                        "voices": voices_payload,
                    },
                )
                resp_data = {}
                try:
                    resp_data = resp.json()
                except Exception:
                    resp_data = {}
                if voices_payload:
                    v_res_list = resp_data.get("voice_results") or []
                    if resp_data.get("delivered_voices", 0) > 0:
                        logger.info(f"[WeixinClawbot] 原生语音气泡投递成功: {v_res_list}")
                    else:
                        logger.warning(f"[WeixinClawbot] 原生语音气泡投递失败: status={resp.status_code}, detail={v_res_list or resp_data}")
                if files_payload:
                    f_res_list = resp_data.get("file_results") or []
                    delivered_f = int(resp_data.get("delivered_files", 0) or 0)
                    if delivered_f < len(files_payload):
                        logger.warning(f"[WeixinClawbot] 文件投递失败: status={resp.status_code}, detail={f_res_list or resp_data}")
                        failed_lines: list[str] = []
                        for idx, f_item in enumerate(files_payload):
                            f_res = f_res_list[idx] if idx < len(f_res_list) and isinstance(f_res_list[idx], dict) else {}
                            if not f_res.get("ok"):
                                fname = str(f_item.get("file_name") or f_item.get("file_path") or f"file_{idx + 1}")
                                ferr = str(f_res.get("error") or f_res.get("body") or f"HTTP {resp.status_code}")[:120]
                                failed_lines.append(f"- {fname}：{ferr}")
                        if failed_lines:
                            notice = "⚠️ 部分附件投递至微信失败（已自动重试 3 次）：\n" + "\n".join(failed_lines)
                            try:
                                await client.post(
                                    f"{bridge_url}/send",
                                    headers=req_headers,
                                    json={
                                        "endpoint_token": inbound.endpoint_token,
                                        "to_wxid": inbound.reply_context.get("to_wxid") or inbound.sender_id,
                                        "chat_id": inbound.reply_context.get("chat_id") or inbound.chat_id,
                                        "chunks": [notice],
                                    },
                                )
                            except Exception:
                                pass
                if images_payload:
                    i_res_list = resp_data.get("image_results") or []
                    if resp_data.get("delivered_images", 0) == 0:
                        logger.warning(f"[WeixinClawbot] 图片投递失败: status={resp.status_code}, detail={i_res_list or resp_data}")
                if videos_payload:
                    vd_res_list = resp_data.get("video_results") or []
                    if resp_data.get("delivered_videos", 0) == 0:
                        logger.warning(f"[WeixinClawbot] 视频投递失败: status={resp.status_code}, detail={vd_res_list or resp_data}")
                return {
                    "pushed": resp.status_code < 400,
                    "status_code": resp.status_code,
                    "delivered_voices": resp_data.get("delivered_voices", 0),
                    "voice_results": resp_data.get("voice_results", []),
                    "delivered_files": resp_data.get("delivered_files", 0),
                    "delivered_images": resp_data.get("delivered_images", 0),
                    "delivered_videos": resp_data.get("delivered_videos", 0),
                }
        except Exception as err:
            logger.debug(f"[WeixinClawbot] 本地 Sidecar 未运行或回推失败 ({bridge_url}): {err}")
            return {"pushed": False, "error": f"本地 ClawBot Sidecar 不可达 ({bridge_url})"}

    async def send_typing(
        self,
        *,
        inbound: InboundMessage,
        is_typing: bool = True,
        link_config: dict[str, Any] | None = None,
    ) -> None:
        cfg = (link_config or {}).get("channel_config") or {}
        bridge_url = str(cfg.get("bridge_url") or DEFAULT_CLAWBOT_BRIDGE_URL).rstrip("/")
        bridge_secret = str(cfg.get("bridge_secret") or "").strip()
        req_headers = {"X-Bridge-Secret": bridge_secret} if bridge_secret else {}
        try:
            async with httpx.AsyncClient(timeout=4.0) as client:
                await client.post(
                    f"{bridge_url}/typing",
                    headers=req_headers,
                    json={
                        "to_wxid": inbound.reply_context.get("to_wxid") or inbound.sender_id,
                        "status": 1 if is_typing else 2,
                    },
                )
        except Exception:
            pass

    async def get_connection_status(
        self, link_config: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        cfg = (link_config or {}).get("channel_config") or {}
        bridge_url = str(cfg.get("bridge_url") or DEFAULT_CLAWBOT_BRIDGE_URL).rstrip("/")
        try:
            async with httpx.AsyncClient(timeout=4.0) as client:
                resp = await client.get(f"{bridge_url}/status")
                if resp.status_code == 200:
                    data = resp.json()
                    return {
                        "channel_type": self.channel_type,
                        "bridge_url": bridge_url,
                        "bridge_online": True,
                        "connected": bool(data.get("logged_in")),
                        "qr_status": data.get("qr_status") or "idle",
                        "qr_url": data.get("qr_url") or "",
                        "qr_ascii": data.get("qr_ascii") or "",
                        "account_label": data.get("account_label") or "",
                    }
        except Exception:
            pass
        return {
            "channel_type": self.channel_type,
            "bridge_url": bridge_url,
            "bridge_online": False,
            "connected": False,
            "hint": "请先启动本地 sidecars/weixin-clawbot-bridge（node index.mjs）以获取微信 ClawBot 扫码二维码。",
        }

