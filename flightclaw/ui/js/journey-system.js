/* Journey workspace: one navigation model, shared data, existing feature owners. */
(function () {
  'use strict';
  const $ = id => document.getElementById(id);
  const esc = value => escapeHtml(String(value == null ? '' : value));
  const glyph = (name, size = 18) => icon(name, { size });
  const photos = {
    KIX: { file: 'osaka-night.webp', alt: '大阪道頓堀的河岸夜景' },
    OSA: { file: 'osaka-night.webp', alt: '大阪道頓堀的河岸夜景' },
    VIE: { file: 'vienna.webp', alt: '維也納的城市天際線' },
  };
  let currentIdeas = [];
  let homeTrips = [];
  let homeFilter = 'upcoming';
  let homeView = 'horizontal';
  try {
    const saved = localStorage.getItem('journey-home-view');
    if (['horizontal', 'vertical', 'calendar'].includes(saved)) homeView = saved;
  } catch (_) { /* Storage may be disabled; views still work for this visit. */ }
  let homeMonth = null;
  let trackKind = 'flight';
  let pendingTracking = false;
  let stayMode = 'search';
  let routing = false;
  let lastHash = '';
  let requestIntent = null;
  let nativeCloseTrip;
  let originalStayHeading;
  const requests = new Map();

  function photo(trip, cls = '', eager = false) {
    const p = photos[trip.destination] || photos[trip.city_code];
    return p ? `<img class="${cls}" src="ui/images/destinations/${p.file}" alt="${esc(p.alt)}" width="960" height="640" loading="${eager ? 'eager' : 'lazy'}" decoding="async">` : '';
  }
  function get(path) {
    if (requests.has(path)) return requests.get(path);
    const request = (async () => {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 15000);
      try {
        const response = await fetch(`${API}${path}`, { signal: controller.signal });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        return await response.json();
      } finally { clearTimeout(timer); requests.delete(path); }
    })();
    requests.set(path, request);
    return request;
  }
  function tripOpen() {
    return typeof currentTrip !== 'undefined' && currentTrip?.trip && document.body.classList.contains('trip-workspace-open');
  }
  function section() { return document.querySelector('main > section.visible')?.id.replace('tab-', '') || 'today'; }
  function isTracking() {
    return section() === 'fx' || (section() === 'stays' && stayMode === 'tracking') ||
      (section() === 'trends' && (requestIntent === 'tracking' || (typeof _trendsMember !== 'undefined' && _trendsMember === 'tracking')));
  }
  function page() {
    const key = section();
    if (key === 'trips' && (tripOpen() || document.body.classList.contains('trip-workspace-open'))) return 'trip';
    if (isTracking()) return 'tracking';
    if (key === 'trends' || key === 'calendar') return 'explore';
    if (key === 'today' || key === 'trips') return 'journeys';
    if (key === 'plan') return 'new';
    if (key === 'search' || key === 'stays') return 'search';
    return 'settings';
  }
  function routeName(key) {
    if (key === 'today') return 'journeys';
    if (key === 'plan') return 'new';
    if (key === 'tracking') return `tracking/${trackKind}`;
    return key;
  }
  function writeRoute(key, replace = false) {
    if (routing) return;
    const hash = '#/' + routeName(key);
    lastHash = hash;
    if (location.hash === hash) return;
    history[replace ? 'replaceState' : 'pushState']({ journeyPage: key }, '', `${location.pathname}${location.search}${hash}`);
  }
  function focusWorkspace() {
    window.scrollTo({ top: 0, behavior: 'instant' });
    $('workspace-main').focus({ preventScroll: true });
  }
  function trackingTabs(selected) {
    return `<nav class="jp-tracking-tabs" aria-label="追蹤類型">${[
      ['flight', 'plane', '機票'], ['stay', 'hotel', '住宿'], ['fx', 'wallet', '匯率'],
    ].map(([key, name, label]) => `<button type="button" data-jp-track="${key}" aria-current="${key === selected ? 'page' : 'false'}" class="${key === selected ? 'active' : ''}">${glyph(name, 17)}${label}</button>`).join('')}<button type="button" class="jp-add-track" data-jp-add-track>＋ 新增追蹤</button></nav>`;
  }
  function sync() {
    const mode = page();
    const tripTabs = document.querySelector('#jp-trip-navigation .ts-tabs');
    if (tripTabs) tripTabs.setAttribute('aria-orientation', matchMedia('(max-width:760px)').matches ? 'horizontal' : 'vertical');
    document.body.dataset.jpTripView = typeof _tripView !== 'undefined' ? _tripView : 'overview';
    if (mode === 'trip' && location.hash.startsWith('#/trip/')) lastHash = location.hash;
    document.body.dataset.jpPage = mode;
    document.body.dataset.jpStayMode = stayMode;
    document.body.dataset.jpTrackingKind = trackKind;
    const primary = ['trip', 'journeys', 'new'].includes(mode) ? 'journeys' : mode === 'search' ? 'tracking' : mode;
    document.querySelectorAll('[data-jp-section], [data-jp-nav]').forEach(button => {
      const on = (button.dataset.jpSection || button.dataset.jpNav) === primary;
      button.classList.toggle('active', on);
      if (on) button.setAttribute('aria-current', 'page'); else button.removeAttribute('aria-current');
    });
    document.querySelectorAll('.group-subnav').forEach(bar => { bar.hidden = true; });
    const visible = document.querySelector('main > section.visible');
    document.querySelectorAll('.jp-tracking-tabs').forEach(bar => bar.remove());
    if (mode === 'tracking' && visible) {
      const head = visible.querySelector(':scope > .page-head');
      if (head) head.insertAdjacentHTML('afterend', trackingTabs(trackKind));
    }
    if (section() === 'trends') {
      $('trends-title').textContent = mode === 'tracking' ? '價格追蹤' : '探索靈感';
      $('trends-copy').textContent = '';
    }
    const stayHead = document.querySelector('#tab-stays .page-title');
    const stayCopy = document.querySelector('#tab-stays .page-copy');
    if (stayHead) stayHead.textContent = stayMode === 'tracking' ? '價格追蹤' : originalStayHeading.title;
    if (stayCopy) stayCopy.textContent = stayMode === 'tracking' ? '' : originalStayHeading.copy;
    if (section() === 'fx') {
      document.querySelector('#tab-fx .page-title').textContent = '價格追蹤';
      document.querySelector('#tab-fx .page-copy').textContent = '';
    }
    const loc = $('jp-location');
    if (mode === 'trip') {
      loc.innerHTML = `<button type="button" data-jp-go="today">我的旅程</button><span aria-hidden="true">/</span><strong>${esc(tripOpen() ? currentTrip.trip.name : '旅程')}</strong>`;
    } else if (mode === 'new') {
      loc.innerHTML = '<button type="button" data-jp-go="today">我的旅程</button><span aria-hidden="true">/</span><strong>找日期與目的地</strong>';
    } else if (mode === 'search') {
      loc.innerHTML = `<button type="button" data-jp-track="${section() === 'stays' ? 'stay' : 'flight'}">價格追蹤</button><span aria-hidden="true">/</span><strong>${section() === 'stays' ? '搜尋住宿' : '搜尋機票'}</strong>`;
    } else loc.innerHTML = '';
    loc.hidden = !loc.innerHTML;
    const range = $('trend-custom-range');
    if (range?.closest('.flow-date-details')) range.closest('.flow-date-details').hidden = range.style.display === 'none';
    if (typeof refreshAgentContext === 'function') refreshAgentContext();
    const summary = $('flow-options-summary');
    if (summary) summary.textContent = mode === 'tracking' ? '切換檢視' : '目的地、天數與預算';
  }
  function renderHomeCalendar(trips) {
    const today = tsTodayIso();
    const calendar = JourneyModel.calendarMonth(trips, homeMonth, today);
    homeMonth = calendar.month;
    const monthTrips = [...new Map(calendar.days.flatMap(day => day.trips).map(t => [t.id, t])).values()];
    const label = `${Number(homeMonth.slice(0, 4))} 年 ${Number(homeMonth.slice(5))} 月`;
    const blanks = count => '<div class="jc-calendar-blank" aria-hidden="true"></div>'.repeat(count);
    return `<section class="jc-calendar" aria-label="旅程日曆">
      <div class="jc-calendar-toolbar"><h2>${label}</h2><div>
        <label class="jc-month-picker">前往月份<input type="month" data-jp-month value="${homeMonth}" aria-label="前往月份"></label>
        <button type="button" data-jp-month-step="-1" aria-label="上個月">${glyph('chevronRight', 18)}</button>
        <button type="button" data-jp-month-today>本月</button>
        <button type="button" data-jp-month-step="1" aria-label="下個月">${glyph('chevronRight', 18)}</button>
      </div></div>
      <p class="jc-calendar-note">出發至回程日皆會標示，點選旅程查看詳情。</p>
      <div class="jc-calendar-week" aria-hidden="true">${['一', '二', '三', '四', '五', '六', '日'].map(d => `<span>${d}</span>`).join('')}</div>
      <div class="jc-calendar-days">${blanks(calendar.offset)}${calendar.days.map(day => `<div class="jc-calendar-day ${day.date === today ? 'is-today' : ''}">
        <time datetime="${day.date}" ${day.date === today ? 'aria-current="date"' : ''}>${Number(day.date.slice(8))}</time>
        ${day.trips.map(t => `<button type="button" class="jc-calendar-trip ${day.date === t.depart_date ? 'is-departure' : ''}" data-jp-trip="${esc(t.id)}" aria-label="${esc(`${day.date}：${t.name}，${t.depart_date} 至 ${t.return_date || t.depart_date}`)}" title="${esc(t.name)}"><span>${esc(t.name)}</span><small>${day.date === t.depart_date ? '出發' : day.date === t.return_date ? '回程' : '旅途中'}</small></button>`).join('')}
      </div>`).join('')}${blanks((7 - (calendar.offset + calendar.days.length) % 7) % 7)}</div>
      ${monthTrips.length ? `<div class="jc-calendar-agenda" aria-label="本月旅程">${monthTrips.map(t => `<button type="button" data-jp-trip="${esc(t.id)}"><strong>${esc(t.name)}</strong><span>${esc(t.depart_date)}${t.return_date ? ` — ${esc(t.return_date)}` : ''}</span><span aria-hidden="true">↗</span></button>`).join('')}</div>` : '<p class="jc-calendar-empty" role="status">這個月沒有符合篩選的旅程，可切換月份或旅程分類。</p>'}
    </section>`;
  }
  function renderHome(trips) {
    homeTrips = trips;
    const past = t => t.phase === 'done' || (t.return_date || t.depart_date) < tsTodayIso();
    const upcoming = trips.filter(t => !past(t));
    const previous = trips.filter(past);
    $('jc-upcoming-count').textContent = upcoming.length;
    $('jc-past-count').textContent = previous.length;
    $('jp-collection-summary').textContent = upcoming.length ? `${upcoming.length} 趟旅行準備中` : '從下一個目的地開始';
    document.querySelectorAll('[data-jp-filter]').forEach(el => el.setAttribute('aria-pressed', String(el.dataset.jpFilter === homeFilter)));
    const shown = homeFilter === 'past' ? previous : upcoming;
    document.querySelectorAll('[data-jp-home-view]').forEach(el => el.setAttribute('aria-pressed', String(el.dataset.jpHomeView === homeView)));
    $('jp-featured').dataset.view = homeView;
    if (homeView === 'calendar') {
      $('jp-featured').innerHTML = renderHomeCalendar(shown);
      return;
    }
    const next = JourneyModel.nextTrip(upcoming);
    $('jp-featured').innerHTML = shown.length ? `<div class="jc-gallery">${shown.map(t => {
      const image = photo(t, 'jc-cover', t.id === next?.id);
      const isPast = past(t);
      return `<article class="jc-trip"><button type="button" class="jc-trip-open" data-jp-trip="${esc(t.id)}" aria-label="打開旅程：${esc(t.name)}"><div class="jc-trip-image ${image ? '' : 'jc-no-photo'}">${image || `<span>${esc(t.destination_label || t.destination)}</span>`}<span class="jc-open-mark" aria-hidden="true">↗</span></div><div class="jc-trip-info"><div class="jc-trip-meta"><span>${esc(t.origin)} → ${esc(t.destination)}</span><span>${esc(isPast ? '已結束' : t.countdown || '規劃中')}</span></div><h2>${esc(t.name)}</h2><p>${esc(t.depart_date)}${t.return_date ? ` — ${esc(t.return_date)}` : ''}<span>${esc(t.adults)} 人${t.nights ? ` · ${esc(t.nights)} 晚` : ''}</span></p></div></button><div class="jc-trip-footer"><span>${esc(isPast ? '旅行紀錄' : t.flight_id && t.stay_track_id ? '機票與住宿追蹤中' : t.flight_id ? '機票追蹤中 · 住宿未追蹤' : t.stay_track_id ? '住宿追蹤中 · 機票未追蹤' : '尚未新增價格追蹤')}</span><button type="button" class="jp-text-button" data-jp-trip="${esc(t.id)}">${isPast ? '查看紀錄' : '繼續規劃'} →</button></div></article>`;
    }).join('')}</div>` : `<div class="jc-empty"><h2>${homeFilter === 'past' ? '還沒有旅行紀錄' : '下一趟，想去哪裡？'}</h2>${homeFilter === 'past' ? '' : '<button type="button" class="btn btn-primary" data-jp-create>新增旅程</button>'}</div>`;
  }

  async function loadHome() {
    await Promise.allSettled([
      get('/api/trips?include_past=true').then(data => renderHome(data.trips || [])).catch(() => {
        $('jp-featured').innerHTML = '<div class="jp-empty"><h2>暫時無法讀取旅程</h2><p>資料還在，請稍後再試。</p><button class="btn btn-ghost" type="button" data-jp-retry>重新載入</button></div>';
      }),
      get('/api/signals').then(data => {
        const signals = data.signals || [];
        $('jp-alerts').hidden = !signals.length;
        $('jp-alerts').innerHTML = signals.slice(0, 2).map(s => `<div class="jp-alert">${glyph('bell', 18)}<span><strong>${esc(s.title)}</strong><small>${esc(s.why_now || s.detail)}</small></span><button type="button" class="jp-text-button" data-jp-go="trips">查看 →</button></div>`).join('');
      }).catch(() => {
        $('jp-alerts').hidden = false;
        $('jp-alerts').innerHTML = '<p class="jp-muted">提醒暫時無法載入，請重新整理。</p>';
      }),
      get('/api/today?limit=3').then(data => {
        const flights = (data.all || []).length, stays = (data.stays?.cards || []).length;
        $('jp-price-summary').textContent = flights + stays ? `${flights + stays} 筆新動態` : '目前沒有新的價格機會';
        if ((data.stays?.cards || []).some(c => c.signal === 'FINAL_CALL')) document.querySelector('.jp-price-updates').open = true;
      }).catch(() => { $('jp-price-summary').textContent = '暫時無法讀取'; }),
    ]);
  }
  function renderIdeas(deals) {
    currentIdeas = JourneyModel.ideas(deals);
    const host = $('jp-ideas');
    if (!host) return;
    const total = typeof _costMode !== 'undefined' && _costMode === 'total';
    host.innerHTML = `<div class="jp-section-heading"><div><h2>推薦日期</h2><p class="jp-muted">${total ? '機票＋住宿估算' : '依觀測票價排序'}</p></div><button type="button" class="jp-text-button" data-jp-go="calendar">看看連假 →</button></div>`
      + (currentIdeas.length ? `<div class="jp-idea-grid">${currentIdeas.map((d, index) => `<article class="jp-idea-card"><div class="jp-idea-city"><span class="jp-city-code">${esc(d.dest)}</span><h3>${esc(d.dest_label || d.dest)}</h3></div><p>${esc(d.depart)} — ${esc(d.return)}</p><div class="jp-idea-price"><span><small>${esc(total ? (d._stayMissing ? '機票觀測價 · 住宿尚無估價' : '機票＋住宿估算') : '來回機票觀測價')}</small><strong>${esc(fmt(d.total_twd))}</strong></span><span class="jp-idea-nights">${esc(d.nights)} 晚</span></div><button type="button" class="btn btn-ghost" data-jp-idea="${index}">選擇日期 ${glyph('chevronRight', 15)}</button></article>`).join('')}</div>`
        : '<div class="jp-empty"><h3>目前沒有符合的日期</h3><p>試著放寬目的地、天數或預算條件。</p><button type="button" class="btn btn-ghost" data-jp-refine>調整條件</button></div>')
      + '<p class="jp-data-note">觀測價格，預訂時請確認最新報價。</p>';
  }
  function decorateTrips() {
    const list = typeof tripListCache !== 'undefined' ? tripListCache : [];
    document.querySelectorAll('#trips-list .trip-card').forEach(card => {
      if (card.querySelector('.jp-list-photo')) return;
      const trip = list.find(t => card.getAttribute('aria-label') === `打開旅程：${t.name}`);
      if (trip) card.insertAdjacentHTML('afterbegin', photo(trip, 'jp-list-photo'));
    });
  }
  function decorateTrip() {
    const row = document.querySelector('#trips-detail .ts-hero-row');
    if (row && tripOpen() && !row.querySelector('.jp-trip-cover')) { const cover = photo(currentTrip.trip, 'jp-trip-cover', true); row.classList.toggle('ja-has-cover', Boolean(cover)); row.insertAdjacentHTML('beforeend', cover); }
    sync();
  }
  async function go(key, options = {}) {
    const tools = $('jp-tools');
    if (tools.matches(':popover-open')) tools.hidePopover();
    if (key === 'journeys') key = 'today';
    if (key === 'explore') return activateNav('explore');
    if (key === 'tracking') return tracking('flight');
    if (key === 'stays') stayMode = 'search';
    activateTab(key);
    if (options.replace) writeRoute(key, true);
  }
  async function tracking(kind) {
    trackKind = ['flight', 'stay', 'fx'].includes(kind) ? kind : 'flight';
    pendingTracking = true;
    try {
      if (trackKind === 'flight') { if (await activateNav('tracking') === false) return; }
      else activateTab(trackKind === 'stay' ? 'stays' : 'fx');
      sync(); writeRoute('tracking');
    } finally { pendingTracking = false; }
  }
  async function planIdea(index) {
    const deal = currentIdeas[index];
    if (!deal) return;
    await go('plan');
    await loadPlan();
    $('rt-origin').value = deal.origin || CONFIG.home_origin;
    $('rt-dest').value = deal.dest; $('rt-date').value = deal.depart; $('rt-return').value = deal.return;
    switchPlanView('route'); syncDateRangePairs();
    notice('rt-notice', `已帶入 ${esc(deal.dest_label || deal.dest)} 的日期。可以先確認條件、搜尋即時票價，再建立旅程。`, 'ok');
    focusWorkspace();
  }
  async function openJourney(id, agent = false) {
    await openTrip(id, 'overview');
    sync();
    if (agent && tripOpen()) await openTripAgent();
  }
  async function ask(text = '') {
    await openChatPanel(text, false);
  }
  function toggleAgent() {
    if (!$('fcChatPanel').hidden) $('fcChatClose').click();
    else if (tripOpen()) openTripAgent();
    else ask();
  }
  function syncDock() {
    const open = !$('fcChatPanel').hidden;
    document.body.classList.toggle('jp-dock-open', open);
    $('jp-agent-button').setAttribute('aria-expanded', String(open));
    const modal = open && window.matchMedia('(max-width: 760px)').matches;
    $('fcChatPanel').setAttribute('aria-modal', String(modal));
    $('workspace-main').inert = modal;
    document.querySelector('.jp-topbar').inert = modal;
    document.querySelector('.jp-mobile-nav').inert = modal;
    if (!open && $('fcChatPanel').contains(document.activeElement)) $('jp-agent-button').focus();
  }
  async function restoreRoute() {
    if (lastHash === location.hash) return;
    lastHash = location.hash;
    const route = JourneyModel.route(location.hash);
    if (route.page === 'trip') return;
    routing = true;
    try { if (route.page === 'tracking') await tracking(route.kind); else await go(route.page); }
    finally { routing = false; }
  }
  function install() {
    [['flight', document.querySelector('#view-track-content > .panel'), '新增機票追蹤'], ['fx', document.querySelector('.fx-add-panel'), '新增貨幣追蹤']].forEach(([key,panel,label]) => {
      const fold = document.createElement('details'); fold.id = 'jp-add-' + key; fold.className = 'jp-add-form';
      const summary = document.createElement('summary'); summary.textContent = label; fold.appendChild(summary);
      panel.before(fold); fold.appendChild(panel);
    });
    originalStayHeading = { title: document.querySelector('#tab-stays .page-title').textContent, copy: document.querySelector('#tab-stays .page-copy').textContent };
    nativeCloseTrip = window.closeTrip;
    const baseTab = window.activateTab;
    window.activateTab = function (name, opts) {
      if (!opts?.silent && tripOpen()) nativeCloseTrip({ push: false });
      if (name === 'stays') stayMode = pendingTracking ? 'tracking' : 'search';
      if (name === 'fx') trackKind = 'fx';
      const result = baseTab(name, opts);
      sync();
      if (!opts?.silent && name !== 'trends') {
        if (name === 'stays' && stayMode === 'tracking' || name === 'fx') writeRoute('tracking');
        else writeRoute(name);
        focusWorkspace();
      }
      if (name === 'today') loadHome();
      return result;
    };
    const baseNav = window.activateNav;
    window.activateNav = async function (key) {
      requestIntent = key;
      if (tripOpen()) nativeCloseTrip({ push: false });
      try {
        if (key === 'tracking') trackKind = 'flight';
        const result = await baseNav(key);
        if (result === false) return false;
        if (key === 'explore') { document.body.classList.remove('jp-show-advanced'); updateAdvanced(); }
        if (key === 'tracking') switchView('table');
        sync(); writeRoute(key); focusWorkspace(); return result;
      } finally { requestIntent = null; }
    };
    const baseMark = window.markNav;
    window.markNav = function (key) { const result = baseMark(key); sync(); return result; };
    const baseScope = window.switchTrendScope;
    window.switchTrendScope = function (scope) { const result = baseScope(scope); sync(); if (section() === 'trends') writeRoute(isBoardScope() ? 'tracking' : 'explore', true); return result; };
    window.closeTrip = function (opts) { const result = nativeCloseTrip(opts); sync(); if (opts?.push !== false) writeRoute('today', true); return result; };
    const baseLoadTrends = window.loadTrends;
    window.loadTrends = async function (...args) {
      if (!isBoardScope()) { $('jp-ideas').innerHTML = '<div class="jp-loading">正在比較這個範圍的旅行日期…</div>'; $('jp-ideas').setAttribute('aria-busy', 'true'); }
      try { return await baseLoadTrends(...args); }
      finally { $('jp-ideas').setAttribute('aria-busy', 'false'); if ($('jp-ideas').querySelector('.jp-loading')) $('jp-ideas').innerHTML = '<div class="jp-empty">暫時無法取得日期建議，請查看上方訊息或調整條件再試。</div>'; }
    };
    const baseCalendar = window.renderCalendar;
    window.renderCalendar = function (deals, ...args) {
      const result = baseCalendar(deals, ...args);
      if (typeof isBoardScope === 'function' && !isBoardScope()) renderIdeas(deals);
      return result;
    };
    document.querySelector('.flow-explore-options').insertAdjacentHTML('afterend', '<div class="jp-view-toggle"><button type="button" class="jp-text-button" data-jp-advanced>切換為日曆與詳細檢視 →</button></div>');
    const baseSwitchView = window.switchView;
    window.switchView = function (...args) { document.body.classList.add('jp-show-advanced'); updateAdvanced(); return baseSwitchView(...args); };
    function updateAdvanced() {
      document.querySelector('[data-jp-advanced]').textContent = document.body.classList.contains('jp-show-advanced') ? '← 回到日期建議' : '切換為日曆與詳細檢視 →';
    }
    document.addEventListener('click', event => {
      const filter = event.target.closest('[data-jp-filter]');
      if (filter) { homeFilter = filter.dataset.jpFilter; homeMonth = null; renderHome(homeTrips); }
      const view = event.target.closest('[data-jp-home-view]');
      if (view) {
        homeView = view.dataset.jpHomeView;
        try { localStorage.setItem('journey-home-view', homeView); } catch (_) {}
        renderHome(homeTrips);
      }
      const step = event.target.closest('[data-jp-month-step], [data-jp-month-today]');
      if (step) {
        if (step.hasAttribute('data-jp-month-today')) homeMonth = tsTodayIso().slice(0, 7);
        else {
          const date = new Date(homeMonth + '-01T00:00:00Z');
          date.setUTCMonth(date.getUTCMonth() + Number(step.dataset.jpMonthStep));
          homeMonth = date.toISOString().slice(0, 7);
        }
        renderHome(homeTrips);
        const selector = step.hasAttribute('data-jp-month-today') ? '[data-jp-month-today]' : `[data-jp-month-step="${step.dataset.jpMonthStep}"]`;
        document.querySelector(selector)?.focus({ preventScroll: true });
      }
    });
    document.addEventListener('change', event => {
      if (!event.target.matches('[data-jp-month]') || !/^\d{4}-\d{2}$/.test(event.target.value)) return;
      homeMonth = event.target.value;
      renderHome(homeTrips);
      document.querySelector('[data-jp-month]')?.focus({ preventScroll: true });
    });
    const baseView = window.switchTripView;
    window.switchTripView = async function (...args) { const result = await baseView(...args); sync(); return result; };
    document.querySelectorAll('[data-jp-icon]').forEach(el => { el.innerHTML = glyph(el.dataset.jpIcon, 21); });
    document.querySelectorAll('label:not([for])').forEach(label => {
      const field = label.parentElement.querySelector(':scope > input[id], :scope > select[id], :scope > textarea[id]');
      if (field) label.htmlFor = field.id;
    });
    document.addEventListener('click', event => {
      const button = event.target.closest('[data-jp-go], [data-jp-nav], [data-jp-track], [data-jp-trip], [data-jp-trip-agent], [data-jp-idea], [data-jp-retry], [data-jp-refine], [data-jp-advanced], [data-jp-add-track], [data-jp-create]');
      if (!button) return;
      if (button.hasAttribute('data-jp-create')) { openNewTripModal(); }
      else if (button.hasAttribute('data-jp-advanced')) { document.body.classList.toggle('jp-show-advanced'); updateAdvanced(); }
      else if (button.hasAttribute('data-jp-add-track')) {
        if (trackKind === 'stay') go('stays');
        else { const kind = trackKind === 'fx' ? 'fx' : 'flight'; const form = $('jp-add-' + kind); form.open = true; form.scrollIntoView({block:'center'}); $(kind === 'fx' ? 'fx-add-base' : 'm-origin')?.focus(); }
      }
      else if (button.dataset.jpGo) go(button.dataset.jpGo);
      else if (button.dataset.jpNav) go(button.dataset.jpNav === 'journeys' ? 'today' : button.dataset.jpNav);
      else if (button.dataset.jpTrack) tracking(button.dataset.jpTrack);
      else if (button.dataset.jpTrip) openJourney(button.dataset.jpTrip);
      else if (button.dataset.jpTripAgent) openJourney(button.dataset.jpTripAgent, true);
      else if (button.dataset.jpIdea) planIdea(Number(button.dataset.jpIdea));
      else if (button.hasAttribute('data-jp-retry')) loadHome();
      else if (button.hasAttribute('data-jp-refine')) {
        const details = document.querySelector('.flow-explore-options'); details.open = true; details.scrollIntoView({ block: 'start' }); details.querySelector('summary').focus();
      }
    });
    new MutationObserver(decorateTrips).observe($('trips-list'), { childList: true });
    new MutationObserver(decorateTrip).observe($('trips-detail'), { childList: true, subtree: true });
    new MutationObserver(syncDock).observe($('fcChatPanel'), { attributes: true, attributeFilter: ['hidden'] });
    window.addEventListener('resize', () => {
      syncDock();
      const tabs = document.querySelector('#jp-trip-navigation .ts-tabs');
      if (tabs) tabs.setAttribute('aria-orientation', matchMedia('(max-width:760px)').matches ? 'horizontal' : 'vertical');
    });
    window.addEventListener('popstate', restoreRoute);
    window.addEventListener('hashchange', restoreRoute);
    document.addEventListener('keydown', event => {
      if (event.key !== 'Tab' || $('fcChatPanel').hidden || !window.matchMedia('(max-width: 760px)').matches) return;
      const focusable = [...$('fcChatPanel').querySelectorAll('button, a[href], textarea, input, select')].filter(el => !el.disabled && el.getClientRects().length);
      const first = focusable[0], last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    });
    sync(); syncDock();
    if (JourneyModel.route(location.hash).page === 'today') { writeRoute('today', true); loadHome(); }
    else restoreRoute();
  }
  window.JourneyUI = { go, tracking, ask, toggleAgent, planIdea, reloadHome: loadHome };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', install);
  else install();
})();
