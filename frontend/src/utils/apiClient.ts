/**
 * 本地私有 API 安全网络请求客户端
 * 负责自动携带 X-Access-Token 请求头，支持自动向本地后端握手获取令牌与异常拦截
 */

const TOKEN_STORAGE_KEY = 'agenthub_access_token';
const LEGACY_TOKEN_STORAGE_KEY = 'geminihub_access_token';
const MASTER_ADMIN_TOKEN_STORAGE_KEY = 'agenthub_master_admin_token';

let cachedToken: string | null = null;
let cachedMasterAdminToken: string | null = null;
let tokenHandshakePromise: Promise<string> | null = null;
let localTokenRejected = false;

/**
 * 判断当前浏览器是否通过本机回环地址访问
 */
export function isLoopbackHostname(): boolean {
  if (typeof window === 'undefined') return true;
  const host = (window.location.hostname || '').toLowerCase();
  return host === 'localhost' || host === '127.0.0.1' || host === '::1';
}

/**
 * 读取远程主控管理员密钥 (MASTER_ADMIN_TOKEN)
 */
export function getMasterAdminToken(): string {
  if (typeof window === 'undefined') return '';
  if (cachedMasterAdminToken) return cachedMasterAdminToken;
  const stored = localStorage.getItem(MASTER_ADMIN_TOKEN_STORAGE_KEY) || '';
  if (stored) {
    cachedMasterAdminToken = stored;
  }
  return stored;
}

/**
 * 保存远程主控管理员密钥
 */
export function setMasterAdminToken(token: string): void {
  const clean = (token || '').trim();
  cachedMasterAdminToken = clean;
  if (typeof window !== 'undefined') {
    if (clean) {
      localStorage.setItem(MASTER_ADMIN_TOKEN_STORAGE_KEY, clean);
    } else {
      localStorage.removeItem(MASTER_ADMIN_TOKEN_STORAGE_KEY);
    }
  }
}

/**
 * 清除远程主控管理员密钥（退出登录）
 */
export function clearMasterAdminToken(): void {
  cachedMasterAdminToken = null;
  if (typeof window !== 'undefined') {
    localStorage.removeItem(MASTER_ADMIN_TOKEN_STORAGE_KEY);
  }
}

/**
 * 获取当前的访问令牌（支持本机回环以及经过 Nginx Basic Auth 改写 Host=127.0.0.1 的远程反代访问）
 */
export async function getAccessToken(forceRefresh = false): Promise<string> {
  if (typeof window === 'undefined') {
    return '';
  }

  if (forceRefresh) {
    cachedToken = null;
    localTokenRejected = false;
    localStorage.removeItem(TOKEN_STORAGE_KEY);
    localStorage.removeItem(LEGACY_TOKEN_STORAGE_KEY);
  } else {
    // 1. 优先从内存缓存中读取
    if (cachedToken) {
      return cachedToken;
    }

    // 2. 从本地 localStorage 中读取 (兼容旧 key)
    const stored = localStorage.getItem(TOKEN_STORAGE_KEY) || localStorage.getItem(LEGACY_TOKEN_STORAGE_KEY);
    if (stored) {
      cachedToken = stored;
      return stored;
    }

    // 若非信任域名且后端已明确拒绝本机握手，则本次会话不再重复探测
    if (localTokenRejected) {
      return '';
    }
  }

  // 3. 单飞并发去重握手（后端 LocalOnlyMiddleware 仅对 Host=127.0.0.1/localhost 放行下发）
  if (!tokenHandshakePromise) {
    tokenHandshakePromise = (async () => {
      try {
        const res = await fetch('/api/v1/auth/local-token');
        if (res.ok) {
          const data = await res.json();
          if (data?.token) {
            cachedToken = data.token;
            localTokenRejected = false;
            localStorage.setItem(TOKEN_STORAGE_KEY, data.token);
            return String(data.token);
          }
        } else if (res.status === 403) {
          localTokenRejected = true;
        }
      } catch (err) {
        console.warn('[apiClient] 访问令牌握手失败:', err);
      } finally {
        tokenHandshakePromise = null;
      }
      return '';
    })();
  }

  return tokenHandshakePromise;
}

/**
 * 手动更新访问令牌
 */
export function setAccessToken(token: string): void {
  cachedToken = token;
  if (typeof window !== 'undefined') {
    localStorage.setItem(TOKEN_STORAGE_KEY, token);
  }
}

/**
 * 封装带鉴权头的 fetch 请求（支持本机 X-Access-Token 与远程主控 Bearer MASTER_ADMIN_TOKEN）
 */
export async function apiFetch(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
  const urlStr = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
  const headers = new Headers(init?.headers || {});

  // 使用独立 X-Master-Admin-Token 头传递管理密钥，避免覆盖 Nginx auth_basic 的 Authorization: Basic 头
  if (urlStr.includes('/api/v1/master/admin/') || urlStr.includes('/api/v1/system/update/')) {
    const masterTok = getMasterAdminToken();
    if (masterTok && !headers.has('X-Master-Admin-Token')) {
      headers.set('X-Master-Admin-Token', masterTok);
    }
  }

  const token = await getAccessToken();
  if (token && !headers.has('X-Access-Token')) {
    headers.set('X-Access-Token', token);
  }

  const res = await fetch(input, {
    ...init,
    headers,
  });

  // 若本地/反代环境下持有旧实例残留的过期 X-Access-Token，自动刷新握手一次并重试
  if (res.status === 403 && !urlStr.includes('/api/v1/auth/local-token')) {
    const errText = await res.clone().text().catch(() => '');
    if (errText.includes('X-Access-Token')) {
      const freshToken = await getAccessToken(true);
      if (freshToken && freshToken !== token) {
        headers.set('X-Access-Token', freshToken);
        return fetch(input, {
          ...init,
          headers,
        });
      }
    }
  }

  return res;
}

/**
 * 在 Web / Docker 远程环境下通过带鉴权头的 fetch 下载工作区文件到本地浏览器
 */
export async function downloadWorkspaceFile(
  workspaceId: string,
  filePath: string,
  fileName?: string
): Promise<boolean> {
  if (typeof window === 'undefined' || !filePath) return false;
  try {
    const qs = new URLSearchParams({
      workspace_id: workspaceId || 'default',
      file_path: filePath,
    });
    const res = await apiFetch(`/api/v1/artifacts/raw-by-path?${qs.toString()}`);
    if (!res.ok) return false;
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    const fallbackName = filePath.split(/[\\/]/).filter(Boolean).pop() || 'download';
    a.download = fileName || fallbackName;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    return true;
  } catch (err) {
    console.warn('[apiClient] 远程下载工作区文件失败:', err);
    return false;
  }
}

