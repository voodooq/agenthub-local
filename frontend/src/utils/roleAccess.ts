'use client';

import { useEffect, useState } from 'react';

export type AgentHubRole = 'standalone' | 'edge' | 'master' | 'hybrid';

export interface RoleAccessSnapshot {
  loaded: boolean;
  role: AgentHubRole;
  canMasterControl: boolean;
  canEdgeClient: boolean;
}

const VALID_ROLES = new Set<AgentHubRole>(['standalone', 'edge', 'master', 'hybrid']);

const INITIAL_ROLE_SNAPSHOT: RoleAccessSnapshot = {
  loaded: false,
  role: 'standalone',
  canMasterControl: false,
  canEdgeClient: false,
};

let cachedSnapshot: RoleAccessSnapshot | null = null;
let inflightPromise: Promise<RoleAccessSnapshot> | null = null;

/**
 * 标准化运行角色，未识别值一律安全回退为 standalone（最小控制面权限）。
 */
export function normalizeAgentHubRole(raw?: string | null): AgentHubRole {
  const clean = String(raw || '').trim().toLowerCase() as AgentHubRole;
  return VALID_ROLES.has(clean) ? clean : 'standalone';
}

/**
 * 根据角色派生垂直功能权限标志。
 */
export function deriveRoleAccess(
  role: AgentHubRole,
  loaded = true,
  overrides?: { canMasterControl?: unknown; canEdgeClient?: unknown }
): RoleAccessSnapshot {
  const canMasterControl =
    typeof overrides?.canMasterControl === 'boolean'
      ? overrides.canMasterControl
      : role === 'master' || role === 'hybrid';
  const canEdgeClient =
    typeof overrides?.canEdgeClient === 'boolean'
      ? overrides.canEdgeClient
      : role === 'standalone' || role === 'edge' || role === 'hybrid';
  return {
    loaded,
    role,
    canMasterControl,
    canEdgeClient,
  };
}

/**
 * 获取当前后端运行角色与垂直权限矩阵（内存单飞复用，避免多组件重复请求）。
 */
export async function fetchAgentHubRoleSnapshot(force = false): Promise<RoleAccessSnapshot> {
  if (!force && cachedSnapshot) {
    return cachedSnapshot;
  }
  if (!force && inflightPromise) {
    return inflightPromise;
  }

  inflightPromise = (async () => {
    try {
      const res = await fetch('/api/v1/health');
      if (res.ok) {
        const data = await res.json().catch(() => null);
        const role = normalizeAgentHubRole(data?.agenthub_role);
        const snap = deriveRoleAccess(role, true, {
          canMasterControl: data?.can_master_control,
          canEdgeClient: data?.can_edge_client,
        });
        cachedSnapshot = snap;
        return snap;
      }
    } catch {
      // 网络异常时安全降级为本地单机客户端权限，不开放主控视图
    } finally {
      inflightPromise = null;
    }
    return deriveRoleAccess('standalone', true);
  })();

  return inflightPromise;
}

/**
 * 订阅当前节点运行角色与权限能力的 React Hook。
 */
export function useAgentHubRole(): RoleAccessSnapshot {
  const [snapshot, setSnapshot] = useState<RoleAccessSnapshot>(
    () => cachedSnapshot ?? INITIAL_ROLE_SNAPSHOT
  );

  useEffect(() => {
    let active = true;
    fetchAgentHubRoleSnapshot().then((snap) => {
      if (active) {
        setSnapshot(snap);
      }
    });
    return () => {
      active = false;
    };
  }, []);

  return snapshot;
}

