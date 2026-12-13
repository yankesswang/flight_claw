/* 住宿與訂位：一趟旅程訂好了什麼。
 *
 * 以前「訂位資訊」只有一格住宿名稱，於是「大阪三晚 → 京都兩晚」的行程，京都那兩天
 * 每天早上都從大阪出門 —— 排程器只知道一間飯店。這一塊把住宿拆成好幾段，每段
 * 有自己的日期與座標；後端依此改寫每一天的起點（早上從前一晚住的地方出門）。
 *
 * 起點換了**不自動重排**：重排一天要查一次路線，那是錢。存完之後這裡講出哪幾天
 * 的起點換了，讓使用者自己按那幾天的「重排」。
 *
 * 其他訂位（火車、餐廳、活動）列在下面，也會出現在當地行程那一天的時間軸上。
 */

const BK_KIND_ICON = {
  flight: 'plane', train: 'train', bus: 'car', ferry: 'route', car: 'car', taxi: 'car',
  restaurant: 'utensils', activity: 'ticket', other: 'ticket', stay: 'hotel',
};

function bkTripId() {
  return currentTrip && currentTrip.trip ? currentTrip.trip.id : null;
}

function bkShortDate(iso) {
  return iso ? escapeHtml(String(iso).slice(5, 10).replace('-', '/')) : '';
}

function bkCoverageHtml(cov, stays) {
  if (!cov || !cov.nights) return '';
  if (!stays.length) {
    return `<div class="bk-cov">${cov.nights} 晚未登記住宿</div>`;
  }
  const parts = [`${cov.nights} 晚中已登記 <b>${cov.covered}</b> 晚`];
  if (cov.gaps.length) {
    parts.push(`<span class="warn">${cov.gaps.slice(0, 6).map(bkShortDate).join('、')}${
      cov.gaps.length > 6 ? ` 等 ${cov.gaps.length} 晚` : ''} 還沒有住宿</span>`);
  }
  if (cov.overlaps.length) {
    parts.push(`<span class="warn">${cov.overlaps.map(o => bkShortDate(o.date)).join('、')}
      住宿重疊</span>`);
  }
  if ((cov.outside || []).length) {
    parts.push(`<span class="warn">${cov.outside.map(escapeHtml).join('、')} 有晚上落在旅程日期外</span>`);
  }
  return `<div class="bk-cov">${parts.join(' · ')}</div>`;
}

function bkStayRowHtml(s) {
  const meta = [
    s.confirmation ? `確認碼 ${escapeHtml(s.confirmation)}` : null,
    s.platform ? escapeHtml(s.platform) : null,
    s.price_twd != null ? planMoney(s.price_twd) : null,
  ].filter(Boolean).join(' · ');
  return `
    <div class="bk-row is-editable" role="button" tabindex="0"
      aria-label="編輯住宿：${escapeHtml(s.name)}"
      onclick="bkEditStay(${s.id})" onkeydown="bkRowKey(event, () => bkEditStay(${s.id}))">
      <div class="bk-dates">
        <span>入住 <b>${bkShortDate(s.checkin_date)}</b> ${escapeHtml(s.checkin_time || '')}</span>
        <span>退房 <b>${bkShortDate(s.checkout_date)}</b> ${escapeHtml(s.checkout_time || '')}</span>
      </div>
      <div class="bk-main">
        <div class="bk-t">${escapeHtml(s.name)} <small>${s.nights} 晚</small></div>
        ${meta ? `<div class="bk-d">${meta}</div>` : ''}
        ${s.free_cancel_until
          ? `<div class="bk-d">免費取消到 ${escapeHtml(s.free_cancel_until)}</div>` : ''}
        ${s.located ? '' : `<div class="bk-d warn">尚未定位。點選住宿補上位置，才能計算交通時間。</div>`}
      </div>
      <span class="bk-chev">${icon('pencil', { size: 14 })}</span>
    </div>`;
}

function bkReservationRowHtml(r) {
  const place = (r.from_name || r.to_name)
    ? `${escapeHtml(r.from_name || '?')} → ${escapeHtml(r.to_name || '?')}`
    : (r.location ? escapeHtml(r.location) : '');
  const when = r.start_at
    ? (r.time ? `${escapeHtml(r.time)}${r.end_time ? '–' + escapeHtml(r.end_time) : ''}` : '整天')
    : '還沒填時間';
  const meta = [
    place || null,
    r.confirmation ? `確認碼 ${escapeHtml(r.confirmation)}` : null,
    r.provider ? escapeHtml(r.provider) : null,
    r.price_twd != null ? planMoney(r.price_twd) : null,
  ].filter(Boolean).join(' · ');
  const status = r.status === 'pending' ? '<span class="bk-pill warn">待確認</span>'
    : r.status === 'cancelled' ? '<span class="bk-pill">已取消</span>' : '';
  return `
    <div class="bk-row is-editable ${r.status === 'cancelled' ? 'cancelled' : ''}" role="button" tabindex="0"
      aria-label="編輯訂位：${escapeHtml(r.title)}"
      onclick="bkEditReservation(${r.id})" onkeydown="bkRowKey(event, () => bkEditReservation(${r.id}))">
      <span class="bk-ic">${icon(BK_KIND_ICON[r.kind] || 'ticket', { size: 16 })}</span>
      <div class="bk-main">
        <div class="bk-t"><span class="bk-kind">${escapeHtml(r.kind_label)}</span>${escapeHtml(r.title)} ${status}</div>
        <div class="bk-d"><span class="bk-when">${when}</span>${meta ? ` · ${meta}` : ''}</div>
        ${r.notes ? `<div class="bk-d bk-clamp">${escapeHtml(r.notes)}</div>` : ''}
      </div>
      <span class="bk-chev">${icon('pencil', { size: 14 })}</span>
    </div>`;
}

function bkRowKey(event, fn) {
  if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); fn(); }
}

/* 訂位依日期分組。二十幾筆攤成一條清單時，「10/24 那天要搭什麼」得一筆一筆讀日期；
 * 分組之後日期只寫一次，眼睛直接找那一天。 */
function bkReservationGroupsHtml(reservations) {
  const groups = [];
  for (const r of reservations) {
    const key = r.date || '';
    let g = groups.find(x => x.key === key);
    if (!g) { g = { key, items: [] }; groups.push(g); }
    g.items.push(r);
  }
  const WEEK = ['日', '一', '二', '三', '四', '五', '六'];
  return groups.map(g => {
    let head = '還沒填日期';
    if (g.key) {
      const d = new Date(`${g.key}T00:00:00`);
      head = `${bkShortDate(g.key)}（${WEEK[d.getDay()]}）`;
    }
    return `<div class="bk-group"><div class="bk-group-h">${head}<small>${g.items.length}</small></div>
      ${g.items.map(bkReservationRowHtml).join('')}</div>`;
  }).join('');
}

function bkTripRouteSummaryHtml(t) {
  if (!t) return '';
  const type = t.trip_type || 'roundtrip';
  const badges = [];
  if (type === 'open_jaw' && t.open_jaw_return_origin) {
    badges.push(`<div class="bk-d">不同點進出（Open-Jaw）：去程 ${escapeHtml(t.origin)} → ${escapeHtml(t.destination)} · 回程 ${escapeHtml(t.open_jaw_return_origin)} → ${escapeHtml(t.origin)}</div>`);
  } else if (type === 'multi_city' && (t.multi_city || []).length) {
    const stops = t.multi_city.map(s => escapeHtml(s.city_code || s.airport || s.city || '')).filter(Boolean).join(' → ');
    if (stops) badges.push(`<div class="bk-d">多城市串聯：${stops}</div>`);
  }
  return badges.join('');
}

function bookingsViewHtml(data) {
  const t = data.trip;
  const stays = data.stays || [];
  const reservations = data.reservations || [];
  return `<div class="ts-split bookings">
    <div class="ts-stack">
      <section class="ts-card">
        <div class="ts-card-head"><h3>${icon('plane', { size: 16 })}航班</h3>
          <button type="button" class="ts-card-link" onclick="openBookedForm()">${icon('pencil', { size: 14 })}編輯</button></div>
        ${bkTripRouteSummaryHtml(t)}
        ${typeof tsFlightsHtml === 'function' ? tsFlightsHtml(t) : ''}
      </section>
      <section class="ts-card" id="trip-bookings">
        <div class="ts-card-head"><h3>${icon('hotel', { size: 16 })}住宿</h3>
          <button type="button" class="btn btn-ghost btn-sm" onclick="bkEditStay(null)">${icon('plus', { size: 15 })}加一段住宿</button></div>
        ${typeof tsNightStripHtml === 'function' ? tsNightStripHtml(t, stays) : ''}
        ${bkCoverageHtml(data.stay_coverage, stays)}
        ${stays.map(bkStayRowHtml).join('')}

      </section>
    </div>
    <section class="ts-card">
      <div class="ts-card-head"><h3>${icon('ticket', { size: 16 })}其他訂位<small>${reservations.length}</small></h3>
        <button type="button" class="btn btn-ghost btn-sm" onclick="bkEditReservation(null)">${icon('plus', { size: 15 })}加一筆訂位</button></div>
      ${reservations.length ? bkReservationGroupsHtml(reservations)
        : `<div class="ts-muted">尚無其他訂位</div>`}
    </section>
  </div>`;
}

/* 舊版旅程頁還在用這個名字的地方，給同一份內容。 */
function bookingsPanelHtml(data) { return bookingsViewHtml(data); }

/* ---------- 表單 ---------- */

function bkField(id, label, type = 'text', placeholder = '') {
  return `
    <label class="bk-field">${label}
      <input id="${id}" type="${type}" placeholder="${placeholder}">
    </label>`;
}

/* 值一律用 property 設，不寫進 HTML 屬性 —— escapeHtml 不跳脫雙引號
 * （trips.js 改名稱那裡同一個理由），而飯店名稱、備註都是使用者打的字。 */
function bkFill(values) {
  for (const [id, value] of Object.entries(values)) {
    const el = document.getElementById(id);
    if (el && value != null) el.value = value;
  }
}

function bkRead(id) {
  const el = document.getElementById(id);
  const v = el ? el.value.trim() : '';
  return v === '' ? null : v;
}

function bkNumber(id) {
  const v = bkRead(id);
  return v == null ? null : Number(v);
}

async function bkSend(method, path, body) {
  const res = await fetch(`${API}${path}`, {
    method, headers: { 'content-type': 'application/json' },
    body: body == null ? undefined : JSON.stringify(body),
  });
  if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || res.statusText);
  return res.json();
}

/* 住宿改完之後講出哪幾天的起點換了。只講那天有排東西的 —— 空的那幾天沒有路線
 * 要重算，講了只是噪音。 */
function bkAnchorToast(result) {
  const changed = (result && result.anchors_changed) || [];
  const plan = typeof _itin !== 'undefined' && _itin ? _itin : null;
  const busy = plan
    ? changed.filter(i => (plan.days.find(d => d.day_index === i) || { items: [] }).items.length)
    : changed;
  if (busy.length) {
    toast(`Day ${busy.join('、')} 的起點換了 —— 按那幾天的「重排」，路線才會從新的住宿算。`, 'info');
  } else {
    toast('存好了', 'success');
  }
}

function bkStayForm() {
  const t = currentTrip.trip;
  return `<div class="bk-form">
    ${bkField('bk-s-name', '住宿名稱', 'text', '例：京都 ○○旅館')}
    <div class="bk-locate">
      <button type="button" class="btn btn-ghost btn-sm" onclick="bkLocateStay()"
        title="用 Google 搜尋這間，帶回地址與座標。一次查詢。">在 Google 找這間</button>
      <span id="bk-s-located" class="bk-d"></span>
    </div>
    <div id="bk-s-results"></div>
    <div class="bk-grid">
      ${bkField('bk-s-in', '入住日', 'date')}
      ${bkField('bk-s-out', '退房日', 'date')}
      ${bkField('bk-s-intime', '入住時間', 'text', '15:00')}
      ${bkField('bk-s-outtime', '退房時間', 'text', '10:00')}
      ${bkField('bk-s-conf', '確認碼')}
      ${bkField('bk-s-platform', '在哪裡訂的', 'text', 'Booking / Agoda / 官網')}
      ${bkField('bk-s-price', '實付總額（TWD）', 'number')}
      ${bkField('bk-s-cancel', '免費取消到', 'date')}
    </div>
    ${bkField('bk-s-address', '地址')}
    <label class="bk-field">備註<textarea id="bk-s-notes" rows="2"></textarea></label>
    <input id="bk-s-lat" type="hidden"><input id="bk-s-lon" type="hidden">
    <input id="bk-s-place" type="hidden">
    <div id="bk-s-danger"></div>
    <div class="bk-d">旅程 ${escapeHtml(t.depart_date)}${t.return_date ? ' – ' + escapeHtml(t.return_date) : ''}。
      晚數照「入住日到退房日前一天」算，跟訂房網站一樣。</div>
  </div>`;
}

function bkLocatedLine() {
  const lat = bkRead('bk-s-lat');
  const host = document.getElementById('bk-s-located');
  if (host) host.textContent = lat ? '✓ 已定位' : '還沒定位';
}

async function bkLocateStay() {
  const name = bkRead('bk-s-name');
  const box = document.getElementById('bk-s-results');
  if (!name) { box.innerHTML = '<div class="bk-d warn">先填住宿名稱。</div>'; return; }
  const t = currentTrip.trip;
  box.innerHTML = '<div class="plan-empty"><span class="spinner"></span> 搜尋中…</div>';
  try {
    const result = await planPost(
      `/api/trips/${encodeURIComponent(t.id)}/itinerary/search-places`,
      { query: `${t.city_name || t.destination_label || ''} ${name}`.trim(), limit: 4,
        expected_name: name });
    const places = (result.places || []).filter(p => p.lat != null);
    if (!places.length) {
      box.innerHTML = '<div class="bk-d warn">查無這間。換個講法，或把區域寫進名稱裡。</div>';
      return;
    }
    window._bkPlaces = places;
    box.innerHTML = places.map((p, i) => `
      <button type="button" class="bk-hit" onclick="bkPickPlace(${i})">
        <b>${escapeHtml(p.name)}</b><span>${escapeHtml(p.address || '')}</span>
      </button>`).join('');
  } catch (e) {
    box.innerHTML = `<div class="bk-d warn">${escapeHtml(e.message)}</div>`;
  }
}

function bkPickPlace(index) {
  const p = (window._bkPlaces || [])[index];
  if (!p) return;
  bkFill({ 'bk-s-lat': p.lat, 'bk-s-lon': p.lon, 'bk-s-place': p.place_id || '',
           'bk-s-address': p.address || '' });
  // 名字保留使用者打的：Google 的正式名稱常常是英文或很長，他要認得出是哪一間。
  document.getElementById('bk-s-results').innerHTML = '';
  bkLocatedLine();
}

// 從日期進入時只填到下一間住宿的入住日，避免跨過已有的訂位。
function bkNightHtml(date) {
  const trip = currentTrip?.trip;
  if (!/^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(date) || !trip || !(trip.depart_date <= date && date < trip.return_date)) return '';
  const matches = (currentTrip.stays || []).filter(s => s.checkin_date <= date && date < s.checkout_date);
  const stay = matches[0];
  const action = matches.length > 1 ? "switchTripView('bookings')"
    : stay ? `bkEditStay(${stay.id})` : `bkEditStay(null, '${date}')`;
  const label = matches.length > 1 ? '住宿重疊，查看訂位'
    : stay ? escapeHtml(stay.name) : '新增住宿';
  return `<button type="button" class="bk-tonight ${matches.length === 1 ? '' : 'open'}"
    onclick="${escapeHtml(action)}">${icon('hotel', {size: 16})}
    <span>當晚住宿</span><strong>${label}</strong>${icon(stay ? 'chevronRight' : 'plus', {size: 16})}</button>`;
}

async function bkEditStay(stayId, from = null) {
  const existing = stayId == null ? null : (currentTrip.stays || []).find(s => s.id === stayId);
  const t = currentTrip.trip;
  const stays = currentTrip.stays || [];
  const last = stays[stays.length - 1];
  const pending = openModal({
    title: existing ? '編輯住宿' : '加一段住宿',
    bodyHtml: bkStayForm(),
    confirmLabel: '存好',
    onConfirm: () => closeModal({
      name: bkRead('bk-s-name'),
      checkin_date: bkRead('bk-s-in'), checkout_date: bkRead('bk-s-out'),
      checkin_time: bkRead('bk-s-intime'), checkout_time: bkRead('bk-s-outtime'),
      confirmation: bkRead('bk-s-conf'), platform: bkRead('bk-s-platform'),
      price_twd: bkNumber('bk-s-price'), free_cancel_until: bkRead('bk-s-cancel'),
      address: bkRead('bk-s-address'), notes: bkRead('bk-s-notes'),
      lat: bkNumber('bk-s-lat'), lon: bkNumber('bk-s-lon'), place_id: bkRead('bk-s-place'),
    }),
  });
  if (existing) {
    document.getElementById('bk-s-danger').innerHTML = `<button type="button" class="bk-delete"
      onclick="closeModal(null);bkDeleteStay(${existing.id})">${icon('trash', { size: 14 })}刪除這段住宿</button>`;
    bkFill({
      'bk-s-name': existing.name, 'bk-s-in': existing.checkin_date,
      'bk-s-out': existing.checkout_date, 'bk-s-intime': existing.checkin_time,
      'bk-s-outtime': existing.checkout_time, 'bk-s-conf': existing.confirmation,
      'bk-s-platform': existing.platform, 'bk-s-price': existing.price_twd,
      'bk-s-cancel': existing.free_cancel_until, 'bk-s-address': existing.address,
      'bk-s-notes': existing.notes, 'bk-s-lat': existing.lat, 'bk-s-lon': existing.lon,
      'bk-s-place': existing.place_id,
    });
  } else {
    // 新的一段從上一段退房那天接著住，第一段從出發日開始 —— 這是最常見的填法。
    // 退房日預填回程日，但前面已經住滿到回程日時就留空：入住＝退房是一個不能存的
    // 區間，預填它等於要使用者先發現錯、再改掉。
    const checkin = from || (last ? last.checkout_date : t.depart_date);
    const checkout = from ? [t.return_date, ...stays.map(s => s.checkin_date)]
      .filter(d => d > checkin).sort()[0] : t.return_date;
    bkFill({ 'bk-s-in': checkin,
             'bk-s-out': checkout > checkin ? checkout : null });
  }
  bkLocatedLine();
  const body = await pending;
  if (!body) return;
  try {
    const result = existing
      ? await bkSend('PATCH', `/api/trips/stays/${existing.id}`, body)
      : await bkSend('POST', `/api/trips/${encodeURIComponent(t.id)}/stays`, body);
    bkAnchorToast(result);
    openTrip(t.id);
  } catch (e) { toast(`存不進去：${e.message}`, 'error'); }
}

async function bkDeleteStay(stayId) {
  const s = (currentTrip.stays || []).find(x => x.id === stayId);
  const ok = await confirmModal('刪除這段住宿？',
    `${s ? s.name : '這段住宿'}（${s ? s.nights : '?'} 晚）。那幾天的起點會退回暫定，免費取消的提醒也會一起拿掉。`);
  if (!ok) return;
  try {
    const result = await bkSend('DELETE', `/api/trips/stays/${stayId}`);
    bkAnchorToast(result);
    openTrip(currentTrip.trip.id);
  } catch (e) { toast(`刪除失敗：${e.message}`, 'error'); }
}

function bkReservationForm(kinds) {
  return `<div class="bk-form">
    <div class="bk-grid">
      <label class="bk-field">類型<select id="bk-r-kind">${
        Object.entries(kinds).map(([k, label]) => `<option value="${k}">${escapeHtml(label)}</option>`).join('')
      }</select></label>
      <label class="bk-field">狀態<select id="bk-r-status">
        <option value="confirmed">已確認</option>
        <option value="pending">待確認</option>
        <option value="cancelled">已取消</option>
      </select></label>
    </div>
    ${bkField('bk-r-title', '名稱', 'text', '例：新幹線 新大阪→京都 / 祇園 懷石')}
    <div class="bk-grid">
      ${bkField('bk-r-start', '開始（當地時間）', 'text', '2027-01-18 10:15')}
      ${bkField('bk-r-end', '結束', 'text', '2027-01-18 10:30')}
      ${bkField('bk-r-from', '出發地（交通）')}
      ${bkField('bk-r-to', '目的地（交通）')}
      ${bkField('bk-r-loc', '地點（餐廳、活動）')}
      ${bkField('bk-r-conf', '確認碼')}
      ${bkField('bk-r-provider', '在哪裡訂的', 'text', 'JR West / Klook / 店家')}
      ${bkField('bk-r-price', '金額（TWD）', 'number')}
    </div>
    <label class="bk-field">備註<textarea id="bk-r-notes" rows="2"></textarea></label>
    <div class="bk-d">「待確認」的訂位會在行前清單出現一項，收到確認信改成已確認就會消失。</div>
    <div id="bk-r-danger"></div>
  </div>`;
}

async function bkEditReservation(reservationId) {
  const existing = reservationId == null ? null
    : (currentTrip.reservations || []).find(r => r.id === reservationId);
  const kinds = currentTrip.reservation_kinds || { other: '其他' };
  const pending = openModal({
    title: existing ? '編輯訂位' : '加一筆訂位',
    bodyHtml: bkReservationForm(kinds),
    confirmLabel: '存好',
    onConfirm: () => closeModal({
      kind: bkRead('bk-r-kind'), status: bkRead('bk-r-status'), title: bkRead('bk-r-title'),
      start_at: bkRead('bk-r-start'), end_at: bkRead('bk-r-end'),
      from_name: bkRead('bk-r-from'), to_name: bkRead('bk-r-to'), location: bkRead('bk-r-loc'),
      confirmation: bkRead('bk-r-conf'), provider: bkRead('bk-r-provider'),
      price_twd: bkNumber('bk-r-price'), notes: bkRead('bk-r-notes'),
    }),
  });
  if (existing) {
    document.getElementById('bk-r-danger').innerHTML = `<button type="button" class="bk-delete"
      onclick="closeModal(null);bkDeleteReservation(${existing.id})">${icon('trash', { size: 14 })}刪除這筆訂位</button>`;
    bkFill({
      'bk-r-kind': existing.kind, 'bk-r-status': existing.status, 'bk-r-title': existing.title,
      'bk-r-start': existing.start_at, 'bk-r-end': existing.end_at,
      'bk-r-from': existing.from_name, 'bk-r-to': existing.to_name, 'bk-r-loc': existing.location,
      'bk-r-conf': existing.confirmation, 'bk-r-provider': existing.provider,
      'bk-r-price': existing.price_twd, 'bk-r-notes': existing.notes,
    });
  }
  const body = await pending;
  if (!body) return;
  try {
    if (existing) {
      await bkSend('PATCH', `/api/trips/reservations/${existing.id}`, body);
    } else {
      await bkSend('POST', `/api/trips/${encodeURIComponent(bkTripId())}/reservations`, body);
    }
    toast('存好了', 'success');
    openTrip(bkTripId());
  } catch (e) { toast(`存不進去：${e.message}`, 'error'); }
}

async function bkDeleteReservation(reservationId) {
  const r = (currentTrip.reservations || []).find(x => x.id === reservationId);
  const ok = await confirmModal('刪除這筆訂位？', r ? r.title : '');
  if (!ok) return;
  try {
    await bkSend('DELETE', `/api/trips/reservations/${reservationId}`);
    openTrip(bkTripId());
  } catch (e) { toast(`刪除失敗：${e.message}`, 'error'); }
}

/* ---------- 行事曆 ----------
   下載一次（匯入）跟訂閱（webcal://，之後改了會自己更新）兩種。訂閱網址要從手機
   連得到這台伺服器才有用 —— 經過 gateway／tunnel 開的頁面，`API` 就是那個公開網址；
   直接開 localhost 的話，畫面上會講這個網址只有這台電腦連得到。 */

function openCalendarExport() {
  const t = currentTrip.trip;
  const feed = `${API}/api/trips/${encodeURIComponent(t.id)}/calendar.ics`;
  const all = `${API}/api/calendar.ics`;
  const webcal = url => url.replace(/^https?:/, 'webcal:');
  const local = /\/\/(localhost|127\.0\.0\.1)(:|\/|$)/.test(API);
  openModal({
    title: '匯出到行事曆',
    bodyHtml: `<div class="bk-form">
      <div class="bk-d">寫進去的有：整趟旅程、去回程航班、每段住宿、訂位、排好時間的當地行程、
        還沒做的行前待辦。時間都是當地時間，人到了當地，行事曆照字面顯示。</div>
      <label class="bk-field"><span><input type="checkbox" id="cal-items" checked style="width:auto;min-height:0">
        包含每個景點</span></label>
      <label class="bk-field"><span><input type="checkbox" id="cal-todos" checked style="width:auto;min-height:0">
        包含行前待辦</span></label>
      <div class="bk-locate">
        <a class="btn btn-primary btn-sm" id="cal-download" href="${escapeHtml(feed)}" download>下載這一趟（.ics）</a>
        <button type="button" class="btn btn-ghost btn-sm" onclick="calCopy('${escapeHtml(webcal(feed))}')">複製訂閱網址</button>
        <button type="button" class="btn btn-ghost btn-sm" onclick="calCopy('${escapeHtml(webcal(all))}')">複製「所有旅程」訂閱網址</button>
      </div>
      ${local ? `<div class="bk-d warn">你現在是用 localhost 開的，訂閱網址只有這台電腦連得到。
        要給手機訂閱，請從 Arthur gateway／tunnel 的網址打開這一頁再複製。</div>` : ''}
    </div>`,
    confirmLabel: '關閉',
    cancelLabel: '取消',
    onConfirm: () => closeModal(null),
  });
  const sync = () => {
    const q = new URLSearchParams();
    if (!document.getElementById('cal-items').checked) q.set('items', 'false');
    if (!document.getElementById('cal-todos').checked) q.set('todos', 'false');
    const suffix = q.toString() ? `?${q}` : '';
    document.getElementById('cal-download').href = feed + suffix;
    window._calSuffix = suffix;
  };
  window._calSuffix = '';
  document.getElementById('cal-items').onchange = sync;
  document.getElementById('cal-todos').onchange = sync;
}

async function calCopy(url) {
  const full = url + (window._calSuffix || '');
  try {
    await navigator.clipboard.writeText(full);
    toast('訂閱網址複製好了 —— 在行事曆 App 選「加入訂閱行事曆」貼上', 'success');
  } catch (e) {
    await promptModal('複製這個網址', { value: full });
  }
}
