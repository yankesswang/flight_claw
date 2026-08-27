// ================= 當地行程 =================
// 訂了票之後，這幾天實際要去哪。掛在旅程詳情頁裡（trips.js 留了一個
// #trip-itinerary 容器），所以它不是一個新分頁 —— 行程沒有旅程就沒有意義。
//
// 這個模組只做三件事：把 /api/trips/{id}/itinerary 畫出來、把使用者的動作送回去、
// 然後**重新整份載入**。不做樂觀更新：一次拖拉會連動順序、時間、每一段移動、
// 還有塞不下的那幾個，前端自己算一遍就是把排程器抄第二份，而兩份遲早會不一樣。
// 一次 GET 換一份一定正確的畫面，很划算。

let _itin = null;          // 目前這趟的行程
let _itinTrip = null;      // trip id
let _itinDrag = null;      // 正在拖的 item id
// 'edit' 排行程用，'view' 拿給人看。同一份資料，兩種畫法 —— 展示模式裡沒有任何
// 會改到資料的按鈕，因為一個按到就會改行程的畫面，沒有人敢轉過去給別人看。
let _itinMode = 'view';

const ITIN_KIND_LABEL = {
  sight: '景點', food: '用餐', shop: '購物', activity: '體驗',
  rest: '休息', transport: '交通', stay: '住宿',
};

async function loadItinerary(tripId) {
  _itinTrip = tripId;
  const box = document.getElementById('trip-itinerary');
  if (!box) return;
  box.innerHTML = '<div class="panel"><div class="plan-empty">'
    + '<span class="spinner"></span> 載入行程…</div></div>';
  try {
    _itin = await planGet(`/api/trips/${encodeURIComponent(tripId)}/itinerary`);
  } catch (e) {
    box.innerHTML = `<div class="panel"><div class="notice error">${escapeHtml(e.message)}</div></div>`;
    return;
  }
  // 地圖資料跟行程一起載。它只讀 DB（座標、已經在快取裡的路線），不打 Google ——
  // 開一次分頁不該產生帳單，所以它可以無條件跟著載。
  if (typeof itmapLoad === 'function') await itmapLoad(tripId);
  renderItinerary();
  // 有一次規劃正在跑的話，把進度接回畫面上（不 await —— 畫面先出來）。
  if (!_itinProgressTimer) itinResumeProgress();
}

function renderItinerary() {
  const box = document.getElementById('trip-itinerary');
  if (!box || !_itin) return;
  const s = _itin.stats;

  const viewing = _itinMode === 'view';

  box.innerHTML = `
    <div class="panel">
      <div class="panel-title-row">
        <div>
          <div class="panel-title">當地行程</div>
          <div class="panel-sub">${viewing
            ? '照片與介紹來自 Google 地圖。這一頁可以直接列印帶著走。'
            : '一天一張卡。中間那幾段移動才是「這天塞不塞得下」的答案，所以它們跟景點一樣佔一行。'}</div>
        </div>
        <div class="itv-actions" style="display:flex;gap:6px;flex-wrap:wrap">
          <button class="btn btn-ghost btn-sm ${viewing ? 'active-view' : ''}"
            onclick="itinSetMode('view')">展示</button>
          <button class="btn btn-ghost btn-sm ${viewing ? '' : 'active-view'}"
            onclick="itinSetMode('edit')">編輯</button>
          ${viewing ? `
            <button class="btn btn-ghost btn-sm" onclick="window.print()">列印</button>`
          : `
            <button class="btn btn-primary btn-sm" onclick="itinGenerate()"
              title="讓 AI 決定每天去哪，程式算路線與時間">✨ 幫我排</button>
            <button class="btn btn-ghost btn-sm" onclick="itinMealOptions()"
              title="找附近評價高的幾家，標上價位與特色讓你自己選">🍜 找餐廳</button>
            <button class="btn btn-ghost btn-sm" onclick="itinScheduleAll()"
              title="每一天都重排順序（會覆蓋你手動拖的順序）">重排全部</button>
            <button class="btn btn-ghost btn-sm" onclick="itinRebuildDays()"
              title="旅程日期改過之後，重建天數">重建天數</button>`}
        </div>
      </div>

      <div id="itin-notice"></div>

      <div class="itin-head">
        <span style="font-size:12px;color:var(--muted)">
          ${s.day_count} 天 · ${s.item_count} 個點${
            s.unpositioned ? ` · <span style="color:var(--red)">${s.unpositioned} 個沒有座標</span>` : ''}
        </span>
      </div>

      ${viewing ? itineraryViewHtml(_itin) : `
        <div class="itin-basis">${escapeHtml(_itin.basis_note)}</div>

        ${itinGenerateBoxHtml()}

        ${itinSearchBoxHtml()}

        ${_itin.candidates.length ? `
          <div style="margin-bottom:16px">
            <div style="font-size:12px;font-weight:600;margin-bottom:6px">還沒排進哪一天</div>
            <div class="itin-pool">
              ${_itin.candidates.map(itinChipHtml).join('')}
            </div>
            <div style="font-size:11px;color:var(--muted);margin-top:6px">
              拖到下面任何一天，或用每天的「＋」直接加。</div>
          </div>` : ''}

        ${_itin.days.map(itinDayHtml).join('')
          || '<div class="plan-empty">這趟旅程還沒有日期，排不出天數。</div>'}`}
    </div>`;

  if (!viewing) itinBindDrag();
}

function itinChipHtml(item) {
  return `<span class="itin-chip" draggable="true" data-item="${item.id}">
    ${escapeHtml(item.name)}
    ${item.positioned ? '' : '<span title="沒有座標，排不進路線">⚠</span>'}
    <span class="x" onclick="itinDelete(${item.id})" title="刪除">✕</span>
  </span>`;
}

function itinDayHtml(day) {
  const t = day.totals;
  const stops = day.items.map((item, i) => itinStopHtml(item, i)).join('');
  const overflow = day.overflow.length ? `
    <div class="itin-overflow">
      <div class="h">排不下的 ${day.overflow.length} 個 —— 留著，沒有刪掉</div>
      ${day.overflow.map(o => `
        <div class="itin-over-row">
          <span>${escapeHtml(o.name)}</span>
          <span class="why">${escapeHtml(o.reason || '這天塞不下')}</span>
          <select onchange="itinMoveTo(${o.id}, this.value)"
                  style="font-size:11px;padding:2px 4px;background:var(--bg);
                         color:var(--text);border:1px solid var(--border);border-radius:4px">
            <option value="">移到…</option>
            ${_itin.days.map(d => d.day_index === day.day_index ? ''
              : `<option value="${d.day_index}">Day ${d.day_index}</option>`).join('')}
            <option value="null">退回候選</option>
          </select>
          <span class="x" style="cursor:pointer;color:var(--muted)"
                onclick="itinDelete(${o.id})" title="刪除">✕</span>
        </div>`).join('')}
    </div>` : '';

  const meals = (day.meals || []).map(m => `
    <div class="itin-stop meal">
      <div class="itin-time">${escapeHtml(m.start)}
        <span class="end">${escapeHtml(m.end)}</span></div>
      <div>
        <div class="itin-name">${escapeHtml(m.label)}（留了 ${m.minutes} 分，還沒決定去哪）</div>
        <div class="itin-meta">加一家餐廳進來就會取代這段時間；不加就照這段時間算。</div>
      </div>
      <div class="itin-acts"></div>
    </div>`).join('');

  return `
  <div class="itin-day" data-day="${day.day_index}">
    <div class="itin-day-head">
      <span class="itin-day-n">Day ${day.day_index}</span>
      <span class="itin-day-date">${day.date ? escapeHtml(day.date.slice(5)) : ''}${
        day.weekday_zh ? `（${day.weekday_zh}）` : ''}</span>
      <span class="itin-win">
        <input value="${escapeHtml(day.window_start)}"
               onchange="itinDayWindow(${day.day_index},'window_start',this.value)"
               title="這天幾點開始">–<input value="${escapeHtml(day.window_end)}"
               onchange="itinDayWindow(${day.day_index},'window_end',this.value)"
               title="這天幾點結束。這是你的耐受度，不是營業時間">
      </span>
      ${day.area && day.area.name ? `<span class="itin-flag ${
        day.area.kind === 'excursion' ? 'away' : ''}"
        title="${day.area.kind === 'excursion'
          ? `當日來回，單程約 ${day.area.one_way_min} 分鐘（來回已經從這天的時間裡扣掉）`
          : '基地城市裡的分區'}">${escapeHtml(day.area.name)}${
        day.area.kind === 'excursion' ? ` ↔${day.area.one_way_min}分` : ''}</span>` : ''}
      ${day.anchor ? `<span class="itin-flag">從 ${escapeHtml(day.anchor.name || '起點')} 出發</span>` : ''}
      <span class="itin-day-tot ${t.over_window ? 'over' : ''}">
        ${t.count ? `<b>${t.count}</b> 個點` : '空的'}
        ${t.travel_text ? ` · 移動 <b>~${escapeHtml(t.travel_text)}</b>` : ''}
        ${t.meal_min ? ` · 吃飯 <b>${t.meal_min} 分</b>` : ''}
        ${t.end_time ? ` · 到 <b>${escapeHtml(t.end_time)}</b>` : ''}
        ${t.home_by ? ` · 回住宿 <b>${escapeHtml(t.home_by)}</b>` : ''}
        ${t.free_min ? ` · <span class="itin-free">還空著 ${t.free_min} 分</span>` : ''}
      </span>
      <button class="btn btn-ghost btn-sm" onclick="itinScheduleDay(${day.day_index})"
        title="照地理位置重排這一天">重排</button>
      ${day.items.length > 1 ? `<button class="btn btn-ghost btn-sm"
        onclick="itmapTrace(${day.day_index})"
        title="向 Google 查這一天每一段的實際路線，畫在圖上。一段一次查詢，會花錢。"
        >描出實際路線</button>` : ''}
    </div>
    ${typeof itmapForDay === 'function' ? itmapForDay(day.day_index)
      : `<div class="itmap-embed-off">路線圖的程式沒有載到（這一頁可能是更新前開的）——
           重新整理一次（Cmd/Ctrl + Shift + R）就會出現。</div>`}

    ${(day.warnings || []).map(w => `<div class="itin-warn">${escapeHtml(w)}</div>`).join('')}

    <div class="itin-line" data-drop="${day.day_index}">
      ${stops || '<div class="plan-empty" style="padding:14px">這天還沒有安排。</div>'}
      ${meals}
    </div>

    ${overflow}

    <div class="itin-add">
      <input class="name" placeholder="地點名稱" id="itin-name-${day.day_index}"
             onkeydown="if(event.key==='Enter')itinAdd(${day.day_index})">
      <select id="itin-kind-${day.day_index}">
        ${Object.entries(ITIN_KIND_LABEL).map(([k, v]) =>
          `<option value="${k}">${v}</option>`).join('')}
      </select>
      <input class="ll" placeholder="緯度,經度（可留空）" id="itin-ll-${day.day_index}"
             title="M1 還沒接地理編碼，座標要自己貼。沒有座標的點照樣加得進去，只是排不進路線。">
      <button class="btn btn-track btn-sm" onclick="itinAdd(${day.day_index})">＋ 加入</button>
    </div>
  </div>`;
}

function itinStopHtml(item, index) {
  const leg = item.leg_in;
  const legHtml = leg ? `
    <div class="itin-leg itin-est">↓ ~${escapeHtml(leg.duration_text || '')}
      ${leg.travel_mode === 'WALK' ? '步行' : '搭車'}
      ${leg.distance_text ? ` · ${escapeHtml(leg.distance_text)}` : ''}
      ${leg.basis === 'estimated' ? ' <span title="直線距離換算，不是實際路線">（估算）</span>' : ''}
    </div>` : '';

  const flags = [];
  if (item.unroutable) flags.push('<span class="itin-flag warn">沒有座標</span>');
  if (item.hours_unknown) flags.push('<span class="itin-flag">營業時間未知</span>');
  if (item.wait_min) flags.push(`<span class="itin-flag">等開門 ${item.wait_min} 分</span>`);
  if (item.closes_before_done) flags.push('<span class="itin-flag warn">會待到打烊後</span>');

  return `${index > 0 ? legHtml : ''}
    <div class="itin-stop ${item.unroutable ? 'unrouted' : ''}"
         draggable="true" data-item="${item.id}">
      <div class="itin-time">
        ${item.planned_start ? escapeHtml(item.planned_start) : '—'}
        ${item.planned_end ? `<span class="end">${escapeHtml(item.planned_end)}</span>` : ''}
      </div>
      <div>
        <div class="itin-name">${escapeHtml(item.name)}${flags.join('')}</div>
        <div class="itin-meta">
          ${escapeHtml(ITIN_KIND_LABEL[item.kind] || item.kind)}
          ${item.address ? ` · ${escapeHtml(item.address)}` : ''}
          ${item.note ? ` · ${escapeHtml(item.note)}` : ''}
        </div>
      </div>
      <div class="itin-acts">
        <input class="itin-dwell" value="${item.dwell_min}" title="停留幾分鐘"
               onchange="itinDwell(${item.id}, this.value)">
        <button class="${item.locked ? 'on' : ''}" title="${
          item.locked ? '已釘住：重排不會移走它' : '釘住：這個一定要去'}"
          onclick="itinToggleLock(${item.id}, ${item.locked ? 'false' : 'true'})">📌</button>
        <button onclick="itinDelete(${item.id})" title="刪除">✕</button>
      </div>
    </div>`;
}

/* ---------- 拖拉 ----------
   原生 HTML5 DnD，不引第三方。丟下去之後把那一天的 id 順序整個送回伺服器，
   由它重算時間 —— 但**不重排順序**（schedule 的 optimise=false）。使用者剛拖完
   的東西又被最佳化彈回去，是這個功能最容易做成假的方式。 */

function itinBindDrag() {
  document.querySelectorAll('#trip-itinerary [draggable="true"]').forEach(el => {
    el.addEventListener('dragstart', e => {
      _itinDrag = Number(el.dataset.item);
      el.classList.add('dragging');
      e.dataTransfer.effectAllowed = 'move';
      // Firefox 不設 data 就不觸發 drag
      e.dataTransfer.setData('text/plain', String(_itinDrag));
    });
    el.addEventListener('dragend', () => {
      el.classList.remove('dragging');
      document.querySelectorAll('.itin-day.drag-over')
        .forEach(d => d.classList.remove('drag-over'));
    });
  });

  document.querySelectorAll('#trip-itinerary .itin-line').forEach(zone => {
    zone.addEventListener('dragover', e => {
      e.preventDefault();
      zone.closest('.itin-day').classList.add('drag-over');
    });
    zone.addEventListener('dragleave', () => {
      zone.closest('.itin-day').classList.remove('drag-over');
    });
    zone.addEventListener('drop', async e => {
      e.preventDefault();
      zone.closest('.itin-day').classList.remove('drag-over');
      if (_itinDrag == null) return;
      await itinDropInto(Number(zone.dataset.drop), _itinDrag, itinDropIndex(zone, e.clientY));
      _itinDrag = null;
    });
  });
}

// 丟在哪兩個之間：用每個既有項目的中線判斷，跟使用者眼睛看到的插入點一致。
function itinDropIndex(zone, y) {
  const stops = [...zone.querySelectorAll('.itin-stop')];
  for (let i = 0; i < stops.length; i++) {
    const box = stops[i].getBoundingClientRect();
    if (y < box.top + box.height / 2) return i;
  }
  return stops.length;
}

async function itinDropInto(dayIndex, itemId, position) {
  const day = _itin.days.find(d => d.day_index === dayIndex);
  if (!day) return;
  const ids = day.items.map(i => i.id).filter(id => id !== itemId);
  ids.splice(Math.min(position, ids.length), 0, itemId);
  try {
    // 跨天的話先搬過去，否則 reorder 找不到它。
    const from = _itin.days.find(d => d.items.some(i => i.id === itemId))
      || (_itin.candidates.some(c => c.id === itemId) ? { day_index: null } : null);
    if (!from || from.day_index !== dayIndex) {
      await planPost(`/api/trips/itinerary/items/${itemId}/move`, { day_index: dayIndex });
    }
    await planPost(
      `/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/days/${dayIndex}/reorder`,
      { item_ids: ids });
  } catch (e) {
    notice('itin-notice', e.message);
  }
  await loadItinerary(_itinTrip);
}

/* ---------- 動作 ---------- */

// 改完東西之後重算時間，但不重排順序 —— 使用者沒有要求重排。
async function itinRecalc(dayIndex) {
  if (dayIndex == null) return;
  await planPost(`/api/trips/${encodeURIComponent(_itinTrip)}`
    + `/itinerary/days/${dayIndex}/schedule?optimise=false`, {});
}

function itinDayOf(itemId) {
  const day = _itin.days.find(d =>
    d.items.some(i => i.id === itemId) || d.overflow.some(i => i.id === itemId));
  return day ? day.day_index : null;
}

async function itinAdd(dayIndex) {
  const name = (document.getElementById(`itin-name-${dayIndex}`).value || '').trim();
  if (!name) return;
  const kind = document.getElementById(`itin-kind-${dayIndex}`).value;
  const raw = (document.getElementById(`itin-ll-${dayIndex}`).value || '').trim();
  let lat = null, lon = null;
  if (raw) {
    const parts = raw.split(/[,\s]+/).map(Number);
    if (parts.length === 2 && parts.every(n => Number.isFinite(n))) {
      [lat, lon] = parts;
    } else {
      notice('itin-notice', '座標看不懂 —— 要「緯度,經度」，例如 35.0036,135.7786。'
        + '先不填也可以，之後補。');
      return;
    }
  }
  try {
    await planPost(`/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/items`,
      { name, kind, day_index: dayIndex, lat, lon });
    await itinRecalc(dayIndex);
  } catch (e) {
    notice('itin-notice', e.message);
  }
  await loadItinerary(_itinTrip);
}

async function itinDelete(itemId) {
  const day = itinDayOf(itemId);
  try {
    await fetch(`${API}/api/trips/itinerary/items/${itemId}`, { method: 'DELETE' });
    await itinRecalc(day);
  } catch (e) {
    notice('itin-notice', e.message);
  }
  await loadItinerary(_itinTrip);
}

async function itinToggleLock(itemId, locked) {
  await itinPatchItem(itemId, { locked });
}

async function itinDwell(itemId, value) {
  const minutes = Number(value);
  if (!Number.isFinite(minutes) || minutes < 5 || minutes > 480) {
    notice('itin-notice', '停留時間要在 5–480 分之間。');
    await loadItinerary(_itinTrip);
    return;
  }
  await itinPatchItem(itemId, { dwell_min: minutes });
}

async function itinPatchItem(itemId, body) {
  const day = itinDayOf(itemId);
  try {
    const res = await fetch(`${API}/api/trips/itinerary/items/${itemId}`, {
      method: 'PATCH', headers: { 'content-type': 'application/json' },
      body: JSON.stringify(body),
    });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || res.statusText);
    await itinRecalc(day);
  } catch (e) {
    notice('itin-notice', e.message);
  }
  await loadItinerary(_itinTrip);
}

async function itinMoveTo(itemId, value) {
  const from = itinDayOf(itemId);
  const target = value === 'null' ? null : Number(value);
  if (value === '') return;
  try {
    await planPost(`/api/trips/itinerary/items/${itemId}/move`, { day_index: target });
    await itinRecalc(from);
    await itinRecalc(target);
  } catch (e) {
    notice('itin-notice', e.message);
  }
  await loadItinerary(_itinTrip);
}

async function itinDayWindow(dayIndex, field, value) {
  if (!/^\d{1,2}:\d{2}$/.test(value)) {
    notice('itin-notice', '時間要寫成 09:00 這種格式。');
    await loadItinerary(_itinTrip);
    return;
  }
  try {
    const res = await fetch(
      `${API}/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/days/${dayIndex}`, {
        method: 'PATCH', headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ [field]: value }),
      });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || res.statusText);
    await itinRecalc(dayIndex);
  } catch (e) {
    notice('itin-notice', e.message);
  }
  await loadItinerary(_itinTrip);
}

async function itinScheduleDay(dayIndex) {
  try {
    await planPost(
      `/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/days/${dayIndex}/schedule`, {});
  } catch (e) {
    notice('itin-notice', e.message);
  }
  await loadItinerary(_itinTrip);
}

async function itinScheduleAll() {
  try {
    await planPost(`/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/schedule`, {});
  } catch (e) {
    notice('itin-notice', e.message);
  }
  await loadItinerary(_itinTrip);
}

async function itinRebuildDays() {
  try {
    const result = await planPost(
      `/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/rebuild-days`, {});
    if (result.released) {
      notice('itin-notice',
        `${result.released} 個點退回候選池 —— 它們原本在已經不存在的那幾天，沒有被刪掉。`,
        'ok');
    }
  } catch (e) {
    notice('itin-notice', e.message);
  }
  await loadItinerary(_itinTrip);
}


/* ---------- 模式切換 ---------- */

function itinSetMode(mode) {
  _itinMode = mode;
  renderItinerary();
  window.scrollTo({ top: document.getElementById('trip-itinerary').offsetTop - 20,
                    behavior: 'smooth' });
}

/* ---------- 用名字找地點 ----------
   手貼座標是 M1 的權宜之計。從搜尋結果加進來的點會一起帶著營業時間、照片、
   評分與 Google 自己寫的介紹 —— 那正是手貼座標永遠拿不到的東西，也是排程能
   擋掉公休日的前提。 */

function itinSearchBoxHtml() {
  return `
    <div class="itin-add" style="border-top:none;border-bottom:1px solid var(--border);
         margin-bottom:14px">
      <input class="name" id="itin-q" placeholder="用名字找地點，例：大阪城、難波 拉麵"
             onkeydown="if(event.key==='Enter')itinSearch()">
      <select id="itin-q-day">
        <option value="">加到哪一天…</option>
        ${_itin.days.map(d => `<option value="${d.day_index}">Day ${d.day_index}</option>`).join('')}
      </select>
      <button class="btn btn-primary btn-sm" onclick="itinSearch()">搜尋</button>
      <div id="itin-results" style="flex:1 1 100%"></div>
    </div>`;
}

async function itinSearch() {
  const query = (document.getElementById('itin-q').value || '').trim();
  if (!query) return;
  const box = document.getElementById('itin-results');
  box.innerHTML = '<div class="plan-empty"><span class="spinner"></span> 搜尋中…</div>';
  let result;
  try {
    result = await planPost(
      `/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/search-places`,
      { query, limit: 5 });
  } catch (e) {
    box.innerHTML = `<div class="notice error">${escapeHtml(e.message)}</div>`;
    return;
  }
  if (!result.places.length) {
    box.innerHTML = '<div class="plan-empty">查無這個地點。換個講法，或把區域寫進去。</div>';
    return;
  }
  box.innerHTML = result.places.map(p => `
    <div class="itin-over-row" style="gap:10px">
      ${p.photo && p.photo.name
        ? `<img src="${API}/api/maps/photo?name=${encodeURIComponent(p.photo.name)}&max_width=160"
               style="width:52px;height:40px;object-fit:cover;border-radius:4px" loading="lazy"
               onerror="this.remove()">` : ''}
      <span style="flex:1">
        <b>${escapeHtml(p.name)}</b>
        ${p.rating ? `<span style="color:var(--gold2)"> ★${p.rating}</span>` : ''}
        <div class="why">${escapeHtml(p.address || '')}</div>
      </span>
      <button class="btn btn-track btn-sm"
              onclick="itinAddPlace('${escapeHtml(p.place_id)}')">加入</button>
    </div>`).join('')
    + (result.name_note ? `<div class="notice error">${escapeHtml(result.name_note)}</div>` : '');
}

async function itinAddPlace(placeId) {
  const day = document.getElementById('itin-q-day').value;
  try {
    await planPost(`/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/items/from-place`,
      { place_id: placeId, day_index: day ? Number(day) : null });
    if (day) await itinRecalc(Number(day));
  } catch (e) {
    notice('itin-notice', e.message);
  }
  await loadItinerary(_itinTrip);
}


/* ---------- 自動排 ----------
   AI 決定去哪，程式決定怎麼走。空的天數才會被填 —— 手排過的東西不會被一鍵蓋掉，
   除非明確勾了覆蓋。 */

function itinGenerateBoxHtml() {
  const empty = _itin.days.filter(d => !d.items.length && !d.overflow.length).length;
  return `
    <div class="itin-add" style="border-top:none;border-bottom:1px solid var(--border);
         margin-bottom:14px;align-items:flex-start">
      <input class="name" id="itin-pref" style="flex:1 1 100%"
             placeholder="想怎麼玩？例：想看古蹟和老街、帶小孩一天不要走太多、要吃在地小吃"
             onkeydown="if(event.key==='Enter')itinGenerate()">
      <label style="font-size:12px;color:var(--muted);display:flex;align-items:center;gap:5px"
             title="每天排幾個點預設是算出來的：時間窗扣掉來回車程與吃飯，再除以平均停留。
出遠門的那天自己會排得比較少。填了數字就照你的數字排。">
        每天 <input id="itin-ppd" type="number" min="1" max="8" placeholder="自動"
                   style="width:56px;padding:4px;background:var(--bg);color:var(--text);
                          border:1px solid var(--border);border-radius:4px"> 個點
      </label>
      <label style="font-size:12px;color:var(--muted);display:flex;align-items:center;gap:5px">
        節奏 <select id="itin-pace"
                   style="padding:4px;background:var(--bg);color:var(--text);
                          border:1px solid var(--border);border-radius:4px">
          ${(_itin.paces || [{ key: 'normal', label: '適中' }]).map(p =>
            `<option value="${p.key}" ${p.key === 'normal' ? 'selected' : ''}>${escapeHtml(p.label)}</option>`).join('')}
        </select>
      </label>
      <label style="font-size:12px;color:var(--muted);display:flex;align-items:center;gap:5px">
        <input id="itin-overwrite" type="checkbox"> 覆蓋已排好的（釘選的仍會留著）
      </label>
      <button class="btn btn-primary btn-sm" onclick="itinGenerate()">✨ 幫我排</button>
      <div style="flex:1 1 100%;font-size:11px;color:var(--muted)">
        ${empty ? `目前有 ${empty} 天是空的，會排這幾天。` : '每天都有安排了，要重排請勾「覆蓋」。'}
        AI 決定去哪（先決定整趟去哪幾區、哪幾天出遠門，再決定每天的地點），
        時間、順序、路線由程式與 Google 算 —— 它寫的時間不會出現在你的行程上。
        吃飯的時間會先留出來，車程會從那一天的時間裡扣掉。
      </div>
      <div id="itin-gen-result" style="flex:1 1 100%"></div>
    </div>`;
}

/* ---------- 進度：它在動嗎、還要多久 ----------
   原本這裡只有一句「這會花幾十秒」跟一個轉圈圈，而十五天要跑兩三分鐘。
   三個問題全部沒有答案：它在動嗎、還要多久、是不是掛了 ——
   **一個卡住的請求跟一個正在做事的請求，轉圈圈長得一模一樣。**

   伺服器每一步都寫進 itinerary_jobs，這裡每 1.5 秒問一次。跟 jobs.js 對背景掃描
   做的是同一件事，只是這裡的工作還在請求裡跑，所以輪詢只為了看，不為了接手。 */

const ITIN_PROGRESS_MS = 1500;
let _itinProgressTimer = null;

const ITIN_PHASE_LABEL = {
  shape: '想這趟的形狀',
  areas: '查各區車程',
  places: '挑地方、查座標',
  schedule: '算順序與路線',
};

function itinProgressHtml(p) {
  if (!p) {
    return '<div class="plan-empty"><span class="spinner"></span> 正在開始…</div>';
  }
  // percent 是 null 的時候**不畫百分比**，畫一條跑馬燈。一條假的進度條比沒有
  // 進度條更糟：使用者會照著它決定要不要繼續等。
  const known = typeof p.percent === 'number';
  const phase = ITIN_PHASE_LABEL[p.phase] || '進行中';
  const mins = Math.floor((p.elapsed_seconds || 0) / 60);
  const secs = (p.elapsed_seconds || 0) % 60;
  const elapsed = mins ? `${mins} 分 ${secs} 秒` : `${secs} 秒`;
  return `
    <div class="itin-prog">
      <div class="itin-prog-top">
        <span class="spinner"></span>
        <b>${escapeHtml(phase)}</b>
        ${known ? `<span class="itin-prog-pct">${p.percent}%</span>
          <span class="itin-prog-count">${p.done}/${p.total} 步</span>` : ''}
        <span class="itin-prog-time">已經跑了 ${elapsed}</span>
      </div>
      <div class="job-progress ${known ? '' : 'indeterminate'}">
        <div class="job-progress-fill" ${known ? `style="width:${p.percent}%"` : ''}></div>
      </div>
      <div class="itin-prog-now">${escapeHtml(p.current || '…')}</div>
      ${known ? '' : `<div class="itin-prog-hint">
        還在決定要排幾天、每天幾個點 —— 算得出總量才會有百分比。</div>`}
      ${p.status === 'stale' ? `<div class="notice error" style="margin-top:6px">
        超過 ${Math.round((p.stale_after_seconds || 180) / 60)} 分鐘沒有新的進度，
        這一次可能已經中斷了（伺服器重啟或連線斷掉）。已經排好的天數留著，
        再按一次「幫我排」會接著排。</div>` : ''}
    </div>`;
}

async function itinPollProgress() {
  // 編輯模式有那一塊結果區，展示模式沒有 —— 但正在跑的規劃在兩邊都該看得到，
  // 不然重新整理之後切到展示模式，畫面就變成「什麼都沒發生」。
  const box = document.getElementById('itin-gen-result')
           || document.getElementById('itin-notice');
  if (!box || !_itinTrip) return null;
  try {
    const p = await planGet(
      `/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/generate/progress`);
    if (p.status === 'idle') return p;
    box.innerHTML = itinProgressHtml(p);
    return p;
  } catch (_) {
    return null;      // 進度看不到不該打斷正在跑的規劃
  }
}

function itinStartProgress() {
  itinStopProgress();
  itinPollProgress();
  _itinProgressTimer = setInterval(itinPollProgress, ITIN_PROGRESS_MS);
}

/* 重新整理、或切去別的分頁再回來的時候，把正在跑的那一次接回畫面上。
   少了這個，一次還在跑的規劃在重新整理之後看起來就像沒發生過 —— 然後使用者
   會再按一次，於是同一趟被排兩遍（而第二次會因為天數不空而什麼都不做，
   更讓人以為壞了）。 */
async function itinResumeProgress() {
  const p = await itinPollProgress();
  if (!p || !p.active) return;
  itinStopProgress();
  _itinProgressTimer = setInterval(async () => {
    const next = await itinPollProgress();
    if (next && !next.active) {
      itinStopProgress();
      await loadItinerary(_itinTrip);
    }
  }, ITIN_PROGRESS_MS);
}

function itinStopProgress() {
  if (_itinProgressTimer) { clearInterval(_itinProgressTimer); _itinProgressTimer = null; }
}

async function itinGenerate() {
  const box = document.getElementById('itin-gen-result');
  const btns = document.querySelectorAll('#trip-itinerary button');
  btns.forEach(b => b.disabled = true);
  box.innerHTML = itinProgressHtml(null);
  itinStartProgress();
  let result;
  try {
    result = await planPost(`/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/generate`, {
      preferences: (document.getElementById('itin-pref').value || '').trim(),
      // 空的就是「自動」：由時間反推，不是預設 3。
      places_per_day: Number(document.getElementById('itin-ppd').value) || null,
      pace: document.getElementById('itin-pace').value || 'normal',
      overwrite: document.getElementById('itin-overwrite').checked,
    });
  } catch (e) {
    itinStopProgress();
    btns.forEach(b => b.disabled = false);
    box.innerHTML = `<div class="notice error">${escapeHtml(e.message)}</div>`;
    return;
  }
  itinStopProgress();
  await loadItinerary(_itinTrip);

  const after = document.getElementById('itin-gen-result');
  if (!after) return;
  if (!result.generated) {
    after.innerHTML = `<div class="notice">${escapeHtml(result.reason || '')}</div>`;
    return;
  }
  // 查無的要講出來。模型講出一個不存在的餐廳是常態，靜靜少一個點的話，
  // 使用者只會覺得「怎麼這天特別空」。
  const missing = (result.missing || []).length ? `
    <div class="notice error" style="margin-top:6px">
      有 ${result.missing.length} 個 AI 提的地方 Google 查不到，沒有排進去
      （也沒有拿別家頂替）：
      ${result.missing.map(m => `Day ${m.day}「${escapeHtml(m.name)}」`).join('、')}
    </div>` : '';
  // 名字對不上但仍排進去的，一定要講。「你要的是古城區、實際排的是 Intramuros」
  // 通常是對的，但也可能不是 —— 不講的話，幫上忙的修正跟答非所問長得一模一樣。
  const resolved = (result.resolved || []).length ? `
    <div class="notice" style="margin-top:6px">
      這幾個 Google 查到的名字跟 AI 說的不一樣，已照查到的排進去 ——
      不對就自己換掉：
      ${result.resolved.map(r =>
        `Day ${r.day}「${escapeHtml(r.asked_for)}」→「${escapeHtml(r.resolved_as)}」`).join('、')}
    </div>` : '';
  after.innerHTML = `
    <div class="notice ok">排好了：加了 ${result.added.length} 個地方
      （${escapeHtml(result.model || '')}）。時間與路線是 Google 算的，
      花了 ${result.budget_used || 0} 次地點查詢。</div>
    ${itinShapeResultHtml(result.shape, result.stopped_at)}
    ${resolved}
    ${missing}`;
}


/* ---------- 規劃結果：整趟的形狀 ----------
   使用者說「我想去天橋立」而它沒有出現在行程上時，這裡就是他要看的東西。
   靜靜地不排，跟排不下是兩種訊息，而後者他可以反駁（「那我住一晚」）。 */

function itinShapeResultHtml(shape, stoppedAt) {
  if (!shape) return '';
  const areas = (shape.areas || []).filter(a => a.name);
  const away = areas.filter(a => a.kind === 'excursion');
  const skipped = shape.skipped || [];
  const notes = shape.notes || [];
  return `
    ${areas.length ? `<div class="notice" style="margin-top:6px">
      <b>整趟的形狀</b>：${away.length
        ? `${away.length} 天出遠門（${away.map(a =>
            `Day ${a.day} ${escapeHtml(a.name)} 單程 ${a.one_way_min} 分${
              a.basis === 'estimated' ? '（估算）' : ''}`).join('、')}），`
        : ''}其餘的天在基地城市的
      ${[...new Set(areas.filter(a => a.kind !== 'excursion').map(a => a.name))]
        .map(escapeHtml).join('、')}。
      ${shape.base ? `起點：${escapeHtml(shape.base.name)}` : ''}
    </div>` : ''}
    ${skipped.length ? `<div class="notice" style="margin-top:6px">
      這幾個地方沒有排進去，理由在後面 ——
      ${skipped.map(s => `「${escapeHtml(s.name || '?')}」${escapeHtml(s.reason || '')}`).join('；')}
    </div>` : ''}
    ${notes.length ? `<div style="font-size:11px;color:var(--muted);margin-top:6px">
      ${notes.map(escapeHtml).join(' ')}</div>` : ''}
    ${stoppedAt ? `<div class="notice error" style="margin-top:6px">
      地點查詢的額度用完了，從 Day ${stoppedAt} 開始沒有排 ——
      已經排好的那幾天留著，再按一次「幫我排」會接著排。</div>` : ''}`;
}


/* ---------- 只補餐廳 ----------
   使用者的話：「沒有幫我找吃飯的選項」。而他的行程已經排好了，缺的只是餐廳 ——
   叫他整趟重排會丟掉他排好的東西，還要花上百次地點查詢。一天最多兩次搜尋
   就能解決的事，不該用那個價錢。 */

async function itinFillMeals() {
  const box = document.getElementById('itin-gen-result')
           || document.getElementById('itin-notice');
  const btns = document.querySelectorAll('#trip-itinerary button');
  if (!box) return;

  // 先問缺哪幾餐（不花錢），讓使用者知道要買什麼再決定按不按。
  let gaps;
  try {
    const res = await planGet(
      `/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/meal-gaps`);
    gaps = res.gaps || [];
  } catch (e) {
    box.innerHTML = `<div class="notice error">${escapeHtml(e.message)}</div>`;
    return;
  }
  if (!gaps.length) {
    box.innerHTML = '<div class="notice">每一天該吃的都有著落了。</div>';
    return;
  }
  const meals = gaps.reduce((n, g) => n + g.missing.length, 0);
  if (!confirm(`有 ${gaps.length} 天缺 ${meals} 餐，會去 Google 查 ${meals} 次。要補嗎？`)) {
    return;
  }

  btns.forEach(b => b.disabled = true);
  box.innerHTML = itinProgressHtml(null);
  itinStartProgress();
  let result;
  try {
    result = await planPost(
      `/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/fill-meals`,
      { preferences: (document.getElementById('itin-pref')?.value || '').trim() });
  } catch (e) {
    itinStopProgress();
    btns.forEach(b => b.disabled = false);
    box.innerHTML = `<div class="notice error">${escapeHtml(e.message)}</div>`;
    return;
  }
  itinStopProgress();
  await loadItinerary(_itinTrip);

  const after = document.getElementById('itin-gen-result');
  if (!after) return;
  // 查無的要講。模型講出一家不存在的餐廳是常態 —— 靜靜少一餐的話，
  // 使用者只會覺得「怎麼還是沒有」。
  const missed = (result.missing || []).length ? `
    <div class="notice error" style="margin-top:6px">
      有 ${result.missing.length} 家 Google 查不到，沒有排進去（也沒有拿別家頂替）：
      ${result.missing.map(m => `Day ${m.day}「${escapeHtml(m.name)}」`).join('、')}
    </div>` : '';
  after.innerHTML = `
    <div class="notice ok">補了 ${(result.added || []).length} 家餐廳
      （${escapeHtml(result.model || '')}，花了 ${result.budget_used || 0} 次查詢）。
      時間已經重算，順序沒有動。</div>
    ${missed}`;
}


/* ---------- 找餐廳：給幾家，讓使用者自己選 ----------
   上一版是「模型講一家店名 → 我們去查」，而模型會講出不存在的店：查無那一餐就
   補不上，查到「像那家」的另一家更糟。

   這一版把問題交給 Google 的排名、選擇交給使用者：一餐一次搜尋，拿回四五家真的
   存在、真的有評分的店，把 Google 的欄位原樣攤出來（評分／則數／價位／類型／
   它自己寫的那句介紹）。**沒有一個字是生成的**，所以「編一家店」這種失敗
   在這條路上不存在。 */

let _itinMeals = null;

async function itinMealOptions() {
  const box = document.getElementById('itin-gen-result')
           || document.getElementById('itin-notice');
  if (!box) return;

  let gaps;
  try {
    const res = await planGet(
      `/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/meal-gaps`);
    gaps = res.gaps || [];
  } catch (e) {
    box.innerHTML = `<div class="notice error">${escapeHtml(e.message)}</div>`;
    return;
  }
  if (!gaps.length) {
    box.innerHTML = '<div class="notice">每一天該吃的都有著落了。</div>';
    return;
  }
  const meals = gaps.reduce((n, g) => n + g.missing.length, 0);
  // 會花錢的按鈕不該在按下去之後才說要花多少。
  if (!confirm(`有 ${gaps.length} 天缺 ${meals} 餐。`
      + `每一餐查一次 Google（共 ${meals} 次），每餐給你幾家附近評價高的挑。要查嗎？`)) {
    return;
  }

  box.innerHTML = '<div class="plan-empty"><span class="spinner"></span> '
    + `正在找 ${meals} 餐的附近餐廳…`;
  try {
    _itinMeals = await planPost(
      `/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/meal-options`,
      { preferences: (document.getElementById('itin-pref')?.value || '').trim() });
  } catch (e) {
    box.innerHTML = `<div class="notice error">${escapeHtml(e.message)}</div>`;
    return;
  }
  itinRenderMealOptions();
}

function itinRenderMealOptions() {
  const box = document.getElementById('itin-gen-result')
           || document.getElementById('itin-notice');
  if (!box || !_itinMeals) return;
  if (_itinMeals.error) {
    box.innerHTML = `<div class="notice error">${escapeHtml(_itinMeals.error)}</div>`;
    return;
  }
  const meals = (_itinMeals.meals || []).filter(m => (m.candidates || []).length
                                                  || m.note);
  if (!meals.length) {
    box.innerHTML = '<div class="notice">沒有找到候選。</div>';
    return;
  }
  box.innerHTML = `
    <div class="meal-pick">
      <div class="meal-pick-basis">${escapeHtml(_itinMeals.basis || '')}</div>
      ${meals.map(itinMealBlockHtml).join('')}
    </div>`;
}

function itinMealBlockHtml(meal) {
  const head = `
    <div class="meal-pick-head">
      <b>Day ${meal.day_index}</b>
      <span class="meal-pick-slot">${escapeHtml(meal.label)}</span>
      ${meal.anchor && meal.anchor.name
        ? `<span class="meal-pick-near">找「${escapeHtml(meal.anchor.name)}」附近</span>` : ''}
      ${meal.query ? `<span class="meal-pick-q">搜尋：${escapeHtml(meal.query)}</span>` : ''}
    </div>`;
  if (!(meal.candidates || []).length) {
    return `<div class="meal-pick-block">${head}
      <div class="meal-pick-none">${escapeHtml(meal.note || '沒有找到候選。')}</div></div>`;
  }
  return `<div class="meal-pick-block">${head}
    <div class="meal-pick-cards">
      ${meal.candidates.map(c => itinMealCardHtml(meal, c)).join('')}
    </div></div>`;
}

function itinMealCardHtml(meal, c) {
  // 每一個數字都標明是誰說的。評分是 Google 的，走路時間是我們估的。
  const bits = [
    c.rating ? `<span class="meal-rate">★ ${c.rating}</span>${
      c.review_count ? `<span class="meal-dim">（${c.review_count.toLocaleString()} 則）</span>` : ''}` : null,
    c.price ? `<span class="meal-price" title="Google 的價位分級">${
      escapeHtml(c.price.symbol)}<span class="meal-dim"> ${escapeHtml(c.price.label)}</span></span>` : null,
    c.type ? `<span class="meal-dim">${escapeHtml(c.type)}</span>` : null,
    c.walk ? `<span class="meal-dim" title="直線距離換算，不是實際路線">從${
      escapeHtml((meal.anchor && meal.anchor.name) || '上一站')}~${
      escapeHtml(c.walk.text || '')}</span>` : null,
    c.hours_unknown ? '<span class="itv-tag warn">營業時間未知</span>' : null,
  ].filter(Boolean).join('');

  const photo = c.photo_name ? `
    <img class="meal-photo" src="${API}/api/maps/photo?name=${
      encodeURIComponent(c.photo_name)}&max_width=320" alt="" loading="lazy"
      onerror="this.remove()">` : '';

  return `
    <div class="meal-card">
      ${photo}
      <div class="meal-card-body">
        <div class="meal-name">${escapeHtml(c.name || '')}</div>
        <div class="meal-meta">${bits}</div>
        ${c.summary ? `<div class="meal-sum">${escapeHtml(c.summary)}
          <span class="meal-dim">— Google</span></div>` : ''}
        <div class="meal-acts">
          <button class="btn btn-track btn-sm"
            onclick="itinPickMeal(${meal.day_index}, '${meal.slot}', '${
              escapeHtml(c.place_id)}', this)">選這家</button>
          ${c.website ? `<a class="meal-link" href="${escapeHtml(c.website)}"
            target="_blank" rel="noopener">官網 ↗</a>` : ''}
        </div>
      </div>
    </div>`;
}

async function itinPickMeal(dayIndex, slot, placeId, btn) {
  if (btn) { btn.disabled = true; btn.textContent = '加入中…'; }
  try {
    await planPost(
      `/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/meal-options/pick`,
      { day_index: dayIndex, slot, place_id: placeId });
  } catch (e) {
    if (btn) { btn.disabled = false; btn.textContent = '選這家'; }
    notice('itin-notice', e.message);
    return;
  }
  // 選完就把那一餐從清單裡拿掉 —— 留著會讓人以為還沒加進去。
  _itinMeals.meals = (_itinMeals.meals || []).filter(
    m => !(m.day_index === dayIndex && m.slot === slot));
  await loadItinerary(_itinTrip);
  itinRenderMealOptions();
}


/* 全部用排第一的。**0 次計費呼叫** —— 候選在上一步已經拿回來了，
   這裡只是把選擇寫進行程。給的是「不想選 25 次」的那條路，而它跟自己挑走的是
   同一份候選，不是另一套邏輯。 */
async function itinPickAllMeals() {
  const meals = (_itinMeals?.meals || []).filter(m => (m.candidates || []).length);
  if (!meals.length) return;
  const box = document.getElementById('itin-gen-result')
           || document.getElementById('itin-notice');
  let done = 0, failed = [];
  for (const meal of meals) {
    if (box) box.innerHTML = '<div class="plan-empty"><span class="spinner"></span> '
      + `正在加入…（${done + 1}/${meals.length}）</div>`;
    try {
      await planPost(
        `/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/meal-options/pick`,
        { day_index: meal.day_index, slot: meal.slot,
          place_id: meal.candidates[0].place_id });
      done += 1;
    } catch (e) {
      failed.push(`Day ${meal.day_index} ${meal.label}：${e.message}`);
    }
  }
  _itinMeals.meals = [];
  await loadItinerary(_itinTrip);
  const after = document.getElementById('itin-gen-result');
  if (after) {
    after.innerHTML = `<div class="notice ok">加了 ${done} 家餐廳，時間已經重算，
      順序沒有動。</div>` + (failed.length
        ? `<div class="notice error" style="margin-top:6px">${
            failed.map(escapeHtml).join('；')}</div>` : '');
  }
}
