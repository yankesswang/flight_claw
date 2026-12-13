/* 我的旅程：訂完票之後，這個 App 還有沒有用。
 *
 * 一個比價工具在按下購買的那一刻價值歸零，而那一刻其實是問題最多的時候。
 * 這一頁把「追蹤」延續成「旅程」—— 同一列資料換一個階段，不是另一個功能。
 *
 * 清單頁只做兩件事：看到每一趟、開一趟新的（頁首那顆「＋ 新增旅程」）。
 * 單一旅程的版面在 trip-shell.js。
 */

let currentTrip = null;
let tripListCache = [];

async function loadTrips() {
  const host = document.getElementById('trips-list');
  if (!host) return;
  host.innerHTML = '<div class="plan-empty"><span class="spinner"></span> 載入中…</div>';
  try {
    const [tripData, signalData] = await Promise.all([
      // 已結束的也要列：回來之後還要對帳、看分帳。它們排在最後，卡片是淡的。
      planGet('/api/trips?include_past=true'),
      planGet('/api/signals').catch(() => ({ signals: [] })),
    ]);
    renderTripList(tripData.trips || []);
    renderSignals(signalData.signals || []);
  } catch (e) {
    inlineError('trips-notice', `載入失敗：${e.message}`);
    host.innerHTML = '';
  }
}

function renderTripList(list) {
  const host = document.getElementById('trips-list');
  tripListCache = list;
  if (!list.length) {
    host.innerHTML = `<div class="trips-empty">
      <div class="trips-empty-t">還沒有旅程</div>
      <div class="trips-empty-d">先整理想去哪裡、何時出發；已經訂好的旅行，也可以直接登記。</div>
      <button class="btn btn-primary" type="button" onclick="activateTab('plan')">＋ 新增旅程</button>
    </div>`;
    return;
  }
  // 即將出發的在上、已結束的在下，分兩組：回來之後還要對帳的那幾趟留在清單上，
  // 但不能跟下個月要出發的那一趟混在一起排。
  const card = t => {
    const pills = [
      `<span class="pill">${t.adults} 人${t.nights ? ` · ${t.nights} 晚` : ''}</span>`,
      t.status === 'booked'
        ? '<span class="pill ok">已訂</span>'
        : '<span class="pill">還沒訂</span>',
      t.pnr ? `<span class="pill">${escapeHtml(t.pnr)}</span>` : '',
    ].filter(Boolean).join('');
    return `
      <div class="trip-card phase-${t.phase}" role="button" tabindex="0"
           aria-label="打開旅程：${escapeHtml(t.name)}" onclick="openTrip('${t.id}')"
           onkeydown="if (event.target === this && (event.key === 'Enter' || event.key === ' ')) { event.preventDefault(); openTrip('${t.id}'); }">
        <button class="trip-del" onclick="deleteTripFromList(event, '${t.id}')"
                title="刪除這趟旅程" aria-label="刪除這趟旅程">${icon('trash', { size: 14 })}</button>
        <div class="cd">${escapeHtml(t.countdown)}</div>
        <div class="n">${escapeHtml(t.name)}</div>
        <div class="r">${escapeHtml((t.origin_label || t.origin).replace(/\(.*\)$/, ''))} → ${
          escapeHtml((t.destination_label || t.destination).replace(/\(.*\)$/, ''))} ·
          ${escapeHtml(t.depart_date.slice(5).replace('-', '/'))}${t.return_date ? ' – ' + escapeHtml(t.return_date.slice(5).replace('-', '/')) : ''}</div>
        <div class="bar">${pills}</div>
      </div>`;
  };
  const active = list.filter(t => t.phase !== 'done');
  const done = list.filter(t => t.phase === 'done');
  const group = (title, items) => items.length ? `
    <div class="trip-group">
      ${title ? `<div class="trip-group-h">${title}<small>${items.length}</small></div>` : ''}
      <div class="trip-grid">${items.map(card).join('')}</div>
    </div>` : '';
  host.innerHTML = group(done.length ? '即將出發與規劃中' : '', active) + group('已結束', done);
}

/* 訊號的嚴重度來自後端的 kind，畫面不自己判斷 —— 有硬截止日、過了就是錢的
 * 排 urgent，錯過只是少賺的排 good。這張對照表是唯一決定卡片顏色的地方。 */
const SIGNAL_TONE = {
  stay_deadline: 'urgent',  // 免費取消到期，過了就付錢
  unbooked:      'urgent',  // 出發在即，票價只會往上
  rising:        'warn',    // 「再等等」正在變貴
  checklist:     'warn',    // 已經逾期，但還補得回來
  target:        'good',
  trip_down:     'good',
  new_low_30d:   'good',
};

/* 後端的 LABEL 是完整句子（「出發日接近，還沒訂票」），跟標題講的是同一件事，
 * 併排就變成把同一句話讀兩遍。卡片上要的是分類名，所以另外給短的。 */
const SIGNAL_KIND_NAME = {
  stay_deadline: '住宿期限',
  unbooked:      '尚未訂票',
  target:        '到價',
  trip_down:     '成本下降',
  new_low_30d:   '30 日新低',
  rising:        '連續上漲',
  checklist:     '待辦逾期',
};

/* 「2026-07-26」對讀的人沒有意義，「剩 3 天」才有。原始日期留在 why_now 裡，
 * 徽章只講距離。 */
function signalDueBadge(iso) {
  if (!iso) return '';
  const due = Date.parse(`${String(iso).slice(0, 10)}T00:00:00`);
  if (Number.isNaN(due)) return '';
  const days = Math.round((due - new Date().setHours(0, 0, 0, 0)) / 86400000);
  if (days < 0) return `逾期 ${-days} 天`;
  if (days === 0) return '就是今天';
  return `剩 ${days} 天`;
}

function renderSignals(list) {
  const host = document.getElementById('trips-signals');
  if (!host) return;
  const counter = document.getElementById('trips-signal-count');
  if (counter) {
    counter.textContent = list.length ? `${list.length} 件` : '';
    counter.hidden = !list.length;
  }
  if (!list.length) {
    // 沒事就一行。這一區只放「說得出為什麼是今天」的提醒，空的時候不該佔掉半個螢幕。
    host.innerHTML = '<div class="trips-quiet">現在沒有需要你動作的事。</div>';
    return;
  }
  host.innerHTML = '<div class="sig-list">' + list.map(s => {
    const tone = SIGNAL_TONE[s.kind] || 'info';
    const kind = SIGNAL_KIND_NAME[s.kind] || s.label || '';
    const due = signalDueBadge(s.deadline);
    const act = s.action
      ? (s.url
          ? `<a class="act" href="${escapeHtml(s.url)}" target="_blank" rel="noopener">`
            + `<span class="arrow">→</span>${escapeHtml(s.action)}</a>`
          : `<div class="act"><span class="arrow">→</span>${escapeHtml(s.action)}</div>`)
      : '';
    return `
    <article class="sig-item tone-${tone}">
      <div class="ic" aria-hidden="true">${s.icon}</div>
      <div>
        <div class="sig-meta">
          ${kind ? `<span class="kind">${escapeHtml(kind)}</span>` : ''}
          ${due ? `<span class="due">${escapeHtml(due)}</span>` : ''}
        </div>
        <div class="t">${escapeHtml(s.title)}</div>
        ${s.detail ? `<div class="amt">${escapeHtml(s.detail)}</div>` : ''}
        <div class="why"><span class="why-k">為什麼是今天</span>${escapeHtml(s.why_now)}</div>
        ${act}
      </div>
    </article>`;
  }).join('') + '</div>';
}

/* ---------- 單一旅程 ---------- */

/* 打開一趟旅程。`view` 是五個視圖之一（見 trip-shell.js）；不給就停在原本那個 ——
 * 記完一筆、改完住宿之後的重新整理，不該把人丟回總覽、也不該捲回頁首。 */
async function openTrip(tripId, view, { push = true } = {}) {
  if (typeof activateTab === 'function') activateTab('trips', { silent: true });
  document.getElementById('trips-overview').style.display = 'none';
  const detail = document.getElementById('trips-detail');
  detail.style.display = '';
  document.body.classList.add('trip-workspace-open');
  const sameTrip = !!(currentTrip && currentTrip.trip && currentTrip.trip.id === tripId);
  const keepScroll = sameTrip ? window.scrollY : 0;
  const nextView = view || (sameTrip && typeof _tripView !== 'undefined' ? _tripView : 'overview');
  if (!sameTrip) {
    detail.innerHTML = '<div class="plan-empty"><span class="spinner"></span> 載入中…</div>';
  }
  try {
    currentTrip = await planGet(`/api/trips/${encodeURIComponent(tripId)}`);
  } catch (e) {
    detail.innerHTML = `<div class="notice error">${escapeHtml(e.message)}</div>`;
    return;
  }
  renderTripDetail(currentTrip, nextView);
  if (typeof tripSetHash === 'function') tripSetHash(tripId, nextView, push && !sameTrip);
  if (sameTrip) window.scrollTo(0, keepScroll);
  else window.scrollTo(0, 0);
  if (nextView === 'itinerary' && typeof switchTripView === 'function') {
    await switchTripView('itinerary', { push: false });
    if (sameTrip) window.scrollTo(0, keepScroll);
  }
}

function closeTrip({ push = true } = {}) {
  document.getElementById('trips-detail').style.display = 'none';
  document.getElementById('trips-overview').style.display = '';
  currentTrip = null;
  document.body.classList.remove('trip-workspace-open');
  if (push && typeof tripClearHash === 'function') tripClearHash();
  loadTrips();
}

/* 版面在 trip-shell.js：頁首、分頁列、五個視圖。這裡只是入口。 */
function renderTripDetail(data, view) {
  tripShellRender(data, view);
}

/* ---------- 清單操作 ---------- */

async function toggleCheck(itemId, done) {
  try {
    await fetch(`${API}/api/trips/checklist/${itemId}`, {
      method: 'PUT', headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ done }),
    });
  } catch (e) { toast(`更新失敗：${e.message}`, 'error'); }
}

async function deleteCheck(itemId) {
  try {
    await fetch(`${API}/api/trips/checklist/${itemId}`, { method: 'DELETE' });
    openTrip(currentTrip.trip.id);
  } catch (e) { toast(`刪除失敗：${e.message}`, 'error'); }
}

async function addCheckItem() {
  const label = await promptModal('新增待辦', { placeholder: '例：訂機場接送' });
  if (!label) return;
  await planPost(`/api/trips/${encodeURIComponent(currentTrip.trip.id)}/checklist`, { label });
  openTrip(currentTrip.trip.id);
}

async function regenChecklist() {
  await planPost(`/api/trips/${encodeURIComponent(currentTrip.trip.id)}/checklist/regenerate`, {});
  toast('已依目前的日期與目的地重新生成', 'success');
  openTrip(currentTrip.trip.id);
}

/* ---------- 訂位資訊 ---------- */

function openBookedForm() {
  const t = currentTrip.trip;
  const field = (id, label, value, type = 'text', placeholder = '') => `
    <div style="margin-bottom:10px">
      <label style="display:block;font-size:12px;color:var(--muted);margin-bottom:3px">${label}</label>
      <input id="${id}" type="${type}" value="${value == null ? '' : escapeHtml(String(value))}"
             placeholder="${placeholder}" style="width:100%">
    </div>`;
  openModal({
    title: '訂位資訊',
    bodyHtml: `
      ${field('bk-pnr', '訂位代號 PNR', t.pnr, 'text', 'ABC123')}
      ${field('bk-airline', '航空公司', t.airline, 'text', 'China Airlines')}
      ${field('bk-platform', '在哪裡訂的', t.platform, 'text', '航空公司官網 / Trip.com …')}
      ${field('bk-price', '機票實付（每人 TWD）', t.booked_flight_twd, 'number')}
      ${field('bk-odep', '去程起飛（當地時間）', t.outbound_dep, 'text', '2027-01-20 09:20')}
      ${field('bk-oarr', '去程抵達（當地時間）', t.outbound_arr, 'text', '2027-01-20 14:05')}
      ${field('bk-idep', '回程起飛', t.inbound_dep, 'text', '')}
      ${field('bk-iarr', '回程抵達', t.inbound_arr, 'text', '')}
      <div style="font-size:11px;color:var(--muted)">
        住宿改在「住宿與訂位」填 —— 可以分好幾段，每段各自有免費取消期限，
        當地行程每天的起點也跟著它走。</div>`,
    confirmLabel: '存成已訂',
    onConfirm: async () => {
      const get = id => document.getElementById(id).value.trim() || null;
      const payload = {
        status: 'booked',
        pnr: get('bk-pnr'), airline: get('bk-airline'), platform: get('bk-platform'),
        outbound_dep: get('bk-odep'), outbound_arr: get('bk-oarr'),
        inbound_dep: get('bk-idep'), inbound_arr: get('bk-iarr'),
      };
      const price = get('bk-price');
      if (price) payload.booked_flight_twd = Number(price);
      closeModal(true);
      try {
        await fetch(`${API}/api/trips/${encodeURIComponent(currentTrip.trip.id)}`, {
          method: 'PATCH', headers: { 'content-type': 'application/json' },
          body: JSON.stringify(payload),
        });
        toast('已標記為已訂，行前清單同步更新', 'success');
        openTrip(currentTrip.trip.id);
      } catch (e) { toast(`存不進去：${e.message}`, 'error'); }
    },
  });
}

async function snapshotTrip() {
  try {
    await planPost(`/api/trips/${encodeURIComponent(currentTrip.trip.id)}/snapshot`, {});
    toast('已記錄目前成本。下次再記一筆，就能看出整趟是變便宜還是變貴。', 'success');
    openTrip(currentTrip.trip.id);
  } catch (e) { toast(`記錄失敗：${e.message}`, 'error'); }
}

/* ---------- 從一張機票直接去排行程 ----------
   使用者的話：「就不要自己跑到這個頁面設定地點跟日期」。他手上已經有一張選好的
   機票 —— 目的地、去程日、回程日、幾個人全部在那一列上，要他再打一次是把系統
   已經知道的事情推回去給他做，而且他打錯了系統也不會知道。

   `POST /api/trips/from-tracked/{id}` 本來就是冪等的：同一張機票按第二次會拿到
   同一趟旅程，不會長出第二份（重複的旅程正是上一輪那個空行程的來源）。

   **這顆按鈕不會自己開始排。** 它把人送到「幫我排」前面 —— 排一次要幾十次
   Google 查詢，那個錢要由按下去的人決定花，不是由一次導覽順手花掉。 */

async function planItineraryForFlight(flightId, event) {
  if (event) event.stopPropagation();
  try {
    const trip = await planPost(
      `/api/trips/from-tracked/${encodeURIComponent(flightId)}`, {});
    if (typeof closeDrawer === 'function') closeDrawer();
    // 直接開在「行程」視圖 —— 讓那顆「幫我排」就在眼前，不用自己找。
    await openTrip(trip.id, 'itinerary');
    toast(`已經開好「${trip.name}」的旅程 —— 按下面的「幫我排」就會排當地行程`,
          'success');
  } catch (e) {
    toast(`建立旅程失敗：${e.message}`, 'error');
  }
}

/* ---------- 改名稱 ----------
   建立旅程時的名字是自動生成的（「台北 → 大阪」），而同一個目的地排兩趟的時候
   兩張卡片長得一模一樣 —— 使用者要分得出「爸媽那趟」跟「我們自己那趟」。
   後端早就收 `PATCH {name}`，缺的一直只是一個輸入框。 */

function startRenameTrip() {
  const host = document.getElementById('trip-title');
  if (!host || host.querySelector('input')) return;      // 已經在改了
  const current = currentTrip.trip.name || '';
  host.innerHTML = '<input id="trip-title-input" class="trip-title-input" maxlength="80">';
  const input = document.getElementById('trip-title-input');
  // 值用 property 設，不寫進 HTML 屬性裡 —— `escapeHtml` 不會跳脫雙引號
  // （它走 textContent → innerHTML），而旅程名稱是使用者自己打的字。
  input.value = current;
  input.focus();
  input.select();
  // Enter 存、Esc 取消、點到別的地方也存 —— 一個要按「儲存」才算數的輸入框，
  // 使用者改完直接走掉的時候會以為改好了。
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { e.preventDefault(); input.blur(); }
    if (e.key === 'Escape') { input.dataset.cancelled = '1'; input.blur(); }
  });
  input.addEventListener('blur', () => finishRenameTrip(input));
}

async function finishRenameTrip(input) {
  const host = document.getElementById('trip-title');
  const previous = currentTrip.trip.name || '';
  const name = (input.value || '').trim();
  // 取消、沒改、或改成空的 —— 都是「不要動」。空字串不是「清空名字」：
  // 一趟沒有名字的旅程在清單上是一張空白卡片。
  if (input.dataset.cancelled || !name || name === previous) {
    if (host) host.textContent = previous;
    return;
  }
  if (host) host.textContent = name;                     // 先畫，不要等往返
  try {
    const updated = await planPatch(
      `/api/trips/${encodeURIComponent(currentTrip.trip.id)}`, { name });
    currentTrip.trip.name = updated.name || name;
    if (host) host.textContent = currentTrip.trip.name;
    const navTitle = document.querySelector('.fc-active-trip-title');
    if (navTitle) navTitle.textContent = currentTrip.trip.name;
    toast('名稱改好了', 'success');
    loadTrips();                                         // 清單上的卡片也要跟著換
    if (window.Workbench && typeof Workbench.reloadHome === 'function') Workbench.reloadHome();
  } catch (e) {
    // 存不進去就把畫面改回去。留著新名字會讓使用者以為存好了，
    // 然後在下一次重新整理的時候發現它變回來了。
    if (host) host.textContent = previous;
    toast(`改名稱失敗：${e.message}`, 'error');
  }
}

async function deleteTrip() {
  const t = currentTrip.trip;
  const ok = await confirmModal('刪除這趟旅程？',
    `${t.name}，連同 ${currentTrip.checklist.length} 個待辦、成本紀錄與整份當地行程`
    + `一起刪掉，無法復原。`);
  if (!ok) return;
  await fetch(`${API}/api/trips/${encodeURIComponent(t.id)}`, { method: 'DELETE' });
  toast('已刪除', 'success');
  closeTrip();
}

/* 從清單直接刪：不用先點進詳情頁。event 要擋下來，不然冒泡到卡片會順便打開它。 */
async function deleteTripFromList(event, tripId) {
  event.stopPropagation();
  const t = tripListCache.find(x => x.id === tripId);
  const ok = await confirmModal('刪除這趟旅程？',
    `${t ? t.name : '這趟旅程'}，連同待辦、成本紀錄與整份當地行程一起刪掉，無法復原。`);
  if (!ok) return;
  try {
    await fetch(`${API}/api/trips/${encodeURIComponent(tripId)}`, { method: 'DELETE' });
    toast('已刪除', 'success');
    loadTrips();
    if (window.Workbench && typeof Workbench.reloadHome === 'function') Workbench.reloadHome();
  } catch (e) { toast(`刪除失敗：${e.message}`, 'error'); }
}

/* ---------- 訂票前檢查 ---------- */

async function runTripPreflight() {
  const t = currentTrip.trip;
  const host = document.getElementById('trip-preflight');
  host.style.display = '';
  host.innerHTML = '<div class="plan-empty"><span class="spinner"></span> 檢查中…</div>';
  try {
    const data = await planPost('/api/preflight', {
      origin: t.origin, destination: t.destination,
      depart: t.depart_date, return_date: t.return_date,
      airline: t.airline, adults: t.adults,
    });
    host.innerHTML = preflightHtml(data);
    host.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  } catch (e) {
    host.innerHTML = `<div class="notice error">${escapeHtml(e.message)}</div>`;
  }
}

function preflightHtml(data) {
  const dots = { warn: '🔴', caution: '🟡', info: '🔵' };
  return `
    <div class="panel-title-row"><div>
      <div class="panel-title">訂票前檢查</div>
      <div class="panel-sub">${escapeHtml(data.note)}</div></div></div>
    <div class="pf-verdict ${data.verdict.tone}">
      <div class="t">${escapeHtml(data.verdict.title)}</div>
      <div class="d">${escapeHtml(data.verdict.detail)}</div>
    </div>
    ${data.items.map(i => `
      <div class="pf-item ${i.level}">
        <div class="dot">${dots[i.level]}</div>
        <div>
          <div class="t">${escapeHtml(i.title)}</div>
          <div class="d">${escapeHtml(i.detail || '')}</div>
          ${i.action ? `<div class="a">→ ${escapeHtml(i.action)}</div>` : ''}
          ${i.source ? `<div class="src">出處：${escapeHtml(i.source)}</div>` : ''}
        </div>
      </div>`).join('')}`;
}

async function fetchClimate(cityCode) {
  toast('正在抓歷史氣候，約需十幾秒…', 'info');
  try {
    await planPost(`/api/climate/${encodeURIComponent(cityCode)}/fetch`, {});
    toast('抓好了', 'success');
    if (currentTrip) openTrip(currentTrip.trip.id);
  } catch (e) { toast(`抓不到：${e.message}`, 'error'); }
}

/* ---------- 新增旅程 ----------
   以前在清單最底下一張表格，目的地要自己打三碼機場代碼。現在是頁首按鈕開一個
   對話框：目的地打中文城市名稱就有建議（機場表本來就有中文名），錯誤寫在出錯的
   那一格下面，建好直接開到那一趟的總覽 —— 總覽的「下一步」會接著說要填什麼。 */

let _airportLabels = null;

async function tripAirportLabels() {
  if (_airportLabels) return _airportLabels;
  try {
    const data = await planGet('/api/airports');
    _airportLabels = data.labels || {};
  } catch (_) {
    _airportLabels = {};
  }
  return _airportLabels;
}

/* 「維也納（VIE）」「VIE」「維也納」都要認得。對不到就回 null，不猜。 */
function tripParseAirport(raw, labels) {
  const text = (raw || '').trim();
  if (!text) return null;
  const m = text.match(/[（(]\s*([A-Za-z]{3})\s*[)）]/);
  if (m) return m[1].toUpperCase();
  if (/^[A-Za-z]{3}$/.test(text)) return text.toUpperCase();
  const exact = Object.entries(labels).find(([, name]) => name === text);
  if (exact) return exact[0];
  const partial = Object.entries(labels).filter(([, name]) => name.includes(text));
  return partial.length === 1 ? partial[0][0] : null;
}

function tripFieldError(id, message) {
  const el = document.getElementById(`${id}-err`);
  if (el) el.textContent = message || '';
  const input = document.getElementById(id);
  if (input) input.setAttribute('aria-invalid', message ? 'true' : 'false');
  return !message;
}

async function openNewTripModal() {
  const labels = await tripAirportLabels();
  const options = Object.entries(labels)
    .sort((a, b) => a[1].localeCompare(b[1], 'zh-Hant'))
    .map(([code, name]) => `<option value="${escapeHtml(name)}（${code}）"></option>`).join('');
  const field = (id, label, input, hint = '') => `
    <div class="nt-field">
      <label for="${id}">${label}</label>
      ${input}
      ${hint ? `<div class="nt-hint">${hint}</div>` : ''}
      <div class="nt-err" id="${id}-err" role="alert"></div>
    </div>`;
  const pending = openModal({
    title: '新增旅程',
    bodyHtml: `<form class="nt-form" onsubmit="event.preventDefault()">
      ${field('nt-origin', '出發地', `<input id="nt-origin" list="nt-airports" value="${escapeHtml(CONFIG.home_origin)}" aria-describedby="nt-origin-err">`)}
      ${field('nt-dest', '目的地', `<input id="nt-dest" list="nt-airports" autocomplete="off"
        placeholder="城市或機場代碼" aria-describedby="nt-dest-err">
        <datalist id="nt-airports">${options}</datalist>`, '')}
      <div class="nt-row">
        ${field('nt-depart', '出發', '<input id="nt-depart" type="date" aria-describedby="nt-depart-err">')}
        ${field('nt-return', '回程', '<input id="nt-return" type="date" aria-describedby="nt-return-err">')}
      </div>
      <div class="nt-row">
        ${field('nt-adults', '幾個人', '<input id="nt-adults" type="number" min="1" max="12" value="2" inputmode="numeric">')}
        ${field('nt-rooms', '幾間房', '<input id="nt-rooms" type="number" min="1" max="12" value="1" inputmode="numeric">')}
      </div>
      <div class="nt-row">
        ${field('nt-name', '名稱（選填）', '<input id="nt-name" maxlength="80" placeholder="例：關西賞櫻">')}
      </div>
    </form><p id="nt-save-error" role="alert"></p><p id="nt-saving" role="status" hidden>正在建立旅程…</p>`,
    confirmLabel: '建立旅程',
    onConfirm: async () => {
      const origin = tripParseAirport(document.getElementById('nt-origin').value, labels);
      const rooms = Number(document.getElementById('nt-rooms').value);
      const dest = tripParseAirport(document.getElementById('nt-dest').value, labels);
      const depart = document.getElementById('nt-depart').value;
      const back = document.getElementById('nt-return').value;
      const adults = Number(document.getElementById('nt-adults').value);
      const valid = [
        tripFieldError('nt-origin', origin ? '' : '請選擇有效的出發地。'),
        tripFieldError('nt-rooms', Number.isInteger(rooms) && rooms >= 1 && rooms <= 12 ? '' : '房間數請填 1 到 12 的整數。'),
        tripFieldError('nt-dest', dest ? '' : '找不到這個目的地。從建議清單選一個，或打三碼機場代碼。'),
        tripFieldError('nt-depart', depart ? '' : '要有出發日期。'),
        tripFieldError('nt-return', back && depart && back < depart ? '回程不能早於出發。' : ''),
        tripFieldError('nt-adults', Number.isInteger(adults) && adults >= 1 && adults <= 12 ? '' : '人數要在 1 到 12 之間。'),
      ].every(Boolean);
      if (!valid) {
        const first = document.querySelector('.nt-form [aria-invalid="true"]');
        if (first) first.focus();
        return;
      }
      const confirm = document.querySelector('[data-modal="confirm"]');
      const cancel = document.querySelector('[data-modal="cancel"]');
      if (confirm.disabled) return;
      const payload = {
        origin, destination: dest, depart_date: depart, return_date: back || null, adults, rooms,
        name: document.getElementById('nt-name').value.trim() || null,
      };
      confirm.disabled = true; cancel.disabled = true;
      modalHost().setAttribute('aria-busy','true');
      document.getElementById('nt-save-error').textContent = '';
      document.getElementById('nt-saving').hidden = false;
      try {
        const trip = await planPost('/api/trips', payload);
        modalHost().removeAttribute('aria-busy');
        closeModal({createdTrip:trip});
      } catch (error) {
        document.getElementById('nt-save-error').textContent = `建立失敗：${error.message}。資料已保留，可以再試一次。`;
      } finally {
        modalHost().removeAttribute('aria-busy');
        confirm.disabled = false; cancel.disabled = false;
        if (document.getElementById('nt-saving')) document.getElementById('nt-saving').hidden = true;
      }
    },
  });
  // 跟其他日期區間同一個行為：回程不能早於出發，挪動出發日時回程跟著挪。
  setupDateRangePair('nt-depart', 'nt-return');
  const body = await pending;
  if (!body) return;
  const trip = body.createdTrip;
  toast(`「${trip.name}」已建立。`, 'success');
  await openTrip(trip.id, 'overview');
}

/* 舊的頁尾表單已經拿掉；保留名字給可能還在呼叫它的地方。 */
function addManualTrip() { openNewTripModal(); }

/* ---------- M2F: 憑證解析、社群匯入、護航建議、航班動態、旅伴分享、回憶覆盤 ---------- */

const MAX_INTAKE_CLIENT_BYTES = 10 * 1024 * 1024;
let _lastIntakeDraft = null;

function _readFileAsBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const res = String(reader.result || '');
      resolve(res.includes(',') ? res.split(',')[1] : res);
    };
    reader.onerror = () => reject(new Error('讀取檔案失敗'));
    reader.readAsDataURL(file);
  });
}

async function openIntakeModal() {
  if (!currentTrip || !currentTrip.trip) return;
  const tripId = currentTrip.trip.id;
  _lastIntakeDraft = null;
  openModal({
    title: '匯入收據／確認信草稿',
    bodyHtml: `
      <div class="bk-form">
        <div style="font-size:12px;color:var(--muted);margin-bottom:8px">
          支援收據照片（JPG/PNG/WebP）、電子機票或訂房確認信（.eml / .html / .pdf / 純文字），上限 10 MB。解析後先產生草稿，確認無誤才寫入。
        </div>
        <label class="bk-field">選擇檔案（選填）
          <input id="in-file" type="file" accept="image/*,.eml,.html,.htm,.pdf,.txt">
        </label>
        <label class="bk-field">或直接貼上確認信／收據文字
          <textarea id="in-text" rows="5" placeholder="例：Booking.com 確認碼 ABC123，入住 2027-01-15，退房 2027-01-18，NT$12,000..."></textarea>
        </label>
        <div style="display:flex;gap:8px;align-items:center">
          <button type="button" class="btn btn-ghost btn-sm" onclick="runIntakeParse()">解析成草稿</button>
          <span id="in-parse-status" class="ts-small ts-muted"></span>
        </div>
        <div id="in-draft-box" style="margin-top:10px"></div>
      </div>`,
    confirmLabel: '確認寫入草稿',
    onConfirm: async () => {
      if (!_lastIntakeDraft) {
        toast('請先按「解析成草稿」', 'info');
        return;
      }
      const kindEl = document.getElementById('in-draft-kind');
      const fieldsEl = document.getElementById('in-draft-fields');
      let parsedFields = _lastIntakeDraft.fields || {};
      if (fieldsEl && fieldsEl.value.trim()) {
        try {
          parsedFields = JSON.parse(fieldsEl.value);
        } catch (e) {
          toast(`欄位 JSON 格式有誤：${e.message}`, 'error');
          return;
        }
      }
      const kind = kindEl ? kindEl.value : _lastIntakeDraft.kind;
      try {
        await planPost(`/api/trips/${encodeURIComponent(tripId)}/intake/commit`, {
          kind,
          fields: parsedFields,
        });
        closeModal(true);
        toast('已確認寫入旅程', 'success');
        openTrip(tripId);
      } catch (e) {
        toast(`寫入失敗：${e.message}`, 'error');
      }
    },
  });
}

async function runIntakeParse() {
  if (!currentTrip || !currentTrip.trip) return;
  const tripId = currentTrip.trip.id;
  const fileInput = document.getElementById('in-file');
  const textInput = document.getElementById('in-text');
  const statusEl = document.getElementById('in-parse-status');
  const box = document.getElementById('in-draft-box');
  const file = fileInput && fileInput.files && fileInput.files[0];
  const rawText = textInput ? textInput.value.trim() : '';

  if (!file && !rawText) {
    toast('請先選擇檔案或貼上文字', 'info');
    return;
  }
  if (file && file.size > MAX_INTAKE_CLIENT_BYTES) {
    toast('檔案超過 10 MB 上限', 'error');
    return;
  }

  if (statusEl) statusEl.textContent = '解析中…';
  try {
    const payload = { raw_text: rawText || null };
    if (file) {
      payload.filename = file.name;
      payload.content_type = file.type || null;
      payload.content_base64 = await _readFileAsBase64(file);
    }
    const draft = await planPost(`/api/trips/${encodeURIComponent(tripId)}/intake/parse`, payload);
    _lastIntakeDraft = draft;
    if (statusEl) statusEl.textContent = `信心度 ${Math.round((draft.confidence || 0) * 100)}%（尚未寫入）`;
    const warns = (draft.warnings || []).map(w => `<div class="ts-risk">${escapeHtml(w)}</div>`).join('');
    box.innerHTML = `
      ${warns}
      <label class="bk-field">識別類型
        <select id="in-draft-kind">
          ${['expense', 'stay', 'flight', 'reservation'].map(k =>
            `<option value="${k}" ${draft.kind === k ? 'selected' : ''}>${k}</option>`
          ).join('')}
        </select>
      </label>
      <label class="bk-field">草稿欄位（可微調後按「確認寫入草稿」）
        <textarea id="in-draft-fields" rows="6">${escapeHtml(JSON.stringify(draft.fields || {}, null, 2))}</textarea>
      </label>`;
  } catch (e) {
    if (statusEl) statusEl.textContent = '';
    box.innerHTML = `<div class="notice error">${escapeHtml(e.message)}</div>`;
  }
}

async function openExtractPlacesModal() {
  if (!currentTrip || !currentTrip.trip) return;
  const tripId = currentTrip.trip.id;
  openModal({
    title: '從貼文／網址擷取景點進候選池',
    bodyHtml: `
      <div class="bk-form">
        <label class="bk-field">貼上部落格／IG／Threads 網址或文章文字
          <textarea id="ep-input" rows="5" placeholder="貼上攻略網址或直接貼上推薦清單文字…"></textarea>
        </label>
        <div id="ep-result"></div>
      </div>`,
    confirmLabel: '擷取並驗證',
    onConfirm: async () => {
      const val = (document.getElementById('ep-input')?.value || '').trim();
      const resBox = document.getElementById('ep-result');
      if (!val) { toast('請貼上網址或文章內容', 'info'); return; }
      if (resBox) resBox.innerHTML = '<div class="plan-empty"><span class="spinner"></span> 擷取與驗證地點中…</div>';
      try {
        const res = await planPost(`/api/trips/${encodeURIComponent(tripId)}/extract-places`, {
          url_or_text: val,
          import_to_candidates: true,
        });
        const added = res.added || [];
        const unv = res.unverified || [];
        const warns = (res.warnings || []).map(w => `<div class="ts-small ts-muted">${escapeHtml(w)}</div>`).join('');
        if (resBox) {
          resBox.innerHTML = `
            <div style="margin-top:8px">
              <strong>已加入候選池 ${added.length} 筆</strong>（查無或略過 ${unv.length} 筆）
              ${warns}
            </div>`;
        }
        toast(`已擷取並匯入 ${added.length} 個地點到候選池`, added.length ? 'success' : 'info');
        if (typeof loadItinerary === 'function') loadItinerary(tripId).catch(() => {});
        if (added.length) closeModal(true);
      } catch (e) {
        if (resBox) resBox.innerHTML = `<div class="notice error">${escapeHtml(e.message)}</div>`;
      }
    },
  });
}

async function checkTripFlightStatus() {
  if (!currentTrip || !currentTrip.trip) return;
  const t = currentTrip.trip;
  const flightNo = await promptModal('查詢即時航班動態', {
    placeholder: '輸入航班代號（例：CI156、BR132）',
    defaultValue: '',
  });
  if (flightNo === null) return;
  try {
    const q = new URLSearchParams();
    if (flightNo.trim()) q.set('flight_number', flightNo.trim());
    if (t.depart_date) q.set('flight_date', t.depart_date);
    const data = await planGet(`/api/trips/${encodeURIComponent(t.id)}/flight-status?${q.toString()}`);
    if (!data.available) {
      toast(data.reason || '目前無法取得即時航班動態', 'info');
      return;
    }
    const delayTxt = data.dep_delay_min ? `延誤 ${data.dep_delay_min} 分鐘` : '準點';
    const gateTxt = [data.terminal ? `航廈 ${data.terminal}` : '', data.gate ? `登機門 ${data.gate}` : ''].filter(Boolean).join(' · ');
    const preview = data.day1_preview
      ? `<div class="ts-risk" style="margin-top:8px">Day 1 抵達時間窗建議由 <b>${escapeHtml(data.day1_preview.old_window_start)}</b> 延後至 <b>${escapeHtml(data.day1_preview.new_window_start)}</b></div>`
      : '';
    openModal({
      title: `航班動態｜${data.flight_number}（${data.flight_date}）`,
      bodyHtml: `
        <div>狀態：<b>${escapeHtml(data.status || '未知')}</b> · ${escapeHtml(delayTxt)}</div>
        ${gateTxt ? `<div class="ts-small ts-muted">${escapeHtml(gateTxt)}</div>` : ''}
        ${preview}`,
      confirmLabel: '知道了',
      onConfirm: () => closeModal(true),
    });
  } catch (e) {
    toast(`查詢失敗：${e.message}`, 'error');
  }
}

async function openTripShareModal() {
  if (!currentTrip || !currentTrip.trip) return;
  const tripId = currentTrip.trip.id;
  try {
    const share = await planPost(`/api/trips/${encodeURIComponent(tripId)}/share`, { ttl_days: 14 });
    const fullUrl = `${location.origin}${share.share_url}`;
    const dlUrl = `${location.origin}${share.download_url}`;
    openModal({
      title: '旅伴共編分享頁（唯讀 + 投票）',
      bodyHtml: `
        <div class="bk-form">
          <div class="ts-small ts-muted" style="margin-bottom:8px">
            已自動隱藏訂位代號 PNR、確認碼、機酒金額與花費帳本，可安心分享給旅伴查看與投票。
          </div>
          <input id="sh-url" type="text" readonly value="${escapeHtml(fullUrl)}" style="width:100%">
          <div style="display:flex;gap:8px;margin-top:10px;flex-wrap:wrap">
            <a class="btn btn-primary btn-sm" href="${escapeHtml(share.share_url)}" target="_blank" rel="noopener">開啟分享頁</a>
            <a class="btn btn-ghost btn-sm" href="${escapeHtml(dlUrl)}" download>下載離線 HTML</a>
          </div>
        </div>`,
      confirmLabel: '複製連結',
      onConfirm: async () => {
        try {
          if (navigator.clipboard) await navigator.clipboard.writeText(fullUrl);
          toast('已複製分享連結', 'success');
        } catch (_) {}
        closeModal(true);
      },
    });
  } catch (e) {
    toast(`建立分享失敗：${e.message}`, 'error');
  }
}

async function openTripRetroModal() {
  if (!currentTrip || !currentTrip.trip) return;
  const tripId = currentTrip.trip.id;
  openModal({
    title: '生成回憶日誌與花費覆盤',
    bodyHtml: `
      <div class="bk-form">
        <div class="bk-grid">
          <label class="bk-field">整體評分（1–5）
            <input id="rt-rating" type="number" min="1" max="5" value="5">
          </label>
          <label class="bk-field">行程節奏感受
            <select id="rt-pace">
              <option value="適中">適中</option>
              <option value="太趕">太趕</option>
              <option value="太鬆">太鬆</option>
            </select>
          </label>
        </div>
        <label class="bk-field">旅程心得備註（選填）
          <textarea id="rt-notes" rows="3" placeholder="例：清水寺早上八點去剛剛好，下次可以多留一點時間逛宇治。"></textarea>
        </label>
        <div id="rt-output"></div>
      </div>`,
    confirmLabel: '生成並儲存報告',
    onConfirm: async () => {
      const ratingVal = Number(document.getElementById('rt-rating')?.value || 5);
      const paceVal = document.getElementById('rt-pace')?.value || null;
      const notesVal = (document.getElementById('rt-notes')?.value || '').trim() || null;
      const out = document.getElementById('rt-output');
      try {
        const res = await planPost(`/api/trips/${encodeURIComponent(tripId)}/retrospective`, {
          rating: ratingVal,
          pace_feedback: paceVal,
          notes: notesVal,
        });
        const st = res.stats || {};
        if (out) {
          out.innerHTML = `
            <div style="margin-top:8px;padding:10px;border-radius:8px;background:var(--bg-soft, #f8fafc)">
              <div><b>已儲存覆盤報告</b> · 實花 NT$${Number(st.total_twd || 0).toLocaleString()} · 景點 ${st.visited_pois_count || 0} 處 · 餐廳 ${st.visited_meals_count || 0} 家</div>
              <div style="display:flex;gap:8px;margin-top:8px;flex-wrap:wrap">
                <a class="btn btn-primary btn-sm" href="${API}/api/trips/${encodeURIComponent(tripId)}/retrospective/export?format=html" target="_blank" rel="noopener">預覽 HTML</a>
                <a class="btn btn-ghost btn-sm" href="${API}/api/trips/${encodeURIComponent(tripId)}/retrospective/export?format=html&download=1" download>下載 HTML</a>
                <a class="btn btn-ghost btn-sm" href="${API}/api/trips/${encodeURIComponent(tripId)}/retrospective/export?format=md&download=1" download>下載 Markdown</a>
              </div>
            </div>`;
        }
        toast('回憶日誌與花費覆盤已生成', 'success');
      } catch (e) {
        if (out) out.innerHTML = `<div class="notice error">${escapeHtml(e.message)}</div>`;
      }
    },
  });
}

async function loadGuardianAlerts(tripId) {
  const host = document.getElementById('trip-guardian-host');
  if (!host) return;
  try {
    const data = await planGet(`/api/trips/${encodeURIComponent(tripId)}/guardian`);
    const list = (data.suggestions || []).filter(s => s.status === 'pending');
    if (!list.length) {
      host.innerHTML = '<div class="fc-rail-sub">目前沒有豪雨或降價重訂提醒。</div>';
      return;
    }
    host.innerHTML = list.map(s => `
      <div class="ts-risk" style="margin-bottom:8px">
        <div><strong>${escapeHtml(s.title)}</strong></div>
        <div style="display:flex;gap:6px;margin-top:6px">
          <button type="button" class="btn btn-primary btn-sm" onclick="applyGuardianSuggestion(${s.id})">套用備案</button>
          <button type="button" class="btn btn-ghost btn-sm" onclick="dismissGuardianSuggestion(${s.id})">略過</button>
        </div>
      </div>`).join('');
  } catch (_) {
    host.innerHTML = '<div class="fc-rail-sub">無法讀取護航狀態。</div>';
  }
}

async function applyGuardianSuggestion(suggestionId) {
  if (!currentTrip || !currentTrip.trip) return;
  const tripId = currentTrip.trip.id;
  try {
    await planPost(`/api/trips/${encodeURIComponent(tripId)}/guardian/${suggestionId}/apply`, {});
    toast('已套用護航建議（已建立版本快照可隨時還原）', 'success');
    openTrip(tripId);
  } catch (e) {
    toast(`套用失敗：${e.message}`, 'error');
  }
}

async function dismissGuardianSuggestion(suggestionId) {
  if (!currentTrip || !currentTrip.trip) return;
  const tripId = currentTrip.trip.id;
  try {
    await planPost(`/api/trips/${encodeURIComponent(tripId)}/guardian/${suggestionId}/dismiss`, {});
    toast('已略過這項提醒', 'info');
    loadGuardianAlerts(tripId);
  } catch (e) {
    toast(`操作失敗：${e.message}`, 'error');
  }
}
