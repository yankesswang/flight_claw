/* 我的旅程：訂完票之後，這個 App 還有沒有用。
 *
 * 一個比價工具在按下購買的那一刻價值歸零，而那一刻其實是問題最多的時候。
 * 這一頁把「追蹤」延續成「旅程」—— 同一列資料換一個階段，不是另一個功能。
 *
 * 版面刻意分兩欄而不是分頁：倒數與行前清單必須同時看得見。清單如果要多點一下
 * 才看得到，它就會跟紙本待辦一樣被忘記，而清單正是這一頁存在的理由。
 */

let currentTrip = null;
let tripListCache = [];

async function loadTrips() {
  const host = document.getElementById('trips-list');
  if (!host) return;
  host.innerHTML = '<div class="plan-empty"><span class="spinner"></span> 載入中…</div>';
  try {
    const [tripData, signalData] = await Promise.all([
      planGet('/api/trips'),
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
    host.innerHTML = `<div class="plan-empty">
      還沒有旅程。在「行程規劃」找到喜歡的組合後按「建立旅程」，
      或在下面手動新增一趟已經訂好的。</div>`;
    return;
  }
  host.innerHTML = '<div class="trip-grid">' + list.map(t => {
    const pills = [
      `<span class="pill">${t.adults} 人${t.nights ? ` · ${t.nights} 晚` : ''}</span>`,
      t.status === 'booked'
        ? '<span class="pill ok">已訂</span>'
        : '<span class="pill">還沒訂</span>',
      t.pnr ? `<span class="pill">${escapeHtml(t.pnr)}</span>` : '',
    ].filter(Boolean).join('');
    return `
      <div class="trip-card phase-${t.phase}" onclick="openTrip('${t.id}')">
        <button class="trip-del" onclick="deleteTripFromList(event, '${t.id}')"
                title="刪除這趟旅程">✕</button>
        <div class="cd">${escapeHtml(t.countdown)}</div>
        <div class="n">${escapeHtml(t.name)}</div>
        <div class="r">${escapeHtml(t.origin)} → ${escapeHtml(t.destination)} ·
          ${escapeHtml(t.depart_date)}${t.return_date ? ' – ' + escapeHtml(t.return_date.slice(5)) : ''}</div>
        <div class="bar">${pills}</div>
      </div>`;
  }).join('') + '</div>';
}

function renderSignals(list) {
  const host = document.getElementById('trips-signals');
  if (!host) return;
  if (!list.length) {
    host.innerHTML = `<div class="plan-empty">現在沒有需要你動作的事。
      這裡只會出現「說得出為什麼是今天」的提醒 —— 沒有消息就是沒有消息，不會用日常報價填版面。</div>`;
    return;
  }
  host.innerHTML = list.map(s => `
    <div class="sig-item">
      <div class="ic">${s.icon}</div>
      <div>
        <div class="t">${escapeHtml(s.title)}</div>
        ${s.detail ? `<div class="amt">${escapeHtml(s.detail)}</div>` : ''}
        <div class="why"><b>為什麼現在通知：</b>${escapeHtml(s.why_now)}</div>
        ${s.action ? `<div class="act">→ ${escapeHtml(s.action)}</div>` : ''}
      </div>
    </div>`).join('');
}

/* ---------- 單一旅程 ---------- */

async function openTrip(tripId) {
  if (typeof activateTab === 'function') activateTab('trips', { silent: true });
  document.getElementById('trips-overview').style.display = 'none';
  const detail = document.getElementById('trips-detail');
  detail.style.display = '';
  detail.innerHTML = '<div class="plan-empty"><span class="spinner"></span> 載入中…</div>';
  try {
    currentTrip = await planGet(`/api/trips/${encodeURIComponent(tripId)}`);
  } catch (e) {
    detail.innerHTML = `<div class="notice error">${escapeHtml(e.message)}</div>`;
    return;
  }
  renderTripDetail(currentTrip);
}

function closeTrip() {
  document.getElementById('trips-detail').style.display = 'none';
  document.getElementById('trips-overview').style.display = '';
  currentTrip = null;
  loadTrips();
}

function renderTripDetail(data) {
  const t = data.trip;
  const summary = data.checklist_summary;
  const detail = document.getElementById('trips-detail');

  const checklist = data.checklist.map(c => `
    <div class="ck-item ${c.done ? 'done' : ''} ${c.overdue ? 'overdue' : ''}">
      <input type="checkbox" ${c.done ? 'checked' : ''}
             onchange="toggleCheck(${c.id}, this.checked)">
      <div>
        <div class="l">${escapeHtml(c.label)}</div>
        ${c.detail ? `<div class="d">${escapeHtml(c.detail)}</div>` : ''}
      </div>
      <div style="text-align:right">
        <div class="due">${c.due_date ? escapeHtml(c.due_date.slice(5)) : ''}
          ${c.days_left != null && !c.done
            ? `<br><span style="opacity:.7">${c.days_left < 0 ? `逾期 ${-c.days_left} 天` : `剩 ${c.days_left} 天`}</span>`
            : ''}</div>
        ${c.auto ? '' : `<button class="x" onclick="deleteCheck(${c.id})" title="刪除">✕</button>`}
      </div>
    </div>`).join('');

  const wx = data.weather;
  const wxHtml = wx && wx.available ? `
    <div class="wx-row">
      <div class="wx-stat"><div class="k">氣溫</div><div class="v">${wx.temp_min}–${wx.temp_max}°</div></div>
      <div class="wx-stat"><div class="k">降雨日</div><div class="v">${wx.rain_day_pct}%</div></div>
      ${wx.sunset ? `<div class="wx-stat"><div class="k">日落</div><div class="v">${wx.sunset}</div></div>` : ''}
      ${wx.expected_rain_days != null
        ? `<div class="wx-stat"><div class="k">預期雨天</div><div class="v">${wx.expected_rain_days}</div></div>` : ''}
    </div>
    ${(wx.risks || []).map(r =>
      `<div class="ev-item"><div class="h"><span class="n">${escapeHtml(r.label)}</span>
        <span class="imp warn">${escapeHtml(r.severity)}</span></div>
        <div class="note">${escapeHtml(r.note || '')}</div>
        <div class="src">${escapeHtml(r.source || '')}</div></div>`).join('')}
    <div class="wx-caveat">${escapeHtml(wx.caveat || '')} 依據 ${wx.sample_years} 年歷史觀測（${escapeHtml(wx.source || '')}）。</div>
  ` : `
    <div class="plan-empty">還沒抓過 ${escapeHtml(t.city_name || t.destination)} 的歷史氣候。
      <br><button class="btn btn-ghost btn-sm" style="margin-top:10px"
        onclick="fetchClimate('${escapeHtml(t.city_code || t.destination)}')">現在去抓</button></div>
    ${(wx?.risks || []).map(r =>
      `<div class="ev-item"><div class="h"><span class="n">${escapeHtml(r.label)}</span></div>
        <div class="note">${escapeHtml(r.note || '')}</div></div>`).join('')}`;

  const evs = (data.events || []).map(e => `
    <div class="ev-item">
      <div class="h"><span class="d">${escapeHtml(e.display)}</span>
        <span class="n">${escapeHtml(e.name)}</span>
        <span class="imp ${e.tone}">${escapeHtml(e.impact_label)}</span></div>
      ${e.note ? `<div class="note">${escapeHtml(e.note)}</div>` : ''}
      ${e.source ? `<div class="src">${escapeHtml(e.source)}</div>` : ''}
    </div>`).join('') || '<div class="plan-empty">這段期間當地沒有特別的活動或假日。</div>';

  const movement = data.cost_movement;

  detail.innerHTML = `
    <div class="page-head">
      <div>
        <div class="eyebrow">${escapeHtml(t.countdown)}</div>
        <div class="page-title">${escapeHtml(t.name)}</div>
        <p class="page-copy">${escapeHtml(t.origin_label)} → ${escapeHtml(t.destination_label)} ·
          ${escapeHtml(t.depart_date)}${t.return_date ? ' – ' + escapeHtml(t.return_date) : ''} ·
          ${t.adults} 人 ${t.rooms} 房</p>
      </div>
      <div class="head-stat-row">
        <div class="head-stat"><div class="head-stat-k">狀態</div>
          <div class="head-stat-v">${t.status === 'booked' ? '已訂' : '規劃中'}</div></div>
        <div class="head-stat"><div class="head-stat-k">待辦</div>
          <div class="head-stat-v">${summary.done}/${summary.total}</div></div>
        <div class="head-stat"><div class="head-stat-k">逾期</div>
          <div class="head-stat-v" style="${summary.overdue ? 'color:var(--red)' : ''}">${summary.overdue}</div></div>
      </div>
    </div>

    <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:16px">
      <button class="btn btn-ghost btn-sm" onclick="closeTrip()">← 回到旅程清單</button>
      ${t.status !== 'booked'
        ? `<button class="btn btn-primary btn-sm" onclick="openBookedForm()">標記為已訂</button>`
        : `<button class="btn btn-ghost btn-sm" onclick="openBookedForm()">編輯訂位資訊</button>`}
      <button class="btn btn-ghost btn-sm" onclick="runTripPreflight()">訂票前檢查</button>
      <button class="btn btn-ghost btn-sm" onclick="snapshotTrip()">記錄目前成本</button>
      <button class="btn btn-danger btn-sm" onclick="deleteTrip()">刪除旅程</button>
    </div>

    <div id="trip-notice"></div>

    <div id="trip-itinerary"></div>

    <div class="trip-cols">
      <div>
        <div class="panel">
          <div class="panel-title-row">
            <div><div class="panel-title">行前清單</div>
              <div class="panel-sub">依這趟旅行自己的事實生成，帶日期。打勾的項目會留著。</div></div>
            <div style="display:flex;gap:6px">
              <button class="btn btn-ghost btn-sm" onclick="addCheckItem()">＋ 自己加一項</button>
              <button class="btn btn-ghost btn-sm" onclick="regenChecklist()" title="日期改過之後重算">重新生成</button>
            </div>
          </div>
          ${checklist || '<div class="plan-empty">沒有待辦項目。</div>'}
        </div>

        <div class="panel">
          <div class="panel-title-row"><div>
            <div class="panel-title">整趟成本</div>
            <div class="panel-sub">實線＝實際報價，虛線＝區域行情估算。兩者永遠分開顯示。</div></div></div>
          ${movement ? `<div class="cmp-verdict" style="margin-bottom:12px">${escapeHtml(movement.line)}</div>` : ''}
          ${data.cost ? costBreakdownHtml(data.cost) : '<div class="plan-empty">算不出成本。</div>'}
        </div>
      </div>

      <div>
        <div class="panel">
          <div class="panel-title-row"><div>
            <div class="panel-title">天氣與季節風險</div>
            <div class="panel-sub">歷史觀測統計，不是預報。</div></div></div>
          ${wxHtml}
        </div>

        <div class="panel">
          <div class="panel-title-row"><div>
            <div class="panel-title">當地活動與特殊日期</div>
            <div class="panel-sub">解釋為什麼這幾天的住宿特別貴，或特別值得去。</div></div></div>
          ${evs}
        </div>

        ${data.transfer ? `
        <div class="panel">
          <div class="panel-title-row"><div>
            <div class="panel-title">機場交通</div></div></div>
          <div style="font-size:13px">${escapeHtml(data.transfer.transfer_label || '')}</div>
          <div style="font-size:12px;color:var(--muted);margin-top:4px">
            約 ${data.transfer.transfer_min} 分鐘 · 單程每人約 ${planMoney(data.transfer.transfer)}（估算）</div>
        </div>` : ''}
      </div>
    </div>

    <div class="panel" id="trip-preflight" style="display:none"></div>`;

  // 行程另外用一個請求載入：它比詳情頁其他區塊都大，而且使用者常常只是來看
  // 倒數或清單。掛掉也不該把整頁拖下水，所以錯誤自己在那個容器裡顯示。
  if (typeof loadItinerary === 'function') loadItinerary(t.id);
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
      ${field('bk-stay', '住宿名稱', t.stay_name)}
      ${field('bk-cancel', '住宿免費取消到', t.stay_free_cancel_until, 'date')}
      ${field('bk-stayprice', '住宿實付總額（TWD）', t.booked_stay_twd, 'number')}
      <div style="font-size:11px;color:var(--muted)">
        填了「住宿免費取消到」之後，到期前幾天會出現提醒 —— 那是最後一次免費反悔的機會。</div>`,
    confirmLabel: '存成已訂',
    onConfirm: async () => {
      const get = id => document.getElementById(id).value.trim() || null;
      const payload = {
        status: 'booked',
        pnr: get('bk-pnr'), airline: get('bk-airline'), platform: get('bk-platform'),
        outbound_dep: get('bk-odep'), outbound_arr: get('bk-oarr'),
        inbound_dep: get('bk-idep'), inbound_arr: get('bk-iarr'),
        stay_name: get('bk-stay'), stay_free_cancel_until: get('bk-cancel'),
      };
      const price = get('bk-price');
      if (price) payload.booked_flight_twd = Number(price);
      const stayPrice = get('bk-stayprice');
      if (stayPrice) payload.booked_stay_twd = Number(stayPrice);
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

async function deleteTrip() {
  const t = currentTrip.trip;
  const ok = await confirmModal('刪除這趟旅程？',
    `${t.name}，連同 ${currentTrip.checklist.length} 個待辦與成本紀錄一起刪掉，無法復原。`);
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
    `${t ? t.name : '這趟旅程'}，連同待辦與成本紀錄一起刪掉，無法復原。`);
  if (!ok) return;
  try {
    await fetch(`${API}/api/trips/${encodeURIComponent(tripId)}`, { method: 'DELETE' });
    toast('已刪除', 'success');
    loadTrips();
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

/* ---------- 手動新增旅程 ---------- */

async function addManualTrip() {
  const dest = document.getElementById('trip-new-dest').value.trim().toUpperCase();
  const depart = document.getElementById('trip-new-depart').value;
  const back = document.getElementById('trip-new-return').value;
  const adults = Number(document.getElementById('trip-new-adults').value) || 2;
  if (!dest || !depart) { toast('目的地與出發日期是必填的', 'error'); return; }
  try {
    const trip = await planPost('/api/trips', {
      destination: dest, depart_date: depart, return_date: back || null, adults,
    });
    toast('已建立', 'success');
    openTrip(trip.id);
  } catch (e) { toast(`建立失敗：${e.message}`, 'error'); }
}
