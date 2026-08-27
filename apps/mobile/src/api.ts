import { NativeModules, Platform } from 'react-native';
import { useCallback, useEffect, useRef, useState } from 'react';

const BACKEND_PORT = 1543;

// 跟 gas-dispatch 的 client.ts 同一招：開發時 bundle 是 Metro 送來的，
// scriptURL 的 host 就是「跑後端的那台電腦」。模擬器、實機都通，不用改 IP。
function resolveBase(): string {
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

export const API_BASE = resolveBase();

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function request<T>(path: string, init?: RequestInit, timeoutMs = 20000): Promise<T> {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const res = await fetch(`${API_BASE}${path}`, {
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
  del: <T,>(path: string) => request<T>(path, { method: 'DELETE' }),
};

// ---- 簡單的資料抓取 hook：載入 / 錯誤 / 下拉更新 ----
export function useFetch<T>(path: string | null, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const alive = useRef(true);
  useEffect(() => () => { alive.current = false; }, []);

  const load = useCallback(async (asRefresh = false) => {
    if (!path) return;
    if (asRefresh) setRefreshing(true);
    else setLoading(true);
    setError(null);
    try {
      const d = await api.get<T>(path);
      if (alive.current) setData(d);
    } catch (e: any) {
      if (alive.current) setError(e?.message || '連線失敗');
    } finally {
      if (alive.current) {
        setLoading(false);
        setRefreshing(false);
      }
    }
  }, [path]);

  useEffect(() => { load(); }, [load, ...deps]); // eslint-disable-line react-hooks/exhaustive-deps

  const refresh = useCallback(() => load(true), [load]);
  return { data, error, loading, refreshing, refresh, reload: load };
}
