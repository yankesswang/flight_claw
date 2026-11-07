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
    host.innerHTML = `<div class="plan-empty">現在沒有需要你動作的事。
      這裡只會出現「說得出為什麼是今天」的提醒 —— 沒有消息就是沒有消息，不會用日常報價填版面。</div>`;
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
        <div class="trip-title-row">
          <div class="page-title" id="trip-title">${escapeHtml(t.name)}</div>
          <button class="btn btn-ghost btn-sm trip-rename" onclick="startRenameTrip()"
                  title="改名稱">✎ 改名稱</button>
        </div>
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
    await openTrip(trip.id);
    // 開在旅程頁的最上面，使用者還是要自己找一次「當地行程」在哪 ——
    // 捲過去，讓那顆「幫我排」就在眼前。
    const host = document.getElementById('trip-itinerary');
    if (host) host.scrollIntoView({ behavior: 'smooth', block: 'start' });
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
    toast('名稱改好了', 'success');
    loadTrips();                                         // 清單上的卡片也要跟著換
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
