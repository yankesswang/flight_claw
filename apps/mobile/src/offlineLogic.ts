// Pure deterministic offline cache, idempotent queue, Tailscale URL, and SSE helpers.
// Kept free of React Native / Expo runtime imports so `node --test` can verify it directly.

export const CACHE_PREFIX = 'fc_cache:v1:';
export const QUEUE_STORAGE_KEY = 'fc_offline_queue:v1';
export const SERVER_URL_STORAGE_KEY = 'fc_server_url:v1';

export type CacheEnvelope<T> = {
  version: number;
  cachedAt: string;
  data: T;
};

export type ExpenseMutationPayload = {
  tripId: string;
  title: string;
  amount: number;
  currency: string;
  category: string;
  spent_on?: string;
  paid_by?: string;
  note?: string;
  client_ref: string;
};

export type ChecklistMutationPayload = {
  itemId: number;
  tripId?: string;
  done: boolean;
};

export type ExpenseMutation = {
  id: string;
  kind: 'addExpense';
  client_ref: string;
  createdAt: string;
  attempts: number;
  lastError?: string;
  payload: ExpenseMutationPayload;
};

export type ChecklistMutation = {
  id: string;
  kind: 'toggleChecklist';
  client_ref: string;
  createdAt: string;
  attempts: number;
  lastError?: string;
  payload: ChecklistMutationPayload;
};

export type QueuedMutation = ExpenseMutation | ChecklistMutation;

export type MutationDraft =
  | {
      kind: 'addExpense';
      client_ref?: string;
      id?: string;
      createdAt?: string;
      payload: Omit<ExpenseMutationPayload, 'client_ref'> & { client_ref?: string };
    }
  | {
      kind: 'toggleChecklist';
      client_ref?: string;
      id?: string;
      createdAt?: string;
      payload: ChecklistMutationPayload;
    };

export type MutationFlushResult = {
  ok: boolean;
  duplicate?: boolean;
  retryable?: boolean;
  error?: string;
};

export type FlushQueueOutcome = {
  remaining: QueuedMutation[];
  flushed: QueuedMutation[];
  dropped: QueuedMutation[];
  haltedOnRetryable: boolean;
};

export type OfflineTripSnapshot = {
  tripId: string;
  cachedAt: string;
  pnr: string | null;
  stays: unknown[];
  reservations: unknown[];
  checklist: unknown[];
  itinerary: unknown | null;
  detail: unknown;
};

export type ServerUrlResult =
  | { ok: true; url: string; isTailscale: boolean }
  | { ok: false; error: string };

export type SseEvent = {
  event: string;
  data: unknown;
  rawData: string;
};

// ---------- Cache Envelope Helpers ----------

export function cacheKey(scope: string, id?: string): string {
  const cleanScope = scope.trim().replace(/[^a-zA-Z0-9_:-]/g, '_');
  if (!id) return `${CACHE_PREFIX}${cleanScope}`;
  return `${CACHE_PREFIX}${cleanScope}:${encodeURIComponent(id)}`;
}

export function wrapCacheEnvelope<T>(data: T, cachedAt?: string): CacheEnvelope<T> {
  return {
    version: 1,
    cachedAt: cachedAt || new Date().toISOString(),
    data,
  };
}

export function unwrapCacheEnvelope<T>(raw: string | null | undefined): CacheEnvelope<T> | null {
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw) as CacheEnvelope<T>;
    if (!parsed || typeof parsed !== 'object' || !('data' in parsed) || typeof parsed.cachedAt !== 'string') {
      return null;
    }
    return parsed;
  } catch {
    return null;
  }
}

export function formatCachedAge(cachedAt?: string | null, nowMs: number = Date.now()): string {
  if (!cachedAt) return '快取';
  const ts = Date.parse(cachedAt);
  if (Number.isNaN(ts)) return '快取';
  const diffSec = Math.max(0, Math.floor((nowMs - ts) / 1000));
  if (diffSec < 60) return '剛剛快取';
  const mins = Math.floor(diffSec / 60);
  if (mins < 60) return `${mins} 分鐘前快取`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 48) return `${hrs} 小時前快取`;
  const days = Math.floor(hrs / 24);
  return `${days} 天前快取`;
}

export function extractTripOfflineSnapshot(
  detail: any,
  itinerary: any = null,
  cachedAt?: string,
): OfflineTripSnapshot {
  const trip = detail?.trip || {};
  return {
    tripId: String(trip.id || ''),
    cachedAt: cachedAt || new Date().toISOString(),
    pnr: trip.pnr ?? null,
    stays: Array.isArray(detail?.stays) ? detail.stays : [],
    reservations: Array.isArray(detail?.reservations) ? detail.reservations : [],
    checklist: Array.isArray(detail?.checklist) ? detail.checklist : [],
    itinerary: itinerary ?? detail?.itinerary ?? null,
    detail,
  };
}

// ---------- Idempotency & FIFO Mutation Queue ----------

export function generateClientRef(prefix = 'mob'): string {
  const gCrypto = (globalThis as any)?.crypto;
  if (gCrypto && typeof gCrypto.randomUUID === 'function') {
    return `${prefix}-${gCrypto.randomUUID()}`;
  }
  const hex = () =>
    Math.floor((1 + Math.random()) * 0x10000)
      .toString(16)
      .slice(1);
  return `${prefix}-${hex()}${hex()}-${hex()}-4${hex().slice(1)}-${hex()}-${hex()}${hex()}${hex()}`;
}

export function enqueueMutation(queue: readonly QueuedMutation[], draft: MutationDraft): QueuedMutation[] {
  const now = draft.createdAt || new Date().toISOString();
  const next = queue.slice();

  if (draft.kind === 'addExpense') {
    const clientRef = (draft.client_ref || draft.payload.client_ref || '').trim() || generateClientRef('exp');
    const exists = next.some((m) => m.kind === 'addExpense' && m.client_ref === clientRef);
    if (exists) {
      return next;
    }
    const item: ExpenseMutation = {
      id: draft.id || clientRef,
      kind: 'addExpense',
      client_ref: clientRef,
      createdAt: now,
      attempts: 0,
      payload: {
        ...draft.payload,
        client_ref: clientRef,
      },
    };
    next.push(item);
    return next;
  }

  // Coalesce toggleChecklist mutations for the same itemId so offline flips never replay stale states.
  const itemId = draft.payload.itemId;
  const clientRef = (draft.client_ref || '').trim() || `chk-${itemId}`;
  const updated: ChecklistMutation = {
    id: draft.id || `chk-${itemId}`,
    kind: 'toggleChecklist',
    client_ref: clientRef,
    createdAt: now,
    attempts: 0,
    payload: {
      itemId,
      tripId: draft.payload.tripId,
      done: Boolean(draft.payload.done),
    },
  };
  const existingIdx = next.findIndex(
    (m) => m.kind === 'toggleChecklist' && m.payload.itemId === itemId,
  );
  if (existingIdx >= 0) {
    next[existingIdx] = updated;
    return next;
  }
  next.push(updated);
  return next;
}

export function applyPendingChecklist<T extends { id: number; done: boolean }>(
  items: readonly T[],
  queue: readonly QueuedMutation[],
): T[] {
  const pendingById = new Map<number, boolean>();
  for (const m of queue) {
    if (m.kind === 'toggleChecklist') {
      pendingById.set(m.payload.itemId, m.payload.done);
    }
  }
  if (pendingById.size === 0) return items.slice();
  return items.map((it) =>
    pendingById.has(it.id) ? { ...it, done: pendingById.get(it.id)! } : it,
  );
}

export function applyPendingExpenses<
  T extends { id: number; title: string; amount: number; currency: string; client_ref?: string | null },
>(
  expenses: readonly T[],
  queue: readonly QueuedMutation[],
  tripId: string,
): Array<T & { pending?: boolean; pending_fx?: boolean; client_ref?: string | null }> {
  const seenRefs = new Set(
    expenses.map((e) => e.client_ref).filter((r): r is string => Boolean(r)),
  );
  const pendingItems: Array<T & { pending?: boolean; pending_fx?: boolean; client_ref?: string | null }> = [];
  for (let i = queue.length - 1; i >= 0; i -= 1) {
    const m = queue[i];
    if (m.kind !== 'addExpense' || m.payload.tripId !== tripId) continue;
    if (seenRefs.has(m.client_ref)) continue;
    const isTwd = m.payload.currency === 'TWD';
    const synth: any = {
      id: -1 - i,
      spent_on: m.payload.spent_on || null,
      category: m.payload.category,
      category_label: `${m.payload.category}（待同步）`,
      title: m.payload.title,
      amount: m.payload.amount,
      currency: m.payload.currency,
      amount_twd: isTwd ? m.payload.amount : 0,
      pending_fx: !isTwd,
      paid_by: m.payload.paid_by || null,
      client_ref: m.client_ref,
      pending: true,
    };
    pendingItems.push(synth);
  }
  return [...pendingItems, ...expenses];
}

export async function flushQueue(
  queue: readonly QueuedMutation[],
  executor: (item: QueuedMutation) => Promise<MutationFlushResult>,
): Promise<FlushQueueOutcome> {
  const remaining: QueuedMutation[] = [];
  const flushed: QueuedMutation[] = [];
  const dropped: QueuedMutation[] = [];
  let haltedOnRetryable = false;

  for (let i = 0; i < queue.length; i += 1) {
    const item = queue[i];
    let res: MutationFlushResult;
    try {
      res = await executor(item);
    } catch (err: any) {
      res = {
        ok: false,
        retryable: true,
        error: err?.message ? String(err.message) : '網路錯誤',
      };
    }

    if (res.ok || res.duplicate) {
      flushed.push(item);
      continue;
    }

    if (res.retryable === false) {
      dropped.push({
        ...item,
        attempts: item.attempts + 1,
        lastError: res.error || '不可重試錯誤',
      });
      continue;
    }

    // Retryable error: halt FIFO flush and preserve order of this item and all following items.
    haltedOnRetryable = true;
    remaining.push({
      ...item,
      attempts: item.attempts + 1,
      lastError: res.error || '連線失敗',
    });
    for (let j = i + 1; j < queue.length; j += 1) {
      remaining.push(queue[j]);
    }
    break;
  }

  return { remaining, flushed, dropped, haltedOnRetryable };
}

// ---------- Tailscale / Remote Server URL Validation ----------

export function isTailscaleHost(hostname: string): boolean {
  const host = hostname.trim().toLowerCase();
  if (!host) return false;
  if (host.endsWith('.ts.net') || host.endsWith('.tailscale.net')) return true;
  const parts = host.split('.');
  if (parts.length !== 4) return false;
  const nums = parts.map((p) => (/^\d+$/.test(p) ? Number(p) : -1));
  if (nums.some((n) => n < 0 || n > 255)) return false;
  // Tailscale CGNAT range: 100.64.0.0/10 (100.64.0.0 – 100.127.255.255)
  return nums[0] === 100 && nums[1] >= 64 && nums[1] <= 127;
}

export function isTailscaleUrl(url: string): boolean {
  try {
    const parsed = new URL(url);
    return isTailscaleHost(parsed.hostname);
  } catch {
    return false;
  }
}

export function normalizeServerUrl(raw: string): ServerUrlResult {
  const trimmed = (raw || '').trim();
  if (!trimmed) {
    return { ok: false, error: '請輸入伺服器網址' };
  }
  if (/\s/.test(trimmed)) {
    return { ok: false, error: '網址不可包含空白字元' };
  }
  if (!/^https?:\/\//i.test(trimmed)) {
    if (/^[a-zA-Z][a-zA-Z0-9+.-]*:(?:\/\/|(?!\d+(?:[/?#]|$)))/.test(trimmed)) {
      return { ok: false, error: '只支援 http:// 或 https:// 網址' };
    }
  }
  const withScheme = /^https?:\/\//i.test(trimmed) ? trimmed : `http://${trimmed}`;
  let parsed: URL;
  try {
    parsed = new URL(withScheme);
  } catch {
    return { ok: false, error: '伺服器網址格式不正確' };
  }
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    return { ok: false, error: '只支援 http:// 或 https:// 網址' };
  }
  if (!parsed.hostname) {
    return { ok: false, error: '缺少主機名稱或 IP' };
  }
  if (parsed.search || parsed.hash) {
    return { ok: false, error: '伺服器基礎網址不可包含查詢參數或片段' };
  }
  const cleanPath = parsed.pathname.replace(/\/+$/, '');
  const normalized = `${parsed.protocol}//${parsed.host}${cleanPath}`;
  return {
    ok: true,
    url: normalized,
    isTailscale: isTailscaleHost(parsed.hostname),
  };
}

// ---------- SSE Frame Parser ----------

export function parseSseBuffer(buffer: string): { events: SseEvent[]; rest: string } {
  const normalized = buffer.replace(/\r\n/g, '\n');
  const blocks = normalized.split('\n\n');
  const rest = blocks.pop() ?? '';
  const events: SseEvent[] = [];

  for (const block of blocks) {
    if (!block.trim()) continue;
    let eventName = 'message';
    const dataLines: string[] = [];
    for (const line of block.split('\n')) {
      if (line.startsWith(':')) continue;
      if (line.startsWith('event:')) {
        eventName = line.slice(6).trim() || 'message';
      } else if (line.startsWith('data:')) {
        dataLines.push(line.slice(5).replace(/^ /, ''));
      }
    }
    if (dataLines.length === 0) continue;
    const rawData = dataLines.join('\n');
    let data: unknown = rawData;
    try {
      data = JSON.parse(rawData);
    } catch {
      data = rawData;
    }
    events.push({ event: eventName, data, rawData });
  }

  return { events, rest };
}
