import { AppState, NativeModules, Platform } from 'react-native';
import { useCallback, useEffect, useRef, useState } from 'react';
import {
  flushOfflineQueue,
  getCustomServerUrl,
  readCache,
  readQueue,
  setCustomServerUrl,
  subscribeQueue,
  writeCache,
} from './offline';
import {
  MutationFlushResult,
  QueuedMutation,
  isTailscaleUrl,
  normalizeServerUrl,
} from './offlineLogic';

const BACKEND_PORT = 1543;

// 跟 gas-dispatch 的 client.ts 同一招：開發時 bundle 是 Metro 送來的，
// scriptURL 的 host 就是「跑後端的那台電腦」。模擬器、實機都通，不用改 IP。
function resolveDefaultBase(): string {
  const override = process.env.EXPO_PUBLIC_API_URL;
  if (override) return override.replace(/\/$/, '');
  try {
    const scriptURL: string | undefined = NativeModules?.SourceCode?.scriptURL;
    if (scriptURL) {
      const host = new URL(scriptURL).hostname;
      if (host && host !== 'localhost' && host !== '127.0.0.1') {
        return `http://${host}:${BACKEND_PORT}`;
      }
    }
  } catch {
    // fall through
  }
  // iOS 模擬器的 localhost 就是宿主機
  return Platform.OS === 'android'
    ? `http://10.0.2.2:${BACKEND_PORT}`
    : `http://127.0.0.1:${BACKEND_PORT}`;
}

export const DEFAULT_API_BASE = resolveDefaultBase();
export let API_BASE = DEFAULT_API_BASE;

let customServerUrl: string | null = null;
let serverUrlHydrated = false;
const serverUrlListeners = new Set<(url: string) => void>();

export function getDefaultApiBase(): string {
  return DEFAULT_API_BASE;
}

export function getApiBase(): string {
  return customServerUrl || DEFAULT_API_BASE;
}

export function getCustomServerOverride(): string | null {
  return customServerUrl;
}

function notifyServerUrlListeners(): void {
  const active = getApiBase();
  API_BASE = active;
  for (const fn of serverUrlListeners) {
    try {
      fn(active);
    } catch {
      // ignore
    }
  }
}

export function subscribeServerUrl(listener: (url: string) => void): () => void {
  serverUrlListeners.add(listener);
  return () => {
    serverUrlListeners.delete(listener);
  };
}

export async function hydrateServerUrl(): Promise<string> {
  if (serverUrlHydrated) return getApiBase();
  serverUrlHydrated = true;
  const saved = await getCustomServerUrl();
  if (saved) {
    const parsed = normalizeServerUrl(saved);
    if (parsed.ok) {
      customServerUrl = parsed.url;
      notifyServerUrlListeners();
    }
  }
  return getApiBase();
}

export async function updateServerUrl(rawUrl: string | null): Promise<
  | { ok: true; url: string; isTailscale: boolean; isCustom: boolean }
  | { ok: false; error: string }
> {
  if (!rawUrl || !rawUrl.trim()) {
    customServerUrl = null;
    serverUrlHydrated = true;
    await setCustomServerUrl(null);
    notifyServerUrlListeners();
    return {
      ok: true,
      url: DEFAULT_API_BASE,
      isTailscale: isTailscaleUrl(DEFAULT_API_BASE),
      isCustom: false,
    };
  }
  const parsed = normalizeServerUrl(rawUrl);
  if (!parsed.ok) return parsed;
  customServerUrl = parsed.url;
  serverUrlHydrated = true;
  await setCustomServerUrl(parsed.url);
  notifyServerUrlListeners();
  return { ok: true, url: parsed.url, isTailscale: parsed.isTailscale, isCustom: true };
}

export async function testServerConnection(rawUrl?: string): Promise<{
  ok: boolean;
  url: string;
  latencyMs?: number;
  isTailscale: boolean;
  error?: string;
}> {
  let targetUrl = getApiBase();
  if (rawUrl && rawUrl.trim()) {
    const parsed = normalizeServerUrl(rawUrl);
    if (!parsed.ok) {
      return { ok: false, url: rawUrl, isTailscale: false, error: parsed.error };
    }
    targetUrl = parsed.url;
  }
  const t0 = Date.now();
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 6000);
  try {
    const res = await fetch(`${targetUrl}/api/config`, {
      method: 'GET',
      signal: ctrl.signal,
      headers: { Accept: 'application/json' },
    });
    const latencyMs = Date.now() - t0;
    if (!res.ok) {
      return {
        ok: false,
        url: targetUrl,
        latencyMs,
        isTailscale: isTailscaleUrl(targetUrl),
        error: `伺服器回應 HTTP ${res.status}`,
      };
    }
    return {
      ok: true,
      url: targetUrl,
      latencyMs,
      isTailscale: isTailscaleUrl(targetUrl),
    };
  } catch (err: any) {
    return {
      ok: false,
      url: targetUrl,
      isTailscale: isTailscaleUrl(targetUrl),
      error: err?.name === 'AbortError' ? '連線逾時（6 秒）' : err?.message || '無法連線',
    };
  } finally {
    clearTimeout(timer);
  }
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export function isNetworkError(err: unknown): boolean {
  if (!err) return false;
  if (err instanceof ApiError) {
    return err.status === 408 || err.status === 502 || err.status === 503 || err.status === 504;
  }
  return true;
}

async function request<T>(path: string, init?: RequestInit, timeoutMs = 20000): Promise<T> {
  await hydrateServerUrl();
  const base = getApiBase();
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const res = await fetch(`${base}${path}`, {
      ...init,
      signal: ctrl.signal,
      headers: { 'Content-Type': 'application/json', ...(init?.headers || {}) },
    });
    if (!res.ok) {
      let detail = `HTTP ${res.status}`;
      try {
        const body = await res.json();
        if (body?.detail) detail = String(body.detail);
      } catch {}
      throw new ApiError(res.status, detail);
    }
    return (await res.json()) as T;
  } finally {
    clearTimeout(timer);
  }
}

export const api = {
  get: <T,>(path: string, timeoutMs?: number) => request<T>(path, undefined, timeoutMs),
  post: <T,>(path: string, body?: unknown, timeoutMs?: number) =>
    request<T>(path, { method: 'POST', body: body == null ? undefined : JSON.stringify(body) }, timeoutMs),
  put: <T,>(path: string, body?: unknown) =>
    request<T>(path, { method: 'PUT', body: JSON.stringify(body) }),
  patch: <T,>(path: string, body?: unknown) =>
    request<T>(path, { method: 'PATCH', body: JSON.stringify(body) }),
  del: <T,>(path: string) => request<T>(path, { method: 'DELETE' }),
};

// ---------- Offline Queue Flush ----------

export async function executeQueuedMutation(item: QueuedMutation): Promise<MutationFlushResult> {
  try {
    if (item.kind === 'addExpense') {
      const p = item.payload;
      await api.post(`/api/trips/${encodeURIComponent(p.tripId)}/expenses`, {
        title: p.title,
        amount: p.amount,
        currency: p.currency,
        category: p.category,
        ...(p.spent_on ? { spent_on: p.spent_on } : {}),
        ...(p.paid_by ? { paid_by: p.paid_by } : {}),
        ...(p.note ? { note: p.note } : {}),
        client_ref: item.client_ref,
      });
      return { ok: true };
    }
    if (item.kind === 'toggleChecklist') {
      const p = item.payload;
      await api.put(`/api/trips/checklist/${p.itemId}`, { done: p.done });
      return { ok: true };
    }
    return { ok: false, retryable: false, error: '未知離線操作類型' };
  } catch (err: any) {
    if (err instanceof ApiError) {
      if (err.status === 409) {
        return { ok: true, duplicate: true };
      }
      const retryable = err.status === 408 || err.status === 429 || err.status >= 500;
      return { ok: false, retryable, error: err.message };
    }
    return { ok: false, retryable: true, error: err?.message || '網路未連線' };
  }
}

export async function syncOfflineQueue(): Promise<{
  flushed: number;
  remaining: number;
  dropped: number;
}> {
  return flushOfflineQueue(executeQueuedMutation);
}

export function useOfflineQueue() {
  const [queue, setQueue] = useState<QueuedMutation[]>([]);
  const [syncing, setSyncing] = useState(false);

  useEffect(() => {
    let alive = true;
    readQueue().then((q) => {
      if (alive) setQueue(q);
    });
    const unsub = subscribeQueue((q) => {
      if (alive) setQueue(q);
    });
    const sub = AppState?.addEventListener?.('change', (state) => {
      if (state === 'active') {
        syncOfflineQueue().catch(() => {});
      }
    });
    return () => {
      alive = false;
      unsub();
      sub?.remove?.();
    };
  }, []);

  const syncNow = useCallback(async () => {
    setSyncing(true);
    try {
      return await syncOfflineQueue();
    } finally {
      setSyncing(false);
    }
  }, []);

  return { queue, pendingCount: queue.length, syncing, syncNow };
}

// ---- 資料抓取 hook：載入 / 離線快取回退 / 錯誤 / 下拉更新 ----
export function useFetch<T>(
  path: string | null,
  deps: unknown[] = [],
  options?: { cacheKey?: string; cacheId?: string },
) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [isOffline, setIsOffline] = useState(false);
  const [cachedAt, setCachedAt] = useState<string | null>(null);
  const alive = useRef(true);
  const dataRef = useRef<T | null>(null);
  dataRef.current = data;

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const scope = options?.cacheKey || (path ? `get:${path}` : '');
  const cacheId = options?.cacheId;

  const load = useCallback(
    async (asRefresh = false) => {
      if (!path) return;
      if (asRefresh) setRefreshing(true);
      else setLoading(true);
      setError(null);

      // Hydrate from local cache first so offline/slow Tailscale transitions render immediately.
      if (!dataRef.current && scope) {
        const cached = await readCache<T>(scope, cacheId);
        if (cached && alive.current) {
          setData(cached.data);
          setCachedAt(cached.cachedAt);
          setLoading(false);
        }
      }

      try {
        const d = await api.get<T>(path);
        if (alive.current) {
          setData(d);
          setIsOffline(false);
          setCachedAt(null);
          setError(null);
        }
        if (scope) {
          await writeCache(scope, d, cacheId);
        }
        // Connection succeeded -> opportunistically flush any queued offline mutations.
        syncOfflineQueue().catch(() => {});
      } catch (e: any) {
        const msg = e?.message || '連線失敗';
        if (alive.current) {
          setError(msg);
          if (dataRef.current) {
            setIsOffline(true);
          } else if (scope) {
            const fallback = await readCache<T>(scope, cacheId);
            if (fallback && alive.current) {
              setData(fallback.data);
              setCachedAt(fallback.cachedAt);
              setIsOffline(true);
            }
          }
        }
      } finally {
        if (alive.current) {
          setLoading(false);
          setRefreshing(false);
        }
      }
    },
    [path, scope, cacheId],
  );

  useEffect(() => {
    load();
  }, [load, ...deps]); // eslint-disable-line react-hooks/exhaustive-deps

  const refresh = useCallback(() => load(true), [load]);
  return { data, error, loading, refreshing, isOffline, cachedAt, refresh, reload: load };
}
