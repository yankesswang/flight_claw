// ---- 追蹤看板（資料範圍的另一半）----
// 選中一個看板時，這裡把追蹤航班餵給和掃描資料同一組視角：日曆、世界地圖、
// 趨勢圖、列表。所以「秋季賞楓」和「2027 春節窗口」看起來、用起來都一樣。
async function loadTracked({ skipBoardCounts = false } = {}) {
  if (_loadTrackedAbort) _loadTrackedAbort.abort();
  const ctrl = new AbortController();
  _loadTrackedAbort = ctrl;

  notice('tracked-notice', '');
  try {
    if (!skipBoardCounts) {
      await loadBoardCounts(ctrl.signal);
      if (ctrl.signal.aborted) return;
    }
    if (!isBoardScope()) return;   // 掃描窗口不需要追蹤資料
    const board = scopeBoardName();
    const qs = board === '全部' ? '' : `?board=${encodeURIComponent(board)}`;
    const res = await fetch(`${API}/api/flights${qs}`, { signal: ctrl.signal });
    const data = await res.json();
    if (ctrl.signal.aborted) return;
    applyBoardData(data);
  } catch(e) {
    if (e.name === 'AbortError') return;
    notice('tracked-notice', '無法載入追蹤記錄：' + e.message);
  } finally {
    if (_loadTrackedAbort === ctrl) _loadTrackedAbort = null;
  }
}

// 一筆追蹤航班 → 一個「行程組合」，欄位對齊 /api/vacations 的形狀，
// 日曆／地圖／彈窗那些既有的算繪函式就能原封不動吃這份資料。
function trackedToCombos(flights) {
  return (flights || []).map(f => {
    const price = f.current_price?.best_price;
    if (price == null || price <= 0) return null;
    const dest = tripAirport(f);
    const ret = f.return_date || f.date;
    return {
      dest,
      dest_label: AIRPORT_NAMES[dest] || dest,
      depart: f.date,
      return: ret,
      nights: Math.max(0, Math.round((new Date(ret) - new Date(f.date)) / 86400000)),
      total_twd: price,
      out_airline: f.current_price?.airline || null,
      ret_airline: null,
      booking_url: f.current_price?.booking_url || '',
      // 追蹤來的組合帶著自己的 flight id：彈窗改為開追蹤詳情抽屜，
      // 歷史也直接用這筆自己的記錄，不必再打 /api/vacations/history。
      _flightId: f.id,
    };
  }).filter(Boolean);
}

function monthsOfCombos(combos) {
  const set = new Set();
  (combos || []).forEach(c => { if (c.depart) set.add(c.depart.slice(0, 7)); });
  return [...set].sort();
}

// ---- 看板的分區／目的地篩選 ----
// 掃描窗口的選單按「洲」分組（97 個目的地遍佈全球）；看板的目的地通常擠在
// 一兩個洲裡，按洲分等於沒分，所以這裡用細一級的 getRegion()：
// 日本 關東（東京）／日本 關西（大阪）／韓國 …
let _boardDestCodes = [];              // 這個看板出現過的目的地，已依分區排序
let _boardDestGroups = new Map();      // 分區 → [機場代碼]
let _boardDestCounts = {};             // 機場代碼 → 航班數
let _boardSelectedDests = new Set();   // 目前勾選的目的地

function updateBoardDestOptions(flights) {
  _boardDestCounts = {};
  flights.forEach(f => {
    const d = tripAirport(f);
    _boardDestCounts[d] = (_boardDestCounts[d] || 0) + 1;
  });
  const codes = Object.keys(_boardDestCounts).sort((a, b) =>
    getRegion(a).order - getRegion(b).order ||
    (AIRPORT_NAMES[a] || a).localeCompare(AIRPORT_NAMES[b] || b, 'zh-TW'));

  _boardDestCodes = codes;
  _boardDestGroups = new Map();
  codes.forEach(code => {
    const label = getRegion(code).label;
    if (!_boardDestGroups.has(label)) _boardDestGroups.set(label, []);
    _boardDestGroups.get(label).push(code);
  });
  // 換看板＝換一批目的地，一律重新全選，不然會沿用上一個看板的勾選狀態。
  _boardSelectedDests = new Set(codes);
  renderBoardDestPicker();
}

function renderBoardDestPicker() {
  const container = document.getElementById('bd-dest-options');
  const summary = document.getElementById('bd-dest-summary');
  if (!container || !summary) return;
  const total = _boardDestCodes.length;
  const picked = _boardSelectedDests.size;

  if (!total) {
    summary.textContent = '這個看板沒有可選目的地';
    container.innerHTML = '<div style="padding:8px;color:var(--muted)">這個看板還沒有追蹤標的</div>';
    return;
  }
  summary.textContent = picked === total ? `全部目的地（${total}）`
    : picked === 0 ? '尚未選擇目的地'
    : `已選 ${picked} / ${total} 個目的地`;

  let html = `
    <label class="trend-picker-all">
      <input type="checkbox" data-board-all>
      <span>全選所有分區與目的地</span>
    </label>
    <div class="trend-picker-regions">`;
  _boardDestGroups.forEach((codes, region) => {
    const inRegion = codes.filter(c => _boardSelectedDests.has(c)).length;
    html += `
      <div class="trend-picker-region">
        <label class="trend-picker-region-head">
          <input type="checkbox" data-board-region="${region}">
          <span>${region}全選</span>
          <span class="trend-picker-region-count">${inRegion}/${codes.length}</span>
        </label>
        <div class="trend-picker-dests">
          ${codes.map(code => `
            <label class="trend-picker-dest" title="${AIRPORT_NAMES[code] || code}（${code}）">
              <input type="checkbox" data-board-dest="${code}" ${_boardSelectedDests.has(code) ? 'checked' : ''}>
              <span>${AIRPORT_NAMES[code] || code}（${code}）· ${_boardDestCounts[code]} 筆</span>
            </label>`).join('')}
        </div>
      </div>`;
  });
  html += `</div>
    <div class="trend-picker-footer">
      <span class="trend-picker-footer-count">已選 ${picked} / ${total} 個目的地</span>
      <button type="button" class="trend-picker-done" data-board-done>完成</button>
    </div>`;
  container.innerHTML = html;

  container.querySelector('[data-board-done]').addEventListener('click', () => {
    document.getElementById('bd-dest-picker').removeAttribute('open');
  });

  const all = container.querySelector('[data-board-all]');
  all.checked = picked === total;
  all.indeterminate = picked > 0 && picked < total;
  all.addEventListener('change', () => setBoardDestAll(all.checked));

  container.querySelectorAll('[data-board-region]').forEach(box => {
    const codes = _boardDestGroups.get(box.dataset.boardRegion) || [];
    const n = codes.filter(c => _boardSelectedDests.has(c)).length;
    box.checked = n === codes.length;
    box.indeterminate = n > 0 && n < codes.length;
    box.addEventListener('change', () => {
      codes.forEach(c => box.checked ? _boardSelectedDests.add(c) : _boardSelectedDests.delete(c));
      renderBoardDestPicker();
      renderBoardViews();
    });
  });

  container.querySelectorAll('[data-board-dest]').forEach(box => {
    box.addEventListener('change', () => {
      if (box.checked) _boardSelectedDests.add(box.dataset.boardDest);
      else _boardSelectedDests.delete(box.dataset.boardDest);
      renderBoardDestPicker();
      renderBoardViews();
    });
  });
}

function setBoardDestAll(on) {
  _boardSelectedDests = on ? new Set(_boardDestCodes) : new Set();
  renderBoardDestPicker();
  renderBoardViews();
}

// ---- 看板的時間分區（出發月份）篩選 ----
// 和目的地選單同一套互動：年份是分組（對應「分區」），月份是成員，換看板重設全選。
// 歸屬看出發日——日曆和趨勢圖也是按出發月份掛的，兩邊講同一件事。
let _boardMonthCodes = [];             // 'YYYY-MM'，已排序
let _boardMonthGroups = new Map();     // 'YYYY' → ['YYYY-MM', ...]
let _boardMonthCounts = {};            // 'YYYY-MM' → 航班數
let _boardSelectedMonths = new Set();

const monthLabel = m => `${parseInt(m.slice(5, 7))}月`;

function flightMonth(f) { return (f.date || '').slice(0, 7); }

function updateBoardMonthOptions(flights) {
  _boardMonthCounts = {};
  flights.forEach(f => {
    const m = flightMonth(f);
    if (!m) return;
    _boardMonthCounts[m] = (_boardMonthCounts[m] || 0) + 1;
  });
  _boardMonthCodes = Object.keys(_boardMonthCounts).sort();
  _boardMonthGroups = new Map();
  _boardMonthCodes.forEach(m => {
    const year = m.slice(0, 4);
    if (!_boardMonthGroups.has(year)) _boardMonthGroups.set(year, []);
    _boardMonthGroups.get(year).push(m);
  });
  _boardSelectedMonths = new Set(_boardMonthCodes);
  renderBoardMonthPicker();
}

function renderBoardMonthPicker() {
  const container = document.getElementById('bd-month-options');
  const summary = document.getElementById('bd-month-summary');
  if (!container || !summary) return;
  const total = _boardMonthCodes.length;
  const picked = _boardSelectedMonths.size;

  if (!total) {
    summary.textContent = '這個看板沒有可選月份';
    container.innerHTML = '<div style="padding:8px;color:var(--muted)">這個看板還沒有追蹤標的</div>';
    return;
  }
  summary.textContent = picked === total ? `全部月份（${total}）`
    : picked === 0 ? '尚未選擇月份'
    : `已選 ${picked} / ${total} 個月份`;

  let html = `
    <label class="trend-picker-all">
      <input type="checkbox" data-month-all>
      <span>全選所有月份</span>
    </label>
    <div class="trend-picker-regions">`;
  _boardMonthGroups.forEach((months, year) => {
    const inYear = months.filter(m => _boardSelectedMonths.has(m)).length;
    html += `
      <div class="trend-picker-region">
        <label class="trend-picker-region-head">
          <input type="checkbox" data-month-year="${year}">
          <span>${year} 年全選</span>
          <span class="trend-picker-region-count">${inYear}/${months.length}</span>
        </label>
        <div class="trend-picker-dests">
          ${months.map(m => `
            <label class="trend-picker-dest" title="${m}">
              <input type="checkbox" data-month="${m}" ${_boardSelectedMonths.has(m) ? 'checked' : ''}>
              <span>${monthLabel(m)} · ${_boardMonthCounts[m]} 筆</span>
            </label>`).join('')}
        </div>
      </div>`;
  });
  html += `</div>
    <div class="trend-picker-footer">
      <span class="trend-picker-footer-count">已選 ${picked} / ${total} 個月份</span>
      <button type="button" class="trend-picker-done" data-month-done>完成</button>
    </div>`;
  container.innerHTML = html;

  container.querySelector('[data-month-done]').addEventListener('click', () => {
    document.getElementById('bd-month-picker').removeAttribute('open');
  });

  const all = container.querySelector('[data-month-all]');
  all.checked = picked === total;
  all.indeterminate = picked > 0 && picked < total;
  all.addEventListener('change', () => setBoardMonthAll(all.checked));

  container.querySelectorAll('[data-month-year]').forEach(box => {
    const months = _boardMonthGroups.get(box.dataset.monthYear) || [];
    const n = months.filter(m => _boardSelectedMonths.has(m)).length;
    box.checked = n === months.length;
    box.indeterminate = n > 0 && n < months.length;
    box.addEventListener('change', () => {
      months.forEach(m => box.checked ? _boardSelectedMonths.add(m) : _boardSelectedMonths.delete(m));
      renderBoardMonthPicker();
      renderBoardViews();
    });
  });

  container.querySelectorAll('[data-month]').forEach(box => {
    box.addEventListener('change', () => {
      if (box.checked) _boardSelectedMonths.add(box.dataset.month);
      else _boardSelectedMonths.delete(box.dataset.month);
      renderBoardMonthPicker();
      renderBoardViews();
    });
  });
}

function setBoardMonthAll(on) {
  _boardSelectedMonths = on ? new Set(_boardMonthCodes) : new Set();
  renderBoardMonthPicker();
  renderBoardViews();
}

// 面板右上角的「全選／全不選」同時操作兩個選單，不然按了全不選、
// 月份還留著勾，看起來就像按鈕壞了。
function setBoardFilterAll(on) {
  _boardSelectedDests = on ? new Set(_boardDestCodes) : new Set();
  _boardSelectedMonths = on ? new Set(_boardMonthCodes) : new Set();
  renderBoardDestPicker();
  renderBoardMonthPicker();
  renderBoardViews();
}

function visibleBoardFlights() {
  if (!_boardSelectedDests.size || !_boardSelectedMonths.size) return [];
  const allDests = _boardSelectedDests.size === _boardDestCodes.length;
  const allMonths = _boardSelectedMonths.size === _boardMonthCodes.length;
  if (allDests && allMonths) return _trackedAllFlights;
  return _trackedAllFlights.filter(f =>
    (allDests || _boardSelectedDests.has(tripAirport(f))) &&
    (allMonths || _boardSelectedMonths.has(flightMonth(f))));
}

// 篩選一改就把四個視角一起重畫 —— 勾了分區之後日曆／地圖／趨勢圖還停在
// 全部資料上的話，篩選看起來就像沒生效。
function renderBoardViews() {
  const flights = visibleBoardFlights();

  notice('trends-notice',
    _boardDestCodes.length && !_boardSelectedDests.size ? '請至少勾選一個分區或目的地'
    : _boardMonthCodes.length && !_boardSelectedMonths.size ? '請至少勾選一個月份'
    : '', 'ok');

  _currentDeals = trackedToCombos(flights);
  if (typeof applyStayCost === 'function' && _costMode === 'total') {
    // 看板的組合也走同一個接合點，兩種資料範圍在成本模式下行為一致。
    ensureStayBands(_currentDeals).then(() => { _currentDeals = applyStayCost(_currentDeals); });
  }
  _trendsMonths = monthsOfCombos(_currentDeals);

  const dates = flights.flatMap(f => [f.date, f.return_date].filter(Boolean)).sort();
  document.getElementById('trends-range').textContent =
    dates.length ? `${shortDate(dates[0])}-${shortDate(dates[dates.length - 1])}` : '—';
  document.getElementById('trends-stat3-k').textContent = 'Tracked';
  document.getElementById('trends-stat3-v').textContent =
    flights.length === _trackedAllFlights.length
      ? `${flights.length}`
      : `${flights.length}/${_trackedAllFlights.length}`;

  renderTracked(flights);
  renderCalendar(_currentDeals, _trendsMonths);
  setMapData({ top_deals: _currentDeals, monthly_summary: [] });
  renderBoardChart(flights);
  if (_trendView === 'map') renderWorldMap();
}

function applyBoardData(flights) {
  _trackedAllFlights = flights;
  _trackedLoadedOnce = true;
  flights.forEach(f => _trackedIds.add(f.id));
  syncTrackButtons(document);
  updateBoardDestOptions(flights);
  updateBoardMonthOptions(flights);
  renderBoardViews();
}

// Chart.js 讀不到 CSS 變數，顏色只能算好餵進去。以前直接寫死深色主題的值，
// 改成淺色主題後圖例文字（舊的 --text 米白）在白底上等於隱形，看起來就像圖例是空的，
// 格線也變成一片死黑。改成從主題現值讀，之後再換色就不用回來補。
const themeColor = (name, fallback) =>
  getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;
const chartInk   = () => themeColor('--text', '#172033');
const chartMuted = () => themeColor('--muted', '#64748B');
const chartGrid  = () => themeColor('--border', '#D8E1EC');

const TRACK_COLORS = ['#2563EB', '#15803D', '#B45309', '#DC2626', '#7C3AED', '#0F766E', '#EA580C', '#BE185D', '#4D7C0F', '#475569'];

// 小圖、詳情視窗、列表的「vs 低點」講的必須是同一件事，所以判準只寫一次。
// values 允許有 null（那天沒掃到），全是 null 就回 null 讓呼叫端自己處理。
function trackStats(values) {
  const seen = (values || []).map((v, i) => [v, i]).filter(([v]) => v != null);
  if (!seen.length) return null;
  const low = Math.min(...seen.map(([v]) => v));
  const high = Math.max(...seen.map(([v]) => v));
  const [now, nowIdx] = seen[seen.length - 1];
  const lowIdx = seen.find(([v]) => v === low)[1];
  const pct = low > 0 ? Math.round((now - low) / low * 1000) / 10 : 0;
  const badge = now <= low ? { cls: 'hist-low', text: '▼ 歷史最低' }
              : pct <= 5   ? { cls: 'hist-good', text: `+${pct}%` }
                           : { cls: 'hist-high', text: `+${pct}%` };
  return { low, high, now, lowIdx, nowIdx, badge };
}

// 十條線疊在同一張 220px 的圖裡誰也看不清誰 —— 價差一大，便宜的那幾條全被壓在
// 底部變成一坨。改成小倍數（small multiples）：一張行程一格、各自的 Y 軸，所以
// 幾百塊的波動也看得見；時間軸共用同一段日期，可以橫向掃視比較形狀。
// tracks 是 [{ name, when, values }]，values 逐格對齊 days。
function renderTrackGrid(title, days, tracks) {
  const host = document.getElementById('trends-chart-grid');
  document.getElementById('chart-title').textContent = title;
  destroyTrendCharts();
  // 篩選一改就是另一批行程，開著的詳情會對應到舊的 index —— 直接收掉比較誠實。
  hideTrackDetail();
  _trackGridData = null;
  if (!tracks.length) {
    host.innerHTML = '<div class="track-empty">還沒有累積到可以畫的價格紀錄。</div>';
    return;
  }
  const xLabels = days.map(shortDay);
  const stats = tracks.map(t => trackStats(t.values));
  if (stats.some(st => !st)) {
    host.innerHTML = '<div class="track-empty">還沒有累積到可以畫的價格紀錄。</div>';
    return;
  }

  // 詳情視窗要的就是這三份東西，存起來免得再打一次 API（歷史已經在手上了）。
  _trackGridData = { days, tracks, stats };

  host.innerHTML = tracks.map((t, i) => {
    const st = stats[i];
    const recorded = t.values.filter(v => v != null).length;
    return `<button type="button" class="track-cell" onclick="openTrackDetail(${i})"
      aria-label="${t.name}${t.when ? ' ' + t.when : ''}，目前 NT$${st.now.toLocaleString()}，看每日價格">
      <div class="track-cell-head">
        <span class="track-cell-name" title="${t.name}">${t.name}</span>
        <span class="track-cell-when">${t.when || ''}</span>
      </div>
      <div class="track-cell-stat">
        <span class="track-cell-now">NT$${st.now.toLocaleString()}</span>
        <span class="track-cell-badge ${st.badge.cls}">${st.badge.text}</span>
        <span class="track-cell-open">每日價格 ›</span>
      </div>
      <div class="track-cell-canvas"><canvas id="track-canvas-${i}"></canvas></div>
      <div class="track-cell-foot">
        <span>${xLabels[0]}</span>
        <span>低 NT$${st.low.toLocaleString()} · 高 NT$${st.high.toLocaleString()} · ${recorded} 天</span>
        <span>${xLabels[xLabels.length - 1]}</span>
      </div>
    </button>`;
  }).join('');

  tracks.forEach((t, i) => {
    const st = stats[i];
    const color = TRACK_COLORS[i % TRACK_COLORS.length];
    // 格子只有 84px 高，軸標籤放不下也沒必要 —— 數字都寫在上下的文字列了，
    // 圖本身當 sparkline 用，留白全給波形。
    const pad = Math.max(1, Math.round((st.high - st.low) * 0.14)) ;
    _trendCharts.push(new Chart(document.getElementById(`track-canvas-${i}`).getContext('2d'), {
      type: 'line',
      data: {
        labels: xLabels,
        datasets: [{
          label: t.name,
          data: t.values,
          borderColor: color,
          backgroundColor: color + '1F',
          borderWidth: 1.8,
          fill: true,
          tension: 0.25,
          spanGaps: true,
          // 只點出「最低」和「現在」兩個真正要看的點，其餘留空。
          pointRadius: t.values.map((v, idx) =>
            v == null ? 0 : idx === st.lowIdx ? 3.2 : idx === st.nowIdx ? 3.2 : 0),
          pointBackgroundColor: t.values.map((v, idx) =>
            idx === st.lowIdx ? themeColor('--green', '#15803D') : color),
          pointBorderWidth: 0,
          pointHoverRadius: 4,
        }],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: false,
        interaction: { mode: 'index', intersect: false },
        plugins: {
          legend: { display: false },
          tooltip: {
            displayColors: false,
            callbacks: { label: ctx => ctx.parsed.y > 0 ? `NT$${ctx.parsed.y.toLocaleString()}` : '無紀錄' },
          },
        },
        scales: {
          x: { display: false },
          y: { display: false, min: Math.max(1, st.low - pad), max: st.high + pad },
        },
      },
    }));
  });
}

/* ---- 單張行程的每日價格（點小倍數格子進來） ----
 *
 * 小倍數只回答「形狀如何」：84px 高、沒有座標軸，看得出漲跌方向，看不出「哪一天
 * 掉了多少」。那個問題要一張帶軸的大圖加一份逐日清單，而資料早就在 renderTrackGrid
 * 手上（_trackGridData），所以點開不必再打 API，也不會跟小圖說出不一樣的數字。 */
let _trackGridData = null;
let _trackDetailChart = null;

function trackDetailRows(track, days) {
  return days
    .map((date, i) => ({ date, value: track.values[i], legs: (track.legs || [])[i] || null }))
    .filter(r => r.value != null);
}

function openTrackDetail(index) {
  const grid = _trackGridData;
  if (!grid || !grid.tracks[index]) return;
  showTrackDetail(grid.tracks[index], grid.days, index);
}

/* 走勢圖的小倍數、日期抽屜裡的迷你走勢、列表展開的迷你走勢，點下去都到這裡。
 * track = { name, when, values, legs? }，values／legs 逐格對齊 days。 */
function showTrackDetail(track, days, colorIndex = 0) {
  const st = trackStats(track && track.values);
  if (!track || !st) return;

  const rows = trackDetailRows(track, days);
  const color = TRACK_COLORS[colorIndex % TRACK_COLORS.length];
  const lowFirst = rows.findIndex(r => r.value === st.low);

  document.getElementById('track-detail-title').textContent = track.name;
  document.getElementById('track-detail-sub').textContent =
    `${track.when ? track.when + ' · ' : ''}${rows.length} 個記錄日 · ${shortDay(rows[0].date)} 起`;

  const first = rows[0].value;
  const sinceFirst = st.now - first;
  document.getElementById('track-detail-stats').innerHTML = `
    <div class="track-detail-stat">
      <span class="track-detail-k">目前</span>
      <span class="track-detail-v">NT$${st.now.toLocaleString()}</span>
      <span class="track-detail-sub2 ${st.badge.cls}">${st.badge.text}</span>
    </div>
    <div class="track-detail-stat">
      <span class="track-detail-k">最低</span>
      <span class="track-detail-v">NT$${st.low.toLocaleString()}</span>
      <span class="track-detail-sub2">${shortDay(rows[lowFirst >= 0 ? lowFirst : 0].date)}</span>
    </div>
    <div class="track-detail-stat">
      <span class="track-detail-k">最高</span>
      <span class="track-detail-v">NT$${st.high.toLocaleString()}</span>
      <span class="track-detail-sub2">波動 NT$${(st.high - st.low).toLocaleString()}</span>
    </div>
    <div class="track-detail-stat">
      <span class="track-detail-k">自第一天</span>
      <span class="track-detail-v ${sinceFirst > 0 ? 'hist-high' : sinceFirst < 0 ? 'hist-good' : ''}">${sinceFirst === 0 ? '持平' : (sinceFirst > 0 ? '+' : '−') + 'NT$' + Math.abs(sinceFirst).toLocaleString()}</span>
      <span class="track-detail-sub2">起始 NT$${first.toLocaleString()}</span>
    </div>`;

  // 逐日清單由新到舊：要看的通常是「最近幾天怎麼動」，最舊的那幾天往下捲就好。
  // 「較前日」比的是上一個「有紀錄」的日子，不是日曆上的昨天 —— 掃描不是每天都跑，
  // 拿沒掃的日子當基準會憑空生出一個 0 元變化。
  const hasLegs = rows.some(r => r.legs);
  const body = rows.map((r, i) => {
    const prev = i > 0 ? rows[i - 1] : null;
    const diff = prev ? r.value - prev.value : null;
    const diffCls = diff == null || diff === 0 ? 'hist-muted' : diff > 0 ? 'hist-high' : 'hist-good';
    const diffText = diff == null ? '—'
      : diff === 0 ? '持平'
      : `${diff > 0 ? '▲ +' : '▼ −'}NT$${Math.abs(diff).toLocaleString()}`;
    const marks = [
      r.value === st.low ? '<span class="track-day-mark hist-low">最低</span>' : '',
      i === rows.length - 1 ? '<span class="track-day-mark">最新</span>' : '',
    ].join('');
    const legs = r.legs
      ? `<td class="track-day-legs">去 NT$${r.legs.out.toLocaleString()} ＋ 回 NT$${r.legs.ret.toLocaleString()}</td>`
      : (hasLegs ? '<td class="track-day-legs">—</td>' : '');
    return `<tr>
      <td class="track-day-date">${r.date}</td>
      <td class="track-day-price">NT$${r.value.toLocaleString()}</td>
      <td class="${diffCls}">${diffText}</td>
      ${legs}
      <td class="track-day-marks">${marks}</td>
    </tr>`;
  }).reverse().join('');

  document.getElementById('track-detail-table').innerHTML = `
    <table class="track-day-table">
      <thead><tr>
        <th>日期</th><th>總價</th><th>較前一次紀錄</th>${hasLegs ? '<th>去程／回程</th>' : ''}<th></th>
      </tr></thead>
      <tbody>${body}</tbody>
    </table>`;

  const backdrop = document.getElementById('track-detail-backdrop');
  backdrop.classList.add('open');
  backdrop.setAttribute('aria-hidden', 'false');
  document.querySelector('#track-detail .cal-popup-close')?.focus();

  if (_trackDetailChart) { _trackDetailChart.destroy(); _trackDetailChart = null; }
  // 只有一天紀錄畫不出線，就別畫了 —— 一個孤點看起來像「價格一直沒變」。
  if (rows.length < 2) return;
  // Y 軸跟小圖一樣不從 0 起：機票的波動常常只有總價的百分之幾，從 0 起會被壓成一條直線。
  const pad = Math.max(1, Math.round((st.high - st.low) * 0.12));
  _trackDetailChart = new Chart(document.getElementById('track-detail-canvas').getContext('2d'), {
    type: 'line',
    data: {
      labels: rows.map(r => shortDay(r.date)),
      datasets: [{
        label: track.name,
        data: rows.map(r => r.value),
        borderColor: color,
        backgroundColor: color + '1F',
        borderWidth: 2,
        fill: true,
        tension: 0.25,
        pointRadius: rows.map(r => (r.value === st.low ? 4 : 2.6)),
        pointBackgroundColor: rows.map(r => (r.value === st.low ? themeColor('--green', '#15803D') : color)),
        pointBorderWidth: 0,
        pointHoverRadius: 5,
      }],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      animation: false,
      interaction: { mode: 'index', intersect: false },
      plugins: {
        legend: { display: false },
        tooltip: {
          displayColors: false,
          callbacks: {
            title: items => rows[items[0].dataIndex].date,
            label: ctx => `NT$${ctx.parsed.y.toLocaleString()}`,
            afterLabel: ctx => {
              const r = rows[ctx.dataIndex];
              const prev = ctx.dataIndex > 0 ? rows[ctx.dataIndex - 1].value : null;
              const lines = [];
              if (r.legs) lines.push(`去 NT$${r.legs.out.toLocaleString()} ＋ 回 NT$${r.legs.ret.toLocaleString()}`);
              if (prev != null) {
                const diff = r.value - prev;
                lines.push(diff === 0 ? '與前一次紀錄持平'
                  : `較前一次 ${diff > 0 ? '+' : '−'}NT$${Math.abs(diff).toLocaleString()}`);
              }
              return lines;
            },
          },
        },
      },
      scales: {
        x: { ticks: { color: chartMuted(), maxRotation: 0, autoSkipPadding: 16 }, grid: { display: false } },
        y: {
          min: Math.max(1, st.low - pad),
          max: st.high + pad,
          // includeBounds 預設會硬畫出上下界那兩個刻度（NT$12,268 這種），跟旁邊
          // 的整數刻度擠在一起還互相蓋住；留整數刻度就好。
          ticks: { color: chartMuted(), includeBounds: false, callback: v => 'NT$' + Number(v).toLocaleString() },
          grid: { color: chartGrid() },
        },
      },
    },
  });
}

function hideTrackDetail() {
  const backdrop = document.getElementById('track-detail-backdrop');
  if (!backdrop) return;
  backdrop.classList.remove('open');
  backdrop.setAttribute('aria-hidden', 'true');
  if (_trackDetailChart) { _trackDetailChart.destroy(); _trackDetailChart = null; }
}

/* Esc 由 trends.js 那個唯一的 keydown 決定收哪一層 —— 兩邊各掛一個 listener 的話，
 * 先跑的那個收掉上層、後跑的那個看不到上層還開著，於是一次 Esc 收掉兩層。 */
function isTrackDetailOpen() {
  return !!document.getElementById('track-detail-backdrop')?.classList.contains('open');
}

// 掃描資料的趨勢圖是「每月最低價」；追蹤看板要看的是「這批航班一路以來的變化」，
// 所以改成以掃描日為橫軸，每個目的地取當天最低的追蹤價。
function renderBoardChart(flights) {
  const byDest = {};
  const counts = {};
  (flights || []).forEach(f => {
    const dest = tripAirport(f);
    counts[dest] = (counts[dest] || 0) + 1;
    (f.history || []).forEach(h => {
      if (h.best_price == null || h.best_price <= 0) return;
      const day = String(h.timestamp).slice(0, 10);
      byDest[dest] = byDest[dest] || {};
      if (byDest[dest][day] == null || h.best_price < byDest[dest][day]) {
        byDest[dest][day] = h.best_price;
      }
    });
  });
  const days = [...new Set(Object.values(byDest).flatMap(m => Object.keys(m)))].sort();
  const dests = Object.keys(byDest)
    .sort((a, b) => Math.min(...Object.values(byDest[a])) - Math.min(...Object.values(byDest[b])))
    .slice(0, 12);

  document.getElementById('chart-monthly-wrap').style.display = 'none';
  renderTrackGrid(
    `追蹤價格走勢（TWD）· ${dests.length} 個目的地 · ${days.length} 個記錄日`,
    days,
    dests.map(d => ({
      name: AIRPORT_NAMES[d] || d,
      when: `${counts[d]} 筆追蹤`,
      values: days.map(day => byDest[d][day] ?? null),
    })),
  );
}

async function loadBoardCounts(signal) {
  const res = await fetch(`${API}/api/flight-boards`, { signal });
  const data = await res.json();
  if (!res.ok) throw new Error(data.detail || res.statusText);
  _trackedBoardCounts = data;
  renderBoardScopes();
  updateBoardSelector();
}


function sparkline(prices) {
  if (!prices || prices.length < 2) return '—';
  const blocks = '▁▂▃▄▅▆▇█';
  const min = Math.min(...prices);
  const max = Math.max(...prices);
  if (max === min) return '▅'.repeat(Math.min(prices.length, 10));
  const pick = prices.slice(-10);
  return pick.map(v => {
    const idx = Math.max(0, Math.min(7, Math.round(((v - min) / (max - min)) * 7)));
    return blocks[idx];
  }).join('');
}

function pointsOf(flight) {
  return (flight.history || [])
    .filter(h => h.best_price != null && h.best_price > 0)
    .map(h => ({ ts: new Date(h.timestamp), price: h.best_price }))
    .sort((a, b) => a.ts - b.ts);
}

function priceAtOrBefore(points, cutoffMs) {
  let chosen = null;
  for (const p of points) {
    if (p.ts.getTime() <= cutoffMs) chosen = p;
    else break;
  }
  return chosen;
}

function metricForFlight(f) {
  const points = pointsOf(f);
  const current = points.at(-1) || null;
  const prev = points.length >= 2 ? points[points.length - 2] : null;
  const cutoff7d = Date.now() - (7 * 24 * 60 * 60 * 1000);
  const weekRef = priceAtOrBefore(points, cutoff7d);
  const prices = points.map(p => p.price);
  const minP = prices.length ? Math.min(...prices) : null;
  const maxP = prices.length ? Math.max(...prices) : null;
  return {
    id: f.id,
    origin: f.origin,
    dest: tripAirport(f),
    route: `${f.origin} → ${f.destination}`,
    date: f.date,
    returnDate: f.return_date || null,
    nights: f.return_date
      ? Math.max(0, Math.round((new Date(f.return_date) - new Date(f.date)) / 86400000))
      : null,
    cabin: f.cabin || '',
    stops: f.stops || '',
    airline: f.current_price?.airline || current?.airline || '',
    target: f.target_price ?? null,
    adviceAction: f.analysis?.action || '',
    adviceScore: f.analysis?.score ?? null,
    current: current?.price ?? null,
    samples: points.length,
    min: minP,
    max: maxP,
    delta24: (current && prev) ? (current.price - prev.price) : null,
    base24: prev?.price ?? null,
    delta7d: (current && weekRef) ? (current.price - weekRef.price) : null,
    base7d: weekRef?.price ?? null,
    trend: sparkline(prices),
    bookingUrl: f.current_price?.booking_url || f.history?.at(-1)?.booking_url || '',
  };
}

// ---- 我的追蹤摘要列 ----
// 舊版「我的追蹤」分頁有自己的「區間低價 Top 10」排行與逐機場票價日曆，
// 功能與低價地圖的列表／日曆視角重複；整合後由低價地圖負責探索，
// 追蹤視角只保留一列統計摘要與追蹤清單本身。
function renderTrackedSummary(flights) {
  const el = document.getElementById('tracked-summary');
  if (!el) return;
  if (!flights.length) { el.innerHTML = ''; return; }
  const metrics = flights.map(metricForFlight);
  const withCurrent = metrics.filter(m => m.current != null);
  const down24 = metrics.filter(m => m.delta24 != null && m.delta24 < 0);
  const up24 = metrics.filter(m => m.delta24 != null && m.delta24 > 0);
  const cheapestNow = withCurrent.slice().sort((a, b) => a.current - b.current)[0];
  const strongestDrop = down24.slice().sort((a, b) => a.delta24 - b.delta24)[0];
  el.innerHTML = `
    <div class="overview-cards" style="margin-bottom:20px">
      <div class="ov-card"><div class="ov-k">追蹤航班數</div><div class="ov-v">${flights.length}</div></div>
      <div class="ov-card"><div class="ov-k">前次下跌 / 上漲</div><div class="ov-v">${down24.length} / ${up24.length}</div></div>
      <div class="ov-card"><div class="ov-k">目前最低價</div><div class="ov-v">${cheapestNow ? fmt(cheapestNow.current) : '—'}</div></div>
      <div class="ov-card"><div class="ov-k">最大單日跌幅</div><div class="ov-v">${strongestDrop ? fmt(strongestDrop.delta24) : '—'}</div></div>
    </div>`;
}

// ---- 低價地圖 → 我的追蹤 ----
// 日曆彈窗、地圖彈窗與列表的每個組合都有「＋ 追蹤」，一鍵把掃描組合
// 轉成追蹤標的（版面固定叫「低價地圖」）；已追蹤的顯示 ✓ 並鎖住。
const _trackedIds = new Set();
let _trackedIdsPromise = null;

function comboFlightId(dest, depart, ret) {
  return `${CONFIG.home_origin}-${dest}-${depart}-RT-${ret}`;
}

function ensureTrackedIds() {
  if (_trackedIdsPromise) return _trackedIdsPromise;
  _trackedIdsPromise = fetch(`${API}/api/flights`)
    .then(res => res.ok ? res.json() : [])
    .then(list => { (list || []).forEach(f => _trackedIds.add(f.id)); })
    .catch(() => { _trackedIdsPromise = null; });
  return _trackedIdsPromise;
}

function trackComboBtnHtml(d) {
  const id = comboFlightId(d.dest, d.depart, d.return);
  const tracked = _trackedIds.has(id);
  return `<button type="button" class="btn btn-track btn-sm" data-track-combo="${id}"
    ${tracked ? 'disabled' : ''}
    onclick="trackVacationCombo(event,'${d.dest}','${d.depart}','${d.return}')">${tracked ? '✓ 已追蹤' : '＋ 追蹤'}</button>`;
}

function syncTrackButtons(root) {
  (root || document).querySelectorAll('[data-track-combo]').forEach(btn => {
    const tracked = _trackedIds.has(btn.dataset.trackCombo);
    btn.disabled = tracked;
    btn.textContent = tracked ? '✓ 已追蹤' : '＋ 追蹤';
  });
}

function hydrateTrackButtons(root) {
  ensureTrackedIds().then(() => syncTrackButtons(root));
}

async function trackVacationCombo(ev, dest, depart, ret) {
  ev.stopPropagation();
  const btn = ev.currentTarget;
  btn.disabled = true;
  btn.textContent = '追蹤中…';
  try {
    const res = await fetch(`${API}/api/flights`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        origin: CONFIG.home_origin, destination: dest, date: depart,
        return_date: ret, cabin: 'ECONOMY', board: '低價地圖',
      }),
    });
    // 409 = 已經在追蹤，直接視為成功。
    if (!res.ok && res.status !== 409) {
      const data = await res.json().catch(() => ({}));
      throw new Error(data.detail || res.statusText);
    }
    _trackedIds.add(comboFlightId(dest, depart, ret));
    syncTrackButtons(document);
    if (_trackedLoadedOnce) loadTracked();
  } catch (e) {
    btn.disabled = false;
    btn.textContent = '＋ 追蹤';
    toast(`加入追蹤失敗：${e.message}`, 'error');
  }
}

// ---- 追蹤看板的列表 ----
// 和掃描窗口的列表同一種呈現：一張可點欄位標題排序的表格（同樣的樣式、同樣的
// 三段式排序：遞增 → 遞減 → 回到預設）。差別只在欄位換成追蹤才有的資訊 ——
// 歷史低點、距低點幅度、前次變化、走勢、買點建議、目標價。
const TRACKED_COLUMNS = [
  { key: null,      label: '#',        th: 'padding:8px 0;text-align:right;width:36px' },
  { key: 'dest',    label: '目的地',    text: true, val: m => AIRPORT_NAMES[m.dest] || m.dest },
  { key: 'depart',  label: '出發',      text: true, val: m => m.date || '' },
  { key: 'return',  label: '回程',      text: true, val: m => m.returnDate || '' },
  { key: 'nights',  label: '天數',      val: m => m.nights },
  { key: 'current', label: '目前價',    val: m => m.current },
  { key: 'low',     label: '歷史低點',  val: m => m.min },
  { key: 'vsLow',   label: 'vs 低點',   val: m => trackedVsLowPct(m) },
  { key: 'delta',   label: '前次',      val: m => m.delta24 },
  { key: null,      label: '走勢',      th: 'padding:8px 12px;text-align:left' },
  { key: 'score',   label: '建議',      val: m => m.adviceScore },
  { key: 'target',  label: '目標價',    val: m => m.target },
  { key: 'airline', label: '航空',      text: true, val: m => m.airline || '' },
  { key: null,      label: '',          th: 'padding:8px 4px;text-align:left' },
];

let _trackedSort = { key: null, dir: 1 };   // key null = API 原序（出發日最早優先）
let _trackedMetrics = [];

function trackedVsLowPct(m) {
  if (m.current == null || m.min == null || m.min <= 0) return null;
  return (m.current - m.min) / m.min * 100;
}

// 三段式：遞增 → 遞減 → 回到預設，和掃描列表的 setDealSort 一致。
function setTrackedSort(key) {
  if (_trackedSort.key !== key) _trackedSort = { key, dir: 1 };
  else if (_trackedSort.dir === 1) _trackedSort = { key, dir: -1 };
  else _trackedSort = { key: null, dir: 1 };
  renderTrackedTable();
}

function trackedHeaderCells() {
  return TRACKED_COLUMNS.map(col => {
    const style = col.th || 'padding:8px 12px;text-align:left';
    if (!col.key) return `<th style="${style}">${col.label}</th>`;
    const active = _trackedSort.key === col.key;
    const arrow = active ? (_trackedSort.dir === 1 ? '▲' : '▼') : '⇅';
    const sortState = active ? (_trackedSort.dir === 1 ? 'ascending' : 'descending') : 'none';
    return `<th style="${style}" aria-sort="${sortState}">
      <button type="button" class="deal-sort-btn${active ? ' is-active' : ''}"
              onclick="setTrackedSort('${col.key}')" title="依${col.label}排序">
        ${col.label}<span class="deal-sort-arrow">${arrow}</span>
      </button>
    </th>`;
  }).join('');
}

function sortTrackedMetrics(metrics) {
  const col = TRACKED_COLUMNS.find(c => c.key && c.key === _trackedSort.key);
  if (!col) {
    // 預設照行程走：出發日最早的排前面。
    return metrics.slice().sort((a, b) =>
      String(a.date || '').localeCompare(String(b.date || '')) ||
      String(a.dest || '').localeCompare(String(b.dest || '')));
  }
  const dir = _trackedSort.dir;
  // 保留原索引當 tiebreak，同值的列才不會每次重排都跳動。
  return metrics.map((m, i) => ({ m, i })).sort((a, b) => {
    const av = col.val(a.m), bv = col.val(b.m);
    const aBlank = av == null || av === '', bBlank = bv == null || bv === '';
    if (aBlank || bBlank) return (aBlank && bBlank) ? a.i - b.i : (aBlank ? 1 : -1);
    const cmp = col.text ? String(av).localeCompare(String(bv), 'zh-TW') : av - bv;
    return cmp !== 0 ? cmp * dir : a.i - b.i;
  }).map(x => x.m);
}

function trackedVsLowCell(m) {
  const pct = trackedVsLowPct(m);
  if (pct == null) return '<span class="hist-cell-sub">—</span>';
  if (pct <= 0) return '<span class="hist-cell-main hist-low">▼ 歷史最低</span>';
  return `<span class="hist-cell-main ${pct <= 5 ? 'hist-good' : 'hist-high'}">+${pct.toFixed(1)}%</span>`;
}

function trackedDeltaCell(m) {
  if (m.delta24 == null) return '<span class="cmp-flat">—</span>';
  if (m.delta24 < 0) return `<span class="cmp-down">${fmt(m.delta24)}</span>`;
  if (m.delta24 > 0) return `<span class="cmp-up">+${fmt(m.delta24)}</span>`;
  return '<span class="cmp-flat">0</span>';
}

function trackedAdviceCell(m) {
  if (m.adviceScore == null) return '<span class="hist-cell-sub">—</span>';
  const map = { BUY_NOW: ['買進', 'var(--green)'], WATCH: ['觀察', 'var(--gold)'], WAIT: ['等待', 'var(--muted)'] };
  const [label, color] = map[m.adviceAction] || map.WAIT;
  return `<span style="color:${color};font-weight:600">${label}</span>`
       + `<span class="hist-cell-sub">${m.adviceScore} 分</span>`;
}

function trackedTargetCell(m) {
  if (m.target == null) return '<span class="hist-cell-sub">—</span>';
  const hit = m.current != null && m.current <= m.target;
  return `<span class="hist-cell-main ${hit ? 'hist-low' : ''}">${fmt(m.target)}</span>`
       + `<span class="hist-cell-sub">${hit ? '已達標' : '未達標'}</span>`;
}

function renderTrackedTable() {
  const el = document.getElementById('tracked-list');
  if (!el) return;

  if (!_trackedMetrics.length) {
    el.innerHTML = '<div class="empty">目前的分區篩選沒有符合的追蹤標的。</div>';
    return;
  }

  const rows = sortTrackedMetrics(_trackedMetrics).map((m, i) => `
    <tr onclick="openTrackedFromCombo('${m.id}')">
      <td style="color:var(--muted);text-align:right">${i + 1}</td>
      <td>
        <strong style="color:var(--gold2)">${AIRPORT_NAMES[m.dest] || m.dest}</strong>
        <span class="hist-cell-sub">${m.route}</span>
      </td>
      <td>${m.date || '—'}</td>
      <td>${m.returnDate || '—'}</td>
      <td style="color:var(--muted)">${m.nights == null ? '單程' : m.nights + '晚'}</td>
      <td onclick="event.stopPropagation()">${m.bookingUrl
        ? `<a href="${m.bookingUrl}" target="_blank" rel="noopener" style="font-weight:600;color:var(--green);text-decoration:none">${fmt(m.current)} ↗</a>`
        : `<span style="font-weight:600;color:var(--green)">${fmt(m.current)}</span>`}</td>
      <td style="color:var(--muted)">${fmt(m.min)}</td>
      <td>${trackedVsLowCell(m)}</td>
      <td>${trackedDeltaCell(m)}</td>
      <td><span class="tracked-spark" title="${m.samples} 筆記錄">${m.trend || '—'}</span></td>
      <td>${trackedAdviceCell(m)}</td>
      <td>${trackedTargetCell(m)}</td>
      <td style="font-size:11px;color:var(--muted)">${airlineLabel(m.airline)}</td>
      <td onclick="event.stopPropagation()">
        <button class="btn btn-danger btn-sm" onclick="removeTracked('${m.id}')">移除</button>
      </td>
    </tr>`).join('');

  const sortedCol = TRACKED_COLUMNS.find(c => c.key && c.key === _trackedSort.key);
  const note = sortedCol
    ? `依<strong>${sortedCol.label}</strong>${_trackedSort.dir === 1 ? '遞增' : '遞減'}排序 · 再點一次切換，第三次回到預設`
    : '點欄位標題可排序（預設為出發日最早優先）· 點任一列看完整歷史走勢與買點理由';

  el.innerHTML = `
    <div class="deals-sort-note">${note}</div>
    <div style="overflow-x:auto">
      <table style="width:100%;border-collapse:collapse;font-size:13px">
        <thead>
          <tr style="color:var(--muted);font-size:11px;text-transform:uppercase;letter-spacing:.07em;border-bottom:1px solid var(--border)">
            ${trackedHeaderCells()}
          </tr>
        </thead>
        <tbody>${rows}</tbody>
      </table>
    </div>`;
}

// 收到的已經是套過分區篩選的航班（見 renderBoardViews），不要在這裡再篩一次，
// 也不要覆寫 _trackedAllFlights —— 那是整個看板的原始資料。
function renderTracked(flights) {
  const el = document.getElementById('tracked-list');
  renderBoardSwitch();
  if (!flights.length) {
    document.getElementById('tracked-summary').innerHTML = '';
    el.innerHTML = _trackedAllFlights.length
      ? '<div class="empty">目前的分區篩選沒有符合的追蹤標的。</div>'
      : '<div class="empty">這個看板目前沒有追蹤標的。到日曆或列表點「＋ 追蹤」即可加入。</div>';
    return;
  }
  renderTrackedSummary(flights);

  // 抽屜要靠 id 找回原始資料。
  _flightIndex = {};
  flights.forEach(f => { _flightIndex[f.id] = f; });

  _trackedMetrics = flights.map(metricForFlight);
  renderTrackedTable();
}

// ---- Drawer ----
let _flightIndex = {};  // id → flight data, populated in renderTracked
let _drawerOffers = [];
let _drawerOfferFilter = 'all';
let _drawerOfferSort = 'price';

// ---- 我的追蹤 state ----
let _trackedBoard   = '聖殿節追蹤';
let _trackedAllFlights = [];
let _trackedBoardCounts = [];
let _loadTrackedAbort = null;
let _boardManageMode = false;
let _trackedLoadedOnce = false;  // 追蹤視角載入過，外部新增／移除追蹤才需要同步刷新

function inferBoard(f) {
  if (f.date === '2026-12-19' && f.return_date === '2027-01-03') return '聖殿節追蹤';
  if (f.return_date && f.date >= '2027-01-01' && f.date <= '2027-02-28') return '過年';
  return '全年';
}

function boardLabel(board) { return board; }

// 掃描窗口與追蹤看板在這裡是同一份清單：同一排、同樣式、同一個「管理」模式，
// 改名和刪除對兩者都適用。只有 badge 的單位不同（天數 vs 筆數），所以前面掛
// 一個很淡的 ◷/★ 讓那個數字讀得懂。
function scopeItems() {
  const windows = Object.entries(TREND_SCOPES).map(([key, cfg]) => ({
    key, kind: 'win', name: cfg.label, badge: `${cfg.days}天`,
    icon: '◷', deletable: !cfg.builtin,
  }));
  const boards = (_trackedBoardCounts.length
    ? _trackedBoardCounts
    : (_trackedAllFlights.length ? [{ board: _trackedBoard, count: _trackedAllFlights.length }] : [])
  ).filter(b => b.board !== '全部').map(({ board, count }) => ({
    key: 'board:' + board, kind: 'board', name: board, badge: String(count),
    icon: '★', deletable: true,
  }));
  return [...windows, ...boards];
}

function renderScopeItems() {
  const el = document.getElementById('scope-items');
  if (!el) return;
  const items = scopeItems();
  const esc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');

  if (_boardManageMode) {
    el.innerHTML = items.map(it => `
      <span class="board-manage-item">
        <span class="scope-kind">${it.icon}</span>
        <span class="board-manage-name" onclick="startRenameScope('${esc(it.key)}')"
              title="點一下改標題">${esc(it.name)}</span>
        <span class="board-count">${esc(it.badge)}</span>
        ${it.deletable
          ? `<button class="board-manage-del" onclick="deleteScope('${esc(it.key)}')" title="刪除">✕</button>`
          : `<span class="board-manage-del" style="opacity:.25;cursor:default" title="內建的滾動窗口不能刪除，但可以改標題">✕</span>`}
      </span>
    `).join('')
      + `<button class="btn btn-ghost btn-sm" onclick="promptNewWindow()">＋ 新增窗口</button>`
      + `<button class="btn btn-ghost btn-sm" onclick="promptNewBoard()">＋ 新看板</button>`
      + `<button class="btn btn-ghost btn-sm" onclick="toggleBoardManage()">完成</button>`;
    return;
  }

  if (!items.length) {
    el.innerHTML = '<span class="scope-label" style="text-transform:none">載入中…</span>';
    return;
  }
  el.innerHTML = items.map(it => `
    <button class="btn btn-ghost btn-sm${_trendScope === it.key ? ' active-view' : ''}"
            onclick="switchTrendScope('${esc(it.key)}')"><span class="scope-kind">${it.icon}</span>${esc(it.name)}<span class="scope-count">${esc(it.badge)}</span></button>
  `).join('')
    + `<button class="btn btn-ghost btn-sm" onclick="toggleBoardManage()" title="改標題或刪除">管理</button>`;
}

// 舊名保留成薄轉呼叫：renderTracked / loadBoardCounts 都還在叫它們。
function renderBoardScopes() { renderScopeItems(); }
function renderBoardSwitch() { renderScopeItems(); }

function toggleBoardManage() {
  _boardManageMode = !_boardManageMode;
  renderScopeItems();
}

// ---- 改標題：窗口和看板走各自的端點，但對使用者是同一個動作 ----
async function startRenameScope(key) {
  const isWin = isWindowScope(key);
  const current = isWin ? TREND_SCOPES[key]?.label : scopeBoardName(key);
  if (current == null) return;
  const name = await promptModal(`重新命名「${current}」`, {
    value: current,
    placeholder: '新名稱',
    detail: isWin ? '只改這個日期範圍捷徑的顯示名稱。' : '看板底下的追蹤記錄不受影響。',
  });
  if (!name || name === current) return;

  if (isWin) {
    const res = await fetch(`${API}/api/scan-windows/${encodeURIComponent(scopeWindowId(key))}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name }),
    });
    if (!res.ok) {
      toast((await res.json().catch(() => ({}))).detail || '改標題失敗', 'error');
      return;
    }
    toast(`已改名為「${name}」`, 'success');
    await loadScanWindows();
    _boardManageMode = false;
    renderScopeItems();
    if (_trendScope === key) switchTrendScope(key);   // 標題列跟著換
    return;
  }

  const oldName = scopeBoardName(key);
  const res = await fetch(`${API}/api/flight-boards/${encodeURIComponent(oldName)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ new_name: name }),
  });
  if (!res.ok) { toast('改標題失敗', 'error'); return; }
  toast(`已改名為「${name}」`, 'success');
  if (_trackedBoard === oldName) {
    _trackedBoard = name;
    _trendScope = 'board:' + name;
  }
  _boardManageMode = false;
  loadTracked();
}

// ---- 刪除：兩者語意不同，所以確認框把差別講白 ----
// 刪看板 → 連底下的追蹤記錄一起刪，救不回來。
// 刪窗口 → 只是拿掉一個看資料的鏡頭，掃描到的價格一列都不會少。
async function deleteScope(key) {
  if (isWindowScope(key)) {
    const cfg = TREND_SCOPES[key];
    if (!cfg) return;
    const ok = await confirmModal(
      `刪除掃描窗口「${cfg.label}」？`,
      `範圍 ${cfg._start} → ${cfg._end}。\n\n`
      + '只會移除這個日期範圍的捷徑，掃描到的價格資料一列都不會少 —— '
      + '其他窗口仍然讀得到同一批資料，之後也可以再開一個一樣的範圍。',
      { confirmLabel: '刪除窗口' },
    );
    if (!ok) return;
    const res = await fetch(`${API}/api/scan-windows/${encodeURIComponent(cfg.id)}`, { method: 'DELETE' });
    if (!res.ok) {
      toast((await res.json().catch(() => ({}))).detail || '刪除失敗', 'error');
      return;
    }
    toast(`已刪除窗口「${cfg.label}」`, 'success');
    await loadScanWindows();
    _boardManageMode = false;
    if (_trendScope === key) {
      const next = firstAvailableScope();
      if (next) { switchTrendScope(next); return; }
    }
    renderScopeItems();
    return;
  }

  const name = scopeBoardName(key);
  const count = _trackedBoardCounts.find(b => b.board === name)?.count ?? 0;
  // Unlike a window, this destroys data that cannot be re-fetched — Google
  // will not tell you what these fares were last March. Say so, with numbers.
  const ok = await confirmModal(
    `刪除追蹤看板「${name}」？`,
    count > 0
      ? `底下 ${count} 筆追蹤標的與它們累積的價格歷史會一起刪除。\n\n`
        + '價格歷史無法重新抓回來，此動作無法復原。'
      : '這個看板目前沒有任何追蹤記錄。',
    { confirmLabel: count > 0 ? `刪除看板與 ${count} 筆追蹤` : '刪除看板' },
  );
  if (!ok) return;
  const res = await fetch(`${API}/api/flight-boards/${encodeURIComponent(name)}`, { method: 'DELETE' });
  if (!res.ok) { toast('刪除失敗', 'error'); return; }
  toast(`已刪除看板「${name}」`, 'success');
  _boardManageMode = false;
  // 刪掉的正是目前在看的看板 → 退回第一個可用範圍，不要停在一個不存在的東西上。
  if (_trackedBoard === name) {
    const next = firstAvailableScope();
    if (next) { switchTrendScope(next); return; }
  }
  loadTracked();
}

// 舊名保留：新增追蹤表單等處還在叫。
function deleteBoard(name) { return deleteScope('board:' + name); }
function startRenameBoard(name) { return startRenameScope('board:' + name); }

// 新窗口：先問標題，日期用目前這個窗口的範圍當起點（多半是想在附近另開一段），
// 建好之後直接切過去並把日期編輯器打開，讓人馬上調。
async function promptNewWindow() {
  const name = await promptModal('新增掃描窗口', {
    placeholder: '例：2027 春節',
    detail: '窗口是一段日期範圍的捷徑，建立後可以直接調整起訖日。',
    confirmLabel: '建立',
  });
  if (!name) return;
  const base = TREND_SCOPES[_trendScope];
  const today = new Date();
  const fallbackStart = isoDate(new Date(today.getTime() + 86400000));
  const fallbackEnd = isoDate(new Date(today.getTime() + 15 * 86400000));
  const res = await fetch(`${API}/api/scan-windows`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      name,
      start: base?._start || fallbackStart,
      end: base?._end || fallbackEnd,
    }),
  });
  if (!res.ok) {
    toast((await res.json().catch(() => ({}))).detail || '建立失敗', 'error');
    return;
  }
  const created = await res.json();
  toast(`已建立窗口「${name}」`, 'success');
  await loadScanWindows();
  _boardManageMode = false;
  switchTrendScope('win:' + created.id);
}

async function promptNewBoard() {
  const trimmed = await promptModal('新增追蹤看板', {
    placeholder: '例：家族旅行',
    detail: '看板只是分組方式，加入追蹤時可以選要放進哪一個。',
    confirmLabel: '建立',
  });
  if (!trimmed) return;
  if (!_trackedBoardCounts.some(b => b.board === trimmed)) {
    const insertBefore = _trackedBoardCounts.findIndex(b => b.board === '全部');
    if (insertBefore >= 0) {
      _trackedBoardCounts.splice(insertBefore, 0, { board: trimmed, count: 0 });
    } else {
      _trackedBoardCounts.push({ board: trimmed, count: 0 });
    }
  }
  _trackedBoard = trimmed;
  _boardManageMode = false;
  renderBoardScopes();
  updateBoardSelector();
}

function updateBoardSelector() {
  const sel = document.getElementById('m-board');
  if (!sel) return;
  const boards = _trackedBoardCounts.filter(b => b.board !== '全部');
  // 表單就長在看板視角裡，預設一定要是「目前在看的這個看板」——
  // 否則在秋季賞楓底下按開始追蹤，會安靜地加到別人的看板去。
  // 「全部」不是真的看板，退回第一個真的。
  let current = isBoardScope() ? scopeBoardName() : (sel.value || _trackedBoard);
  if (current === '全部') current = boards[0]?.board || '全年';
  sel.innerHTML =
    boards.map(b => `<option value="${b.board}" ${b.board === current ? 'selected' : ''}>${b.board}</option>`).join('') +
    `<option value="__new__">＋ 新增版面…</option>`;
  onBoardSelectChange();
}

function onBoardSelectChange() {
  const sel = document.getElementById('m-board');
  const wrap = document.getElementById('m-board-custom-wrap');
  if (!sel || !wrap) return;
  wrap.style.display = sel.value === '__new__' ? '' : 'none';
}



// 抽屜目前開的是哪一筆 —— 住宿段在使用者按下「追蹤這間」「我訂了」之後要重畫自己。
let _drawerFlight = null;

async function openDrawer(f) {
  _drawerFlight = f;
  const backdrop = document.getElementById('drawer-backdrop');
  const drawer   = document.getElementById('detail-drawer');
  backdrop.classList.add('open');
  drawer.classList.add('open');
  document.getElementById('drawer-content').innerHTML = `
    <button class="drawer-close" onclick="closeDrawer()">✕</button>
    <div class="no-flights">載入完整歷史…</div>`;
  let fullFlight = f;
  try {
    const res = await fetch(`${API}/api/flights/${encodeURIComponent(f.id)}/history`);
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || res.statusText);
    fullFlight = data;
    _flightIndex[f.id] = data;
    const listIndex = _trackedAllFlights.findIndex(item => item.id === f.id);
    if (listIndex >= 0) _trackedAllFlights[listIndex] = data;
  } catch (_) {
    // The compact list payload still contains enough recent history to render.
  }
  renderDrawer(fullFlight);
  loadDrawerOffers(fullFlight.id);
}

function closeDrawer() {
  document.getElementById('drawer-backdrop').classList.remove('open');
  document.getElementById('detail-drawer').classList.remove('open');
}

document.addEventListener('keydown', e => { if (e.key === 'Escape') closeDrawer(); });

const drawerCharts = {};

function renderDrawer(f) {
  const cabinMap = { ECONOMY:'經濟艙', PREMIUM_ECONOMY:'豪華經濟', BUSINESS:'商務艙', FIRST:'頭等艙' };
  const el = document.getElementById('drawer-content');

  const points = (f.history || []).filter(h => h.best_price != null && h.best_price > 0);
  const analysis = f.analysis || {};
  const retLine = f.return_date ? `　回程 ${fmtDate(f.return_date)}` : '';
  const cur = points.at(-1);
  const minP = points.length ? Math.min(...points.map(p => p.best_price)) : null;
  const isLowest = cur && minP !== null && cur.best_price === minP;

  // Stats row
  let statsHtml = '<div class="no-flights">尚未有任何價格記錄，請先按「刷新所有價格」。</div>';
  if (points.length) {
    const maxP = Math.max(...points.map(p => p.best_price));
    const avg  = Math.round(points.reduce((s,p) => s + p.best_price, 0) / points.length);
    const pctFromMin = cur ? (((cur.best_price - minP) / minP) * 100).toFixed(1) : null;
    const badge = isLowest
      ? `<span class="tag hit" style="font-size:13px">▼ 目前是歷史最低價</span>`
      : `<span class="tag" style="font-size:13px">▲ 比最低多 ${fmt(cur.best_price - minP)}（+${pctFromMin}%）</span>`;

    statsHtml = `
      <div style="display:grid;grid-template-columns:1fr 1fr 1fr 1fr;gap:12px;margin-bottom:16px">
        ${statBox('目前最低', fmt(cur?.best_price))}
        ${statBox('歷史最低', fmt(minP))}
        ${statBox('歷史最高', fmt(maxP))}
        ${statBox('平均價格', fmt(avg))}
      </div>
      <div style="margin-bottom:16px">${badge}</div>
    `;
  }

  el.innerHTML = `
    <button class="drawer-close" onclick="closeDrawer()">✕</button>
    <div class="drawer-title">${airportName(f.origin)} → ${airportName(f.destination)}</div>
    <div class="drawer-meta">去程 ${fmtDate(f.date)}${retLine}　${cabinMap[f.cabin]||f.cabin}　共 ${points.length} 筆記錄　${adviceTag(analysis)}</div>
    <div class="drawer-meta">
      ${freshnessBadge(f.freshness)}
      <span style="margin-left:6px">${f.current_price?.provenance ? provenanceLine(f.current_price.provenance) : ''}</span>
    </div>
    <div class="drawer-meta">
      通知條件：${escapeHtml(f.alert_summary || '—')}
      <button class="btn btn-ghost btn-sm" onclick="openAlertEditor('${f.id}')">調整</button>
    </div>

    ${statsHtml}
    ${drawerAdviceBlock(f, analysis)}

    ${points.length >= 2 ? `
      <div class="drawer-section-title">價格走勢</div>
      <div class="drawer-chart-wrap"><canvas id="dw-chart" height="110"></canvas></div>
    ` : ''}

    <div class="drawer-section-title">每次記錄明細</div>
    ${renderHistoryTable(f)}

    <div class="drawer-section-head">
      <div class="drawer-section-title">最新市場航班</div>
      <div class="drawer-section-actions">
        <select class="sort-control" onchange="setOfferSort(this.value)">
          <option value="price" ${_drawerOfferSort === 'price' ? 'selected' : ''}>價格低到高</option>
          <option value="departure" ${_drawerOfferSort === 'departure' ? 'selected' : ''}>出發時間早到晚</option>
        </select>
        <div class="offer-filter">
          <button id="offer-filter-all" class="${_drawerOfferFilter === 'all' ? 'active' : ''}" onclick="setOfferFilter('all')">全部</button>
          <button id="offer-filter-direct" class="${_drawerOfferFilter === 'direct' ? 'active' : ''}" onclick="setOfferFilter('direct')">直達</button>
          <button id="offer-filter-transfer" class="${_drawerOfferFilter === 'transfer' ? 'active' : ''}" onclick="setOfferFilter('transfer')">轉機</button>
        </div>
      </div>
    </div>
    <div id="drawer-offers" class="no-flights">載入中...</div>

    <!-- 住宿：這趟行程的另一半成本。抽屜是使用者已經決定要細看某一條航線的地方，
         也是唯一一個「城市 + 入住 + 退房」三件事都確定的地方。 -->
    <div id="drawer-stay" class="drawer-stay"></div>
  `;

  if (points.length >= 2) renderDrawerChart(f);
  if (typeof loadDrawerStay === 'function') loadDrawerStay(f);
}

async function loadDrawerOffers(flightId) {
  const el = document.getElementById('drawer-offers');
  if (!el) return;
  _drawerOffers = [];
  el.innerHTML = '載入中...';
  try {
    const res = await fetch(`${API}/api/flights/${encodeURIComponent(flightId)}/offers?limit=10`);
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || res.statusText);
    const offers = data.offers || [];
    if (!offers.length) {
      el.innerHTML = '目前查不到可比較的航班。';
      return;
    }
    _drawerOffers = offers;
    renderFilteredOffers();
  } catch (e) {
    el.innerHTML = `載入失敗：${e.message}`;
  }
}

function setOfferFilter(filter) {
  _drawerOfferFilter = filter;
  renderFilteredOffers();
}

function setOfferSort(sortKey) {
  _drawerOfferSort = sortKey;
  renderFilteredOffers();
}

function offerDepartureMinutes(offer) {
  return flightDepartureMinutes(offer?.outbound);
}

function sortedOffers(offers) {
  const items = (offers || []).slice();
  if (_drawerOfferSort === 'departure') {
    return items.sort((a, b) =>
      offerDepartureMinutes(a) - offerDepartureMinutes(b) ||
      (a.price ?? Number.MAX_SAFE_INTEGER) - (b.price ?? Number.MAX_SAFE_INTEGER)
    );
  }
  return items.sort((a, b) =>
    (a.price ?? Number.MAX_SAFE_INTEGER) - (b.price ?? Number.MAX_SAFE_INTEGER) ||
    offerDepartureMinutes(a) - offerDepartureMinutes(b)
  );
}

function renderFilteredOffers() {
  document.querySelectorAll('.offer-filter button').forEach(btn => {
    btn.classList.toggle('active', btn.id === `offer-filter-${_drawerOfferFilter}`);
  });
  const el = document.getElementById('drawer-offers');
  if (!el) return;
  const offers = sortedOffers(_drawerOffers.filter(o => {
    if (_drawerOfferFilter === 'direct') return (o.stops || 0) === 0;
    if (_drawerOfferFilter === 'transfer') return (o.stops || 0) > 0;
    return true;
  }));
  if (!offers.length) {
    const label = _drawerOfferFilter === 'direct' ? '直達' : _drawerOfferFilter === 'transfer' ? '轉機' : '';
    el.innerHTML = `目前沒有${label}航班。`;
    return;
  }
  el.innerHTML = offers.map(renderOfferCard).join('');
}

function renderOfferCard(o) {
  const meta = `${fmtDuration(o.duration)} · ${o.stops ?? '—'} 次中轉`;
  const cacheNote = o.cached
    ? `<div class="drawer-offer-sub">${o.price_only ? '最近價格快照；班次待重新取得' : '已保存的航班快照'}${o.observed_at ? ` · ${new Date(o.observed_at).toLocaleString('zh-TW')}` : ''}</div>`
    : '';
  return `
    <div class="drawer-flight-card">
      <div class="drawer-offer-head">
        <div>
          ${airlineLabel(o.airline)}
          <div class="drawer-offer-sub">${meta}</div>
        </div>
        <div class="drawer-offer-price">
          <div class="p">${o.booking_url ? `<a href="${o.booking_url}" target="_blank" rel="noopener" style="color:inherit;text-decoration:none">${fmt(o.price)} ↗</a>` : fmt(o.price)}</div>
          <div class="dur">TWD</div>
        </div>
      </div>
      ${cacheNote}
      ${renderOfferBound('去程', o.outbound)}
      ${o.return ? renderOfferBound('回程', o.return) : ''}
      ${o.booking_url ? `<a href="${o.booking_url}" target="_blank" class="btn btn-ghost btn-sm">訂票</a>` : ''}
    </div>
  `;
}

function renderOfferBound(label, flight) {
  if (!flight) return '';
  const model = buildTimelineModel(flight);
  const legs = (model.legs || []).map(l => `
    <div class="timeline-leg">
      <span class="flight-no">${airlineLabel(l.airline)} ${l.flight_number || ''}</span>
      <span class="leg-route">${compactAirport(l.departure_airport)} → ${compactAirport(l.arrival_airport)}</span>
      <span>${l.departure_time} - ${l.arrival_time}</span>
    </div>
  `).join('');
  return `
    <div class="drawer-bound">
      <div class="drawer-bound-label">${label} · ${fmtDuration(flight.duration)} · ${flight.stops ?? 0} 次中轉</div>
      ${model.summary}
      ${model.timeline}
      <div class="timeline-leg-list">${legs || '<div class="no-flights">沒有航段明細</div>'}</div>
    </div>
  `;
}

function buildTimelineModel(flight) {
  const rawLegs = flight.legs || [];
  if (!rawLegs.length) {
    return {
      legs: [],
      summary: '',
      timeline: '<div class="no-flights">沒有航段明細</div>',
    };
  }

  let dayOffset = 0;
  let prevArrival = null;
  const legs = rawLegs.map(l => {
    let dep = timeToMinutes(l.departure_time) + dayOffset;
    if (prevArrival != null) {
      while (dep < prevArrival) dep += 1440;
    }
    let arr = timeToMinutes(l.arrival_time) + dayOffset;
    while (arr <= dep) arr += 1440;
    dayOffset = Math.floor(arr / 1440) * 1440;
    prevArrival = arr;
    return { ...l, depMin: dep, arrMin: arr };
  });

  const start = legs[0].depMin;
  const end = legs[legs.length - 1].arrMin;
  const span = Math.max(60, end - start);
  const pct = value => Math.max(0, Math.min(100, ((value - start) / span) * 100));

  const segments = [];
  legs.forEach((l, idx) => {
    segments.push(`<div class="timeline-segment" style="left:${pct(l.depMin)}%;width:${Math.max(2, pct(l.arrMin) - pct(l.depMin))}%"></div>`);
    const next = legs[idx + 1];
    if (next && next.depMin > l.arrMin) {
      segments.push(`<div class="timeline-segment layover" style="left:${pct(l.arrMin)}%;width:${Math.max(2, pct(next.depMin) - pct(l.arrMin))}%"></div>`);
    }
  });

  const nodes = [
    {
      min: legs[0].depMin,
      time: legs[0].departure_time,
      airport: legs[0].departure_airport,
      cls: 'first',
    },
    ...legs.map((l, idx) => ({
      min: l.arrMin,
      time: l.arrival_time,
      airport: l.arrival_airport,
      cls: idx === legs.length - 1 ? 'last' : '',
    })),
  ].map(n => `
    <div class="timeline-node ${n.cls}" style="left:${pct(n.min)}%">
      <div class="node-label">
        <div class="node-time">${n.time}${n.min >= 1440 ? '+1' : ''}</div>
        <div>${compactAirport(n.airport)}</div>
      </div>
    </div>
  `).join('');

  const first = legs[0];
  const last = legs[legs.length - 1];
  return {
    legs,
    summary: `
      <div class="timeline-summary">
        <strong>${first.departure_time}</strong>
        <div class="timeline-duration">${fmtDuration(end - start)}</div>
        <strong>${last.arrival_time}${last.arrMin >= 1440 ? '+1' : ''}</strong>
      </div>
    `,
    timeline: `
      <div class="offer-timeline">
        <div class="timeline-rail"></div>
        ${segments.join('')}
        ${nodes}
      </div>
    `,
  };
}

function timeToMinutes(t) {
  const [hh, mm] = String(t || '00:00').split(':').map(Number);
  return (hh || 0) * 60 + (mm || 0);
}

function compactAirport(name) {
  return String(name || '')
    .replace(/\s+International Airport$/i, '')
    .replace(/\s+Airport$/i, '')
    .replace(/^Taiwan Taoyuan$/i, '桃園')
    .replace(/^Jeju$/i, '濟州')
    .replace(/^Seoul Incheon$/i, '仁川');
}

/* Where this number came from: source, capture time, currency and the FX rate
 * actually used. The old drawer showed a bare TWD figure whether it was a live
 * quote or a six-month-old JPY fare re-converted at today's rate. */
function provenanceLine(p) {
  const bits = [];
  if (p.raw_currency && p.raw_currency !== 'TWD' && p.raw_price != null) {
    const rate = p.fx_rate ? `＠${Number(p.fx_rate).toFixed(4)}` : '';
    bits.push(`原始 ${Number(p.raw_price).toLocaleString()} ${p.raw_currency}${rate}`);
  }
  const sources = {
    live_search: '即時搜尋', daily_check: '每日排程', scan: '全年掃描',
    manual_refresh: '手動刷新', legacy: '早期記錄',
  };
  bits.push(sources[p.source] || p.source || '未知來源');
  bits.push(p.age_text);
  if (p.fx_source === 'fallback') bits.push('匯率為內建備援值');
  if (p.fx_source === 'stale') bits.push('匯率已過期');
  return bits.join(' · ');
}

/* The verdict plus the evidence behind it. A bare "BUY_NOW · 72" is something
 * you either believe or don't; the sentence and the counts make it checkable. */
function drawerAdviceBlock(f, analysis) {
  if (!analysis || !analysis.action) return '';
  const summary = analysis.summary
    ? `<p style="font-size:14px;line-height:1.75;margin:0 0 8px">${escapeHtml(analysis.summary)}</p>` : '';
  const evidence = typeof evidenceStrip === 'function'
    ? evidenceStrip(analysis.evidence, analysis.confidence) : '';
  const reasons = analysis.reasons?.length
    ? `<div style="font-size:13px;color:var(--muted);line-height:1.7">
         ${analysis.reasons.map(r => `• ${escapeHtml(r)}`).join('<br>')}
       </div>` : '';
  return `
    <div class="drawer-section-title">建議與根據</div>
    ${summary}${evidence}${reasons}`;
}

function adviceTag(analysis) {
  if (!analysis?.action) return '';
  const map = {
    BUY_NOW: { label: '建議購買', color: 'var(--green)', bg: 'rgba(82,196,122,0.12)' },
    WATCH:   { label: '持續觀望', color: 'var(--gold)',  bg: 'rgba(201,168,76,0.12)' },
    WAIT:    { label: '等待時機', color: 'var(--muted)', bg: 'var(--faint)' },
  };
  const s = map[analysis.action] || map.WAIT;
  const conf = { HIGH:'高', MEDIUM:'中', LOW:'低' }[analysis.confidence] || '';
  return `<span style="display:inline-block;background:${s.bg};color:${s.color};border-radius:5px;padding:2px 9px;font-size:12px;font-weight:500">${s.label}　信心度：${conf}　(${analysis.score}/100)</span>`;
}

function statBox(label, value) {
  return `<div style="background:var(--card);border:1px solid var(--border);border-radius:8px;padding:10px 14px">
    <div style="font-size:11px;color:var(--muted);letter-spacing:.06em;text-transform:uppercase;margin-bottom:4px">${label}</div>
    <div style="font-family:'Fira Sans',serif;font-size:20px;color:var(--gold2)">${value}</div>
  </div>`;
}

function renderHistoryTable(f) {
  const points = (f.history || []).filter(h => h.best_price != null && h.best_price > 0).slice().reverse();
  if (!points.length) return '<div class="no-flights">尚無價格記錄</div>';
  const minP = Math.min(...points.map(p => p.best_price));
  const rows = points.map(p => {
    const isBest = p.best_price === minP;
    return `
      <tr class="${isBest ? 'best' : ''}">
        <td>${new Date(p.timestamp).toLocaleDateString('zh-TW', {month:'short', day:'numeric', hour:'2-digit', minute:'2-digit'})}</td>
        <td>${airlineLabel(p.airline)}</td>
        <td class="p-cell">${fmt(p.best_price)}${isBest ? ' ◀ 最低' : ''}</td>
        <td>${p.booking_url ? `<a href="${p.booking_url}" target="_blank" class="btn btn-ghost btn-sm">訂票</a>` : '—'}</td>
      </tr>
    `;
  }).join('');
  return `
    <table class="history-table">
      <thead><tr><th>時間</th><th>航空公司</th><th>最低票價</th><th>操作</th></tr></thead>
      <tbody>${rows}</tbody>
    </table>
  `;
}

function renderDrawerChart(f) {
  const points = (f.history || []).filter(h => h.best_price != null && h.best_price > 0);
  if (points.length < 2) return;
  const canvas = document.getElementById('dw-chart');
  if (!canvas) return;
  if (drawerCharts['dw']) drawerCharts['dw'].destroy();
  const minP = Math.min(...points.map(p => p.best_price));
  const maxP = Math.max(...points.map(p => p.best_price));
  const prices = points.map(p => p.best_price);
  const rawPadding = Math.max(1000, Math.round((maxP - minP) * 0.18));
  const padding = Math.min(rawPadding, Math.round(minP * 0.25));
  drawerCharts['dw'] = new Chart(canvas, {
    type: 'line',
    data: {
      labels: points.map(p => new Date(p.timestamp).toLocaleDateString('zh-TW', {month:'short', day:'numeric'})),
      datasets: [{
        data: prices,
        borderColor: '#C9A84C',
        backgroundColor: 'rgba(201,168,76,0.07)',
        borderWidth: 2,
        pointRadius: prices.map(p => p === minP ? 6 : 3),
        pointBackgroundColor: prices.map(p => p === minP ? '#52C47A' : '#E8C97A'),
        fill: true, tension: 0.3,
      }],
    },
    options: {
      responsive: true,
      plugins: {
        legend: { display: false },
        tooltip: {
          callbacks: {
            label: ctx => ctx.parsed.y > 0 ? fmt(ctx.parsed.y) : '無有效價格',
          },
        },
      },
      scales: {
        x: { grid: { color: chartGrid() }, ticks: { color: chartMuted(), font: { size: 11 } } },
        y: {
          beginAtZero: false,
          min: Math.max(1, minP - padding),
          max: maxP + padding,
          grid: { color: chartGrid() },
          ticks: { color: chartMuted(), font: { size: 11 }, callback: v => fmt(v) },
        },
      },
    },
  });
}

/* Removing a tracked route deletes its whole price history with it, and that
 * history cannot be re-fetched. A one-click undo is cheaper than a
 * confirmation nobody reads: the DELETE is deferred until the toast expires,
 * so 「按錯了」 costs one click instead of a year of observations.
 *
 * The row disappears immediately either way — an undo that leaves the UI
 * unchanged for eight seconds does not read as "done, but reversible". */
const _pendingRemovals = new Map();

async function removeTracked(id) {
  const flight = _flightIndex[id] || _trackedAllFlights.find(f => f.id === id);
  const label = flight
    ? `${airportName(flight.origin)} → ${airportName(flight.destination)} ${flight.date}`
    : id;
  const samples = flight?.history_count ?? 0;

  _pendingRemovals.set(id, true);
  _trackedAllFlights = _trackedAllFlights.filter(f => f.id !== id);
  applyBoardData(_trackedAllFlights);
  closeDrawer();

  undoToast(
    `已移除 ${label}${samples ? `（含 ${samples} 筆價格記錄）` : ''}`,
    () => { _pendingRemovals.delete(id); loadTracked(); },
    {
      onExpire: async () => {
        if (!_pendingRemovals.get(id)) return;   // undone in time
        _pendingRemovals.delete(id);
        try {
          const res = await fetch(`${API}/api/flights/${encodeURIComponent(id)}`, { method: 'DELETE' });
          if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || '刪除失敗');
          _trackedIds.delete(id);
          syncTrackButtons(document);
          loadTracked();
        } catch (e) {
          toast(`移除失敗：${e.message}`, 'error');
          loadTracked();   // put the row back — it was never actually deleted
        }
      },
    },
  );
}

/* Hands off to the background queue (see jobs.js) instead of holding the page
 * open for one Google Flights round-trip per tracked route. */
async function checkPrices() {
  inlineError('tracked-notice', '');
  const board = isBoardScope() ? scopeBoardName() : null;
  await startRefresh(board);
}

function prefillTrack(origin, dest, date, ret, cabin) {
  document.getElementById('m-origin').value = origin;
  document.getElementById('m-dest').value = dest;
  document.getElementById('m-date').value = date;
  document.getElementById('m-return').value = ret;
  document.getElementById('m-cabin').value = cabin;
  syncDateRangePairs();   // 帶入的去程日要立刻變成回程日的下界
  activateNav('tracking');
  // 新增表單住在追蹤清單視角裡，先切到一個看板才看得到。
  if (!isBoardScope()) {
    const first = _trackedBoardCounts.find(b => b.board !== '全部');
    if (first) switchTrendScope('board:' + first.board);
  }
  switchView('table');
}

async function doTrack() {
  const origin = document.getElementById('m-origin').value.trim().toUpperCase();
  const dest   = document.getElementById('m-dest').value.trim().toUpperCase();
  const date   = document.getElementById('m-date').value;
  const ret    = document.getElementById('m-return').value;
  const cabin  = document.getElementById('m-cabin').value;
  const target = document.getElementById('m-target').value;

  const boardSel = document.getElementById('m-board');
  let board = boardSel?.value === '__new__'
    ? (document.getElementById('m-board-custom').value.trim() || '全年')
    : (boardSel?.value || (_trackedBoard === '全部' ? '全年' : _trackedBoard));

  if (!origin || !dest || !date) {
    inlineError('modal-notice', '請填寫出發地、目的地和日期');
    return;
  }

  inlineError('modal-notice', '');
  setLoading('btn-add', true);

  try {
    const res = await fetch(`${API}/api/flights`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        origin, destination: dest, date,
        return_date: ret || null, cabin,
        target_price: target ? parseFloat(target) : null,
        board,
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || res.statusText);
    // 「已新增追蹤：TPE-NRT-…」 answered none of the questions you actually have.
    // announceTracked says when it first checks, what will notify you, and
    // offers the way to change that.
    inlineError('modal-notice', '');
    announceTracked(data);
    _trackedIds.add(data.id);
    syncTrackButtons(document);
    loadTracked();
  } catch(e) {
    inlineError('modal-notice', e.message);
  } finally {
    setLoading('btn-add', false);
  }
}

// Set default search date to tomorrow
const tomorrow = new Date();
tomorrow.setDate(tomorrow.getDate() + 1);
document.getElementById('s-date').value = tomorrow.toISOString().split('T')[0];
syncDateRangePairs();   // core.js 早一步跑完登記，這裡的預設值要回頭補下界

// Load exchange rates on startup
