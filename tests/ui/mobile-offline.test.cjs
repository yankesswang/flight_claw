const { test } = require('node:test');
const assert = require('node:assert/strict');

const logic = require('../../apps/mobile/src/offlineLogic.ts');

test('cache envelope wrap/unwrap and trip offline snapshot extraction', () => {
  const key = logic.cacheKey('trip_detail', 'TPE-KIX/2027');
  assert.equal(key, 'fc_cache:v1:trip_detail:TPE-KIX%2F2027');

  const payload = { ok: true, items: [1, 2, 3] };
  const env = logic.wrapCacheEnvelope(payload, '2027-01-01T10:00:00.000Z');
  assert.equal(env.version, 1);
  assert.equal(env.cachedAt, '2027-01-01T10:00:00.000Z');

  const decoded = logic.unwrapCacheEnvelope(JSON.stringify(env));
  assert.deepEqual(decoded.data, payload);
  assert.equal(logic.unwrapCacheEnvelope('not-json'), null);
  assert.equal(logic.unwrapCacheEnvelope(null), null);

  assert.equal(
    logic.formatCachedAge('2027-01-01T10:00:00.000Z', Date.parse('2027-01-01T10:05:00.000Z')),
    '5 分鐘前快取',
  );

  const snap = logic.extractTripOfflineSnapshot(
    {
      trip: { id: 'trip-1', pnr: 'AB12CD' },
      stays: [{ id: 10, name: 'Cross Hotel' }],
      reservations: [{ id: 20, title: 'Haruka' }],
      checklist: [{ id: 1, label: '護照', done: false }],
    },
    { days: [{ day_index: 1, items: [] }] },
    '2027-01-01T12:00:00.000Z',
  );
  assert.equal(snap.tripId, 'trip-1');
  assert.equal(snap.pnr, 'AB12CD');
  assert.equal(snap.stays.length, 1);
  assert.equal(snap.reservations.length, 1);
  assert.equal(snap.itinerary.days.length, 1);
});

test('enqueueMutation deduplicates addExpense by client_ref and coalesces toggleChecklist', () => {
  let q = [];
  const ref1 = logic.generateClientRef('exp');
  assert.match(ref1, /^exp-/);

  q = logic.enqueueMutation(q, {
    kind: 'addExpense',
    client_ref: ref1,
    createdAt: '2027-01-01T01:00:00.000Z',
    payload: {
      tripId: 't1',
      title: '一蘭拉麵',
      amount: 1200,
      currency: 'JPY',
      category: 'food',
    },
  });
  // Re-enqueuing the same client_ref must NOT duplicate
  q = logic.enqueueMutation(q, {
    kind: 'addExpense',
    client_ref: ref1,
    createdAt: '2027-01-01T01:00:05.000Z',
    payload: {
      tripId: 't1',
      title: '一蘭拉麵',
      amount: 1200,
      currency: 'JPY',
      category: 'food',
    },
  });
  assert.equal(q.length, 1);
  assert.equal(q[0].client_ref, ref1);

  // Rapid checklist toggles for item 42 coalesce to the final state
  q = logic.enqueueMutation(q, {
    kind: 'toggleChecklist',
    payload: { itemId: 42, tripId: 't1', done: true },
  });
  q = logic.enqueueMutation(q, {
    kind: 'toggleChecklist',
    payload: { itemId: 42, tripId: 't1', done: false },
  });
  assert.equal(q.length, 2);
  assert.equal(q[1].kind, 'toggleChecklist');
  assert.equal(q[1].payload.done, false);

  const overlaidChecklist = logic.applyPendingChecklist(
    [{ id: 42, done: true }, { id: 43, done: false }],
    q,
  );
  assert.equal(overlaidChecklist[0].done, false);
  assert.equal(overlaidChecklist[1].done, false);

  // Pending expenses appear unless already matched by client_ref on server
  const mergedExp = logic.applyPendingExpenses(
    [{ id: 9, title: 'JR', amount: 500, currency: 'JPY', client_ref: 'other' }],
    q,
    't1',
  );
  assert.equal(mergedExp.length, 2);
  assert.equal(mergedExp[0].pending, true);
  assert.equal(mergedExp[0].client_ref, ref1);

  const dedupedExp = logic.applyPendingExpenses(
    [{ id: 10, title: '一蘭拉麵', amount: 1200, currency: 'JPY', client_ref: ref1 }],
    q,
    't1',
  );
  assert.equal(dedupedExp.length, 1);
});

test('flushQueue enforces strict FIFO order, idempotent duplicates, and retry halting', async () => {
  let q = [];
  q = logic.enqueueMutation(q, {
    kind: 'addExpense',
    client_ref: 'exp-1',
    payload: { tripId: 't1', title: 'A', amount: 100, currency: 'TWD', category: 'food' },
  });
  q = logic.enqueueMutation(q, {
    kind: 'toggleChecklist',
    payload: { itemId: 5, done: true },
  });
  q = logic.enqueueMutation(q, {
    kind: 'addExpense',
    client_ref: 'exp-2',
    payload: { tripId: 't1', title: 'B', amount: 200, currency: 'TWD', category: 'food' },
  });

  // Case 1: first succeeds (duplicate=true), second hits network error -> halts before third
  const visited = [];
  const res1 = await logic.flushQueue(q, async (item) => {
    visited.push(item.id);
    if (item.id === 'exp-1') return { ok: true, duplicate: true };
    if (item.id === 'chk-5') return { ok: false, retryable: true, error: 'offline' };
    return { ok: true };
  });
  assert.deepEqual(visited, ['exp-1', 'chk-5']);
  assert.equal(res1.flushed.length, 1);
  assert.equal(res1.haltedOnRetryable, true);
  assert.deepEqual(res1.remaining.map((m) => m.id), ['chk-5', 'exp-2']);
  assert.equal(res1.remaining[0].attempts, 1);
  assert.equal(res1.remaining[0].lastError, 'offline');

  // Case 2: non-retryable 404 drops bad item without blocking later items
  const res2 = await logic.flushQueue(res1.remaining, async (item) => {
    if (item.id === 'chk-5') return { ok: false, retryable: false, error: '404 Not Found' };
    return { ok: true };
  });
  assert.equal(res2.dropped.length, 1);
  assert.equal(res2.flushed.length, 1);
  assert.equal(res2.remaining.length, 0);
  assert.equal(res2.haltedOnRetryable, false);
});

test('Tailscale URL normalizer and CGNAT/MagicDNS detector', () => {
  const r1 = logic.normalizeServerUrl('https://macbook.tail1234.ts.net/');
  assert.equal(r1.ok, true);
  assert.equal(r1.url, 'https://macbook.tail1234.ts.net');
  assert.equal(r1.isTailscale, true);

  const r2 = logic.normalizeServerUrl('100.80.12.5:1543/');
  assert.equal(r2.ok, true);
  assert.equal(r2.url, 'http://100.80.12.5:1543');
  assert.equal(r2.isTailscale, true);

  const r3 = logic.normalizeServerUrl('http://192.168.1.50:1543');
  assert.equal(r3.ok, true);
  assert.equal(r3.isTailscale, false);

  assert.equal(logic.normalizeServerUrl('').ok, false);
  assert.equal(logic.normalizeServerUrl('javascript:alert(1)').ok, false);
  assert.equal(logic.normalizeServerUrl('http://host with space').ok, false);
  assert.equal(logic.normalizeServerUrl('http://100.64.0.1:1543?foo=bar').ok, false);
  assert.equal(logic.isTailscaleHost('100.63.0.1'), false);
  assert.equal(logic.isTailscaleHost('100.127.255.254'), true);
});

test('parseSseBuffer decodes incremental SSE events and preserves partial trailing frames', () => {
  const chunk1 =
    'event: status\ndata: {"label":"查機票中"}\n\n' +
    'event: delta\ndata: {"text":"早安';
  const p1 = logic.parseSseBuffer(chunk1);
  assert.equal(p1.events.length, 1);
  assert.equal(p1.events[0].event, 'status');
  assert.equal(p1.events[0].data.label, '查機票中');

  const chunk2 = `${p1.rest}"}\n\nevent: done\ndata: {"reply":"早安！"}\n\n`;
  const p2 = logic.parseSseBuffer(chunk2);
  assert.equal(p2.events.length, 2);
  assert.equal(p2.events[0].event, 'delta');
  assert.equal(p2.events[0].data.text, '早安');
  assert.equal(p2.events[1].event, 'done');
  assert.equal(p2.events[1].data.reply, '早安！');
  assert.equal(p2.rest, '');
});
