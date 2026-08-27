// Keep API requests on the same origin as the page.  When Flight Claw is
// opened through the Arthur gateway it lives under /flight/; when opened
// directly it lives at /.  A hard-coded localhost URL points at the
// viewer's own machine and is also blocked as mixed content over HTTPS.
const API = window.location.pathname.startsWith('/flight/')
  ? `${window.location.origin}/flight`
  : window.location.origin;

// ---- Instance config ----
// 出發地／幣別／常用路線都由後端 /api/config 提供。以前這五個地方各自寫死 'TPE'，
// 所以只要不是從台北出發的人，看到的 UI 描述的是別人的行程。
const CONFIG = { home_origin: 'TPE', currency: 'TWD', locale: 'zh-TW',
                 quick_routes: ['NRT', 'KIX', 'ICN'] };

function applyConfigToUI() {
  document.querySelectorAll('[data-origin-placeholder]').forEach(el => {
    el.placeholder = CONFIG.home_origin;
  });
  const quick = document.getElementById('quick-routes');
  if (quick) {
    quick.innerHTML = (CONFIG.quick_routes || []).map(dest =>
      `<button class="quick-route" onclick="setSearchRoute('${CONFIG.home_origin}','${dest}')">`
      + `${CONFIG.home_origin} → ${dest}</button>`
    ).join('');
  }
}

// Defaults above keep the UI usable if this request fails.
const configReady = fetch(`${API}/api/config`)
  .then(res => res.ok ? res.json() : null)
  .then(data => { if (data) Object.assign(CONFIG, data); })
  .catch(() => {})
  .then(applyConfigToUI);

// ---- Helpers ----
// Backend always returns prices in TWD
function fmt(price) {
  if (price == null) return '—';
  return 'NT$' + Math.round(price).toLocaleString();
}

function fmtDate(d) {
  if (!d) return '';
  return new Date(d).toLocaleDateString('zh-TW', { year:'numeric', month:'short', day:'numeric' });
}

function fmtDuration(mins) {
  if (!mins) return '';
  return `${Math.floor(mins/60)}h ${mins%60}m`;
}

function adviceTag(analysis) {
  if (!analysis) return '<span class="tag wait">WAIT</span>';
  if (analysis.action === 'BUY_NOW') return `<span class="tag buy">建議買入 · ${analysis.score}</span>`;
  if (analysis.action === 'WATCH') return `<span class="tag watch">密切觀察 · ${analysis.score}</span>`;
  return `<span class="tag wait">先等等 · ${analysis.score}</span>`;
}

/* Legacy inline-notice helper. New code should call inlineError()
 * (notifications.js), which is the same thing with the message escaped;
 * this one keeps innerHTML because a handful of existing call sites pass
 * markup, and silently escaping them would render tags as literal text. */
function notice(elId, msg, type='error') {
  const el = document.getElementById(elId);
  if (!el) return;
  if (!msg) { el.innerHTML = ''; return; }
  el.innerHTML = `<div class="notice ${type}">${msg}</div>`;
}

function setLoading(btnId, loading) {
  const btn = document.getElementById(btnId);
  if (loading) {
    btn.disabled = true;
    btn._orig = btn.innerHTML;
    btn.innerHTML = `<span class="spinner"></span>` + btn._orig;
  } else {
    btn.disabled = false;
    btn.innerHTML = btn._orig || btn.innerHTML;
  }
}

function setSearchRoute(origin, dest) {
  document.getElementById('s-origin').value = origin;
  document.getElementById('s-dest').value = dest;
}

/* Escape a value for interpolation into an HTML template string.

   Route names, airline names and error messages all reach the DOM through
   template literals; anything not passed through here is an injection waiting
   for a destination name with an ampersand in it. */
function escapeHtml(value) {
  const div = document.createElement('div');
  div.textContent = value == null ? '' : String(value);
  return div.innerHTML;
}

/* ---- 日期區間 ----
 *
 * 起訖成對的 <input type="date">：結束日一定要落在起始日之後。只在按下送出時
 * 才檢查，等於讓人先在日曆裡選完一個不可能的日期、才被一句錯誤打回；這裡把
 * 結束日的 min 綁在起始日上，日曆裡那幾天直接點不到，已經填好的結束日被新的
 * 起始日超車時就往後推到最小合法值。
 *
 * minNights=0 是「同一天可以」（當日來回的機票、只是圈一段範圍的區間搜尋），
 * minNights=1 是「至少差一天」（住宿：退房不可能和入住同一天）。
 *
 * 值被程式塞進去時不一定有 change 事件（模板帶入、預填、連假跳轉），min 會停在
 * 舊值 —— 所以在結束日聚焦時再補一次，另外開 syncDateRangePairs() 給那些直接
 * 寫 .value 的地方呼叫。 */
const _dateRangePairSyncs = [];

function addDaysISO(iso, days) {
  // 正午起算，夏令時間才不會把日期整個推掉一天。
  const d = new Date(`${iso}T12:00:00`);
  d.setDate(d.getDate() + days);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

function setupDateRangePair(startId, endId, { minNights = 0 } = {}) {
  const startEl = document.getElementById(startId);
  const endEl = document.getElementById(endId);
  if (!startEl || !endEl) return;

  const sync = () => {
    if (!startEl.value) { endEl.min = ''; return; }
    const floor = minNights ? addDaysISO(startEl.value, minNights) : startEl.value;
    endEl.min = floor;
    if (endEl.value && endEl.value < floor) {
      endEl.value = floor;
      // 有些欄位（住宿摘要、趨勢區間）靠 change 重算，補一個事件出去。
      endEl.dispatchEvent(new Event('change', { bubbles: true }));
    }
  };

  startEl.addEventListener('change', sync);
  endEl.addEventListener('focus', sync);
  _dateRangePairSyncs.push(sync);
  sync();
}

/* 直接寫 .value（沒有 change 事件）之後呼叫，讓下界跟上。 */
function syncDateRangePairs() { _dateRangePairSyncs.forEach(fn => fn()); }

/* 全站的起訖日期配對集中在這裡，新增一組表單時順手加一行就好。
 * 趨勢分頁的 tr-start/tr-end 與 tr-date-start/tr-date-end 不在這裡 ——
 * 它們有自己的區間上限與 scope 邊界要夾，寫在 trends.js。 */
setupDateRangePair('s-date', 's-return');                    // 搜尋：出發／回程
setupDateRangePair('m-date', 'm-return');                    // 新增追蹤：去程／回程
setupDateRangePair('st-checkin', 'st-checkout', { minNights: 1 });  // 住宿：入住／退房
setupDateRangePair('lv-from', 'lv-to');                      // 假期探索：請假區間
setupDateRangePair('ds-from', 'ds-to');                      // 我不知道要去哪：區間
setupDateRangePair('cmp-depart', 'cmp-return');              // 方案比較：出發／回程
setupDateRangePair('trip-new-depart', 'trip-new-return');    // 手動新增旅程
