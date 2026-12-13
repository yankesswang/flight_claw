/* 住宿：機票之外的另一半成本。
 *
 * 原始設計刻意不給住宿自己的分頁（住宿是行程的一部分，不是獨立的決定），
 * 所以它掛在四個既有的地方：
 *
 *   1. 成本模式切換 —— 日曆／地圖／趨勢圖／列表同時換成「機票＋住宿」
 *   2. 行程抽屜多一段 —— 價格帶＋候選＋釘選＋「我訂了」
 *   3. 今日機會多兩種卡 —— 可改訂／取消期限（兩者都有截止日，排在機票訊號之前）
 *   4. 搜尋結果多一行＋候選卡 —— 那幾天大概多少、要不要順手追
 *
 * 後來多了第五個：獨立的「住宿搜尋」分頁（檔案最下方）。京都這類沒有機場的
 * 城市在機票語彙裡沒有入口，而 booking_scrape 上線後「只查住宿」成了真實需求。
 * 分頁刻意只有 表單＋價格帶＋候選卡＋追蹤清單，不複製日曆／地圖那套 ——
 * 原始設計反對的是複製四個檢視，不是反對一個入口。 */

const STAY = {
  enabled: false, ready: false, adults: 2, rooms: 1,
  providers: [], final_call_days: 3, rebook_pct: 5, min_band_samples: 8,
};

// 'flight' = 只看機票（預設，與加入住宿功能前完全相同）
// 'total'  = 機票 × 人數 + 住宿 × 晚數 × 房數
let _costMode = 'flight';

let _stayBands = new Map();        // `${city}|${checkin}|${nights}` → band
let _airportCity = {};             // NRT → TYO
let _cityMeta = {};                // TYO → {name, areas}
let _cityByName = {};              // 京都 / KYOTO → UKY（沒有機場的城市只能這樣進來）
let _stayRefLoaded = null;
let _stayConfigLoaded = null;

const stayKey = (city, checkin, nights) => `${city}|${checkin}|${nights}`;

function safeStayUrl(url) {
  const raw = String(url == null ? '' : url).trim();
  return /^https?:\/\//i.test(raw) ? raw : '';
}

if (typeof document !== 'undefined') {
  document.addEventListener('click', (e) => {
    const el = e.target.closest?.('[data-stay-action]');
    if (!el) return;
    const act = el.dataset.stayAction;
    if (act === 'content') {
      openStayContent(el.dataset.propertyId || '', el.dataset.refresh === '1');
    } else if (act === 'track') {
      trackStay(el.dataset.propertyId || '', el.dataset.city || '', el.dataset.checkin || '', el.dataset.checkout || '', el.dataset.flightId || '');
    } else if (act === 'track-search') {
      trackStayFromSearch(el, el.dataset.propertyId || '', el.dataset.city || '', el.dataset.checkin || '', el.dataset.checkout || '');
    } else if (act === 'track-tab') {
      trackStayFromTab(el, el.dataset.propertyId || '', el.dataset.city || '', el.dataset.checkin || '', el.dataset.checkout || '');
    } else if (act === 'detail') {
      toggleStayTrackDetail(el, el.dataset.trackId || '');
    } else if (act === 'untrack') {
      untrackStay(el.dataset.trackId || '');
    } else if (act === 'clear-booking') {
      clearStayBooking(el.dataset.trackId || '');
    } else if (act === 'book-form') {
      const s = el.dataset.suggested;
      openBookingForm(el.dataset.trackId || '', s ? Number(s) : null);
    } else if (act === 'prefill-flight') {
      prefillSelectedFlightTrack(
        el.dataset.origin || '',
        el.dataset.dest || '',
        el.dataset.date || '',
        el.dataset.ret || '',
        el.dataset.cabin || '',
        el.dataset.stops || 'ANY',
      );
    }
  });
}

async function loadStayConfig() {
  if (_stayConfigLoaded) return _stayConfigLoaded;
  _stayConfigLoaded = fetch(`${API}/api/stays/config`)
    .then(r => r.ok ? r.json() : null)
    .then(d => {
      if (d) Object.assign(STAY, d, { ready: d.ready });
      return STAY;
    })
    .catch(() => STAY);
  return _stayConfigLoaded;
}

/* 機場 → 城市對照。住宿是城市的事，機票是機場的事：NRT 和 HND 是兩個機場、
 * 一個旅館市場，CTS 在千歲但沒有人住千歲。少了這一層，同一個東京會查兩次。 */
async function ensureStayReference() {
  if (_stayRefLoaded) return _stayRefLoaded;
  _stayRefLoaded = fetch(`${API}/api/stays/cities`)
    .then(r => r.ok ? r.json() : { cities: [] })
    .then(d => {
      (d.cities || []).forEach(city => {
        _cityMeta[city.code] = city;
        (city.airports || []).forEach(code => { _airportCity[code] = city.code; });
        // 名稱也能查：京都（UKY）這類沒有機場的城市，使用者只可能用名字或
        // 城市代碼輸入，走機場對照永遠是 null。
        if (city.name) _cityByName[city.name] = city.code;
        if (city.name_en) _cityByName[city.name_en.toUpperCase()] = city.code;
      });
      return _cityMeta;
    })
    .catch(() => ({}));
  return _stayRefLoaded;
}

function stayCityOf(code) {
  // 依序：城市代碼本身（UKY）→ 機場代碼對照（KIX→OSA）→ 城市名（京都/KYOTO）。
  if (_cityMeta[code]) return code;
  return _airportCity[code] || _cityByName[code] || null;
}

// ---------- 成本模式 ----------

function stayNightlyFor(dest, depart, nights) {
  const city = stayCityOf(dest);
  if (!city) return null;
  const band = _stayBands.get(stayKey(city, depart, nights));
  if (!band || !band.usable) return null;
  return band.p50_twd != null ? band.p50_twd : band.p50;
}

/* 接合點：追蹤航班與掃描組合都在這裡多一個成本欄位，四個檢視原封不動吃同一份資料。
 * trackedToCombos() 之於「兩種資料範圍共用四個檢視」是什麼，這個函式就之於
 * 「兩種成本模式共用四個檢視」。 */
function applyStayCost(list) {
  if (_costMode !== 'total') return list || [];
  const travellers = STAY.adults || 1;
  const rooms = STAY.rooms || 1;
  return (list || []).map(combo => {
    const flightTotal = Math.round((combo.total_twd || 0) * travellers);
    const nightly = stayNightlyFor(combo.dest, combo.depart, combo.nights);
    if (nightly == null) {
      // 沒有住宿資料就顯示機票的部分並標記出來 —— 絕不用區域中位數補值。
      // 估算值混進真實值裡，使用者無從分辨哪個數字能信。
      return { ...combo, _flightTwd: flightTotal, _stayTwd: null,
               _stayMissing: true, total_twd: flightTotal };
    }
    const stayTotal = Math.round(nightly * (combo.nights || 1) * rooms);
    return { ...combo, _flightTwd: flightTotal, _stayTwd: stayTotal,
             _stayNightly: Math.round(nightly), _stayMissing: false,
             total_twd: flightTotal + stayTotal };
  });
}

/* 日曆格子的價格。機票模式回原本的數字；總成本模式下住宿缺資料時加一個標記，
 * 因為一個「只有機票」的總成本和一個真的總成本長得一樣就是在騙人。 */
function costPriceHtml(deal) {
  const text = 'NT$' + (deal.total_twd || 0).toLocaleString();
  if (_costMode !== 'total' || !deal._stayMissing) return text;
  return `${text}<sup class="cost-partial" title="這個城市這幾天還沒有住宿資料，只含機票">＋?</sup>`;
}

function costModeLabel() {
  const rooms = STAY.rooms > 1 ? `${STAY.rooms}房` : '1房';
  return `＋住宿（${STAY.adults}人${rooms}）`;
}

async function setCostMode(mode) {
  if (mode === _costMode) return;
  if (mode === 'total') {
    if (!STAY.ready) {
      toast('尚未設定住宿來源，請先在 .env 設定 AMADEUS_CLIENT_ID 或 TRAVELPAYOUTS_TOKEN。', 'info');
      return;
    }
    await ensureStayReference();
    await ensureStayBands(_currentDeals);
  }
  _costMode = mode;
  renderCostToggle();
  repaintCostViews();
}

/* 一次抓齊目前畫面上所有城市的價格帶，而不是每格一次請求：日曆一次畫 31 格、
 * 列表一次畫幾百列，而且四個檢視必須同時換 —— 只改列表的話，日曆還停在機票價，
 * 兩邊會顯示互相矛盾的「最便宜日期」，那比沒有這個功能更糟。 */
async function ensureStayBands(combos) {
  const cities = [...new Set((combos || [])
    .map(c => stayCityOf(c.dest)).filter(Boolean))];
  if (!cities.length) return;
  try {
    const params = new URLSearchParams({ cities: cities.join(','), adults: STAY.adults });
    const res = await fetch(`${API}/api/stays/bands?${params}`);
    if (!res.ok) return;
    const data = await res.json();
    (data.bands || []).forEach(band => {
      _stayBands.set(stayKey(band.city_code, band.checkin, band.nights), band);
    });
  } catch (e) { /* 住宿抓不到不該讓票價畫面壞掉 */ }
}

/* 四個檢視一起重畫。分開重畫就會出現「列表說 2/4 最便宜、日曆說 2/11 最便宜」。 */
function repaintCostViews() {
  const deals = applyStayCost(_currentDeals);
  const tableDeals = typeof isBoardScope === 'function' && !isBoardScope()
    && typeof _currentTableDeals !== 'undefined' && _currentTableDeals.length
    ? applyStayCost(_currentTableDeals) : deals;
  renderCalendar(deals, _trendsMonths);
  setMapData({ top_deals: deals, monthly_summary: applyStayCost(_currentMonthly || []) });
  renderDealsTable(tableDeals);
  if (typeof isBoardScope === 'function' && isBoardScope()) {
    if (typeof renderBoardChart === 'function') renderBoardChart(_trackedAllFlights || []);
  } else {
    renderTrendsChart(deals);
  }
  if (_trendView === 'map' && typeof renderWorldMap === 'function') renderWorldMap();
  renderCostSummary(deals);
}

function renderCostToggle() {
  const host = document.getElementById('cost-mode');
  if (!host) return;
  if (!STAY.enabled) { host.innerHTML = ''; return; }
  const demo = (STAY.providers || []).some(p => p.name === 'demo' && p.configured);
  host.innerHTML = `
    <span class="scope-label" style="margin-left:12px">成本</span>
    <button class="btn btn-ghost btn-sm ${_costMode === 'flight' ? 'active-view' : ''}"
            onclick="setCostMode('flight')">機票</button>
    <button class="btn btn-ghost btn-sm ${_costMode === 'total' ? 'active-view' : ''}"
            onclick="setCostMode('total')" ${STAY.ready ? '' : 'title="尚未設定住宿來源"'}>
      ${escapeHtml(costModeLabel())}
    </button>
    ${demo ? '<span class="stay-demo-badge" title="目前住宿來源是 demo，價格是產生的示範資料">示範資料</span>' : ''}
  `;
}

/* 切到總成本時說清楚有多少組合是有住宿資料的。「38 個組合中 12 個有住宿資料」
 * 和「38 個都有」在畫面上長得一樣，但意思完全不同。 */
function renderCostSummary(deals) {
  const host = document.getElementById('cost-summary');
  if (!host) return;
  if (_costMode !== 'total') { host.innerHTML = ''; return; }
  const total = deals.length;
  const missingDeals = deals.filter(d => d._stayMissing);
  const withStay = total - missingDeals.length;
  _missingCells = missingCellsOf(missingDeals);
  host.innerHTML = `
    <div class="cost-summary">
      總成本 = 機票 × ${STAY.adults} 人 ＋ 住宿 × 晚數 × ${STAY.rooms} 房。
      ${withStay} / ${total} 個組合有住宿價格帶${missingDeals.length ? `，另外 ${missingDeals.length} 個只含機票（標 <span class="cost-partial">＋?</span>）` : ''}。
      住宿價格用該城市同期的中位數，不是特定一間旅館。
      ${_missingCells.length ? `
        <button class="btn btn-ghost btn-sm" id="fill-stay-btn" onclick="fillStayBands()">
          補齊這個畫面（${_missingCells.length} 次查詢${_missingCells.length > 40 ? '，一次最多 40' : ''}）
        </button>
        <span class="stay-hint">住宿掃描只查你已經追蹤的行程，這裡是還沒追蹤的組合。</span>` : ''}
    </div>`;
}

/* 畫面上缺住宿的組合 → 去重後的城市／入住日／晚數。
 *
 * 為什麼要有一顆按鈕而不是自動補：切換成本模式不該安靜地花掉當天的爬取預算。
 * 使用者看得到這要花幾次查詢，然後自己決定 —— 跟 §6 說「預算被切掉的部分一定要
 * 講出來」是同一條原則。 */
let _missingCells = [];

function missingCellsOf(deals) {
  const seen = new Map();
  (deals || []).forEach(d => {
    const city = stayCityOf(d.dest);
    if (!city || !d.depart || !d.nights) return;
    const key = stayKey(city, d.depart, d.nights);
    if (!seen.has(key)) {
      seen.set(key, { city, checkin: d.depart, nights: d.nights, adults: STAY.adults });
    }
  });
  return [...seen.values()];
}

async function fillStayBands() {
  if (!_missingCells.length) return;
  const btn = document.getElementById('fill-stay-btn');
  if (btn) { btn.disabled = true; btn.textContent = '查詢中…'; }
  try {
    const res = await fetch(`${API}/api/stays/bands/fill`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ cells: _missingCells }),
    });
    if (!res.ok) throw new Error((await res.json()).detail?.error || `HTTP ${res.status}`);
    const data = await res.json();
    if (data.dropped) {
      toast(`一次最多查 ${data.cap} 組，這次先查 ${data.queued} 組，剩下的 ${data.dropped} 組可以再按一次。`, 'info');
    }
    await waitForStayJob(data.job.id, btn);
    _stayBands.clear();
    await ensureStayBands(_currentDeals);
    repaintCostViews();
    toast('住宿價格已補上。', 'success');
  } catch (e) {
    toast(`補齊失敗：${e.message}`, 'error');
  } finally {
    if (btn) { btn.disabled = false; }
  }
}

async function waitForStayJob(jobId, btn) {
  for (let i = 0; i < 240; i++) {
    const res = await fetch(`${API}/api/jobs/${jobId}`);
    if (!res.ok) return;
    const job = await res.json();
    if (btn) btn.textContent = `查詢中… ${job.done + job.failed + job.skipped}/${job.total}`;
    if (['done', 'failed', 'cancelled'].includes(job.status)) return job;
    await new Promise(r => setTimeout(r, 1000));
  }
}

// ---------- 行程抽屜的住宿段 ----------

async function loadDrawerStay(flight) {
  const host = document.getElementById('drawer-stay');
  if (!host) return;
  await loadStayConfig();
  if (!STAY.enabled) {
    host.innerHTML = '<div class="drawer-section-title">住宿</div>'
      + '<div class="stay-empty">住宿追蹤尚未啟用。</div>';
    return;
  }
  if (!flight.return_date) {
    host.innerHTML = '<div class="drawer-section-title">住宿</div>'
      + '<div class="stay-empty">單程追蹤沒有入住／退房日期，加了回程才算得出住宿。</div>';
    return;
  }
  await ensureStayReference();
  const city = stayCityOf(flight.destination);
  if (!city) {
    host.innerHTML = '<div class="drawer-section-title">住宿</div>'
      + `<div class="stay-empty">${escapeHtml(flight.destination)} 還沒有對應的城市資料。</div>`;
    return;
  }
  host.innerHTML = `<div class="drawer-section-title">住宿</div>
    <div class="stay-loading"><span class="spinner"></span>正在找 ${escapeHtml(_cityMeta[city]?.name || city)} 的住宿…</div>`;

  const nights = Math.max(1, Math.round(
    (new Date(flight.return_date) - new Date(flight.date)) / 86400000));
  try {
    const [tracksRes, searchRes] = await Promise.all([
      fetch(`${API}/api/stays/tracks${flight.id ? `?flight_id=${encodeURIComponent(flight.id)}` : ''}`)
        .then(r => r.ok ? r.json() : { tracks: [] }),
      fetch(`${API}/api/stays/search`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ city, checkin: flight.date, checkout: flight.return_date,
                               adults: STAY.adults, limit: 3 }),
      }).then(async r => r.ok ? r.json() : Promise.reject(new Error((await r.json()).detail?.error || `HTTP ${r.status}`))),
    ]);
    host.innerHTML = drawerStayHtml(flight, city, nights, searchRes, tracksRes.tracks || []);
  } catch (e) {
    host.innerHTML = '<div class="drawer-section-title">住宿</div>'
      + `<div class="stay-empty">住宿查詢失敗：${escapeHtml(e.message)}</div>`;
  }
}

function drawerStayHtml(flight, city, nights, search, tracks) {
  const band = search.band || {};
  const tracked = new Set(tracks.map(t => t.track.property_id));
  const bandLine = band.usable
    ? `<div class="stay-band">
         <span class="stay-band-label">這幾天 ${escapeHtml(search.city_name)}（${escapeHtml(search.profile)}）</span>
         <span class="stay-band-vals">P25 ${fmt(band.p25)} · 中位 <b>${fmt(band.p50)}</b> · P75 ${fmt(band.p75)}</span>
         <span class="stay-band-n">${band.sample_count} 間</span>
       </div>`
    : `<div class="stay-band stay-band-thin">樣本只有 ${band.sample_count || 0} 間，還畫不出可信的價格帶（需要 ${STAY.min_band_samples} 間以上）。</div>`;

  const cards = (search.results || []).map(entry => {
    const p = entry.property, q = entry.quote;
    const nightly = q.price_twd != null ? q.price_twd : q.price;
    const total = q.total_twd != null ? q.total_twd : nightly * nights;
    const isTracked = tracked.has(p.id);
    return `
      <div class="stay-card ${p.is_demo ? 'is-demo' : ''}">
        ${p.photo_url ? `<img class="stay-card-photo" src="${escapeHtml(p.photo_url)}" alt="" loading="lazy"
            data-stay-action="content" data-property-id="${escapeHtml(p.id)}" title="看介紹與評語">` : ''}
        <div class="stay-card-head">
          <div class="stay-card-name">${escapeHtml(p.name)}${p.is_demo ? '<span class="stay-demo-badge">示範</span>' : ''}</div>
          <div class="stay-card-price">${fmt(nightly)}<span class="stay-per">/晚</span></div>
        </div>
        <div class="stay-card-total">${nights} 晚共 ${fmt(total)}</div>
        <ul class="stay-reasons">
          ${entry.reasons.map(r => `<li>${escapeHtml(r)}</li>`).join('')}
        </ul>
        <div class="stay-card-actions">
          <button class="btn btn-ghost btn-sm" ${isTracked ? 'disabled' : ''}
            data-stay-action="track" data-property-id="${escapeHtml(p.id)}" data-city="${escapeHtml(city)}"
            data-checkin="${escapeHtml(flight.date)}" data-checkout="${escapeHtml(flight.return_date)}" data-flight-id="${escapeHtml(flight.id)}">
            ${isTracked ? '✓ 已追蹤' : '＋ 追蹤這間'}
          </button>
          <button class="btn btn-ghost btn-sm" data-stay-action="content" data-property-id="${escapeHtml(p.id)}">介紹＆評語</button>
        </div>
      </div>`;
  }).join('');

  const rejected = (search.rejected_reasons || [])
    .map(r => `${escapeHtml(r.reason)} ${r.count}`).join('、');
  const unverifiable = (search.unverifiable || []).length
    ? `<div class="stay-note">這些條件目前的來源查不到，沒有列入篩選：${search.unverifiable.map(escapeHtml).join('、')}。</div>`
    : '';

  const trackedRows = tracks.map(t => stayTrackRow(t)).join('');

  return `
    <div class="drawer-section-head">
      <div class="drawer-section-title">住宿</div>
      <div class="drawer-section-actions">
        <span class="stay-sub">${escapeHtml(search.city_name)} ｜ ${flight.date} – ${flight.return_date}（${nights}晚）· ${STAY.adults}人${STAY.rooms}房</span>
      </div>
    </div>
    ${bandLine}
    ${trackedRows ? `<div class="stay-tracked">${trackedRows}</div>` : ''}
    ${cards || '<div class="stay-empty">這幾天沒有符合條件的住宿。</div>'}
    ${rejected ? `<div class="stay-note">另有 ${search.rejected_count} 間被條件排除：${rejected}。</div>` : ''}
    ${unverifiable}
  `;
}

function stayTrackRow(entry) {
  const t = entry.track, a = entry.advice || {}, b = entry.booking;
  const prop = entry.property || {};
  const latest = entry.latest || {};
  const nightly = latest.price_twd;
  const actionClass = { REBOOK: 'rebook', FINAL_CALL: 'final', HOLD: 'hold',
                        BOOK_NOW: 'book', WAIT: 'wait' }[a.action] || 'wait';
  const confidence = { HIGH: '依據較完整', MEDIUM: '方向可參考', LOW: '樣本不足' }[a.confidence];
  const guardNotes = [];
  if (b) {
    const termsUnknown = [latest.tax_included, latest.refundable, latest.breakfast]
      .some(value => value == null);
    if (termsUnknown) guardNotes.push('稅費、退款或早餐條件尚未齊全，暫不把低價直接視為可改訂。');
    if (b.room_type && latest.room_type && b.room_type !== latest.room_type) {
      guardNotes.push('最新報價房型和原訂單不同，改訂前請核對床型與入住條件。');
    }
    if (!b.free_cancel_until) guardNotes.push('原訂單沒有取消期限紀錄，取消前請先向訂房平台確認。');
  }
  return `
    <div class="stay-track-row action-${actionClass}">
      <div class="stay-track-head">
        <span class="stay-action">${escapeHtml(a.action_label || '追蹤中')}</span>
        <span class="stay-track-name">${escapeHtml(prop.name || t.city_name)}</span>
        ${confidence ? `<span class="stay-track-confidence">${escapeHtml(confidence)}</span>` : ''}
        <button class="btn btn-ghost btn-sm" data-stay-action="detail" data-track-id="${escapeHtml(t.id)}">詳情</button>
        <button class="btn btn-ghost btn-sm" data-stay-action="untrack" data-track-id="${escapeHtml(t.id)}">移除</button>
      </div>
      <div class="stay-track-line">${escapeHtml(a.summary || '尚無報價')}</div>
      ${guardNotes.length ? `<div class="stay-track-guard"><b>改訂防呆</b>${guardNotes.map(note => `<span>${escapeHtml(note)}</span>`).join('')}</div>` : ''}
      ${b
        ? `<div class="stay-track-line stay-booked">已訂 ${fmt(b.booked_price)}/晚${b.free_cancel_until ? ` ｜ 免費取消到 ${b.free_cancel_until}` : ' ｜ 沒有免費取消期限'}
             <button class="btn btn-ghost btn-sm" data-stay-action="clear-booking" data-track-id="${escapeHtml(t.id)}">取消這筆紀錄</button></div>`
        : `<div class="stay-track-line">
             <button class="btn btn-ghost btn-sm" data-stay-action="book-form" data-track-id="${escapeHtml(t.id)}" data-suggested="${nightly || ''}">我訂了…</button>
             <span class="stay-hint">記下訂價與取消期限；只有房價與條款可比時，系統才會提出改訂觀察。</span>
           </div>`}
      <div class="stay-track-detail" hidden></div>
    </div>`;
}

async function trackStay(propertyId, city, checkin, checkout, flightId) {
  try {
    const res = await fetch(`${API}/api/stays/tracks`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ kind: 'property', city, checkin, checkout,
                             property_id: propertyId, flight_id: flightId,
                             adults: STAY.adults, rooms: STAY.rooms }),
    });
    if (!res.ok) throw new Error((await res.json()).detail || res.statusText);
    toast('已加入住宿追蹤，每天會更新價格。', 'success');
    if (typeof _drawerFlight === 'object' && _drawerFlight) loadDrawerStay(_drawerFlight);
  } catch (e) { toast(`加入失敗：${e.message}`, 'error'); }
}

async function untrackStay(trackId) {
  const ok = await confirmModal({
    title: '移除住宿追蹤',
    body: '會一併刪掉這間的價格歷史與訂房紀錄，沒辦法復原。',
    confirmText: '移除',
  });
  if (!ok) return;
  await fetch(`${API}/api/stays/tracks/${encodeURIComponent(trackId)}`, { method: 'DELETE' });
  toast('已移除。', 'success');
  if (typeof _drawerFlight === 'object' && _drawerFlight) loadDrawerStay(_drawerFlight);
  if (typeof loadToday === 'function') loadToday();
  if (typeof refreshStayTabTracks === 'function') refreshStayTabTracks();
}

/* 「我訂了」只問兩件事：訂價與免費取消期限。
 * 這個表單是在跟「訂完就把分頁關掉」搶那三十秒 —— 多一個欄位就多一個不會被填的理由，
 * 而沒有這筆資料，整個「可改訂」就是死的。 */
async function openBookingForm(trackId, suggested) {
  const price = await promptModal({
    title: '你訂了多少？',
    body: '每晚的價格（不是總價）。',
    placeholder: suggested ? String(Math.round(suggested)) : '3200',
    confirmText: '下一步',
  });
  if (!price) return;
  const deadline = await promptModal({
    title: '免費取消到哪天？',
    body: '沒有免費取消就留白。有的話一定要填 —— 這是「可改訂」提醒唯一的依據。',
    placeholder: 'YYYY-MM-DD',
    confirmText: '存起來',
  });
  try {
    const res = await fetch(`${API}/api/stays/tracks/${encodeURIComponent(trackId)}/booking`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ booked_price: Number(price),
                             free_cancel_until: (deadline || '').trim() || null }),
    });
    if (!res.ok) throw new Error((await res.json()).detail || res.statusText);
    const data = await res.json();
    toast(data.advice?.summary || '已記錄。', 'success');
    if (typeof _drawerFlight === 'object' && _drawerFlight) loadDrawerStay(_drawerFlight);
    if (typeof loadToday === 'function') loadToday();
    if (typeof refreshStayTabTracks === 'function') refreshStayTabTracks();
  } catch (e) { toast(`記錄失敗：${e.message}`, 'error'); }
}

async function clearStayBooking(trackId) {
  await fetch(`${API}/api/stays/tracks/${encodeURIComponent(trackId)}/booking`, { method: 'DELETE' });
  toast('已清掉訂房紀錄。', 'success');
  if (typeof _drawerFlight === 'object' && _drawerFlight) loadDrawerStay(_drawerFlight);
  if (typeof refreshStayTabTracks === 'function') refreshStayTabTracks();
}

// ---------- 今日機會的住宿卡 ----------

/* 排在機票訊號之前，因為這兩種訊號會過期：免費取消期限過了就不能反悔，
 * 而「跌了 8%」明天再說也沒差。 */
function renderStayTodayCards(data) {
  const host = document.getElementById('today-stays');
  if (!host) return;
  const stays = data?.stays;
  if (!stays || !stays.cards?.length) { host.innerHTML = ''; return; }
  host.innerHTML = `
    <div class="today-stay-head">
      <span class="today-stay-title">住宿</span>
      <span class="today-stay-sub">有截止日的排最前面 —— 免費取消期限過了就不能反悔。</span>
    </div>
    <div class="today-grid">
      ${stays.cards.map(stayTodayCard).join('')}
    </div>`;
}

function stayTodayCard(card) {
  const a = card.advice || {}, p = card.property || {}, t = card.track || {};
  const tone = { FINAL_CALL: 'final', REBOOK: 'rebook', HOLD: 'hold', BOOK_NOW: 'book' }[card.signal] || 'hold';
  const deadline = a.days_to_deadline != null
    ? `<span class="stay-deadline ${a.days_to_deadline <= STAY.final_call_days ? 'urgent' : ''}">⏳ 免費取消剩 ${a.days_to_deadline} 天</span>`
    : '';
  const safeDeepLink = safeStayUrl(p.deep_link);
  return `
    <div class="today-card stay-today-card tone-${tone} ${card.is_demo ? 'is-demo' : ''}">
      <div class="stay-today-signal">${escapeHtml(card.signal_label)}${card.is_demo ? '<span class="stay-demo-badge">示範</span>' : ''}</div>
      <div class="stay-today-name">${escapeHtml(p.name || t.city_name || '')}</div>
      <div class="stay-today-meta">${escapeHtml(t.city_name || '')}${t.area_name ? ' · ' + escapeHtml(t.area_name) : ''}
        ｜ ${t.checkin} – ${t.checkout}（${t.nights}晚）</div>
      <div class="stay-today-summary">${escapeHtml(a.summary || '')}</div>
      <div class="stay-today-foot">
        ${card.savings_twd ? `<span class="stay-savings">省 ${fmt(card.savings_twd)}</span>` : ''}
        ${deadline}
        ${safeDeepLink ? `<a href="${escapeHtml(safeDeepLink)}" target="_blank" rel="noopener">看房價 ↗</a>` : ''}
      </div>
    </div>`;
}

// ---------- 搜尋分頁的一行提示 ----------

/* 一行，不是一個區塊。它的作用只是讓你知道要不要往下追。 */
async function renderSearchStayHint(dest, depart, ret) {
  const host = document.getElementById('search-stay-hint');
  if (!host) return;
  host.innerHTML = '';
  await loadStayConfig();
  if (!STAY.enabled || !STAY.ready || !ret) return;
  await ensureStayReference();
  const city = stayCityOf(dest);
  if (!city) return;
  const nights = Math.max(1, Math.round((new Date(ret) - new Date(depart)) / 86400000));
  try {
    const res = await fetch(`${API}/api/stays/search`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ city, checkin: depart, checkout: ret,
                             adults: STAY.adults, limit: 3, persist: false }),
    });
    if (!res.ok) return;
    const data = await res.json();
    const band = data.band || {};
    if (!band.usable) return;
    // 候選卡：搜尋頁也能直接點「＋追蹤這間」注入價格追蹤，不必先追一張機票。
    const cards = (data.results || []).map(entry => {
      const p = entry.property, q = entry.quote;
      const nightly = q.price_twd != null ? q.price_twd : q.price;
      return `
        <div class="stay-card ${p.is_demo ? 'is-demo' : ''}">
          ${p.photo_url ? `<button class="stay-preview-photo" data-stay-action="content" data-property-id="${escapeHtml(p.id)}"
              aria-label="查看 ${escapeHtml(p.name)} 的介紹與評語">
              <img src="${escapeHtml(p.photo_url)}" alt="${escapeHtml(p.name)}" loading="lazy">
            </button>` : ''}
          <div class="stay-card-head">
            <div class="stay-card-name">${escapeHtml(p.name)}${p.is_demo ? '<span class="stay-demo-badge">示範</span>' : ''}</div>
            <div class="stay-card-price">${fmt(nightly)}<span class="stay-per">/晚</span></div>
          </div>
          <ul class="stay-reasons">
            ${(entry.reasons || []).slice(0, 2).map(r => `<li>${escapeHtml(r)}</li>`).join('')}
          </ul>
          <div class="stay-card-actions">
            <button class="btn btn-ghost btn-sm"
              data-stay-action="track-search" data-property-id="${escapeHtml(p.id)}" data-city="${escapeHtml(city)}" data-checkin="${escapeHtml(depart)}" data-checkout="${escapeHtml(ret)}">＋ 追蹤這間</button>
            <button class="btn btn-ghost btn-sm" data-stay-action="content" data-property-id="${escapeHtml(p.id)}">介紹＆評語</button>
          </div>
        </div>`;
    }).join('');
    host.innerHTML = `<div class="search-stay-hint">
      這幾天 ${escapeHtml(data.city_name)} 的住宿約 ${fmt(band.p25)}–${fmt(band.p75)}/晚
      （${escapeHtml(data.profile)}，${band.sample_count} 間）
      ${data.band.is_demo ? '<span class="stay-demo-badge">示範</span>' : ''}
      ｜ ${nights} 晚約 ${fmt((band.p50_twd || band.p50) * nights * STAY.rooms)}
    </div>
    ${cards ? `<div class="search-stay-cards">${cards}</div>` : ''}`;
  } catch (e) { /* 提示失敗不影響搜尋結果 */ }
}

async function trackStayFromSearch(btn, propertyId, city, checkin, checkout) {
  btn.disabled = true;
  await trackStay(propertyId, city, checkin, checkout, null);
  btn.textContent = '✓ 已追蹤';
}

// ---------- 搜尋結果：選航班後搭配住宿 ----------

function searchFlightTrackId(params) {
  let id = `${params.origin}-${params.dest}-${params.date}`;
  if (params.ret) id += `-RT-${params.ret}`;
  return id;
}

function searchFlightLegsHtml(flight) {
  return (flight.legs || []).map(leg => `
    <div class="selected-trip-leg">
      <span class="time">${escapeHtml(leg.departure_time || '')}</span>
      <span>${escapeHtml(leg.departure_airport || '')}</span>
      <span class="arrow">→</span>
      <span class="time">${escapeHtml(leg.arrival_time || '')}</span>
      <span>${escapeHtml(leg.arrival_airport || '')}</span>
      <span class="selected-trip-airline">${escapeHtml([leg.airline, leg.flight_number].filter(Boolean).join(' '))}</span>
    </div>`).join('');
}

function prefillSelectedFlightTrack(origin, dest, date, ret, cabin, stops) {
  closeDrawer();
  prefillTrack(origin, dest, date, ret, cabin, stops);
}

async function openSearchFlightStay(selectionKey) {
  const selection = _searchFlightSelections.get(selectionKey);
  if (!selection) {
    toast('這筆搜尋結果已更新，請重新選擇航班。', 'info');
    return;
  }
  const { flight, params } = selection;
  if (!params.ret) {
    toast('請先填回程日期，才能搭配住宿。', 'info');
    return;
  }

  // 航線追蹤的主鍵本來就是這個穩定格式。即使使用者先追住宿、稍後才追機票，
  // flight_id 也會自然對上同一趟，不必另做一份「暫存行程」。
  const trip = {
    id: searchFlightTrackId(params),
    origin: params.origin,
    destination: params.dest,
    date: params.date,
    return_date: params.ret,
    cabin: params.cabin,
  };
  _drawerFlight = trip;
  document.getElementById('drawer-backdrop').classList.add('open');
  document.getElementById('detail-drawer').classList.add('open');

  const nights = Math.max(1, Math.round(
    (new Date(params.ret) - new Date(params.date)) / 86400000));
  document.getElementById('drawer-content').innerHTML = `
    <button class="drawer-close" onclick="closeDrawer()">✕</button>
    <div class="drawer-eyebrow">FLIGHT + STAY</div>
    <div class="drawer-title">${airportName(params.origin)} → ${airportName(params.dest)}</div>
    <div class="drawer-meta">去程 ${fmtDate(params.date)}　回程 ${fmtDate(params.ret)}　${nights} 晚</div>

    <div class="selected-trip-card">
      <div class="selected-trip-head">
        <div>
          <div class="selected-trip-kicker">你選的航班</div>
          <div class="selected-trip-route">${escapeHtml(selection.label)}</div>
        </div>
        <div class="selected-trip-price">${fmt(flight.price)}<span>TWD${flight.price_is_total ? ' 來回總價' : ''}</span></div>
      </div>
      <div class="selected-trip-legs">${searchFlightLegsHtml(flight)}</div>
      <div class="selected-trip-actions">
        ${safeStayUrl(flight.booking_url) ? `<a href="${escapeHtml(safeStayUrl(flight.booking_url))}" target="_blank" rel="noopener" class="btn btn-ghost btn-sm">訂這班 ↗</a>` : ''}
        <button class="btn btn-track btn-sm" data-stay-action="prefill-flight" data-origin="${escapeHtml(params.origin)}" data-dest="${escapeHtml(params.dest)}" data-date="${escapeHtml(params.date)}" data-ret="${escapeHtml(params.ret)}" data-cabin="${escapeHtml(params.cabin)}" data-stops="${escapeHtml(params.stops || 'ANY')}">＋ 追蹤機票</button>
      </div>
    </div>

    <div class="trip-bridge">
      <span>接著選住宿</span>
      <span>${escapeHtml(params.dest)}・${nights} 晚・${STAY.adults} 人</span>
    </div>
    <div id="drawer-stay" class="drawer-stay"></div>`;

  await loadDrawerStay(trip);
}

// ---------- 住宿搜尋分頁 ----------

/* 獨立分頁：不必先搜機票、不必有機場。城市＋日期進來，價格帶＋候選卡出去，
 * 點「＋追蹤這間」注入追蹤 —— 追蹤清單就在同一頁下方，看得到自己追了什麼。 */

let _stayTabInited = false;
let _stayTabTracked = new Set();
let _stayTabLastResult = null;
let _stayTabSort = 'recommended';
const _stayContentCache = new Map();
const _stayContentInflight = new Map();
let _stayGalleryObserver = null;

function updateStayFilterSummary() {
  const checkin = document.getElementById('st-checkin')?.value;
  const checkout = document.getElementById('st-checkout')?.value;
  const adults = Number(document.getElementById('st-adults')?.value || 2);
  const staySummary = document.getElementById('stay-filter-stay-summary');
  if (staySummary) {
    if (checkin && checkout && checkout > checkin) {
      const nights = Math.round((new Date(`${checkout}T12:00:00`) - new Date(`${checkin}T12:00:00`)) / 86400000);
      staySummary.textContent = `${checkin.slice(5).replace('-', '/')} 入住，${nights} 晚，${adults} 人`;
    } else {
      staySummary.textContent = '選擇入住與退房日期';
    }
  }

  const budget = Number(document.getElementById('st-budget')?.value || 0);
  const rating = Number(document.getElementById('st-min-rating')?.value || 0);
  const stars = Number(document.getElementById('st-min-stars')?.value || 0);
  const freeCancel = document.getElementById('st-free-cancel')?.checked;
  const breakfast = document.getElementById('st-breakfast')?.checked;
  const active = [
    budget > 0 ? `每晚 NT$${budget.toLocaleString()} 以下` : null,
    stars > 0 ? `${stars} 星以上` : null,
    rating > 0 ? `${rating} 分以上` : null,
    freeCancel ? '可免費取消' : null,
    breakfast ? '含早餐' : null,
  ].filter(Boolean);
  const activeSummary = document.getElementById('stay-filter-active-summary');
  const hotel = stayHotelQuery();
  if (activeSummary) {
    activeSummary.textContent = hotel
      ? `指名搜尋「${hotel}」・偏好只排序不排除`
      : (active.length ? active.join('、') : '目前不設偏好限制');
  }
}

function resetStayFilters() {
  const values = {
    'st-budget': '4500',
    'st-min-rating': '8',
    'st-min-stars': '3',
  };
  Object.entries(values).forEach(([id, value]) => {
    const field = document.getElementById(id);
    if (field) field.value = value;
  });
  const freeCancel = document.getElementById('st-free-cancel');
  const breakfast = document.getElementById('st-breakfast');
  if (freeCancel) freeCancel.checked = true;
  if (breakfast) breakfast.checked = false;
  updateStayFilterSummary();
}

// ---------- 目的地城市 combobox ----------
// 取代原生 <input list> + <datalist>：iOS Safari 幾乎不畫 datalist 建議清單、
// 無法依地區分組、標不出比對到的字串，觸控熱區也吃系統預設沒得調。
// 這裡是純前端過濾（152 個城市全部常駐記憶體），不需要 debounce。

const CITY_RECENT_KEY = 'flightclaw_stay_recent_cities';
let _cityIndex = [];             // 展平＋排序過的城市陣列，建一次重複用
let _cityListOpen = false;
let _cityActiveIndex = -1;
let _cityVisibleOptions = [];    // 目前畫出來、可用方向鍵走訪的城市，依畫面順序

function cityRecentCodes() {
  try { return JSON.parse(localStorage.getItem(CITY_RECENT_KEY) || '[]'); }
  catch (e) { return []; }
}

function cityRecentPush(code) {
  try {
    const list = cityRecentCodes().filter(c => c !== code);
    list.unshift(code);
    localStorage.setItem(CITY_RECENT_KEY, JSON.stringify(list.slice(0, 5)));
  } catch (e) { /* 私密模式或存滿了就算了，不擋選城市 */ }
}

function buildCityIndex() {
  _cityIndex = Object.values(_cityMeta).sort((a, b) =>
    (a.region || '').localeCompare(b.region || '', 'zh-Hant') ||
    (a.name || '').localeCompare(b.name || '', 'zh-Hant'));
}

function cityMatches(city, q) {
  if (!q) return true;
  const needle = q.toLowerCase();
  return (city.name || '').toLowerCase().includes(needle)
    || (city.name_en || '').toLowerCase().includes(needle)
    || (city.code || '').toLowerCase().includes(needle)
    || (city.region || '').toLowerCase().includes(needle);
}

function cityHighlight(text, q) {
  if (!q || !text) return escapeHtml(text || '');
  const idx = text.toLowerCase().indexOf(q.toLowerCase());
  if (idx === -1) return escapeHtml(text);
  return escapeHtml(text.slice(0, idx))
    + '<span class="cc-hl">' + escapeHtml(text.slice(idx, idx + q.length)) + '</span>'
    + escapeHtml(text.slice(idx + q.length));
}

function renderCityOption(city, q, index) {
  return `<li class="city-combobox-option" role="option" id="cc-opt-${index}"
    data-code="${escapeHtml(city.code)}" aria-selected="false">
    <span class="cc-name">
      <span>${cityHighlight(city.name, q)}</span>
      ${city.name_en ? `<span class="cc-en">${cityHighlight(city.name_en, q)}</span>` : ''}
    </span>
    <span class="cc-code">${escapeHtml(city.code)}</span>
  </li>`;
}

function renderCityList(query) {
  const list = document.getElementById('stay-city-listbox');
  const box = document.getElementById('city-combobox');
  const input = document.getElementById('st-city');
  if (!list || !box || !input) return;
  const q = (query || '').trim();

  const sections = [];   // { label: string|null, cities: [] }
  if (!q) {
    const recent = cityRecentCodes().map(code => _cityMeta[code]).filter(Boolean);
    if (recent.length) sections.push({ label: '最近查詢', cities: recent });
  }
  const recentCodes = new Set((sections[0]?.cities || []).map(c => c.code));
  const matches = _cityIndex.filter(c => cityMatches(c, q) && !recentCodes.has(c.code));

  if (q) {
    if (matches.length) sections.push({ label: null, cities: matches });
  } else {
    let group = null;
    matches.forEach(c => {
      const label = c.region || '其他';
      if (!group || group.label !== label) { group = { label, cities: [] }; sections.push(group); }
      group.cities.push(c);
    });
  }

  _cityVisibleOptions = [];
  if (!sections.length) {
    list.innerHTML = `<li class="city-combobox-empty"><b>找不到「${escapeHtml(q)}」</b>仍可直接送出這個名稱查詢，或試試城市代碼／英文名</li>`;
  } else {
    list.innerHTML = sections.map(sec => {
      const head = sec.label ? `<li class="city-combobox-group" role="presentation">${escapeHtml(sec.label)}</li>` : '';
      const rows = sec.cities.map(c => renderCityOption(c, q, _cityVisibleOptions.push(c) - 1)).join('');
      return head + rows;
    }).join('');
  }

  list.hidden = false;
  box.classList.add('is-open');
  input.setAttribute('aria-expanded', 'true');
  _cityListOpen = true;
  _cityActiveIndex = -1;
  updateCityActiveDescendant();
}

function closeCityList() {
  const list = document.getElementById('stay-city-listbox');
  const box = document.getElementById('city-combobox');
  const input = document.getElementById('st-city');
  if (list) list.hidden = true;
  if (box) box.classList.remove('is-open');
  if (input) {
    input.setAttribute('aria-expanded', 'false');
    input.removeAttribute('aria-activedescendant');
  }
  _cityListOpen = false;
  _cityActiveIndex = -1;
}

function updateCityActiveDescendant() {
  const input = document.getElementById('st-city');
  const list = document.getElementById('stay-city-listbox');
  if (!list || !input) return;
  list.querySelectorAll('.city-combobox-option').forEach((el, i) => {
    const active = i === _cityActiveIndex;
    el.classList.toggle('is-active', active);
    el.setAttribute('aria-selected', String(active));
  });
  if (_cityActiveIndex >= 0) {
    input.setAttribute('aria-activedescendant', `cc-opt-${_cityActiveIndex}`);
    list.querySelector(`#cc-opt-${_cityActiveIndex}`)?.scrollIntoView({ block: 'nearest' });
  } else {
    input.removeAttribute('aria-activedescendant');
  }
}

function moveCityActive(delta) {
  if (!_cityListOpen) { renderCityList(document.getElementById('st-city')?.value); return; }
  if (!_cityVisibleOptions.length) return;
  const n = _cityVisibleOptions.length;
  _cityActiveIndex = ((_cityActiveIndex + delta) % n + n) % n;
  updateCityActiveDescendant();
}

function selectCity(city) {
  const input = document.getElementById('st-city');
  if (!input || !city) return;
  input.value = city.name;
  cityRecentPush(city.code);
  closeCityList();
  updateCityClearButton();
  input.focus();
}

function updateCityClearButton() {
  const input = document.getElementById('st-city');
  const clearBtn = document.getElementById('st-city-clear');
  if (clearBtn) clearBtn.hidden = !(input && input.value);
}

let _cityComboboxInited = false;
function initCityCombobox() {
  if (_cityComboboxInited) return;
  const input = document.getElementById('st-city');
  const list = document.getElementById('stay-city-listbox');
  const box = document.getElementById('city-combobox');
  const clearBtn = document.getElementById('st-city-clear');
  if (!input || !list || !box) return;
  _cityComboboxInited = true;

  input.addEventListener('input', () => {
    updateCityClearButton();
    renderCityList(input.value);
  });
  input.addEventListener('focus', () => renderCityList(input.value));
  input.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown') { e.preventDefault(); moveCityActive(1); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); moveCityActive(-1); }
    else if (e.key === 'Enter') {
      if (_cityListOpen && _cityActiveIndex >= 0) {
        e.preventDefault();
        selectCity(_cityVisibleOptions[_cityActiveIndex]);
      }
    } else if (e.key === 'Escape') {
      if (_cityListOpen) { e.preventDefault(); closeCityList(); }
    }
  });
  // mousedown（不是 click）：先選城市再讓 input blur，不然 blur 會搶在 click 前把清單關掉。
  list.addEventListener('mousedown', (e) => {
    const li = e.target.closest('.city-combobox-option');
    if (!li) return;
    e.preventDefault();
    selectCity(_cityMeta[li.dataset.code]);
  });
  clearBtn?.addEventListener('click', () => {
    input.value = '';
    updateCityClearButton();
    input.focus();
    renderCityList('');
  });
  document.addEventListener('click', (e) => {
    if (_cityListOpen && !box.contains(e.target)) closeCityList();
  });
  updateCityClearButton();
}

async function loadStayTab() {
  await loadStayConfig();
  const notice = document.getElementById('stay-tab-notice');
  const providerEl = document.getElementById('stay-tab-provider');
  if (!STAY.enabled || !STAY.ready) {
    if (notice) notice.innerHTML =
      '<div class="stay-note">住宿功能未啟用：需要 FLIGHTCLAW_STAY_ENABLED=1 與至少一個已設定的來源。</div>';
    if (providerEl) providerEl.textContent = '未啟用';
    return;
  }
  await ensureStayReference();
  if (providerEl) {
    const ready = (STAY.providers || []).filter(p => p.configured).map(p => p.name);
    providerEl.textContent = ready.join(', ') || '—';
  }
  if (!_stayTabInited) {
    _stayTabInited = true;
    const adults = document.getElementById('st-adults');
    if (adults && STAY.adults) adults.value = String(STAY.adults);
    // 城市選單：值是中文名（API 與 stayCityOf 都認得），自訂 combobox 見下方。
    buildCityIndex();
    initCityCombobox();
    initStayHotelField();
    ['st-checkin', 'st-checkout', 'st-adults', 'st-budget', 'st-min-rating',
     'st-min-stars', 'st-free-cancel', 'st-breakfast', 'st-hotel'].forEach(id => {
      const field = document.getElementById(id);
      if (field) {
        field.addEventListener('input', updateStayFilterSummary);
        field.addEventListener('change', updateStayFilterSummary);
      }
    });
    updateStayFilterSummary();
  }
  refreshStayTabTracks();
}

async function refreshStayTabTracks() {
  const host = document.getElementById('stay-tab-tracks');
  if (!host) return;
  try {
    const res = await fetch(`${API}/api/stays/tracks`);
    if (!res.ok) return;
    const data = await res.json();
    const rows = data.tracks || [];
    _stayTabTracked = new Set(rows.map(t => t.track.property_id).filter(Boolean));
    const count = document.getElementById('stay-tab-track-count');
    if (count) count.textContent = String(rows.length);
    host.innerHTML = rows.length
      ? `<div class="stay-tracked">${rows.map(t => stayTrackRow(t)).join('')}</div>`
      : '<div class="stay-empty">還沒有任何住宿追蹤。搜尋之後在候選卡按「＋追蹤這間」。</div>';
  } catch (e) { /* 列表失敗不擋搜尋 */ }
}

/* 指定旅館欄位：只是一個輸入框加一個清除鈕，但它決定 doStaySearch 走哪條路，
   所以清空時要立刻把摘要改回「城市搜尋」——否則使用者會以為還在指名模式。 */
function initStayHotelField() {
  const input = document.getElementById('st-hotel');
  const clear = document.getElementById('st-hotel-clear');
  if (!input || !clear) return;
  const sync = () => { clear.hidden = !input.value.trim(); };
  input.addEventListener('input', sync);
  clear.addEventListener('click', () => {
    input.value = '';
    sync();
    updateStayFilterSummary();
    input.focus();
  });
  sync();
}

function stayHotelQuery() {
  return (document.getElementById('st-hotel')?.value || '').trim();
}

async function doStaySearch() {
  const cityInput = (document.getElementById('st-city').value || '').trim();
  const hotel = stayHotelQuery();
  const checkin = document.getElementById('st-checkin').value;
  const checkout = document.getElementById('st-checkout').value;
  const adults = Number(document.getElementById('st-adults').value || STAY.adults || 2);
  const budget = Number(document.getElementById('st-budget').value || 0);
  const minRating = Number(document.getElementById('st-min-rating').value || 0);
  const minStars = Number(document.getElementById('st-min-stars').value || 0);
  const freeCancel = document.getElementById('st-free-cancel').checked;
  const breakfast = document.getElementById('st-breakfast').checked;
  const notice = document.getElementById('stay-tab-notice');
  const host = document.getElementById('stay-tab-results');

  if (!cityInput || !checkin || !checkout) {
    if (notice) notice.innerHTML = hotel
      ? '<div class="stay-note">指定旅館也需要城市與日期：城市決定這間存在哪個市場、也才能加入追蹤。</div>'
      : '<div class="stay-note">請填寫城市、入住與退房日期。</div>';
    return;
  }
  if (checkout <= checkin) {
    if (notice) notice.innerHTML = '<div class="stay-note">退房日期要在入住日期之後。</div>';
    return;
  }
  if (notice) notice.innerHTML = '';
  if (host) {
    host.setAttribute('aria-busy', 'true');
    host.innerHTML = staySearchSkeleton(hotel);
  }
  setLoading('btn-stay-search', true);

  try {
    await ensureStayReference();
    // stayCityOf 認得代碼／機場／名字；都認不得就原字串丟給 API 解析。
    const city = stayCityOf(cityInput.toUpperCase()) || cityInput;
    // 指名搜尋走另一個端點：那邊的偏好只排序不排除，所以這裡也不送篩選條件 ——
    // 送了會讓人以為「查不到」是被自己的預算擋掉的。
    const body = hotel
      ? { query: hotel, city, checkin, checkout, adults, limit: 9 }
      : {
          city, checkin, checkout, adults, limit: 9,
          budget_nightly: budget,
          min_rating: minRating,
          min_stars: minStars,
          free_cancel: freeCancel,
          breakfast,
        };
    const res = await fetch(`${API}/api/stays/search${hotel ? '/by-name' : ''}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail?.error || data.detail || res.statusText);
    _stayTabLastResult = { data, checkin, checkout };
    renderStayTabResults(data, checkin, checkout);
    if (notice) notice.innerHTML = stayNameSearchNotice(data);
  } catch (e) {
    if (host) host.innerHTML = '';
    if (notice) notice.innerHTML = `<div class="stay-note">查價失敗：${escapeHtml(e.message)}</div>`;
  } finally {
    if (host) host.setAttribute('aria-busy', 'false');
    setLoading('btn-stay-search', false);
  }
}

/* 指名搜尋的結果說明。分成三種話，因為它們要使用者做的事不一樣：
   找到了 → 看報價；找到但不只一間 → 自己認一下；一間都沒對上 → 換個寫法或確認城市。 */
function stayNameSearchNotice(data) {
  if (!data || data.mode !== 'name') return '';
  const query = escapeHtml(data.query || '');
  if (data.via_known_property) {
    return Number(data.fetched || 0) === 0
      ? `<div class="stay-note">「${query}」是你之前查過的那間，這次直接問了它的房價頁：這幾天沒有回傳可訂的房型。` +
        '這不一定代表客滿（也可能是人數不符），換日期或人數再試一次。</div>'
      : `<div class="stay-note">直接查了你之前查過的「${query}」的房價頁 —— 房型、人數、餐食與退款條款以那一頁為準，比搜尋卡完整。</div>`;
  }
  if (!data.matched) {
    // 來源的第一張卡是它對這個名字的答案。中英文譯名不同時（「Hotel Granvia
    // Kyoto」→「京都格蘭比亞大酒店」）逐字比對永遠是 0，所以問使用者、不假裝命中。
    const pick = data.provider_pick
      ? `訂房來源把「${escapeHtml(data.provider_pick)}」排在第一個 —— 中英文譯名不同時常是同一間，請自己確認再追蹤。`
      : '';
    return `<div class="stay-note">沒有名稱直接對得上「${query}」的住宿。${pick}` +
      '也可能是這幾天它沒有開放訂房（查不到的飯店不會出現在結果裡）；換個寫法、換日期或確認城市，都值得再試一次。</div>';
  }
  const band = data.band_used ? '' : '（這組日期還沒有可信的市場價格帶，想比貴不貴可以再跑一次城市搜尋）';
  return `<div class="stay-note">以旅館名稱搜尋「${query}」：找到 ${data.matched} 間名稱相符。` +
    `偏好條件在指名搜尋只影響排序理由，不會把你指定的那間排除掉。${escapeHtml(band)}</div>`;
}

function staySearchSkeleton(hotel) {
  if (hotel) {
    return `<div class="stay-loading-shell" role="status">
      <div class="stay-loading-copy">
        <span class="spinner" aria-hidden="true"></span>
        <div><b>正在查「${escapeHtml(hotel)}」</b><span>向訂房來源要這間的房價與取消條款，約 30–60 秒。</span></div>
      </div>
      <div class="stay-skeleton-grid" aria-hidden="true">
        ${[1, 2].map(() => `<div class="stay-skeleton-card"><i></i><i></i><i></i><i></i></div>`).join('')}
      </div>
    </div>`;
  }
  return `<div class="stay-loading-shell" role="status">
    <div class="stay-loading-copy">
      <span class="spinner" aria-hidden="true"></span>
      <div><b>正在建立住宿市場觀察</b><span>取得飯店、整理房型與條款、計算同日期價格帶，約 30–60 秒。</span></div>
    </div>
    <div class="stay-skeleton-grid" aria-hidden="true">
      ${[1, 2, 3].map(() => `<div class="stay-skeleton-card">
        <i></i><i></i><i></i><i></i>
      </div>`).join('')}
    </div>
  </div>`;
}

function stayNightly(quote) {
  return Number(quote?.price_twd != null ? quote.price_twd : quote?.price) || 0;
}

function stayTotal(quote, nights) {
  const known = quote?.total_twd != null ? quote.total_twd : quote?.total;
  return Number(known) || stayNightly(quote) * nights;
}

function stayMarketPosition(nightly, band) {
  if (!band.usable || !band.p50) return { label: '樣本不足', tone: 'neutral', pct: null };
  const delta = Math.round((nightly - band.p50) / band.p50 * 100);
  if (nightly <= band.p25) return { label: `低於市場中位 ${Math.abs(delta)}%`, tone: 'deal', pct: delta };
  if (nightly <= band.p50) return { label: `略低於市場中位 ${Math.abs(delta)}%`, tone: 'good', pct: delta };
  if (nightly <= band.p75) return { label: `高於市場中位 ${Math.abs(delta)}%`, tone: 'neutral', pct: delta };
  return { label: `高於常見價格 ${Math.abs(delta)}%`, tone: 'premium', pct: delta };
}

function stayPriceMarker(nightly, band) {
  if (!band.usable || band.p75 <= band.p25) return '';
  const pos = Math.max(0, Math.min(100, (nightly - band.p25) / (band.p75 - band.p25) * 100));
  return `<div class="stay-card-benchmark" aria-label="此報價在市場四分位價格帶的位置">
    <div class="stay-card-benchmark-track"><span style="left:${pos.toFixed(1)}%"></span></div>
    <div><span>P25 ${fmt(band.p25)}</span><span>P75 ${fmt(band.p75)}</span></div>
  </div>`;
}

function stayTermChip(value, yes, no, unknown) {
  const tone = value === true ? 'verified' : value === false ? 'negative' : 'unknown';
  return `<span class="stay-term ${tone}">${escapeHtml(value === true ? yes : value === false ? no : unknown)}</span>`;
}

function stayObservationHtml(data, entries) {
  const band = data.band || {};
  if (!entries.length) return '';
  const priced = entries.map(e => ({ entry: e, price: stayNightly(e.quote) })).filter(x => x.price > 0);
  const cheapest = priced.slice().sort((a, b) => a.price - b.price)[0];
  const verifiedCancel = entries.filter(e => e.quote?.free_cancel_until || e.quote?.refundable != null).length;
  const verifiedTax = entries.filter(e => e.quote?.tax_included != null).length;
  const observations = [];

  if (cheapest && band.usable && band.p50) {
    const diff = Math.max(0, Math.round((band.p50 - cheapest.price) / band.p50 * 100));
    observations.push({ tone: 'opportunity', kicker: '價格機會',
      title: `${cheapest.entry.property.name} 比市場中位低 ${diff}%`,
      body: `每晚 ${fmt(cheapest.price)}；先確認房型與取消條款，再決定是否鎖價。` });
  }
  if (band.usable) {
    const spread = Math.round(band.p75 - band.p25);
    const spreadPct = band.p50 ? Math.round(spread / band.p50 * 100) : 0;
    observations.push({ tone: 'market', kicker: '市場分布',
      title: `常見價格相差 ${fmt(spread)}／晚`,
      body: `中間 50% 樣本落在 ${fmt(band.p25)}–${fmt(band.p75)}，離散度約 ${spreadPct}%。` });
  }
  observations.push({ tone: verifiedCancel ? 'market' : 'caution', kicker: '條款可信度',
    title: `${verifiedCancel}/${entries.length} 間有取消資訊`,
    body: `${verifiedTax}/${entries.length} 間能確認稅費；未知欄位不會被當成符合條件。` });

  return `<section class="stay-observations" aria-labelledby="stay-observation-title">
    <div class="stay-section-heading">
      <div><span class="stay-section-kicker">AGENT OBSERVATIONS</span><h2 id="stay-observation-title">這批結果值得注意的事</h2></div>
      <span class="stay-evidence">只根據本次 ${band.sample_count || data.fetched || 0} 間樣本</span>
    </div>
    <div class="stay-observation-grid">${observations.map(o => `
      <article class="stay-observation ${o.tone}">
        <span>${escapeHtml(o.kicker)}</span><b>${escapeHtml(o.title)}</b><p>${escapeHtml(o.body)}</p>
      </article>`).join('')}</div>
  </section>`;
}

function stayBandDashboard(data, nights) {
  const band = data.band || {};
  if (!band.usable) return `<div class="stay-band stay-band-thin">樣本只有 ${band.sample_count || 0} 間，還無法建立可信的市場價格帶（至少需要 ${STAY.min_band_samples} 間）。</div>`;
  const confidence = band.sample_count >= STAY.min_band_samples * 3 ? '高' : '可用';
  const bucket = band.day_bucket || data.day_bucket;
  const bucketLabel = bucket === 'weekend_event' ? '週末／活動基準' : (bucket === 'weekday' ? '平日基準' : '');
  const updated = band.fetched_at
    ? String(band.fetched_at).slice(0, 16).replace('T', ' ')
    : '本次搜尋';
  return `<section class="stay-market-card" aria-label="住宿市場價格帶">
    <div class="stay-market-head">
      <div><span class="stay-section-kicker">MARKET BENCHMARK</span><h2>${escapeHtml(data.city_name)}・${nights} 晚價格帶${bucketLabel ? ` <span class="stay-bucket-badge">${escapeHtml(bucketLabel)}</span>` : ''}</h2></div>
      <span class="stay-confidence">${band.sample_count} 間樣本・信心 ${confidence}・更新 ${escapeHtml(updated)}</span>
    </div>
    <div class="stay-market-kpis">
      <div><span>價格友善</span><b>${fmt(band.p25)}</b><small>每晚 P25</small></div>
      <div class="median"><span>市場中位</span><b>${fmt(band.p50)}</b><small>${nights} 晚約 ${fmt((band.p50_twd || band.p50) * nights)}</small></div>
      <div><span>偏高門檻</span><b>${fmt(band.p75)}</b><small>每晚 P75</small></div>
    </div>
    <div class="stay-market-track" aria-hidden="true"><i></i><i></i><i></i></div>
    <div class="stay-market-caption"><span>較省</span><span>常見價格區間</span><span>較高</span></div>
  </section>`;
}

function setStayTabSort(value) {
  _stayTabSort = value;
  if (_stayTabLastResult) {
    const { data, checkin, checkout } = _stayTabLastResult;
    renderStayTabResults(data, checkin, checkout);
  }
}

function stayPropertyImages(property) {
  const seen = new Set();
  return [property.photo_url, ...(Array.isArray(property.images) ? property.images : [])]
    .filter(url => {
      if (!url || seen.has(url)) return false;
      seen.add(url);
      return true;
    });
}

function stayGoogleMapsUrl(query) {
  return `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(query)}`;
}

function stayResultGalleryHtml(property) {
  const images = stayPropertyImages(property).slice(0, 8);
  const id = escapeHtml(property.id || '');
  const name = escapeHtml(property.name || '住宿');
  if (!images.length) {
    return `<div class="stay-result-gallery is-empty" data-property-id="${id}" data-property-name="${name}">
      <div class="stay-gallery-monogram" role="img" aria-label="${name} 暫無搜尋照片">
        <span>${escapeHtml(String(property.name || 'ST').slice(0, 2).toUpperCase())}</span>
        <small>尚未載入照片</small>
      </div>
      <button class="stay-gallery-load" type="button" onclick="loadStayCardGallery(this)">重試載入照片</button>
    </div>`;
  }
  const items = images.map((url, imageIndex) => `
    <button class="stay-result-gallery-item${imageIndex === 0 ? ' is-main' : ''}" type="button"
      data-stay-action="content" data-property-id="${id}" aria-label="查看 ${name} 第 ${imageIndex + 1} 張照片">
      <img src="${escapeHtml(url)}" alt="${name}・住宿照片 ${imageIndex + 1}" loading="lazy" decoding="async">
      ${imageIndex === 2 && images.length > 3 ? `<span class="stay-gallery-more">+${images.length - 3}<small>查看全部</small></span>` : ''}
    </button>`).join('');
  const needsLoad = !Array.isArray(property.images) || property.images.length < 2;
  return `<div class="stay-result-gallery${images.length === 1 ? ' is-single' : ''}" data-property-id="${id}" data-property-name="${name}">
    ${items}
    <span class="stay-gallery-count" aria-label="目前有 ${images.length} 張照片">${images.length} 張</span>
    ${needsLoad ? `<button class="stay-gallery-load" type="button" data-stay-action="content" data-property-id="${id}">查看照片</button>` : ''}
  </div>`;
}

async function fetchStayContent(propertyId, refresh = false) {
  if (!refresh && _stayContentCache.has(propertyId)) return _stayContentCache.get(propertyId);
  if (!refresh && _stayContentInflight.has(propertyId)) return _stayContentInflight.get(propertyId);
  const request = fetch(`${API}/api/stays/properties/${encodeURIComponent(propertyId)}/content${refresh ? '?refresh=1' : ''}`)
    .then(async res => {
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail?.error || data.detail || res.statusText);
      _stayContentCache.set(propertyId, data);
      return data;
    })
    .finally(() => _stayContentInflight.delete(propertyId));
  _stayContentInflight.set(propertyId, request);
  return request;
}

async function hydrateStayGallery(gallery, visible = false) {
  if (!gallery || gallery.dataset.hydrating === '1') return;
  const propertyId = gallery.dataset.propertyId;
  const propertyName = gallery.dataset.propertyName || '住宿';
  const button = gallery.querySelector('.stay-gallery-load');
  gallery.dataset.hydrating = '1';
  if (!visible) gallery.classList.add('is-preloading');
  let elapsed = 0;
  if (visible && button) {
    button.disabled = true;
    button.textContent = '讀取照片… 0 秒';
    gallery.classList.add('is-loading');
  }
  const progress = window.setInterval(() => {
    elapsed += 1;
    if (visible && button) button.textContent = `讀取照片… ${elapsed} 秒`;
  }, 1000);
  try {
    const data = await fetchStayContent(propertyId);
    const property = {...(data.property || {}), id: propertyId, name: propertyName,
                      images: data.images || [], photo_url: data.property?.photo_url};
    gallery.outerHTML = stayResultGalleryHtml(property);
  } catch (error) {
    gallery.dataset.hydrating = '0';
    gallery.classList.remove('is-loading', 'is-preloading');
    if (button) {
      button.disabled = false;
      button.textContent = visible ? '載入失敗・再試一次' : '重試載入照片';
      button.title = error.message;
    }
  } finally {
    window.clearInterval(progress);
  }
}

function loadStayCardGallery(button) {
  return hydrateStayGallery(button.closest('.stay-result-gallery'), true);
}

function preloadStayGalleries(host) {
  if (_stayGalleryObserver) _stayGalleryObserver.disconnect();
  const pending = [...host.querySelectorAll('.stay-result-gallery.is-single, .stay-result-gallery.is-empty')];
  if (!pending.length) return;
  if (typeof IntersectionObserver === 'undefined') {
    pending.slice(0, 3).forEach(gallery => hydrateStayGallery(gallery, false));
    return;
  }
  _stayGalleryObserver = new IntersectionObserver(entries => {
    entries.forEach(entry => {
      if (!entry.isIntersecting) return;
      _stayGalleryObserver.unobserve(entry.target);
      hydrateStayGallery(entry.target, false);
    });
  }, {rootMargin: '700px 0px', threshold: 0.01});
  pending.forEach(gallery => _stayGalleryObserver.observe(gallery));
}

function stayQualityBadgesHtml(entry) {
  const p = entry?.property || {};
  const q = entry?.quality || {};
  const bcp = q.brand_cp || {};
  const hw = q.hardware || {};
  const flags = Array.isArray(q.red_flags) ? q.red_flags : [];
  const badges = [];
  if (bcp.brand_name) {
    const perkText = (bcp.perk_labels || []).slice(0, 2).join('・');
    badges.push(`<span class="stay-term verified" title="${escapeHtml(bcp.detail || '')}">${escapeHtml(bcp.brand_name)}${perkText ? `・${escapeHtml(perkText)}` : ''}</span>`);
  } else if (p.brand_tier) {
    badges.push(`<span class="stay-term verified">${escapeHtml(p.brand_tier)}</span>`);
  }
  if (hw.detail) {
    badges.push(`<span class="stay-term verified">${escapeHtml(hw.detail)}</span>`);
  }
  flags.slice(0, 3).forEach(f => {
    badges.push(`<span class="stay-term negative" title="${escapeHtml((f.evidence || [])[0] || '')}">⚠️ ${escapeHtml(f.label || f.aspect)}</span>`);
  });
  const propId = escapeHtml(p.id || '');
  return `<div class="stay-quality-badges" data-cross-match-id="${propId}">${badges.join('')}</div>`;
}

async function hydrateStayCrossMatches(host, data, checkin) {
  if (!host || !data?.city_code || !checkin) return;
  try {
    const params = new URLSearchParams({
      city: data.city_code,
      checkin,
      nights: String(data.nights || 1),
      adults: String(data.adults || STAY.adults || 2),
    });
    const res = await fetch(`${API}/api/stays/cross-match?${params}`);
    if (!res.ok) return;
    const cm = await res.json();
    const byProp = new Map();
    (cm.matches || []).forEach(m => {
      (m.offers || []).forEach(o => {
        if (o.property_id) byProp.set(o.property_id, m);
      });
    });
    host.querySelectorAll('.stay-quality-badges[data-cross-match-id]').forEach(el => {
      const pid = el.dataset.crossMatchId;
      const m = byProp.get(pid);
      if (!m || !m.comparable) return;
      const label = m.savings_twd > 0
        ? `同條件跨站比價：${m.cheapest.provider} 省 NT$${Number(m.savings_twd).toLocaleString()}`
        : `同條件跨站同價（${m.cheapest.provider}）`;
      const badge = document.createElement('span');
      badge.className = 'stay-term verified stay-cross-match-badge';
      badge.title = m.summary || label;
      badge.textContent = label;
      el.appendChild(badge);
    });
  } catch (e) { /* 跨站比價徽章失敗不影響主搜尋結果 */ }
}

function renderStayTabResults(data, checkin, checkout) {
  const host = document.getElementById('stay-tab-results');
  if (!host) return;
  const band = data.band || {};
  const nights = data.nights || 1;
  const entries = (data.results || []).slice().sort((a, b) => {
    if (_stayTabSort === 'price') return stayTotal(a.quote, nights) - stayTotal(b.quote, nights);
    if (_stayTabSort === 'rating') return (b.property.rating || 0) - (a.property.rating || 0) || stayNightly(a.quote) - stayNightly(b.quote);
    if (_stayTabSort === 'cancel') {
      const av = a.quote.free_cancel_until || (a.quote.refundable === true ? '9999' : '');
      const bv = b.quote.free_cancel_until || (b.quote.refundable === true ? '9999' : '');
      return bv.localeCompare(av) || stayNightly(a.quote) - stayNightly(b.quote);
    }
    return (b.score || 0) - (a.score || 0) || stayNightly(a.quote) - stayNightly(b.quote);
  });

  const cards = entries.map((entry, index) => {
    const p = entry.property, q = entry.quote;
    const nightly = stayNightly(q);
    const total = stayTotal(q, nights);
    const isTracked = _stayTabTracked.has(p.id);
    const market = stayMarketPosition(nightly, band);
    const meta = [p.stars ? `${p.stars} 星` : null,
                  p.rating ? `${p.rating} 分${p.review_count ? `・${Number(p.review_count).toLocaleString()} 則` : ''}` : null].filter(Boolean);
    const location = p.location || p.area_name || data.city_name;
    const mapUrl = stayGoogleMapsUrl([p.name, location, data.city_name].filter(Boolean).join(' '));
    const componentNames = { price: '價格', location: '位置', rating: '評價', amenity: '設施', hardware: '硬體', brand_cp: '品牌CP' };
    const componentKeys = Object.keys(componentNames);
    const knownComponents = componentKeys.filter(key => entry.components?.[key] != null);
    const knownTerms = [q.tax_included, q.refundable, q.breakfast].filter(value => value != null).length;
    const marketNightDelta = band.usable ? Math.round(nightly - band.p50) : null;
    const marketTripDelta = marketNightDelta == null ? null : marketNightDelta * nights;
    const perPerson = Math.round(total / Math.max(1, Number(data.adults) || 1));
    const fetchedAt = q.fetched_at || band.fetched_at;
    const updated = fetchedAt ? String(fetchedAt).slice(0, 16).replace('T', ' ') : '本次搜尋';
    return `
      <article class="stay-result-card ${p.is_demo ? 'is-demo' : ''}">
        <div class="stay-result-rank" aria-label="推薦排序第 ${index + 1} 名">${String(index + 1).padStart(2, '0')}</div>
        ${stayResultGalleryHtml(p)}
        <div class="stay-result-body">
          <div class="stay-result-top">
            <div>
              <div class="stay-result-name">${escapeHtml(p.name)}${p.is_demo ? '<span class="stay-demo-badge">示範</span>' : ''}</div>
              <div class="stay-result-meta">${meta.length ? meta.map(escapeHtml).join('・') : '評分待確認'}</div>
              <div class="stay-result-location">
                <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 21s7-6.1 7-12A7 7 0 1 0 5 9c0 5.9 7 12 7 12Zm0-9a3 3 0 1 1 0-6 3 3 0 0 1 0 6Z"/></svg>
                <span>${escapeHtml(location || '地點待確認')}</span>
                ${p.distance ? `<small>${escapeHtml(p.distance)}</small>` : ''}
                <a href="${escapeHtml(mapUrl)}" target="_blank" rel="noopener" aria-label="在 Google Maps 查看 ${escapeHtml(p.name)}">Google Maps ↗</a>
              </div>
            </div>
            <span class="stay-market-badge ${market.tone}">${escapeHtml(market.label)}</span>
          </div>
          <div class="stay-result-price-row">
            <div class="stay-result-price"><b>${fmt(nightly)}</b><span>每晚</span></div>
            <div class="stay-result-total"><span>${nights} 晚總計</span><b>${fmt(total)}</b></div>
          </div>
          ${stayPriceMarker(nightly, band)}
          <div class="stay-room-line"><span>本次房型</span><b>${escapeHtml(q.room_type || '房型待確認')}</b></div>
          <div class="stay-term-row">
            ${stayTermChip(q.tax_included, '已確認含稅', '未含稅', '稅費待確認')}
            ${q.free_cancel_until
              ? `<span class="stay-term verified">免費取消至 ${escapeHtml(q.free_cancel_until)}</span>`
              : stayTermChip(q.refundable, '可退款', '不可退款', '取消條款待確認')}
            ${stayTermChip(q.breakfast, '含早餐', '不含早餐', '早餐待確認')}
            ${q.smoking === 'non_smoking' ? '<span class="stay-term verified">禁菸房</span>' : ''}
            ${q.bed_type === 'twin' ? '<span class="stay-term verified">雙床 Twin</span>' : ''}
          </div>
          ${stayQualityBadgesHtml(entry)}
          <dl class="stay-result-facts">
            <div><dt>入住條件</dt><dd>${escapeHtml(checkin)} → ${escapeHtml(checkout)}・${nights} 晚・${data.adults} 人</dd></div>
            <div><dt>每人預估</dt><dd>${fmt(perPerson)}／整趟</dd></div>
            <div><dt>相對市場</dt><dd>${marketTripDelta == null ? '樣本不足' : `${marketTripDelta <= 0 ? '少' : '多'} ${fmt(Math.abs(marketTripDelta))}／整趟`}</dd></div>
            <div><dt>條款完整度</dt><dd>${knownTerms}/3 已確認${q.free_cancel_until ? '・含取消期限' : ''}</dd></div>
            <div><dt>資料來源</dt><dd>${escapeHtml(q.provider || data.provider || '住宿來源')}</dd></div>
            <div><dt>報價更新</dt><dd>${escapeHtml(updated)}</dd></div>
          </dl>
          <div class="stay-why">
            <span>為什麼排在這裡</span>
            <ul>${(entry.reasons || []).slice(0, 3).map(r => `<li>${escapeHtml(r)}</li>`).join('') || '<li>依本次價格與條件排序。</li>'}</ul>
            <div class="stay-evidence-line">排序依據 ${knownComponents.length}/${componentKeys.length}：${knownComponents.length ? knownComponents.map(key => componentNames[key]).join('、') : '目前只有報價'}</div>
          </div>
          <div class="stay-result-actions">
            <button class="btn btn-track" ${isTracked ? 'disabled' : ''}
              data-stay-action="track-tab" data-property-id="${escapeHtml(p.id)}" data-city="${escapeHtml(data.city_code)}" data-checkin="${escapeHtml(checkin)}" data-checkout="${escapeHtml(checkout)}">
              ${isTracked ? '已加入追蹤' : '追蹤價格'}
            </button>
            <button class="btn btn-ghost" data-stay-action="content" data-property-id="${escapeHtml(p.id)}">查看房型與評語</button>
            ${safeStayUrl(p.deep_link) ? `<a class="stay-book-link" href="${escapeHtml(safeStayUrl(p.deep_link))}" target="_blank" rel="noopener">前往訂房 ↗</a>` : ''}
          </div>
        </div>
      </article>`;
  }).join('');

  const rejected = (data.rejected_reasons || [])
    .map(r => `${escapeHtml(r.reason)} ${r.count}`).join('、');
  const unverifiable = (data.unverifiable || []).length
    ? `<div class="stay-note">這些條件目前的來源查不到，沒有列入篩選：${data.unverifiable.map(escapeHtml).join('、')}。</div>`
    : '';
  const emptyCopy = Number(data.fetched || 0) === 0
    ? '資料來源沒有回傳可定價房型；這不代表全部客滿，請稍後重試或調整日期。'
    : `本次取得 ${data.fetched} 間，但候選都被條件排除；可先放寬預算或必要條件。`;

  host.innerHTML = `
    <div class="stay-intelligence">
      ${stayBandDashboard(data, nights)}
      ${stayObservationHtml(data, entries)}
      <aside class="stay-decision-guard">
        <b>決策護欄</b>
        <span>「未知」不等於不包含：搜尋頁無法確認的稅費、退款、早餐會保留待確認；追蹤後若條款仍不完整，只提醒價格變化，不直接建議改訂。</span>
      </aside>
      <section class="stay-candidates" aria-labelledby="stay-candidates-title">
        <div class="stay-section-heading stay-results-toolbar">
          <div><span class="stay-section-kicker">SHORTLIST</span><h2 id="stay-candidates-title">${entries.length} 間候選住宿</h2></div>
          <label class="stay-sort">排序
            <select onchange="setStayTabSort(this.value)">
              <option value="recommended" ${_stayTabSort === 'recommended' ? 'selected' : ''}>綜合推薦</option>
              <option value="price" ${_stayTabSort === 'price' ? 'selected' : ''}>總價低到高</option>
              <option value="rating" ${_stayTabSort === 'rating' ? 'selected' : ''}>評分高到低</option>
              <option value="cancel" ${_stayTabSort === 'cancel' ? 'selected' : ''}>取消彈性優先</option>
            </select>
          </label>
        </div>
        ${cards ? `<div class="stay-result-list">${cards}</div>` : `<div class="stay-empty">${escapeHtml(emptyCopy)}</div>`}
      </section>
      ${(rejected || unverifiable) ? `<aside class="stay-method-note">
        <b>資料與篩選說明</b>
        ${rejected ? `<span>另有 ${data.rejected_count} 間被排除：${rejected}。</span>` : ''}
        ${unverifiable}
      </aside>` : ''}
    </div>
  `;
  preloadStayGalleries(host);
  hydrateStayCrossMatches(host, data, checkin);
}

async function trackStayFromTab(btn, propertyId, city, checkin, checkout) {
  btn.disabled = true;
  await trackStay(propertyId, city, checkin, checkout, null);
  btn.textContent = '✓ 已追蹤';
  refreshStayTabTracks();
}

// ---------- 追蹤詳情（點「詳情」展開） ----------

/* 每列一個可展開的面板：物件、條件、最新報價的完整條款、建議與理由、
 * 價格在區間帶的位置、提醒規則、價格歷史（表＋圖）。
 * 資料來自 /tracks/{id}/history 與 /tracks/{id}/alerts，每次展開重抓 ——
 * 這是兩個便宜的 DB 查詢，換到的是永遠新鮮的數字。 */

let _stayDetailChartSeq = 0;

function _term(v, yes, no, unknown) {
  return v === true ? yes : v === false ? no : unknown;
}

async function toggleStayTrackDetail(btn, trackId) {
  const row = btn.closest('.stay-track-row');
  const panel = row && row.querySelector('.stay-track-detail');
  if (!panel) return;
  if (!panel.hidden) {
    panel.hidden = true;
    btn.textContent = '詳情';
    return;
  }
  btn.disabled = true;
  panel.hidden = false;
  panel.innerHTML = '<div class="stay-empty">載入詳情…</div>';
  try {
    const enc = encodeURIComponent(trackId);
    const [hres, ares] = await Promise.all([
      fetch(`${API}/api/stays/tracks/${enc}/history`),
      fetch(`${API}/api/stays/tracks/${enc}/alerts`),
    ]);
    if (!hres.ok) throw new Error((await hres.json()).detail || hres.statusText);
    const data = await hres.json();
    const rule = ares.ok ? await ares.json() : null;
    panel.innerHTML = _stayDetailHtml(data, rule);
    _renderStayDetailChart(panel, data.history || []);
    btn.textContent = '收合';
  } catch (e) {
    panel.innerHTML = `<div class="stay-note">詳情載入失敗：${escapeHtml(e.message)}</div>`;
  } finally {
    btn.disabled = false;
  }
}

function _stayDetailHtml(data, rule) {
  const t = data.track || {}, prop = data.property || {}, a = data.advice || {};
  const stats = a.stats || {}, band = a.band || {}, b = data.booking;
  const history = data.history || [];
  const latest = history.length ? history[history.length - 1] : null;

  const ratingBits = [
    prop.stars ? `${prop.stars}★` : null,
    prop.rating ? `${prop.rating} 分${prop.review_count ? `（${Number(prop.review_count).toLocaleString()} 則）` : ''}` : null,
    prop.area_name || prop.city_name,
  ].filter(Boolean).join(' · ');

  const condLine = `${t.checkin} → ${t.checkout}（${t.nights} 晚）· ${t.adults} 人 ${t.rooms || 1} 房`
    + (t.tier_key ? ` ｜ 條件組 ${escapeHtml(t.tier_key)}` : '')
    + (t.target_nightly ? ` ｜ 目標 ${fmt(t.target_nightly)}/晚` : '')
    + ` ｜ 加入於 ${String(t.added_at || '').slice(0, 10)}`;

  const q = latest;
  const quoteLine = q
    ? `${fmt(q.price_twd != null ? q.price_twd : q.price)}/晚（${t.nights} 晚共 ${fmt(q.total_twd != null ? q.total_twd : Math.round((q.price || 0) * t.nights))}）`
      + (q.room_type ? ` ｜ ${escapeHtml(q.room_type)}` : '')
      + ` ｜ ${_term(q.tax_included, '含稅費', '未含稅費', '含稅與否未知')}`
      + ` ｜ ${_term(q.refundable, q.free_cancel_until ? `可免費取消到 ${q.free_cancel_until}` : '可免費取消', '不可退', '取消條款未知')}`
      + ` ｜ ${_term(q.breakfast, '含早餐', '不含早餐', '早餐未知')}`
      + ` ｜ 來源 ${escapeHtml(q.provider || '')}/${escapeHtml(q.source || '')} ・ ${String(q.fetched_at || '').slice(0, 16).replace('T', ' ')}`
    : (stats.current ? `${fmt(stats.current)}/晚（同條件可比較的歷史還不足）` : '尚無報價');

  const bandLine = band.usable
    ? `${_bandPosText(stats)} ｜ 同區同級距 P25 ${fmt(band.p25)} · 中位 ${fmt(band.p50)} · P75 ${fmt(band.p75)}（${band.sample_count} 間，${String(band.fetched_at || '').slice(0, 10)}）`
    : '還沒有可用的區間帶（樣本不足）。';

  const histStats = (stats.samples || 0) >= 2
    ? `歷史 ${stats.samples} 筆 ｜ 最低 ${fmt(stats.min)} · 中位 ${fmt(stats.median)} · 最高 ${fmt(stats.max)}`
      + (stats.drop_pct != null ? ` ｜ 距前次 ${stats.drop_pct > 0 ? '↓' : '↑'}${Math.abs(stats.drop_pct)}%` : '')
    : null;

  const ruleLine = rule
    ? [
        `達標 ${rule.on_target ? '✓' : '—'}`,
        `跌幅 ${rule.on_drop_pct != null ? rule.on_drop_pct + '% ✓' : '—'}`,
        `新低 ${rule.on_new_low ? '✓' : '—'}`,
        `可改訂 ${rule.on_rebook ? '✓' : '—'}`,
        `取消期限 ${rule.on_cancel_deadline ? '✓' : '—'}`,
        `每天最多 ${rule.max_per_day != null ? rule.max_per_day : '—'} 則`,
        rule.paused ? '（已暫停）' : '',
      ].filter(Boolean).join(' ｜ ')
    : null;

  const histTable = history.length
    ? `<div class="stay-detail-chart"><canvas id="stay-detail-chart-${_stayDetailChartSeq}"></canvas></div>
       <table class="stay-detail-table">
         <thead><tr><th>時間</th><th>每晚</th><th>房型</th><th>條款</th><th>來源</th></tr></thead>
         <tbody>
           ${history.slice(-14).reverse().map(h => `
             <tr>
               <td>${String(h.fetched_at || '').slice(0, 16).replace('T', ' ')}</td>
               <td>${fmt(h.price_twd != null ? h.price_twd : h.price)}</td>
               <td>${escapeHtml(h.room_type || '—')}</td>
               <td>${_term(h.refundable, '可退', '不可退', '?')}／${_term(h.tax_included, '含稅', '未稅', '?')}</td>
               <td>${escapeHtml(h.source || h.provider || '—')}</td>
             </tr>`).join('')}
         </tbody>
       </table>`
    : '<div class="stay-hint">同條件的價格歷史還沒累積（每天掃描一次會慢慢長出來）。</div>';

  const excluded = data.excluded_count
    ? `<div class="stay-hint">另有 ${data.excluded_count} 筆報價因為條款不同（含稅／可退／早餐）沒有列入比較。</div>`
    : '';

  const reasons = (a.reasons || []).length
    ? `<ul class="stay-reasons">${a.reasons.map(r => `<li>${escapeHtml(r)}</li>`).join('')}</ul>`
    : '';

  const bookedLine = b
    ? `已訂 ${fmt(b.booked_price)}/晚（${String(b.booked_at || '').slice(0, 10)}）`
      + (b.free_cancel_until ? ` ｜ 免費取消到 ${b.free_cancel_until}` : ' ｜ 沒有免費取消期限')
      + (b.room_type ? ` ｜ ${escapeHtml(b.room_type)}` : '')
      + (b.confirmation_ref ? ` ｜ 訂單 ${escapeHtml(b.confirmation_ref)}` : '')
    : null;

  const safePropLink = safeStayUrl(prop.deep_link);
  const rows = [
    ['物件', `${escapeHtml(prop.name || t.property_id || '')}${ratingBits ? `<span class="stay-detail-sub">${escapeHtml(ratingBits)}</span>` : ''}
              <button class="btn btn-ghost btn-sm" data-stay-action="content" data-property-id="${escapeHtml(prop.id || t.property_id)}">介紹＆評語</button>
              ${safePropLink ? ` <a href="${escapeHtml(safePropLink)}" target="_blank" rel="noopener">前往訂房 ↗</a>` : ''}`],
    ['條件', condLine],
    ['最新報價', quoteLine],
    ['建議', `<b>${escapeHtml(a.action_label || '—')}</b>（信心 ${escapeHtml(a.confidence || '—')} ｜ 距入住 ${a.days_to_checkin != null ? a.days_to_checkin + ' 天' : '—'}${a.days_to_deadline != null ? ` ｜ 距取消期限 ${a.days_to_deadline} 天` : ''}）${reasons}`],
    ['價格位置', bandLine],
    histStats ? ['歷史統計', histStats] : null,
    bookedLine ? ['訂房', bookedLine] : null,
    ruleLine ? ['提醒規則', ruleLine] : null,
    ['識別', `<code>${escapeHtml(t.id || '')}</code>`],
  ].filter(Boolean);

  return `
    <dl class="stay-detail-grid">
      ${rows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join('')}
    </dl>
    ${histTable}
    ${excluded}
    ${a.caveat ? `<div class="stay-hint">${escapeHtml(a.caveat)}</div>` : ''}`;
}

function _bandPosText(stats) {
  if (stats.vs_band_median_pct == null) return '相對區間帶位置未知';
  // 正值 = 比同區中位便宜多少（省的方向），負值 = 貴多少。
  const pct = stats.vs_band_median_pct;
  if (pct >= 1) return `低於同區中位 ${pct}%`;
  if (pct <= -1) return `高於同區中位 ${Math.abs(pct)}%`;
  return '大約在同區中位';
}

function _renderStayDetailChart(panel, history) {
  const host = panel.querySelector('.stay-detail-chart');
  if (!host) return;
  if (typeof Chart === 'undefined' || history.length < 2) { host.remove(); return; }
  const canvas = host.querySelector('canvas');
  canvas.id = `stay-detail-chart-${++_stayDetailChartSeq}`;
  new Chart(canvas, {
    type: 'line',
    data: {
      labels: history.map(h => String(h.fetched_at || '').slice(5, 10)),
      datasets: [{
        label: '每晚（TWD）',
        data: history.map(h => h.price_twd != null ? h.price_twd : h.price),
        borderColor: themeColor('--blue', '#2563EB'),
        backgroundColor: 'rgba(37,99,235,.08)',
        fill: true, tension: .25, pointRadius: 3,
      }],
    },
    options: {
      responsive: true, maintainAspectRatio: false,
      plugins: { legend: { display: false } },
      scales: { y: { ticks: { callback: v => 'NT$' + Number(v).toLocaleString() } } },
    },
  });
}

// ---------- 介紹內容彈窗（照片牆＋住客評語，在 app 裡看完，不用跳訂房網站） ----------

function closeStayContent() {
  const el = document.getElementById('stay-content-modal');
  if (el) el.remove();
  document.removeEventListener('keydown', _stayContentEsc);
}
function _stayContentEsc(e) { if (e.key === 'Escape') closeStayContent(); }

async function openStayContent(propertyId, refresh = false) {
  const sourceGallery = [...document.querySelectorAll('.stay-result-gallery')]
    .find(gallery => gallery.dataset.propertyId === propertyId);
  const previewImage = sourceGallery?.querySelector('img')?.src || '';
  const previewName = sourceGallery?.dataset.propertyName || '';
  const cached = !refresh ? _stayContentCache.get(propertyId) : null;
  closeStayContent();
  const overlay = document.createElement('div');
  overlay.id = 'stay-content-modal';
  overlay.className = 'stay-modal-overlay';
  overlay.addEventListener('click', e => { if (e.target === overlay) closeStayContent(); });
  overlay.innerHTML = `
    <div class="stay-modal" role="dialog" aria-modal="true">
      <div class="stay-modal-head">
        <div class="stay-modal-title">${escapeHtml(previewName || '住宿介紹')}</div>
        <button class="btn btn-ghost btn-sm" onclick="closeStayContent()" aria-label="關閉">✕</button>
      </div>
      <div class="stay-modal-body">
        ${cached ? _stayContentHtml(cached) : previewImage ? `
          <div class="stay-modal-preview">
            <img src="${escapeHtml(previewImage)}" alt="住宿預覽照片">
            <span>${refresh ? '正在更新內容' : '完整圖集正在背景補齊'}</span>
          </div>` : `<div class="stay-empty">${refresh ? '重新抓取中' : '照片正在背景補齊'}…</div>`}
      </div>
    </div>`;
  document.body.appendChild(overlay);
  document.addEventListener('keydown', _stayContentEsc);
  const body = overlay.querySelector('.stay-modal-body');
  const title = overlay.querySelector('.stay-modal-title');
  if (cached) title.textContent = cached.property?.name || '住宿介紹';
  try {
    const data = await fetchStayContent(propertyId, refresh);
    title.textContent = (data.property && data.property.name) || '住宿介紹';
    body.innerHTML = _stayContentHtml(data);
  } catch (e) {
    body.innerHTML = `<div class="stay-note">載入失敗：${escapeHtml(e.message)}</div>`;
  }
}

function _stayContentHtml(d) {
  const prop = d.property || {};
  const imgs = d.images || [];
  const gallery = imgs.length ? `
    <div class="stay-gallery" data-index="0">
      <div class="stay-gallery-stage">
        <img class="stay-gallery-main" src="${escapeHtml(imgs[0])}" alt="${escapeHtml(prop.name || '住宿')}・照片 1">
        <button class="stay-gallery-nav is-prev" type="button" onclick="_stepGallery(this,-1)" aria-label="上一張照片">‹</button>
        <button class="stay-gallery-nav is-next" type="button" onclick="_stepGallery(this,1)" aria-label="下一張照片">›</button>
        <span class="stay-gallery-position"><b>1</b> / ${imgs.length}</span>
      </div>
      <div class="stay-gallery-thumbs" aria-label="照片縮圖">
        ${imgs.slice(0, 10).map((u, i) => `
          <button class="stay-gallery-thumb${i === 0 ? ' on' : ''}" onclick="_swapGallery(this)" aria-label="第 ${i + 1} 張照片">
            <img src="${escapeHtml(u)}" alt="" loading="lazy" decoding="async">
          </button>`).join('')}
      </div>
    </div>` : '';

  const rating = d.rating != null ? d.rating : prop.rating;
  const rc = d.review_count != null ? d.review_count : prop.review_count;
  const meta = [
    prop.stars ? `${prop.stars}★` : null,
    rating ? `<b>${rating}</b> 分${rc ? `（${Number(rc).toLocaleString()} 則評語）` : ''}` : null,
    prop.area_name || prop.city_name,
  ].filter(Boolean).join(' ｜ ');

  const reviews = (d.reviews || []).length ? `
    <div class="stay-content-sec">住客評語</div>
    <ul class="stay-review-list">
      ${d.reviews.map(r => `<li>「${escapeHtml(r)}」</li>`).join('')}
    </ul>` : `<div class="stay-content-sec">住客評語</div>
      <div class="stay-review-empty">目前只取得評分，沒有可驗證的住客文字評語，因此不顯示推測或模板內容。</div>`;

  const qual = d.quality || {};
  const flags = Array.isArray(d.red_flags) && d.red_flags.length ? d.red_flags : (qual.red_flags || []);
  const hwDetail = qual.hardware?.detail;
  const bcpDetail = qual.brand_cp?.detail;
  const qualityBox = (hwDetail || bcpDetail || flags.length) ? `
    <div class="stay-content-sec">內裝品質、品牌與面向排雷</div>
    <div class="stay-quality-badges">
      ${bcpDetail ? `<span class="stay-term verified">${escapeHtml(bcpDetail)}</span>` : ''}
      ${hwDetail ? `<span class="stay-term verified">${escapeHtml(hwDetail)}</span>` : ''}
      ${flags.map(f => `<span class="stay-term negative">⚠️ ${escapeHtml(f.label || f.aspect)}</span>`).join('')}
    </div>` : '';

  const mapQuery = prop.lat != null && prop.lon != null
    ? `${prop.lat},${prop.lon}`
    : (d.address || [prop.name, prop.area_name || prop.city_name].filter(Boolean).join(' '));
  const mapUrl = stayGoogleMapsUrl(mapQuery);
  const mapEmbed = `https://www.google.com/maps?q=${encodeURIComponent(mapQuery)}&z=15&output=embed`;
  const map = mapQuery ? `
    <section class="stay-map-card" aria-labelledby="stay-map-title">
      <div class="stay-map-head">
        <div><span>LOCATION</span><b id="stay-map-title">地點與周邊</b></div>
        <a href="${escapeHtml(mapUrl)}" target="_blank" rel="noopener">在 Google Maps 開啟 ↗</a>
      </div>
      <iframe src="${escapeHtml(mapEmbed)}" title="${escapeHtml(prop.name || '住宿')} Google Maps 地圖"
        loading="lazy" referrerpolicy="no-referrer-when-downgrade" allowfullscreen></iframe>
      ${d.address ? `<div class="stay-map-address">${escapeHtml(d.address)}</div>` : ''}
    </section>` : '';

  return `
    ${gallery}
    <div class="stay-content-meta">${meta}</div>
    ${d.address ? `<div class="stay-content-addr">${escapeHtml(d.address)}</div>` : ''}
    ${d.description ? `<p class="stay-content-desc">${escapeHtml(d.description)}</p>` : ''}
    ${map}
    ${qualityBox}
    ${reviews}
    ${d.note ? `<div class="stay-hint">${escapeHtml(d.note)}</div>` : ''}
    <div class="stay-content-foot">
      <span class="stay-hint">資料整理自訂房頁快照 ・ ${String(d.fetched_at || '').slice(0, 16).replace('T', ' ')}</span>
      <span>
        <button class="btn btn-ghost btn-sm" data-stay-action="content" data-property-id="${escapeHtml(d.property_id)}" data-refresh="1">重新抓取</button>
        ${safeStayUrl(prop.deep_link) ? `<a class="btn btn-ghost btn-sm" href="${escapeHtml(safeStayUrl(prop.deep_link))}" target="_blank" rel="noopener">前往訂房 ↗</a>` : ''}
      </span>
    </div>`;
}

function _swapGallery(btn) {
  const wrap = btn.closest('.stay-gallery');
  const img = btn.querySelector('img');
  if (!wrap || !img) return;
  const thumbs = [...wrap.querySelectorAll('.stay-gallery-thumb')];
  const index = Math.max(0, thumbs.indexOf(btn));
  const main = wrap.querySelector('.stay-gallery-main');
  main.src = img.src;
  main.alt = `${main.alt.split('・照片')[0]}・照片 ${index + 1}`;
  wrap.dataset.index = String(index);
  wrap.querySelector('.stay-gallery-position b').textContent = String(index + 1);
  thumbs.forEach(t => t.classList.remove('on'));
  btn.classList.add('on');
  btn.scrollIntoView({behavior: 'smooth', block: 'nearest', inline: 'center'});
}

function _stepGallery(btn, delta) {
  const wrap = btn.closest('.stay-gallery');
  if (!wrap) return;
  const thumbs = [...wrap.querySelectorAll('.stay-gallery-thumb')];
  if (!thumbs.length) return;
  const current = Number(wrap.dataset.index || 0);
  _swapGallery(thumbs[(current + delta + thumbs.length) % thumbs.length]);
}
