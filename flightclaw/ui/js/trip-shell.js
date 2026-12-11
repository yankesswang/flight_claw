/* 旅程詳情頁的骨架：頁首、分頁列、五個視圖。
 *
 * 以前整趟旅程是一條捲軸：住宿 → 十六天行程 → 清單 → 成本 → 帳本。一趟東歐行
 * 量出來是 58,810px 高，帳本在第 56,760px —— 旅途中要記一筆拉麵，得先捲過八十
 * 三張景點卡。資訊都在，只是沒有人找得到。
 *
 * 現在照「使用者這一刻在問什麼」拆成五個視圖，一次只看一個：
 *
 *   總覽  這趟現在怎樣、下一步是什麼（每張卡片都能點進對應的視圖）
 *   行程  每天去哪
 *   訂位  航班、住宿、其他訂位 —— 編輯訂好的東西都在這裡
 *   花費  實花、預估、分帳；頂端可以直接記一筆
 *   準備  行前清單、天氣、當地活動
 *
 * 目前在哪個視圖寫進網址（#/trip/<id>/<view>），重新整理、分享連結、瀏覽器的
 * 返回鍵都照預期運作。
 */

const TRIP_VIEWS = [
  { key: 'overview',  label: '總覽', icon: 'layout' },
  { key: 'bookings',  label: '機票住宿', icon: 'hotel' },
  { key: 'itinerary', label: '每日行程', icon: 'route' },
  { key: 'money',     label: '旅費', icon: 'wallet' },
  { key: 'prep',      label: '行前準備', icon: 'listCheck' },
];
const TRIP_VIEW_KEYS = TRIP_VIEWS.map(v => v.key);

const TRIP_VIEW_GUIDANCE = {
  overview:  { label: '旅程總覽', direct: '查看缺口與下一步', agent: '幫我檢查這趟旅程還缺什麼，依優先順序列出下一步。' },
  itinerary: { label: '每日行程', direct: '點鉛筆、拖曳或新增地點', agent: '請檢查這趟旅程的每日動線，提出可以直接套用的調整建議。' },
  bookings:  { label: '機票與住宿', direct: '直接新增或編輯訂位', agent: '請檢查這趟旅程的機票、住宿與訂位是否有缺漏。' },
  money:     { label: '旅費管理', direct: '記帳、調整預算與分帳', agent: '請整理這趟旅程的預算與花費，指出超支或尚未估價的項目。' },
  prep:      { label: '行前準備', direct: '勾選、補充或刪除待辦', agent: '請依照目的地與出發日期，補齊這趟旅程的行前準備清單。' },
};

let _tripView = 'overview';
let _tripItinLoadedFor = null;
let _tripOverviewPlan = null;   // 總覽用的行程摘要（跟行程視圖分開載，互不干擾）

/* ---------- 路由 ---------- */

function tripRouteFromHash() {
  const m = (location.hash || '').match(/^#\/trip\/([^/]+)(?:\/([a-z]+))?/);
  if (!m) return null;
  const view = TRIP_VIEW_KEYS.includes(m[2]) ? m[2] : 'overview';
  return { id: decodeURIComponent(m[1]), view };
}

function tripSetHash(tripId, view, push) {
  const hash = `#/trip/${encodeURIComponent(tripId)}/${view}`;
  if (location.hash === hash) return;
  const url = `${location.pathname}${location.search}${hash}`;
  if (push) history.pushState({ trip: tripId, view }, '', url);
  else history.replaceState({ trip: tripId, view }, '', url);
}

function tripClearHash() {
  if (!location.hash.startsWith('#/trip/')) return;
  history.pushState({}, '', `${location.pathname}${location.search}`);
}

window.addEventListener('popstate', () => {
  const route = tripRouteFromHash();
  if (route) {
    if (currentTrip && currentTrip.trip.id === route.id) switchTripView(route.view, { push: false });
    else openTrip(route.id, route.view, { push: false });
  } else if (document.getElementById('trips-detail')?.style.display !== 'none' && currentTrip) {
    closeTrip({ push: false });
  }
});

function tripBootFromHash() {
  const route = tripRouteFromHash();
  if (!route) return;
  // 等其他開機程序都跑完再開：boot.js 會先切到「今日機會」，nav-groups.js 的導覽
  // 包裝也是在 DOMContentLoaded 才裝上。太早打開的話，頁面對了、頂端導覽卻沒亮。
  setTimeout(() => openTrip(route.id, route.view, { push: false }), 0);
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', tripBootFromHash);
} else {
  tripBootFromHash();
}

/* ---------- 小工具 ---------- */

/* 本機日曆上的今天。toISOString() 是 UTC —— 台北早上八點前它還停在昨天。 */
function tsTodayIso() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

function tsShortDate(iso) {
  return iso ? escapeHtml(String(iso).slice(5, 10).replace('-', '/')) : '';
}

function tsTime(value) {
  return value && value.length >= 16 ? escapeHtml(value.slice(11, 16)) : '';
}

function tsCompactMoney(twd) {
  if (twd == null) return '';
  if (twd >= 10000) return `NT$${(twd / 1000).toFixed(twd >= 100000 ? 0 : 1)}k`;
  return `NT$${Math.round(twd).toLocaleString()}`;
}

/* 住宿一段一個顏色。用色調而不是飽和色塊：上面要放字，而且顏色不是唯一線索
 *（每一段都寫著城市名）。 */
const TS_STAY_TONES = ['blue', 'gold', 'green', 'violet', 'teal'];

function tsStayCity(name) {
  const s = String(name || '');
  if (s.includes('住宿')) return s.split('住宿')[0].trim() || s;
  return s.split(/[｜|（(]/)[0].trim() || s;
}

/* 住宿夜晚條：一晚一格，同一間連在一起。一眼看出「住哪、住幾晚、哪幾晚沒著落」。 */
function tsNightStripHtml(trip, stays, { compact = false } = {}) {
  if (!trip.depart_date || !trip.return_date) return '';
  const start = new Date(`${trip.depart_date}T00:00:00`);
  const end = new Date(`${trip.return_date}T00:00:00`);
  const nights = Math.round((end - start) / 86400000);
  if (!(nights > 0) || nights > 120) return '';
  const toneOf = new Map();
  stays.forEach((s, i) => toneOf.set(s.id, TS_STAY_TONES[i % TS_STAY_TONES.length]));
  const segments = [];
  for (let i = 0; i < nights; i += 1) {
    const d = new Date(start.getTime() + i * 86400000);
    const iso = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
    const stay = stays.find(s => s.checkin_date <= iso && iso < s.checkout_date) || null;
    const last = segments[segments.length - 1];
    if (last && last.stay === stay) last.nights += 1;
    else segments.push({ stay, nights: 1, from: iso });
  }
  return `<div class="ts-nights ${compact ? 'compact' : ''}" role="list" aria-label="每晚住哪裡">
    ${segments.map(seg => {
      // 一段都還沒登記：那只是還沒填，不是漏訂 —— 用中性色。已經登記了一部分、
      // 中間空出來的那幾晚才是真的缺口，那才用紅色斜紋。
      const label = seg.stay ? tsStayCity(seg.stay.name) : stays.length ? '還沒訂' : '還沒登記住宿';
      const tone = seg.stay ? toneOf.get(seg.stay.id) : stays.length ? 'gap' : 'none';
      return `<div class="ts-night tone-${tone}" role="listitem" style="flex:${seg.nights}"
        title="${escapeHtml(`${tsShortDate(seg.from)} 起 ${seg.nights} 晚：${seg.stay ? seg.stay.name : '還沒有住宿'}`)}">
        <span class="ts-night-name">${escapeHtml(label)}</span>
        <span class="ts-night-n">${seg.nights} 晚</span>
      </div>`;
    }).join('')}
  </div>`;
}

function tsCard({ title, view, action, body, wide = false, cls = '' }) {
  const link = view ? `<button type="button" class="ts-card-link"
      onclick="switchTripView('${view}')">${escapeHtml(action || '查看')}${icon('chevronRight', { size: 14 })}</button>` : '';
  return `<section class="ts-card ${wide ? 'wide' : ''} ${cls}">
    <div class="ts-card-head"><h3>${title}</h3>${link}</div>
    ${body}
  </section>`;
}

/* ---------- 頁首與分頁列 ---------- */

function tsHeroHtml(data) {
  const t = data.trip;
  const phaseLabel = { planning: '規劃中', booked: '已訂', travelling: '旅行中', done: '已結束' }[t.phase] || t.status;
  const primary = t.status !== 'booked'
    ? `<button class="btn btn-ghost btn-sm" onclick="openBookedForm()">${icon('check', { size: 15 })}標記為已訂</button>`
    : t.phase === 'travelling'
      ? `<button class="btn btn-primary btn-sm" onclick="tsQuickExpense()">${icon('plus', { size: 15 })}記一筆</button>`
      : '';
  return `
    <div class="ts-hero">
      <button type="button" class="ts-back" onclick="closeTrip()">${icon('arrowLeft', { size: 15 })}我的旅程</button>
      <div class="ts-hero-row">
        <div class="ts-hero-main">
          <div class="ts-eyebrow">
            <span class="ts-phase phase-${escapeHtml(t.phase)}">${escapeHtml(phaseLabel)}</span>
            <span>${escapeHtml(t.countdown || '')}</span>
          </div>
          <div class="trip-title-row">
            <h1 class="ts-title" id="trip-title">${escapeHtml(t.name)}</h1>
            <button class="ts-icon-btn trip-rename" onclick="startRenameTrip()" title="改名稱"
              aria-label="改名稱">${icon('pencil', { size: 15 })}</button>
          </div>
          <div class="ja-trip-facts"><div><span>旅行日期</span><strong>${escapeHtml(t.depart_date)}${t.return_date ? ` — ${escapeHtml(t.return_date)}` : ''}</strong></div><div><span>同行</span><strong>${t.adults} 人${t.nights ? ` · ${t.nights} 晚` : ''}</strong></div></div>
        </div>
        <div class="ts-hero-actions">
          ${primary}
          <button class="btn btn-ghost btn-sm" onclick="openCalendarExport()">${icon('calendar', { size: 15 })}行事曆</button>
          <details class="ts-more">
            <summary class="btn btn-ghost btn-sm" aria-label="更多動作">${icon('more', { size: 16 })}</summary>
            <div class="ts-more-menu" role="menu">
              <button type="button" role="menuitem" onclick="tsCloseMenus();openBookedForm()">${icon('plane', { size: 15 })}編輯航班與訂位代號</button>
              <button type="button" role="menuitem" onclick="tsCloseMenus();switchTripView('prep');runTripPreflight()">${icon('check', { size: 15 })}訂票前檢查</button>
              <button type="button" role="menuitem" onclick="tsCloseMenus();snapshotTrip()">${icon('chart', { size: 15 })}記錄目前成本</button>
              <hr>
              <button type="button" role="menuitem" class="danger" onclick="tsCloseMenus();deleteTrip()">${icon('trash', { size: 15 })}刪除這趟旅程</button>
            </div>
          </details>
        </div>
      </div>
    </div>`;
}

/* 分頁列的方向鍵：WAI-ARIA tablist 的標準行為，左右切換、Home/End 到頭尾。 */
document.addEventListener('keydown', (e) => {
  const tab = e.target.closest && e.target.closest('.ts-tabs [role="tab"]');
  if (!tab) return;
  const keys = { ArrowDown: 1, ArrowUp: -1, ArrowRight: 1, ArrowLeft: -1, Home: 'first', End: 'last' };
  if (!(e.key in keys)) return;
  e.preventDefault();
  const i = TRIP_VIEW_KEYS.indexOf(_tripView);
  const step = keys[e.key];
  const next = step === 'first' ? 0 : step === 'last' ? TRIP_VIEW_KEYS.length - 1
    : (i + step + TRIP_VIEW_KEYS.length) % TRIP_VIEW_KEYS.length;
  switchTripView(TRIP_VIEW_KEYS[next]);
  const el = document.getElementById(`ts-tab-${TRIP_VIEW_KEYS[next]}`);
  if (el) el.focus();
});

function tsCloseMenus() {
  document.querySelectorAll('.ts-more[open]').forEach(d => d.removeAttribute('open'));
}
document.addEventListener('click', (e) => {
  if (!e.target.closest('.ts-more')) tsCloseMenus();
});

function tsTabsHtml(data) {
  const l = data.ledger || {};
  const s = data.checklist_summary || {};
  const badge = {
    itinerary: data.trip.nights != null ? `${data.trip.nights + 1} 天` : '',
    bookings: `${(data.stays || []).length + (data.reservations || []).length}`,
    money: l.total_twd ? tsCompactMoney(l.total_twd) : '',
    prep: s.total ? `${s.done}/${s.total}` : '',
  };
  return `<nav class="ts-tabs" role="tablist" aria-label="旅程內容">
    ${TRIP_VIEWS.map(v => `
      <button type="button" role="tab" id="ts-tab-${v.key}" aria-controls="ts-view-${v.key}"
        aria-selected="${v.key === _tripView}" tabindex="${v.key === _tripView ? 0 : -1}"
        class="${v.key === _tripView ? 'active' : ''}"
        onclick="switchTripView('${v.key}')">
        ${icon(v.icon, { size: 16 })}<span>${v.label}</span>
        ${badge[v.key] ? `<small>${escapeHtml(badge[v.key])}</small>` : ''}
        ${v.key === 'prep' && s.overdue ? '<i class="ts-dot" aria-label="有逾期"></i>' : ''}
      </button>`).join('')}
  </nav>`;
}

function tsWorkspaceBarHtml(view) {
  const item = TRIP_VIEW_GUIDANCE[view] || TRIP_VIEW_GUIDANCE.overview;
  return `<div class="ts-workspace-bar" aria-label="目前工作區與編輯方式">
    <div class="ts-workspace-copy">
      <span class="ts-workspace-k">目前工作區</span>
      <strong id="ts-workspace-label">${escapeHtml(item.label)}</strong>
      <span id="ts-workspace-direct">${escapeHtml(item.direct)}</span>
    </div>
    <button type="button" class="btn ts-agent-btn" onclick="openTripAgent()">
      ${icon('route', { size: 15 })}請 Agent 協助
    </button>
  </div>`;
}

function tsUpdateWorkspaceBar(view) {
  const item = TRIP_VIEW_GUIDANCE[view] || TRIP_VIEW_GUIDANCE.overview;
  const label = document.getElementById('ts-workspace-label');
  const direct = document.getElementById('ts-workspace-direct');
  if (label) label.textContent = item.label;
  if (direct) direct.textContent = item.direct;
  if (typeof window.refreshAgentContext === 'function') window.refreshAgentContext();
}

/* ---------- 總覽 ---------- */

function tsNextHtml(data) {
  const t = data.trip;
  const l = data.ledger || {};
  if (t.phase === 'done') {
    return `<div class="ts-next">
      <div><div class="ts-next-k">這趟已經結束了</div>
        <div class="ts-next-v">實花 ${planMoney(l.total_twd || 0)}${l.planned_twd ? `，出發前預估 ${planMoney(l.planned_twd)}` : ''}</div>
        <div class="ts-next-d">還有沒記到的花費、或要跟同行的人對帳，到「花費」處理。</div></div>
      <button class="btn btn-primary btn-sm" onclick="switchTripView('money')">對帳與分帳</button>
    </div>`;
  }
  if (t.phase === 'travelling') {
    return `<div class="ts-next">
      <div><div class="ts-next-k">旅行中</div>
        <div class="ts-next-v" id="ts-today-line">今天的行程載入中…</div>
        <div class="ts-next-d">吃完、買完就記一筆，回到旅館才補通常會漏。</div></div>
      <div class="ts-next-acts">
        <button class="btn btn-primary btn-sm" onclick="tsQuickExpense()">${icon('plus', { size: 15 })}記一筆</button>
        <button class="btn btn-ghost btn-sm" onclick="tsJumpToToday()">看今天</button>
      </div>
    </div>`;
  }
  if (t.status !== 'booked') {
    return `<div class="ts-next">
      <div><div class="ts-next-k">還沒訂票</div>
        <div class="ts-next-v">${escapeHtml(t.countdown || '')}</div>
        <div class="ts-next-d">訂好之後按「標記為已訂」，填上航班時間，行前清單會跟著長出報到與住宿提醒。</div></div>
      <div class="ts-next-acts">
        <button class="btn btn-ghost btn-sm" onclick="openBookedForm()">標記為已訂</button>
        <button class="btn btn-ghost btn-sm" onclick="switchTripView('prep');runTripPreflight()">訂票前檢查</button>
      </div>
    </div>`;
  }
  const todo = (data.checklist || []).filter(c => !c.done).slice(0, 3);
  return `<div class="ts-next">
    <div><div class="ts-next-k">${escapeHtml(t.countdown || '')}</div>
      ${todo.length ? `<ul class="ts-todo">${todo.map(c => `
        <li class="${c.overdue ? 'overdue' : ''}"><span>${escapeHtml(c.label)}</span>
          <small>${c.due_date ? (c.overdue ? `逾期 ${-c.days_left} 天` : `${tsShortDate(c.due_date)} 前`) : ''}</small></li>`).join('')}
      </ul>` : '<div class="ts-next-d">行前清單都做完了。</div>'}
    </div>
    <button class="btn btn-ghost btn-sm" onclick="switchTripView('prep')">打開清單</button>
  </div>`;
}

function tsFlightRow(label, dep, arr, from, to) {
  if (!dep) {
    return `<div class="ts-flight is-blank"><span class="ts-flight-k">${label}</span>
      <button type="button" class="ts-card-link" onclick="openBookedForm()">填航班時間</button></div>`;
  }
  return `<div class="ts-flight">
    <span class="ts-flight-k">${label}</span>
    <span class="ts-flight-date">${tsShortDate(dep)}</span>
    <span class="ts-flight-route"><b>${tsTime(dep)}</b> ${escapeHtml(from)}
      <i aria-hidden="true">→</i> <b>${tsTime(arr) || '—'}</b> ${escapeHtml(to)}
      ${arr && dep && arr.slice(0, 10) !== dep.slice(0, 10) ? '<sup>+1</sup>' : ''}</span>
  </div>`;
}

function tsFlightsHtml(t) {
  const facts = [t.airline_zh || t.airline, t.pnr ? `訂位代號 ${t.pnr}` : null,
    t.outbound_terminal ? `航廈 ${t.outbound_terminal}` : null].filter(Boolean);
  return `${tsFlightRow('去程', t.outbound_dep, t.outbound_arr, t.origin, t.destination)}
    ${tsFlightRow('回程', t.inbound_dep, t.inbound_arr, t.destination, t.origin)}
    ${facts.length ? `<div class="ts-muted ts-small">${facts.map(escapeHtml).join(' · ')}</div>` : ''}`;
}

function tsOverviewHtml(data) {
  const t = data.trip;
  const next = JourneyModel.nextAction(data);
  const cov = data.stay_coverage || {};
  const ledger = data.ledger || {};
  const checks = data.checklist_summary || {};
  const rows = [
    { view: 'bookings', icon: 'plane', title: '機票與住宿', status: t.outbound_dep ? '航班已登記' : '航班尚未登記', detail: `${t.flight_id ? '機票已追蹤' : '機票尚未追蹤'} · ${t.stay_track_id ? '住宿已追蹤' : '住宿尚未追蹤'}` },
    { view: 'itinerary', icon: 'route', title: '每日行程', status: t.nights != null ? `${t.nights + 1} 天的安排` : '查看與調整', detail: '' },
    { view: 'money', icon: 'wallet', title: '旅行花費', status: `已記錄 ${planMoney(ledger.total_twd || 0)}`, detail: '' },
    { view: 'prep', icon: 'listCheck', title: '行前準備', status: `${checks.done || 0} / ${checks.total || 0} 項已完成`, detail: checks.overdue ? `${checks.overdue} 項逾期` : '' },
  ];
  return `<section class="jp-next-step"><div><h2>${escapeHtml(next.title)}</h2></div><div class="jp-next-actions"><button type="button" class="btn btn-primary" onclick="${next.track ? `TripWatches.add('${next.track}')` : `switchTripView('${next.view}')`}">${escapeHtml(next.label)} ${icon('chevronRight', { size: 16 })}</button><button type="button" class="jp-text-button" onclick="openTripAgent()">問助理</button></div></section>
    <div class="jp-trip-overview"><section><div class="jp-section-heading"><h2>旅程內容</h2></div><div class="jp-task-list">${rows.map(row => `<button type="button" class="jp-task-row" onclick="switchTripView('${row.view}')">${icon(row.icon, { size: 21 })}<span><strong>${escapeHtml(row.title)}</strong>${row.detail ? `<small>${escapeHtml(row.detail)}</small>` : ''}</span><span class="jp-task-status">${escapeHtml(row.status)}</span>${icon('chevronRight', { size: 15 })}</button>`).join('')}</div></section>
    <section class="jp-itinerary-preview"><div class="jp-section-heading"><h2>每天去哪裡</h2><button type="button" class="jp-text-button" onclick="switchTripView('itinerary')">完整行程 →</button></div><div id="ts-days" class="ts-days"><div class="jp-loading">正在整理每日安排…</div></div></section></div>`;
}

async function tsLoadOverviewDays(tripId) {
  const host = document.getElementById('ts-days');
  if (!host) return;
  try {
    _tripOverviewPlan = await planGet(`/api/trips/${encodeURIComponent(tripId)}/itinerary`);
  } catch (e) {
    host.innerHTML = `<div class="ts-muted">${escapeHtml(e.message)}</div>`;
    return;
  }
  if (!currentTrip || currentTrip.trip.id !== tripId) return;
  const days = _tripOverviewPlan.days || [];
  const planned = days.some(d => d.items.length);
  if (!planned) {
    host.innerHTML = `<div class="ts-empty-cta">
      <div>尚無行程</div>
      <button class="btn btn-primary btn-sm" onclick="switchTripView('itinerary')">規劃行程</button></div>`;
    return;
  }
  const today = tsTodayIso();
  const upcoming = days.filter(d => d.date >= today);
  const preview = upcoming.length ? upcoming.slice(0, 3) : days.slice(-3);
  host.innerHTML = preview.map(d => {
    const area = d.area && d.area.name ? d.area.name : '';
    const first = d.items.find(i => i.planned_start);
    const names = d.items.slice(0, 3).map(i => i.name.split(/[｜|]/)[0]).join('、');
    return `<button type="button" class="ts-day ${d.date === today ? 'today' : ''}"
      onclick="tsOpenDay(${d.day_index})">
      <span class="ts-day-n">${d.day_index}</span>
      <span class="ts-day-date">${tsShortDate(d.date)}<small>${d.weekday_zh ? `週${escapeHtml(d.weekday_zh)}` : ''}</small></span>
      <span class="ts-day-main"><b>${escapeHtml(area || '—')}</b>
        <span>${escapeHtml(names)}${d.items.length > 3 ? ` 等 ${d.items.length} 個` : ''}</span></span>
      <span class="ts-day-time">${first ? escapeHtml(first.planned_start) : ''}</span>
    </button>`;
  }).join('');
  const line = document.getElementById('ts-today-line');
  if (line) {
    const d = days.find(x => x.date === today);
    line.textContent = d
      ? `今天第 ${d.day_index} 天${d.area && d.area.name ? `・${d.area.name}` : ''}，排了 ${d.items.length} 個點`
      : '今天沒有排行程';
  }
}

async function tsOpenDay(dayIndex) {
  await switchTripView('itinerary');
  if (typeof itvJumpToDay === 'function') itvJumpToDay(dayIndex);
}

function tsJumpToToday() {
  const today = tsTodayIso();
  const d = (_tripOverviewPlan && _tripOverviewPlan.days || []).find(x => x.date === today);
  if (d) tsOpenDay(d.day_index);
  else switchTripView('itinerary');
}

/* ---------- 準備 ---------- */

function tsChecklistRow(c) {
  // 過了期限卻不算逾期，只會發生在旅程已經結束的時候 —— 那時只寫日期，
  // 不寫「剩 -63 天」這種讀不懂的數字。
  const due = c.due_date
    ? (c.done || (c.days_left < 0 && !c.overdue) ? tsShortDate(c.due_date)
      : c.overdue ? `逾期 ${-c.days_left} 天` : c.days_left === 0 ? '今天' : `${tsShortDate(c.due_date)}・剩 ${c.days_left} 天`)
    : '';
  return `<li class="ts-check ${c.done ? 'done' : ''} ${c.overdue ? 'overdue' : ''}">
    <label>
      <input type="checkbox" ${c.done ? 'checked' : ''} onchange="tsToggleCheck(${c.id}, this.checked)">
      <span class="ts-check-main"><span class="ts-check-l">${escapeHtml(c.label)}</span>
        ${c.detail ? `<span class="ts-check-d">${escapeHtml(c.detail)}</span>` : ''}</span>
    </label>
    <span class="ts-check-due">${due}</span>
    ${c.auto ? '<span></span>' : `<button type="button" class="ts-icon-btn" onclick="deleteCheck(${c.id})"
      title="刪除這一項" aria-label="刪除這一項">${icon('trash', { size: 14 })}</button>`}
  </li>`;
}

function tsPrepHtml(data) {
  const list = data.checklist || [];
  const summary = data.checklist_summary || {};
  const total = Number(summary.total != null ? summary.total : list.length);
  const doneCount = Number(summary.done != null ? summary.done : list.filter(c => c.done).length);
  const pendingCount = Math.max(0, total - doneCount);
  const completion = total ? Math.round(doneCount / total * 100) : 100;
  const groups = [
    { key: 'overdue', title: '逾期', items: list.filter(c => !c.done && c.overdue) },
    { key: 'past', title: '出發前沒勾的（旅程已結束）', items: list.filter(c => !c.done && !c.overdue && c.days_left != null && c.days_left < 0) },
    { key: 'soon', title: '7 天內', items: list.filter(c => !c.done && !c.overdue && c.days_left != null && c.days_left >= 0 && c.days_left <= 7) },
    { key: 'later', title: '之後', items: list.filter(c => !c.done && !c.overdue && c.days_left != null && c.days_left > 7) },
    { key: 'undated', title: '沒有期限', items: list.filter(c => !c.done && c.days_left == null) },
  ].filter(g => g.items.length);
  const done = list.filter(c => c.done);
  const wx = data.weather;
  const wxHtml = wx && wx.available ? `
    <div class="ts-money">
      <div><div class="ts-k">氣溫</div><div class="ts-mid">${wx.temp_min}–${wx.temp_max}°</div></div>
      <div><div class="ts-k">降雨日</div><div class="ts-mid">${wx.rain_day_pct}%</div></div>
      ${wx.sunset ? `<div><div class="ts-k">日落</div><div class="ts-mid">${escapeHtml(wx.sunset)}</div></div>` : ''}
    </div>
    ${(wx.risks || []).map(r => `<div class="ts-risk"><b>${escapeHtml(r.label)}</b> ${escapeHtml(r.note || '')}</div>`).join('')}
    <div class="ts-small ts-muted">歷史觀測統計，不是預報。依據 ${wx.sample_years} 年資料（${escapeHtml(wx.source || '')}）。</div>`
    : `<div class="ts-muted">還沒抓過這個城市的歷史氣候。</div>
      <button class="btn btn-ghost btn-sm" style="margin-top:10px"
        onclick="fetchClimate('${escapeHtml(data.trip.city_code || data.trip.destination)}')">現在去抓</button>`;
  const events = (data.events || []).map(e => `
    <li class="ts-event"><span class="ts-event-d">${escapeHtml(e.display)}</span>
      <span><b>${escapeHtml(e.name)}</b> <span class="ts-pill tone-${escapeHtml(e.tone)}">${escapeHtml(e.impact_label)}</span>
      ${e.note ? `<span class="ts-check-d">${escapeHtml(e.note)}</span>` : ''}</span></li>`).join('');

  return `<section class="ts-prep-hero" aria-label="行前準備進度">
    <div class="ts-prep-score">
      <strong>${completion}<span>%</span></strong>
      <span>準備完成</span>
    </div>
    <div class="ts-prep-summary">
      <div class="ts-prep-summary-top"><strong>${pendingCount ? `還有 ${pendingCount} 項待處理` : '準備完成'}</strong>
        <span>${doneCount} / ${total} 已完成</span></div>
      <div class="ts-prep-track" role="progressbar" aria-label="行前準備完成度"
        aria-valuemin="0" aria-valuemax="100" aria-valuenow="${completion}"><i style="width:${completion}%"></i></div>
      <p>${data.trip.phase === 'done' ? '旅程已結束，未勾選項目保留為歷史紀錄。' : '先處理有期限的項目；勾選後進度會立即更新。'}</p>
    </div>
    <button type="button" class="btn btn-primary ts-prep-add-btn" onclick="tsFocusPrepAdd()">
      ${icon('plus', { size: 15 })}新增待辦
    </button>
  </section>
  <div class="ts-split ts-prep-layout">
    <section class="ts-card">
      <div class="ts-card-head"><h3>${icon('listCheck', { size: 16 })}待辦清單 <small>${pendingCount} 項未完成</small></h3>
        <button type="button" class="ts-card-link" onclick="regenChecklist()"
          title="改了日期或目的地之後重算自動項目">${icon('refresh', { size: 14 })}重新生成</button></div>
      <form class="ts-inline-add" id="ts-prep-add" onsubmit="event.preventDefault();tsAddCheck(this)">
        <input name="label" placeholder="新增一項，例如：訂機場接送" aria-label="新增待辦" maxlength="120">
        <input name="due" type="date" aria-label="期限（選填）">
        <button class="btn btn-ghost btn-sm" type="submit">${icon('plus', { size: 15 })}加入</button>
      </form>
      ${groups.length ? groups.map(g => `
        <details class="ts-group ${g.key}" ${g.key === 'past' ? '' : 'open'}>
          <summary class="ts-group-h"><span>${g.title}</span><small>${g.items.length}</small>${icon('chevronDown', { size: 14 })}</summary>
          <ul class="ts-checks">${g.items.map(tsChecklistRow).join('')}</ul>
        </details>`).join('') : `<div class="ts-prep-empty">${icon('check', { size: 18 })}<strong>目前沒有待辦</strong><span>需要時可以在上方新增。</span></div>`}
      ${done.length ? `<details class="ts-done"><summary>已完成 ${done.length} 項</summary>
        <ul class="ts-checks">${done.map(tsChecklistRow).join('')}</ul></details>` : ''}
    </section>
    <div class="ts-stack">
      <section class="ts-card"><div class="ts-card-head"><h3>${icon('sun', { size: 16 })}天氣與季節</h3></div>${wxHtml}</section>
      ${events ? `<section class="ts-card"><div class="ts-card-head"><h3>${icon('calendar', { size: 16 })}當地活動</h3></div>
        <ul class="ts-events">${events}</ul></section>` : ''}
      ${data.transfer && data.transfer.transfer_label ? `<section class="ts-card">
        <div class="ts-card-head"><h3>${icon('train', { size: 16 })}機場交通</h3></div>
        <div>${escapeHtml(data.transfer.transfer_label)}</div>
        <div class="ts-small ts-muted">約 ${data.transfer.transfer_min} 分鐘・單程每人約 ${planMoney(data.transfer.transfer)}（估算）</div>
      </section>` : ''}
      <section class="ts-card" id="trip-preflight" style="display:none"></section>
    </div>
  </div>`;
}

function tsFocusPrepAdd() {
  const input = document.querySelector('#ts-prep-add input[name="label"]');
  if (!input) return;
  input.scrollIntoView({ behavior: 'smooth', block: 'center' });
  input.focus({ preventScroll: true });
}

async function tsToggleCheck(itemId, done) {
  await toggleCheck(itemId, done);
  openTrip(currentTrip.trip.id);
}

async function tsAddCheck(form) {
  const label = form.label.value.trim();
  if (!label) { form.label.focus(); return; }
  try {
    await planPost(`/api/trips/${encodeURIComponent(currentTrip.trip.id)}/checklist`,
      { label, due_date: form.due.value || null });
    toast('加好了', 'success');
    openTrip(currentTrip.trip.id);
  } catch (e) { toast(`加不進去：${e.message}`, 'error'); }
}

/* ---------- 花費 ---------- */

function tsMoneyHtml(data) {
  const movement = data.cost_movement;
  return `<div class="ts-split money">
    <div>${typeof expensesPanelHtml === 'function' ? expensesPanelHtml(data) : ''}</div>
    <section class="ts-card">
      <div class="ts-card-head"><h3>${icon('chart', { size: 16 })}出發前的預估</h3>
        <button type="button" class="ts-card-link" onclick="snapshotTrip()">記錄目前成本</button></div>
      <div class="ts-small ts-muted" style="margin-bottom:10px">實線＝實際報價，虛線＝區域行情估算。</div>
      ${movement ? `<div class="cmp-verdict" style="margin-bottom:12px">${escapeHtml(movement.line)}</div>` : ''}
      ${data.cost && typeof costBreakdownHtml === 'function' ? costBreakdownHtml(data.cost) : '<div class="ts-muted">算不出成本。</div>'}
    </section>
  </div>`;
}

function tsQuickExpense() {
  switchTripView('money').then(() => {
    const input = document.querySelector('#ex-quick input[name="title"]');
    if (input) input.focus();
  });
}

/* ---------- 組起來 ---------- */

function tripShellRender(data, view) {
  _tripView = TRIP_VIEW_KEYS.includes(view) ? view : 'overview';
  const detail = document.getElementById('trips-detail');
  const navHost = document.getElementById('jp-trip-navigation');
  if (navHost) navHost.innerHTML = `<div class="jc-nav-trip"><small>目前旅程</small><strong>${escapeHtml(data.trip.name)}</strong></div>${tsTabsHtml(data)}`;
  detail.innerHTML = `
    <div class="ts">
      ${tsHeroHtml(data)}
      ${navHost ? '' : tsTabsHtml(data)}
      ${tsWorkspaceBarHtml(_tripView)}
      <div id="trip-notice"></div>
      <div class="ts-view" id="ts-view-overview" role="tabpanel" aria-labelledby="ts-tab-overview">${tsOverviewHtml(data)}</div>
      <div class="ts-view" id="ts-view-itinerary" role="tabpanel" aria-labelledby="ts-tab-itinerary"><div id="trip-itinerary"></div></div>
      <div class="ts-view" id="ts-view-bookings" role="tabpanel" aria-labelledby="ts-tab-bookings">${
        TripWatches.panel(data)}<details class="jw-booked"${data.trip.status === 'booked' || data.stays?.length ? ' open' : ''}><summary>已訂項目</summary>${typeof bookingsViewHtml === 'function' ? bookingsViewHtml(data) : ''}</details></div>
      <div class="ts-view" id="ts-view-money" role="tabpanel" aria-labelledby="ts-tab-money">${tsMoneyHtml(data)}</div>
      <div class="ts-view" id="ts-view-prep" role="tabpanel" aria-labelledby="ts-tab-prep">${tsPrepHtml(data)}</div>
    </div>`;
  _tripItinLoadedFor = null;
  tsShowView(_tripView);
  tsLoadOverviewDays(data.trip.id);
  TripWatches.load(data.trip);
}

function tsShowView(view) {
  document.querySelectorAll('.ts-view').forEach(el => { el.hidden = el.id !== `ts-view-${view}`; });
  document.querySelectorAll('.ts-tabs [role="tab"]').forEach(btn => {
    const on = btn.id === `ts-tab-${view}`;
    btn.classList.toggle('active', on);
    btn.setAttribute('aria-selected', String(on));
    btn.tabIndex = on ? 0 : -1;
  });
}

async function switchTripView(view, { push = true } = {}) {
  if (!TRIP_VIEW_KEYS.includes(view) || !currentTrip) return;
  const changed = view !== _tripView;
  _tripView = view;
  tsShowView(view);
  document.body.dataset.jpTripView = view;
  tsUpdateWorkspaceBar(view);
  tripSetHash(currentTrip.trip.id, view, push && changed);
  // 切換視圖時把分頁列帶回視野：從長長的行程切到花費，不該停在一片空白中間。
  if (changed) window.scrollTo({ top: 0, behavior: 'instant' });
  if (view === 'itinerary' && _tripItinLoadedFor !== currentTrip.trip.id
      && typeof loadItinerary === 'function') {
    _tripItinLoadedFor = currentTrip.trip.id;
    await loadItinerary(currentTrip.trip.id);
  }
}
