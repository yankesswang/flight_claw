// ================= 當地行程 =================
// 訂了票之後，這幾天實際要去哪。掛在旅程詳情頁裡（trips.js 留了一個
// #trip-itinerary 容器），所以它不是一個新分頁 —— 行程沒有旅程就沒有意義。
//
// 這個模組只做三件事：把 /api/trips/{id}/itinerary 畫出來、把使用者的動作送回去、
// 然後**重新整份載入**。不做樂觀更新：一次拖拉會連動順序、時間、每一段移動、
// 還有塞不下的那幾個，前端自己算一遍就是把排程器抄第二份，而兩份遲早會不一樣。
// 一次 GET 換一份一定正確的畫面，很划算。

// 曾經分「展示」「編輯」兩套畫法（同一份資料，兩種排版），現在合成一套：
// 版面照展示模式（照片、留白、可列印），編輯的入口收進每個項目/每一天旁邊的
// 小按鈕，點了才跳出表單（modal）。展示模式原本「沒有任何會改資料的按鈕」的
// 規則因此鬆了一格，但那些按鈕跟地圖／官網連結一樣收在 `.itv-links` 裡，
// 列印（`@media print`）時仍然整排隱藏 —— 印出來或截圖給同行的人看的那份，
// 還是乾淨的。
let _itin = null;          // 目前這趟的行程
let _itinTrip = null;      // trip id
let _itinDrag = null;      // 正在拖的 item id
let _itinStayAdvice = null; // 由目前行程座標算出的住宿區域
let _itinResearch = null;  // 爬文＋YT 功課結果
let _itinResearchHistory = []; // 這趟旅程歷史功課紀錄
let _itinResearchFilterCat = 'all';
let _itinResearchFilterSrc = 'all';
let _itinResearchAdded = new Set();
let _itinResearchOpen = false;
let _itinResearchTimer = null;

const ITIN_KIND_LABEL = {
  sight: '景點', food: '用餐', shop: '購物', activity: '體驗',
  rest: '休息', transport: '交通', stay: '住宿',
};

/* 一張餐廳卡片說「用餐」，另一張也說「用餐」—— 於是一天裡的午餐跟晚餐長得
   一模一樣，使用者只能自己去對時間。餐期的名字後端一直有回（`plan().meal_slots`），
   只是沒有人拿來用。 */
function itinSafeHttpUrl(url) {
  const raw = String(url == null ? '' : url).trim();
  return /^https?:\/\//i.test(raw) ? raw : '';
}

if (typeof document !== 'undefined') {
  document.addEventListener('click', (e) => {
    const el = e.target.closest?.('[data-itin-action]');
    if (!el) return;
    const act = el.dataset.itinAction;
    if (act === 'agent-example') {
      itinAgentExample(el.dataset.example || '');
    } else if (act === 'add-place') {
      itinAddPlace(el.dataset.placeId || '');
    } else if (act === 'pick-meal') {
      itinPickMeal(Number(el.dataset.dayIndex), el.dataset.slot || '', el.dataset.placeId || '', el);
    } else if (act === 'pick-meal-name') {
      itinPickMealByName(Number(el.dataset.dayIndex), el.dataset.slot || '', el.dataset.mealName || '', el);
    } else if (act === 'tb-detail') {
      itinTbDetail(el, el.dataset.url || '');
    } else if (act === 'research-add') {
      itinAddResearchedSpot(Number(el.dataset.spotIdx), el);
    } else if (act === 'research-cat') {
      _itinResearchFilterCat = el.dataset.cat || 'all';
      itinRenderResearchResults();
    } else if (act === 'research-src') {
      _itinResearchFilterSrc = el.dataset.src || 'all';
      itinRenderResearchResults();
    } else if (act === 'research-history') {
      itinSelectResearchHistory(el.dataset.cacheKey || '');
    }
  });
}

function itinMealLabel(slot) {
  if (!slot) return null;
  const meal = ((_itin && _itin.meal_slots) || []).find(m => m.slot === slot);
  return meal ? meal.label : slot;
}

async function loadItinerary(tripId) {
  if (_itinTrip !== tripId) {
    _itinStayAdvice = null;
    _itinResearch = null;
    _itinResearchHistory = [];
    _itinResearchAdded = new Set();
    _itinResearchOpen = false;
  }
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
  const missingMedia = _itin.days.some(d => (d.items || []).some(it => !it.photo_name || !it.summary));

  box.innerHTML = `
    <div class="panel">
      <div class="plan-heading">
        <h2>每日行程</h2>
        <div class="plan-review"></div>
        <button type="button" class="plan-toggle" aria-controls="trip-planning-tools" aria-expanded="false"
          onclick="itinToggleSettings(this)">${icon('sliders',{size:16})} 規劃工具 ${icon('chevronDown',{size:15})}</button>
      </div>
      <div id="trip-planning-tools" hidden>
        <div class="itv-actions itin-toolbar">
          <button class="btn btn-primary btn-sm" type="button"
            data-itin-workbench="itin-generate-workbench" aria-expanded="false"
            onclick="itinOpenWorkbench('itin-generate-workbench','itin-pref')">${icon('sparkles',{size:16})} AI 規劃</button>
          <button class="btn btn-ghost btn-sm" type="button"
            data-itin-workbench="itin-search-workbench" aria-expanded="false"
            onclick="itinOpenWorkbench('itin-search-workbench','itin-q')">${icon('mapPin',{size:16})} 找地點／餐廳</button>
          <button class="btn btn-ghost btn-sm" type="button" data-itin-workbench="itin-stay-disclosure"
            aria-controls="itin-stay-disclosure" aria-expanded="false"
            onclick="itinOpenWorkbench('itin-stay-disclosure')">${icon('hotel',{size:16})} 找住宿</button>
          <details class="itin-more">
            <summary class="btn btn-ghost btn-sm" aria-label="更多行程工具" title="更多行程工具">${icon('more',{size:19})}</summary>
            <div class="itin-more-menu" onclick="if(event.target.closest('button')) this.closest('details').open=false">
              <button type="button"
                data-itin-workbench="itin-agent-workbench" aria-expanded="false"
                onclick="itinOpenWorkbench('itin-agent-workbench','itin-agent-text')">請助理調整</button>
              <button type="button" onclick="itinMealOptions()">找高分餐廳</button>
              ${missingMedia ? `<button type="button" onclick="itinEnrichMedia()" title="用免費維基百科補上缺少的景點實景圖與中文介紹">補景點照片</button>` : ''}
              <button type="button" onclick="window.print()">列印行程</button>
              <button type="button" onclick="itinConfirmScheduleAll()">重新安排全部順序</button>
              <button type="button" onclick="itinConfirmRebuildDays()">同步旅程天數</button>
              <button type="button" onclick="itinUndoLastChange()">復原上次修改</button>
              <button type="button" onclick="itinShowVersions()">查看版本紀錄</button>
            </div>
          </details>
        </div>
      </div>

      <div id="itin-notice"></div>

      ${s.unpositioned ? `<div class="notice warn">${s.unpositioned} 個景點沒有座標，路線時間可能不準確。</div>` : ''}

      ${itinAgentBoxHtml()}
      ${itinGenerateBoxHtml()}
      ${itinSearchBoxHtml()}
      <details class="itin-workbench" id="itin-operation-workbench"
          ontoggle="itinSyncWorkbenchButtons()">
        <summary><strong>處理結果</strong><span>收起</span></summary>
        <div id="itin-operation-result" class="itin-operation-result"></div>
      </details>

      <details class="itin-workbench" id="itin-stay-disclosure"
        ontoggle="itinSyncWorkbenchButtons(); if(this.open && !this.dataset.loaded) itinLoadStayAdvice()">
        <summary><strong>住宿推薦</strong>${icon('x',{size:18})}</summary>
        <div id="itin-stay-fit" class="itin-stay-fit" aria-live="polite"></div>
      </details>

      ${_itin.candidates.length ? `
        <div class="itin-pool-wrap">
          <div class="itin-pool-label">待安排</div>
          <div class="itin-pool">
            ${_itin.candidates.map(itinChipHtml).join('')}
          </div>

        </div>` : ''}

      ${itineraryViewHtml(_itin)}
    </div>`;

  const tools = box.querySelector('#trip-planning-tools');
  const audit = box.querySelector('.itv-audit');
  if (audit) box.querySelector('.plan-review').append(audit);
  const extras = box.querySelector('.route-extras');
  if (extras) tools.append(extras);
  itinSyncWorkbenchButtons();
  if (_itinResearch) itinRenderResearchResults();
  if (_itinResearchHistory.length) itinRenderResearchHistory();
  itinBindDrag();
  if (typeof itvBindActiveDay === 'function') itvBindActiveDay();
  // 每一次 render 都會把地圖的 DOM 換掉，所以每一次都要重掛（舊的實例在
  // itlmapMountAll() 裡收掉）。每天那張是捲到才建，不會一次開十七張。
  if (typeof itlmapMountAll === 'function') itlmapMountAll();
}

function itinSyncWorkbenchButtons() {
  document.querySelectorAll('[data-itin-workbench]').forEach(button => {
    const panel = document.getElementById(button.dataset.itinWorkbench);
    button.setAttribute('aria-expanded', String(!!panel?.open));
  });
}

function itinOpenWorkbench(id, focusId) {
  const target = document.getElementById(id);
  if (!target) return;
  document.querySelectorAll('.itin-workbench[open]').forEach(panel => {
    if (panel !== target) panel.open = false;
  });
  document.querySelectorAll('.itin-more[open]').forEach(menu => { menu.open = false; });
  target.open = true;
  const toggle = document.querySelector('.plan-toggle[aria-expanded="true"]');
  if (toggle) itinToggleSettings(toggle);
  itinSyncWorkbenchButtons();
  target.scrollIntoView({
    behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth',
    block: 'nearest',
  });
  if (focusId) setTimeout(() => document.getElementById(focusId)?.focus(), 180);
}

function itinOperationBox() {
  itinOpenWorkbench('itin-operation-workbench');
  return document.getElementById('itin-operation-result');
}

let _itinStaySelectedAreaId = null;
let _itinStayLastResults = [];

async function itinLoadStayAdvice() {
  const host = document.getElementById('itin-stay-fit');
  if (!host || !_itinTrip) return;
  const panel = host.closest('details');
  panel.dataset.loaded = '1';
  host.innerHTML = '<div class="itin-stay-fit-loading"><span class="spinner"></span> 分析行程中…</div>';
  try {
    const res = await fetch(`${API}/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/stay-areas`);
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || res.statusText);
    if (!host.isConnected) return;
    if (!data.recommended_area) throw new Error('請先加入有位置的景點。');
    _itinStayAdvice = data;
    _itinStaySelectedAreaId = data.recommended_area?.id || null;
    host.innerHTML = itinStayAdviceHtml(data);
    if (panel.open) itinFindRecommendedStays(_itinStaySelectedAreaId);
    else delete panel.dataset.loaded;
  } catch (e) {
    delete panel.dataset.loaded;
    host.innerHTML = `<div class="itin-stay-fit-empty">${escapeHtml(e.message)}</div>`;
  }
}

function itinStayAdviceHtml(data) {
  const best = data.recommended_area;
  const activeId = _itinStaySelectedAreaId || best.id;
  const allAreas = [best, ...(data.areas || []).filter(a => a.id !== best.id)].slice(0, 5);
  return `<section aria-label="住宿區域與景點平均距離">
    <div class="stay-controls">
      <label>${icon('mapPin',{size:18})}
        <select aria-label="住宿區域與景點平均距離" onchange="itinFindRecommendedStays(this.value)">
          ${allAreas.map(area => `<option value="${escapeHtml(area.id).replaceAll('"','&quot;')}" ${area.id === activeId ? 'selected' : ''}>${escapeHtml(area.name)}${area.id === best.id ? '（首選）' : ''}${area.average_distance_km != null ? ` · ${area.average_distance_km} km` : ''}</option>`).join('')}
        </select>
      </label>
      <button type="button" class="btn btn-ghost" aria-controls="stay-filters" aria-expanded="false"
        onclick="itinToggleSettings(this)">${icon('sliders',{size:16})} 篩選</button>
    </div>
    <div id="stay-filters" hidden>
    <div class="itin-stay-search-row">
      <label>每晚預算
        <input id="itin-stay-budget" type="number" min="0" step="100" inputmode="numeric"
          placeholder="不限">
      </label>
      <label>最低評分
        <input id="itin-stay-rating" type="number" min="0" max="10" step="0.1"
          inputmode="decimal" placeholder="不限">
      </label>
      <button id="itin-stay-search-btn" type="button" class="btn btn-primary btn-sm"
        onclick="itinFindRecommendedStays()">套用</button>
    </div>
    </div>
    <details class="stay-basis">
      <summary>推薦依據</summary>
      <p>${escapeHtml(best.name)} · ${escapeHtml((best.reasons || []).join('。'))}</p>
      <p>${data.evidence?.city_days || 0} 個市區日，${data.evidence?.points || 0} 個地點，排除 ${data.evidence?.excursion_days_excluded || 0} 個遠程日。</p>
    </details>
    <div id="itin-stay-results"></div>
  </section>`;
}

async function itinFindRecommendedStays(areaId = null) {
  if (!_itinStayAdvice || !_itinTrip) return;
  if (areaId) _itinStaySelectedAreaId = areaId;
  const activeAreaId = _itinStaySelectedAreaId || _itinStayAdvice.recommended_area?.id || null;
  const host = document.getElementById('itin-stay-results');
  if (!host) return;
  const request = Symbol();
  host.currentSearch = request;
  const button = document.getElementById('itin-stay-search-btn');
  const budget = Number(document.getElementById('itin-stay-budget')?.value || 0);
  const rating = Number(document.getElementById('itin-stay-rating')?.value || 0);
  if (host) {
    host.setAttribute('aria-busy', 'true');
    host.innerHTML = '<div class="itin-stay-searching"><span class="spinner"></span> 正在尋找這區車站周邊飯店…</div>';
  }
  if (button) button.disabled = true;
  try {
    const res = await fetch(
      `${API}/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/stay-recommendations`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          area_id: activeAreaId,
          budget_nightly: budget || null, min_rating: rating || null, limit: 6,
        }),
      });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail?.error || data.detail || res.statusText);
    if (host.isConnected && host.currentSearch === request) host.innerHTML = itinRecommendedStayResultsHtml(data);
  } catch (e) {
    if (host.currentSearch === request) host.innerHTML = `<div class="itin-stay-fit-error">查詢失敗：${escapeHtml(e.message)}</div>`;
  } finally {
    if (host.currentSearch === request) {
      host.setAttribute('aria-busy', 'false');
      if (button) button.disabled = false;
    }
  }
}

function itinStayCompareTableHtml(results, nights) {
  const rows = results.map(entry => {
    const p = entry.property || {}, q = entry.quote || {};
    const nightly = Number(q.price_twd != null ? q.price_twd : q.price) || 0;
    const total = Number(q.total_twd) || nightly * nights;
    return `<tr>
      <td>${escapeHtml(p.name || '住宿')}</td>
      <td class="num">${fmt(nightly)}</td>
      <td class="num">${fmt(total)}</td>
      <td class="num">${q.rating != null ? q.rating : (p.rating != null ? p.rating : '—')}</td>
      <td class="num">${p.stars != null ? `${p.stars}★` : '—'}</td>
      <td>${q.free_cancel_until ? escapeHtml(q.free_cancel_until) : (q.refundable ? '可退' : '—')}</td>
      <td>${q.breakfast === true ? '含早餐' : q.breakfast === false ? '不含' : '—'}</td>
    </tr>`;
  }).join('');
  return `<div class="itin-stay-compare-wrap">
    <table class="mini-table itin-stay-compare">
      <thead><tr>
        <th>住宿</th><th>每晚</th><th>${nights} 晚總價</th><th>評分</th><th>星等</th>
        <th>免費取消</th><th>早餐</th>
      </tr></thead>
      <tbody>${rows}</tbody>
    </table>
  </div>`;
}

function itinRecommendedStayResultsHtml(data) {
  const search = data.search || {};
  const nights = search.nights || data.analysis?.nights || 1;
  const results = search.results || [];
  _itinStayLastResults = results;
  const areaObj = data.selected_area || search.area || data.analysis?.recommended_area || {};
  const isUnpriced = search.source === 'osm_free' || results.every(r => (r.quote || {}).unpriced);

  const cards = results.map((entry, idx) => {
    const p = entry.property || {}, q = entry.quote || {}, b = entry.brand || null;
    const links = entry.booking_links || {};
    const nightly = Number(q.price_twd != null ? q.price_twd : q.price) || 0;
    const total = Number(q.total_twd) || nightly * nights;
    const photoUrl = p.photo_name && typeof itvPhotoUrl === 'function' ? itvPhotoUrl(p.photo_name, 320) : '';
    const linkBtns = [
      links.booking ? `<a class="btn btn-ghost btn-sm" href="${escapeHtml(links.booking)}" target="_blank" rel="noopener noreferrer">Booking 比價 ↗</a>` : '',
      links.google_hotels ? `<a class="btn btn-ghost btn-sm" href="${escapeHtml(links.google_hotels)}" target="_blank" rel="noopener noreferrer">Google 飯店 ↗</a>` : '',
      links.agoda ? `<a class="btn btn-ghost btn-sm" href="${escapeHtml(links.agoda)}" target="_blank" rel="noopener noreferrer">Agoda ↗</a>` : '',
    ].filter(Boolean).join('');

    return `<article class="stay-choice">
      <div class="stay-line">
        <div class="stay-image">${icon('hotel',{size:24})}
          ${photoUrl ? `<img src="${escapeHtml(photoUrl)}" alt="" loading="lazy" onerror="this.remove()">` : ''}
        </div>
        <div>
          <h4>${escapeHtml(p.name || '住宿')}</h4>
          <small>${escapeHtml([b?.tier_label, p.walk_min ? `車站步行 ${p.walk_min} 分` : p.area_name].filter(Boolean).join(' · '))}</small>
          ${!q.unpriced && nightly > 0 ? `<strong>${fmt(nightly)} / 晚 <small>${nights} 晚 ${fmt(total)}</small></strong>` : ''}
        </div>
        <button type="button" class="btn btn-ghost btn-sm" onclick="itinSelectTripStay(${idx}, this)">選用住宿</button>
      </div>
      <details class="stay-links">
        <summary>詳情與比價</summary>
        ${(entry.reasons || []).map(reason => `<p>${escapeHtml(reason)}</p>`).join('')}
        <div class="itin-stay-card-actions">
            ${linkBtns}
            ${!q.unpriced ? `<button type="button" class="btn btn-ghost btn-sm"
              data-property-id="${escapeHtml(p.id || '')}" onclick="itinTrackRecommendedStay(this)">＋ 追蹤這間</button>` : ''}
            ${!q.unpriced && typeof openStayContent === 'function' ? `<button type="button" class="btn btn-ghost btn-sm"
              data-property-id="${escapeHtml(p.id || '')}" onclick="openStayContent(this.dataset.propertyId)">介紹＆評語</button>` : ''}
        </div>
      </details>
    </article>`;
  }).join('');

  return cards
    ? `<div class="stay-count">${escapeHtml(areaObj.name || search.city_name || '')} · ${results.length} 間${isUnpriced ? '，房價請至訂房網確認' : ''}</div>
       ${search.note ? `<details class="stay-basis"><summary>房價說明</summary><p>${escapeHtml(search.note)}</p></details>` : ''}
       ${!isUnpriced ? `<details class="stay-basis"><summary>比較房價</summary>${itinStayCompareTableHtml(results, nights)}</details>` : ''}
       ${cards}`
    : '<div class="itin-stay-fit-empty">這個區域目前沒有找到飯店選項；請切換區域再試。</div>';
}

async function itinSelectTripStay(index, btn) {
  const entry = _itinStayLastResults[index];
  if (!entry || !_itinStayAdvice || !_itinTrip) return;
  const p = entry.property || {}, q = entry.quote || {};
  if (btn) { btn.disabled = true; btn.textContent = '套用中…'; }
  try {
    const res = await planPost(`/api/trips/${encodeURIComponent(_itinTrip)}/stays`, {
      name: p.name || '住宿',
      checkin_date: _itinStayAdvice.checkin,
      checkout_date: _itinStayAdvice.checkout,
      address: p.address || null,
      lat: p.lat != null ? p.lat : null,
      lon: p.lon != null ? p.lon : null,
      place_id: p.id || null,
      price_twd: q.total_twd || null,
      notes: (entry.reasons || []).slice(0, 2).join('；') || null,
    });
    if (res && res.anchors_changed && res.anchors_changed.length) {
      await planPost(`/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/schedule`, {});
    }
    toast(`已將「${p.name}」設為這趟住宿並更新每日起訖飯店`, 'success');
    if (typeof loadTripDetail === 'function') {
      await loadTripDetail(_itinTrip);
    } else {
      await loadItinerary(_itinTrip);
    }
  } catch (e) {
    if (btn) { btn.disabled = false; btn.textContent = '選用住宿'; }
    toast(`設定住宿失敗：${e.message}`, 'error');
  }
}

async function itinTrackRecommendedStay(button) {
  const propertyId = button?.dataset?.propertyId;
  if (!propertyId || !_itinStayAdvice) return;
  button.disabled = true;
  try {
    const trip = _itin.trip || {};
    const res = await fetch(`${API}/api/stays/tracks`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        kind: 'property', property_id: propertyId,
        city: _itinStayAdvice.city_code,
        checkin: _itinStayAdvice.checkin, checkout: _itinStayAdvice.checkout,
        adults: _itinStayAdvice.adults, rooms: _itinStayAdvice.rooms,
        flight_id: trip.flight_id || null, board: '依行程推薦',
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || res.statusText);
    button.textContent = '✓ 已追蹤';
    toast('已加入住宿追蹤，每天會更新價格。', 'success');
  } catch (e) {
    button.disabled = false;
    toast(`加入失敗：${e.message}`, 'error');
  }
}

function itinChipHtml(item) {
  return `<span class="itin-chip" draggable="true" data-item="${item.id}">
    ${escapeHtml(item.name)}
    ${item.positioned ? '' : '<span title="沒有座標，排不進路線">⚠</span>'}
    <span class="x" onclick="itinDelete(${item.id})" title="刪除">✕</span>
  </span>`;
}

/* itinDayHtml / itinStopHtml（密排版、每列都能改的舊編輯版面）在合併展示與
   編輯之後拿掉了 —— 展示版面（itinerary-view.js 的 itvDayHtml / itvStopHtml）
   現在是唯一的排版，編輯功能改成掛在它上面的小按鈕與 modal。*/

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
      document.querySelectorAll('.itv-day.drag-over')
        .forEach(d => d.classList.remove('drag-over'));
    });
  });

  // 丟的目標是 .itv-line —— 展示版面裡包住一天所有站點（含吃飯時間塊）的
  // 那個容器，跟以前編輯版面的 .itin-line 是同一個角色。
  document.querySelectorAll('#trip-itinerary .itv-line').forEach(zone => {
    zone.addEventListener('dragover', e => {
      e.preventDefault();
      zone.closest('.itv-day').classList.add('drag-over');
    });
    zone.addEventListener('dragleave', () => {
      zone.closest('.itv-day').classList.remove('drag-over');
    });
    zone.addEventListener('drop', async e => {
      e.preventDefault();
      zone.closest('.itv-day').classList.remove('drag-over');
      if (_itinDrag == null) return;
      await itinDropInto(Number(zone.dataset.drop), _itinDrag, itinDropIndex(zone, e.clientY));
      _itinDrag = null;
    });
  });
}

// 丟在哪兩個之間：用每個既有項目的中線判斷，跟使用者眼睛看到的插入點一致。
// 只算帶 data-item 的節點 —— 吃飯留的時間塊跟移動段落用的是同一個 .itv-stop
// 外觀類別，但它們不是可以拖放的項目，混進來會讓插入點算錯一格。
function itinDropIndex(zone, y) {
  const stops = [...zone.querySelectorAll('[data-item]')];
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

// 手動加一個點（沒座標也能加）。曾經是每天卡片下方一直開著的三個欄位；
// 合併版面之後那三個欄位太密，跟展示版面的留白衝突，所以收進「＋」按鈕
// 點開的 modal —— 跟 itinEditItem／itinEditDay 是同一種「隱藏的編輯入口」。
async function itinAddItemModal(dayIndex) {
  const kinds = Object.entries(ITIN_KIND_LABEL)
    .map(([k, v]) => `<option value="${k}">${v}</option>`).join('');
  const result = await openModal({
    title: `Day ${dayIndex} 手動加一個點`,
    bodyHtml: `<div class="itin-edit-form">
      <label>地點名稱<input id="itin-manual-name" placeholder="Google 搜不到的地方也能加"></label>
      <div class="itin-edit-grid">
        <label>類型<select id="itin-manual-kind">${kinds}</select></label>
        <label>停留分鐘<input id="itin-manual-dwell" type="number" min="5" max="480" placeholder="預設"></label>
      </div>
      <label>座標（可留空）<input id="itin-manual-ll" placeholder="緯度,經度，例：35.0036,135.7786"></label>
      <label>備註<input id="itin-manual-note" placeholder="例：朋友聚餐、私人行程"></label>
      <div style="font-size:11px;color:var(--muted)">
        有座標才排得進路線；先不填也能加，之後用「編輯」補上。用名字找地點、
        自動帶座標與照片，用上面的搜尋框更快。</div>
    </div>`,
    confirmLabel: '加入',
    onConfirm: () => closeModal({
      name: document.getElementById('itin-manual-name').value.trim(),
      kind: document.getElementById('itin-manual-kind').value,
      dwell_min: Number(document.getElementById('itin-manual-dwell').value) || null,
      ll: document.getElementById('itin-manual-ll').value.trim(),
      note: document.getElementById('itin-manual-note').value.trim() || null,
    }),
  });
  if (!result || !result.name) return;
  let lat = null, lon = null;
  if (result.ll) {
    const parts = result.ll.split(/[,\s]+/).map(Number);
    if (parts.length === 2 && parts.every(n => Number.isFinite(n))) {
      [lat, lon] = parts;
    } else {
      notice('itin-notice', '座標看不懂 —— 要「緯度,經度」，例如 35.0036,135.7786。'
        + '先不填也可以，之後補。');
      return;
    }
  }
  try {
    await planPost(`/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/items/custom`,
      { name: result.name, kind: result.kind, day_index: dayIndex,
        dwell_min: result.dwell_min, note: result.note, lat, lon });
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

function itinFindItem(itemId) {
  for (const day of _itin.days || []) {
    const item = [...(day.items || []), ...(day.overflow || [])]
      .find(row => row.id === itemId);
    if (item) return { item, dayIndex: day.day_index };
  }
  const item = (_itin.candidates || []).find(row => row.id === itemId);
  return item ? { item, dayIndex: null } : null;
}

// 卡片本身雙擊直接開編輯 modal —— 跟旁邊那顆 ✏️ 編輯按鈕是同一個入口，只是
// 不用先瞄準那顆小按鈕。雙擊如果點在連結或按鈕（地圖／官網／📌／✕）上，
// 讓那顆按鈕自己的動作跑，不要疊開一個編輯 modal。
function itinStopDblClick(event, itemId) {
  if (event.target.closest('a, button')) return;
  itinEditItem(itemId);
}

async function itinEditItem(itemId) {
  const found = itinFindItem(itemId);
  if (!found) return;
  const { item, dayIndex } = found;
  const kinds = Object.entries(ITIN_KIND_LABEL).map(([key, label]) =>
    `<option value="${key}" ${item.kind === key ? 'selected' : ''}>${label}</option>`).join('');
  const days = (_itin.days || []).map(day =>
    `<option value="${day.day_index}" ${day.day_index === dayIndex ? 'selected' : ''}>Day ${day.day_index}${day.date ? ` · ${escapeHtml(day.date.slice(5))}` : ''}</option>`
  ).join('');
  const body = `
    <div class="itin-edit-form">
      <label>名稱<input id="itin-edit-name" value="${escapeHtml(item.name)}"></label>
      <div class="itin-edit-grid">
        <label>類型<select id="itin-edit-kind">${kinds}</select></label>
        <label>安排日<select id="itin-edit-day"><option value="">候選池</option>${days}</select></label>
        <label>停留分鐘<input id="itin-edit-dwell" type="number" min="5" max="480" value="${item.dwell_min || 60}"></label>
        <label class="itin-edit-check"><input id="itin-edit-lock" type="checkbox" ${item.locked ? 'checked' : ''}>重排時保留這一站</label>
      </div>
      <label>備註<textarea id="itin-edit-note" rows="3" placeholder="例：想看日落，預約 17:30">${escapeHtml(item.note || '')}</textarea></label>
    </div>`;
  const result = await openModal({
    title: `編輯 ${item.name}`,
    bodyHtml: body,
    confirmLabel: '儲存變更',
    onConfirm: () => closeModal({
      name: document.getElementById('itin-edit-name').value.trim(),
      kind: document.getElementById('itin-edit-kind').value,
      day: document.getElementById('itin-edit-day').value,
      dwell_min: Number(document.getElementById('itin-edit-dwell').value),
      locked: document.getElementById('itin-edit-lock').checked,
      note: document.getElementById('itin-edit-note').value.trim(),
    }),
  });
  if (!result) return;
  if (!result.name || !Number.isFinite(result.dwell_min)
      || result.dwell_min < 5 || result.dwell_min > 480) {
    notice('itin-notice', '請填名稱，停留時間需在 5 到 480 分鐘之間。');
    return;
  }
  const target = result.day === '' ? null : Number(result.day);
  try {
    const patch = await fetch(`${API}/api/trips/itinerary/items/${itemId}`, {
      method: 'PATCH', headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ name: result.name, kind: result.kind,
        dwell_min: result.dwell_min, locked: result.locked, note: result.note }),
    });
    if (!patch.ok) throw new Error((await patch.json().catch(() => ({}))).detail || patch.statusText);
    if (target !== dayIndex) {
      await planPost(`/api/trips/itinerary/items/${itemId}/move`, { day_index: target });
    }
    await itinRecalc(dayIndex);
    await itinRecalc(target);
    toast('行程已更新', 'success');
  } catch (e) {
    notice('itin-notice', e.message);
  }
  await loadItinerary(_itinTrip);
}

async function itinEditDay(dayIndex) {
  const day = _itin.days.find(row => row.day_index === dayIndex);
  if (!day) return;
  const paces = (_itin.paces || []).map(pace =>
    `<option value="${pace.key}" ${day.pace === pace.key ? 'selected' : ''}>${escapeHtml(pace.label)}</option>`
  ).join('');
  const result = await openModal({
    title: `Day ${dayIndex} 設定`,
    bodyHtml: `<div class="itin-edit-form">
      <div class="itin-edit-grid">
        <label>開始時間<input id="itin-day-start" value="${escapeHtml(day.window_start)}"></label>
        <label>結束時間<input id="itin-day-end" value="${escapeHtml(day.window_end)}"></label>
        <label>旅行步調<select id="itin-day-pace">${paces}</select></label>
      </div>
      <label>這天的備註<textarea id="itin-day-note" rows="3" placeholder="例：上午有預約，午後放慢步調">${escapeHtml(day.note || '')}</textarea></label>
      <div style="margin-top:6px">
        <button type="button" class="btn btn-ghost btn-sm"
          onclick="closeModal(null);itinRegenerateDayPreview(${dayIndex})">AI 重新規劃這一天（先預覽）</button>
      </div>
    </div>`,
    confirmLabel: '套用並重算',
    onConfirm: () => closeModal({
      window_start: document.getElementById('itin-day-start').value.trim(),
      window_end: document.getElementById('itin-day-end').value.trim(),
      pace: document.getElementById('itin-day-pace').value,
      note: document.getElementById('itin-day-note').value.trim(),
    }),
  });
  if (!result) return;
  if (!/^\d{1,2}:\d{2}$/.test(result.window_start)
      || !/^\d{1,2}:\d{2}$/.test(result.window_end)
      || result.window_start >= result.window_end) {
    notice('itin-notice', '請用 09:00 這種格式，且開始時間要早於結束時間。');
    return;
  }
  try {
    const res = await fetch(`${API}/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/days/${dayIndex}`, {
      method: 'PATCH', headers: { 'content-type': 'application/json' },
      body: JSON.stringify(result),
    });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || res.statusText);
    await itinRecalc(dayIndex);
    toast(`Day ${dayIndex} 已重算`, 'success');
  } catch (e) {
    notice('itin-notice', e.message);
  }
  await loadItinerary(_itinTrip);
}

function itinAgentBoxHtml() {
  const examples = ['第二天晚一點開始', '把最累的景點移到前面', '刪掉不順路的那一站'];
  return `<details class="itin-workbench" id="itin-agent-workbench"
      ontoggle="itinSyncWorkbenchButtons()">
    <summary><strong>請助理調整</strong><span>收起</span></summary>
    <div class="itin-agent-box">
      <div class="itin-agent-copy">


      </div>
      <div class="itin-agent-compose">
        <input id="itin-agent-text" aria-label="告訴 Agent 如何調整行程"
          placeholder="例如：第二天 10 點再開始，把清水寺移到下午"
          onkeydown="if(event.key==='Enter'){event.preventDefault();itinAskAgent();}">
        <button class="btn btn-primary btn-sm" onclick="itinAskAgent()">送出調整</button>
      </div>
      <div class="itin-agent-examples" aria-label="常用調整範例">${examples.map(text =>
        `<button type="button" data-itin-action="agent-example" data-example="${escapeHtml(text)}">${escapeHtml(text)}</button>`).join('')}</div>
    </div>
  </details>`;
}

function itinAgentExample(text) {
  const input = document.getElementById('itin-agent-text');
  if (!input) return;
  input.value = text;
  input.focus();
}

function itinAskAgent() {
  const input = document.getElementById('itin-agent-text');
  const request = (input && input.value || '').trim();
  if (!request) return;
  const tripName = (_itin.trip && _itin.trip.name) || '目前行程';
  const message = `針對行程 ${_itinTrip}（${tripName}）：${request}`;
  if (typeof openChatPanel === 'function') openChatPanel(message, true);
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

function itinConfirmScheduleAll() {
  openModal({
    title: '重新安排全部順序？',
    bodyHtml: '<p>系統會重新計算每一天的景點順序與移動時間，手動拖曳的順序會被覆蓋。釘選的景點仍會保留。</p>',
    confirmLabel: '重新安排',
    danger: true,
    onConfirm: async () => {
      closeModal(true);
      await itinScheduleAll();
    },
  });
}

function itinConfirmRebuildDays() {
  openModal({
    title: '同步旅程天數？',
    bodyHtml: '<p>適合在出發或回程日期變更後使用。已不存在日期裡的景點會回到候選清單，不會被刪除。</p>',
    confirmLabel: '同步天數',
    onConfirm: async () => {
      closeModal(true);
      await itinRebuildDays();
    },
  });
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


/* ---------- 用名字找地點 ----------
   手貼座標是 M1 的權宜之計。從搜尋結果加進來的點會一起帶著營業時間、照片、
   評分與 Google 自己寫的介紹 —— 那正是手貼座標永遠拿不到的東西，也是排程能
   擋掉公休日的前提。 */

function itinSearchBoxHtml() {
  const dest = (_itin?.trip?.city_name || _itin?.trip?.destination_label || _itin?.trip?.destination || '').trim();
  const placeholder = dest
    ? `搜尋餐廳或好玩的地方，例：${dest}必吃拉麵、隱藏咖啡廳（留空直接搜熱門攻略與 YT 推薦）`
    : '搜尋景點或餐廳，例如：大阪城、難波拉麵（預設同步爬網路文章與 YT 推薦）';
  const openAttr = _itinResearchOpen ? ' open' : '';
  return `
    <details class="itin-workbench" id="itin-search-workbench"${openAttr}
        ontoggle="_itinResearchOpen=this.open;itinSyncWorkbenchButtons();if(this.open&&!_itinResearchHistory.length)itinLoadResearchHistory();">
      <summary><strong>找地點／餐廳</strong><span>預設同步爬網路攻略與 YouTube 推薦，附照片、必點餐點、價位與出處</span></summary>
      <div class="itin-res-body">
        <div class="itin-res-form">
          <div class="itin-res-input-row">
            <input class="itin-res-q" id="itin-q" aria-label="搜尋地點或餐廳"
              placeholder="${escapeHtml(placeholder)}"
              onkeydown="if(event.key==='Enter')itinSearch(false)">
            <select id="itin-q-day" aria-label="加入哪一天">
              <option value="">先放入待安排候選</option>
              ${(_itin.days || []).map(d => {
                const area = d.area && d.area.name ? `（${d.area.name}）` : '';
                return `<option value="${d.day_index}">加入 Day ${d.day_index}${escapeHtml(area)}</option>`;
              }).join('')}
            </select>
            <button type="button" class="btn btn-primary btn-sm" id="itin-res-go" onclick="itinSearch(false)">${icon('search',{size:15})} 搜尋</button>
          </div>
          <div class="itin-res-controls">
            <div class="itin-res-cats" role="radiogroup" aria-label="類型篩選">
              ${ITIN_RESEARCH_CATS.map((c, idx) => `
                <label class="itin-res-cat-pill">
                  <input type="radio" name="itin-res-cat" value="${c.key}" ${idx === 0 ? 'checked' : ''}>
                  <span>${escapeHtml(c.label)}</span>
                </label>`).join('')}
            </div>
          </div>
        </div>
        <div id="itin-research-history" class="itin-res-history"></div>
        <div id="itin-research-status" aria-live="polite"></div>
        <div id="itin-results"></div>
        <div id="itin-research-results"></div>
      </div>
    </details>`;
}

async function itinSearch(refresh = false) {
  if (!_itinTrip) return;
  const query = (document.getElementById('itin-q')?.value || '').trim();
  const cat = document.querySelector('input[name="itin-res-cat"]:checked')?.value || 'all';
  const dayVal = document.getElementById('itin-q-day')?.value || '';
  const dayIndex = dayVal ? Number(dayVal) : null;
  const mapBox = document.getElementById('itin-results');
  const statusEl = document.getElementById('itin-research-status');
  const researchBox = document.getElementById('itin-research-results');
  const goBtn = document.getElementById('itin-res-go');

  if (goBtn) goBtn.disabled = true;
  if (mapBox) mapBox.innerHTML = '';
  if (statusEl) {
    statusEl.innerHTML = '<div class="itin-res-loading"><span class="spinner"></span> 正在同步查詢地圖與爬取網路攻略文章、YouTube 旅遊影片（附照片、推薦餐點、價位與出處）…</div>';
  }
  if (researchBox && !refresh) researchBox.innerHTML = '';

  // 1. 有輸入具體名稱時，先平行查地圖直接比對（秒回，方便已知店名者直接加入）
  const mapPromise = query
    ? planPost(`/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/search-places`, { query, limit: 4 })
        .then(result => {
          if (!mapBox || !(result?.places || []).length) return;
          const dest = (_itin?.trip?.city_name || _itin?.trip?.destination || '').trim();
          mapBox.innerHTML = `
            <div class="itin-res-map-block">
              <div class="itin-res-kicker">地圖直接比對結果</div>
              <div class="itin-res-map-list">
                ${result.places.map(p => {
                  const photoUrl = p.photo && p.photo.name && typeof itvPhotoUrl === 'function'
                    ? itvPhotoUrl(p.photo.name, 240)
                    : `https://tse2.mm.bing.net/th?q=${encodeURIComponent(`${dest} ${p.name || ''}`.trim())}&w=240&h=180&c=7&rs=1&p=0`;
                  const mapsUrl = `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(`${dest} ${p.name || ''}`.trim())}`;
                  return `
                    <div class="itin-res-map-row">
                      <img class="itin-res-map-thumb" src="${escapeHtml(photoUrl)}" alt="${escapeHtml(p.name || '')}" loading="lazy" onerror="this.remove()">
                      <div class="itin-res-map-info">
                        <div class="itin-res-map-name">
                          <b>${escapeHtml(p.name)}</b>
                          ${p.primary_type ? `<span class="itin-res-area-tag">${escapeHtml(p.primary_type)}</span>` : ''}
                          ${p.rating ? `<span class="itin-res-rating">★ ${p.rating}${p.review_count ? ` (${p.review_count})` : ''}</span>` : ''}
                        </div>
                        ${p.summary ? `<div class="itin-res-map-sub">${escapeHtml(p.summary)}</div>` : ''}
                        <div class="itin-res-map-addr">
                          ${escapeHtml(p.address || '')}
                          <a href="${escapeHtml(mapsUrl)}" target="_blank" rel="noopener noreferrer">Google 地圖 ↗</a>
                        </div>
                      </div>
                      <button type="button" class="btn btn-track btn-sm"
                        data-itin-action="add-place" data-place-id="${escapeHtml(p.place_id)}">加入</button>
                    </div>`;
                }).join('')}
              </div>
              ${result.name_note ? `<div class="notice error">${escapeHtml(result.name_note)}</div>` : ''}
            </div>`;
        })
        .catch(() => {})
    : Promise.resolve();

  // 2. 預設同步爬網路攻略文章與 YouTube 推薦清單
  itinStartResearchProgress();
  try {
    const [_, res] = await Promise.all([
      mapPromise,
      planPost(`/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/research`, {
        query,
        category: cat,
        sources: ['web', 'youtube'],
        day_index: dayIndex,
        refresh: !!refresh,
      }),
    ]);
    _itinResearch = res;
    _itinResearchFilterCat = 'all';
    _itinResearchFilterSrc = 'all';
    if (statusEl) statusEl.innerHTML = '';
    itinRenderResearchResults();
    itinLoadResearchHistory();
  } catch (e) {
    if (statusEl) {
      statusEl.innerHTML = `<div class="notice error">爬文彙整失敗：${escapeHtml(e.message)}</div>`;
    }
  } finally {
    itinStopResearchProgress();
    if (goBtn) goBtn.disabled = false;
  }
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

function itinToggleSettings(button) {
  const settings = document.getElementById(button.getAttribute('aria-controls'));
  settings.hidden = !settings.hidden;
  button.setAttribute('aria-expanded', String(!settings.hidden));
}

function itinGenerateBoxHtml() {
  const empty = _itin.days.filter(d => !d.items.length && !d.overflow.length).length;
  const open = (_itin.stats?.item_count || 0) === 0 ? ' open' : '';
  return `
    <details class="itin-workbench" id="itin-generate-workbench"${open}
        ontoggle="itinSyncWorkbenchButtons()">
      <summary><strong>${icon('sparkles', {size:18})} 想怎麼玩？</strong>${icon('chevronDown',{size:18})}</summary>
      <div class="itin-generate-form">
        <textarea id="itin-pref" rows="2" aria-label="行程偏好"
          placeholder="老街、咖啡店、少走路…"></textarea>
        <div class="canvas-options">
          <button type="button" class="canvas-tune" aria-controls="canvas-settings" aria-expanded="false"
            onclick="itinToggleSettings(this)">${icon('sliders',{size:17})} 偏好</button>
          <div id="canvas-settings" hidden>
          <label>每天 <input id="itin-ppd" type="number" min="1" max="8" placeholder="自動"> 站</label>
          <label>步調 <select id="itin-pace">
            ${(_itin.paces || [{ key: 'normal', label: '適中' }]).map(p =>
              `<option value="${p.key}" ${p.key === 'normal' ? 'selected' : ''}>${escapeHtml(p.label)}</option>`).join('')}
          </select></label>
          </div>
          <label ${empty === _itin.days.length ? 'hidden' : ''}>
            <input id="itin-overwrite" type="checkbox"> 重排已有行程，保留釘選
          </label>
          <button class="btn btn-primary" onclick="itinGenerate()">${empty === _itin.days.length && empty ? `AI 規劃 ${empty} 天` : '開始規劃'}</button>
        </div>
        ${!empty ? '<small>所有日期都已有安排。勾選重排後即可重新規劃。</small>' : ''}
        <div id="itin-gen-result" aria-live="polite"></div>
      </div>
    </details>`;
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
  enrich: '補充在地資訊',
};

function itinProgressHtml(p, showError = false) {
  if (!p) {
    return '<div class="plan-empty"><span class="spinner"></span> 正在開始…</div>';
  }
  // 上一次是失敗收尾的話，重新整理之後看到的要是那句話，不是一個轉圈圈的
  // 進度條加一個 100%。這一列是「上一次發生了什麼」唯一活得過重新整理的地方。
  if (p.status === 'failed') {
    return `<details class="canvas-failure"${showError ? ' open' : ''}>
      <summary>${icon('warn',{size:16})} ${showError ? '規劃未完成' : '上次規劃未完成'} ${icon('chevronDown',{size:16})}</summary>
      <p>${escapeHtml(p.error || '請稍後再試。')}</p>
      ${p.note ? `<p>${escapeHtml(p.note)}</p>` : ''}
    </details>`;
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
        再按一次「開始規劃」會接著排。</div>` : ''}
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
    // 已完成的舊工作不該在每次打開行程時把「重新規劃」自動展開；進行中、
    // 中斷或失敗才需要搶到視線。這次操作的完成摘要會由 itinGenerate 自己顯示。
    if (!p.active && !['failed', 'stale'].includes(p.status)) return p;
    document.getElementById('itin-generate-workbench')?.setAttribute('open', '');
    itinSyncWorkbenchButtons();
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

function itinRenderGenerateResult(result) {
  itinOpenWorkbench('itin-generate-workbench');
  const after = document.getElementById('itin-gen-result');
  if (!after || !result) return;
  if (!result.generated) {
    if (result.failed) {
      after.innerHTML = itinProgressHtml({ status: 'failed', error: result.failed_reason }, true);
      return;
    }
    after.innerHTML = `<div class="notice">${escapeHtml(result.reason || '')}</div>`;
    return;
  }
  const missing = (result.missing || []).length ? `
    <div class="notice error" style="margin-top:6px">
      有 ${result.missing.length} 個 AI 提的地方沒有排進去
      （也沒有拿別家頂替）：
      ${result.missing.map(m => `Day ${m.day}「${escapeHtml(m.name)}」${m.reason ? `（${escapeHtml(m.reason)}）` : ''}`).join('、')}
    </div>` : '';
  const resolved = (result.resolved || []).length ? `
    <div class="notice" style="margin-top:6px">
      這幾個查到的名字跟 AI 說的不一樣，已照查到的排進去 ——
      不對就自己換掉：
      ${result.resolved.map(r =>
        `Day ${r.day}「${escapeHtml(r.asked_for)}」→「${escapeHtml(r.resolved_as)}」`).join('、')}
    </div>` : '';
  const spent = `花了 ${result.budget_used || 0} 次地點查詢`
    + (result.search_empty ? `（其中 ${result.search_empty} 次沒有任何結果）` : '');
  const basisNote = (result.plan && result.plan.totals && result.plan.totals.basis_note)
    ? result.plan.totals.basis_note
    : '時間與路線已依地圖資料算完。';
  const headline = result.failed
    ? `<div class="notice error">這一次沒有排成：${escapeHtml(result.failed_reason || '')}
        ${spent}。已經排好的天數留著。</div>`
    : `<div class="notice ok">排好了：加了 ${(result.added || []).length} 個地方
        （${escapeHtml(result.model || '')}）。${escapeHtml(basisNote)} ${spent}。</div>`;
  after.innerHTML = `
    ${headline}
    ${itinShapeResultHtml(result.shape, result.stopped_at)}
    ${resolved}
    ${missing}`;
}

async function itinGenerate() {
  const box = document.getElementById('itin-gen-result');
  const btns = document.querySelectorAll('#trip-itinerary button');
  btns.forEach(b => b.disabled = true);
  box.innerHTML = itinProgressHtml(null);
  let startRes;
  try {
    startRes = await planPost(`/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/generate`, {
      preferences: (document.getElementById('itin-pref').value || '').trim(),
      places_per_day: Number(document.getElementById('itin-ppd').value) || null,
      pace: document.getElementById('itin-pace').value || 'normal',
      overwrite: document.getElementById('itin-overwrite').checked,
      async_run: true,
    });
  } catch (e) {
    itinStopProgress();
    btns.forEach(b => b.disabled = false);
    box.innerHTML = itinProgressHtml({status: 'failed', error: e.message}, true);
    return;
  }

  // 若伺服器直接回同步結果（相容舊後端），直接收尾；否則走背景輪詢避免長連線中斷。
  if (!startRes || !startRes.accepted) {
    itinStopProgress();
    await loadItinerary(_itinTrip);
    itinRenderGenerateResult(startRes);
    return;
  }

  itinStopProgress();
  const pollOnce = async () => {
    const p = await itinPollProgress();
    if (!p || p.active) return false;
    itinStopProgress();
    await loadItinerary(_itinTrip);
    if (p.result) {
      itinRenderGenerateResult(p.result);
    } else if (p.status === 'failed') {
      itinOpenWorkbench('itin-generate-workbench');
      const after = document.getElementById('itin-gen-result');
      if (after) after.innerHTML = itinProgressHtml(p, true);
    } else if (p.note) {
      itinOpenWorkbench('itin-generate-workbench');
      const after = document.getElementById('itin-gen-result');
      if (after) after.innerHTML = `<div class="notice ok">排好了：${escapeHtml(p.note)}</div>`;
    }
    return true;
  };
  if (!(await pollOnce())) {
    _itinProgressTimer = setInterval(pollOnce, ITIN_PROGRESS_MS);
  }
}

/* ---------- 單站替代建議（附實景圖與繁中簡介） ---------- */

async function itinSuggestAlternatives(itemId) {
  if (!_itinTrip) return;
  openModal({
    title: '正在找這區的其他推薦選項…',
    bodyHtml: '<div class="plan-empty"><span class="spinner"></span> 正在搜尋附近景點與實景介紹，請稍候…</div>',
    cancelLabel: '關閉',
  });
  let data;
  try {
    data = await planPost(
      `/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/items/${encodeURIComponent(itemId)}/alternatives`,
      { limit: 6, radius_m: 2500 });
  } catch (e) {
    closeModal(null);
    toast(`載入替代建議失敗：${e.message}`, 'error');
    return;
  }
  const item = data.item || {};
  const opts = data.options || [];
  const cardsHtml = opts.length ? opts.map((opt, idx) => {
    const imgUrl = opt.photo_name ? itvPhotoUrl(opt.photo_name, 320) : '';
    const dist = opt.distance_m != null
      ? (opt.distance_m >= 1000 ? `${(opt.distance_m / 1000).toFixed(1)} 公里` : `${opt.distance_m} 公尺`)
      : '';
    return `
      <div class="itv-alt-card">
        ${imgUrl ? `<img class="itv-alt-img" src="${escapeHtml(imgUrl)}" alt="${escapeHtml(opt.name || '')}" loading="lazy" onerror="this.remove()">` : ''}
        <div class="itv-alt-main">
          <div class="itv-alt-head">
            <strong>${escapeHtml(opt.name || '')}</strong>
            ${opt.from_overflow ? '<span class="itv-tag warn">同天候補</span>' : ''}
            ${opt.primary_type ? `<span class="itv-tag">${escapeHtml(opt.primary_type)}</span>` : ''}
            ${dist ? `<span class="itv-tag">距此站約 ${escapeHtml(dist)}${opt.walk_min ? `（步行 ${opt.walk_min} 分）` : ''}</span>` : ''}
          </div>
          ${opt.summary ? `<p class="itv-alt-desc">${escapeHtml(opt.summary)}</p>` : ''}
          ${opt.address ? `<div class="itv-alt-addr">${escapeHtml(opt.address)}</div>` : ''}
        </div>
        <button type="button" class="btn btn-primary btn-sm itv-alt-pick" data-alt-idx="${idx}">換成這個</button>
      </div>`;
  }).join('') : '<div class="plan-empty">這一區暫時沒有找到其他同類型建議，你可以改用「＋ 加地點」手動搜尋任何想去的地方。</div>';

  openModal({
    title: `替換「${item.name || '這一站'}」的建議選項${item.area ? `・${item.area}` : ''}`,
    bodyHtml: `<div class="modal-scroll itv-alt-list" id="itv-alt-list">${cardsHtml}</div>`,
    cancelLabel: '保留原本這站',
  });

  const listEl = document.getElementById('itv-alt-list');
  if (listEl) {
    listEl.querySelectorAll('.itv-alt-pick').forEach(btn => {
      btn.addEventListener('click', () => {
        const chosen = opts[Number(btn.dataset.altIdx)];
        if (!chosen) return;
        itinSwapAlternative(itemId, chosen.place_id || null, chosen.overflow_item_id || null, chosen.name || '');
      });
    });
  }
}

async function itinSwapAlternative(itemId, placeId, overflowItemId, chosenName) {
  closeModal(null);
  toast(`正在換成「${chosenName}」並重算當天路線…`, 'info');
  try {
    await planPost(
      `/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/items/${encodeURIComponent(itemId)}/swap`,
      { place_id: placeId, overflow_item_id: overflowItemId });
    await loadItinerary(_itinTrip);
    toast(`已換成「${chosenName}」`, 'success');
  } catch (e) {
    toast(`替換失敗：${e.message}`, 'error');
  }
}

async function itinEnrichMedia() {
  if (!_itinTrip) return;
  toast('正在從免費維基百科補上實景照片與中文簡介…', 'info');
  try {
    const res = await planPost(
      `/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/enrich-media`, {});
    await loadItinerary(_itinTrip);
    toast(`已為 ${res.enriched || 0} 個景點補上圖片與介紹`, 'success');
  } catch (e) {
    toast(`補圖失敗：${e.message}`, 'error');
  }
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
  let box = document.getElementById('itin-notice');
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

  box = itinOperationBox() || box;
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

  const after = itinOperationBox();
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

function itinMealCardDishChipsHtml(dishes) {
  if (!dishes || !dishes.length) return '';
  return `<div class="itv-meal-dishes">
    <span class="itv-meal-label">推薦餐點</span>
    ${dishes.map(d => {
      const name = typeof d === 'object' ? (d.name || '') : String(d || '');
      const price = typeof d === 'object' ? (d.price || '') : '';
      if (!name) return '';
      return `<span class="itv-meal-dish-chip">${escapeHtml(name)}${price ? ` <b>${escapeHtml(price)}</b>` : ''}</span>`;
    }).join('')}
  </div>`;
}

function itinMealModalNearbyCardHtml(c, idx, slot) {
  const imgUrl = c.photo_name && typeof itvPhotoUrl === 'function'
    ? itvPhotoUrl(c.photo_name, 360)
    : itinSafeHttpUrl(c.photo_url || '');
  const walk = c.walk || {};
  const distTxt = walk.metres != null
    ? (walk.metres >= 1000 ? `${(walk.metres / 1000).toFixed(1)} 公里` : `${walk.metres} 公尺`)
    : '';
  const guide = c.guide || null;
  const tb = c.tabelog || null;
  const award = guide && guide.award ? String(guide.award).trim() : '';
  const typeTag = c.type && String(c.type).trim() !== award ? String(c.type).trim() : '';
  const priceText = c.price_text
    || (slot === 'lunch' ? tb?.budget_lunch : tb?.budget_dinner)
    || tb?.budget_lunch || tb?.budget_dinner
    || (c.price ? `${c.price.symbol || ''} ${c.price.label || ''}`.trim() : '');
  const dishes = (c.recommended_dishes || []).length
    ? c.recommended_dishes
    : (guide && guide.signature_dish ? [guide.signature_dish] : []);
  const desc = tb?.pr_zh || tb?.pr || (c.summary && !c.summary.includes('招牌：') ? c.summary : '');
  const mapsUrl = itinSafeHttpUrl(c.google_maps_url)
    || ((c.lat != null && c.lon != null)
      ? `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(c.name || `${c.lat},${c.lon}`)}`
      : '');
  const guideUrl = itinSafeHttpUrl(guide?.url || c.website || '');
  const tbUrl = itinSafeHttpUrl(tb?.url || '');
  const locBits = [
    c.address || '',
    tb?.station_zh || tb?.station || '',
    distTxt ? `距前一站 ${distTxt}${walk.minutes ? `（步行 ${walk.minutes} 分）` : ''}` : '',
  ].filter(Boolean);

  return `
    <div class="itv-alt-card itv-meal-rich" data-meal-group="nearby">
      ${imgUrl ? `<img class="itv-alt-img itv-meal-photo" src="${escapeHtml(imgUrl)}" alt="${escapeHtml(c.name || '')}" loading="lazy" onerror="this.remove()">` : ''}
      <div class="itv-alt-main">
        <div class="itv-alt-head">
          <strong>${escapeHtml(c.name || '')}</strong>
          ${award ? `<span class="itv-tag warn">${escapeHtml(award)}</span>` : ''}
          ${tb && tb.score ? `<span class="itv-tag good">食べログ ${escapeHtml(String(tb.score))}</span>` : ''}
          ${typeTag ? `<span class="itv-tag">${escapeHtml(typeTag)}</span>` : ''}
          ${c.rating ? `<span class="itv-tag">★ ${c.rating}${c.review_count ? ` (${c.review_count})` : ''}</span>` : ''}
          ${priceText ? `<span class="itv-tag price">${escapeHtml(priceText)}</span>` : ''}
        </div>
        ${itinMealCardDishChipsHtml(dishes)}
        ${desc ? `<p class="itv-alt-desc">${escapeHtml(desc)}</p>` : ''}
        ${c.booking_alert?.message ? `<div class="itv-meal-tip">提醒：${escapeHtml(c.booking_alert.message)}</div>` : ''}
        ${locBits.length ? `<div class="itv-alt-addr">${escapeHtml(locBits.join(' · '))}</div>` : ''}
        <div class="itv-meal-links">
          ${mapsUrl ? `<a href="${escapeHtml(mapsUrl)}" target="_blank" rel="noopener noreferrer">Google 地圖 ↗</a>` : ''}
          ${tbUrl ? `<a href="${escapeHtml(tbUrl)}" target="_blank" rel="noopener noreferrer">食べログ ↗</a>` : ''}
          ${guideUrl && guideUrl !== tbUrl ? `<a href="${escapeHtml(guideUrl)}" target="_blank" rel="noopener noreferrer">${award ? '米其林指南' : '官網'} ↗</a>` : ''}
        </div>
      </div>
      <button type="button" class="btn btn-primary btn-sm itv-meal-choose" data-pick-kind="nearby" data-meal-idx="${idx}">選這家</button>
    </div>`;
}

function itinMealModalResearchCardHtml(spot, idx) {
  const imgUrl = itinSafeHttpUrl(spot.photo_url || '');
  const count = spot.mention_count || (spot.mentions || []).length || 1;
  const badge = spot.cross_source
    ? `文章＋YT 一致推薦（${count} 來源）`
    : count >= 2 ? `${count} 個來源推薦` : (spot.youtube_mentions ? 'YouTube 推薦' : '網路攻略推薦');
  const dishes = (spot.recommended_items || []).length
    ? spot.recommended_items
    : (spot.highlights || []).slice(0, 3);
  const mapsUrl = itinSafeHttpUrl(spot.google_maps_url || '');
  const locBits = [spot.area, spot.address, spot.station_hint, spot.hours_hint].filter(Boolean);
  const mentionsHtml = (spot.mentions || []).slice(0, 3).map(m => {
    const u = itinSafeHttpUrl(m.url);
    const isYt = m.source_type === 'youtube';
    const lbl = `${isYt ? '▶ ' : '📄 '}${m.author || (isYt ? 'YouTube' : '攻略')}${m.timestamp ? ` ${m.timestamp}` : ''}`;
    return u
      ? `<a class="itv-meal-src ${isYt ? 'yt' : 'web'}" href="${escapeHtml(u)}" target="_blank" rel="noopener noreferrer" title="${escapeHtml(m.quote || m.title || '')}">${escapeHtml(lbl)}</a>`
      : `<span class="itv-meal-src">${escapeHtml(lbl)}</span>`;
  }).join('');

  return `
    <div class="itv-alt-card itv-meal-rich ${count >= 2 ? 'is-hot' : ''}" data-meal-group="research">
      ${imgUrl ? `<img class="itv-alt-img itv-meal-photo" src="${escapeHtml(imgUrl)}" alt="${escapeHtml(spot.name || '')}" loading="lazy" onerror="this.remove()">` : ''}
      <div class="itv-alt-main">
        <div class="itv-alt-head">
          <strong>${escapeHtml(spot.name || '')}</strong>
          <span class="itv-tag ${count >= 2 ? 'warn' : ''}">${escapeHtml(badge)}</span>
          ${spot.price_hint ? `<span class="itv-tag price">${escapeHtml(spot.price_hint)}</span>` : ''}
        </div>
        ${itinMealCardDishChipsHtml(dishes)}
        ${spot.summary ? `<p class="itv-alt-desc">${escapeHtml(spot.summary)}</p>` : ''}
        ${(spot.tips || []).length ? `<div class="itv-meal-tip">功課提醒：${escapeHtml(spot.tips.slice(0, 2).join('；'))}</div>` : ''}
        ${locBits.length ? `<div class="itv-alt-addr">${escapeHtml(locBits.join(' · '))}</div>` : ''}
        <div class="itv-meal-links">
          ${mentionsHtml}
          ${mapsUrl ? `<a href="${escapeHtml(mapsUrl)}" target="_blank" rel="noopener noreferrer">Google 地圖 ↗</a>` : ''}
        </div>
      </div>
      <button type="button" class="btn btn-primary btn-sm itv-meal-choose" data-pick-kind="research" data-meal-idx="${idx}">選這家</button>
    </div>`;
}

function itinMealModalTabelogCardHtml(tb, idx, slot) {
  const imgUrl = itinSafeHttpUrl(tb.photo || '');
  const priceText = (slot === 'lunch' ? tb.budget_lunch : tb.budget_dinner)
    || tb.budget_lunch || tb.budget_dinner || '';
  const tbUrl = itinSafeHttpUrl(tb.url || '');
  const mapsUrl = `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(tb.name || '')}`;
  return `
    <div class="itv-alt-card itv-meal-rich" data-meal-group="tabelog">
      ${imgUrl ? `<img class="itv-alt-img itv-meal-photo" src="${escapeHtml(imgUrl)}" alt="${escapeHtml(tb.name || '')}" loading="lazy" onerror="this.remove()">` : ''}
      <div class="itv-alt-main">
        <div class="itv-alt-head">
          <strong>${escapeHtml(tb.name || '')}</strong>
          ${tb.score ? `<span class="itv-tag good">食べログ ${escapeHtml(String(tb.score))}${tb.review_count ? ` (${tb.review_count}則)` : ''}</span>` : ''}
          ${tb.genre_zh || tb.genre ? `<span class="itv-tag">${escapeHtml(tb.genre_zh || tb.genre)}</span>` : ''}
          ${priceText ? `<span class="itv-tag price">${escapeHtml(priceText)}</span>` : ''}
        </div>
        ${tb.pr_zh || tb.pr ? `<p class="itv-alt-desc">${escapeHtml(tb.pr_zh || tb.pr)}</p>` : ''}
        ${tb.station_zh || tb.station ? `<div class="itv-alt-addr">${escapeHtml(tb.station_zh || tb.station)}</div>` : ''}
        <div class="itv-meal-links">
          ${tbUrl ? `<a href="${escapeHtml(tbUrl)}" target="_blank" rel="noopener noreferrer">食べログ ↗</a>` : ''}
          <a href="${escapeHtml(mapsUrl)}" target="_blank" rel="noopener noreferrer">Google 地圖 ↗</a>
        </div>
      </div>
      <button type="button" class="btn btn-primary btn-sm itv-meal-choose" data-pick-kind="tabelog" data-meal-idx="${idx}">選這家</button>
    </div>`;
}

async function itinPickMealModal(dayIndex, slot, label) {
  if (!_itinTrip) return;
  openModal({
    title: `Day ${dayIndex} ${label || '用餐'}・正在彙整餐廳推薦…`,
    bodyHtml: '<div class="plan-empty"><span class="spinner"></span> 正在同步搜尋附近名店（米其林／食べログ）與網路攻略文章、YouTube 推薦（附照片、必點餐點、價位與出處）…</div>',
    cancelLabel: '關閉',
  });
  let data;
  try {
    data = await planPost(
      `/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/meal-options`,
      { day_index: dayIndex, slot, include_filled: true, limit: 6, include_research: true,
        preferences: (document.getElementById('itin-pref')?.value || '').trim() });
  } catch (e) {
    closeModal(null);
    toast(`搜尋餐廳失敗：${e.message}`, 'error');
    return;
  }
  const meal = (data.meals || [])[0] || {};
  const cands = meal.candidates || [];
  const resSpots = (meal.research && meal.research.spots) || [];
  const tbTop = (meal.tabelog && meal.tabelog.top) || [];
  const totalCount = resSpots.length + cands.length + tbTop.length;

  const filterBar = totalCount ? `
    <div class="itv-meal-filters" id="itv-meal-filters">
      <button type="button" class="itin-res-fbtn active" data-meal-tab="all">全部推薦 (${totalCount})</button>
      ${resSpots.length ? `<button type="button" class="itin-res-fbtn" data-meal-tab="research">網路攻略＆YT (${resSpots.length})</button>` : ''}
      ${cands.length ? `<button type="button" class="itin-res-fbtn" data-meal-tab="nearby">附近名店＆米其林 (${cands.length})</button>` : ''}
      ${tbTop.length ? `<button type="button" class="itin-res-fbtn" data-meal-tab="tabelog">食べログ高分 (${tbTop.length})</button>` : ''}
    </div>` : '';

  const overviewNote = meal.research && meal.research.overview
    ? `<div class="itv-meal-overview" data-meal-group="research">${escapeHtml(meal.research.overview)}</div>`
    : '';

  const cardsHtml = totalCount
    ? [
        overviewNote,
        ...resSpots.map((s, i) => itinMealModalResearchCardHtml(s, i)),
        ...cands.map((c, i) => itinMealModalNearbyCardHtml(c, i, slot)),
        ...tbTop.map((t, i) => itinMealModalTabelogCardHtml(t, i, slot)),
      ].join('')
    : `<div class="plan-empty">${escapeHtml(meal.note || '這一站附近暫時沒有查到餐廳，可改用「找地點／餐廳」搜尋。')}</div>`;

  openModal({
    title: `Day ${dayIndex} ${label || meal.label || '用餐'}・精選推薦餐廳（${totalCount} 家）`,
    bodyHtml: `${filterBar}<div class="modal-scroll itv-alt-list" id="itv-meal-modal-list">${cardsHtml}</div>`,
    cancelLabel: '先不選',
  });

  const filterEl = document.getElementById('itv-meal-filters');
  const listEl = document.getElementById('itv-meal-modal-list');
  if (filterEl && listEl) {
    filterEl.querySelectorAll('[data-meal-tab]').forEach(tab => {
      tab.addEventListener('click', () => {
        filterEl.querySelectorAll('[data-meal-tab]').forEach(t => t.classList.remove('active'));
        tab.classList.add('active');
        const wanted = tab.dataset.mealTab;
        listEl.querySelectorAll('[data-meal-group]').forEach(el => {
          el.style.display = (wanted === 'all' || el.dataset.mealGroup === wanted) ? '' : 'none';
        });
      });
    });
  }

  if (listEl) {
    listEl.querySelectorAll('.itv-meal-choose').forEach(btn => {
      btn.addEventListener('click', async () => {
        const kind = btn.dataset.pickKind;
        const idx = Number(btn.dataset.mealIdx);
        closeModal(null);
        try {
          if (kind === 'research') {
            const spot = resSpots[idx];
            if (!spot) return;
            toast(`正在定位並將「${spot.name}」連同功課筆記排入 Day ${dayIndex} ${label || ''}…`, 'info');
            await planPost(
              `/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/research/add`,
              { spot, day_index: dayIndex, meal_slot: slot });
            await loadItinerary(_itinTrip);
            toast(`已將「${spot.name}」加入 Day ${dayIndex} ${label || ''}`, 'success');
          } else if (kind === 'tabelog') {
            const tb = tbTop[idx];
            if (!tb) return;
            toast(`正在將食べログ高分店「${tb.name}」排入 Day ${dayIndex} ${label || ''}…`, 'info');
            await planPost(
              `/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/meal-options/pick`,
              { day_index: dayIndex, slot, query: `${meal.area || ''} ${tb.name}`.trim() });
            await loadItinerary(_itinTrip);
            toast(`已將「${tb.name}」加入 Day ${dayIndex} ${label || ''}`, 'success');
          } else {
            const chosen = cands[idx];
            if (!chosen) return;
            toast(`正在將「${chosen.name}」排入 Day ${dayIndex} ${label || ''}…`, 'info');
            await planPost(
              `/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/meal-options/pick`,
              { day_index: dayIndex, slot, place_id: chosen.place_id });
            await loadItinerary(_itinTrip);
            toast(`已將「${chosen.name}」加入 Day ${dayIndex} ${label || ''}`, 'success');
          }
        } catch (e) {
          toast(`加入餐廳失敗：${e.message}`, 'error');
        }
      });
    });
  }
}

async function itinMealOptions() {
  let box = document.getElementById('itin-notice');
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
  // 兩種範圍：只補缺的，或連已經排好的也給選項（「提供選項，而不是只推薦一家」）。
  const everything = confirm(
    `有 ${gaps.length} 天缺 ${meals} 餐。\n\n`
    + `按「確定」＝連已經排好的餐也一起給你選項（每一餐 4 家候選 ＋ 食べログ 高分榜）\n`
    + `按「取消」＝只找缺的那 ${meals} 餐\n\n`
    + `每一餐花一次 Google 查詢。`);
  const scope = everything ? '全部' : '只補缺的';
  if (!everything && !confirm(`只找缺的那 ${meals} 餐，共 ${meals} 次查詢。要查嗎？`)) {
    return;
  }

  box = itinOperationBox() || box;
  box.innerHTML = '<div class="plan-empty"><span class="spinner"></span> '
    + `正在找餐廳（${scope}）…每一餐會給你幾家附近的候選，`
    + `日本的行程還會附上食べログ 的分數與特色。</div>`;
  try {
    _itinMeals = await planPost(
      `/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/meal-options`,
      { preferences: (document.getElementById('itin-pref')?.value || '').trim(),
        include_filled: everything });
  } catch (e) {
    box.innerHTML = `<div class="notice error">${escapeHtml(e.message)}</div>`;
    return;
  }
  itinRenderMealOptions();
}

function itinRenderMealOptions() {
  const box = document.getElementById('itin-operation-result')
           || itinOperationBox()
           || document.getElementById('itin-notice');
  if (!box || !_itinMeals) return;
  if (_itinMeals.error) {
    box.innerHTML = `<div class="notice error">${escapeHtml(_itinMeals.error)}</div>`;
    return;
  }
  const meals = (_itinMeals.meals || []).filter(m => (m.candidates || []).length
                                                  || m.note);
  const shorted = meals.filter(m => (m.candidates || []).length < 4).length;
  if (!meals.length) {
    box.innerHTML = '<div class="notice">沒有找到候選。</div>';
    return;
  }
  box.innerHTML = `
    <div class="meal-pick">
      <div class="meal-pick-basis">${escapeHtml(_itinMeals.basis || '')}
        每一餐至少給四個選項；${shorted
          ? `有 ${shorted} 餐湊不到四家，那幾餐下面會寫為什麼。`
          : '湊得出更多就給更多。'}</div>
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
  const current = meal.current ? `
    <div class="meal-current">目前排的是
      <b>${escapeHtml(meal.current.name)}</b>
      ${meal.current.planned_start ? `<span class="meal-dim">${
        escapeHtml(meal.current.planned_start)}–${
        escapeHtml(meal.current.planned_end || '')}</span>` : ''}
      <span class="meal-dim">下面任何一家都可以換過去</span></div>` : '';

  // 食べログ 這一區的高分榜。它們**不一定在 Google 那份名單裡** —— 那正是列出來的
  // 理由：「附近有什麼」跟「這一區哪家強」是兩個問題，而使用者兩個都在問。
  const tb = meal.tabelog || {};
  const top = (tb.top || []).length ? `
    <div class="meal-tabelog-top">
      <div class="meal-tabelog-h">食べログ・${escapeHtml(tb.area || '這一區')} 高分</div>
      <div class="meal-tabelog-sub">分數、類別、預算與特色都是食べログ 上寫的（中文為翻譯）；
        選了要多花一次查詢去換位置${
          tb.priced_out ? `。另有 ${tb.priced_out} 家分數更高，但超出這一餐的預算帶` : ''}。</div>
      ${tb.top.map((r, i) => itinTbRowHtml(meal, r, i)).join('')}
    </div>` : '';

  if (!(meal.candidates || []).length) {
    return `<div class="meal-pick-block">${head}${current}
      <div class="meal-pick-none">${escapeHtml(meal.note || '沒有找到候選。')}</div>
      ${top}</div>`;
  }
  return `<div class="meal-pick-block">${head}${current}
    <div class="meal-pick-cards">
      ${meal.candidates.map(c => itinMealCardHtml(meal, c)).join('')}
    </div>${top}</div>`;
}

function itinMealCardHtml(meal, c) {
  // 每一個數字都標明是誰說的。評分是 Google 的，走路時間是我們估的。
  const t = c.tabelog || null;
  const bits = [
    // 食べログ 放最前面：在日本它比 Google 星等有辨識度得多
    //（3.5 就是當地前 5%，而 Google 一條街五家拉麵全部 4.3–4.6）。
    t && t.score ? `<span class="meal-tabelog" title="食べログ 的分數。3.5 分是當地前 5%">
        食べログ <b>${t.score}</b>${t.review_count
          ? `<span class="meal-dim">（${t.review_count.toLocaleString()} 人）</span>` : ''}</span>` : null,
    c.rating ? `<span class="meal-rate">★ ${c.rating}</span>${
      c.review_count ? `<span class="meal-dim">（${c.review_count.toLocaleString()} 則）</span>` : ''}` : null,
    c.price ? `<span class="meal-price" title="Google 的價位分級">${
      escapeHtml(c.price.symbol)}<span class="meal-dim"> ${escapeHtml(c.price.label)}</span></span>` : null,
    t && (t.genre_zh || t.genre)
      ? `<span class="meal-dim" ${t.genre_zh ? `title="原文：${escapeHtml(t.genre)}"` : ''}>${
          escapeHtml(t.genre_zh || t.genre)}</span>`
      : (c.type ? `<span class="meal-dim">${escapeHtml(c.type)}</span>` : null),
    t && (t.budget_lunch || t.budget_dinner)
      ? `<span class="meal-dim" title="食べログ 的預算帶">${
          escapeHtml(t.budget_lunch || t.budget_dinner)}</span>` : null,
    c.walk && c.walk.metres > 1600 ? '<span class="itv-tag">稍遠</span>' : null,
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
        ${t && (t.pr_zh || t.pr) ? `<div class="meal-sum"
          ${t.pr_zh ? `title="原文：${escapeHtml(t.pr)}"` : ''}>${escapeHtml(t.pr_zh || t.pr)}
          <span class="meal-dim">— 食べログ${t.pr_zh ? '（翻譯）' : ''}</span></div>`
          : (c.summary ? `<div class="meal-sum">${escapeHtml(c.summary)}
          <span class="meal-dim">— Google</span></div>` : '')}
        ${t && (t.awards || []).length ? `<div>${t.awards.map(a =>
          `<span class="meal-tbd-award">${escapeHtml(a)}</span>`).join('')}</div>` : ''}
        <div class="meal-acts">
          <button class="btn btn-track btn-sm"
            data-itin-action="pick-meal" data-day-index="${meal.day_index}" data-slot="${escapeHtml(meal.slot)}" data-place-id="${escapeHtml(c.place_id)}">${meal.current ? '換這家' : '選這家'}</button>
          ${t && itinSafeHttpUrl(t.url) ? `<button class="btn btn-ghost btn-sm"
            title="口コミ 寫什麼好吃、要不要訂位、收不收卡、哪天公休"
            data-itin-action="tb-detail" data-url="${escapeHtml(itinSafeHttpUrl(t.url))}">食べログ詳情</button>` : ''}
          ${itinSafeHttpUrl(c.website) ? `<a class="meal-link" href="${escapeHtml(itinSafeHttpUrl(c.website))}"
            target="_blank" rel="noopener">官網 ↗</a>` : ''}
        </div>
      </div>
    </div>`;
}

/* 食べログ 的分數尺度跟 Google 完全不同（3.5 就是當地前 5%），所以**用字寫出來
   那個數字代表什麼** —— 不要求使用者知道這件事，也不用顏色當唯一的訊號。
   門檻取自食べログ 自己的分布：4.0 以上全國不到 0.3%、3.5 以上約前 5%。 */
function itinTbTier(score) {
  const s = Number(score);
  if (!(s > 0)) return '';
  if (s >= 4.0) return '全國前 0.3%';
  if (s >= 3.5) return '當地前 5%';
  if (s >= 3.0) return '水準以上';
  return '';
}

/* 榜單上的一家店。名次｜分數｜內容｜動作，四欄對齊（見 CSS 的說明）。 */
function itinTbRowHtml(meal, r, index) {
  const meta = [
    r.budget_lunch || r.budget_dinner
      ? `<span class="num">${escapeHtml(r.budget_lunch || r.budget_dinner)}</span>` : '',
    r.review_count ? `<span class="num">${r.review_count.toLocaleString()} 人評價</span>` : '',
    r.station_zh || r.station ? `<span>${escapeHtml(r.station_zh || r.station)}</span>` : '',
  ].filter(Boolean).join('');
  const genre = r.genre_zh || r.genre;
  const safeTbUrl = itinSafeHttpUrl(r.url);
  return `
    <div class="meal-tb-row">
      <div class="meal-tb-rank">${index + 1}</div>
      <div class="meal-tb-score">
        <b>${escapeHtml(String(r.score ?? '—'))}</b>
        <span class="meal-tb-tier">${itinTbTier(r.score)}</span>
      </div>
      <div class="meal-tb-main">
        <div class="meal-tb-name">${escapeHtml(r.name || '')}${
          genre ? ` <span class="meal-tb-genre">${escapeHtml(genre)}</span>` : ''}</div>
        ${meta ? `<div class="meal-tb-meta">${meta}</div>` : ''}
        ${(r.pr_zh || r.pr) ? `<div class="meal-tb-pr"
          ${r.pr_zh ? `title="原文：${escapeHtml(r.pr)}"` : ''}>${
          escapeHtml(r.pr_zh || r.pr)}</div>` : ''}
      </div>
      <div class="meal-tb-acts">
        <button class="btn btn-ghost btn-sm"
          data-itin-action="pick-meal-name" data-day-index="${meal.day_index}" data-slot="${escapeHtml(meal.slot)}" data-meal-name="${escapeHtml(r.name || '')}">${
          meal.current ? '換這家' : '選這家'}</button>
        ${safeTbUrl ? `<button class="btn btn-ghost btn-sm" aria-expanded="false"
          title="口コミ 寫什麼好吃、菜單價錢、要不要訂位、收不收卡、哪天公休"
          data-itin-action="tb-detail" data-url="${escapeHtml(safeTbUrl)}">詳情</button>` : ''}
      </div>
    </div>`;
}

/* 一家店在食べログ 上的詳情：口コミ（什麼好吃）、菜單價錢與注意事項（予約可否／
   付款／定休日）。**按了才抓** —— 一次規劃的榜單有幾十家，全抓一輪是幾十次對
   別人伺服器的請求；後端抓過存 30 天，重看免費。再按一次收合。 */
async function itinTbDetail(btn, url) {
  if (!url) return;
  const host = btn.closest('.meal-tb-row, .meal-card-body');
  if (!host) return;
  const open = host.querySelector('.meal-tb-detail');
  if (open) {
    open.remove();
    btn.textContent = btn.dataset.label || '詳情';
    btn.setAttribute('aria-expanded', 'false');
    return;
  }
  btn.dataset.label = btn.textContent;
  btn.disabled = true; btn.textContent = '查食べログ…';
  let detail;
  try {
    detail = await planPost('/api/itinerary/tabelog-detail', { url });
  } catch (e) {
    btn.disabled = false; btn.textContent = btn.dataset.label;
    notice('itin-notice', e.message);
    return;
  }
  btn.disabled = false; btn.textContent = '收合';
  btn.setAttribute('aria-expanded', 'true');
  const box = document.createElement('div');
  box.className = 'meal-tb-detail';
  box.innerHTML = itinTbDetailHtml(detail, url);
  host.appendChild(box);
}

function itinTbDetailHtml(d, url) {
  // 中文層（後端翻的）：有就用中文當主文、日文原文掛在 hover（title 屬性）——
  // 翻譯可以錯，原文永遠一步之內查得到。沒有 zh（LLM 沒 key／翻失敗）就照舊全日文。
  const zh = d.zh || {};
  // 注意事項 chips：每一個都對得回下面的某一列 —— 它們是同一份資料的重點版，
  // 不是另一個來源。中文版是查表翻的（不經過模型），所以 chips 永遠敢用中文。
  const cautionSrc = d.cautions || [];
  const chips = ((zh.cautions && zh.cautions.length === cautionSrc.length)
      ? zh.cautions : cautionSrc).map((c, i) =>
    `<span class="itv-tag warn" title="${escapeHtml(cautionSrc[i] || '')}">${
      escapeHtml(c)}</span>`).join('');
  const rows = [
    ['予約', d.reserve, zh.reserve], ['付款', d.payment, zh.payment],
    ['營業時間', d.hours, zh.hours], ['定休日', d.closed, zh.closed],
    ['座位', d.seats, zh.seats], ['個室', d.private_room, zh.private_room],
    ['吸菸', d.smoking, zh.smoking], ['停車', d.parking, zh.parking],
    ['帶小孩', d.kids, zh.kids], ['備考', d.remark, zh.remark],
  ].filter(row => row[1]).map(([k, v, zv]) =>
    `<span class="meal-tbd-k">${k}</span>` +
    `<span class="meal-tbd-v" ${zv ? `title="原文：${escapeHtml(v)}"` : ''}>${
      escapeHtml(zv || v)}</span>`).join('');
  // 得獎徽章用有邊框的 chip，不用 emoji 當圖示 —— emoji 在不同系統上長得不一樣，
  // 而且螢幕閱讀器會把它念出來。
  const awards = (d.awards || []).map(a =>
    `<span class="meal-tbd-award">${escapeHtml(a)}</span>`).join('');
  // 菜單與價錢：店家自己刊在食べログ 上的。價錢永遠顯示原文 —— 翻譯不該有
  // 機會改到錢；菜名有翻就用中文（原文在 hover），沒翻就照原文。
  const zhMenu = zh.menu || [];
  const menu = (d.menu || []).map((m, i) => {
    const zm = zhMenu[i] || {};
    return `
    <div class="meal-tbd-dish" ${zm.name ? `title="原文：${escapeHtml(m.name)}"` : ''}>
      <span>${escapeHtml(zm.name || m.name || '')}${
        m.kind === 'コース' ? ' <span class="itv-tag">套餐</span>' : ''}</span>
      <span class="meal-tbd-dish-p">${escapeHtml(m.price || '')}</span>
      ${(zm.desc || m.desc) ? `<div class="meal-tbd-dish-d">${
        escapeHtml(zm.desc || m.desc)}</div>` : ''}
    </div>`;
  }).join('');
  // 「什麼好吃」的答案：食べログ 挑出來的口コミ，招牌菜通常直接寫在標題裡。
  const zhReviews = zh.reviews || [];
  const reviews = (d.reviews || []).map((r, i) => {
    const zr = zhReviews[i] || {};
    return `
    <div class="meal-tbd-rvw">
      <div class="meal-tbd-rvw-t">${escapeHtml(zr.title || r.title || '')}</div>
      ${(zr.excerpt || r.excerpt) ? `<div class="meal-tbd-rvw-x">${
        escapeHtml(zr.excerpt || r.excerpt)}…</div>` : ''}
      <span class="meal-tbd-src">— 食べログ 口コミ${
        r.visited ? `（${escapeHtml(r.visited)} 訪問）` : ''}${
        zr.title && itinSafeHttpUrl(r.url) ? `　<a class="meal-link" href="${escapeHtml(itinSafeHttpUrl(r.url))}"
          target="_blank" rel="noopener">原文 ↗</a>` : ''}</span>
    </div>`;
  }).join('');
  const translated = !!(zh.reviews || zh.hours || zh.reserve);
  const safeDetailUrl = itinSafeHttpUrl(url);
  return `${chips ? `<div class="meal-tbd-chips">${chips}</div>` : ''}
    ${awards ? `<div>${awards}</div>` : ''}
    ${rows ? `<div class="meal-tbd-rows">${rows}</div>` : ''}
    ${menu ? `<div class="meal-tbd-h">菜單與價錢</div>${menu}` : ''}
    ${reviews ? `<div class="meal-tbd-h">吃過的人怎麼寫</div>${reviews}` : ''}
    <div class="meal-tbd-basis">
      ${safeDetailUrl ? `<a class="meal-link" href="${escapeHtml(safeDetailUrl)}" target="_blank"
        rel="noopener">在食べログ 開這家 ↗</a><br>` : ''}
      ${translated
        ? '以上取自食べログ 店家頁，中文為翻譯（滑過看原文，口コミ 有原文連結）——沒有一句是生成的。'
        : '以上每一句都是食べログ 店家頁上寫的，不是生成的。'}</div>`;
}

async function itinPickMealByName(dayIndex, slot, name, btn) {
  // 食べログ 榜單上的店沒有 Google 的 place_id 也沒有座標，而排程需要座標。
  // 所以這一個要多花一次搜尋 —— **按下去之前先說**，不要事後才出現在帳單上。
  if (!confirm(`「${name}」是食べログ 榜上的店，要再查一次 Google 換位置與營業時間`
      + `（1 次查詢）。要加進行程嗎？`)) return;
  if (btn) { btn.disabled = true; btn.textContent = '查詢中…'; }
  try {
    await planPost(
      `/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/meal-options/pick`,
      { day_index: dayIndex, slot, query: name });
  } catch (e) {
    if (btn) { btn.disabled = false; btn.textContent = '選這家'; }
    notice('itin-notice', e.message);
    return;
  }
  _itinMeals.meals = (_itinMeals.meals || []).filter(
    m => !(m.day_index === dayIndex && m.slot === slot));
  await loadItinerary(_itinTrip);
  itinRenderMealOptions();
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
  const box = document.getElementById('itin-operation-result')
           || itinOperationBox()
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
  const after = itinOperationBox();
  if (after) {
    after.innerHTML = `<div class="notice ok">加了 ${done} 家餐廳，時間已經重算，
      順序沒有動。</div>` + (failed.length
        ? `<div class="notice error" style="margin-top:6px">${
            failed.map(escapeHtml).join('；')}</div>` : '');
  }
}


/* ---------- 版本（像 git 一樣可以回頭） ----------
   版本的邊界不是一次 API 呼叫，是一段編輯累積下來的結果 —— 後端
   （itinerary_versions.py）自己會把一段編輯收成一版，前端只負責讀歷史、
   讓使用者手動封版、以及發起復原。復原是「新增一筆歷史」，不是「刪掉之後的
   紀錄」，所以這裡不需要任何樂觀更新：復原完照舊整份重載。 */

const ITIN_VERSION_TRIGGER_LABEL = {
  edit: '手動編輯', agent_generate: 'AI 規劃', agent_schedule: '重排全部', revert: '回復動作',
};

// 快速「回上一步」，不用開版本歷史面板去挑要回哪一版。
//
// 「上一步」的定義：先封版（把還沒收尾的編輯收成它自己的一版 —— 不封的話，
// 使用者剛做的事會被復原默默蓋掉，而不是變成可以復原回去的一筆歷史），
// 封完之後歷史清單的第 0 筆永遠是「現在」，第 1 筆才是「現在之前」——
// 不管使用者按下這顆按鈕的當下有沒有正在編輯，答案都是同一個位置，
// 不必分兩種情況判斷。
async function itinUndoLastChange() {
  try {
    await planPost(`/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/versions/seal`, {});
    const data = await planGet(
      `/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/versions`);
    const sealed = (data.versions || []).filter(v => !v.open);
    if (sealed.length < 2) {
      toast('沒有更早的版本可以回去了', 'info');
      return;
    }
    const target = sealed[1];
    await planPost(
      `/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/versions/${target.seq}/revert`, {});
    toast(`已回到上一步：${target.message || `版本 #${target.seq}`}`, 'success');
  } catch (e) {
    toast(`回上一步失敗：${e.message}`, 'error');
    return;
  }
  await loadItinerary(_itinTrip);
}

async function itinShowVersions() {
  let versions;
  try {
    const data = await planGet(
      `/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/versions`);
    versions = data.versions;
  } catch (e) {
    toast(`讀取版本失敗：${e.message}`, 'error');
    return;
  }
  itinRenderVersionModal(versions);
}

function itinVersionRowHtml(v) {
  if (v.open) {
    return `
      <div class="itin-version-row itin-version-open">
        <span class="itin-version-badge open">進行中</span>
        <span class="itin-version-time">從 ${relTime(v.opened_at)}開始的編輯，還沒封存</span>
      </div>`;
  }
  // 只回一天要選是哪一天 —— 對應 git 的「只復原這個檔案」。選項照目前的天數
  // 給，跟目標版本當時有幾天可能不一樣，但使用者要選的是「回哪一天」，
  // 不是「那個版本有哪幾天」，用現在的天數清單就是對的清單。
  const dayOptions = (_itin.days || [])
    .map(d => `<option value="${d.day_index}">只回 Day ${d.day_index}</option>`).join('');
  return `
    <div class="itin-version-row">
      <div class="itin-version-meta">
        <span class="itin-version-badge">#${v.seq}</span>
        <span class="itin-version-trigger">${
          escapeHtml(ITIN_VERSION_TRIGGER_LABEL[v.trigger] || v.trigger)}</span>
        <span class="itin-version-time" title="${absTime(v.sealed_at)}">${relTime(v.sealed_at)}</span>
      </div>
      <div class="itin-version-msg">${escapeHtml(v.message || '')}</div>
      <div class="itin-version-actions">
        <select id="itin-version-scope-${v.seq}">
          <option value="">整趟行程</option>
          ${dayOptions}
        </select>
        <button class="btn btn-ghost btn-sm" onclick="itinRevertVersion(${v.seq})">回復到這版</button>
      </div>
    </div>`;
}

function itinRenderVersionModal(versions) {
  const body = `<div class="modal-scroll itin-version-list">${
    versions.length ? versions.map(itinVersionRowHtml).join('')
      : '<div class="plan-empty">還沒有任何版本紀錄 —— 編輯過一次之後才會開始記。</div>'
  }</div>`;
  openModal({
    title: '版本歷史',
    bodyHtml: body,
    confirmLabel: '封存目前的編輯',
    cancelLabel: '關閉',
    onConfirm: async () => {
      try {
        const result = await planPost(
          `/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/versions/seal`, {});
        toast(result.sealed ? '已封存為新版本' : '目前沒有還沒封存的編輯',
              result.sealed ? 'success' : 'info');
      } catch (e) {
        toast(`封存失敗：${e.message}`, 'error');
      }
      closeModal(null);
      itinShowVersions();
    },
  });
}

function itinRevertVersion(seq) {
  const select = document.getElementById(`itin-version-scope-${seq}`);
  const dayIndex = select && select.value ? Number(select.value) : null;
  closeModal(null);
  itinConfirmRevert(seq, dayIndex);
}

async function itinConfirmRevert(seq, dayIndex) {
  const label = dayIndex ? `Day ${dayIndex}` : '整趟行程';
  const ok = await confirmModal(
    `回復到版本 #${seq}`,
    `${label}會變回那個版本當時的樣子。這個動作本身也會留下一筆新的版本紀錄，`
    + '隨時可以再復原回來。',
    { confirmLabel: '回復', danger: true });
  if (!ok) return;
  try {
    await planPost(
      `/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/versions/${seq}/revert`,
      dayIndex ? { day_index: dayIndex } : {});
    toast('已回復', 'success');
  } catch (e) {
    toast(`回復失敗：${e.message}`, 'error');
    return;
  }
  await loadItinerary(_itinTrip);
}

async function itinRegenerateDayPreview(dayIndex) {
  let preview;
  try {
    preview = await planPost(
      `/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/days/${dayIndex}/regenerate`,
      { preferences: (document.getElementById('itin-pref')?.value || '').trim(), confirm: false });
  } catch (e) {
    notice('itin-notice', e.message);
    return;
  }
  const dp = preview.diff_preview || {};
  const dayDiff = (dp.days || [])[0] || {};
  const keep = (dayDiff.will_keep || []).map(i => i.name).filter(Boolean).join('、') || '無';
  const replace = (dayDiff.will_replace || []).map(i => i.name).filter(Boolean).join('、') || '無';
  const calls = preview.estimated_api_calls || {};
  const detailLines = [
    preview.summary || '',
    `• 將保留（已釘選）：${keep}`,
    `• 將替換（未釘選）：${replace}`,
    `• 預估 API 呼叫：${calls.total || 0} 次（約 NT$${preview.estimated_cost_twd || 0}）`,
  ].filter(Boolean).join('\n');
  const ok = await confirmModal(
    `重排 Day ${dayIndex} 預覽`,
    detailLines,
    { confirmLabel: '確認重新規劃', danger: true });
  if (!ok) return;
  try {
    await planPost(
      `/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/days/${dayIndex}/regenerate`,
      { preferences: (document.getElementById('itin-pref')?.value || '').trim(), confirm: true });
    toast(`Day ${dayIndex} 已重新規劃`, 'success');
  } catch (e) {
    notice('itin-notice', e.message);
    return;
  }
  await loadItinerary(_itinTrip);
}


/* ---------- 爬文＋YouTube 推薦整合層（內嵌於「找地點／餐廳」與「找餐廳建議」） ----------
   不另開獨立分頁：使用者平常搜尋餐廳或好玩的地方時，系統預設同步爬取網路攻略文章
   與 YouTube 旅遊影片，補齊實景照片、推薦餐點與價錢、地點交通與原文／YT 時間軸出處。 */

const ITIN_RESEARCH_CATS = [
  { key: 'all',      label: '全部（美食＋景點）' },
  { key: 'food',     label: '餐廳美食' },
  { key: 'sight',    label: '景點好玩' },
  { key: 'cafe',     label: '咖啡甜點' },
  { key: 'shop',     label: '逛街伴手禮' },
  { key: 'activity', label: '體驗玩法' },
];

const ITIN_RESEARCH_CAT_BADGE = {
  food: '餐廳美食',
  sight: '好玩景點',
  cafe: '咖啡甜點',
  shop: '逛街購物',
  activity: '體驗玩法',
};

async function itinLoadResearchHistory() {
  if (!_itinTrip) return;
  try {
    const res = await planGet(`/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/research/history`);
    _itinResearchHistory = res.history || [];
    itinRenderResearchHistory();
    if (!_itinResearch && _itinResearchHistory.length && _itinResearchHistory[0].dossier) {
      _itinResearch = _itinResearchHistory[0].dossier;
      itinRenderResearchResults();
    }
  } catch (_) {
    // 沒有紀錄或尚未初始化時靜默略過
  }
}

function itinRenderResearchHistory() {
  const box = document.getElementById('itin-research-history');
  if (!box) return;
  if (!_itinResearchHistory.length) {
    box.innerHTML = '';
    return;
  }
  const activeKey = _itinResearch?.cache_key || '';
  box.innerHTML = `
    <span class="itin-res-history-label">最近功課：</span>
    ${_itinResearchHistory.map(h => `
      <button type="button" class="itin-res-hist-chip ${h.cache_key === activeKey ? 'active' : ''}"
        data-itin-action="research-history" data-cache-key="${escapeHtml(h.cache_key)}">
        ${escapeHtml(h.topic || '功課清單')}
        <small>${h.spot_count || 0} 點</small>
      </button>`).join('')}`;
}

function itinSelectResearchHistory(cacheKey) {
  const hit = _itinResearchHistory.find(h => h.cache_key === cacheKey);
  if (!hit || !hit.dossier) return;
  _itinResearch = hit.dossier;
  _itinResearchFilterCat = 'all';
  _itinResearchFilterSrc = 'all';
  itinRenderResearchHistory();
  itinRenderResearchResults();
}

function itinStopResearchProgress() {
  if (_itinResearchTimer) {
    clearInterval(_itinResearchTimer);
    _itinResearchTimer = null;
  }
}

function itinStartResearchProgress() {
  itinStopResearchProgress();
  const statusEl = document.getElementById('itin-research-status');
  const poll = async () => {
    if (!_itinTrip) return;
    try {
      const p = await planGet(`/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/research/progress`);
      if (statusEl && p && p.message && p.status === 'running') {
        statusEl.innerHTML = `<div class="itin-res-loading"><span class="spinner"></span> ${escapeHtml(p.message)}</div>`;
      }
    } catch (_) {}
  };
  _itinResearchTimer = setInterval(poll, 1200);
}

function itinResearchSpotIsInTrip(spotName) {
  if (!spotName) return false;
  const norm = String(spotName).trim().toLowerCase();
  if (_itinResearchAdded.has(norm)) return true;
  if (!_itin) return false;
  const all = [
    ...(_itin.candidates || []),
    ...(_itin.days || []).flatMap(d => [...(d.items || []), ...(d.overflow || [])]),
  ];
  return all.some(i => String(i.name || '').trim().toLowerCase() === norm);
}

function itinRenderResearchResults() {
  const box = document.getElementById('itin-research-results');
  if (!box || !_itinResearch) return;
  const data = _itinResearch;
  const allSpots = data.spots || [];
  const webSources = data.web_sources || [];
  const ytSources = data.youtube_sources || [];
  const warnings = data.warnings || [];

  // 依目前篩選條件過濾
  const filtered = allSpots
    .map((spot, origIdx) => ({ spot, origIdx }))
    .filter(({ spot }) => {
      if (_itinResearchFilterCat !== 'all' && spot.category !== _itinResearchFilterCat) return false;
      if (_itinResearchFilterSrc === 'consensus' && (spot.mention_count || 0) < 2) return false;
      if (_itinResearchFilterSrc === 'youtube' && !(spot.youtube_mentions > 0)) return false;
      if (_itinResearchFilterSrc === 'web' && !(spot.web_mentions > 0)) return false;
      return true;
    });

  // 各分類數量統計
  const catCounts = {};
  for (const s of allSpots) {
    catCounts[s.category] = (catCounts[s.category] || 0) + 1;
  }
  const consensusCount = allSpots.filter(s => (s.mention_count || 0) >= 2).length;
  const ytSpotCount = allSpots.filter(s => s.youtube_mentions > 0).length;
  const webSpotCount = allSpots.filter(s => s.web_mentions > 0).length;

  const overviewHtml = `
    <div class="itin-res-overview">
      <div class="itin-res-overview-head">
        <div>
          <div class="itin-res-kicker">功課整理 · ${escapeHtml(data.topic || data.destination || '')}</div>
          <div class="itin-res-stats">
            分析 <b>${webSources.length}</b> 篇攻略文章 ＋ <b>${ytSources.length}</b> 部 YouTube 影片
            → 彙整 <b>${allSpots.length}</b> 個推薦地點
            ${consensusCount ? `（其中 <b>${consensusCount}</b> 個為多人一致推薦）` : ''}
            ${data.cached ? '<span class="itin-res-pill muted">快取結果</span>' : ''}
          </div>
        </div>
        <button type="button" class="btn btn-ghost btn-sm" onclick="itinSearch(true)"
          title="略過快取重新爬取最新文章與影片">${icon('refresh',{size:14})} 重新抓取</button>
      </div>
      ${data.overview ? `<p class="itin-res-overview-text">${escapeHtml(data.overview)}</p>` : ''}
      ${warnings.length ? `<div class="itin-res-warn">${warnings.map(escapeHtml).join('；')}</div>` : ''}
    </div>`;

  const filterBarHtml = allSpots.length ? `
    <div class="itin-res-filters">
      <div class="itin-res-filter-group">
        <button type="button" class="itin-res-fbtn ${_itinResearchFilterCat === 'all' ? 'active' : ''}"
          data-itin-action="research-cat" data-cat="all">全部 (${allSpots.length})</button>
        ${Object.entries(ITIN_RESEARCH_CAT_BADGE)
          .filter(([k]) => catCounts[k])
          .map(([k, lbl]) => `
            <button type="button" class="itin-res-fbtn ${_itinResearchFilterCat === k ? 'active' : ''}"
              data-itin-action="research-cat" data-cat="${k}">${escapeHtml(lbl)} (${catCounts[k]})</button>`).join('')}
      </div>
      <div class="itin-res-filter-group">
        <button type="button" class="itin-res-fbtn ${_itinResearchFilterSrc === 'all' ? 'active' : ''}"
          data-itin-action="research-src" data-src="all">所有來源</button>
        ${consensusCount ? `<button type="button" class="itin-res-fbtn ${_itinResearchFilterSrc === 'consensus' ? 'active' : ''}"
          data-itin-action="research-src" data-src="consensus">多人共識 (${consensusCount})</button>` : ''}
        ${ytSpotCount ? `<button type="button" class="itin-res-fbtn ${_itinResearchFilterSrc === 'youtube' ? 'active' : ''}"
          data-itin-action="research-src" data-src="youtube">YT 推薦 (${ytSpotCount})</button>` : ''}
        ${webSpotCount ? `<button type="button" class="itin-res-fbtn ${_itinResearchFilterSrc === 'web' ? 'active' : ''}"
          data-itin-action="research-src" data-src="web">文章推薦 (${webSpotCount})</button>` : ''}
      </div>
    </div>` : '';

  const cardsHtml = filtered.length
    ? `<div class="itin-res-grid">${filtered.map(({ spot, origIdx }) => itinResearchSpotCardHtml(spot, origIdx)).join('')}</div>`
    : `<div class="plan-empty">${allSpots.length ? '目前篩選條件下沒有符合的推薦點，可切換上方分類。' : '這一輪沒有整理出具體地點，可換個關鍵字再試。'}</div>`;

  const sourcesDrawerHtml = (webSources.length || ytSources.length) ? `
    <details class="itin-res-sources-drawer">
      <summary>查看本次爬取的 ${webSources.length} 篇網路文章與 ${ytSources.length} 部 YouTube 影片原始來源</summary>
      <div class="itin-res-sources-grid">
        ${ytSources.length ? `
          <div class="itin-res-src-col">
            <h4>${icon('play',{size:14})} YouTube 旅遊影片（${ytSources.length}）</h4>
            ${ytSources.map(v => {
              const safeUrl = itinSafeHttpUrl(v.url);
              const safeThumb = itinSafeHttpUrl(v.thumbnail);
              return `
                <a class="itin-res-yt-row" href="${escapeHtml(safeUrl)}" target="_blank" rel="noopener noreferrer">
                  ${safeThumb ? `<img src="${escapeHtml(safeThumb)}" alt="" loading="lazy" onerror="this.remove()">` : ''}
                  <div>
                    <div class="itin-res-src-title">[${escapeHtml(v.ref)}] ${escapeHtml(v.title)}</div>
                    <div class="itin-res-src-meta">
                      ${escapeHtml(v.channel || 'YouTube')}
                      ${v.duration ? ` · ${escapeHtml(v.duration)}` : ''}
                      ${v.views ? ` · ${escapeHtml(v.views)}` : ''}
                      ${v.chapter_count ? ` · ${v.chapter_count} 個時間軸章節` : ''}
                    </div>
                  </div>
                </a>`;
            }).join('')}
          </div>` : ''}
        ${webSources.length ? `
          <div class="itin-res-src-col">
            <h4>${icon('bookOpen',{size:14})} 網路攻略文章（${webSources.length}）</h4>
            ${webSources.map(w => {
              const safeUrl = itinSafeHttpUrl(w.url);
              return `
                <a class="itin-res-web-row" href="${escapeHtml(safeUrl)}" target="_blank" rel="noopener noreferrer">
                  <div class="itin-res-src-title">[${escapeHtml(w.ref)}] ${escapeHtml(w.title)}</div>
                  <div class="itin-res-src-meta">${escapeHtml(w.domain || '')}${w.crawled ? ' · 已讀全文' : ' · 摘要'}</div>
                  ${w.snippet ? `<div class="itin-res-src-snip">${escapeHtml(w.snippet)}</div>` : ''}
                </a>`;
            }).join('')}
          </div>` : ''}
      </div>
    </details>` : '';

  box.innerHTML = overviewHtml + filterBarHtml + cardsHtml + sourcesDrawerHtml;
}

function itinResearchSpotCardHtml(spot, origIdx) {
  const catLabel = ITIN_RESEARCH_CAT_BADGE[spot.category] || '推薦地點';
  const count = spot.mention_count || (spot.mentions || []).length || 1;
  const consensusBadge = spot.cross_source
    ? `<span class="itin-res-consensus hot">文章＋YT 一致推薦（${count} 來源）</span>`
    : count >= 2
      ? `<span class="itin-res-consensus hot">${count} 個來源推薦</span>`
      : `<span class="itin-res-consensus">${spot.youtube_mentions ? 'YT 推薦' : '攻略推薦'}</span>`;

  const already = itinResearchSpotIsInTrip(spot.name);
  const isFood = spot.category === 'food' || spot.category === 'cafe';
  const photoUrl = itinSafeHttpUrl(spot.photo_url || '');
  const mapsUrl = itinSafeHttpUrl(spot.google_maps_url || '');

  const recItems = (spot.recommended_items || []).length
    ? spot.recommended_items
    : (spot.highlights || []).map(h => ({ name: h, price: null }));
  const itemsHtml = recItems.length ? `
    <div class="itin-res-block">
      <div class="itin-res-block-label">${isFood ? '推薦必點餐點' : '必看／必體驗亮點'}</div>
      <div class="itin-res-tags">
        ${recItems.slice(0, 4).map(it => {
          const nm = typeof it === 'object' ? (it.name || '') : String(it || '');
          const pr = typeof it === 'object' ? (it.price || '') : '';
          return nm ? `<span class="itin-res-hl-chip">${escapeHtml(nm)}${pr ? ` <b>${escapeHtml(pr)}</b>` : ''}</span>` : '';
        }).join('')}
      </div>
    </div>` : '';

  const facts = [];
  if (spot.price_hint) facts.push(`<span class="itin-res-fact price">價位：${escapeHtml(spot.price_hint)}</span>`);
  if (spot.hours_hint) facts.push(`<span class="itin-res-fact">營業：${escapeHtml(spot.hours_hint)}</span>`);
  if (spot.station_hint || spot.address) {
    facts.push(`<span class="itin-res-fact">地點：${escapeHtml([spot.address, spot.station_hint].filter(Boolean).join(' · '))}</span>`);
  }
  const factsHtml = (facts.length || mapsUrl) ? `
    <div class="itin-res-facts">
      ${facts.join('')}
      ${mapsUrl ? `<a class="itin-res-fact link" href="${escapeHtml(mapsUrl)}" target="_blank" rel="noopener noreferrer">Google 地圖 ↗</a>` : ''}
    </div>` : '';

  const tipsHtml = (spot.tips || []).length ? `
    <div class="itin-res-block">
      <div class="itin-res-block-label">功課提醒</div>
      <ul class="itin-res-tips">
        ${spot.tips.map(t => `<li>${escapeHtml(t)}</li>`).join('')}
      </ul>
    </div>` : '';

  const mentionsHtml = (spot.mentions || []).length ? `
    <div class="itin-res-mentions">
      ${spot.mentions.map(m => {
        const safeUrl = itinSafeHttpUrl(m.url);
        const isYt = m.source_type === 'youtube';
        const badge = isYt
          ? `${icon('play',{size:12})} ${escapeHtml(m.author || 'YouTube')}${m.timestamp ? ` ${escapeHtml(m.timestamp)}` : ''}`
          : `${icon('bookOpen',{size:12})} ${escapeHtml(m.author || '攻略文章')}`;
        return `
          <div class="itin-res-mention-row">
            ${safeUrl
              ? `<a class="itin-res-mention-src ${isYt ? 'yt' : 'web'}" href="${escapeHtml(safeUrl)}" target="_blank" rel="noopener noreferrer" title="${escapeHtml(m.title || '')}">${badge}</a>`
              : `<span class="itin-res-mention-src ${isYt ? 'yt' : 'web'}">${badge}</span>`}
            <span class="itin-res-mention-quote">${escapeHtml(m.quote || m.title || '')}</span>
          </div>`;
      }).join('')}
    </div>` : '';

  return `
    <article class="itin-res-card ${count >= 2 ? 'is-consensus' : ''}">
      <div class="itin-res-card-top">
        ${photoUrl ? `<img class="itin-res-photo" src="${escapeHtml(photoUrl)}" alt="${escapeHtml(spot.name || '')}" loading="lazy" onerror="this.remove()">` : ''}
        <div class="itin-res-card-title-wrap">
          <div class="itin-res-card-badges">
            <span class="itin-res-cat-tag cat-${escapeHtml(spot.category || 'sight')}">${escapeHtml(catLabel)}</span>
            ${spot.area ? `<span class="itin-res-area-tag">${escapeHtml(spot.area)}</span>` : ''}
            ${consensusBadge}
          </div>
          <h4>
            ${escapeHtml(spot.name)}
            ${spot.local_name ? `<small>${escapeHtml(spot.local_name)}</small>` : ''}
          </h4>
          ${spot.summary ? `<p class="itin-res-summary">${escapeHtml(spot.summary)}</p>` : ''}
        </div>
      </div>

      ${itemsHtml}
      ${factsHtml}
      ${tipsHtml}
      ${mentionsHtml}

      <div class="itin-res-card-foot">
        <div class="itin-res-tags-mini">
          ${(spot.tags || []).slice(0, 3).map(t => `<span>#${escapeHtml(t)}</span>`).join('')}
        </div>
        <div class="itin-res-card-acts">
          ${isFood ? `
            <select class="itin-res-slot-sel" id="itin-res-slot-${origIdx}" aria-label="指定餐期">
              <option value="">不限餐期</option>
              <option value="lunch">排為午餐</option>
              <option value="dinner">排為晚餐</option>
            </select>` : ''}
          <button type="button" class="btn ${already ? 'btn-ghost' : 'btn-track'} btn-sm"
            data-itin-action="research-add" data-spot-idx="${origIdx}"
            ${already ? 'disabled' : ''}>
            ${already ? '✓ 已在行程' : '＋ 加入行程'}
          </button>
        </div>
      </div>
    </article>`;
}

async function itinAddResearchedSpot(spotIdx, btn) {
  if (!_itinTrip || !_itinResearch || !(_itinResearch.spots || [])[spotIdx]) return;
  const spot = _itinResearch.spots[spotIdx];
  const dayVal = document.getElementById('itin-q-day')?.value || '';
  const dayIndex = dayVal ? Number(dayVal) : null;
  const slotSel = document.getElementById(`itin-res-slot-${spotIdx}`);
  const mealSlot = slotSel && slotSel.value ? slotSel.value : null;

  if (btn) {
    btn.disabled = true;
    btn.textContent = '定位加入中…';
  }
  try {
    const res = await planPost(
      `/api/trips/${encodeURIComponent(_itinTrip)}/itinerary/research/add`,
      { spot, day_index: dayIndex, meal_slot: mealSlot });
    _itinResearchAdded.add(String(spot.name || '').trim().toLowerCase());
    const targetLabel = dayIndex ? `Day ${dayIndex}` : '待安排候選清單';
    if (res.warning) {
      toast(`已加入 ${targetLabel}（${res.warning}）`, 'info');
    } else {
      toast(`已將「${spot.name}」連同功課筆記加入 ${targetLabel}`, 'success');
    }
    _itinResearchOpen = true;
    await loadItinerary(_itinTrip);
  } catch (e) {
    if (btn) {
      btn.disabled = false;
      btn.textContent = '＋ 加入行程';
    }
    toast(`加入失敗：${e.message}`, 'error');
  }
}
