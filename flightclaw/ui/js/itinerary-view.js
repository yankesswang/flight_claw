// ================= 當地行程・展示模式 =================
// 編輯模式（itinerary.js）是給「正在排」的人用的：控制項密、每一列都能改。
// 這個檔案是給「要看」的人用的 —— 自己出發前掃一眼，或是拿給同行的人看。
// 兩種模式讀的是同一份 /api/trips/{id}/itinerary，差別只在怎麼畫。
//
// 這裡不放任何會改資料的按鈕。展示模式按到東西會改行程，是那種讓人不敢把畫面
// 轉過去給別人看的設計。

const ITV_KIND = {
  sight: '景點', food: '用餐', shop: '購物', activity: '體驗',
  rest: '休息', transport: '交通', stay: '住宿',
};
const ITV_MODE = { WALK: '步行', DRIVE: '開車', TRANSIT: '大眾運輸', BICYCLE: '騎車' };

function itvPhotoUrl(name, width) {
  return `${API}/api/maps/photo?name=${encodeURIComponent(name)}&max_width=${width}`;
}

function itineraryViewHtml(plan) {
  const days = plan.days.filter(d => d.items.length || d.overflow.length);
  if (!days.length) {
    return `<div class="plan-empty">還沒有安排。切到「編輯」加幾個地點，或用搜尋找。</div>`;
  }
  return `
    <div class="itv">
      ${itvShapeHtml(plan)}
      <div class="itv-note">${escapeHtml(plan.basis_note)}</div>
      ${days.map(itvDayHtml).join('')}
    </div>`;
}

/* ---------- 整趟的形狀 ----------
   「我這趟到底只在京都嗎」以前要一天一天看完自己數，而十五天沒有人數得完 ——
   於是「十五天都在同一個城市」這件事就一直沒有被任何一個畫面說出來。 */

function itvShapeHtml(plan) {
  const areas = plan.areas || [];
  if (!areas.length && !(typeof itmapOverviewHtml === 'function')) return '';
  const named = areas.filter(a => a.name && a.name !== '未指定');
  const away = named.filter(a => a.kind === 'excursion');
  const summary = named.length ? `
    <div class="itv-areas">
      ${named.map(area => `
        <span class="itv-area ${area.kind === 'excursion' ? 'away' : ''}"
              title="${area.days.map(d => `Day ${d}`).join('、')}">
          ${escapeHtml(area.name)}
          <b>${area.days.length} 天</b>
          ${area.one_way_min ? `<span class="ride">單程 ${itvMinutes(area.one_way_min)}</span>` : ''}
        </span>`).join('')}
    </div>
    <div class="itv-shape-note">
      ${plan.days.length} 天分佈在 ${named.length} 個區域${
        away.length ? `，其中 ${away.length} 個是當日來回（車程已經從那幾天的時間裡扣掉）`
                    : '，全部都在基地城市裡'}。
    </div>` : '';
  const map = typeof itmapOverviewHtml === 'function' ? itmapOverviewHtml() : '';
  if (!summary && !map) return '';
  return `<section class="itv-shape">
    <div class="itv-shape-h">整趟的範圍</div>
    ${map}${summary}
  </section>`;
}

function itvDayHtml(day) {
  const t = day.totals;
  const first = day.items.find(i => i.planned_start);
  const summary = [
    t.count ? `<b>${t.count}</b> 個點` : null,
    first && t.end_time ? `<b>${escapeHtml(first.planned_start)}</b>–<b>${escapeHtml(t.end_time)}</b>` : null,
    t.travel_text ? `移動 <b>${escapeHtml(t.travel_text)}</b>` : null,
    t.meal_min ? `吃飯 <b>${itvMinutes(t.meal_min)}</b>` : null,
    t.wait_min ? `等候 <b>${t.wait_min}</b> 分` : null,
  ].filter(Boolean).join(' · ');

  // 警告照 API 給的順序講。展示模式一樣要講 —— 一份不說「這家當天公休」的行程，
  // 比一份沒有行程更糟，因為它看起來已經確認過了。
  const notes = (day.warnings || []).map(w =>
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
    if (entry.meal) return itvMealHtml(entry.meal);
    const item = entry.item;
    const from = shown === 0 ? (day.anchor && day.anchor.name) || '出發點' : null;
    shown += 1;
    // 第一站的 leg_in 是「從住宿出發」那一段。不畫的話，09:00 出門卻 09:10 才到
    // 第一個點，中間那十分鐘就憑空消失了 —— 而那正是使用者要知道幾點該出門的依據。
    return (item.leg_in ? itvLegHtml(item.leg_in, from) : '') + itvStopHtml(item, shown);
  }).join('') + unplaced.map((item, index) => itvStopHtml(item, shown + index + 1)).join('');

  const overflow = day.overflow.length ? `
    <div class="itv-over">
      <div class="itv-over-h">這天沒排進去的 ${day.overflow.length} 個</div>
      ${day.overflow.map(o => `
        <div class="itv-over-row">${escapeHtml(o.name)}
          <span class="why">— ${escapeHtml(o.reason || '塞不下')}</span></div>`).join('')}
    </div>` : '';

  const area = day.area || null;
  // 地圖模組沒載到的時候**要講**，不能靜靜不畫。
  // 這是實際發生過的：script 標籤是這一輪才加進 index.html 的，而使用者的分頁是
  // 改動之前開的 —— 於是 `typeof itmapForDay` 是 false，整塊地圖無聲消失，
  // 畫面看起來就只是「這個功能沒做」。專案自己的規則：一個沉默的缺席跟一個壞掉的
  // 功能，從使用者那邊看起來一模一樣。
  const map = typeof itmapForDay === 'function'
    ? itmapForDay(day.day_index)
    : `<div class="itmap-embed-off">路線圖的程式沒有載到（這一頁可能是更新前開的）——
         重新整理一次（Cmd/Ctrl + Shift + R）就會出現。</div>`;

  return `
    <section class="itv-day">
      <div class="itv-day-head">
        <span class="itv-day-n">${day.day_index}</span>
        <span class="itv-day-date">${day.date ? escapeHtml(day.date.slice(5).replace('-', '/')) : ''}${
          day.weekday_zh ? `（${day.weekday_zh}）` : ''}</span>
        ${area && area.name ? `<span class="itv-day-area ${
          area.kind === 'excursion' ? 'away' : ''}">${escapeHtml(area.name)}${
          area.kind === 'excursion' && area.one_way_min
            ? `<span class="ride">單程 ${itvMinutes(area.one_way_min)}</span>` : ''}</span>` : ''}
        ${day.anchor ? `<span class="itv-day-label">從 ${escapeHtml(day.anchor.name || '住宿')} 出發</span>` : ''}
        <span class="itv-day-sum">${summary}</span>
      </div>
      ${area && area.why ? `<div class="itv-day-why">AI 建議這一區：${escapeHtml(area.why)}</div>` : ''}
      ${notes}
      ${itvBarHtml(day)}
      ${map}
      ${stops || '<div class="itv-empty">這天還沒有安排。</div>'}
      ${itvHomeHtml(day)}
      ${overflow}
    </section>`;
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

function itvMealHtml(meal) {
  // 沒有指定餐廳的一餐，長得就要像「還沒決定」，而不是像一個已經排好的地點。
  return `
    <div class="itv-stop meal" aria-label="${escapeHtml(meal.label)} ${escapeHtml(meal.start)} 到 ${escapeHtml(meal.end)}">
      <div class="itv-time">${escapeHtml(meal.start)}
        <span class="to">${escapeHtml(meal.end)}</span></div>
      <div class="itv-body">
        <div class="itv-text">
          <div class="itv-stop-kicker">${icon('utensils', { size: 14 })} 用餐時段</div>
          <div class="itv-name">${escapeHtml(meal.label)} <span class="itv-undecided">還沒決定去哪</span></div>
          <div class="itv-meta">
            <span class="itv-tag">留了 ${itvMinutes(meal.minutes)}</span>
            <span>這段時間是留出來的 —— 找到想吃的店就把它加進來，時間會自己重算</span>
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
        <span>回${escapeHtml((day.anchor && day.anchor.name) || '住宿')}
          ${escapeHtml(t.return_text || '')}</span>
        <span>· 到 <b>${escapeHtml(t.home_by)}</b></span>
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

function itvStopHtml(item, sequence) {
  // 沒有照片就不留框。佔位圖跟真照片在版面上一樣重，使用者會以為那就是那個地方。
  const photo = item.photo_name ? `
    <div class="itv-photo">
      <img src="${itvPhotoUrl(item.photo_name, 640)}" alt="${escapeHtml(item.name)}"
           width="640" height="480" loading="lazy" decoding="async"
           onerror="itvPhotoFailed(this)">
      ${sequence ? `<span class="itv-photo-order" aria-hidden="true">${sequence}</span>` : ''}
      ${item.photo_attribution
        ? `<div class="itv-credit">${escapeHtml(item.photo_attribution)}／Google</div>` : ''}
    </div>` : '';

  const mapsUrl = item.place_id
    ? `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(item.name)}&query_place_id=${encodeURIComponent(item.place_id)}`
    : item.address
      ? `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(item.address)}` : '';
  const website = itvSafeHttpUrl(item.website);
  const actions = [
    mapsUrl ? `<a href="${escapeHtml(mapsUrl)}" target="_blank" rel="noopener noreferrer">
      ${icon('mapPin', { size: 15 })}<span>地圖</span>${icon('external', { size: 12 })}</a>` : '',
    website ? `<a href="${escapeHtml(website)}" target="_blank" rel="noopener noreferrer">
      <span>官網</span>${icon('external', { size: 12 })}</a>` : '',
  ].filter(Boolean).join('');

  const meta = [
    item.rating
      ? `<span class="itv-rating">★ ${item.rating}</span>${
          item.review_count ? `<span>（${item.review_count.toLocaleString()} 則）</span>` : ''}`
      : null,
    `<span class="itv-kind">${escapeHtml(item.primary_type || ITV_KIND[item.kind] || item.kind)}</span>`,
    item.meal_slot ? `<span class="itv-tag meal">${
      item.meal_slot === 'lunch' ? '午餐' : '晚餐'}</span>` : null,
    `<span>停留 ${itvMinutes(item.dwell_min)}</span>`,
    item.wait_min ? `<span class="itv-tag">到早了，等 ${item.wait_min} 分</span>` : null,
    item.closes_before_done ? `<span class="itv-tag warn">會待到打烊後</span>` : null,
    item.unroutable ? `<span class="itv-tag warn">沒有座標</span>` : null,
    item.locked ? `<span class="itv-tag">已釘選</span>` : null,
  ].filter(Boolean).join('');

  return `
    <article class="itv-stop kind-${escapeHtml(item.kind || 'sight')} ${photo ? 'has-photo' : ''}">
      <div class="itv-time">
        ${item.planned_start ? escapeHtml(item.planned_start) : '—'}
        ${item.planned_end ? `<span class="to">${escapeHtml(item.planned_end)}</span>` : ''}
      </div>
      <div class="itv-body">
        ${photo}
        <div class="itv-text">
          <div class="itv-stop-kicker">
            ${sequence ? `<span class="itv-order">第 ${sequence} 站</span>` : ''}
            <span>${escapeHtml(ITV_KIND[item.kind] || item.kind)}</span>
          </div>
          <div class="itv-name">${escapeHtml(item.name)}</div>
          <div class="itv-meta">${meta}</div>
          ${item.address ? `<div class="itv-address">${icon('mapPin', { size: 15 })}<span>${escapeHtml(item.address)}</span></div>` : ''}
          ${item.summary ? `<div class="itv-summary">${escapeHtml(item.summary)}</div>` : ''}
          ${item.note ? `<div class="itv-summary itv-personal-note">${escapeHtml(item.note)}</div>` : ''}
          ${actions ? `<div class="itv-links">${actions}</div>` : ''}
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
        ${leg.distance_text ? `<span>· ${escapeHtml(leg.distance_text)}</span>` : ''}
        ${est ? '<span class="itv-tag">估算</span>' : ''}
      </div>
    </div>`;
}

function itvMinutes(minutes) {
  if (!minutes) return '—';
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
