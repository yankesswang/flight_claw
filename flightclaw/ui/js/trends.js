// ---- Trends tab ----
// Two scan schedules feed this tab: the 03:00 Lunar New Year window scan and
// the 04:30 rolling-year scan. Both land in the same table and /api/vacations
// takes start/end, so the scope switcher only has to swap the date range —
// the calendar/chart/table all render from meta.months.
const isoDate = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
const shortDate = (iso) => `${Number(iso.slice(5, 7))}/${Number(iso.slice(8, 10))}`;

// A custom range spanning years of months would build an unusable month
// dropdown and query far more scan rows than the tab can chart.
const TREND_RANGE_MAX_DAYS = 400;

// 掃描窗口以前是寫死在這裡的三個常數，所以改不了標題也刪不掉，而旁邊的追蹤
// 看板兩樣都能做 —— 同一排東西兩套規則。窗口改存 DB（/api/scan-windows）之後
// 這裡變成執行期註冊表：key 用 'win:<id>'，和看板的 'board:<名稱>' 同一種形狀，
// 所以下游那些 TREND_SCOPES[_trendScope].range() 的呼叫全都不用動。
let TREND_SCOPES = {};
let _scanWindows = [];

function buildTrendScopes(windows) {
  const map = {};
  for (const w of windows) {
    map['win:' + w.id] = {
      id: w.id,
      label: w.name,
      kind: w.kind,               // 'fixed' | 'rolling'
      builtin: !!w.builtin,       // 滾動全年窗口：可改名、不可刪
      days: w.days,
      eyebrow: w.kind === 'rolling' ? 'ROLLING YEAR SCAN' : 'WINDOW SCAN',
      title: w.name,
      copy: w.copy,
      allMonthsLabel: w.kind === 'rolling' ? '全年' : '整個區間',
      // 固定窗口的起訖日可以就地編輯，所以存成可寫欄位；改完 PATCH 回 DB。
      _start: w.start,
      _end: w.end,
      rangeLabel() { return `${shortDate(this._start)}-${shortDate(this._end)}`; },
      range() { return { start: this._start, end: this._end }; },
    };
  }
  return map;
}

async function loadScanWindows(signal) {
  const res = await fetch(`${API}/api/scan-windows`, { signal });
  const data = await res.json();
  if (!res.ok) throw new Error(data.detail || res.statusText);
  _scanWindows = data;
  TREND_SCOPES = buildTrendScopes(data);
  return data;
}

// scope 有兩種：掃描窗口 'win:<id>' 與追蹤看板 'board:<看板名>'。
let _trendScope = null;
/* Copy under the title when a tracking board is selected.
 *
 * This was referenced by switchTrendScope but never declared, so every switch
 * to a board threw a ReferenceError right after setting the title — abandoning
 * the rest of the branch, which is why the board's destination filter sat on
 * 「載入中…」 and the calendar kept rendering the previous scan window's data.
 * It went unnoticed because nothing caught the error. */
const BOARD_SCOPE_COPY = '這個看板裡自己加入追蹤的航班。價格來自每天的追蹤刷新，'
  + '日曆、世界地圖、趨勢圖與列表都只看這批航班。';

function isBoardScope(s) { return String(s ?? _trendScope).startsWith('board:'); }
function scopeBoardName(s) { return String(s ?? _trendScope).slice(6); }
function isWindowScope(s) { return String(s ?? _trendScope).startsWith('win:'); }
function scopeWindowId(s) { return String(s ?? _trendScope).slice(4); }

// 目前這批 scope 裡第一個可用的（刪掉正在看的那個之後要退回某處）。
function firstAvailableScope() {
  const win = Object.keys(TREND_SCOPES)[0];
  if (win) return win;
  const board = _trackedBoardCounts.find(b => b.board !== '全部');
  return board ? 'board:' + board.board : null;
}

// Read the two date inputs, returning null (plus an inline reason) when they
// do not yet describe a usable window.
function readTrendRangeInputs() {
  const start = document.getElementById('tr-start')?.value || '';
  const end = document.getElementById('tr-end')?.value || '';
  if (!start || !end) return { error: '請同時填寫起始與結束日期。' };
  if (end < start) return { error: '結束日期不能早於起始日期。' };
  const days = Math.round((new Date(end) - new Date(start)) / 86400000) + 1;
  if (days > TREND_RANGE_MAX_DAYS) {
    return { error: `區間最長 ${TREND_RANGE_MAX_DAYS} 天，目前選了 ${days} 天。` };
  }
  return { start, end, days };
}

function setTrendRangeHint(text, invalid) {
  const hint = document.getElementById('tr-range-hint');
  if (hint) hint.textContent = text;
  ['tr-start', 'tr-end'].forEach(id =>
    document.getElementById(id)?.classList.toggle('trend-range-invalid', !!invalid));
}

function onTrendRangeInput() {
  const startEl = document.getElementById('tr-start');
  const endEl = document.getElementById('tr-end');
  if (startEl && endEl) endEl.min = startEl.value || '';
  const parsed = readTrendRangeInputs();
  if (parsed.error) {
    setTrendRangeHint(parsed.error, true);
    return;
  }
  setTrendRangeHint(`共 ${parsed.days} 天：${parsed.start} → ${parsed.end}`, false);

  // 編輯器只在固定窗口下顯示，所以這裡改的一定是「目前這個窗口」的日期。
  // 就地更新後重查（保留使用者設好的目的地／價格篩選），再把新範圍存回 DB。
  const cfg = TREND_SCOPES[_trendScope];
  if (!cfg || cfg.kind !== 'fixed') return;
  cfg._start = parsed.start;
  cfg._end = parsed.end;
  cfg.days = parsed.days;
  document.getElementById('trends-range').textContent = cfg.rangeLabel();
  rebuildTrendMonthOptions(_trendScope);
  loadTrends();
  saveWindowRange(cfg);
}

// 存檔失敗不該把畫面回捲（使用者看到的資料是對的），但要講出來，
// 否則重整之後日期悄悄變回舊的會像是自己記錯。
async function saveWindowRange(cfg) {
  try {
    const res = await fetch(`${API}/api/scan-windows/${encodeURIComponent(cfg.id)}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ start: cfg._start, end: cfg._end }),
    });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || res.statusText);
    renderScopeItems();   // badge 的天數跟著更新
  } catch (e) {
    notice('trends-notice', `日期已套用，但沒能存回「${cfg.label}」：${e.message}`);
  }
}

function shiftTrendRange(days) {
  const shift = (iso) => { const d = new Date(iso); d.setDate(d.getDate() + days); return isoDate(d); };
  const cfg = TREND_SCOPES[_trendScope];
  if (!cfg || cfg.kind !== 'fixed') return;
  document.getElementById('tr-start').value = shift(cfg._start);
  document.getElementById('tr-end').value = shift(cfg._end);
  onTrendRangeInput();
}

let _trendCharts = [];
function destroyTrendCharts() {
  _trendCharts.forEach(c => c.destroy());
  _trendCharts = [];
}
let _currentDeals = [];
let _currentTableDeals = [];
// 地圖同時吃 top_deals 與 monthly_summary，成本模式切換時兩份都要重算。
let _currentMonthly = [];
let _trendsMonths = ['2027-01', '2027-02'];
let _trendDestinations = [];
let _trendDestinationLabels = {};
let _trendDestinationGroups = new Map();
let _trendSelectedDests = new Set();

let _trendView = 'cal';

// 「列表」兩邊都是同一種可排序表格，只是欄位不同（掃描是行程組合，看板是追蹤
// 標的加上目標價／歷史低點／買點建議），所以名字一律叫「列表」——
// 之前叫「追蹤清單」會讓人以為列表視角不見了。容器仍要跟著 scope 換。
function updateViewLabels() {
  if (_trendView === 'table') switchView('table');
}

function switchView(v) {
  _trendView = v;
  const board = isBoardScope();
  ['cal','map','chart','table'].forEach(name => {
    const show = name === v && !(name === 'table' && board);
    document.getElementById('view-' + name + '-content').style.display = show ? '' : 'none';
    document.getElementById('view-' + name).classList.toggle('active-view', name === v);
  });
  document.getElementById('view-track-content').style.display =
    (v === 'table' && board) ? '' : 'none';
  if (v === 'cal' && _currentDeals.length) renderCalendar(_currentDeals, _trendsMonths);
  // 地圖的尺寸換算要量 SVG 的實際寬度，藏著的時候量到 0，所以顯示後才畫。
  if (v === 'map') renderWorldMap();
}



function scopeMonths(scope) {
  const { start, end } = TREND_SCOPES[scope].range();
  const cursor = new Date(`${start.slice(0, 7)}-01T00:00:00`);
  const last = end.slice(0, 7);
  const months = [];
  while (true) {
    const ym = `${cursor.getFullYear()}-${String(cursor.getMonth() + 1).padStart(2, '0')}`;
    months.push(ym);
    if (ym >= last) break;
    cursor.setMonth(cursor.getMonth() + 1);
  }
  return months;
}

function rebuildTrendMonthOptions(scope) {
  const sel = document.getElementById('tr-month');
  const opts = [`<option value="">${TREND_SCOPES[scope].allMonthsLabel}</option>`];
  for (const ym of scopeMonths(scope)) {
    const [y, m] = ym.split('-');
    opts.push(`<option value="${ym}">${y} 年 ${Number(m)} 月</option>`);
  }
  sel.innerHTML = opts.join('');
  sel.value = '';
}

function switchTrendScope(scope) {
  // Keep the primary nav in sync: a scope picked from inside the page still
  // decides whether you are looking at 我的追蹤 or 假期探索.
  if (typeof rememberScope === 'function') rememberScope(scope);
  const board = isBoardScope(scope);
  if (!board && !TREND_SCOPES[scope]) return;
  _trendScope = scope;

  renderScopeItems();
  // 趨勢篩選只對掃描資料有意義。日期編輯器現在對「每個固定窗口」都開 ——
  // 以前只有那個不能存檔的「自訂區間」有，所以調整範圍等於丟掉上一次的設定。
  document.getElementById('trend-scan-controls').style.display = board ? 'none' : '';
  document.getElementById('trend-custom-range').style.display =
    (!board && TREND_SCOPES[scope]?.kind === 'fixed') ? '' : 'none';
  updateViewLabels();

  if (board) {
    _trackedBoard = scopeBoardName(scope);
    document.getElementById('trends-eyebrow').textContent = 'WATCHLIST';
    document.getElementById('trends-title').textContent = _trackedBoard;
    document.getElementById('trends-copy').textContent = BOARD_SCOPE_COPY;
    notice('trends-notice', '');
    document.getElementById('trends-calendar').innerHTML =
      '<div class="fare-cal-loading"><span class="spinner"></span>正在整理這個看板的追蹤價格…</div>';
    document.getElementById('tracked-list').innerHTML =
      '<div class="empty" style="padding:32px 0"><span class="spinner"></span></div>';
    setMapNotice('正在整理這個看板的追蹤價格…');
    updateBoardSelector();   // 新增表單的「加入版面」跟著這個看板走
    loadTracked({ skipBoardCounts: true });
    return;
  }

  const cfg = TREND_SCOPES[scope];
  document.getElementById('trends-eyebrow').textContent = cfg.eyebrow;
  document.getElementById('trends-title').textContent = cfg.title;
  document.getElementById('trends-copy').textContent = cfg.copy;
  document.getElementById('trends-stat3-k').textContent = 'Trips';
  document.getElementById('trends-stat3-v').textContent = '3-16N';
  document.getElementById('chart-monthly-wrap').style.display = '';
  document.getElementById('chart-title').textContent = '行程價格走勢（TWD）';

  // 日期輸入永遠反映「現在選的這個窗口」，不是上次隨手打的值 —— 切窗口再切回來
  // 應該看到自己存的範圍。
  if (cfg.kind === 'fixed') {
    document.getElementById('tr-start').value = cfg._start;
    const endEl = document.getElementById('tr-end');
    endEl.value = cfg._end;
    // 直接寫 .value 不會觸發 onTrendRangeInput()，下界要自己補上，
    // 否則切完窗口的第一次點日曆還選得到起始日之前的日子。
    endEl.min = cfg._start;
    setTrendRangeHint(`共 ${cfg.days} 天：${cfg._start} → ${cfg._end}`, false);
  }
  document.getElementById('trends-range').textContent = cfg.rangeLabel();

  rebuildTrendMonthOptions(scope);
  // The two scopes cover different destinations (a route can be scanned for
  // the year but blank over the LNY window), so let the picker reseed.
  _trendDestinations = [];
  _trendSelectedDests = new Set();
  // Clear the price filter in place: clearTrendPriceRange() schedules its own
  // loadTrends, which would fire a second full-year query for nothing.
  clearTimeout(_trendPriceTimer);
  document.getElementById('tr-min-price').value = '';
  document.getElementById('tr-max-price').value = '';
  updateTrendPriceHint(readTrendPriceRange());
  // 日期篩選同理：新 scope 的窗口不一樣，舊的起訖日留著只會查到空的。
  document.getElementById('tr-date-start').value = '';
  document.getElementById('tr-date-end').value = '';
  syncTrendDateBounds();
  updateTrendDateHint();
  loadTrends();
}

function updateTrendDestinationOptions(chartData, labels) {
  const destinations = Object.keys(chartData || {}).filter(code =>
    Object.values(chartData[code] || {}).some(price => price != null && price > 0)
  );

  destinations.sort((a, b) => {
    const continentDiff = CONTINENT_ORDER.indexOf(getContinent(a)) - CONTINENT_ORDER.indexOf(getContinent(b));
    if (continentDiff) return continentDiff;
    const regionDiff = getRegion(a).order - getRegion(b).order;
    return regionDiff || (labels[a] || a).localeCompare(labels[b] || b, 'zh-TW');
  });
  _trendDestinations = destinations;
  _trendDestinationLabels = labels || {};
  // 兩層分組：外層是洲別（東北亞全選一次就是整個東北亞，不會散成一堆平行小卡），
  // 內層才是 getRegion() 的細分類（日本 北海道／東北…／韓國），只在卡片內當子標題
  // 分段用。destinations 已經照 continent+region 排序好，依序塞進巢狀 Map 就會自動
  // 維持正確順序。
  _trendDestinationGroups = new Map();
  destinations.forEach(code => {
    const continent = getContinent(code);
    const region = getRegion(code).label;
    if (!_trendDestinationGroups.has(continent)) _trendDestinationGroups.set(continent, new Map());
    const sub = _trendDestinationGroups.get(continent);
    if (!sub.has(region)) sub.set(region, []);
    sub.get(region).push(code);
  });
  _trendSelectedDests = new Set(destinations);
  renderTrendDestinationPicker();
}

function renderTrendDestinationPicker() {
  const container = document.getElementById('tr-dest-options');
  const summary = document.getElementById('tr-dest-summary');
  const selectedCount = _trendSelectedDests.size;
  const total = _trendDestinations.length;

  if (!total) {
    summary.textContent = '目前沒有可選目的地';
    container.innerHTML = '<div style="padding:8px;color:var(--muted)">目前沒有春節價格資料</div>';
    return;
  }

  if (selectedCount === total) summary.textContent = `全部目的地（${total}）`;
  else if (selectedCount === 0) summary.textContent = '尚未選擇目的地';
  else summary.textContent = `已選 ${selectedCount} / ${total} 個目的地`;

  let html = `
    <label class="trend-picker-all">
      <input type="checkbox" data-trend-all>
      <span>全選所有洲別與目的地</span>
    </label>
    <div class="trend-picker-regions">`;
  _trendDestinationGroups.forEach((subGroups, continent) => {
    const codes = [...subGroups.values()].flat();
    const selectedInRegion = codes.filter(code => _trendSelectedDests.has(code)).length;
    // 洲別底下只有一種細分類（例如大洋洲就只有大洋洲自己）時，子標題跟卡片標題
    // 重複沒有意義，直接省略、退回單一平鋪清單。
    const showSubheads = subGroups.size > 1;
    html += `
      <div class="trend-picker-region">
        <label class="trend-picker-region-head">
          <input type="checkbox" data-trend-region="${continent}">
          <span>${continent}全選</span>
          <span class="trend-picker-region-count">${selectedInRegion}/${codes.length}</span>
        </label>
        ${[...subGroups.entries()].map(([subLabel, subCodes]) => {
          const selectedInSub = subCodes.filter(code => _trendSelectedDests.has(code)).length;
          return `
          <div class="trend-picker-subregion${showSubheads ? ' trend-picker-subregion--boxed' : ''}">
            ${showSubheads ? `
              <label class="trend-picker-subregion-head">
                <input type="checkbox" data-trend-subregion="${continent}::${subLabel}">
                <span>${subLabel}</span>
                <span class="trend-picker-region-count">${selectedInSub}/${subCodes.length}</span>
              </label>` : ''}
            <div class="trend-picker-dests">
              ${subCodes.map(code => `
                <label class="trend-picker-dest" title="${_trendDestinationLabels[code] || code}（${code}）">
                  <input type="checkbox" data-trend-dest="${code}" ${_trendSelectedDests.has(code) ? 'checked' : ''}>
                  <span>${_trendDestinationLabels[code] || AIRPORT_NAMES[code] || code}（${code}）</span>
                </label>`).join('')}
            </div>
          </div>`;
        }).join('')}
      </div>`;
  });
  html += `</div>
    <div class="trend-picker-footer">
      <span class="trend-picker-footer-count">已選 ${selectedCount} / ${total} 個目的地</span>
      <button type="button" class="trend-picker-done" data-trend-done>完成</button>
    </div>`;
  container.innerHTML = html;

  container.querySelector('[data-trend-done]').addEventListener('click', () => {
    document.getElementById('tr-dest-picker').removeAttribute('open');
  });

  const allCheckbox = container.querySelector('[data-trend-all]');
  allCheckbox.checked = selectedCount === total;
  allCheckbox.indeterminate = selectedCount > 0 && selectedCount < total;
  allCheckbox.addEventListener('change', () => {
    _trendSelectedDests = allCheckbox.checked ? new Set(_trendDestinations) : new Set();
    renderTrendDestinationPicker();
    loadTrends();
  });

  container.querySelectorAll('[data-trend-region]').forEach(checkbox => {
    const subGroups = _trendDestinationGroups.get(checkbox.dataset.trendRegion);
    const codes = subGroups ? [...subGroups.values()].flat() : [];
    const count = codes.filter(code => _trendSelectedDests.has(code)).length;
    checkbox.checked = count === codes.length;
    checkbox.indeterminate = count > 0 && count < codes.length;
    checkbox.addEventListener('change', () => {
      codes.forEach(code => checkbox.checked
        ? _trendSelectedDests.add(code)
        : _trendSelectedDests.delete(code));
      renderTrendDestinationPicker();
      loadTrends();
    });
  });

  container.querySelectorAll('[data-trend-subregion]').forEach(checkbox => {
    const [continent, subLabel] = checkbox.dataset.trendSubregion.split('::');
    const codes = _trendDestinationGroups.get(continent)?.get(subLabel) || [];
    const count = codes.filter(code => _trendSelectedDests.has(code)).length;
    checkbox.checked = count === codes.length;
    checkbox.indeterminate = count > 0 && count < codes.length;
    checkbox.addEventListener('change', () => {
      codes.forEach(code => checkbox.checked
        ? _trendSelectedDests.add(code)
        : _trendSelectedDests.delete(code));
      renderTrendDestinationPicker();
      loadTrends();
    });
  });

  container.querySelectorAll('[data-trend-dest]').forEach(checkbox => {
    checkbox.addEventListener('change', () => {
      if (checkbox.checked) _trendSelectedDests.add(checkbox.dataset.trendDest);
      else _trendSelectedDests.delete(checkbox.dataset.trendDest);
      renderTrendDestinationPicker();
      loadTrends();
    });
  });
}

const DEST_PICKER_IDS = ['tr-dest-picker'];

document.addEventListener('click', event => {
  DEST_PICKER_IDS.forEach(id => {
    const picker = document.getElementById(id);
    if (picker?.open && !picker.contains(event.target)) picker.removeAttribute('open');
  });
});

document.addEventListener('keydown', event => {
  if (event.key !== 'Escape') return;
  DEST_PICKER_IDS.forEach(id => document.getElementById(id)?.removeAttribute('open'));
});

// ---- 價格區間篩選 ----
let _trendPriceTimer = null;
let _trendPriceBounds = { min: null, max: null };

// Reads the two price inputs. Returns null when the pair is invalid (min > max)
// so callers can skip the reload instead of firing a request the API rejects.
function readTrendPriceRange() {
  const parse = id => {
    const raw = document.getElementById(id)?.value.trim();
    if (!raw) return null;
    const n = Math.round(Number(raw));
    return Number.isFinite(n) && n >= 0 ? n : null;
  };
  const min = parse('tr-min-price');
  const max = parse('tr-max-price');
  if (min != null && max != null && min > max) return null;
  return { min, max };
}

function trendPriceBoundsText() {
  const { min, max } = _trendPriceBounds;
  return min == null || max == null ? '' : `目前資料範圍 ${fmt(min)} — ${fmt(max)}。`;
}

function updateTrendPriceHint(range) {
  const hint = document.getElementById('tr-price-hint');
  if (!range) {
    hint.style.color = 'var(--red)';
    hint.textContent = '最低價不能高於最高價。';
    return;
  }
  hint.style.color = '';
  hint.textContent = range.min == null && range.max == null
    ? `留空表示不限。${trendPriceBoundsText()}`
    : `只顯示 ${range.min == null ? '不限' : fmt(range.min)} — ${range.max == null ? '不限' : fmt(range.max)} 的來回組合。${trendPriceBoundsText()}`;
}

function onTrendPriceInput(immediate = false) {
  clearTimeout(_trendPriceTimer);
  const range = readTrendPriceRange();
  updateTrendPriceHint(range);
  if (!range) return;
  _trendPriceTimer = setTimeout(loadTrends, immediate ? 0 : 450);
}

function clearTrendPriceRange() {
  document.getElementById('tr-min-price').value = '';
  document.getElementById('tr-max-price').value = '';
  onTrendPriceInput(true);
}

// ---- 日期區間篩選 ----
// 「選起始日期或結束日期」＝先選要篩哪一個日期（出發日／回程日），再框區間，
// 兩邊都可以只填一邊。
//
// 這裡刻意「不是」把 scope 的 start/end 收窄 —— 那只是整個掃描窗口的上下界，
// 而列表是照總價排序的前 50 筆，最便宜的組合通常落在窗口中段，把下界往後推
// 一兩天根本切不到它們，看起來就像 filter 沒作用。所以改送 depart_from/
// depart_to（或 return_from/return_to），由 API 在截斷前就精準篩掉。
let _trendDateField = 'depart';

function readTrendDateFilter() {
  const val = id => document.getElementById(id)?.value || '';
  const from = val('tr-date-start');
  const to = val('tr-date-end');
  if (from && to && from > to) return null;
  // 只填一格＝指定那一天；兩格都填才是區間。開放的下界（只填起始）在一個
  // 照總價排序的列表上幾乎切不掉任何東西，看起來就像 filter 沒生效。
  const exact = (from && !to) ? from : (!from && to) ? to : '';
  return { field: _trendDateField, from, to, exact };
}

function trendDateFieldLabel() {
  return _trendDateField === 'return' ? '回程日' : '出發日';
}

// 整段完全落在掃描窗口外才擋下來；部分重疊就照樣查，API 會自然截斷。
function trendDateMissesScope(filter) {
  if (!filter.from && !filter.to) return false;
  const { start, end } = TREND_SCOPES[_trendScope].range();
  const lo = filter.exact || filter.from || start;
  const hi = filter.exact || filter.to || end;
  return hi < start || lo > end;
}

function setTrendDateField(field) {
  const next = field === 'return' ? 'return' : 'depart';
  if (next === _trendDateField) return;
  _trendDateField = next;
  document.querySelectorAll('#tr-date-mode .deal-chip').forEach(btn => {
    const on = btn.dataset.dateField === next;
    btn.classList.toggle('is-active', on);
    btn.setAttribute('aria-pressed', String(on));
  });
  updateTrendDateHint();
  // 沒填任何日期時換基準不影響結果，就不用白跑一次查詢。
  const filter = readTrendDateFilter();
  if (filter && (filter.from || filter.to) && !trendDateMissesScope(filter)) loadTrends();
}

/* 兩個輸入框的上下界都夾在 scope 的掃描範圍內，避免選到根本沒掃描過的日期。
 *
 * 起始日「不」被結束日夾住（舊寫法是 startEl.max = endEl.value）—— 那會讓
 * 兩格都填完之後整段區間再也搬不動：想把 1/25~2/05 改成 2/08~2/12 的人打開
 * 起始日的日曆，2/05 之後全是灰的，點不到，看起來就像開始跟結束不能同時選。
 * 起訖顛倒不是不能發生的狀態，是可以復原的狀態：readTrendDateFilter() 回 null、
 * updateTrendDateHint() 講一句「起始日期不能晚於結束日期」，補完另一格就好了。
 *
 * 結束日的下界仍然跟著起始日，但不會被拉到掃描範圍之外（起始日可以用鍵盤打出
 * 範圍外的日期，那時 start 才是真正的下界）。 */
function syncTrendDateBounds() {
  const { start, end } = TREND_SCOPES[_trendScope].range();
  const startEl = document.getElementById('tr-date-start');
  const endEl = document.getElementById('tr-date-end');
  if (!startEl || !endEl) return;
  startEl.min = start;
  startEl.max = end;
  endEl.min = startEl.value > start ? startEl.value : start;
  endEl.max = end;
}

function updateTrendDateHint() {
  const hint = document.getElementById('tr-date-hint');
  if (!hint) return;
  const { start, end } = TREND_SCOPES[_trendScope].range();
  const filter = readTrendDateFilter();
  if (!filter) {
    hint.style.color = 'var(--red)';
    hint.textContent = '起始日期不能晚於結束日期。';
    return;
  }
  if (trendDateMissesScope(filter)) {
    hint.style.color = 'var(--red)';
    hint.textContent = `這個日期不在目前掃描範圍內（${start} → ${end}）。`;
    return;
  }
  hint.style.color = '';
  const field = trendDateFieldLabel();
  if (!filter.from && !filter.to) {
    hint.textContent = `留空表示不限。目前掃描範圍 ${start} → ${end}。`;
  } else if (filter.exact) {
    hint.textContent = `只顯示${field}正好是 ${filter.exact} 的組合。想改成一段區間，把另一格也填上。`;
  } else {
    hint.textContent = `只顯示${field}落在 ${filter.from} ~ ${filter.to} 的組合。`;
  }
}

// 把日期篩選轉成 API 參數：依基準決定掛在 depart_* 還是 return_* 上。
// 指定單日就把 from/to 都設成同一天，等於精準比對。
function trendDateParams(filter) {
  const prefix = filter.field === 'return' ? 'return' : 'depart';
  if (filter.exact) return { [`${prefix}_from`]: filter.exact, [`${prefix}_to`]: filter.exact };
  const params = {};
  if (filter.from) params[`${prefix}_from`] = filter.from;
  if (filter.to) params[`${prefix}_to`] = filter.to;
  return params;
}

function onTrendDateFilterInput() {
  syncTrendDateBounds();
  updateTrendDateHint();
  const filter = readTrendDateFilter();
  // 起訖顛倒、或整段落在掃描窗口外，查了也只會拿到空的，先不要送。
  if (!filter || trendDateMissesScope(filter)) return;
  loadTrends();
}

function clearTrendDateFilter() {
  document.getElementById('tr-date-start').value = '';
  document.getElementById('tr-date-end').value = '';
  onTrendDateFilterInput();
}

async function loadTrends() {
  // scope 是啟動時非同步抓回來的，分頁點擊可能比它早 —— 沒有 scope 就先不查，
  // 等 loadScanWindows() 完成後的 switchTrendScope() 會自己補上這一次。
  if (!_trendScope || (!isBoardScope() && !TREND_SCOPES[_trendScope])) return;
  const selectedDests = [..._trendSelectedDests];
  const hasDestinationOptions = _trendDestinations.length > 0;
  const allDestinationsSelected = hasDestinationOptions && selectedDests.length === _trendDestinations.length;
  const nights = document.getElementById('tr-nights').value;
  const month  = document.getElementById('tr-month').value;
  const price  = readTrendPriceRange();

  // 未來一年 scope 的窗口每天都在移動，所以每次查詢前都重算一次上下界。
  syncTrendDateBounds();
  updateTrendDateHint();
  const dateFilter = readTrendDateFilter();

  if (!price) {
    notice('trends-notice', '最低價不能高於最高價');
    return;
  }

  if (!dateFilter) {
    notice('trends-notice', '起始日期不能晚於結束日期');
    return;
  }

  if (trendDateMissesScope(dateFilter)) {
    notice('trends-notice', '這個日期不在目前掃描範圍內');
    return;
  }

  if (hasDestinationOptions && selectedDests.length === 0) {
    notice('trends-notice', '請至少勾選一個洲別或目的地');
    _currentDeals = [];
    renderCalendar([], _trendsMonths);
    setMapData(null);
    renderMonthlyCards([], _trendDestinationLabels);
    renderDealsTable([]);
    _scanChartToken++;
    clearTrendsChart('行程價格走勢（TWD）');
    return;
  }

  const { start, end } = TREND_SCOPES[_trendScope].range();
  const params = new URLSearchParams({ top: 50, start, end });
  Object.entries(trendDateParams(dateFilter)).forEach(([k, v]) => params.set(k, v));
  if (hasDestinationOptions && !allDestinationsSelected) params.set('dest', selectedDests.join(','));
  if (nights) params.set('nights', nights);
  if (month)  params.set('month', month);
  if (price.min != null) params.set('min_price', price.min);
  if (price.max != null) params.set('max_price', price.max);
  // The API must order before applying its 50-row cap.  Otherwise clicking
  // 「天數 ▼」only rearranges the 50 cheapest rows and can hide the actual
  // longest trip in the selected date interval.
  if (_dealsSort.key && _dealsSort.key !== 'histPct') {
    params.set('sort_by', _dealsSort.key);
    params.set('sort_dir', _dealsSort.dir === -1 ? 'desc' : 'asc');
  }

  notice('trends-notice', 'Loading…', 'ok');
  document.getElementById('trends-calendar').innerHTML =
    '<div class="fare-cal-loading"><span class="spinner"></span>正在整理各日期最低票價…</div>';
  setMapNotice('正在整理各目的地最低票價…');
  try {
    const res  = await fetch(`${API}/api/vacations?${params}`);
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || res.statusText);
    const priceFiltered = price.min != null || price.max != null;
    const dateFiltered = !!(dateFilter.from || dateFilter.to);
    _trendPriceBounds = data.meta?.price_bounds || { min: null, max: null };
    updateTrendPriceHint(price);
    let emptyMsg = '';
    if (!data.top_deals.length) {
      if (priceFiltered && dateFiltered) emptyMsg = '這個日期與價格條件下沒有符合的組合，試著放寬其中一項。';
      else if (priceFiltered) emptyMsg = '這個價格區間沒有符合的組合，試著放寬上下限。';
      else if (dateFiltered) emptyMsg = dateFilter.exact
        ? `${dateFilter.exact} 這天沒有符合的${trendDateFieldLabel()}組合，換一天或改填區間試試。`
        : `這個${trendDateFieldLabel()}區間沒有符合的組合，試著放寬起訖日。`;
    }
    notice('trends-notice', emptyMsg, 'ok');
    // Only seed the destination picker from an unfiltered response — a price
    // or date filter zeroes out whole destinations and would shrink the option list.
    if (!_trendDestinations.length && !priceFiltered && !dateFiltered) {
      updateTrendDestinationOptions(data.chart_data, data.dest_labels);
    }
    _currentDeals = data.top_deals;
    const rawTableDeals = data.table_deals || data.top_deals;
    _currentTableDeals = rawTableDeals;
    // 住宿成本在這裡疊上去，而不是四個檢視各疊一次 —— 只改列表的話，日曆還停在
    // 機票價，兩邊會顯示互相矛盾的「最便宜日期」。
    _currentMonthly = data.monthly_summary || [];
    if (typeof _costMode !== 'undefined' && _costMode === 'total') {
      await ensureStayBands([..._currentDeals, ..._currentTableDeals]);
    }
    const shownDeals = typeof applyStayCost === 'function' ? applyStayCost(data.top_deals) : data.top_deals;
    const shownMonthly = typeof applyStayCost === 'function' ? applyStayCost(_currentMonthly) : _currentMonthly;
    _trendsMonths = data.meta?.months?.length ? data.meta.months : scopeMonths(_trendScope);
    setMapData({ ...data, top_deals: shownDeals, monthly_summary: shownMonthly });
    renderCalendar(shownDeals, _trendsMonths);
    renderTrendsChart(shownDeals);
    renderMonthlyCards(shownMonthly, data.dest_labels);
    const shownTableDeals = typeof applyStayCost === 'function'
      ? applyStayCost(rawTableDeals) : rawTableDeals;
    renderDealsTable(shownTableDeals);
    if (typeof renderCostSummary === 'function') renderCostSummary(shownDeals);
  } catch(e) {
    notice('trends-notice', e.message);
    document.getElementById('trends-calendar').innerHTML =
      `<div class="fare-cal-error">日曆載入失敗：${e.message}</div>`;
  }
}

// 掃描窗口的趨勢圖以前畫的是「每個目的地各月最低價」——那是同一天的橫切面，
// 十二個月並排看起來像走勢，其實跟價格漲跌無關（那件事日曆和下面的每月卡片已經
// 講完了）。改成跟追蹤看板同一種語意：挑出來的每一張行程（固定的去程／回程日期）
// 一路以來的總價變化，橫軸是掃描日。歷史由 /api/vacations/history 對齊兩段單程算出。
let _scanChartToken = 0;

// 同一個目的地在 top deals 裡常有好幾組日期只差一兩天的行程，全畫上去就是十條
// 疊在一起的線。每個目的地只留最便宜的那張，最多十個目的地。
function scanChartCombos(deals, limit = 10) {
  const best = new Map();
  (deals || []).forEach(d => {
    const cur = best.get(d.dest);
    if (!cur || d.total_twd < cur.total_twd) best.set(d.dest, d);
  });
  return [...best.values()].sort((a, b) => a.total_twd - b.total_twd).slice(0, limit);
}

function clearTrendsChart(title) {
  document.getElementById('chart-title').textContent = title;
  document.getElementById('trends-chart-grid').innerHTML = '';
  destroyTrendCharts();
}

async function renderTrendsChart(deals) {
  const token = ++_scanChartToken;
  const titleEl = document.getElementById('chart-title');
  const combos = scanChartCombos(deals);
  if (!combos.length) return clearTrendsChart('行程價格走勢（TWD）');

  // 歷史是另一支 API，篩選改一下就要重打；先掛 spinner，回來的如果已經不是最新
  // 的那批就直接丟掉，免得慢的回應蓋掉快的。
  titleEl.innerHTML = `<span class="spinner"></span>正在讀取這 ${combos.length} 張行程的價格歷史…`;
  let series;
  try {
    series = await fetchVacationHistory(combos.map(comboKey));
  } catch (e) {
    if (token !== _scanChartToken) return;
    return clearTrendsChart(`行程價格走勢載入失敗：${e.message}`);
  }
  if (token !== _scanChartToken) return;

  const tracks = combos
    .map((deal, i) => ({ deal, points: series[i]?.points || [] }))
    .filter(t => t.points.length);
  if (!tracks.length) return clearTrendsChart('行程價格走勢（TWD）· 這些行程還沒有累積價格紀錄');

  const days = [...new Set(tracks.flatMap(t => t.points.map(p => p.date)))].sort();
  renderTrackGrid(
    `行程價格走勢（TWD）· ${tracks.length} 張行程 · ${days.length} 個記錄日`,
    days,
    tracks.map(({ deal, points }) => {
      const byDate = new Map(points.map(p => [p.date, p]));
      return {
        name: deal.dest_label || deal.dest,
        // 同一個目的地換個日期就是另一張行程，所以格子裡要標出是哪一段。
        when: `${shortDay(deal.depart)}→${shortDay(deal.return)}`,
        values: days.map(d => byDate.get(d)?.total_twd ?? null),
        // 總價動了要能追到是哪一段在動；追蹤看板那條路徑只有總價，所以這是選配的。
        legs: days.map(d => {
          const p = byDate.get(d);
          return p ? { out: p.out_twd, ret: p.ret_twd } : null;
        }),
      };
    }),
  );
}

function renderMonthlyCards(monthly, labels) {
  const MONTH_ZH = ['','一','二','三','四','五','六','七','八','九','十','十一','十二'];
  // group by month, pick cheapest per month
  const byMonth = {};
  for (const r of monthly) {
    const m = r.depart.slice(0, 7);
    if (!byMonth[m] || r.total_twd < byMonth[m].total_twd) byMonth[m] = r;
  }
  const el = document.getElementById('trends-monthly');
  el.innerHTML = Object.entries(byMonth).sort(([a],[b]) => a < b ? -1 : 1).map(([m, r]) => {
    const [yr, mo] = m.split('-');
    const moLabel = MONTH_ZH[parseInt(mo)] + '月';
    const dest = labels[r.dest] || r.dest;
    const airline = [r.out_airline, r.ret_airline].filter(Boolean).join(' / ');
    const cardUrl = `${API}/api/gf-link?origin=TPE&dest=${r.dest}&date=${r.depart}&return_date=${r.return}`;
    return `<a href="${cardUrl}" target="_blank" style="text-decoration:none">
      <div class="card" style="padding:14px 16px;cursor:pointer;transition:border-color .15s" onmouseover="this.style.borderColor='var(--gold)'" onmouseout="this.style.borderColor=''">
        <div style="font-size:11px;color:var(--muted);text-transform:uppercase;letter-spacing:.07em">${yr} ${moLabel}</div>
        <div style="font-size:18px;font-family:'Fira Sans',serif;color:var(--gold2);margin:4px 0">${dest}</div>
        <div style="font-size:22px;font-weight:600;color:var(--text)">NT$${r.total_twd.toLocaleString()}</div>
        <div style="font-size:12px;color:var(--muted);margin-top:4px">${r.depart} ~ ${r.return}（${r.nights}晚）</div>
        <div style="font-size:11px;color:var(--faint);margin-top:3px">${airline}</div>
      </div>
    </a>`;
  }).join('');
}

function fmtDur(mins) {
  if (!mins) return '';
  return `${Math.floor(mins/60)}h${String(mins%60).padStart(2,'0')}m`;
}

function renderFlightLegs(flights, label, gfUrl) {
  if (!flights || flights.length === 0) {
    return `<div class="legs-head"><span>${label}</span></div>
      <div style="color:var(--muted);font-size:12px">無資料</div>`;
  }
  // The list is price-sorted by the API, but say out loud which option is the
  // cheapest one — that is the leg the quoted round-trip total is built from.
  const prices = flights.map(f => f.price_twd).filter(p => p != null && p > 0);
  const cheapest = prices.length ? Math.min(...prices) : null;
  const head = `<div class="legs-head">
    <span>${label}</span>
    ${cheapest != null ? `<span class="legs-head-low">最低 NT$${cheapest.toLocaleString()}</span>` : ''}
  </div>`;
  let lowMarked = false;
  return head + flights.map((f, fi) => {
    const mainAirline = f.legs?.[0]?.airline || f.airline || (f.cached ? '掃描價格快照' : '');
    const legRows = (f.legs || []).map(l =>
      `<div style="display:flex;gap:10px;align-items:center;padding:5px 0;border-bottom:1px solid var(--border)">
        <span style="font-size:11px;color:var(--gold2);font-weight:500;min-width:90px">${l.airline}</span>
        <span style="font-size:12px;color:var(--muted);min-width:50px">${l.airline_code}${l.flight_number || ''}</span>
        <span style="color:var(--text);font-weight:500">${l.from}</span>
        <span style="color:var(--text)">${l.dep}</span>
        <span style="color:var(--muted)">→</span>
        <span style="color:var(--text);font-weight:500">${l.to}</span>
        <span style="color:var(--text)">${l.arr}</span>
      </div>`
    ).join('');
    const stops = f.stops === 0 ? '直飛' : `${f.stops}轉`;
    const status = f.cached
      ? `<div style="font-size:11px;color:var(--muted);margin:2px 0 8px">${f.price_only ? '日期價格快照；當時未提供航班號' : '已保存的航班快照'}${f.observed_at ? ` · ${new Date(f.observed_at).toLocaleString('zh-TW')}` : ''}</div>`
      : '';
    const detailUrl = f.booking_url || gfUrl;
    const isCheapest = cheapest != null && f.price_twd === cheapest && !lowMarked;
    if (isCheapest) lowMarked = true;  // ties: badge the first (already price-sorted) only
    return `<div class="legs-card${isCheapest ? ' is-cheapest' : ''}">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
        <span style="font-size:13px;font-weight:500;color:var(--text)">${mainAirline}</span>
        <span style="display:flex;gap:12px;align-items:center">
          <span style="font-size:11px;color:var(--muted)">${f.stops == null ? '班次待查' : stops}${f.duration ? `・${fmtDur(f.duration)}` : ''}</span>
          <a href="${detailUrl}" target="_blank" rel="noopener" style="font-size:14px;font-weight:600;color:var(--green);text-decoration:none">NT$${(f.price_twd||0).toLocaleString()} ↗</a>
        </span>
      </div>
      ${status}
      ${legRows}
    </div>`;
  }).join('') +
  `<div style="margin-top:10px">
    <a href="${gfUrl}" target="_blank" class="btn btn-ghost btn-sm">在 Google Flights 訂票 ↗</a>
  </div>`;
}

async function toggleDetail(rowEl, dest, depart, ret, gfUrl) {
  const existing = rowEl.nextElementSibling;
  if (existing && existing.classList.contains('detail-row')) {
    existing.remove();
    rowEl.querySelector('.expand-icon').textContent = '▶';
    return;
  }
  rowEl.querySelector('.expand-icon').textContent = '▼';

  const detailRow = document.createElement('tr');
  detailRow.className = 'detail-row';
  detailRow.innerHTML = `<td colspan="${rowEl.children.length}" style="padding:16px 20px;background:var(--surface);border-bottom:1px solid var(--border)">
    <button type="button" class="hist-strip" data-hist="${dest}:${depart}:${ret}" disabled
            style="margin-bottom:14px" onclick="openHistoryDetail(this.dataset.hist)">
      <span class="hist-muted">載入歷史紀錄…</span>
    </button>
    <div data-legs><div style="color:var(--muted);font-size:12px">載入航班明細…</div></div>
  </td>`;
  rowEl.after(detailRow);

  // History is a local DB read; the leg detail is a live search. Render each
  // as it arrives instead of making the fast one wait for the slow one.
  hydrateHistoryStrips(detailRow, [`${dest}:${depart}:${ret}`]);

  const legs = detailRow.querySelector('[data-legs]');
  try {
    const res = await fetch(`${API}/api/vacations/detail?dest=${dest}&date=${depart}&return_date=${ret}&results=3`);
    const data = await res.json();
    const outHtml = renderFlightLegs(data.outbound, '去程', gfUrl);
    const retHtml = renderFlightLegs(data.returns, '回程', gfUrl);
    legs.innerHTML = `
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:20px">
        <div>${outHtml}</div>
        <div>${retHtml}</div>
      </div>`;
  } catch(e) {
    legs.innerHTML = `<span style="color:var(--red)">載入失敗: ${e.message}</span>`;
  }
}

// ---- Deals table: click-to-sort columns ----
// One spec drives both the header and the comparator. `key: null` marks a
// column that isn't sortable (rank, the booking link).
const DEAL_COLUMNS = [
  { key: null,      label: '#',      th: 'padding:8px 0;text-align:right;width:36px' },
  { key: 'dest',    label: '目的地', text: true, val: d => d.dest_label || d.dest },
  { key: 'depart',  label: '出發',   text: true, val: d => d.depart },
  { key: 'return',  label: '回程',   text: true, val: d => d.return },
  { key: 'nights',  label: '天數',   val: d => d.nights },
  { key: 'out',     label: '去程',   val: d => d.out_twd },
  { key: 'ret',     label: '回程',   val: d => d.ret_twd },
  { key: 'total',   label: '總計',   val: d => d.total_twd },
  { key: 'histPct', label: 'vs 低點', val: d => {
      const e = _histCache.get(comboKey(d));
      if (!e || e.observations < 2) return null;
      // pct rounds to 0.0 both at the low and just above it; -1 keeps the
      // genuine "目前是歷史最低" rows ahead of the merely-close ones.
      return e.is_low ? -1 : e.pct_from_low;
    } },
  { key: 'airline', label: '航空',   text: true,
    val: d => [d.out_airline, d.ret_airline].filter(Boolean).join(' / ') },
  { key: null,      label: '追蹤',   th: 'padding:8px 4px;text-align:left' },
  { key: null,      label: '',       th: 'padding:8px 4px;text-align:left' },
];

let _dealsSource = [];
let _dealsSort = { key: null, dir: 1 };   // key null = the API's own order

function setDealSort(key) {
  // asc → desc → back to the API's cheapest-first order.
  if (_dealsSort.key !== key) _dealsSort = { key, dir: 1 };
  else if (_dealsSort.dir === 1) _dealsSort = { key, dir: -1 };
  else _dealsSort = { key: null, dir: 1 };
  renderDealsTable(_dealsSource);
  // vs 低點 is computed from a second history request and remains a local
  // sort.  Every API-backed column reloads so ordering happens before top-N.
  if (key !== 'histPct') loadTrends();
}

function sortDealsForTable(deals) {
  const col = DEAL_COLUMNS.find(c => c.key && c.key === _dealsSort.key);
  if (!col) return deals;
  const dir = _dealsSort.dir;
  // Keep the original index as the tiebreak so equal values (same 天數, same
  // 航空) stay in the API's cheapest-first order.
  return deals
    .map((d, i) => ({ d, i }))
    .sort((a, b) => {
      const av = col.val(a.d), bv = col.val(b.d);
      const aBlank = av == null || av === '', bBlank = bv == null || bv === '';
      if (aBlank || bBlank) {
        if (aBlank && bBlank) return a.i - b.i;
        return aBlank ? 1 : -1;   // rows with no value always sink to the bottom
      }
      const cmp = col.text ? String(av).localeCompare(String(bv), 'zh-TW') : av - bv;
      return cmp !== 0 ? cmp * dir : a.i - b.i;
    })
    .map(x => x.d);
}

function dealHeaderCells() {
  return DEAL_COLUMNS.map(col => {
    const style = col.th || 'padding:8px 12px;text-align:left';
    if (!col.key) return `<th style="${style}">${col.label}</th>`;
    const active = _dealsSort.key === col.key;
    const arrow = active ? (_dealsSort.dir === 1 ? '▲' : '▼') : '⇅';
    const sortState = active ? (_dealsSort.dir === 1 ? 'ascending' : 'descending') : 'none';
    return `<th style="${style}" aria-sort="${sortState}">
      <button type="button" class="deal-sort-btn${active ? ' is-active' : ''}"
              onclick="setDealSort('${col.key}')"
              title="依${col.label}排序">
        ${col.label}<span class="deal-sort-arrow">${arrow}</span>
      </button>
    </th>`;
  }).join('');
}

function renderDealsTable(deals, allowResort = true) {
  _dealsSource = deals || [];
  if (!deals || deals.length === 0) {
    document.getElementById('trends-table').innerHTML = '<p style="color:var(--muted)">無資料</p>';
    return;
  }

  const tableId = 'deals-tbody-' + Date.now();
  const rows = sortDealsForTable(deals).map((r, i) => {
    const airline = [r.out_airline, r.ret_airline].filter(Boolean).join(' / ');
    const gfUrl = r.booking_url || `${API}/api/gf-link?origin=TPE&dest=${r.dest}&date=${r.depart}&return_date=${r.return}`;
    const outUrl = r.out_url || gfUrl;
    const returnUrl = r.return_url || gfUrl;
    const rowId = `deal-row-${i}`;
    return `<tr id="${rowId}" style="cursor:pointer" onclick="toggleDetail(this,'${r.dest}','${r.depart}','${r.return}','${gfUrl}')">
      <td style="color:var(--muted);text-align:right">${i+1}</td>
      <td><span class="expand-icon" style="color:var(--muted);font-size:10px;margin-right:6px">▶</span><strong style="color:var(--gold2)">${r.dest_label}</strong></td>
      <td>${r.depart}</td>
      <td>${r.return}</td>
      <td style="color:var(--muted)">${r.nights}晚</td>
      <td onclick="event.stopPropagation()"><a href="${outUrl}" target="_blank" rel="noopener" style="color:var(--muted);text-decoration:none">NT$${r.out_twd.toLocaleString()} ↗</a></td>
      <td onclick="event.stopPropagation()"><a href="${returnUrl}" target="_blank" rel="noopener" style="color:var(--muted);text-decoration:none">NT$${r.ret_twd.toLocaleString()} ↗</a></td>
      <td onclick="event.stopPropagation()"><a href="${gfUrl}" target="_blank" rel="noopener" style="font-weight:600;color:var(--green);text-decoration:none">NT$${r.total_twd.toLocaleString()} ↗</a></td>
      <td data-hist-cell="${comboKey(r)}"><span class="hist-cell-sub">…</span></td>
      <td style="font-size:11px;color:var(--muted)">${airline}</td>
      <td onclick="event.stopPropagation()">${trackComboBtnHtml(r)}</td>
      <td onclick="event.stopPropagation()"><a href="${gfUrl}" target="_blank" style="color:var(--blue);font-size:12px;text-decoration:none">↗</a></td>
    </tr>`;
  }).join('');

  const sortedCol = DEAL_COLUMNS.find(c => c.key && c.key === _dealsSort.key);
  const sortNote = sortedCol
    ? `依<strong>${sortedCol.label}</strong>${_dealsSort.dir === 1 ? '遞增' : '遞減'}排序 · 再點一次切換，第三次回到預設`
    : '點欄位標題可排序（預設為總價最低優先）';

  const host = document.getElementById('trends-table');
  host.innerHTML = `
    <div class="deals-sort-note">${sortNote}</div>
    <div style="overflow-x:auto">
      <table style="width:100%;border-collapse:collapse;font-size:13px">
        <thead>
          <tr style="color:var(--muted);font-size:11px;text-transform:uppercase;letter-spacing:.07em;border-bottom:1px solid var(--border)">
            ${dealHeaderCells()}
          </tr>
        </thead>
        <tbody id="${tableId}">
          ${rows}
        </tbody>
      </table>
    </div>`;

  hydrateTrackButtons(host);

  const keys = [...new Set(deals.map(comboKey))];
  const wasCold = keys.some(k => !_histCache.has(k));
  hydrateHistoryCells(host, keys).then(() => {
    // vs 低點 values only exist once history lands, so a table sorted by that
    // column has to be laid out again when it does. `allowResort` caps this at
    // one extra pass — a warm cache or a failed fetch must not loop.
    if (allowResort && wasCold && _dealsSort.key === 'histPct') renderDealsTable(_dealsSource, false);
  });
}

// ---- Calendar rendering ----
const DOW = ['一','二','三','四','五','六','日'];
const MONTHS_ZH = ['1月','2月','3月','4月','5月','6月','7月','8月','9月','10月','11月','12月'];

function fullDateLabel(dateStr) {
  const [year, month, day] = String(dateStr).split('-').map(Number);
  if (![year, month, day].every(Number.isFinite)) return dateStr;
  const weekday = ['日','一','二','三','四','五','六'][new Date(year, month - 1, day).getDay()];
  return `${month}月${day}日 週${weekday}`;
}

/* 連假疊圖用的小工具 —— 資料來自 holidays.js 的逐日表（同一份 /api/holidays，
 * 跟「行事曆」分頁和 AI 助理的 resolve_holiday 都是同一個來源）。 */
function holidayRangeLabel(info) {
  const short = iso => { const [, m, d] = String(iso).split('-'); return `${Number(m)}/${Number(d)}`; };
  return info.start === info.end ? short(info.start) : `${short(info.start)}–${short(info.end)}`;
}

// 「這一格要不要重畫」用的：假日資料是非同步來的，第一次畫日曆時常常還沒到。
let _calLast = null;

function fareBandClass(price, minPrice, maxPrice) {
  if (price == null || minPrice == null || maxPrice == null) return '';
  if (price === minPrice) return 'is-best';
  const range = maxPrice - minPrice;
  if (range <= 0) return 'is-best';
  return ((price - minPrice) / range) <= .58 ? 'is-good' : 'is-high';
}

function renderCalendar(deals, monthsInRange = _trendsMonths) {
  const target = document.getElementById('trends-calendar');
  _calLast = { deals, monthsInRange };

  // 國定假日是「哪幾天能出去玩」的前提，票價只是次要條件 —— 所以日曆上要能
  // 直接看到連假，而不是先在另一個分頁查好日期再回來對。假日資料是非同步的，
  // 沒到就先畫沒標記的日曆、回來再補畫一次；不讓它擋住票價。
  const loadedHol = (typeof holidayDays === 'function') ? holidayDays() : {};
  const hol = loadedHol || {};
  const publishedYears = (typeof holidayPublishedYears === 'function') ? holidayPublishedYears() : [];
  if (loadedHol === null && typeof ensureHolidayDays === 'function') {
    ensureHolidayDays().then(() => {
      // 只有在使用者還停在同一份資料上才補畫，免得蓋掉後來的篩選結果。
      // 這時 holidayDays() 一定不是 null（失敗會固定成 {}），所以不會遞迴。
      if (_calLast && _calLast.deals === deals) renderCalendar(deals, monthsInRange);
    });
  }
  const byDate = {};
  for (const d of deals) {
    if (!byDate[d.depart] || d.total_twd < byDate[d.depart].total_twd) byDate[d.depart] = d;
  }
  // all dates keyed for popup (multi-dest on same day)
  window._dealsByDate = {};
  for (const d of deals) {
    if (!window._dealsByDate[d.depart]) window._dealsByDate[d.depart] = [];
    window._dealsByDate[d.depart].push(d);
  }
  Object.values(window._dealsByDate).forEach(items => items.sort((a, b) => a.total_twd - b.total_twd));

  const months = (monthsInRange || ['2027-01', '2027-02'])
    .map(m => m.split('-').map(Number))
    .filter(parts => parts.length === 2 && parts.every(Number.isFinite));

  if (!deals.length) {
    target.innerHTML = '<div class="fare-cal-empty">目前沒有符合條件的價格。請重新勾選目的地或調整旅遊天數。</div>';
    return;
  }

  const prices = deals.map(d => d.total_twd).filter(p => p != null);
  const minPrice = Math.min(...prices);
  const maxPrice = Math.max(...prices);
  const best = deals.slice().sort((a, b) => a.total_twd - b.total_twd)[0];
  const uniqueDates = Object.keys(byDate).length;
  const uniqueDests = new Set(deals.map(d => d.dest)).size;
  const html = `
    <div class="fare-cal-shell">
      <div class="fare-cal-head">
        <div class="fare-cal-summary">
          <span class="fare-cal-kicker">全區最低來回</span>
          <div class="fare-cal-best">
            <span class="fare-cal-best-price">NT$${minPrice.toLocaleString()}</span>
            <span class="fare-cal-best-meta">${best.dest_label || best.dest} · ${best.nights}晚</span>
          </div>
        </div>
        <div class="fare-cal-summary">
          <span class="fare-cal-kicker">有價格日期</span>
          <div class="fare-cal-stat-value">${uniqueDates} 天</div>
        </div>
        <div class="fare-cal-summary">
          <span class="fare-cal-kicker">比較目的地</span>
          <div class="fare-cal-stat-value">${uniqueDests} 個</div>
        </div>
      </div>
      <div class="fare-cal-help">
        <strong>格內為當日最低來回總價，點開可看所有目的地</strong>
        <span class="fare-cal-key"><i class="fare-cal-swatch best"></i>全區最低</span>
        <span class="fare-cal-key"><i class="fare-cal-swatch good"></i>相對低價</span>
        <span class="fare-cal-key"><i class="fare-cal-swatch high"></i>較高價</span>
        <span class="fare-cal-key"><i class="fare-cal-swatch holiday"></i>國定連假</span>
        <span>本次範圍 NT$${minPrice.toLocaleString()}–NT$${maxPrice.toLocaleString()}</span>
      </div>
      <div class="cal-year">${months.map(([y,m]) => renderMonth(y, m, byDate, minPrice, maxPrice, hol, publishedYears)).join('')}</div>
    </div>`;
  target.innerHTML = html;
}

function renderMonth(year, month, byDate, minPrice, maxPrice, hol = {}, publishedYears = []) {
  const firstDay = (new Date(year, month - 1, 1).getDay() + 6) % 7;
  const total    = new Date(year, month, 0).getDate();
  const title    = `${year}年 ${MONTHS_ZH[month-1]}`;
  const dowRow   = DOW.map(d => `<div class="fare-cal-dow cal-dow">${d}</div>`).join('');

  // 這個月碰到的連假。名字直接寫進格子（見下方 holName），月標題下的 chip 留著
  // 補完整區間與天數 —— 格子裡放得下名字，放不下「12/25–12/27 · 3天」。
  const monthHolidays = [];
  const seenHoliday = new Set();

  let activeDays = 0;
  let cells = Array(firstDay).fill('<div class="fare-cal-cell is-empty" aria-hidden="true"></div>').join('');
  for (let d = 1; d <= total; d++) {
    const ds = `${year}-${String(month).padStart(2,'0')}-${String(d).padStart(2,'0')}`;
    const deal = byDate[ds];
    const info = hol[ds];
    if (info && !seenHoliday.has(info.start)) {
      seenHoliday.add(info.start);
      monthHolidays.push(info);
    }
    // 連假的第一天多畫一條左緣，一眼看得出連假從哪裡開始（中間幾天只有底色）。
    const holCls = info ? ` is-holiday${info.isFirst ? ' is-holiday-start' : ''}` : '';
    const holTip = info
      ? ` title="${escapeHtml(`${info.name} · ${holidayRangeLabel(info)}（連假 ${info.days} 天）`)}"`
      : '';
    const holAria = info ? `，${info.name}連假` : '';
    /* 假期名稱直接寫在格子裡，但只寫在「這段假在本月／本週的第一天」：每一天都
     * 寫一次的話，九天的春節會變成九個一樣的字串，反而讀不出那是連著的一段。
     * 續假的週首也要寫 —— 跨週折行之後，下一列只剩紅帶，認不出是哪個假。 */
    const isWeekStart = (firstDay + d - 1) % 7 === 0;
    const holName = info && (info.isFirst || isWeekStart || d === 1)
      ? `<b class="fare-cal-hol-name">${escapeHtml(info.name)}</b>`
      : '';
    if (deal) {
      const dateDeals = window._dealsByDate?.[ds] || [];
      const band = fareBandClass(deal.total_twd, minPrice, maxPrice);
      const dest = deal.dest_label || deal.dest;
      // 「最低」章是絕對定位的，會蓋到同一行的假期名稱；標記出來讓 CSS 幫名稱讓位。
      const isBest = deal.total_twd === minPrice;
      activeDays += 1;
      cells += `<button type="button" class="fare-cal-cell cal-day has-data has-deal ${band}${holCls}${isBest ? ' has-badge' : ''}"
        onclick="showCalPopup('${ds}')"${holTip}
        aria-label="${fullDateLabel(ds)}${holAria}，最低 NT$${deal.total_twd.toLocaleString()}，${dest}，共 ${dateDeals.length} 個選擇">
        <span class="fare-cal-daytop"><span class="fare-cal-date cal-day-num">${d}</span>${holName}</span>
        <span class="fare-cal-full-date">${fullDateLabel(ds)}${info ? `<b class="fare-cal-hol-tag">${escapeHtml(info.name)}</b>` : ''}</span>
        <span class="fare-cal-price cal-day-price">${typeof costPriceHtml === 'function' ? costPriceHtml(deal) : 'NT$' + deal.total_twd.toLocaleString()}</span>
        <span class="fare-cal-meta">${dest} · ${deal.nights}晚</span>
        ${isBest ? '<span class="fare-cal-badge">最低</span>' : ''}
      </button>`;
    } else {
      // 沒票價的日子也要標連假：漏標的話，「這段沒價格」會被誤讀成「這段不是假期」。
      cells += `<div class="fare-cal-cell cal-day${holCls}"${holTip}>
        <span class="fare-cal-daytop"><span class="fare-cal-date cal-day-num">${d}</span>${holName}</span>
      </div>`;
    }
  }

  // 這一排永遠都畫，就算沒有連假也一樣：一來每個月的日期格才會對齊（少了這排，
  // 有連假的月份會比隔壁矮一截），二來空著跟「沒有」長得一樣，看的人分不出是
  // 沒假還是這功能壞了。
  //
  // 「無國定連假」和「行事曆還沒公布」要分開講 —— 掃描窗口拉到未來一年就會走到
  // 官方還沒公布的年份，那時說「無國定連假」是騙人的。
  const holPieces = monthHolidays.map(h => `
        <span class="fare-cal-hol-chip" title="${escapeHtml(h.note || '')}">
          <b>${escapeHtml(h.name)}</b>${holidayRangeLabel(h)} · ${h.days}天
        </span>`);
  if (!publishedYears.includes(year)) {
    holPieces.push(`<span class="fare-cal-hol-none">${year} 年行事曆尚未公布</span>`);
  } else if (!monthHolidays.length) {
    holPieces.push('<span class="fare-cal-hol-none">無國定連假</span>');
  }
  const holChips = `<div class="fare-cal-hol-row">${holPieces.join('')}</div>`;

  return `<div class="fare-cal-month cal-month">
    <div class="fare-cal-month-title cal-month-title"><span>${title}</span><span class="fare-cal-month-count">${activeDays} 個日期</span></div>
    ${holChips}
    <div class="fare-cal-grid cal-grid">${dowRow}${cells}</div>
  </div>`;
}

// ---- Vacation price history ----
// A combo is two one-way legs paired at request time, so it has no tracked
// flight id and /api/flights/{id}/history cannot serve it. /api/vacations/history
// realigns both legs day by day instead. Fetched lazily when a date or row opens.
const _histCache = new Map();
let _histToken = 0;

function comboKey(d) { return `${d.dest}:${d.depart}:${d.return}`; }

function shortDay(iso) {
  const [, m, d] = String(iso).split('-');
  return m ? `${Number(m)}/${Number(d)}` : iso;
}

function historySparkSvg(points, w = 118, h = 28) {
  if (!points || points.length < 2) return '';
  const vals = points.map(p => p.total_twd);
  const min = Math.min(...vals);
  const max = Math.max(...vals);
  const span = max - min || 1;
  const step = w / (points.length - 1);
  const y = v => h - 3 - ((v - min) / span) * (h - 6);
  const path = vals.map((v, i) => `${i ? 'L' : 'M'}${(i * step).toFixed(1)} ${y(v).toFixed(1)}`).join(' ');
  const lowIdx = vals.indexOf(min);
  const lastIdx = vals.length - 1;
  return `<svg class="hist-spark" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" role="img"
    aria-label="價格走勢：最低 NT$${min.toLocaleString()}，最新 NT$${vals[lastIdx].toLocaleString()}">
    <path class="hist-spark-line" d="${path}"/>
    <circle class="hist-spark-low" cx="${(lowIdx * step).toFixed(1)}" cy="${y(min).toFixed(1)}" r="2.4"/>
    <circle class="hist-spark-now" cx="${(lastIdx * step).toFixed(1)}" cy="${y(vals[lastIdx]).toFixed(1)}" r="2.4"/>
  </svg>`;
}

function histStance(entry) {
  const pct = entry.pct_from_low;
  if (entry.is_low) return { cls: 'hist-low', short: '▼ 歷史最低', long: '▼ 目前是歷史最低' };
  // pct is rounded to one decimal, so 0.0 means "within rounding of the low"
  // rather than a genuine +0% — say so instead of printing a bare +0%.
  if (pct <= 0) return { cls: 'hist-good', short: '≈ 平低點', long: '幾乎等於歷史最低' };
  return pct <= 5
    ? { cls: 'hist-good', short: `+${pct}%`, long: `接近低點 +${pct}%` }
    : { cls: 'hist-high', short: `+${pct}%`, long: `高於低點 +${pct}%` };
}

// The total alone doesn't say which half moved. Break both the low point and
// the latest point into their two legs so a gap can be blamed on one of them.
function historyBreakdown(entry) {
  const pts = entry.points || [];
  if (pts.length < 2) return '';
  const low = pts.reduce((a, b) => (b.total_twd < a.total_twd ? b : a));
  const now = pts[pts.length - 1];
  const leg = (nowVal, lowVal) => {
    const diff = nowVal - lowVal;
    if (diff === 0) return `<strong>NT$${nowVal.toLocaleString()}</strong> <span class="hist-leg-cool">同低點</span>`;
    const cls = diff > 0 ? 'hist-leg-hot' : 'hist-leg-cool';
    const sign = diff > 0 ? '+' : '−';
    return `<strong>NT$${nowVal.toLocaleString()}</strong> <span class="${cls}">${sign}${Math.abs(diff).toLocaleString()}</span>`;
  };
  return `<div class="hist-break">
    <div class="hist-break-row">
      <span class="hist-break-tag">最低 ${shortDay(low.date)}</span>
      <span class="hist-break-total">NT$${low.total_twd.toLocaleString()}</span>
      <span class="hist-break-leg">去 <strong>NT$${low.out_twd.toLocaleString()}</strong> ＋ 回 <strong>NT$${low.ret_twd.toLocaleString()}</strong></span>
    </div>
    <div class="hist-break-row">
      <span class="hist-break-tag">目前 ${shortDay(now.date)}</span>
      <span class="hist-break-total">NT$${now.total_twd.toLocaleString()}</span>
      <span class="hist-break-leg">去 ${leg(now.out_twd, low.out_twd)} ＋ 回 ${leg(now.ret_twd, low.ret_twd)}</span>
    </div>
  </div>`;
}

function historyFacts(entry) {
  if (!entry || !entry.observations) return '<span class="hist-muted">尚無歷史紀錄</span>';
  if (entry.observations < 2) return '<span class="hist-muted">僅 1 天紀錄，累積後顯示走勢</span>';
  const stance = histStance(entry);
  // 這條迷你走勢點得開（見 openHistoryDetail）。不寫出來的話，它跟旁邊的純文字
  // 長得一樣，沒人會想到可以點 —— 提示就掛在最右邊，跟走勢圖那邊用同一句話。
  return `${historySparkSvg(entry.points)}
    <span class="hist-facts">
      <span class="${stance.cls}">${stance.long}</span>
      <span>最低 NT$${entry.low_twd.toLocaleString()}（${shortDay(entry.low_date)}）</span>
      <span class="hist-muted">${entry.observations} 天紀錄 · ${shortDay(entry.first_date)} 起</span>
    </span>
    <span class="hist-open">每日價格 ›</span>
    ${historyBreakdown(entry)}`;
}

// Compact form of the same verdict for the deals table's own column, so the
// distance from the low is readable without opening the row.
function historyCell(entry) {
  if (!entry || !entry.observations) return '<span class="hist-cell-sub">無紀錄</span>';
  if (entry.observations < 2) return '<span class="hist-cell-sub">僅 1 天</span>';
  const stance = histStance(entry);
  return `<span class="hist-cell">
    <span class="hist-cell-main ${stance.cls}">${stance.short}</span>
    <span class="hist-cell-sub">低 NT$${entry.low_twd.toLocaleString()} · ${shortDay(entry.low_date)}</span>
  </span>`;
}

async function fetchVacationHistory(keys) {
  const missing = keys.filter(k => !_histCache.has(k));
  if (missing.length) {
    const res = await fetch(`${API}/api/vacations/history?combos=${encodeURIComponent(missing.join(','))}`);
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || res.statusText);
    (data.series || []).forEach(entry => _histCache.set(entry.key, entry));
    // Cache the misses too, or every reopen refetches combos the API has
    // nothing for.
    missing.forEach(k => { if (!_histCache.has(k)) _histCache.set(k, null); });
  }
  return keys.map(k => _histCache.get(k));
}

async function hydrateHistoryStrips(root, keys, token) {
  let failed = null;
  try {
    await fetchVacationHistory(keys);
  } catch (e) {
    failed = e;
  }
  if (token != null && token !== _histToken) return;  // popup moved to another date
  root.querySelectorAll('[data-hist]').forEach(el => {
    const entry = failed ? null : _histCache.get(el.dataset.hist);
    el.innerHTML = failed
      ? `<span class="hist-muted">歷史載入失敗：${failed.message}</span>`
      : historyFacts(entry);
    // 只有一天紀錄畫不出走勢，按鈕就別給按 —— 點開一片空白比不能點更難懂。
    if (el.tagName === 'BUTTON') el.disabled = !(entry && (entry.points || []).length >= 2);
  });
}

// One batched call fills the whole table's "vs 低點" column; it also warms
// _histCache, so expanding a row afterwards renders its strip instantly.
// Writes land on `root`'s own cells, so a re-render's stale response is inert.
async function hydrateHistoryCells(root, keys) {
  let failed = null;
  try {
    await fetchVacationHistory(keys);
  } catch (e) {
    failed = e;
  }
  root.querySelectorAll('[data-hist-cell]').forEach(el => {
    el.innerHTML = failed
      ? '<span class="hist-cell-sub">載入失敗</span>'
      : historyCell(_histCache.get(el.dataset.histCell));
  });
}

function showCalPopup(dateStr) {
  const deals = (window._dealsByDate || {})[dateStr] || [];
  if (!deals.length) return;
  showDealsPopup(fullDateLabel(dateStr), `${deals.length} 個行程選擇 · 依來回總價排列`, deals);
}

// 同一張抽屜服務日曆（同一天的各目的地）與地圖（同一目的地的各日期）。
function showDealsPopup(title, sub, deals) {
  if (!deals || !deals.length) return;

  document.getElementById('cal-popup-title').textContent = title;
  document.getElementById('cal-popup-sub').textContent = sub;

  const rows = deals.map(d => {
    const bookingUrl = d.booking_url || `${API}/api/gf-link?origin=TPE&dest=${d.dest}&date=${d.depart}&return_date=${d.return}`;
    const airline = [d.out_airline, d.ret_airline].filter(Boolean).join(' / ');
    // 追蹤看板來的組合已經有自己的歷史與買點建議，開抽屜比再查一次掃描歷史準確。
    const action = d._flightId
      ? `<button class="btn btn-ghost btn-sm" onclick="openTrackedFromCombo('${d._flightId}')">查看追蹤詳情</button>`
      : trackComboBtnHtml(d);
    // 迷你走勢本身就是入口：點下去開「每日價格」。追蹤來的組合資料在 _flightIndex，
    // 掃描來的要等 /api/vacations/history 回來才知道點不點得開（見 hydrateHistoryStrips）。
    const strip = d._flightId
      ? `<button type="button" class="hist-strip" onclick="openTrackedDetail('${d._flightId}')">${trackedComboFacts(d._flightId)}</button>`
      : `<button type="button" class="hist-strip" data-hist="${comboKey(d)}" disabled
           onclick="openHistoryDetail(this.dataset.hist)"><span class="hist-muted">載入歷史紀錄…</span></button>`;
    return `<div class="cal-popup-row">
      <div>
        <div class="cal-popup-route">${d.dest_label || d.dest} · ${d.nights}晚</div>
        <div class="cal-popup-meta">${fullDateLabel(d.depart)} → ${fullDateLabel(d.return)}</div>
        <div class="cal-popup-meta">${airline || '航空公司資料待更新'}</div>
      </div>
      <div>
        <div class="cal-popup-price">NT$${d.total_twd.toLocaleString()}</div>
        <a href="${bookingUrl}" target="_blank" rel="noopener" class="cal-popup-link">開啟航班頁面 ↗</a>
        <div style="margin-top:6px">${action}</div>
      </div>
      ${strip}
    </div>`;
  }).join('');

  const body = document.getElementById('cal-popup-body');
  body.innerHTML = rows;
  const backdrop = document.getElementById('cal-popup-backdrop');
  backdrop.classList.add('open');
  backdrop.setAttribute('aria-hidden', 'false');
  document.querySelector('.cal-popup-close')?.focus();

  hydrateTrackButtons(body);
  const token = ++_histToken;
  // 追蹤來的組合已經就地畫好歷史了，只有掃描組合需要再打 API。
  const scanKeys = deals.filter(d => !d._flightId).map(comboKey);
  if (scanKeys.length) hydrateHistoryStrips(body, scanKeys, token);
}

// 追蹤組合的歷史就在 /api/flights 的回應裡，直接畫，不必再打一次 API。
function trackedComboFacts(flightId) {
  const f = _flightIndex[flightId] || _trackedAllFlights.find(x => x.id === flightId);
  const pts = (f?.history || []).filter(h => h.best_price != null && h.best_price > 0);
  if (!pts.length) return '<span class="hist-muted">尚無價格記錄</span>';
  if (pts.length < 2) return '<span class="hist-muted">僅 1 筆記錄，累積後顯示走勢</span>';
  const prices = pts.map(p => p.best_price);
  const low = Math.min(...prices);
  const cur = prices[prices.length - 1];
  const pct = low > 0 ? ((cur - low) / low * 100).toFixed(1) : '0.0';
  const stance = cur <= low
    ? '<span class="hist-low">▼ 目前是歷史最低</span>'
    : `<span class="${(cur - low) / low <= 0.05 ? 'hist-good' : 'hist-high'}">高於低點 +${pct}%</span>`;
  return `<span class="hist-facts">
    ${stance}
    <span>最低 NT$${low.toLocaleString()}</span>
    <span class="hist-muted">${pts.length} 筆記錄</span>
  </span>`;
}

/* 掃描組合：/api/vacations/history 的逐日點就是每日價格，直接餵給共用的詳情視窗。
 * key 是 `目的地:去程日:回程日`，名稱與日期都從它身上拆得出來，不必再傳一份。 */
function openHistoryDetail(key) {
  const entry = _histCache.get(key);
  const pts = (entry && entry.points) || [];
  if (pts.length < 2) return;
  const [dest, depart, ret] = String(key).split(':');
  const name = _trendDestinationLabels[dest]
    || (typeof AIRPORT_NAMES === 'object' ? AIRPORT_NAMES[dest] : null)
    || dest;
  showTrackDetail({
    name,
    when: `${shortDay(depart)}→${shortDay(ret)}`,
    values: pts.map(p => p.total_twd),
    legs: pts.map(p => ({ out: p.out_twd, ret: p.ret_twd })),
  }, pts.map(p => p.date));
}

/* 追蹤組合：歷史在 /api/flights 的回應裡，一天可能有好幾筆掃描，取當天最低
 * ——「今天最便宜到多少」才是這張表在回答的問題。沒有去／回程拆分（追蹤存的是總價）。 */
function openTrackedDetail(flightId) {
  const f = _flightIndex[flightId] || _trackedAllFlights.find(x => x.id === flightId);
  const byDay = {};
  (f?.history || []).forEach(h => {
    if (h.best_price == null || h.best_price <= 0) return;
    const day = String(h.timestamp).slice(0, 10);
    if (byDay[day] == null || h.best_price < byDay[day]) byDay[day] = h.best_price;
  });
  const days = Object.keys(byDay).sort();
  if (days.length < 2) return;
  const dest = typeof tripAirport === 'function' ? tripAirport(f) : f?.dest;
  showTrackDetail({
    name: (typeof AIRPORT_NAMES === 'object' ? AIRPORT_NAMES[dest] : null) || dest || '追蹤航班',
    when: f?.date && f?.return_date ? `${shortDay(f.date)}→${shortDay(f.return_date)}` : '追蹤',
    values: days.map(d => byDay[d]),
  }, days);
}

function openTrackedFromCombo(flightId) {
  hideTrendCalendarPopup();
  const f = _flightIndex[flightId] || _trackedAllFlights.find(x => x.id === flightId);
  if (f) openDrawer(f);
}

function hideTrendCalendarPopup() {
  const backdrop = document.getElementById('cal-popup-backdrop');
  backdrop?.classList.remove('open');
  backdrop?.setAttribute('aria-hidden', 'true');
}

// 這頁有兩層浮層：日期抽屜，以及疊在它上面的「每日價格」。Esc 一次只收最上面
// 那層，所以判斷寫在同一個 listener 裡（分成兩個各自判斷會收掉兩層）。
document.addEventListener('keydown', event => {
  if (event.key !== 'Escape') return;
  if (typeof isTrackDetailOpen === 'function' && isTrackDetailOpen()) {
    hideTrackDetail();
    return;
  }
  hideTrendCalendarPopup();
});

// 出發／回程這種單純的起訖配對搬到 core.js 的 setupDateRangePair() 統一登記，
// 全站八組表單用的是同一份邏輯。這頁自己的 tr-start/tr-end 與日期篩選另有
// 區間上限與 scope 邊界要夾，留在 onTrendRangeInput()／syncTrendDateBounds()。
