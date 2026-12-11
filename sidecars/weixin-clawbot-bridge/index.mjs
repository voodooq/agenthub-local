/**
 * AgentHub 个人微信 ClawBot 原生官方协议桥接进程（直连腾讯 ilinkai.weixin.qq.com）
 *
 * 完整闭环：
 * 1. POST /qr/start  -> 调用腾讯官方 GET /ilink/bot/get_bot_qrcode?bot_type=3 获取真微信扫码 URL
 *                       (https://liteapp.weixin.qq.com/...) 并后台自动轮询扫码状态；
 * 2. 手机微信扫码确认 -> 自动拿到 bot_token / baseurl / ilink_user_id，回调 AgentHub 完成自动绑定，
 *                       并立即启动 POST /ilink/bot/getupdates 长轮询收消息；
 * 3. 收到微信消息     -> 保存该对话的 context_token，转发给 AgentHub /api/v1/dialogue-wiki/ingress；
 * 4. POST /send       -> 携带 context_token 调用 POST /ilink/bot/sendmessage 把专家回复推回手机微信。
 */
import http from 'node:http';
import crypto from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const PORT = Number(process.env.CLAWBOT_BRIDGE_PORT || 18791);
const DEFAULT_ILINK_BASE = 'https://ilinkai.weixin.qq.com';
const DEFAULT_ILINK_CDN_BASE = (process.env.ILINK_CDN_BASE_URL || 'https://novac2c.cdn.weixin.qq.com/c2c').replace(/\/+$/, '');
const BRIDGE_SECRET = (process.env.CLAWBOT_BRIDGE_SECRET || '').trim();
const LEGACY_SESSION_FILE = path.join(os.homedir(), '.agenthub', 'weixin_clawbot_session.json');
const SESSION_FILE = (process.env.CLAWBOT_SESSION_FILE || '').trim() || LEGACY_SESSION_FILE;

const bots = new Map(); // endpoint_token -> BotSession
let defaultBotTokenKey = '';

// 全局出站串行队列：多 Bot 同时回推时严格按 FIFO 排队依次发送并保留 350ms 最小节流间隔，防触发 429 频控
const OUTBOUND_MIN_GAP_MS = 350;
let _outboundQueueTail = Promise.resolve();
let _lastOutboundSentAt = 0;

function enqueueOutboundSend(taskFn) {
  const run = async () => {
    const elapsed = Date.now() - _lastOutboundSentAt;
    if (_lastOutboundSentAt > 0 && elapsed < OUTBOUND_MIN_GAP_MS) {
      await new Promise((r) => setTimeout(r, OUTBOUND_MIN_GAP_MS - elapsed));
    }
    try {
      return await taskFn();
    } finally {
      _lastOutboundSentAt = Date.now();
    }
  };
  const taskPromise = _outboundQueueTail.then(run, run);
  _outboundQueueTail = taskPromise.catch(() => { });
  return taskPromise;
}

function extractTokenFromIngressUrl(ingressUrl) {
  const m = String(ingressUrl || '').match(/\/ingress\/weixin_clawbot\/([^/?#]+)/i);
  return m ? decodeURIComponent(m[1]).trim() : '';
}

function createBotSession(endpointToken) {
  const key = String(endpointToken || 'default').trim() || 'default';
  return {
    endpoint_token: key,
    logged_in: false,
    qr_status: 'idle', // idle | wait | scaned | confirmed | expired
    account_label: '',
    wxid: '',
    bot_token: '',
    ilink_base_url: DEFAULT_ILINK_BASE,
    qr_code_id: '',
    qr_url: '',
    get_updates_buf: '',
    active_session: null,
    ingress_url: '',
    access_token: '',
    rx_count: 0,
    last_rx_text: '',
    last_forward_status: 0,
    last_poll_ok_at: 0,
    poll_errors: 0,
    last_poll_error: '',
    context_tokens: new Map(), // user_id -> context_token
    typing_tickets: new Map(), // user_id -> { ticket, expiresAt }
    polling_qr: false,
    polling_updates: false,
  };
}

function getOrCreateBot(endpointToken) {
  const key = String(endpointToken || '').trim() || defaultBotTokenKey || 'default';
  if (!bots.has(key)) {
    bots.set(key, createBotSession(key));
  }
  if (!defaultBotTokenKey) {
    defaultBotTokenKey = key;
  }
  return bots.get(key);
}

function resolveBotForSend(endpointToken, toWxid = '') {
  const cleanKey = String(endpointToken || '').trim();
  if (cleanKey && bots.has(cleanKey)) {
    return bots.get(cleanKey);
  }
  const cleanWxid = String(toWxid || '').trim();
  if (cleanWxid) {
    for (const bot of bots.values()) {
      if (bot.logged_in && bot.bot_token && (bot.context_tokens.has(cleanWxid) || bot.wxid === cleanWxid)) {
        return bot;
      }
    }
  }
  if (defaultBotTokenKey && bots.has(defaultBotTokenKey)) {
    return bots.get(defaultBotTokenKey);
  }
  for (const bot of bots.values()) {
    if (bot.logged_in && bot.bot_token) return bot;
  }
  return getOrCreateBot('default');
}

function serializeBotSession(bot) {
  return {
    endpoint_token: bot.endpoint_token,
    bot_token: bot.bot_token,
    ilink_base_url: bot.ilink_base_url,
    wxid: bot.wxid,
    account_label: bot.account_label,
    ingress_url: bot.ingress_url,
    access_token: bot.access_token,
    get_updates_buf: bot.get_updates_buf,
    context_tokens: Object.fromEntries(bot.context_tokens.entries()),
  };
}

function savePersistedSession() {
  try {
    fs.mkdirSync(path.dirname(SESSION_FILE), { recursive: true });
    const serializedBots = {};
    for (const [k, bot] of bots.entries()) {
      if (bot.bot_token || bot.ingress_url) {
        serializedBots[k] = serializeBotSession(bot);
      }
    }
    fs.writeFileSync(
      SESSION_FILE,
      JSON.stringify(
        {
          version: 2,
          default_token: defaultBotTokenKey,
          bots: serializedBots,
        },
        null,
        2
      ),
      'utf8'
    );
  } catch {
    // 忽略落盘异常
  }
}

function hydrateBotFromSaved(bot, saved) {
  if (!saved || typeof saved !== 'object') return;
  if (saved.bot_token) {
    bot.bot_token = String(saved.bot_token);
    bot.ilink_base_url = String(saved.ilink_base_url || DEFAULT_ILINK_BASE);
    bot.wxid = String(saved.wxid || '');
    bot.account_label = String(saved.account_label || bot.wxid);
    bot.logged_in = true;
    bot.qr_status = 'confirmed';
  }
  if (saved.ingress_url) bot.ingress_url = String(saved.ingress_url);
  if (saved.access_token) bot.access_token = String(saved.access_token);
  if (saved.get_updates_buf) bot.get_updates_buf = String(saved.get_updates_buf);
  if (saved.context_tokens && typeof saved.context_tokens === 'object') {
    for (const [k, v] of Object.entries(saved.context_tokens)) {
      if (k && v) bot.context_tokens.set(String(k), String(v));
    }
  }
}

function loadPersistedSession() {
  try {
    let targetFile = SESSION_FILE;
    if (!fs.existsSync(targetFile) && targetFile !== LEGACY_SESSION_FILE && fs.existsSync(LEGACY_SESSION_FILE)) {
      targetFile = LEGACY_SESSION_FILE;
    }
    if (!fs.existsSync(targetFile)) return;
    const saved = JSON.parse(fs.readFileSync(targetFile, 'utf8'));
    if (!saved || typeof saved !== 'object') return;

    let changed = targetFile !== SESSION_FILE;
    if (saved.bots && typeof saved.bots === 'object') {
      defaultBotTokenKey = String(saved.default_token || '');
      for (const [tokenKey, botData] of Object.entries(saved.bots)) {
        const cleanKey = String(tokenKey || '').trim();
        if (!cleanKey) continue;
        const bot = getOrCreateBot(cleanKey);
        hydrateBotFromSaved(bot, botData);
      }
    } else if (saved.bot_token) {
      // 自动迁移旧版单账号持久化结构
      const inferredKey =
        extractTokenFromIngressUrl(saved.ingress_url) ||
        extractTokenFromIngressUrl(process.env.AGENTHUB_INGRESS_URL || '') ||
        'default';
      const bot = getOrCreateBot(inferredKey);
      hydrateBotFromSaved(bot, saved);
      defaultBotTokenKey = inferredKey;
      changed = true;
    }

    const envIngress = (process.env.AGENTHUB_INGRESS_URL || '').trim();
    const envToken = (process.env.AGENTHUB_ACCESS_TOKEN || '').trim();
    if (envToken) {
      for (const bot of bots.values()) {
        if (bot.access_token !== envToken) {
          bot.access_token = envToken;
          changed = true;
        }
      }
    }
    if (envIngress) {
      const envKey = extractTokenFromIngressUrl(envIngress) || defaultBotTokenKey || 'default';
      const bot = getOrCreateBot(envKey);
      if (bot.ingress_url !== envIngress) {
        bot.ingress_url = envIngress;
        changed = true;
      }
      if (envToken && bot.access_token !== envToken) {
        bot.access_token = envToken;
        changed = true;
      }
    }
    if (changed && bots.size > 0) {
      savePersistedSession();
    }
  } catch {
    // 忽略读取异常
  }
}

function randomWechatUin() {
  const num = crypto.randomBytes(4).readUInt32BE(0);
  return Buffer.from(String(num), 'utf8').toString('base64');
}

function buildIlinkHeaders(bot) {
  const headers = {
    'Content-Type': 'application/json',
    'X-WECHAT-UIN': randomWechatUin(),
  };
  if (bot && bot.bot_token) {
    headers['AuthorizationType'] = 'ilink_bot_token';
    headers['Authorization'] = `Bearer ${bot.bot_token}`;
  }
  return headers;
}

function readJsonBody(req) {
  return new Promise((resolve) => {
    const chunks = [];
    req.on('data', (c) => chunks.push(c));
    req.on('end', () => {
      try {
        resolve(JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}'));
      } catch {
        resolve({});
      }
    });
  });
}

function sendJson(res, statusCode, data) {
  res.writeHead(statusCode, { 'Content-Type': 'application/json; charset=utf-8' });
  res.end(JSON.stringify(data));
}

function parseIlinkAesKey(rawKey) {
  const s = String(rawKey || '').trim();
  if (!s) return null;
  if (/^[0-9a-fA-F]{32}$/.test(s)) {
    return Buffer.from(s, 'hex');
  }
  try {
    const b1 = Buffer.from(s, 'base64');
    if (b1.length === 16) return b1;
    if (b1.length === 32) {
      const ascii = b1.toString('utf8');
      if (/^[0-9a-fA-F]{32}$/.test(ascii)) {
        return Buffer.from(ascii, 'hex');
      }
    }
  } catch {
    // 忽略非法 Base64
  }
  return null;
}

function detectMediaMimeAndExt(buf, fallbackMime, fallbackName) {
  if (!Buffer.isBuffer(buf) || buf.length < 4) {
    return { mime: fallbackMime, name: fallbackName };
  }
  const head = buf.subarray(0, Math.min(buf.length, 16));
  const headAscii = head.toString('latin1');
  let mime = fallbackMime;
  let ext = '';
  if (headAscii.includes('#!SILK_V3')) {
    mime = 'audio/silk';
    ext = '.silk';
  } else if (headAscii.startsWith('RIFF') && head.length >= 12 && head.subarray(8, 12).toString('latin1') === 'WEBP') {
    mime = 'image/webp';
    ext = '.webp';
  } else if (headAscii.startsWith('RIFF')) {
    mime = 'audio/wav';
    ext = '.wav';
  } else if (headAscii.startsWith('#!AMR')) {
    mime = 'audio/amr';
    ext = '.amr';
  } else if (headAscii.startsWith('OggS')) {
    mime = 'audio/ogg';
    ext = '.ogg';
  } else if (headAscii.startsWith('ID3') || (buf[0] === 0xff && (buf[1] & 0xe0) === 0xe0)) {
    mime = 'audio/mpeg';
    ext = '.mp3';
  } else if (headAscii.startsWith('GIF87a') || headAscii.startsWith('GIF89a')) {
    mime = 'image/gif';
    ext = '.gif';
  } else if (buf[0] === 0x89 && buf[1] === 0x50 && buf[2] === 0x4e && buf[3] === 0x47) {
    mime = 'image/png';
    ext = '.png';
  } else if (buf[0] === 0xff && buf[1] === 0xd8 && buf[2] === 0xff) {
    mime = 'image/jpeg';
    ext = '.jpg';
  }
  let name = fallbackName || 'media';
  if (ext) {
    const parsed = path.parse(name);
    if (!parsed.ext || parsed.ext.toLowerCase() !== ext) {
      name = `${parsed.name || 'wechat_media'}${ext}`;
    }
  }
  return { mime, name };
}

async function downloadAndDecryptIlinkMedia(mediaObj, fallbackAesKey = '', directUrl = '') {
  const fullUrl = String(mediaObj?.full_url || mediaObj?.download_full_url || '').trim();
  const eqp = String(
    mediaObj?.encrypt_query_param || mediaObj?.encrypted_query_param || ''
  ).trim();
  let downloadUrl = '';
  if (fullUrl) {
    downloadUrl = fullUrl;
  } else if (eqp) {
    downloadUrl = `${DEFAULT_ILINK_CDN_BASE}/download?encrypted_query_param=${encodeURIComponent(eqp)}`;
  } else {
    downloadUrl = String(directUrl || mediaObj?.url || mediaObj?.cdn_url || '').trim();
  }
  if (!downloadUrl) return null;

  try {
    const resp = await fetch(downloadUrl, {
      method: 'GET',
      headers: buildIlinkHeaders(),
      signal: AbortSignal.timeout(20000),
    });
    if (!resp.ok) {
      console.error(`[WeixinBridge] 下载 CDN 媒体失败 HTTP ${resp.status}`);
      return null;
    }
    const rawBuf = Buffer.from(await resp.arrayBuffer());
    if (!rawBuf.length) return null;

    const rawKey = mediaObj?.aes_key || mediaObj?.aeskey || fallbackAesKey || '';
    const keyBuf = parseIlinkAesKey(rawKey);
    let plainBuf = rawBuf;
    if (keyBuf) {
      try {
        const decipher = crypto.createDecipheriv('aes-128-ecb', keyBuf, null);
        plainBuf = Buffer.concat([decipher.update(rawBuf), decipher.final()]);
      } catch {
        const decipherRaw = crypto.createDecipheriv('aes-128-ecb', keyBuf, null);
        decipherRaw.setAutoPadding(false);
        plainBuf = Buffer.concat([decipherRaw.update(rawBuf), decipherRaw.final()]);
      }
    }
    return {
      buffer: plainBuf,
      base64: plainBuf.toString('base64'),
    };
  } catch (err) {
    console.error('[WeixinBridge] 下载或解密媒体异常:', err?.message || err);
    return null;
  }
}

function extractMessagePayloadFromIlinkMsg(msg) {
  const result = {
    text: '',
    msg_type: 'text',
    attachments: [],
    quote_text: '',
    has_media: false,
  };
  if (!msg) return result;

  if (typeof msg.text === 'string' && msg.text.trim()) {
    result.text = msg.text.trim();
  }
  const refObj = msg.ref_msg || msg.quote_msg;
  if (refObj) {
    result.quote_text = String(
      refObj.content || refObj.title || refObj.text || refObj?.text_item?.text || ''
    ).trim();
  }

  const items = Array.isArray(msg.item_list) ? msg.item_list : [];
  const textParts = result.text ? [result.text] : [];

  for (const item of items) {
    if (!item) continue;
    if (item.ref_msg && !result.quote_text) {
      result.quote_text = String(item.ref_msg.content || item.ref_msg.title || '').trim();
    }
    if (item.type === 1 && item.text_item?.text) {
      textParts.push(String(item.text_item.text).trim());
    } else if (typeof item.text === 'string' && item.text.trim()) {
      textParts.push(item.text.trim());
    } else if (item.type === 2 || item.image_item) {
      const img = item.image_item || item;
      const imgUrl = String(img.url || img.pic_url || img.cdn_url || img.aeskey_url || '').trim();
      result.attachments.push({
        kind: 'image',
        mime_type: 'image/jpeg',
        name: String(img.file_name || img.name || 'wechat_image.jpg'),
        url: imgUrl,
        base64: String(img.base64 || img.data || '').trim(),
      });
      result.msg_type = 'image';
      result.has_media = true;
    } else if (item.type === 3 || item.voice_item) {
      const vc = item.voice_item || item;
      const voiceUrl = String(vc.url || vc.voice_url || vc.cdn_url || '').trim();
      const voiceText = String(vc.text || vc.asr_text || vc.transcript || '').trim();
      result.attachments.push({
        kind: 'voice',
        mime_type: String(vc.mime_type || 'audio/silk'),
        name: String(vc.file_name || 'wechat_voice.silk'),
        url: voiceUrl,
        base64: String(vc.base64 || vc.data || '').trim(),
        text: voiceText,
      });
      if (voiceText) textParts.push(voiceText);
      result.msg_type = 'voice';
      result.has_media = true;
    } else if (item.type === 4 || item.file_item) {
      const fl = item.file_item || item;
      result.attachments.push({
        kind: 'file',
        mime_type: String(fl.mime_type || 'application/octet-stream'),
        name: String(fl.file_name || fl.name || 'wechat_file'),
        url: String(fl.url || fl.cdn_url || '').trim(),
        base64: String(fl.base64 || fl.data || '').trim(),
      });
      result.msg_type = 'file';
      result.has_media = true;
    }
  }

  result.text = textParts.filter(Boolean).join('\n').trim();
  return result;
}

async function extractAndHydrateIlinkMsg(msg) {
  const payload = extractMessagePayloadFromIlinkMsg(msg);
  if (!msg || !payload.has_media || payload.attachments.length === 0) {
    return payload;
  }

  const items = Array.isArray(msg.item_list) ? msg.item_list : [];
  const mediaSources = [];
  for (const item of items) {
    if (!item) continue;
    if (item.type === 2 || item.image_item) {
      const img = item.image_item || item;
      mediaSources.push({
        mediaObj: img.hd_media || img.media || img.thumb_media || img,
        backupMediaObj: img.media && img.hd_media ? img.media : img.thumb_media || null,
        fallbackAesKey: String(img.aeskey || img.aes_key || ''),
        directUrl: String(img.url || img.pic_url || img.cdn_url || img.aeskey_url || ''),
      });
    } else if (item.type === 3 || item.voice_item) {
      const vc = item.voice_item || item;
      mediaSources.push({
        mediaObj: vc.media || vc,
        fallbackAesKey: String(vc.aeskey || vc.aes_key || ''),
        directUrl: String(vc.url || vc.voice_url || vc.cdn_url || ''),
      });
    } else if (item.type === 4 || item.file_item) {
      const fl = item.file_item || item;
      mediaSources.push({
        mediaObj: fl.media || fl,
        fallbackAesKey: String(fl.aeskey || fl.aes_key || ''),
        directUrl: String(fl.url || fl.cdn_url || ''),
      });
    }
  }

  for (let i = 0; i < payload.attachments.length; i += 1) {
    const att = payload.attachments[i];
    const src = mediaSources[i];
    if (!att || !src) continue;
    if (att.kind === 'image' && !att.base64) {
      let dl = await downloadAndDecryptIlinkMedia(src.mediaObj, src.fallbackAesKey, src.directUrl);
      if (!dl && src.backupMediaObj) {
        dl = await downloadAndDecryptIlinkMedia(src.backupMediaObj, src.fallbackAesKey, src.directUrl);
      }
      if (dl) {
        att.base64 = dl.base64;
        const meta = detectMediaMimeAndExt(dl.buffer, att.mime_type, att.name);
        att.mime_type = meta.mime;
        att.name = meta.name;
      }
    } else if (att.kind === 'voice' && !att.text && !att.base64) {
      const dl = await downloadAndDecryptIlinkMedia(src.mediaObj, src.fallbackAesKey, src.directUrl);
      if (dl) {
        att.base64 = dl.base64;
        const meta = detectMediaMimeAndExt(dl.buffer, att.mime_type, att.name);
        att.mime_type = meta.mime;
        att.name = meta.name;
      }
    } else if (att.kind === 'file' && !att.base64) {
      const dl = await downloadAndDecryptIlinkMedia(src.mediaObj, src.fallbackAesKey, src.directUrl);
      if (dl) {
        att.base64 = dl.base64;
      }
    }
  }

  const hasText = Boolean(payload.text);
  const b64Sizes = payload.attachments.map((a) => (a.base64 ? a.base64.length : 0));
  console.log(
    `[WeixinBridge] 收到媒体消息 type=${payload.msg_type} count=${payload.attachments.length} has_text=${hasText} b64_len=${b64Sizes.join(',')}`
  );
  return payload;
}

function extractTextFromIlinkMsg(msg) {
  return extractMessagePayloadFromIlinkMsg(msg).text;
}

async function getTypingTicket(bot, userId) {
  if (!bot?.bot_token || !userId) return '';
  const cached = bot.typing_tickets.get(userId);
  if (cached && cached.expiresAt > Date.now() + 60_000) {
    return cached.ticket;
  }
  try {
    const baseUrl = (bot.ilink_base_url || DEFAULT_ILINK_BASE).replace(/\/+$/, '');
    const ctxToken = bot.context_tokens.get(userId) || '';
    const resp = await fetch(`${baseUrl}/ilink/bot/getconfig`, {
      method: 'POST',
      headers: buildIlinkHeaders(bot),
      body: JSON.stringify({
        ilink_user_id: userId,
        context_token: ctxToken,
        base_info: { channel_version: '2.0.1' },
      }),
    });
    if (!resp.ok) return '';
    const data = await resp.json();
    const ticket = String(data.typing_ticket || '').trim();
    if (ticket) {
      bot.typing_tickets.set(userId, { ticket, expiresAt: Date.now() + 12 * 3600 * 1000 });
    }
    return ticket;
  } catch {
    return '';
  }
}

async function sendIlinkTyping(bot, toUserId, status = 1) {
  if (!bot?.bot_token || !toUserId) return { ok: false };
  try {
    const ticket = await getTypingTicket(bot, toUserId);
    if (!ticket) return { ok: false, error: 'no_typing_ticket' };
    const baseUrl = (bot.ilink_base_url || DEFAULT_ILINK_BASE).replace(/\/+$/, '');
    const resp = await fetch(`${baseUrl}/ilink/bot/sendtyping`, {
      method: 'POST',
      headers: buildIlinkHeaders(bot),
      body: JSON.stringify({
        ilink_user_id: toUserId,
        to_user_id: toUserId,
        typing_ticket: ticket,
        status: Number(status) === 2 ? 2 : 1,
        base_info: { channel_version: '2.0.1' },
      }),
    });
    return { ok: resp.ok, status: resp.status };
  } catch (err) {
    return { ok: false, error: String(err) };
  }
}

function isIlinkBizError(parsed) {
  if (!parsed || typeof parsed !== 'object') return false;
  return (
    (parsed.ret !== undefined && Number(parsed.ret) !== 0) ||
    (parsed.errcode !== undefined && Number(parsed.errcode) !== 0)
  );
}

async function sendIlinkTextMessage(bot, toUserId, text) {
  if (!bot?.bot_token || !toUserId || !text) {
    return { ok: false, error: '未登录微信 ClawBot 或缺少收件人' };
  }
  const baseUrl = (bot.ilink_base_url || DEFAULT_ILINK_BASE).replace(/\/+$/, '');
  const ctxToken = bot.context_tokens.get(toUserId) || '';
  const body = {
    msg: {
      from_user_id: '',
      to_user_id: toUserId,
      client_id: `ah_${Date.now()}_${crypto.randomBytes(3).toString('hex')}`,
      message_type: 2,
      message_state: 2,
      context_token: ctxToken,
      item_list: [{ type: 1, text_item: { text } }],
    },
    base_info: { channel_version: '1.0.0' },
  };
  const resp = await fetch(`${baseUrl}/ilink/bot/sendmessage`, {
    method: 'POST',
    headers: buildIlinkHeaders(bot),
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(15_000),
  });
  const raw = await resp.text();
  let parsed = {};
  try {
    parsed = JSON.parse(raw || '{}');
  } catch {
    parsed = {};
  }
  const bizErr = isIlinkBizError(parsed);
  if (!resp.ok || bizErr) {
    console.error(`[WeixinBridge] 发送文本失败 HTTP=${resp.status} body=${raw.slice(0, 240)}`);
    return { ok: false, status: resp.status, body: raw.slice(0, 240) };
  }
  return { ok: true, status: resp.status, body: raw.slice(0, 200) };
}

async function uploadEncryptedBufferToIlinkCdn(bot, toUserId, plainBuf, mediaType) {
  const baseUrl = (bot?.ilink_base_url || DEFAULT_ILINK_BASE).replace(/\/+$/, '');
  const rawSize = plainBuf.length;
  const rawMd5 = crypto.createHash('md5').update(plainBuf).digest('hex');
  const maxAttempts = 3;
  let lastErr = null;

  for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
    const fileKey = crypto.randomBytes(16).toString('hex');
    const aesKey = crypto.randomBytes(16);
    const aesKeyHex = aesKey.toString('hex');
    const cipher = crypto.createCipheriv('aes-128-ecb', aesKey, null);
    const encBuf = Buffer.concat([cipher.update(plainBuf), cipher.final()]);

    try {
      const upResp = await fetch(`${baseUrl}/ilink/bot/getuploadurl`, {
        method: 'POST',
        headers: buildIlinkHeaders(bot),
        signal: AbortSignal.timeout(20_000),
        body: JSON.stringify({
          filekey: fileKey,
          media_type: mediaType, // 1=IMAGE, 2=VIDEO, 3=FILE, 4=VOICE
          to_user_id: toUserId,
          rawsize: rawSize,
          rawfilemd5: rawMd5,
          filesize: encBuf.length,
          no_need_thumb: true,
          aeskey: aesKeyHex,
          base_info: { channel_version: '2.0.1' },
        }),
      });
      if (!upResp.ok) {
        throw new Error(`getuploadurl HTTP ${upResp.status}`);
      }
      const upData = await upResp.json();
      const uploadParam = String(upData.upload_param || '').trim();
      const directUploadUrl = String(upData.upload_full_url || '').trim();
      if (!uploadParam && !directUploadUrl) {
        throw new Error('getuploadurl 未返回 upload_param/upload_full_url');
      }

      const cdnUploadUrl =
        directUploadUrl ||
        `${DEFAULT_ILINK_CDN_BASE}/upload?encrypted_query_param=${encodeURIComponent(uploadParam)}&filekey=${encodeURIComponent(fileKey)}`;
      const cdnResp = await fetch(cdnUploadUrl, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/octet-stream',
          'Content-Length': String(encBuf.length),
        },
        body: encBuf,
        signal: AbortSignal.timeout(90_000),
      });
      if (!cdnResp.ok) {
        const errSnippet = (await cdnResp.text().catch(() => '')).replace(/\s+/g, ' ').trim().slice(0, 180);
        const err = new Error(`CDN 上传失败 HTTP ${cdnResp.status}${errSnippet ? `: ${errSnippet}` : ''}`);
        if (cdnResp.status >= 500 && attempt < maxAttempts) {
          console.warn(
            `[WeixinBridge] CDN 上传第 ${attempt}/${maxAttempts} 次遇 ${cdnResp.status} (${rawSize}B)，准备重试...`
          );
          lastErr = err;
          await new Promise((r) => setTimeout(r, 1500 * attempt));
          continue;
        }
        throw err;
      }

      const encryptedQueryParam = String(
        cdnResp.headers.get('x-encrypted-param') || upData.download_param || uploadParam
      ).trim();

      return {
        baseUrl,
        rawSize,
        media: {
          encrypt_query_param: encryptedQueryParam,
          aes_key: Buffer.from(aesKeyHex, 'utf8').toString('base64'),
          encrypt_type: 1,
        },
      };
    } catch (err) {
      lastErr = err;
      const msg = String(err?.message || err);
      const retryable = /timeout|aborted|ECONNRESET|ETIMEDOUT|fetch failed|HTTP 5\d\d/i.test(msg);
      if (retryable && attempt < maxAttempts) {
        console.warn(`[WeixinBridge] CDN 上传第 ${attempt}/${maxAttempts} 次异常(${msg})，退避重试...`);
        await new Promise((r) => setTimeout(r, 1500 * attempt));
        continue;
      }
      throw err;
    }
  }
  throw lastErr || new Error('CDN 上传重试耗尽');
}

async function sendIlinkItemList(bot, toUserId, itemList, logLabel) {
  const baseUrl = (bot?.ilink_base_url || DEFAULT_ILINK_BASE).replace(/\/+$/, '');
  const ctxToken = bot?.context_tokens?.get(toUserId) || '';
  const msgBody = {
    msg: {
      from_user_id: '',
      to_user_id: toUserId,
      client_id: `ah_${Date.now()}_${crypto.randomBytes(3).toString('hex')}`,
      message_type: 2,
      message_state: 2,
      context_token: ctxToken,
      item_list: itemList,
    },
    base_info: { channel_version: '2.0.1' },
  };
  const sendResp = await fetch(`${baseUrl}/ilink/bot/sendmessage`, {
    method: 'POST',
    headers: buildIlinkHeaders(bot),
    body: JSON.stringify(msgBody),
    signal: AbortSignal.timeout(15_000),
  });
  const rawText = await sendResp.text();
  let parsedResp = {};
  try {
    parsedResp = JSON.parse(rawText || '{}');
  } catch {
    parsedResp = {};
  }
  const bizErr = isIlinkBizError(parsedResp);
  if (!sendResp.ok || bizErr) {
    console.error(`[WeixinBridge] ${logLabel}失败 HTTP=${sendResp.status} body=${rawText.slice(0, 300)}`);
    return { ok: false, status: sendResp.status, body: rawText.slice(0, 300) };
  }
  console.log(`[WeixinBridge] ${logLabel}成功 -> ${toUserId} resp=${rawText.slice(0, 120)}`);
  return { ok: true, status: sendResp.status, body: rawText.slice(0, 120) };
}

async function uploadAndSendIlinkFile(bot, toUserId, filePath, customFileName = '') {
  if (!bot?.bot_token || !toUserId || !filePath) {
    return { ok: false, error: '未登录微信 ClawBot 或缺少文件路径/收件人' };
  }
  if (!fs.existsSync(filePath)) {
    return { ok: false, error: `本地文件不存在: ${filePath}` };
  }
  const plainBuf = fs.readFileSync(filePath);
  const fileName = customFileName || path.basename(filePath);

  try {
    const { rawSize, media } = await uploadEncryptedBufferToIlinkCdn(bot, toUserId, plainBuf, 3);
    const res = await sendIlinkItemList(
      bot,
      toUserId,
      [{ type: 4, file_item: { media, file_name: fileName, len: String(rawSize) } }],
      `推送微信文件(${fileName}, ${rawSize}B)`
    );
    return { ...res, file_name: fileName, bytes: rawSize };
  } catch (err) {
    console.error('[WeixinBridge] 发送文件异常:', err?.message || err);
    return { ok: false, error: String(err?.message || err) };
  }
}

async function uploadAndSendIlinkImage(bot, toUserId, filePath) {
  if (!bot?.bot_token || !toUserId || !filePath) {
    return { ok: false, error: '未登录微信 ClawBot 或缺少图片路径/收件人' };
  }
  if (!fs.existsSync(filePath)) {
    return { ok: false, error: `本地图片不存在: ${filePath}` };
  }
  const plainBuf = fs.readFileSync(filePath);
  const fileName = path.basename(filePath);

  try {
    const { rawSize, media } = await uploadEncryptedBufferToIlinkCdn(bot, toUserId, plainBuf, 1);
    const res = await sendIlinkItemList(
      bot,
      toUserId,
      [{ type: 2, image_item: { media, mid_size: rawSize } }],
      `推送微信图片(${fileName}, ${rawSize}B)`
    );
    return { ...res, file_name: fileName, bytes: rawSize };
  } catch (err) {
    console.error('[WeixinBridge] 发送图片异常:', err?.message || err);
    return { ok: false, error: String(err?.message || err) };
  }
}

async function uploadAndSendIlinkVideo(bot, toUserId, filePath, playLengthMs = 0) {
  if (!bot?.bot_token || !toUserId || !filePath) {
    return { ok: false, error: '未登录微信 ClawBot 或缺少视频路径/收件人' };
  }
  if (!fs.existsSync(filePath)) {
    return { ok: false, error: `本地视频不存在: ${filePath}` };
  }
  const plainBuf = fs.readFileSync(filePath);
  const fileName = path.basename(filePath);

  try {
    const { rawSize, media } = await uploadEncryptedBufferToIlinkCdn(bot, toUserId, plainBuf, 2);
    const videoItem = { media, video_size: rawSize };
    if (Number(playLengthMs) > 0) {
      videoItem.play_length = Number(playLengthMs);
    }
    const res = await sendIlinkItemList(
      bot,
      toUserId,
      [{ type: 5, video_item: videoItem }],
      `推送微信视频(${fileName}, ${rawSize}B)`
    );
    return { ...res, file_name: fileName, bytes: rawSize };
  } catch (err) {
    console.error('[WeixinBridge] 发送视频异常:', err?.message || err);
    return { ok: false, error: String(err?.message || err) };
  }
}

async function uploadAndSendIlinkVoice(
  bot,
  toUserId,
  filePath,
  playtimeMs = 2000,
  sampleRate = 24000,
  bitsPerSample = 16,
  transcriptText = ''
) {
  if (!bot?.bot_token || !toUserId || !filePath) {
    return { ok: false, error: '未登录微信 ClawBot 或缺少语音路径/收件人' };
  }
  if (!fs.existsSync(filePath)) {
    return { ok: false, error: `本地语音文件不存在: ${filePath}` };
  }
  const plainBuf = fs.readFileSync(filePath);

  try {
    const { rawSize, media } = await uploadEncryptedBufferToIlinkCdn(bot, toUserId, plainBuf, 4);
    const voiceItem = {
      media,
      encode_type: 6, // SILK v3
      bits_per_sample: Number(bitsPerSample) || 16,
      sample_rate: Number(sampleRate) || 24000,
      playtime: Math.max(1000, Number(playtimeMs) || 2000),
    };
    if (transcriptText) {
      voiceItem.text = String(transcriptText).slice(0, 300);
    }
    const res = await sendIlinkItemList(
      bot,
      toUserId,
      [{ type: 3, voice_item: voiceItem }],
      `推送原生微信语音气泡(${rawSize}B, ${voiceItem.playtime}ms)`
    );
    return { ...res, bytes: rawSize, playtime: voiceItem.playtime };
  } catch (err) {
    console.error('[WeixinBridge] 发送原生语音气泡异常:', err?.message || err);
    return { ok: false, error: String(err?.message || err) };
  }
}

async function startGetUpdatesLoop(bot) {
  if (!bot || bot.polling_updates || !bot.bot_token) return;
  bot.polling_updates = true;
  console.log(`[WeixinBridge] 已开启微信 iLink 长轮询收消息循环 [token=${bot.endpoint_token}]...`);

  while (bot.logged_in && bot.bot_token) {
    try {
      const baseUrl = (bot.ilink_base_url || DEFAULT_ILINK_BASE).replace(/\/+$/, '');
      const resp = await fetch(`${baseUrl}/ilink/bot/getupdates`, {
        method: 'POST',
        headers: buildIlinkHeaders(bot),
        signal: AbortSignal.timeout(45_000),
        body: JSON.stringify({
          get_updates_buf: bot.get_updates_buf || '',
          base_info: { channel_version: '1.0.0' },
        }),
      });
      if (!resp.ok) {
        bot.poll_errors += 1;
        bot.last_poll_error = `HTTP ${resp.status}`;
        await new Promise((r) => setTimeout(r, 3000));
        continue;
      }
      const data = await resp.json();
      if (isIlinkBizError(data)) {
        bot.poll_errors += 1;
        bot.last_poll_error = `ret=${data.ret ?? ''} errcode=${data.errcode ?? ''} ${String(data.errmsg || '').slice(0, 80)}`.trim();
        console.warn(`[WeixinBridge] [${bot.endpoint_token}] getupdates 返回业务异常: ${bot.last_poll_error}`);
        if (Number(data.errcode) === -14 || Number(data.ret) === -14 || bot.poll_errors >= 3) {
          // 隔夜休眠或会话超时后重置游标，避免持过期 get_updates_buf 无限空转
          bot.get_updates_buf = '';
          savePersistedSession();
        }
        await new Promise((r) => setTimeout(r, Math.min(15_000, 2000 * bot.poll_errors)));
        continue;
      }
      bot.last_poll_ok_at = Date.now();
      bot.poll_errors = 0;
      bot.last_poll_error = '';
      let needSave = false;
      if (typeof data.get_updates_buf === 'string' && data.get_updates_buf && data.get_updates_buf !== bot.get_updates_buf) {
        bot.get_updates_buf = data.get_updates_buf;
        needSave = true;
      }
      const msgs = Array.isArray(data.msgs) ? data.msgs : [];
      for (const m of msgs) {
        const fromUser = String(m.from_user_id || '').trim();
        const extracted = await extractAndHydrateIlinkMsg(m);
        if (!fromUser || (!extracted.text && extracted.attachments.length === 0)) continue;
        if (m.context_token && bot.context_tokens.get(fromUser) !== String(m.context_token)) {
          bot.context_tokens.set(fromUser, String(m.context_token));
          needSave = true;
        }
        // 收到消息瞬间立即点亮手机微信顶部的“对方正在输入中...”
        sendIlinkTyping(bot, fromUser, 1).catch(() => { });
        const ingress = bot.active_session?.ingress_url || bot.ingress_url;
        if (ingress) {
          bot.rx_count += 1;
          bot.last_rx_text = (extracted.text || `[${extracted.msg_type}]`).slice(0, 60);
          const fwdHeaders = { 'Content-Type': 'application/json' };
          if (bot.access_token) fwdHeaders['X-Access-Token'] = bot.access_token;
          fetch(ingress, {
            method: 'POST',
            headers: fwdHeaders,
            body: JSON.stringify({
              endpoint_token: bot.endpoint_token,
              bot_wxid: bot.wxid,
              text: extracted.text,
              msg_type: extracted.msg_type,
              attachments: extracted.attachments,
              quote_text: extracted.quote_text,
              has_media: extracted.has_media,
              from_wxid: fromUser,
              sender_id: fromUser,
              sender_name: fromUser,
              chat_id: fromUser,
              external_msg_id: String(m.message_id || m.seq || `wx_${Date.now()}`),
            }),
          })
            .then((r) => {
              bot.last_forward_status = r.status;
              if (!r.ok) {
                console.error(`[WeixinBridge] [${bot.endpoint_token}] 转发至 AgentHub 返回 HTTP ${r.status}`);
              }
            })
            .catch((e) => console.error(`[WeixinBridge] [${bot.endpoint_token}] 转发至 AgentHub 失败:`, e));
        }
      }
      if (needSave) {
        savePersistedSession();
      }
    } catch (err) {
      bot.poll_errors += 1;
      bot.last_poll_error = String(err?.message || err);
      await new Promise((r) => setTimeout(r, 2000));
    }
  }
  bot.polling_updates = false;
}

async function pollQrStatusLoop(bot, qrcodeId) {
  if (!bot) return;
  bot.polling_qr = true;
  const startAt = Date.now();
  const maxWaitMs = 5 * 60 * 1000;

  while (bot.qr_code_id === qrcodeId && Date.now() - startAt < maxWaitMs) {
    try {
      const resp = await fetch(
        `${DEFAULT_ILINK_BASE}/ilink/bot/get_qrcode_status?qrcode=${encodeURIComponent(qrcodeId)}`,
        { headers: { 'iLink-App-ClientVersion': '1' } }
      );
      if (resp.ok) {
        const data = await resp.json();
        const st = String(data.status || '').toLowerCase();
        if (st === 'wait' || st === 'scaned' || st === 'scanned') {
          bot.qr_status = st === 'wait' ? 'wait' : 'scaned';
        } else if (st === 'expired') {
          bot.qr_status = 'expired';
          break;
        } else if (st === 'confirmed' && data.bot_token) {
          bot.qr_status = 'confirmed';
          bot.logged_in = true;
          bot.bot_token = String(data.bot_token);
          bot.ilink_base_url = String(data.baseurl || DEFAULT_ILINK_BASE);
          bot.wxid = String(data.ilink_user_id || data.ilink_bot_id || `wx_${Date.now()}`);
          bot.account_label = bot.wxid;
          bot.get_updates_buf = '';
          savePersistedSession();
          console.log(`[WeixinBridge] 微信 ClawBot 扫码登录成功！token=${bot.endpoint_token} user=${bot.wxid}`);

          // 自动回调 AgentHub 完成用户绑定
          if (bot.active_session?.claim_url) {
            try {
              const cHeaders = { 'Content-Type': 'application/json' };
              if (bot.access_token) cHeaders['X-Access-Token'] = bot.access_token;
              await fetch(bot.active_session.claim_url, {
                method: 'POST',
                headers: cHeaders,
                body: JSON.stringify({
                  external_user_id: bot.wxid,
                  external_user_name: `微信用户 (${bot.wxid.slice(0, 12)})`,
                }),
              });
            } catch (e) {
              console.error(`[WeixinBridge] [${bot.endpoint_token}] 自动回调 AgentHub 绑定失败:`, e);
            }
          }
          startGetUpdatesLoop(bot);
          break;
        }
      }
    } catch {
      // 忽略单次轮询网络抖动
    }
    await new Promise((r) => setTimeout(r, 2000));
  }
  bot.polling_qr = false;
}

function buildBotStatusPayload(bot) {
  if (!bot) {
    return {
      logged_in: false,
      qr_status: 'idle',
      account_label: '',
      wxid: '',
      qr_url: '',
      ingress_configured: false,
      polling_updates: false,
      last_poll_ok_at: 0,
      poll_age_sec: null,
      poll_errors: 0,
      last_poll_error: '',
      rx_count: 0,
      last_rx_text: '',
      last_forward_status: 0,
    };
  }
  const pollAgeSec = bot.last_poll_ok_at ? Math.round((Date.now() - bot.last_poll_ok_at) / 1000) : null;
  return {
    endpoint_token: bot.endpoint_token,
    logged_in: bot.logged_in,
    qr_status: bot.qr_status,
    account_label: bot.account_label,
    wxid: bot.wxid,
    qr_url: bot.qr_url,
    ingress_configured: Boolean(bot.ingress_url),
    polling_updates: bot.polling_updates,
    last_poll_ok_at: bot.last_poll_ok_at,
    poll_age_sec: pollAgeSec,
    poll_errors: bot.poll_errors,
    last_poll_error: bot.last_poll_error,
    rx_count: bot.rx_count,
    last_rx_text: bot.last_rx_text,
    last_forward_status: bot.last_forward_status,
  };
}

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url || '/', `http://127.0.0.1:${PORT}`);

  if (req.method === 'GET' && url.pathname === '/status') {
    const queryToken = String(url.searchParams.get('endpoint_token') || '').trim();
    const targetBot = queryToken
      ? bots.get(queryToken) || null
      : (defaultBotTokenKey ? bots.get(defaultBotTokenKey) : null) || bots.values().next().value || null;
    const summaryBots = Array.from(bots.values()).map((b) => ({
      endpoint_token: b.endpoint_token,
      logged_in: b.logged_in,
      wxid: b.wxid,
      account_label: b.account_label,
      polling_updates: b.polling_updates,
      poll_errors: b.poll_errors,
      rx_count: b.rx_count,
    }));
    return sendJson(res, 200, {
      ok: true,
      bridge_version: 2,
      bridge_online: true,
      bot_count: bots.size,
      bots: summaryBots,
      ...buildBotStatusPayload(targetBot),
    });
  }

  if (req.method === 'POST' && url.pathname === '/qr/start') {
    const body = await readJsonBody(req);
    const reqToken = String(body.endpoint_token || extractTokenFromIngressUrl(body.ingress_url) || '').trim();
    const bot = getOrCreateBot(reqToken || 'default');
    if (body.access_token) {
      bot.access_token = String(body.access_token).trim();
    }
    bot.active_session = {
      link_id: body.link_id || '',
      ticket: body.ticket || '',
      endpoint_token: bot.endpoint_token,
      claim_url: String(body.claim_url || '').trim(),
      ingress_url: String(body.ingress_url || bot.ingress_url || '').trim(),
      created_at: Date.now(),
    };
    if (body.ingress_url) {
      bot.ingress_url = String(body.ingress_url).trim();
    }

    try {
      const qrResp = await fetch(`${DEFAULT_ILINK_BASE}/ilink/bot/get_bot_qrcode?bot_type=3`);
      const qrData = await qrResp.json();
      if (!qrData?.qrcode || !qrData?.qrcode_img_content) {
        return sendJson(res, 502, { ok: false, error: '腾讯微信 iLink 未返回有效二维码', raw: qrData });
      }
      bot.qr_code_id = String(qrData.qrcode);
      bot.qr_url = String(qrData.qrcode_img_content);
      bot.qr_status = 'wait';
      if (!bot.bot_token) {
        bot.logged_in = false;
      }

      // 异步后台持续轮询手机扫码结果（每个 Bot 独立跟踪各自 qrcodeId）
      pollQrStatusLoop(bot, bot.qr_code_id);

      return sendJson(res, 200, {
        ok: true,
        bridge_online: true,
        endpoint_token: bot.endpoint_token,
        qrcode_id: bot.qr_code_id,
        qr_url: bot.qr_url,
        qr_status: bot.qr_status,
        logged_in: bot.logged_in,
      });
    } catch (err) {
      return sendJson(res, 502, { ok: false, error: `请求微信官方二维码失败: ${err}` });
    }
  }

  if (req.method === 'POST' && url.pathname === '/typing') {
    if (BRIDGE_SECRET && req.headers['x-bridge-secret'] !== BRIDGE_SECRET) {
      return sendJson(res, 401, { ok: false, error: 'Unauthorized bridge secret' });
    }
    const body = await readJsonBody(req);
    const rawToWxid = String(body.to_wxid || '').trim();
    const bot = resolveBotForSend(body.endpoint_token, rawToWxid);
    const toWxid = rawToWxid || String(bot?.wxid || '').trim();
    const status = Number(body.status) === 2 ? 2 : 1;
    const r = await sendIlinkTyping(bot, toWxid, status);
    return sendJson(res, 200, r);
  }

  if (req.method === 'POST' && url.pathname === '/send') {
    if (BRIDGE_SECRET && req.headers['x-bridge-secret'] !== BRIDGE_SECRET) {
      return sendJson(res, 401, { ok: false, error: 'Unauthorized bridge secret' });
    }
    const body = await readJsonBody(req);
    const rawToWxid = String(body.to_wxid || body.chat_id || '').trim();
    const bot = resolveBotForSend(body.endpoint_token, rawToWxid);
    const toWxid = rawToWxid || String(bot?.wxid || '').trim();
    const chunks = Array.isArray(body.chunks) ? body.chunks : [];
    const results = await enqueueOutboundSend(async () => {
      const textResults = [];
      for (const chunk of chunks) {
        if (!chunk) continue;
        let resItem = await sendIlinkTextMessage(bot, toWxid, String(chunk));
        if (!resItem.ok && resItem.status === 429) {
          await new Promise((r) => setTimeout(r, 1500));
          resItem = await sendIlinkTextMessage(bot, toWxid, String(chunk));
        }
        textResults.push(resItem);
      }
      const files = Array.isArray(body.files) ? body.files : [];
      const fileResults = [];
      for (const f of files) {
        if (!f || !f.file_path) continue;
        fileResults.push(await uploadAndSendIlinkFile(bot, toWxid, String(f.file_path), String(f.file_name || '')));
      }
      const voices = Array.isArray(body.voices) ? body.voices : [];
      const voiceResults = [];
      for (const v of voices) {
        if (!v || !v.file_path) continue;
        voiceResults.push(
          await uploadAndSendIlinkVoice(
            bot,
            toWxid,
            String(v.file_path),
            Number(v.playtime_ms) || 2000,
            Number(v.sample_rate) || 24000,
            Number(v.bits_per_sample) || 16,
            String(v.text || '')
          )
        );
      }
      const images = Array.isArray(body.images) ? body.images : [];
      const imageResults = [];
      for (const im of images) {
        if (!im || !im.file_path) continue;
        imageResults.push(await uploadAndSendIlinkImage(bot, toWxid, String(im.file_path)));
      }
      const videos = Array.isArray(body.videos) ? body.videos : [];
      const videoResults = [];
      for (const vd of videos) {
        if (!vd || !vd.file_path) continue;
        videoResults.push(await uploadAndSendIlinkVideo(bot, toWxid, String(vd.file_path), Number(vd.play_length) || 0));
      }
      return { textResults, fileResults, voiceResults, imageResults, videoResults };
    });
    return sendJson(res, 200, {
      ok: true,
      endpoint_token: bot?.endpoint_token || '',
      delivered_chunks: results.textResults.filter((r) => r.ok).length,
      delivered_files: results.fileResults.filter((r) => r.ok).length,
      delivered_images: results.imageResults.filter((r) => r.ok).length,
      delivered_videos: results.videoResults.filter((r) => r.ok).length,
      delivered_voices: results.voiceResults.filter((r) => r.ok).length,
      results: results.textResults,
      file_results: results.fileResults,
      image_results: results.imageResults,
      video_results: results.videoResults,
      voice_results: results.voiceResults,
    });
  }

  if (req.method === 'POST' && url.pathname === '/send-image') {
    if (BRIDGE_SECRET && req.headers['x-bridge-secret'] !== BRIDGE_SECRET) {
      return sendJson(res, 401, { ok: false, error: 'Unauthorized bridge secret' });
    }
    const body = await readJsonBody(req);
    const rawToWxid = String(body.to_wxid || body.chat_id || '').trim();
    const bot = resolveBotForSend(body.endpoint_token, rawToWxid);
    const toWxid = rawToWxid || String(bot?.wxid || '').trim();
    const r = await enqueueOutboundSend(() =>
      uploadAndSendIlinkImage(bot, toWxid, String(body.file_path || '').trim())
    );
    return sendJson(res, r.ok ? 200 : 500, r);
  }

  if (req.method === 'POST' && url.pathname === '/send-video') {
    if (BRIDGE_SECRET && req.headers['x-bridge-secret'] !== BRIDGE_SECRET) {
      return sendJson(res, 401, { ok: false, error: 'Unauthorized bridge secret' });
    }
    const body = await readJsonBody(req);
    const rawToWxid = String(body.to_wxid || body.chat_id || '').trim();
    const bot = resolveBotForSend(body.endpoint_token, rawToWxid);
    const toWxid = rawToWxid || String(bot?.wxid || '').trim();
    const r = await enqueueOutboundSend(() =>
      uploadAndSendIlinkVideo(
        bot,
        toWxid,
        String(body.file_path || '').trim(),
        Number(body.play_length) || 0
      )
    );
    return sendJson(res, r.ok ? 200 : 500, r);
  }

  if (req.method === 'POST' && url.pathname === '/send-voice') {
    if (BRIDGE_SECRET && req.headers['x-bridge-secret'] !== BRIDGE_SECRET) {
      return sendJson(res, 401, { ok: false, error: 'Unauthorized bridge secret' });
    }
    const body = await readJsonBody(req);
    const rawToWxid = String(body.to_wxid || body.chat_id || '').trim();
    const bot = resolveBotForSend(body.endpoint_token, rawToWxid);
    const toWxid = rawToWxid || String(bot?.wxid || '').trim();
    const r = await enqueueOutboundSend(() =>
      uploadAndSendIlinkVoice(
        bot,
        toWxid,
        String(body.file_path || '').trim(),
        Number(body.playtime_ms) || 2000,
        Number(body.sample_rate) || 24000,
        Number(body.bits_per_sample) || 16,
        String(body.text || '')
      )
    );
    return sendJson(res, r.ok ? 200 : 500, r);
  }

  if (req.method === 'POST' && url.pathname === '/send-file') {
    if (BRIDGE_SECRET && req.headers['x-bridge-secret'] !== BRIDGE_SECRET) {
      return sendJson(res, 401, { ok: false, error: 'Unauthorized bridge secret' });
    }
    const body = await readJsonBody(req);
    const rawToWxid = String(body.to_wxid || body.chat_id || '').trim();
    const bot = resolveBotForSend(body.endpoint_token, rawToWxid);
    const toWxid = rawToWxid || String(bot?.wxid || '').trim();
    const filePath = String(body.file_path || '').trim();
    const fileName = String(body.file_name || '').trim();
    const r = await enqueueOutboundSend(() =>
      uploadAndSendIlinkFile(bot, toWxid, filePath, fileName)
    );
    return sendJson(res, r.ok ? 200 : 500, r);
  }

  if (req.method === 'POST' && url.pathname === '/config') {
    if (BRIDGE_SECRET && req.headers['x-bridge-secret'] !== BRIDGE_SECRET) {
      return sendJson(res, 401, { ok: false, error: 'Unauthorized bridge secret' });
    }
    const body = await readJsonBody(req);
    const items = Array.isArray(body.bots) ? body.bots : [];
    if (items.length > 0) {
      // 若存在早期迁移残留的 'default' 已登录槽位，自动合并到首个有效 endpoint_token 槽位，避免消息转发丢失
      const legacyDefault = bots.get('default');
      for (const item of items) {
        if (!item || typeof item !== 'object') continue;
        const tok = String(item.endpoint_token || extractTokenFromIngressUrl(item.ingress_url) || '').trim();
        if (!tok) continue;
        const bot = getOrCreateBot(tok);
        if (
          legacyDefault &&
          legacyDefault.logged_in &&
          legacyDefault.bot_token &&
          !bot.bot_token &&
          (!legacyDefault.ingress_url || legacyDefault.ingress_url === String(item.ingress_url || '').trim())
        ) {
          bot.bot_token = legacyDefault.bot_token;
          bot.ilink_base_url = legacyDefault.ilink_base_url;
          bot.wxid = legacyDefault.wxid;
          bot.account_label = legacyDefault.account_label;
          bot.logged_in = true;
          bot.qr_status = 'confirmed';
          bot.get_updates_buf = legacyDefault.get_updates_buf;
          for (const [ck, cv] of legacyDefault.context_tokens.entries()) {
            bot.context_tokens.set(ck, cv);
          }
          bots.delete('default');
          if (defaultBotTokenKey === 'default') defaultBotTokenKey = tok;
        }
        if (item.ingress_url) bot.ingress_url = String(item.ingress_url).trim();
        if (item.access_token) bot.access_token = String(item.access_token).trim();
        if (bot.active_session && item.ingress_url) {
          bot.active_session.ingress_url = bot.ingress_url;
        }
      }
    } else if (body.ingress_url || body.access_token) {
      const tok = String(body.endpoint_token || extractTokenFromIngressUrl(body.ingress_url) || '').trim();
      const bot = getOrCreateBot(tok || 'default');
      if (body.ingress_url) bot.ingress_url = String(body.ingress_url).trim();
      if (body.access_token) bot.access_token = String(body.access_token).trim();
    }

    savePersistedSession();
    for (const bot of bots.values()) {
      if (bot.logged_in && bot.bot_token && !bot.polling_updates) {
        startGetUpdatesLoop(bot);
      }
    }

    return sendJson(res, 200, {
      ok: true,
      bot_count: bots.size,
      bots: Array.from(bots.values()).map((b) => ({
        endpoint_token: b.endpoint_token,
        logged_in: b.logged_in,
        polling_updates: b.polling_updates,
        ingress_configured: Boolean(b.ingress_url),
      })),
    });
  }

  return sendJson(res, 404, { ok: false, error: 'Not Found' });
});

server.listen(PORT, '127.0.0.1', () => {
  loadPersistedSession();
  console.log(`[AgentHub Weixin ClawBot Bridge] listening on http://127.0.0.1:${PORT} (Multi-Bot Tencent iLink Ready, bots=${bots.size})`);
  for (const bot of bots.values()) {
    if (bot.logged_in && bot.bot_token) {
      console.log(`[WeixinBridge] 已自动恢复微信登录态: token=${bot.endpoint_token} user=${bot.wxid}`);
      startGetUpdatesLoop(bot);
    }
  }
});
