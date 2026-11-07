/* 今日機會 — the homepage answer to 「今天有沒有值得買的票」.
 *
 * The app used to open on a feature menu (world map, four view toggles, a
 * search form, an assistant). Everything you needed was there and none of it
 * was the thing you came for. This page leads with the answer and states its
 * own trustworthiness: how old the numbers are, and whether the last scan
 * actually finished — because a compelling price captured during a failed scan
 * two days ago is not a reason to act today.
 */

const SIGNAL_CLASS = { target: 'sig-target', new_low: 'sig-low', drop: 'sig-drop' };
// Mirrors today.SIGNAL_RANK on the server. Filtering happens client-side, so
// the recommended order has to be reproducible here or re-sorting a filtered
// list would disagree with the order the API sent.
const SIGNAL_RANK = { target: 3, new_low: 2, drop: 1 };

/* Sorting applies at BOTH levels — inside each region and to the regions
 * themselves, ordered by their best card. So "價格低到高" means the cheapest
 * fare is in the first group at the top, rather than buried in whichever
 * region happens to sort first geographically. */
const TODAY_SORTS = {
  recommended: {
    label: '推薦順序',
    // Same key the API ranks by: signal tier, then freshness, then score.
    key: card => [SIGNAL_RANK[card.signal] || 0, card.freshness.stale ? 0 : 1,
                  card.score, card.drop_pct || 0],
    desc: true,
  },
  price: { label: '價格低到高', key: card => [card.price], desc: false },
  drop: { label: '跌幅最大', key: card => [card.drop_pct ?? -999], desc: true },
  vs_median: {
    label: '低於中位數最多',
    key: card => [-(card.evidence?.vs_recent_median_pct ?? 0)],
    desc: true,
  },
  depart: { label: '出發日最近', key: card => [card.date], desc: false },
  updated: { label: '最近更新', key: card => [-(card.age_seconds ?? 1e12)], desc: true },
};

const SIGNAL_ORDER = ['target', 'new_low', 'drop'];

let _todayData = null;
let _todayFilter = { signals: new Set(), regions: new Set(), freshOnly: false, sort: 'recommended' };
/* Region sections default to "first one open, rest folded": twelve regions of
 * cards expanded is ten screens of scrolling, and the header alone (count,
 * signal badges, cheapest fare) is enough to decide whether a region is worth
 * opening. `_regionOverride` holds explicit user clicks so they survive a
 * filter change; `_regionMode` is the 全部展開／收合 escape hatch. */
let _regionMode = 'auto';           // auto | all | none
let _regionOverride = new Map();    // label -> true(open) / false(closed)

async function loadToday() {
  const host = document.getElementById('today-body');
  if (!host) return;
  if (!_todayData) host.innerHTML = '<div class="skeleton-block"></div>';
  try {
    const res = await fetch(`${API}/api/today?limit=3`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    _todayData = await res.json();
    renderToday();
  } catch (e) {
    host.innerHTML = '';
    inlineError('today-notice', `讀取今日機會失敗：${e.message}`);
  }
}

function renderToday() {
  const data = _todayData;
  if (!data) return;
  inlineError('today-notice', '');

  renderTodayHeadline(data);
  renderTodayData(data);
  // 住宿卡畫在機票卡之前：可改訂與取消期限都有截止日，而「跌了 8%」明天再說也沒差。
  if (typeof renderStayTodayCards === 'function') renderStayTodayCards(data);
  renderTodayFilters(data.all);

  const cards = sortCards(applyFilters(data.all));
  const host = document.getElementById('today-body');

  if (!data.all.length) {
    host.innerHTML = `<div class="today-empty">
      <div class="today-empty-title">目前沒有符合條件的機會</div>
      <div class="today-empty-sub">達到目標價、創觀測新低、或比上次下降 3% 以上的路線會出現在這裡。</div>
    </div>`;
  } else if (!cards.length) {
    host.innerHTML = `<div class="today-empty">
      <div class="today-empty-title">沒有符合篩選條件的機會</div>
      <div class="today-empty-sub">
        目前有 ${data.all.length} 個機會，但都被篩選掉了。
        <button class="btn btn-ghost btn-sm" onclick="clearTodayFilters()">清除篩選</button>
      </div>
    </div>`;
  } else {
    const groups = groupByRegion(cards);
    host.innerHTML = groups.map((group, i) => renderRegionGroup(group, i)).join('');
    fitMedianLabels();
  }

  // One footnote, not one per card: it is true of the whole page and repeating
  // it on every card only added text to read.
  document.getElementById('today-more').innerHTML =
    `<p class="today-footnote">
       票價隨時可能變動。以上判斷只根據已觀測到的價格，不保證未來走勢。
     </p>`;
}

/* Hide only the median labels that genuinely collide with the range labels
 * beside them. Measured rather than predicted: label width depends on how many
 * digits the fare has and track width depends on the viewport, so no fixed
 * percentage band is right for both a 3-column desktop grid and one card on a
 * phone. `visibility` rather than `display` because the label is absolutely
 * positioned — hiding it must not reflow the row it sits in. */
const MIN_LABEL_GAP = 6;

function fitMedianLabels() {
  document.querySelectorAll('#today-body .ppb-scale').forEach(row => {
    const mid = row.querySelector('.ppb-mid');
    const lo = row.querySelector('.ppb-lo');
    const hi = row.querySelector('.ppb-hi');
    if (!mid || !lo || !hi) return;
    mid.style.visibility = '';
    const m = mid.getBoundingClientRect();
    const collides = m.left - lo.getBoundingClientRect().right < MIN_LABEL_GAP
      || hi.getBoundingClientRect().left - m.right < MIN_LABEL_GAP;
    mid.style.visibility = collides ? 'hidden' : '';
  });
}

let _fitTimer = null;
window.addEventListener('resize', () => {
  clearTimeout(_fitTimer);
  _fitTimer = setTimeout(fitMedianLabels, 120);
});

// ---- filtering ----

/* Facet counts are computed against the *other* facets, so a chip never
 * advertises a number that turns out to be zero once you click it. */
function applyFilters(cards, { ignore = null } = {}) {
  const f = _todayFilter;
  return cards.filter(card => {
    if (ignore !== 'signals' && f.signals.size && !f.signals.has(card.signal)) return false;
    if (ignore !== 'regions' && f.regions.size && !f.regions.has(getContinent(card.destination))) return false;
    if (ignore !== 'fresh' && f.freshOnly && card.freshness.stale) return false;
    return true;
  });
}

function sortCards(cards) {
  const mode = TODAY_SORTS[_todayFilter.sort] || TODAY_SORTS.recommended;
  const dir = mode.desc ? -1 : 1;
  return [...cards].sort((a, b) => {
    const ka = mode.key(a);
    const kb = mode.key(b);
    for (let i = 0; i < ka.length; i += 1) {
      if (ka[i] < kb[i]) return -1 * dir;
      if (ka[i] > kb[i]) return 1 * dir;
    }
    return 0;
  });
}

function toggleTodayFacet(kind, value) {
  const set = _todayFilter[kind];
  if (set.has(value)) set.delete(value);
  else set.add(value);
  renderToday();
}

function setTodaySort(value) { _todayFilter.sort = value; renderToday(); }

function toggleTodayFresh() {
  _todayFilter.freshOnly = !_todayFilter.freshOnly;
  renderToday();
}

function clearTodayFilters() {
  _todayFilter = { signals: new Set(), regions: new Set(), freshOnly: false, sort: _todayFilter.sort };
  renderToday();
}

function hasActiveFilters() {
  const f = _todayFilter;
  return f.signals.size > 0 || f.regions.size > 0 || f.freshOnly;
}

function renderTodayFilters(all) {
  const host = document.getElementById('today-filters');
  if (!host) return;
  if (all.length < 2) { host.innerHTML = ''; return; }

  const f = _todayFilter;
  const signalCounts = countBy(applyFilters(all, { ignore: 'signals' }), c => c.signal);
  const regionCounts = countBy(applyFilters(all, { ignore: 'regions' }), c => getContinent(c.destination));

  const signalChips = SIGNAL_ORDER
    .filter(key => signalCounts[key] || f.signals.has(key))
    .map(key => chip(SIGNAL_LABELS_UI[key], signalCounts[key] || 0,
                     f.signals.has(key), `toggleTodayFacet('signals','${key}')`,
                     icon(SIGNAL_ICON[key], { size: 13 })))
    .join('');

  const regionChips = CONTINENT_ORDER
    .filter(name => regionCounts[name] || f.regions.has(name))
    .map(name => chip(name, regionCounts[name] || 0, f.regions.has(name),
                      `toggleTodayFacet('regions','${name}')`))
    .join('');

  const shown = applyFilters(all).length;
  const options = Object.entries(TODAY_SORTS)
    .map(([key, mode]) =>
      `<option value="${key}"${key === f.sort ? ' selected' : ''}>${mode.label}</option>`)
    .join('');

  host.innerHTML = `
    <div class="tf-row">
      <span class="tf-label">訊號</span>
      <div class="tf-chips">${signalChips || '<span class="tf-none">—</span>'}</div>
    </div>
    <div class="tf-row">
      <span class="tf-label">地區</span>
      <div class="tf-chips">${regionChips || '<span class="tf-none">—</span>'}</div>
    </div>
    <div class="tf-row tf-row-end">
      <span class="tf-label">排序</span>
      <select class="tf-select" onchange="setTodaySort(this.value)">${options}</select>
      <button class="btn btn-ghost btn-sm${f.freshOnly ? ' active-view' : ''}"
              onclick="toggleTodayFresh()" title="排除掃描失敗後保留的歷史價格">
        ${icon('clock', { size: 13 })}只看近期更新
      </button>
      <button class="btn btn-ghost btn-sm" onclick="setRegionMode('${_regionMode === 'all' ? 'none' : 'all'}')">
        ${_regionMode === 'all' ? '全部收合' : '全部展開'}
      </button>
      <span class="tf-count">顯示 <b>${shown}</b> / ${all.length} 個機會</span>
      ${hasActiveFilters()
        ? `<button class="btn btn-ghost btn-sm" onclick="clearTodayFilters()">清除篩選</button>` : ''}
    </div>`;
}

const SIGNAL_LABELS_UI = { target: '達到目標價', new_low: '今日新低', drop: '跌幅最大' };

function chip(label, count, active, onclick, iconHtml = '') {
  return `<button class="btn btn-ghost btn-sm${active ? ' active-view' : ''}"
                  onclick="${onclick}" aria-pressed="${active}">
    ${iconHtml}${escapeHtml(label)}<span class="scope-count">${count}</span>
  </button>`;
}

function countBy(items, keyFn) {
  return items.reduce((acc, item) => {
    const key = keyFn(item);
    acc[key] = (acc[key] || 0) + 1;
    return acc;
  }, {});
}

// ---- region grouping ----

/* Grouped by the fine-grained region (日本 九州, 韓國, 歐洲 南歐…), not by
 * continent: a watchlist that is mostly Japan would put 30 of 38 cards in one
 * 「東北亞」 bucket, which is the same undifferentiated wall the grouping was
 * meant to break up. The coarse continent is what the filter chips use — filter
 * broad (stay inside 東北亞), browse fine (see the region headers within it). */
function groupByRegion(cards) {
  const groups = new Map();
  cards.forEach(card => {
    const region = getRegion(card.destination);
    if (!groups.has(region.label)) {
      groups.set(region.label, { label: region.label, order: region.order, cards: [] });
    }
    groups.get(region.label).cards.push(card);
  });
  // Regions ordered by their own best card under the active sort, so whatever
  // you sorted by holds at the group level too. Ties fall back to geography.
  return [...groups.values()].sort((a, b) => {
    const ai = cards.indexOf(a.cards[0]);
    const bi = cards.indexOf(b.cards[0]);
    return ai !== bi ? ai - bi : a.order - b.order;
  });
}

function isRegionOpen(label, index) {
  if (_regionOverride.has(label)) return _regionOverride.get(label);
  if (_regionMode === 'all') return true;
  if (_regionMode === 'none') return false;
  return index === 0;
}

function toggleRegion(label, index) {
  _regionOverride.set(label, !isRegionOpen(label, index));
  renderToday();
}

function setRegionMode(mode) {
  _regionMode = mode;
  // A blanket expand/collapse supersedes earlier per-region clicks; leaving
  // them in place would make the button look broken on those sections.
  _regionOverride.clear();
  renderToday();
}

function renderRegionGroup(group, index) {
  const collapsed = !isRegionOpen(group.label, index);
  const cheapest = Math.min(...group.cards.map(c => c.price));
  const signals = countBy(group.cards, c => c.signal);
  const badges = SIGNAL_ORDER.filter(key => signals[key]).map(key =>
    `<span class="rg-sig ${SIGNAL_CLASS[key]}" title="${SIGNAL_LABELS_UI[key]}">
       ${icon(SIGNAL_ICON[key], { size: 12 })}${signals[key]}</span>`).join('');

  return `
  <section class="today-group${collapsed ? ' is-collapsed' : ''}">
    <button class="today-group-head" onclick="toggleRegion('${escapeHtml(group.label)}', ${index})"
            aria-expanded="${!collapsed}">
      <span class="rg-caret">${collapsed ? '▸' : '▾'}</span>
      <span class="rg-name">${escapeHtml(group.label)}</span>
      <span class="rg-count">${group.cards.length}</span>
      <span class="rg-badges">${badges}</span>
      <span class="rg-low">最低 NT$${cheapest.toLocaleString()}</span>
    </button>
    ${collapsed ? '' : `<div class="today-grid">${group.cards.map(todayCard).join('')}</div>`}
  </section>`;
}

const TONE_ICON = { act: 'check', watch: 'trendDown', quiet: 'clock' };

function renderTodayHeadline(data) {
  const el = document.getElementById('today-headline');
  const h = data.headline;
  // The API sends IATA codes because it has no airport-name table; swap in the
  // same short city names the cards use so the two do not read as different
  // places.
  const title = h.route
    ? escapeHtml(h.title.replace(
        `${h.route.origin} → ${h.route.destination}`,
        `${shortAirport(h.route.origin)} → ${shortAirport(h.route.destination)}`))
    : escapeHtml(h.title);
  el.className = `today-headline tone-${h.tone}`;
  el.innerHTML = `
    <span class="today-headline-mark">${icon(TONE_ICON[h.tone] || 'clock', { size: 20 })}</span>
    <div>
      <div class="today-headline-title">${title}</div>
      <div class="today-headline-detail">${escapeHtml(h.detail)}</div>
    </div>`;
}

function renderTodayData(data) {
  // Freshness and scan completeness belong beside the recommendations, not on a
  // separate page — they are part of reading a recommendation, not a diagnostic
  // you go looking for afterwards. Reduced to icon + number: the full sentence
  // (「每日追蹤刷新：4 小時前完成，成功 271 筆」) lives on the tooltip and on
  // the 系統狀態 page, which is where you go when the answer is "no".
  const chips = [
    `<span class="freshness-chip" title="目前追蹤的路線數">
       ${icon('route')}${data.data.tracked_routes}</span>`,
    `<span class="freshness-chip" title="最新一筆價格的擷取時間">
       ${icon('clock')}${escapeHtml(data.data.age_text)}</span>`,
  ];
  if (data.data.stale_cards) {
    chips.push(`<span class="freshness-chip stale" title="這些卡片顯示的是最後一次成功取得的價格">
      ${icon('warn')}${data.data.stale_cards} 筆快取</span>`);
  }
  const check = data.last_check;
  chips.push(`<span class="freshness-chip ${check.complete ? 'ok' : 'warn'}"
                    title="${escapeHtml(check.text)}">
    ${icon(check.complete ? 'check' : 'warn')}${check.complete ? '排程正常' : '排程待確認'}</span>`);

  document.getElementById('today-data').innerHTML = chips.join('')
    + `<button class="btn btn-ghost btn-sm" id="today-refresh" onclick="startRefresh()">
         ${icon('refresh')}刷新價格
       </button>`;
}

function freshnessBadge(freshness) {
  if (!freshness) return '';
  return `<span class="price-state state-${freshness.state}">${escapeHtml(freshness.label)}</span>`;
}

const SIGNAL_ICON = { target: 'target', new_low: 'newLow', drop: 'trendDown' };

/* 台北（桃園）→ 台北. The parenthetical disambiguates two airports in one city,
 * which the IATA code printed underneath already does — and on a card the long
 * form pushes the route onto two lines. */
function shortAirport(code) {
  const full = AIRPORT_NAMES[code];
  return full ? full.replace(/（.*$/, '') : code;
}

function compactDate(iso) {
  if (!iso) return '';
  return `${Number(iso.slice(5, 7))}/${Number(iso.slice(8, 10))}`;
}

function nightsBetween(depart, ret) {
  if (!depart || !ret) return null;
  const days = Math.round((new Date(ret) - new Date(depart)) / 86400000);
  return days > 0 ? days : null;
}

/* Where this fare sits between its own historical low and high, with the recent
 * median marked. This is the whole "is it cheap" judgement in one glance —
 * a marker pinned to the left edge says "cheapest ever observed" faster than
 * any sentence can, and the distance to the median tick is the size of the win.
 *
 * Hidden when there is no range to plot (one observation, or every observation
 * identical): a bar with the marker at 0% of a zero-width range would imply a
 * confidence the data does not support. */
function pricePositionBar(evidence) {
  if (!evidence || evidence.samples < 3) return '';
  const low = evidence.all_time_low;
  const high = evidence.all_time_high;
  const current = evidence.current;
  if (low == null || high == null || high <= low) return '';

  const pos = Math.max(0, Math.min(100, ((current - low) / (high - low)) * 100));
  const median = evidence.recent_median;
  const medianPos = median != null
    ? Math.max(0, Math.min(100, ((median - low) / (high - low)) * 100)) : null;

  const tick = medianPos != null
    ? `<span class="ppb-median" style="left:${medianPos}%"></span>` : '';
  // The tick gets a two-character caption, not the number: the label has to sit
  // under the tick to mean anything, and a full 「中位 61,830」 there collides
  // with the range labels at either end whenever the median is off-centre —
  // which, on a route with one deep outlier, it usually is. The value lives on
  // the bar's tooltip and in the delta chip beside the price.
  // Rendered unconditionally; fitMedianLabels() hides the ones that actually
  // overlap after layout. A percentage band guessed from typical label widths
  // was wrong in both directions — it hid the label on 25 of 38 cards while
  // still colliding on some — because the widths depend on the digit count and
  // the track width depends on the viewport.
  const midLabel = medianPos != null
    ? `<span class="ppb-mid" style="left:${medianPos}%">中位</span>` : '';
  // When the current price IS the all-time low, 「最低 18,219」 repeats the
  // figure printed twice as large directly above it. Drop it and let the
  // marker at the left edge say the same thing.
  const atLow = current <= low;

  const hint = median != null
    ? `價格區間 NT$${money(low)} – NT$${money(high)}，近 30 日中位數 NT$${money(median)}`
    : `價格區間 NT$${money(low)} – NT$${money(high)}`;

  return `
    <div class="ppb" title="${hint}">
      <div class="ppb-track">
        ${tick}
        <span class="ppb-dot" style="left:${pos}%"></span>
      </div>
      <div class="ppb-scale">
        <span class="ppb-lo">${atLow ? '最低' : `最低 ${money(low)}`}</span>
        ${midLabel}
        <span class="ppb-hi">最高 ${money(high)}</span>
      </div>
    </div>`;
}

function money(value) {
  return value == null ? '—' : Math.round(value).toLocaleString();
}

/* Sample count, observation window, days to departure — the three numbers that
 * decide how much the verdict is worth. Icons carry the labels so the row is
 * one line instead of a five-column table with captions. */
function metaRow(card) {
  const ev = card.evidence || {};
  if (!ev.samples) return '';
  const bits = [
    [icon('samples', { title: '資料點數' }), `${ev.samples} 筆`, `${ev.samples} 次觀測`],
    [icon('window', { title: '觀察期間' }),
     ev.observed_days ? `${ev.observed_days} 天` : '<1 天',
     `觀察了 ${ev.observed_days || 0} 天`],
  ];
  if (ev.days_to_departure != null) {
    bits.push([icon('plane', { title: '距出發' }), `${ev.days_to_departure} 天後`,
               `距出發還有 ${ev.days_to_departure} 天`]);
  }
  const confidence = card.confidence === 'LOW'
    ? `<span class="meta-cell low-conf" title="觀測資料偏少，判斷僅供參考">
         ${icon('warn')}資料偏少</span>` : '';
  return `<div class="today-meta-row">
    ${bits.map(([ic, text, label]) =>
      `<span class="meta-cell" title="${label}">${ic}${text}</span>`).join('')}
    ${confidence}
  </div>`;
}

function freshnessBadge(freshness) {
  if (!freshness) return '';
  return `<span class="price-state state-${freshness.state}">${escapeHtml(freshness.label)}</span>`;
}

function todayCard(card) {
  const ev = card.evidence || {};
  const nights = nightsBetween(card.date, card.return_date);
  const dates = card.return_date
    ? `${compactDate(card.date)}→${compactDate(card.return_date)}${nights ? ` · ${nights}晚` : ''}`
    : compactDate(card.date);

  // Headline delta is vs the recent median, not vs yesterday: a fare 12% below
  // yesterday can still be 30% above where this route normally sits.
  const vsMedian = ev.vs_recent_median_pct;
  const medianNote = ev.recent_median != null
    ? `近 30 日中位數 NT$${money(ev.recent_median)}` : '近 30 日中位數';
  const delta = vsMedian != null && vsMedian <= -1
    ? `<span class="today-delta down" title="低於${medianNote}">▼${Math.abs(Math.round(vsMedian))}%</span>`
    : (vsMedian != null && vsMedian >= 1
        ? `<span class="today-delta up" title="高於${medianNote}">▲${Math.round(vsMedian)}%</span>` : '');

  const target = card.target_price
    ? `<span class="today-target" title="你設定的目標價">目標 ${money(card.target_price)}</span>` : '';

  const stale = card.freshness.stale
    ? `<div class="today-stale">${icon('warn')}
         最後成功更新於${escapeHtml(card.age_text)}，今天的掃描沒有拿到新價格。</div>`
    : '';

  const muted = card.alert_rule?.paused;
  return `
  <article class="today-card ${SIGNAL_CLASS[card.signal] || ''}">
    <header class="today-card-head">
      <span class="today-signal">
        ${icon(SIGNAL_ICON[card.signal] || 'trendDown', { size: 15 })}
        ${escapeHtml(card.signal_label)}
      </span>
      <span class="today-fresh">
        ${freshnessBadge(card.freshness)}
        <span class="today-age" title="價格擷取時間">${icon('clock')}${escapeHtml(card.age_text)}</span>
      </span>
    </header>

    <div class="today-route">
      ${escapeHtml(shortAirport(card.origin))}
      <span class="today-arrow">→</span>
      ${escapeHtml(shortAirport(card.destination))}
    </div>
    <div class="today-sub">
      <span class="today-codes">${card.origin}·${card.destination}</span>
      <span>${escapeHtml(dates)}</span>
      ${card.airline ? `<span>${escapeHtml(card.airline)}</span>` : ''}
    </div>

    <div class="today-price-row" title="${escapeHtml(card.summary || '')}">
      <span class="today-price">NT$${card.price.toLocaleString()}</span>
      ${delta}${target}
    </div>
    ${pricePositionBar(ev)}
    ${stale}
    ${metaRow(card)}

    <footer class="today-card-foot">
      <a class="btn btn-primary btn-sm" href="${card.booking_url}" target="_blank" rel="noopener">
        ${icon('ticket')}訂票
      </a>
      <button class="icon-btn" onclick="openTrackedById('${card.flight_id}')"
              title="看價格走勢與完整記錄">${icon('chart', { size: 15 })}</button>
      <button class="icon-btn ${muted ? 'is-muted' : ''}" onclick="openAlertEditor('${card.flight_id}')"
              title="通知條件：${escapeHtml(card.alert_summary || '')}">
        ${icon(muted ? 'bellOff' : 'bell', { size: 15 })}
      </button>
    </footer>
  </article>`;
}


const CONFIDENCE_TEXT = { HIGH: '資料充足', MEDIUM: '資料尚可', LOW: '資料偏少' };

/* The numbers behind the verdict, spelled out. Cards use metaRow() + the
 * position bar instead; this fuller form is for the detail drawer, where you
 * have already committed to reading about one route and the labels earn their
 * space. */
function evidenceStrip(ev, confidence) {
  if (!ev || !ev.samples) return '';
  const cells = [
    ['資料點數', `${ev.samples} 筆`],
    ['觀察期間', ev.observed_days ? `${ev.observed_days} 天` : '不到 1 天'],
    ['歷史最低', ev.all_time_low != null ? `NT$${Math.round(ev.all_time_low).toLocaleString()}` : '—'],
    ['近 30 日中位數', ev.recent_median != null ? `NT$${Math.round(ev.recent_median).toLocaleString()}` : '—'],
    ['信心程度', CONFIDENCE_TEXT[confidence] || confidence],
  ];
  return `<div class="evidence-strip">
    ${cells.map(([k, v]) => `<span class="evidence-cell"><b>${v}</b><i>${k}</i></span>`).join('')}
    <span class="evidence-caveat">票價隨時可能變動，此判斷只根據已觀測到的價格。</span>
  </div>`;
}

/* Jump from a 今日機會 card straight into that route's drawer. */
async function openTrackedById(flightId) {
  // activateNav 而不是 activateTab：'tracking' 不是 section，是 trends 的
  // 一種 scope；activateTab 只會退回今日頁，抽屜就疊在錯的頁面上。
  activateNav('tracking').catch(() => {});
  try {
    const res = await fetch(`${API}/api/flights/${encodeURIComponent(flightId)}/history`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    openDrawer(await res.json());
  } catch (e) {
    toast(`載入航班失敗：${e.message}`, 'error');
  }
}
