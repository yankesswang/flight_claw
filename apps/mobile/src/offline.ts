// AsyncStorage adapter with graceful in-memory fallback for web / test / unlinked environments.
import {
  CacheEnvelope,
  MutationDraft,
  MutationFlushResult,
  QUEUE_STORAGE_KEY,
  QueuedMutation,
  SERVER_URL_STORAGE_KEY,
  cacheKey,
  enqueueMutation,
  flushQueue,
  unwrapCacheEnvelope,
  wrapCacheEnvelope,
} from './offlineLogic';

type StorageLike = {
  getItem: (key: string) => Promise<string | null>;
  setItem: (key: string, value: string) => Promise<void>;
  removeItem: (key: string) => Promise<void>;
};

const memoryStore = new Map<string, string>();
const memoryBackend: StorageLike = {
  async getItem(key: string) {
    return memoryStore.has(key) ? memoryStore.get(key)! : null;
  },
  async setItem(key: string, value: string) {
    memoryStore.set(key, value);
  },
  async removeItem(key: string) {
    memoryStore.delete(key);
  },
};

let resolvedStorage: StorageLike | null = null;

function getStorage(): StorageLike {
  if (resolvedStorage) return resolvedStorage;
  try {
    // eslint-disable-next-line @typescript-eslint/no-var-requires
    const mod = require('@react-native-async-storage/async-storage');
    const candidate = mod?.default || mod;
    if (
      candidate &&
      typeof candidate.getItem === 'function' &&
      typeof candidate.setItem === 'function' &&
      typeof candidate.removeItem === 'function'
    ) {
      resolvedStorage = candidate as StorageLike;
      return resolvedStorage;
    }
  } catch {
    // Native AsyncStorage unavailable (e.g., Node test / unlinked web) -> use memoryStore.
  }
  resolvedStorage = memoryBackend;
  return resolvedStorage;
}

async function safeGet(key: string): Promise<string | null> {
  try {
    return await getStorage().getItem(key);
  } catch {
    resolvedStorage = memoryBackend;
    return memoryBackend.getItem(key);
  }
}

async function safeSet(key: string, value: string): Promise<void> {
  try {
    await getStorage().setItem(key, value);
  } catch {
    resolvedStorage = memoryBackend;
    await memoryBackend.setItem(key, value);
  }
}

async function safeRemove(key: string): Promise<void> {
  try {
    await getStorage().removeItem(key);
  } catch {
    resolvedStorage = memoryBackend;
    await memoryBackend.removeItem(key);
  }
}

// ---------- Cache Read / Write ----------

export async function readCache<T>(scope: string, id?: string): Promise<CacheEnvelope<T> | null> {
  const raw = await safeGet(cacheKey(scope, id));
  return unwrapCacheEnvelope<T>(raw);
}

export async function writeCache<T>(scope: string, data: T, id?: string): Promise<CacheEnvelope<T>> {
  const env = wrapCacheEnvelope(data);
  await safeSet(cacheKey(scope, id), JSON.stringify(env));
  return env;
}

export async function removeCache(scope: string, id?: string): Promise<void> {
  await safeRemove(cacheKey(scope, id));
}

// ---------- Offline Queue Read / Enqueue / Flush ----------

type QueueListener = (queue: QueuedMutation[]) => void;
const queueListeners = new Set<QueueListener>();

function notifyQueueListeners(queue: QueuedMutation[]): void {
  for (const fn of queueListeners) {
    try {
      fn(queue);
    } catch {
      // ignore listener errors
    }
  }
}

export function subscribeQueue(listener: QueueListener): () => void {
  queueListeners.add(listener);
  return () => {
    queueListeners.delete(listener);
  };
}

export async function readQueue(): Promise<QueuedMutation[]> {
  const raw = await safeGet(QUEUE_STORAGE_KEY);
  if (!raw) return [];
  try {
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? (parsed as QueuedMutation[]) : [];
  } catch {
    return [];
  }
}

export async function writeQueue(queue: readonly QueuedMutation[]): Promise<void> {
  const copy = queue.slice();
  await safeSet(QUEUE_STORAGE_KEY, JSON.stringify(copy));
  notifyQueueListeners(copy);
}

export async function enqueueOfflineMutation(draft: MutationDraft): Promise<QueuedMutation[]> {
  const current = await readQueue();
  const next = enqueueMutation(current, draft);
  await writeQueue(next);
  return next;
}

let flushInFlight: Promise<{ flushed: number; remaining: number; dropped: number }> | null = null;

export async function flushOfflineQueue(
  executor: (item: QueuedMutation) => Promise<MutationFlushResult>,
): Promise<{ flushed: number; remaining: number; dropped: number }> {
  if (flushInFlight) return flushInFlight;
  flushInFlight = (async () => {
    const current = await readQueue();
    if (current.length === 0) {
      return { flushed: 0, remaining: 0, dropped: 0 };
    }
    const outcome = await flushQueue(current, executor);
    await writeQueue(outcome.remaining);
    return {
      flushed: outcome.flushed.length,
      remaining: outcome.remaining.length,
      dropped: outcome.dropped.length,
    };
  })();
  try {
    return await flushInFlight;
  } finally {
    flushInFlight = null;
  }
}

// ---------- Custom Tailscale / Remote Server URL ----------

export async function getCustomServerUrl(): Promise<string | null> {
  const raw = await safeGet(SERVER_URL_STORAGE_KEY);
  return raw && raw.trim() ? raw.trim() : null;
}

export async function setCustomServerUrl(url: string | null): Promise<void> {
  if (!url || !url.trim()) {
    await safeRemove(SERVER_URL_STORAGE_KEY);
  } else {
    await safeSet(SERVER_URL_STORAGE_KEY, url.trim());
  }
}
