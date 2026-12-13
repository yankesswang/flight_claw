// ================= 當地行程・閱讀優先的編輯模式 =================
// 這個檔案先把整趟旅程整理成可以快速掃讀的時間軸，再把修改入口放在使用者需要的
// 地方：每天的設定在日標題、單站編輯在站名旁。搜尋、Agent 與批次操作仍由
// itinerary.js 負責；兩邊讀的是同一份 /api/trips/{id}/itinerary。

const ITV_KIND = {
  sight: '景點', food: '用餐', shop: '購物', activity: '體驗',
  rest: '休息', transport: '交通', stay: '住宿',
};
const ITV_MODE = { WALK: '步行', DRIVE: '開車', TRANSIT: '大眾運輸', BICYCLE: '騎車' };
let _itvDayObserver = null;

function itvPhotoUrl(name, width) {
  if (!name) return '';
  if (/^https?:\/\//i.test(name)) return name;
  return `${API}/api/maps/photo?name=${encodeURIComponent(name)}&max_width=${width}`;
}

/* 精簡／詳細。精簡是預設：一站一行（幾點、去哪、待多久），點一下才展開照片、
   介紹與筆記。一趟十六天、八十幾個點的行程，詳細模式要捲五萬像素才看得完 ——
   要知道「明天幾點去哪」的人不需要先讀完每一站的介紹。選擇記在這台瀏覽器。 */
function itvDensity() {
  try { return localStorage.getItem('fc.itv.density') === 'full' ? 'full' : 'compact'; }
  catch (_) { return 'compact'; }
}

function itvSetDensity(value) {
  try { localStorage.setItem('fc.itv.density', value); } catch (_) { /* 私密模式 */ }
  const root = document.querySelector('.itv');
  if (root) root.classList.toggle('is-compact', value === 'compact');
  document.querySelectorAll('.itv-density button').forEach(btn => {
    btn.setAttribute('aria-pressed', String(btn.dataset.density === value));
  });
  document.querySelectorAll('.itv-map-fold').forEach(d => { d.open = value === 'full'; });
}

function itvToggleStop(button) {
  const stop = button.closest('.itv-stop');
  if (!stop) return;
  const open = !stop.classList.contains('open');
  stop.classList.toggle('open', open);
  button.setAttribute('aria-expanded', String(open));
}

function itvDensityHtml() {
  const d = itvDensity();
  return `<div class="itv-density" role="group" aria-label="顯示方式">
    <button type="button" data-density="compact" aria-pressed="${d === 'compact'}"
      onclick="itvSetDensity('compact')">精簡</button>
    <button type="button" data-density="full" aria-pressed="${d === 'full'}"
      onclick="itvSetDensity('full')">詳細</button>
  </div>`;
}

function itineraryViewHtml(plan) {
  const planned = plan.days.some(d => d.items.length || d.overflow.length);
  const days = planned
    ? plan.days.filter(d => d.items.length || d.overflow.length || (d.bookings || []).length)
    : [];
  if (!days.length) {
    if (!plan.days.length) return '<div class="plan-empty">請從「更多」同步旅程天數。</div>';
    return `<section class="canvas-dates">
      <h3>${icon('calendar',{size:16})} ${escapeHtml(plan.days[0].date?.slice(0,7).replace('-', ' / ') || '行程日期')}</h3>
      <div>${plan.days.map(day => `
        <button type="button" onclick="itinAddItemModal(${day.day_index})"
          aria-label="第 ${day.day_index} 天，${escapeHtml(day.date)} 新增地點">
          <span>${day.weekday_zh ? '週' + escapeHtml(day.weekday_zh) : '第 ' + day.day_index + ' 天'}</span>
          <strong>${day.date ? escapeHtml(day.date.slice(day.date.slice(0,7) === plan.days[0].date?.slice(0,7) ? 8 : 5).replace('-', '/')) : day.day_index}</strong>
          ${icon('plus', {size:15})}
        </button>`).join('')}</div>
    </section>`;
  }
  const audit = itvAudit(plan, days);
  return `
    <div class="itv ${itvDensity() === 'compact' ? 'is-compact' : ''}">
      ${itvAuditHtml(audit, days)}
      <div class="itv-layout">
        <aside class="itv-side-nav" aria-label="行程日期">
          <div class="itv-side-nav-title"><span>行程日期</span><b>${days.length} 天</b></div>
          ${itvDayNavHtml(days, audit)}
        </aside>
        <div class="itv-content">
          <div class="route-extras">
          ${itvDensityHtml()}
          ${itvShapeHtml(plan)}
          ${itvTransitPassShellHtml(plan)}
          ${plan.basis_note ? `<details class="jp-inline-help itv-route-help"><summary>交通時間</summary><p>${escapeHtml(plan.basis_note)}</p></details>` : ''}
          </div>
          ${days.map(day => itvDayHtml(day, audit)).join('')}
        </div>
      </div>
    </div>`;
}

/* ---------- 整趟品質檢查 ----------
   17 天的行程不能要求使用者捲完 100 個點才知道哪一天有問題。這裡只讀 API 已經
   算好的資料，先回答「要先看哪幾天」，再讓日導覽直接跳過去。 */

function itvIsActionableWarning(text) {
  return /公休|超過|沒有座標|打烊|營業時間|沒排進|沒有排進|只能邊走邊吃|才到得了/.test(text || '');
}

function itvIsRouteBasisNote(text) {
  return /較遠的路段.*開車時間|開車時間.*下限|實際搭大眾運輸/.test(text || '');
}

function itvAudit(plan, days) {
  const problemDays = new Set();
  const lightDays = new Set();
  const seen = new Map();
  let overflowCount = 0;
  let warningCount = 0;

  days.forEach(day => {
    const actionable = (day.warnings || []).filter(itvIsActionableWarning);
    const flaggedItems = day.items.filter(item => item.closes_before_done || item.unroutable);
    const lateHome = day.totals && day.window_end && day.totals.home_by > day.window_end;
    overflowCount += day.overflow.length;
    warningCount += actionable.length;
    if (actionable.length || flaggedItems.length || lateHome || day.overflow.length) {
      problemDays.add(day.day_index);
    }
    if (day.budget && day.budget.actual && day.budget.actual.free_min >= 180) {
      lightDays.add(day.day_index);
    }
    [...day.items, ...day.overflow].forEach(item => {
      const key = item.place_id || `name:${String(item.name || '').trim().toLocaleLowerCase()}`;
      if (!key || key === 'name:') return;
      const rows = seen.get(key) || [];
      rows.push({ name: item.name, day: day.day_index });
      seen.set(key, rows);
    });
  });

  const duplicates = [...seen.values()].filter(rows => rows.length > 1);
  duplicates.forEach(rows => rows.forEach(row => problemDays.add(row.day)));
  return {
    problemDays, lightDays, duplicates, overflowCount, warningCount,
    stopCount: days.reduce((sum, day) => sum + day.items.length, 0),
  };
}

function itvAuditHtml(audit, days) {
  const problemCount = audit.problemDays.size;
  if (!problemCount && !audit.overflowCount && !audit.duplicates.length) return '';
  const status = problemCount ? 'needs-review' : 'ready';
  // 重複的地點以前是一串逗號分隔的長句，讀到第三個就分不出哪個 Day 屬於哪個地方。
  // 一個地方一張小卡、日次排在名字後面，掃過去就知道是哪幾天撞在一起。
  const dupes = audit.duplicates.slice(0, 4).map(rows => `
    <span class="itv-dup"><b>${escapeHtml(rows[0].name)}</b>
      <i>${rows.map(row => `D${row.day}`).join(' ')}</i></span>`).join('');
  return `<section class="itv-audit ${status}" aria-labelledby="itv-audit-title">
    ${problemCount ? `<button type="button" class="itv-audit-edit" id="itv-audit-title"
      onclick="itvJumpToDay(${[...audit.problemDays][0]})">${icon('warn',{size:15})} ${problemCount} 天需確認 ${icon('chevronRight',{size:14})}</button>`
      : `<h3 id="itv-audit-title">${audit.overflowCount ? `${audit.overflowCount} 項待安排` : '跨日重複地點'}</h3>`}
    ${problemCount && audit.overflowCount ? `<span class="itv-tag warn">候補 ${audit.overflowCount} 項</span>` : ''}
    ${audit.duplicates.length ? `<details class="itv-audit-detail">
      <summary>重複地點 ${audit.duplicates.length} 組</summary>
      ${dupes}${audit.duplicates.length > 4
        ? `<span class="itv-dup more">另 ${audit.duplicates.length - 4} 組</span>` : ''}
    </details>` : ''}
  </section>`;
}

function itvDayNavHtml(days, audit) {
  // 十七天有十六天需要確認的時候，「把要確認的那幾天畫成紅色」等於把整條導覽
  // 畫成紅色 —— 紅色就不再是警告，只是背景。所以狀態改用一個小紅點標在角上，
  // 框線維持安靜，被選中的那種紅才留給真的少數。
  return `<nav class="itv-day-nav" aria-label="快速跳到行程日期">
    <div class="itv-day-nav-list">
      ${days.map(day => {
        const state = audit.problemDays.has(day.day_index) ? 'problem'
          : audit.lightDays.has(day.day_index) ? 'light' : '';
        const location = day.area?.name?.split('・')[0] || `第 ${day.day_index} 天`;
        const date = day.date ? day.date.slice(5).replace('-', '/') : `D${day.day_index}`;
        return `<button type="button" class="itv-day-jump ${state}"
          data-itv-day="${day.day_index}" aria-current="${day.day_index === days[0].day_index}"
          onclick="itvJumpToDay(${day.day_index})"
          aria-label="第 ${day.day_index} 天，${date} ${escapeHtml(location).replaceAll('"', '&quot;')}${state === 'problem' ? '，需要確認' : ''}">
          <span>${escapeHtml(date)}</span><b>${escapeHtml(location)}</b>
        </button>`;
      }).join('')}
    </div>
  </nav>`;
}

function itvSetActiveDay(dayIndex) {
  document.querySelectorAll('.itv-day-jump').forEach(button => {
    const active = Number(button.dataset.itvDay) === dayIndex;
    button.setAttribute('aria-current', String(active));
    if (active) {
      const list = button.parentElement;
      const bounds = list.getBoundingClientRect();
      const rect = button.getBoundingClientRect();
      if (rect.left < bounds.left || rect.right > bounds.right) {
        list.scrollLeft += rect.left - bounds.left - (bounds.width - rect.width) / 2;
      }
    }
  });
}

function itvBindActiveDay() {
  if (_itvDayObserver) _itvDayObserver.disconnect();
  const days = [...document.querySelectorAll('.itv-day')];
  if (!days.length || typeof IntersectionObserver === 'undefined') return;
  _itvDayObserver = new IntersectionObserver(entries => {
    const visible = entries.filter(entry => entry.isIntersecting)
      .sort((a, b) => b.intersectionRatio - a.intersectionRatio)[0];
    if (visible) itvSetActiveDay(Number(visible.target.id.replace('itv-day-', '')));
  }, { rootMargin: '-28% 0px -58%', threshold: [0, .2, .5] });
  days.forEach(day => _itvDayObserver.observe(day));
}

function itvJumpToDay(dayIndex) {
  const target = document.getElementById(`itv-day-${dayIndex}`);
  if (!target) return;
  itvSetActiveDay(dayIndex);
  const alerts = target.querySelector('.itv-day-alerts');
  if (alerts) alerts.open = true;
  const reduced = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  target.scrollIntoView({ behavior: reduced ? 'auto' : 'smooth', block: 'start' });
  target.focus({ preventScroll: true });
}

/* ---------- 整趟的形狀 ----------
   「我這趟到底只在京都嗎」以前要一天一天看完自己數，而十五天沒有人數得完 ——
   於是「十五天都在同一個城市」這件事就一直沒有被任何一個畫面說出來。 */

function itvShapeHtml(plan) {
  const areas = (plan.areas || []).filter(a => a.name && a.name !== '未指定');
  // 地圖底下原本有兩份清單：D1…D17 的顏色圖例，跟一排區域小藥丸。兩份都在講
  // 「哪一天去哪一區」，於是誰都沒把它講清楚。合成一份 —— 區域是主詞，日次是
  // 它底下的徽章，而徽章的顏色就是地圖上那一天的顏色。
  // 螢幕上是真的街圖（itinerary-livemap.js 掛上去），印出來的是自繪那張 ——
  // 圖磚印不出來，而使用者會把行程印出來帶著走。
  const map = typeof itlmapContainerHtml === 'function'
    ? itlmapContainerHtml('overview', null, '整趟行程地圖') : '';
  const printMap = typeof itmapOverviewHtml === 'function'
    ? itmapOverviewHtml({ legend: false, printOnly: true }) : '';
  if (!areas.length && !map && !printMap) return '';

  const base = areas.filter(a => a.kind !== 'excursion')
    .sort((a, b) => (b.stops || 0) - (a.stops || 0));
  const away = areas.filter(a => a.kind === 'excursion')
    .sort((a, b) => (a.one_way_min || 0) - (b.one_way_min || 0));
  const awayDays = away.reduce((sum, a) => sum + (a.days || []).length, 0);

  const summary = areas.length ? `
    <div class="itv-shape-groups">
      ${itvAreaGroupHtml('基地城市', base)}
      ${itvAreaGroupHtml('當日來回', away)}
    </div>
` : '';

  return `<details class="itv-shape" ontoggle="if(this.open && typeof itlmapMountAll === 'function') itlmapMountAll()">
    <summary class="itv-shape-h">全程地圖
      <span>${plan.days.length} 天 · ${areas.length} 個區域${
        awayDays ? ` · ${awayDays} 天出遠門` : ''}</span></summary>
    ${map}${printMap}${summary}
  </details>`;
}

function itvAreaGroupHtml(title, areas) {
  if (!areas.length) return '';
  return `<div class="itv-area-group">
    <div class="itv-area-group-h">${title}<b>${areas.length}</b></div>
    <div class="itv-areas">${areas.map(itvAreaHtml).join('')}</div>
  </div>`;
}

function itvAreaHtml(area) {
  const away = area.kind === 'excursion';
  const days = (area.days || []).map(day => {
    // 顏色來自地圖模組，而地圖可能還沒載到 —— 沒有顏色的徽章仍然要看得出是徽章。
    const color = typeof itmapDayColor === 'function' ? itmapDayColor(day) : '';
    return `<b class="itv-area-day"${color ? ` style="--c:${color}"` : ''}>${day}</b>`;
  }).join('');
  const meta = [
    area.stops ? `${area.stops} 個點` : '',
    away && area.one_way_min ? `單程 ${itvMinutes(area.one_way_min)}` : '',
  ].filter(Boolean).join('・');
  return `<div class="itv-area ${away ? 'away' : ''}">
    <span class="itv-area-days" aria-label="${(area.days || []).map(d => `Day ${d}`).join('、')}"
      >${days}</span>
    <span class="itv-area-name">${escapeHtml(area.name)}</span>
    ${meta ? `<span class="itv-area-meta">${escapeHtml(meta)}</span>` : ''}
  </div>`;
}

function itvDayHtml(day, audit) {
  const t = day.totals;
  const first = day.items.find(i => i.planned_start);
  const summary = [
    t.count ? `<span><b>${t.count}</b> 站</span>` : null,
    first && t.end_time
      ? `<span><b>${escapeHtml(first.planned_start)}</b><i aria-hidden="true">→</i><b>${escapeHtml(t.end_time)}</b></span>`
      : null,
    t.travel_text ? `<span>移動 <b>${escapeHtml(t.travel_text)}</b></span>` : null,
    t.meal_min ? `<span>吃飯 <b>${itvMinutes(t.meal_min)}</b></span>` : null,
    t.wait_min ? `<span>等候 <b>${t.wait_min}</b> 分</span>` : null,
  ].filter(Boolean).join('');

  // 警告照 API 給的順序講。展示模式一樣要講 —— 一份不說「這家當天公休」的行程，
  // 比一份沒有行程更糟，因為它看起來已經確認過了。
  const repeated = (audit?.duplicates || []).filter(rows => rows.some(row => row.day === day.day_index))
    .map(rows => `${rows[0].name}：與第 ${rows.filter(row => row.day !== day.day_index).map(row => row.day).join('、')} 天重複`);
  const warnings = [...(day.warnings || []).filter(w => !itvIsRouteBasisNote(w)), ...repeated];
  const notes = warnings.map(w =>
    `<div class="itv-day-note ${/公休|超過|沒有座標|才到得了/.test(w) ? 'warn' : ''}">${escapeHtml(w)}</div>`
  ).join('');

  // 時間軸把「點」跟「吃飯留的時間」按時間混在一起排。
  // 分成兩區（先列景點、後面附一句「另外要吃兩頓飯」）就等於沒有排 —— 使用者要
  // 看的是「12:40 的時候我在做什麼」。
  const entries = [
    ...day.items.filter(i => i.planned_start).map(i => ({ at: i.planned_start, item: i })),
    ...(day.meals || []).map(m => ({ at: m.start, meal: m })),
  ].sort((a, b) => a.at < b.at ? -1 : a.at > b.at ? 1 : 0);
  const unplaced = day.items.filter(i => !i.planned_start);

  let shown = 0;
  const stops = entries.map(entry => {
    if (entry.meal) return itvMealHtml(entry.meal, day.day_index);
    const item = entry.item;
    const from = shown === 0 ? (day.anchor && day.anchor.name) || '出發點' : null;
    shown += 1;
    // 第一站的 leg_in 是「從住宿出發」那一段。不畫的話，09:00 出門卻 09:10 才到
    // 第一個點，中間那十分鐘就憑空消失了 —— 而那正是使用者要知道幾點該出門的依據。
    return (item.leg_in ? itvLegHtml(item.leg_in, from) : '') + itvStopHtml(item, shown);
  }).join('') + unplaced.map((item, index) => itvStopHtml(item, shown + index + 1)).join('');

  const overflow = day.overflow.length ? `
    <div class="itv-over">
      <div class="itv-over-h">候補 ${day.overflow.length} 項</div>
      ${day.overflow.map(o => `
        <div class="itv-over-row">
          <span>${escapeHtml(o.name)}</span>
          <span class="why">${escapeHtml(o.reason || '塞不下')}</span>
          <select onchange="itinMoveTo(${o.id}, this.value)">
            <option value="">移到…</option>
            ${_itin.days.map(d => d.day_index === day.day_index ? ''
              : `<option value="${d.day_index}">Day ${d.day_index}</option>`).join('')}
            <option value="null">退回候選</option>
          </select>
          <button type="button" onclick="itinDelete(${o.id})" title="刪除">✕</button>
        </div>`).join('')}
    </div>` : '';

  const area = day.area || null;
  // 地圖模組沒載到的時候**要講**，不能靜靜不畫。
  // 這是實際發生過的：script 標籤是這一輪才加進 index.html 的，而使用者的分頁是
  // 改動之前開的 —— 於是 `typeof itmapForDay` 是 false，整塊地圖無聲消失，
  // 畫面看起來就只是「這個功能沒做」。專案自己的規則：一個沉默的缺席跟一個壞掉的
  // 功能，從使用者那邊看起來一模一樣。
  const map = typeof itmapForDay === 'function'
    ? itmapForDay(day.day_index)
    : `<div class="itmap-embed-off">地圖載入失敗，請重新整理。</div>`;

  const bookings = itvBookingsHtml(day);
  const memo = day.note ? `<details class="itv-day-memo"><summary>這天的備註</summary>
    <div>${escapeHtml(day.note)}</div></details>` : '';
  const side = bookings || memo ? `<aside class="itv-day-side" aria-label="訂位與提醒">
    <div class="itv-day-side-title">訂位與提醒</div>${bookings}${memo}</aside>` : '';
  const dateLabel = day.date ? escapeHtml(day.date.slice(5).replace('-', '/')) : '';
  const place = area && area.name ? escapeHtml(area.name) : `第 ${day.day_index} 天`;

  return `
    <section class="itv-day ${audit && audit.problemDays.has(day.day_index) ? 'has-problem' : ''}"
      id="itv-day-${day.day_index}" tabindex="-1">
      <div class="itv-day-head">
        <div class="itv-day-heading">
          <div class="day-caption">第 ${day.day_index} 天　${dateLabel}${day.weekday_zh ? `（${escapeHtml(day.weekday_zh)}）` : ''}</div>
          <div class="itv-day-place">${place}${area && area.kind === 'excursion' && area.one_way_min
            ? `<span class="ride">單程 ${itvMinutes(area.one_way_min)}</span>` : ''}</div>
          <div class="itv-day-route">${
            day.anchor ? `<span>從 ${escapeHtml(day.anchor.name || '住宿')} 出發${
              day.end_anchor ? `，晚上住 ${escapeHtml(day.end_anchor.name || '新的住宿')}` : ''}</span>` : ''}</div>
        </div>
        <span class="itv-day-sum">${summary}</span>
        ${audit && audit.problemDays.has(day.day_index)
          ? '<span class="itv-day-status">需要確認</span>' : ''}
        <div class="itv-day-acts">
          <button type="button" onclick="itinAddItemModal(${day.day_index})"
            class="itv-add-stop" aria-label="第 ${day.day_index} 天加地點" title="加地點">${icon('plus',{size:16})} 加地點</button>
          <button type="button" aria-label="第 ${day.day_index} 天設定與路線" title="設定與路線"
            aria-controls="day-tools-${day.day_index}" aria-expanded="false"
            onclick="itinToggleSettings(this)">${icon('sliders',{size:18})}</button>
        </div>
      </div>
      <div id="day-tools-${day.day_index}" class="day-tools" hidden>
        <button type="button" class="btn btn-ghost" onclick="itinEditDay(${day.day_index})">時間與步調</button>
        <button type="button" class="btn btn-ghost" onclick="itinScheduleDay(${day.day_index})">重排順序</button>
        ${day.items.length > 1 ? `<button type="button" class="btn btn-ghost"
          onclick="itmapTrace(${day.day_index})" title="向 Google 查詢每段路線，會產生費用">描出路線（付費）</button>` : ''}
      </div>
      <div class="itv-day-content ${side ? 'has-side' : ''}">
        <div class="itv-day-main">
          <div class="day-info">
          ${area && area.why ? `<details class="jp-inline-help"><summary>區域簡介</summary><p>${escapeHtml(area.why)}</p></details>` : ''}
          ${notes ? `<details class="itv-day-alerts"><summary>${warnings.length} 項提醒</summary>${notes}</details>` : ''}
          ${itvBarHtml(day)}
          ${map ? `<details class="itv-map-fold" ${itvDensity() === 'full' ? 'open' : ''}>
            <summary>${icon('mapPin', { size: 14 })}這天的地圖</summary>${map}</details>` : ''}
          </div>
          <div class="itv-timeline">
            <div class="itv-line" data-drop="${day.day_index}">
              ${stops || '<div class="itv-empty">這天還沒有安排，點「加地點」排入第一站。</div>'}
            </div>
            ${itvHomeHtml(day)}
          </div>
          ${overflow}
          ${typeof bkNightHtml === 'function' ? bkNightHtml(day.date) : ''}
        </div>
        ${side}
      </div>
    </section>`;
}

/* ---------- 這一天已經訂好的事 ----------
   航班、入住退房、火車、餐廳訂位。它們的時間是固定的，排程不會動它們 ——
   所以要擺在那一天的最上面，讓使用者看行程的時候一眼對得上「19:00 有訂位，
   18:30 那個點來得及嗎」。在「住宿與訂位」改。 */

function itvBookingsHtml(day) {
  const list = day.bookings || [];
  if (!list.length) return '';
  const icons = typeof BK_KIND_ICON === 'object' ? BK_KIND_ICON : {};
  return `<div class="itv-bookings">${list.map(b => `
    <div class="itv-bk ${b.pending ? 'pending' : ''}">
      <span class="itv-bk-time">${b.time ? escapeHtml(b.time) : '—'}</span>
      <span class="itv-bk-ic">${icon(icons[b.kind] || 'ticket', { size: 14 })}</span>
      <span class="itv-bk-t">${escapeHtml(b.title)}${b.pending ? '<span class="itv-tag warn">待確認</span>' : ''}</span>
      ${b.detail ? `<span class="itv-bk-d">${escapeHtml(b.detail)}</span>` : ''}
    </div>`).join('')}</div>`;
}

/* ---------- 這一天的時間都花到哪去了 ----------
   一天有十二個小時，行程上寫著三個點。剩下的七個小時去哪了？以前這個問題在畫面上
   沒有答案，於是使用者只能猜 —— 而他猜的通常是「還能再塞兩個點」。 */

function itvBarHtml(day) {
  const actual = (day.budget && day.budget.actual) || null;
  if (!actual) return '';
  const parts = [
    { key: 'dwell', label: '待在景點', min: actual.dwell_min },
    { key: 'travel', label: '移動', min: actual.travel_min },
    { key: 'slack', label: '進出與緩衝', min: actual.slack_min },
    { key: 'meal', label: '吃飯', min: actual.meal_min },
    { key: 'wait', label: '等開門', min: actual.wait_min },
    { key: 'home', label: '回住宿', min: actual.return_min },
    { key: 'free', label: '還空著', min: actual.free_min },
  ].filter(p => p.min > 0);
  const total = parts.reduce((s, p) => s + p.min, 0);
  if (!total) return '';
  return `
    <div class="itv-bar">
      <div class="itv-bar-track">
        ${parts.map(p => `<span class="itv-seg ${p.key}"
          style="flex:${p.min}" title="${p.label} ${itvMinutes(p.min)}"></span>`).join('')}
      </div>
      <div class="itv-bar-keys">
        ${parts.map(p => `<span class="itv-bar-key"><i class="${p.key}"></i>${
          p.label} ${itvMinutes(p.min)}</span>`).join('')}
      </div>
    </div>`;
}

function itvMealHtml(meal, dayIndex) {
  // 沒有指定餐廳的一餐，長得就要像「還沒決定」，而且直接提供「選餐廳建議」按鈕。
  const pickBtn = dayIndex != null
    ? `<button type="button" class="btn btn-primary btn-sm itv-meal-pick-btn"
         onclick="itinPickMealModal(${dayIndex}, '${escapeHtml(meal.slot || 'lunch')}', '${escapeHtml(meal.label || '用餐')}')">
         ${icon('sparkles', { size: 13 })} 選餐廳建議</button>`
    : '';
  return `
    <div class="itv-stop meal" aria-label="${escapeHtml(meal.label)} ${escapeHtml(meal.start)} 到 ${escapeHtml(meal.end)}">
      <div class="itv-time">${escapeHtml(meal.start)}
        <span class="to">${escapeHtml(meal.end)}</span></div>
      <div class="itv-body">
        <div class="itv-text">
          <div class="itv-meal-row">
            <div>
              <div class="itv-stop-label">${icon('utensils', { size: 14 })}<span>用餐時段</span></div>
              <div class="itv-name">${escapeHtml(meal.label)} <span class="itv-undecided">未選餐廳</span></div>
              <div class="itv-meta">
                <span class="itv-tag">留了 ${itvMinutes(meal.minutes)}</span>
              </div>
            </div>
            ${pickBtn}
          </div>
        </div>
      </div>
    </div>`;
}

function itvHomeHtml(day) {
  const t = day.totals;
  if (!t || !t.return_min || !t.home_by) return '';
  const late = day.window_end && t.home_by > day.window_end;
  return `
    <div class="itv-leg home">
      <div></div>
      <div class="itv-leg-line ${late ? 'late' : ''}">
        <span class="itv-leg-icon">${icon('hotel', { title: '住宿', size: 16 })}</span>
        <span>回${escapeHtml((day.end_anchor && day.end_anchor.name)
          || (day.anchor && day.anchor.name) || '住宿')}
          ${escapeHtml(t.return_text || '')}</span>
        <span class="itv-leg-detail">抵達 <b>${escapeHtml(t.home_by)}</b></span>
        ${late ? '<span class="itv-tag warn">超過你設的結束時間</span>' : ''}
      </div>
    </div>`;
}

function itvSafeHttpUrl(value) {
  if (!value) return '';
  try {
    const url = new URL(value);
    return url.protocol === 'http:' || url.protocol === 'https:' ? url.href : '';
  } catch (_) {
    return '';
  }
}

function itvWebTipsHtml(item) {
  // 只有 sight/activity 補過在地資訊才會有這兩個欄位（見 flightclaw/web_enrich.py）。
  // 每一條是固定分類的 {label, text}——沒 label 的舊資料退回純文字那一行，
  // 才不會讓補強過但還沒重新產生的舊資料在畫面上直接消失。
  //
  // 同一個 label 可能出現不只一次（例如「特色看點」最多兩條），所以先按 label
  // 分組，同一個 label 只印一次標籤、底下疊多行——不然畫面上會看到「特色看點」
  // 這四個字連續出現兩次，看起來像排版錯誤。
  if (!item.web_tips || !item.web_tips.length) return '';
  const sources = (item.web_sources || [])
    .map(itvSafeHttpUrl)
    .filter(Boolean);
  const order = [];
  const byLabel = new Map();
  for (const entry of item.web_tips) {
    const label = (entry && typeof entry === 'object' ? entry.label : null) || '';
    const text = entry && typeof entry === 'object' ? entry.text : entry;
    if (!text) continue;
    if (!byLabel.has(label)) { byLabel.set(label, []); order.push(label); }
    byLabel.get(label).push(text);
  }
  // 用全站既有的 .mini-table（usage.js／status.js／jobs.js 都是這個元件）
  // 呈現成表格——分類跟內容各一欄，比並排的 label/text 區塊更好掃視。
  const rows = order.map(label => {
    const texts = byLabel.get(label);
    return `<tr>
      <td class="itv-web-tips-label">${escapeHtml(label)}</td>
      <td>${texts.map(escapeHtml).join('<br>')}</td>
    </tr>`;
  }).join('');
  return `<div class="itv-web-tips">
    <div class="itv-web-tips-title">在地資訊</div>
    <table class="mini-table itv-web-tips-table"><tbody>${rows}</tbody></table>
    ${sources.length ? `<div class="itv-web-sources">資料來源：${
      sources.map((url, i) =>
        `<a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">[${i + 1}]</a>`
      ).join(' ')}</div>` : ''}
  </div>`;
}

function itvStopHtml(item, sequence) {
  // 沒有照片就不留框。佔位圖跟真照片在版面上一樣重，使用者會以為那就是那個地方。
  const creditText = item.photo_attribution
    ? (/wikimedia|wikipedia|osm/i.test(item.photo_attribution)
      ? item.photo_attribution
      : `${item.photo_attribution}／Google`)
    : '';
  const photo = item.photo_name ? `
    <div class="itv-photo">
      <img src="${escapeHtml(itvPhotoUrl(item.photo_name, 640))}" alt="${escapeHtml(item.name)}"
           width="640" height="480" loading="lazy" decoding="async"
           onerror="itvPhotoFailed(this)">
      ${creditText ? `<div class="itv-credit">${escapeHtml(creditText)}</div>` : ''}
    </div>` : '';

  const isGooglePid = item.place_id && !String(item.place_id).startsWith('osm:');
  const mapsUrl = isGooglePid
    ? `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(item.name)}&query_place_id=${encodeURIComponent(item.place_id)}`
    : (item.lat != null && item.lon != null)
      ? `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(`${item.lat},${item.lon}`)}`
      : item.address
        ? `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(item.address)}` : '';
  const website = itvSafeHttpUrl(item.website);
  // 編輯／釘選／刪除跟地圖／官網放進同一排、同一種按鈕外觀——它們是
  // 「隱藏的編輯入口」：平常跟連結長得一樣不顯眼，但 @media print 那條規則
  // 本來就會把 .itv-links 整排藏起來，所以印出來或截圖轉給別人看的那份，
  // 這排按鈕自動不會出現。
  const actions = [
    mapsUrl ? `<a href="${escapeHtml(mapsUrl)}" target="_blank" rel="noopener noreferrer">
      ${icon('mapPin', { size: 15 })}<span>地圖</span>${icon('external', { size: 12 })}</a>` : '',
    website ? `<a href="${escapeHtml(website)}" target="_blank" rel="noopener noreferrer">
      <span>官網</span>${icon('external', { size: 12 })}</a>` : '',
    `<button type="button" onclick="itinSuggestAlternatives(${item.id})"
      title="查看這區其他推薦地點並一鍵替換">${icon('sparkles', { size: 14 })}<span>換建議</span></button>`,
    `<button type="button" onclick="itinToggleLock(${item.id}, ${item.locked ? 'false' : 'true'})"
      title="${item.locked ? '已釘住：重排不會移走它，按一下取消' : '釘住：重排時一定保留這一站'}">
      ${icon('target', { size: 14 })}<span>${item.locked ? '已釘選' : '釘選'}</span></button>`,
    `<button type="button" onclick="itinEditItem(${item.id})"
      title="改名稱、類型、停留時間、安排哪一天、備註">${icon('pencil', { size: 14 })}<span>編輯</span></button>`,
    `<button type="button" onclick="itinDelete(${item.id})" title="刪除這一站">
      ${icon('trash', { size: 14 })}<span>刪除</span></button>`,
  ].filter(Boolean).join('');

  const previewText = item.summary || (item.note ? String(item.note).replace(/^AI 建議：/, '') : '');

  const meta = [
    item.rating
      ? `<span class="itv-rating">★ ${item.rating}${
          item.review_count ? `<small>${item.review_count.toLocaleString()} 則評論</small>` : ''}</span>`
      : null,
    item.meal_slot ? `<span class="itv-tag meal">${
      item.meal_slot === 'lunch' ? '午餐' : '晚餐'}</span>` : null,
    `<span class="itv-duration">停留 ${itvMinutes(item.dwell_min)}</span>`,
    item.wait_min ? `<span class="itv-tag">到早了，等 ${item.wait_min} 分</span>` : null,
    item.closes_before_done ? `<span class="itv-tag warn">會待到打烊後</span>` : null,
    item.unroutable ? `<span class="itv-tag warn">沒有座標</span>` : null,
    item.locked ? `<span class="itv-tag">已釘選</span>` : null,
    itvMealBadgesHtml(item),
  ].filter(Boolean).join('');

  return `
    <article class="itv-stop kind-${escapeHtml(item.kind || 'sight')} ${photo ? 'has-photo' : ''}"
             draggable="true" data-item="${item.id}"
             ondblclick="itinStopDblClick(event, ${item.id})" title="雙擊編輯這一站">
      <div class="itv-time">
        ${item.planned_start ? escapeHtml(item.planned_start) : '待排'}
        ${item.planned_end ? `<span class="to">${escapeHtml(item.planned_end)}</span>` : ''}
      </div>
      <div class="itv-body">
        ${photo}
        <div class="itv-text">
          <div class="itv-stop-row">
            <button type="button" class="itv-sum" aria-expanded="false" onclick="itvToggleStop(this)">
              <span class="itv-stop-label">
                ${sequence ? `<span class="itv-order" aria-label="第 ${sequence} 站">${sequence}</span>` : ''}
                <span>${escapeHtml(item.primary_type || ITV_KIND[item.kind] || item.kind)}</span>
              </span>
              <span class="itv-name">${escapeHtml(item.name)}</span>
              ${previewText ? `<span class="itv-preview">${escapeHtml(previewText)}</span>` : ''}
              <span class="itv-meta">${meta}</span>
              <span class="itv-chev" aria-hidden="true">${icon('chevronDown', { size: 16 })}</span>
            </button>
            <div class="itv-quick-actions">
              <button type="button" class="itv-quick-edit itv-quick-alt"
                onclick="event.stopPropagation(); itinSuggestAlternatives(${item.id})"
                aria-label="查看 ${escapeHtml(item.name)} 的其他建議" title="看其他建議並一鍵替換">
                ${icon('sparkles', { size: 14 })}<span>換建議</span>
              </button>
              <button type="button" class="itv-quick-edit"
                onclick="event.stopPropagation(); itinEditItem(${item.id})"
                aria-label="編輯 ${escapeHtml(item.name)}" title="編輯這一站">
                ${icon('pencil', { size: 14 })}<span>編輯</span>
              </button>
            </div>
          </div>
          <div class="itv-detail">
          ${item.address ? `<div class="itv-address">${icon('mapPin', { size: 15 })}<span>${escapeHtml(item.address)}</span></div>` : ''}
          ${item.summary ? `<div class="itv-summary itv-place-description">${escapeHtml(item.summary)}</div>` : ''}
          ${item.visit_tip ? `<div class="itv-visit-tip">
            <strong>${item.kind === 'food' ? '用餐安排' : '逛法建議'}</strong>
            <span>${escapeHtml(item.visit_tip)}</span>
          </div>` : ''}
          ${item.note ? `<div class="itv-summary itv-personal-note">${escapeHtml(item.note)}</div>` : ''}
          ${itvWebTipsHtml(item)}
          ${actions ? `<div class="itv-links">${actions}</div>` : ''}
          </div>
        </div>
      </div>
    </article>`;
}

function itvLegHtml(leg, from) {
  const mode = ITV_MODE[leg.travel_mode] || leg.travel_mode;
  const iconName = leg.travel_mode === 'WALK' ? 'walk'
    : leg.travel_mode === 'DRIVE' ? 'car' : 'train';
  // 估算值一定要看得出來是估算值。到了現場才發現差很多的人，不會怪自己看錯。
  const est = leg.basis === 'estimated';
  return `
    <div class="itv-leg">
      <div></div>
      <div class="itv-leg-line ${est ? 'est' : ''} ${from ? 'from-anchor' : ''}">
        <span class="itv-leg-icon">${icon(iconName, { title: mode, size: 16 })}</span>
        ${from ? `<span>從 ${escapeHtml(from)}</span>` : ''}
        <span>${est ? '~' : ''}${escapeHtml(leg.duration_text || '')} ${mode}</span>
        ${leg.distance_text ? `<span class="itv-leg-detail">${escapeHtml(leg.distance_text)}</span>` : ''}
        ${est ? '<span class="itv-tag">估算</span>' : ''}
      </div>
    </div>`;
}

function itvMinutes(minutes) {
  if (!minutes) return '0 分';
  if (minutes < 60) return `${minutes} 分`;
  const h = Math.floor(minutes / 60), m = minutes % 60;
  return m ? `${h} 小時 ${m} 分` : `${h} 小時`;
}

// 照片網址是會過期的（Google 那邊的 TTL）。過期就重解一次，只重試一次 ——
// 重試不停會把一張壞掉的圖變成一串計費呼叫。
function itvPhotoFailed(img) {
  if (img.dataset.retried) {
    img.closest('.itv-photo')?.remove();
    return;
  }
  img.dataset.retried = '1';
  img.src = img.src + '&refresh=true';
}

/* ---------- 智慧餐食徽章與提醒（P0-6） ---------- */

function itvMealBadgesHtml(item) {
  if (!item || item.kind !== 'food') return '';
  const tags = [];
  if (item.guide && item.guide.award) {
    tags.push(`<span class="itv-tag itv-guide-badge">${escapeHtml(item.guide.award)}</span>`);
  }
  if (item.signature_match) {
    tags.push(`<span class="itv-tag itv-sig-badge">${escapeHtml(item.signature_match)}</span>`);
  }
  if (item.divergence) {
    const isTrap = item.divergence.kind === 'tourist_trap';
    tags.push(`<span class="itv-tag ${isTrap ? 'warn' : 'good'}" title="${escapeHtml(item.divergence.detail || '')}">${escapeHtml(item.divergence.badge || (isTrap ? '觀光客高分警訊' : '在地人愛店'))}</span>`);
  }
  if (item.booking_alert) {
    tags.push(`<span class="itv-tag ${item.booking_alert.level === 'high' ? 'warn' : ''}" title="${escapeHtml(item.booking_alert.message || '')}">${escapeHtml(item.booking_alert.requires_reservation ? '需提前訂位' : (item.booking_alert.queue_estimate_min ? `預估排隊 ${item.booking_alert.queue_estimate_min} 分` : '熱門名店'))}</span>`);
  } else if (item.booking_difficulty === 'hard') {
    tags.push('<span class="itv-tag warn">需提前訂位</span>');
  } else if (item.queue_estimate_min && item.queue_estimate_min >= 25) {
    tags.push(`<span class="itv-tag">預估排隊 ${Number(item.queue_estimate_min)} 分</span>`);
  }
  return tags.join('');
}

/* ---------- 交通周遊券回本試算（P1-9） ---------- */

function itvTransitPassShellHtml(plan) {
  const tripId = plan && plan.trip && plan.trip.id ? String(plan.trip.id) : '';
  if (!tripId && !(plan && plan.transit_passes)) return '';
  const preloaded = plan && plan.transit_passes ? itvTransitPassHtml(plan.transit_passes) : '';
  const body = preloaded || '<div class="itv-transit-pass-body"><span class="spinner"></span> 試算周遊券與單程車資中…</div>';
  return `<details class="jp-inline-help itv-transit-passes" data-trip-id="${escapeHtml(tripId)}" ${preloaded ? 'data-loaded="1"' : ''} ontoggle="if(this.open && !this.dataset.loaded) itvLoadTransitPasses('${escapeHtml(tripId)}', this)">
    <summary>周遊券試算</summary>
    ${body}
  </details>`;
}

function itvTransitPassHtml(data) {
  if (!data) return '<div class="itv-transit-pass-empty">尚無試算資料</div>';
  const passes = data.passes || [];
  const baseJpy = Number(data.baseline_total_jpy || 0);
  const baseTwd = Number(data.baseline_total_twd || 0);
  const rows = passes.slice(0, 6).map(p => {
    const net = Number(p.net_savings_jpy || 0);
    const netStr = net >= 0 ? `+¥${net.toLocaleString()}` : `-¥${Math.abs(net).toLocaleString()}`;
    const cls = p.verdict === 'buy' ? 'good' : p.verdict === 'skip' ? 'dim' : '';
    const win = p.best_window ? `D${p.best_window.start_day}–D${p.best_window.end_day}` : '—';
    return `<tr>
      <td><b>${escapeHtml(p.name_zh || p.name || p.id)}</b><div class="meal-dim">${escapeHtml(win)}</div></td>
      <td class="num">¥${Number(p.price_jpy || 0).toLocaleString()}</td>
      <td class="num">¥${Number(p.covered_baseline_jpy || 0).toLocaleString()}</td>
      <td class="num ${cls}">${escapeHtml(netStr)}</td>
      <td><span class="itv-tag ${p.verdict === 'buy' ? 'good' : p.verdict === 'skip' ? '' : 'warn'}">${escapeHtml(p.verdict_label || '')}</span></td>
    </tr>`;
  }).join('');
  return `<div class="itv-transit-pass-body">
    <p class="itv-transit-summary">${escapeHtml(data.verdict_summary || '')}</p>
    <div class="itv-transit-baseline">預估單程總車資基準：<b>¥${baseJpy.toLocaleString()}</b>（約 NT$${baseTwd.toLocaleString()}）</div>
    ${rows ? `<table class="mini-table itv-transit-table">
      <thead><tr><th>周遊券</th><th class="num">票價</th><th class="num">可抵單程</th><th class="num">淨省</th><th>結論</th></tr></thead>
      <tbody>${rows}</tbody>
    </table>` : '<div class="itv-transit-pass-empty">此行程無適用周遊券。</div>'}
  </div>`;
}

async function itvLoadTransitPasses(tripId, detailsEl) {
  if (!tripId || !detailsEl || typeof fetch !== 'function' || typeof API === 'undefined') return;
  const target = detailsEl.querySelector('.itv-transit-pass-body') || detailsEl;
  try {
    const res = await fetch(`${API}/api/trips/${encodeURIComponent(tripId)}/transit-passes`);
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || res.statusText);
    detailsEl.dataset.loaded = '1';
    target.outerHTML = itvTransitPassHtml(data);
  } catch (e) {
    target.innerHTML = `<div class="notice error">周遊券試算失敗：${escapeHtml(e.message)}</div>`;
  }
}
