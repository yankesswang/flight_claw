/* ==========================================================================
   Flight Claw — Unified Workbench Controller & Router
   Replaces nav-groups.js + journey-system.js + explore-workspace.js.

   One clean 4+1 navigation architecture:
     1. 我的旅程 (journeys)  — Trips (Cards / List / Calendar) + Urgent Signals
        ↳ 目前旅程           — Integrated sidebar trip tabs (no fixed top hack)
     2. 追價中心 (tracking)  — 今日機會 / 機票追蹤 / 住宿追蹤 / 匯率追蹤
     3. 探索與搜尋 (explore) — 價格靈感 / 低價地圖與日曆 / 搜尋機票 / 搜尋住宿
     4. 假期規劃 (plan)      — 行程與請假規劃 / 國定連假行事曆
     + 全域旅行助理 Dock + 底部系統工具（狀態 / API 花費 / 助理設定 / 主題）
     + ⌘K 快速跳轉 Command Palette
   ========================================================================== */
(function () {
  'use strict';

  const $ = id => document.getElementById(id);
  const esc = value => escapeHtml(String(value == null ? '' : value));
  const safeHttpUrl = url => {
    const raw = String(url == null ? '' : url).trim();
    return (/^https?:\/\//i.test(raw) || raw.startsWith('/')) ? raw : '';
  };
  const glyph = (name, size = 17) => icon(name, { size });

  const PHOTOS = {
    KIX: { file: 'osaka-night.webp', alt: '大阪道頓堀的河岸夜景' },
    OSA: { file: 'osaka-night.webp', alt: '大阪道頓堀的河岸夜景' },
    VIE: { file: 'vienna.webp', alt: '維也納的城市天際線' },
  };

  const PHASE_LABELS = {
    planning: '規劃中',
    booked: '已訂妥',
    travelling: '旅行中',
    done: '已結束',
  };

  const WORKSPACE_SUBNAVS = {
    tracking: [
      { id: 'deals',  label: '今日機會', icon: 'zap',    action: () => tracking('deals') },
      { id: 'flight', label: '機票追蹤', icon: 'plane',  action: () => tracking('flight') },
      { id: 'stay',   label: '住宿追蹤', icon: 'hotel',  action: () => tracking('stay') },
      { id: 'fx',     label: '匯率追蹤', icon: 'wallet', action: () => tracking('fx') },
    ],
    explore: [
      { id: 'prices',   label: '價格靈感',       icon: 'chart',    action: () => explore('prices') },
      { id: 'dates',    label: '低價地圖與日曆', icon: 'globe',    action: () => explore('dates') },
      { id: 'search',   label: '搜尋機票',       icon: 'plane',    action: () => explore('search') },
      { id: 'stays',    label: '搜尋住宿',       icon: 'hotel',    action: () => explore('stays') },
      { id: 'plan',     label: '請假與假期規劃', icon: 'sparkles', action: () => go('plan') },
      { id: 'calendar', label: '國定連假行事曆', icon: 'calendar', action: () => go('calendar') },
    ],
  };

  let homeTrips = [];
  let homeSignals = [];
  let radarWatchData = null;
  let radarFlights = [];
  let radarStayDeals = [];
  let radarStayTracks = [];
  let radarFxItems = [];
  let radarHolidaySet = new Set();
  const cityCostCache = new Map();
  let pkgFilter = 'all';       // 'all' | 'budget' | 'low-leave' | country name
  let pkgNights = 3;           // 3 (4天3夜) | 4 (5天4夜)
  let pkgSelectedIdx = 0;
  let radarDealsCache = [];
  let pendingTripStyle = '';   // Remembered style from 1-click package launch
  let homeFilter = 'upcoming';
  let homeView = 'cards';
  try {
    const saved = localStorage.getItem('fc-home-view');
    if (['cards', 'list', 'calendar'].includes(saved)) homeView = saved;
  } catch (_) {}
  let homeMonth = null;

  let currentIdeas = [];
  let trackKind = 'deals';
  let exploreView = 'prices';
  let stayMode = 'search';
  let trendsPurpose = 'explore'; // 'explore' | 'tracking'
  let pendingTracking = false;
  let routing = false;
  let lastHash = '';
  let nativeCloseTrip = null;
  let originalStayHeading = { title: '搜尋住宿', copy: '' };
  let cmdIndex = 0;
  let cmdItems = [];
  const requests = new Map();

  function get(path) {
    if (requests.has(path)) return requests.get(path);
    const req = (async () => {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 15000);
      try {
        const res = await fetch(`${API}${path}`, { signal: controller.signal });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return await res.json();
      } finally {
        clearTimeout(timer);
        requests.delete(path);
      }
    })();
    requests.set(path, req);
    return req;
  }

  function photo(trip, cls = '', eager = false) {
    const p = PHOTOS[trip.destination] || PHOTOS[trip.city_code];
    return p
      ? `<img class="${cls}" src="ui/images/destinations/${p.file}" alt="${esc(p.alt)}" width="960" height="640" loading="${eager ? 'eager' : 'lazy'}" decoding="async">`
      : '';
  }

  function tripOpen() {
    return typeof currentTrip !== 'undefined' && currentTrip?.trip && document.body.classList.contains('trip-workspace-open');
  }

  function activeSection() {
    return document.querySelector('main > section.visible')?.id.replace('tab-', '') || 'today';
  }

  function currentWorkspace() {
    const sec = activeSection();
    if (sec === 'radar') return { primary: 'radar', mode: 'radar', sub: null };
    if (sec === 'trips' && tripOpen()) return { primary: 'journeys', mode: 'trip', sub: null };
    if (sec === 'today' || sec === 'trips') return { primary: 'journeys', mode: 'journeys', sub: null };
    if (sec === 'deals') return { primary: 'tracking', mode: 'tracking', sub: 'deals' };
    if (sec === 'fx') return { primary: 'tracking', mode: 'tracking', sub: 'fx' };
    if (sec === 'stays' && stayMode === 'tracking') return { primary: 'tracking', mode: 'tracking', sub: 'stay' };
    if (sec === 'trends' && trendsPurpose === 'tracking') return { primary: 'tracking', mode: 'tracking', sub: 'flight' };
    if (sec === 'trends') return { primary: 'explore', mode: 'explore', sub: exploreView };
    if (sec === 'search') return { primary: 'explore', mode: 'explore', sub: 'search' };
    if (sec === 'stays') return { primary: 'explore', mode: 'explore', sub: 'stays' };
    if (sec === 'plan') return { primary: 'explore', mode: 'explore', sub: 'plan' };
    if (sec === 'calendar') return { primary: 'explore', mode: 'explore', sub: 'calendar' };
    return { primary: sec, mode: 'system', sub: sec };
  }

  function writeRoute(hashPath, replace = false) {
    if (routing) return;
    const hash = '#/' + String(hashPath).replace(/^#?\/?/, '');
    lastHash = hash;
    if (location.hash === hash) return;
    history[replace ? 'replaceState' : 'pushState']({ fcHash: hash }, '', `${location.pathname}${location.search}${hash}`);
  }

  function focusWorkspace() {
    window.scrollTo({ top: 0, behavior: 'instant' });
    $('workspace-main')?.focus({ preventScroll: true });
  }

  /* ---------- Sync Shell Chrome, Breadcrumb & Sub-Navigation ---------- */
  function renderSubnav(workspace) {
    document.querySelectorAll('.fc-subnav').forEach(el => el.remove());
    const tabs = WORKSPACE_SUBNAVS[workspace.primary];
    const visible = document.querySelector('main > section.visible');
    if (!tabs || !visible) return;

    let rightAction = '';
    if (workspace.primary === 'tracking') {
      if (workspace.sub === 'flight') {
        rightAction = `<button type="button" class="btn btn-primary btn-sm" data-fc-toggle-add="flight">${glyph('plus', 15)}新增機票追蹤</button>`;
      } else if (workspace.sub === 'stay') {
        rightAction = `<button type="button" class="btn btn-primary btn-sm" onclick="Workbench.explore('stays')">${glyph('search', 15)}搜尋並追蹤住宿</button>`;
      } else if (workspace.sub === 'fx') {
        rightAction = `<button type="button" class="btn btn-primary btn-sm" data-fc-toggle-add="fx">${glyph('plus', 15)}新增貨幣追蹤</button>`;
      }
    }

    const html = `<div class="fc-subnav" role="navigation" aria-label="子功能切換">
      <div class="fc-subnav-tabs" role="tablist">
        ${tabs.map(t => `<button type="button" role="tab" class="fc-subnav-tab ${t.id === workspace.sub ? 'active' : ''}"
          aria-selected="${t.id === workspace.sub}" data-fc-subtab="${workspace.primary}:${t.id}">
          ${glyph(t.icon, 15)}<span>${esc(t.label)}</span>
        </button>`).join('')}
      </div>
      ${rightAction ? `<div class="fc-subnav-actions">${rightAction}</div>` : ''}
    </div>`;

    visible.insertAdjacentHTML('afterbegin', html);
  }

  function syncBreadcrumb(workspace) {
    const el = $('fc-breadcrumb');
    if (!el) return;
    const labels = {
      radar: '好價雷達',
      journeys: '我的旅程',
      tracking: '追價中心',
      explore: '探索與規劃',
      status: '自動追蹤狀態',
      usage: 'API 花費',
      assistant: '助理設定與紀錄',
    };
    if (workspace.mode === 'trip' && tripOpen()) {
      const viewMap = { overview: '總覽', bookings: '機票住宿', itinerary: '每日行程', money: '旅費', prep: '行前準備' };
      const v = typeof _tripView !== 'undefined' ? _tripView : 'overview';
      el.innerHTML = `<button type="button" onclick="Workbench.go('journeys')">我的旅程</button>
        <span class="fc-breadcrumb-sep">/</span>
        <strong>${esc(currentTrip.trip.name)}</strong>
        <span class="fc-breadcrumb-sep">/</span>
        <span>${esc(viewMap[v] || '總覽')}</span>`;
      return;
    }
    const subDef = (WORKSPACE_SUBNAVS[workspace.primary] || []).find(t => t.id === workspace.sub);
    if (subDef) {
      el.innerHTML = `<span>${esc(labels[workspace.primary] || '')}</span>
        <span class="fc-breadcrumb-sep">/</span>
        <strong>${esc(subDef.label)}</strong>`;
    } else {
      el.innerHTML = `<strong>${esc(labels[workspace.primary] || 'Flight Claw')}</strong>`;
    }
  }

  function syncExplorePanels(workspace) {
    const watchEl = $('watch-dashboard');
    const dateEl = $('explore-date-workspace');
    const sec = activeSection();
    if (!watchEl || !dateEl) return;

    if (sec !== 'trends') {
      watchEl.hidden = true;
      return;
    }
    if (workspace.primary === 'tracking') {
      watchEl.hidden = true;
      dateEl.hidden = false;
      $('trends-title').textContent = '機票價格追蹤';
      $('trends-copy').textContent = '追蹤中的指定航線與目標價，自動檢查降價與歷史新低。';
      $('trends-eyebrow').textContent = 'FLIGHT TRACKING';
    } else if (exploreView === 'prices') {
      watchEl.hidden = false;
      dateEl.hidden = true;
      $('trends-title').textContent = '價格靈感看板';
      $('trends-copy').textContent = '比較追蹤國家的近期報價與近 30 天歷史價位區間。';
      $('trends-eyebrow').textContent = 'PRICE INTELLIGENCE';
    } else {
      watchEl.hidden = true;
      dateEl.hidden = false;
      $('trends-eyebrow').textContent = 'FARE EXPLORER';
      if ($('trends-title').textContent === '價格靈感看板' || $('trends-title').textContent === '機票價格追蹤') {
        $('trends-title').textContent = '低價地圖與日曆';
      }
      $('trends-copy').textContent = '依日期窗口用日曆、世界地圖、走勢圖或列表找出最低價航程。';
    }
    document.dispatchEvent(new CustomEvent('explore-workspace-change'));
  }

  function sync() {
    const ws = currentWorkspace();
    document.body.dataset.fcWorkspace = ws.primary;
    document.body.dataset.fcMode = ws.mode;
    document.body.dataset.fcStayMode = stayMode;
    document.body.dataset.fcTripView = typeof _tripView !== 'undefined' ? _tripView : 'overview';
    // Keep legacy body datasets in sync for any feature CSS/tests
    document.body.dataset.jpPage = ws.mode === 'trip' ? 'trip' : ws.primary;
    document.body.dataset.jpStayMode = stayMode;
    document.body.dataset.jpTrackingKind = trackKind;

    if (ws.mode === 'trip' && location.hash.startsWith('#/trip/')) lastHash = location.hash;

    // Highlight top nav & mobile nav (2 worlds: 出發提案 / 我的旅程)
    const navKey = (ws.primary === 'journeys' || ws.mode === 'trip') ? 'journeys' : 'radar';
    document.querySelectorAll('[data-fc-nav]').forEach(btn => {
      const target = btn.dataset.fcNav;
      const active = target === navKey;
      btn.classList.toggle('active', active);
      if (active) btn.setAttribute('aria-current', 'page');
      else btn.removeAttribute('aria-current');
    });

    // Show/hide integrated sidebar active trip block
    const tripNav = $('jp-trip-navigation');
    if (tripNav) tripNav.hidden = !(ws.mode === 'trip' && tripOpen());

    // Stay tab contextual heading
    const stayTitle = document.querySelector('#tab-stays .page-title');
    const stayEyebrow = document.querySelector('#tab-stays .eyebrow');
    if (stayTitle) stayTitle.textContent = stayMode === 'tracking' ? '住宿價格追蹤' : originalStayHeading.title;
    if (stayEyebrow) stayEyebrow.textContent = stayMode === 'tracking' ? 'STAY TRACKING' : 'STAY SEARCH';

    // FX tab heading
    const fxTitle = document.querySelector('#tab-fx .page-title');
    if (fxTitle) fxTitle.textContent = '匯率追蹤與換算';

    syncExplorePanels(ws);
    renderSubnav(ws);
    syncBreadcrumb(ws);

    if (typeof refreshAgentContext === 'function') refreshAgentContext();
  }

  /* ---------- Unified Journeys Home (#tab-today) ---------- */
  function renderSignalsStrip(signals) {
    homeSignals = signals || [];
    const host = $('jp-alerts');
    const badge = $('fc-badge-tracking');
    if (badge) {
      badge.textContent = homeSignals.length ? String(homeSignals.length) : '';
      badge.hidden = !homeSignals.length;
      badge.classList.toggle('is-alert', homeSignals.length > 0);
    }
    if (!host) return;
    if (!homeSignals.length) {
      host.hidden = true;
      host.innerHTML = '';
      return;
    }
    const toneOf = kind => ({
      stay_deadline: 'urgent',
      unbooked: 'urgent',
      rising: 'warn',
      checklist: 'warn',
      target: 'good',
      trip_down: 'good',
      new_low_30d: 'good',
    }[kind] || 'warn');

    host.hidden = false;
    host.innerHTML = homeSignals.slice(0, 4).map(s => {
      const tone = toneOf(s.kind);
      const safeUrl = safeHttpUrl(s.url);
      const act = s.trip_id
        ? `<button type="button" class="fc-link-btn" data-jp-trip="${esc(s.trip_id)}">開啟旅程 →</button>`
        : safeUrl
          ? `<a class="fc-link-btn" href="${esc(safeUrl)}" target="_blank" rel="noopener">查看 ↗</a>`
          : `<button type="button" class="fc-link-btn" onclick="Workbench.tracking('deals')">查看動態 →</button>`;
      return `<article class="fc-signal-card tone-${tone}">
        <div class="fc-signal-icon">${glyph(tone === 'good' ? 'trendDown' : tone === 'urgent' ? 'warn' : 'bell', 16)}</div>
        <div class="fc-signal-body">
          <strong>${esc(s.title)}</strong>
          <small>${esc(s.why_now || s.detail || '')}</small>
        </div>
        ${act}
      </article>`;
    }).join('');
  }

  function renderHomeCalendar(trips) {
    const today = tsTodayIso();
    const calendar = JourneyModel.calendarMonth(trips, homeMonth, today);
    homeMonth = calendar.month;
    const monthTrips = [...new Map(calendar.days.flatMap(day => day.trips).map(t => [t.id, t])).values()];
    const label = `${Number(homeMonth.slice(0, 4))} 年 ${Number(homeMonth.slice(5))} 月`;
    const blanks = count => '<div class="jc-calendar-blank" aria-hidden="true"></div>'.repeat(count);
    return `<section class="jc-calendar" aria-label="旅程日曆">
      <div class="jc-calendar-toolbar">
        <h2>${label}</h2>
        <div>
          <label class="jc-month-picker">前往月份<input type="month" data-jp-month value="${homeMonth}" aria-label="前往月份"></label>
          <button type="button" data-jp-month-step="-1" aria-label="上個月">${glyph('chevronRight', 15)}</button>
          <button type="button" data-jp-month-today>本月</button>
          <button type="button" data-jp-month-step="1" aria-label="下個月">${glyph('chevronRight', 15)}</button>
        </div>
      </div>
      <p class="jc-calendar-note">出發至回程日皆會標示，點選旅程直接進入規劃。</p>
      <div class="jc-calendar-week" aria-hidden="true">${['一', '二', '三', '四', '五', '六', '日'].map(d => `<span>${d}</span>`).join('')}</div>
      <div class="jc-calendar-days">${blanks(calendar.offset)}${calendar.days.map(day => `<div class="jc-calendar-day ${day.date === today ? 'is-today' : ''}">
        <time datetime="${day.date}" ${day.date === today ? 'aria-current="date"' : ''}>${Number(day.date.slice(8))}</time>
        ${day.trips.map(t => `<button type="button" class="jc-calendar-trip ${day.date === t.depart_date ? 'is-departure' : ''}" data-jp-trip="${esc(t.id)}" title="${esc(t.name)}"><span>${esc(t.name)}</span><small>${day.date === t.depart_date ? '出發' : day.date === t.return_date ? '回程' : '旅途中'}</small></button>`).join('')}
      </div>`).join('')}${blanks((7 - (calendar.offset + calendar.days.length) % 7) % 7)}</div>
      ${monthTrips.length ? `<div class="jc-calendar-agenda" aria-label="本月旅程">${monthTrips.map(t => `<button type="button" data-jp-trip="${esc(t.id)}"><strong>${esc(t.name)}</strong><span>${esc(t.depart_date)}${t.return_date ? ` — ${esc(t.return_date)}` : ''}</span><span aria-hidden="true">↗</span></button>`).join('')}</div>` : '<p class="jc-calendar-empty" role="status">這個月沒有符合篩選的旅程，可切換月份或旅程分類。</p>'}
    </section>`;
  }

  function shortRange(depart, ret) {
    if (!depart) return '';
    const d = String(depart).replace(/-/g, '/');
    if (!ret) return d;
    const sameYear = String(depart).slice(0, 4) === String(ret).slice(0, 4);
    const r = sameYear ? String(ret).slice(5).replace(/-/g, '/') : String(ret).replace(/-/g, '/');
    return `${d} – ${r}`;
  }

  function renderHeroCard(t) {
    const img = photo(t, 'fc-hero-img', true);
    const phaseKey = t.phase || (t.status === 'booked' ? 'booked' : 'planning');
    const phaseLabel = PHASE_LABELS[phaseKey] || '規劃中';
    const media = img
      ? img
      : `<div class="fc-hero-art"><span class="fc-board-code">${esc(t.origin)} → ${esc(t.destination)}</span><span class="fc-board-city">${esc(t.destination_label || t.destination)}</span></div>`;

    const bookingInitial = t.status === 'booked'
      ? '航班已訂'
      : t.flight_id ? '機票追蹤中' : '尚未追蹤機票';
    const stayInitial = t.stay_name
      ? t.stay_name
      : t.stay_track_id ? '住宿追蹤中' : '住宿待安排';

    return `<section class="fc-hero" aria-label="下一趟旅程">
      <div class="fc-hero-main">
        <div class="fc-hero-top">
          <span class="fc-status-dot is-${esc(phaseKey)}"></span>
          <span class="fc-hero-phase">${esc(phaseLabel)}</span>
          ${t.countdown ? `<span class="fc-hero-sep">·</span><span class="fc-hero-countdown fc-num">${esc(t.countdown)}</span>` : ''}
        </div>
        <h1 class="fc-hero-title">${esc(t.name)}</h1>
        <div class="fc-hero-route-bar">
          <span class="fc-iata">${esc(t.origin)}</span>
          <span class="fc-route-line" aria-hidden="true"><i></i>${glyph('plane', 14)}<i></i></span>
          <span class="fc-iata">${esc(t.destination)}</span>
          <span class="fc-hero-dates fc-num">${esc(shortRange(t.depart_date, t.return_date))}</span>
          <span class="fc-hero-party">${esc(t.adults)} 人${t.nights ? ` · ${esc(t.nights)} 晚` : ''}</span>
        </div>

        <div class="fc-hero-metrics" id="fc-hero-metrics" data-hero-id="${esc(t.id)}">
          <button type="button" class="fc-metric-tile" data-fc-jump="${esc(t.id)}:bookings">
            <span class="fc-metric-k">${glyph('hotel', 14)}機票與住宿</span>
            <strong class="fc-metric-v" id="fc-hm-bookings">${esc(bookingInitial)}</strong>
            <small id="fc-hm-stays">${esc(stayInitial)}</small>
          </button>
          <button type="button" class="fc-metric-tile" data-fc-jump="${esc(t.id)}:itinerary">
            <span class="fc-metric-k">${glyph('route', 14)}每日行程</span>
            <strong class="fc-metric-v" id="fc-hm-itin">${t.nights != null ? `${esc(t.nights + 1)} 天安排` : '查看行程'}</strong>
            <small>時間軸與路線</small>
          </button>
          <button type="button" class="fc-metric-tile" data-fc-jump="${esc(t.id)}:money">
            <span class="fc-metric-k">${glyph('wallet', 14)}旅費帳本</span>
            <strong class="fc-metric-v fc-num" id="fc-hm-money">—</strong>
            <small id="fc-hm-money-sub">預算與記帳</small>
          </button>
          <button type="button" class="fc-metric-tile" data-fc-jump="${esc(t.id)}:prep">
            <span class="fc-metric-k">${glyph('listCheck', 14)}行前準備</span>
            <strong class="fc-metric-v fc-num" id="fc-hm-prep">—</strong>
            <small id="fc-hm-prep-sub">待辦與天氣</small>
          </button>
        </div>

        <div class="fc-hero-actions">
          <button type="button" class="btn btn-primary" data-jp-trip="${esc(t.id)}">打開旅程工作區 ${glyph('chevronRight', 15)}</button>
          <button type="button" class="btn btn-ghost" data-jp-trip-agent="${esc(t.id)}">${glyph('sparkles', 14)}問助理</button>
        </div>
      </div>
      <button type="button" class="fc-hero-media" data-jp-trip="${esc(t.id)}" aria-label="進入旅程：${esc(t.name)}">
        ${media}
      </button>
    </section>`;
  }

  function hydrateHeroMetrics(trip) {
    if (!trip?.id) return;
    get(`/api/trips/${encodeURIComponent(trip.id)}`).then(data => {
      const box = $('fc-hero-metrics');
      if (!box || box.dataset.heroId !== trip.id) return;
      const t = data.trip || trip;
      const cov = data.stay_coverage || {};
      const ledger = data.ledger || {};
      const checks = data.checklist_summary || {};

      const bkEl = $('fc-hm-bookings');
      const stEl = $('fc-hm-stays');
      const mnEl = $('fc-hm-money');
      const mnSub = $('fc-hm-money-sub');
      const prEl = $('fc-hm-prep');
      const prSub = $('fc-hm-prep-sub');

      if (bkEl) bkEl.textContent = t.outbound_dep ? '航班已登記' : t.status === 'booked' ? '已訂妥' : t.flight_id ? '機票追蹤中' : '機票未追蹤';
      if (stEl) {
        if (cov.nights > 0) stEl.textContent = cov.covered >= cov.nights ? `住宿 ${cov.covered}/${cov.nights} 晚齊全` : `住宿已訂 ${cov.covered}/${cov.nights} 晚`;
        else stEl.textContent = t.stay_track_id ? '住宿追蹤中' : '住宿待安排';
      }
      if (mnEl) mnEl.textContent = typeof planMoney === 'function' ? planMoney(ledger.total_twd || 0) : `NT$${Math.round(ledger.total_twd || 0).toLocaleString()}`;
      if (mnSub) mnSub.textContent = ledger.planned_twd ? `預估 ${typeof planMoney === 'function' ? planMoney(ledger.planned_twd) : ledger.planned_twd}` : '實花紀錄';
      if (prEl) prEl.textContent = `${checks.done || 0} / ${checks.total || 0}`;
      if (prSub) prSub.textContent = checks.overdue ? `${checks.overdue} 項逾期` : '項已完成';
    }).catch(() => {});
  }

  function renderCompactTripCard(t, isPast) {
    const img = photo(t, 'fc-compact-img', false);
    const phaseKey = isPast ? 'done' : (t.phase || (t.status === 'booked' ? 'booked' : 'planning'));
    const statusText = isPast ? '旅行紀錄' : (t.countdown || PHASE_LABELS[phaseKey] || '規劃中');
    const media = img
      ? img
      : `<div class="fc-compact-art"><span>${esc(t.origin)} → ${esc(t.destination)}</span></div>`;

    return `<article class="fc-compact-card">
      <div class="fc-compact-quick">
        <button type="button" class="fc-icon-btn" title="問助理" aria-label="問助理" data-jp-trip-agent="${esc(t.id)}">${glyph('sparkles', 14)}</button>
        <button type="button" class="fc-icon-btn is-danger" title="刪除" aria-label="刪除旅程" data-wb-del-trip="${esc(t.id)}">${glyph('trash', 14)}</button>
      </div>
      <button type="button" class="fc-compact-open" data-jp-trip="${esc(t.id)}" aria-label="打開旅程：${esc(t.name)}">
        <div class="fc-compact-media">${media}</div>
        <div class="fc-compact-body">
          <div class="fc-compact-top">
            <span class="fc-compact-route fc-num">${esc(t.origin)} → ${esc(t.destination)}</span>
            <span class="fc-compact-status"><i class="fc-status-dot is-${esc(phaseKey)}"></i>${esc(statusText)}</span>
          </div>
          <h3>${esc(t.name)}</h3>
          <div class="fc-compact-meta fc-num">${esc(shortRange(t.depart_date, t.return_date))} · ${esc(t.adults)} 人${t.nights ? ` · ${esc(t.nights)} 晚` : ''}</div>
        </div>
      </button>
    </article>`;
  }

  function renderHomeCards(shown, isPastFn, next) {
    if (homeFilter === 'past' || !next) {
      return `<div class="fc-compact-grid">${shown.map(t => renderCompactTripCard(t, isPastFn(t))).join('')}</div>`;
    }
    const rest = shown.filter(t => t.id !== next.id);
    const restHtml = rest.length
      ? `<div class="fc-section-row"><h2>其他旅程</h2><span>${rest.length}</span></div>
         <div class="fc-compact-grid">${rest.map(t => renderCompactTripCard(t, isPastFn(t))).join('')}</div>`
      : '';
    return renderHeroCard(next) + restHtml;
  }

  function renderHomeList(shown, isPastFn) {
    return `<div class="fc-trip-list">${shown.map(t => {
      const isPast = isPastFn(t);
      return `<div class="fc-trip-row">
        <span class="fc-trip-row-code">${esc(t.origin)}→${esc(t.destination)}</span>
        <button type="button" class="fc-trip-row-main" data-jp-trip="${esc(t.id)}">
          <strong>${esc(t.name)}</strong>
          <small>${esc(isPast ? '已結束' : t.countdown || '規劃中')} · ${esc(t.adults)} 人${t.nights ? ` · ${esc(t.nights)} 晚` : ''}${t.pnr ? ` · PNR ${esc(t.pnr)}` : ''}</small>
        </button>
        <span class="fc-trip-row-dates fc-muted fc-num">${esc(t.depart_date)}${t.return_date ? ` – ${esc(t.return_date)}` : ''}</span>
        <span class="fc-chip ${t.status === 'booked' ? 'is-active' : ''}">${t.status === 'booked' ? '已訂妥' : t.flight_id ? '追價中' : '規劃中'}</span>
        <div class="fc-trip-foot-actions">
          <button type="button" class="btn btn-ghost btn-sm" data-jp-trip="${esc(t.id)}">開啟</button>
          <button type="button" class="fc-icon-btn is-danger" title="刪除這趟旅程" aria-label="刪除這趟旅程" data-wb-del-trip="${esc(t.id)}">${glyph('trash', 15)}</button>
        </div>
      </div>`;
    }).join('')}</div>`;
  }

  function renderHome(trips) {
    homeTrips = trips || [];
    const isPast = t => t.phase === 'done' || (t.return_date || t.depart_date) < tsTodayIso();
    const upcoming = homeTrips.filter(t => !isPast(t));
    const previous = homeTrips.filter(isPast);

    const upCount = $('jc-upcoming-count');
    const pastCount = $('jc-past-count');
    const summary = $('jp-collection-summary');
    const navBadge = $('fc-badge-journeys');

    if (upCount) upCount.textContent = upcoming.length;
    if (pastCount) pastCount.textContent = previous.length;
    if (navBadge) {
      navBadge.textContent = upcoming.length ? String(upcoming.length) : '';
      navBadge.hidden = !upcoming.length;
    }
    if (summary) {
      summary.textContent = upcoming.length
        ? `${upcoming.length} 趟規劃與進行中 · ${previous.length} 趟旅行紀錄`
        : '建立你的下一趟旅行，從追價到行程一次管理';
    }

    document.querySelectorAll('[data-jp-filter]').forEach(el => {
      el.setAttribute('aria-pressed', String(el.dataset.jpFilter === homeFilter));
    });
    document.querySelectorAll('[data-jp-home-view]').forEach(el => {
      el.setAttribute('aria-pressed', String(el.dataset.jpHomeView === homeView));
    });

    const shown = homeFilter === 'past' ? previous : upcoming;
    const host = $('jp-featured');
    if (!host) return;
    host.dataset.view = homeView;

    if (homeView === 'calendar') {
      host.innerHTML = renderHomeCalendar(shown);
      return;
    }
    if (!shown.length) {
      host.innerHTML = `<div class="fc-empty">
        <h2>${homeFilter === 'past' ? '還沒有已結束的旅行紀錄' : '下一趟，想去哪裡？'}</h2>
        <p>${homeFilter === 'past' ? '完成後的旅程會留在這裡，方便日後查帳或參考行程。' : '先建立旅程追蹤機票與住宿，或到探索頁找便宜出發日。'}</p>
        ${homeFilter === 'past' ? '' : '<button type="button" class="btn btn-primary" data-jp-create>＋ 新增旅程</button>'}
      </div>`;
      return;
    }
    const next = JourneyModel.nextTrip(upcoming);
    host.innerHTML = homeView === 'list'
      ? renderHomeList(shown, isPast)
      : renderHomeCards(shown, isPast, next);
    if (homeView === 'cards' && homeFilter === 'upcoming' && next) {
      hydrateHeroMetrics(next);
    }
  }

  async function loadHome() {
    await Promise.allSettled([
      get('/api/trips?include_past=true')
        .then(data => renderHome(data.trips || []))
        .catch(() => {
          const host = $('jp-featured');
          if (host) {
            host.innerHTML = '<div class="jp-empty"><h2>暫時無法讀取旅程</h2><p>資料還在，請確認後端連線後再試。</p><button class="btn btn-ghost" type="button" data-jp-retry>重新載入</button></div>';
          }
        }),
      get('/api/signals')
        .then(data => renderSignalsStrip(data.signals || []))
        .catch(() => renderSignalsStrip([])),
      get('/api/today?limit=3')
        .then(data => {
          const flights = (data.all || []).length;
          const stays = (data.stays?.cards || []).length;
          const total = flights + stays;
          const el = $('fc-deals-shortcut-sub');
          if (el) el.textContent = total ? `${total} 筆降價或期限動態` : '目前沒有新的價格異動';
        })
        .catch(() => {}),
    ]);
  }

  function renderIdeas(deals) {
    currentIdeas = JourneyModel.ideas(deals);
    const host = $('jp-ideas');
    if (!host) return;
    const total = typeof _costMode !== 'undefined' && _costMode === 'total';
    host.innerHTML = `<div class="jp-section-heading"><div><h2>推薦出發日期</h2><p class="jp-muted">${total ? '機票＋住宿估算' : '依觀測最低票價排序'}</p></div><button type="button" class="fc-link-btn" onclick="Workbench.go('calendar')">查看國定連假 →</button></div>`
      + (currentIdeas.length
        ? `<div class="jp-idea-grid">${currentIdeas.map((d, index) => `<article class="jp-idea-card"><div class="jp-idea-city"><span class="jp-city-code">${esc(d.dest)}</span><h3>${esc(d.dest_label || d.dest)}</h3></div><p class="fc-num">${esc(d.depart)} — ${esc(d.return)}</p><div class="jp-idea-price"><span><small>${esc(total ? (d._stayMissing ? '機票觀測價 · 住宿尚無估價' : '機票＋住宿估算') : '來回機票觀測價')}</small><strong>${esc(fmt(d.total_twd))}</strong></span><span class="jp-idea-nights">${esc(d.nights)} 晚</span></div><button type="button" class="btn btn-ghost btn-sm" data-jp-idea="${index}">帶入規劃 ${glyph('chevronRight', 14)}</button></article>`).join('')}</div>`
        : '<div class="jp-empty"><h3>目前沒有符合條件的日期</h3><p>試著調整上方篩選條件或日期範圍。</p></div>')
      + '<p class="jp-data-note">以上為觀測票價，預訂前請確認即時報價。</p>';
  }

  /* ---------- 0. Model 2: Curated All-In Trip Packages (#tab-radar) ---------- */
  function fmtMoney(v) {
    return v == null ? '—' : `NT$${Math.round(Number(v)).toLocaleString()}`;
  }

  function addDaysIso(iso, days) {
    if (!iso || !/^\d{4}-\d{2}-\d{2}$/.test(iso)) return '';
    const d = new Date(iso + 'T00:00:00Z');
    d.setUTCDate(d.getUTCDate() + days);
    return d.toISOString().slice(0, 10);
  }

  function calcLeaveDays(departIso, nights) {
    if (!departIso || !/^\d{4}-\d{2}-\d{2}$/.test(departIso)) return nights;
    let leave = 0;
    const totalDays = nights + 1;
    for (let i = 0; i < totalDays; i++) {
      const iso = addDaysIso(departIso, i);
      const dow = new Date(iso + 'T00:00:00Z').getUTCDay();
      if (dow === 0 || dow === 6 || radarHolidaySet.has(iso)) continue;
      leave += 1;
    }
    return leave;
  }

  function fallbackNightlyByCountry(country) {
    return { '日本': 3000, '韓國': 2500, '越南': 1600, '泰國': 1800 }[country] || 2600;
  }

  function vibeByCountry(country) {
    return {
      '日本': '在地美食・散步逛街',
      '韓國': '海景咖啡・烤肉放鬆',
      '越南': '高 CP 度假・夜市美食',
      '泰國': '按摩放鬆・熱帶美食',
    }[country] || '輕鬆探索・在地美食';
  }

  function renderActiveTripStrip(trips) {
    // 已整合進視覺化狀態小條 #fc-context-ribbon，不再疊第二條橫幅
    renderContextRibbon();
  }

  function buildPackages() {
    const watch = radarWatchData?.watches?.[0];
    if (!watch) return [];
    const seen = new Set();
    const raw = (watch.cards || []).filter(c => {
      if (!c.destination || !c.date || c.price_twd == null) return false;
      if (seen.has(c.destination)) return false;
      seen.add(c.destination);
      return true;
    }).sort((a, b) =>
      Number(Boolean(b.special_low)) - Number(Boolean(a.special_low)) ||
      (b.discount_pct || 0) - (a.discount_pct || 0) ||
      (a.price_twd || 999999) - (b.price_twd || 999999)
    );

    return raw.slice(0, 18).map(c => {
      const nights = c.return_date
        ? Math.max(1, Math.round((Date.parse(c.return_date + 'T00:00:00Z') - Date.parse(c.date + 'T00:00:00Z')) / 86400000))
        : pkgNights;
      const retDate = c.return_date || addDaysIso(c.date, nights);
      const costInfo = cityCostCache.get(c.destination);
      const stayNightly = costInfo?.stay_p50 || fallbackNightlyByCountry(c.country);
      const flightRt = c.return_date ? Number(c.price_twd) : Math.round(Number(c.price_twd) * 2.05);
      const stayPerPerson = Math.round((stayNightly * nights) / 2);
      const totalPerPerson = Math.round(flightRt + stayPerPerson);
      const leaveDays = calcLeaveDays(c.date, nights);
      return {
        ...c,
        nights,
        days: nights + 1,
        retDate,
        flightRt,
        flightIsEstimatedRt: !c.return_date,
        stayNightly,
        stayPerPerson,
        totalPerPerson,
        leaveDays,
        costInfo,
        vibe: costInfo?.transfer_label ? costInfo.transfer_label : vibeByCountry(c.country),
      };
    });
  }

  function renderPackageDrawer(pkg) {
    const host = $('fc-pkg-drawer');
    if (!host) return;
    if (!pkg) {
      host.hidden = true;
      host.innerHTML = '';
      return;
    }
    host.hidden = false;
    const origin = pkg.origin || CONFIG.home_origin || 'TPE';
    const leaveText = pkg.leaveDays === 0 ? '免請假' : `請 ${pkg.leaveDays} 天`;
    const dailyRange = pkg.costInfo?.daily_low
      ? `${fmtMoney(pkg.costInfo.daily_low)}/天`
      : '';

    host.innerHTML = `<div class="fc-pkg-deck">
        <div class="fc-pkg-deck-route">
          <div class="fc-pkg-route-viz">
            <span class="fc-iata">${esc(origin)}</span>
            <span class="fc-route-line" aria-hidden="true"><i></i>${glyph('plane', 13)}<i></i></span>
            <span class="fc-iata">${esc(pkg.destination)}</span>
            <strong>${esc(pkg.destination_label || pkg.destination)}</strong>
          </div>
          <div class="fc-pkg-deck-meta fc-num">
            <span>${esc(shortRange(pkg.date, pkg.retDate))}</span>
            <span>·</span>
            <span>${pkg.days}天${pkg.nights}夜</span>
            <span>·</span>
            <span>${esc(leaveText)}</span>
          </div>
        </div>

        <div class="fc-flow-steps" aria-label="建立後自動完成四步驟">
          <span class="fc-flow-chip">${glyph('plane', 13)}機票</span>
          <span class="fc-flow-sep" aria-hidden="true">›</span>
          <span class="fc-flow-chip">${glyph('route', 13)}景點</span>
          <span class="fc-flow-sep" aria-hidden="true">›</span>
          <span class="fc-flow-chip">${glyph('hotel', 13)}住宿</span>
          <span class="fc-flow-sep" aria-hidden="true">›</span>
          <span class="fc-flow-chip">${glyph('utensils', 13)}餐廳</span>
        </div>

        <div class="fc-pkg-deck-nums">
          <div class="fc-deck-stat">
            <span>機＋酒 / 人</span>
            <strong class="fc-num">${fmtMoney(pkg.totalPerPerson)}</strong>
          </div>
          ${dailyRange ? `<div class="fc-deck-stat"><span>當地估</span><strong class="fc-num">${esc(dailyRange)}</strong></div>` : ''}
          <div class="fc-deck-stat" id="fc-pkg-live-cost" hidden>
            <span>整趟估 / 人</span>
            <strong class="fc-num" id="fc-pkg-live-pp">—</strong>
          </div>
        </div>

        <div class="fc-pkg-drawer-acts">
          ${safeHttpUrl(pkg.booking_url) ? `<a class="btn btn-ghost btn-sm" href="${esc(safeHttpUrl(pkg.booking_url))}" target="_blank" rel="noopener">查票 ↗</a>` : ''}
          <button type="button" class="btn btn-primary btn-sm" data-pkg-launch>建立旅程 →</button>
        </div>
      </div>`;

    // Fetch real /api/trip-cost breakdown in background
    const costUrl = `/api/trip-cost?origin=${encodeURIComponent(origin)}&destination=${encodeURIComponent(pkg.destination)}&depart=${encodeURIComponent(pkg.date)}&return_date=${encodeURIComponent(pkg.retDate)}&adults=2&rooms=1`;
    get(costUrl).then(costData => {
      const box = $('fc-pkg-live-cost');
      const val = $('fc-pkg-live-pp');
      if (!box || !val || radarDealsCache[pkgSelectedIdx]?.destination !== pkg.destination) return;
      const pp = costData?.per_person?.mid;
      if (pp != null) {
        val.textContent = fmtMoney(pp);
        box.hidden = false;
      }
    }).catch(() => {});
  }

  function renderRadarDeals() {
    const countriesHost = $('fc-radar-countries');
    const dealsHost = $('fc-radar-deals');
    if (!dealsHost) return;

    const watch = radarWatchData?.watches?.[0];
    if (!watch) {
      if (countriesHost) countriesHost.innerHTML = '';
      dealsHost.innerHTML = `<div class="fc-empty">
        <h3>尚未設定探索國家</h3>
        <button type="button" class="btn btn-primary btn-sm" onclick="Workbench.explore('prices')">設定國家</button>
      </div>`;
      renderPackageDrawer(null);
      return;
    }

    const allPkgs = buildPackages();
    const countries = (watch.country_summary || []).map(c => c.country);

    if (countriesHost) {
      const pills = [
        { id: 'all', label: '全部' },
        { id: 'budget', label: '≤ 1.5 萬' },
        { id: 'low-leave', label: '≤ 2 天假' },
        ...countries.map(c => ({ id: `c:${c}`, label: c })),
      ];
      countriesHost.innerHTML = pills.map(p => `<button type="button" class="fc-pkg-pill ${pkgFilter === p.id ? 'active' : ''}" data-pkg-filter="${esc(p.id)}">${esc(p.label)}</button>`).join('');
    }

    const filtered = allPkgs.filter(p => {
      if (pkgFilter === 'all') return true;
      if (pkgFilter === 'budget') return p.totalPerPerson <= 15000;
      if (pkgFilter === 'low-leave') return p.leaveDays <= 2;
      if (pkgFilter.startsWith('c:')) return p.country === pkgFilter.slice(2);
      return true;
    });

    radarDealsCache = filtered.slice(0, 6);
    if (pkgSelectedIdx >= radarDealsCache.length) pkgSelectedIdx = 0;

    // Warm real /api/city-costs/{dest} for visible packages (cache hits & misses once per destination)
    const missingCosts = radarDealsCache.map(p => p.destination).filter(code => !cityCostCache.has(code));
    if (missingCosts.length) {
      missingCosts.forEach(code => cityCostCache.set(code, null));
      Promise.allSettled(missingCosts.map(code =>
        get(`/api/city-costs/${encodeURIComponent(code)}`)
          .then(d => { if (d && d.city_code) cityCostCache.set(code, d); })
          .catch(() => {})
      )).then(results => {
        if (activeSection() === 'radar' && results.some(r => r.status === 'fulfilled')) {
          renderRadarDeals();
        }
      });
    }

    if (!radarDealsCache.length) {
      dealsHost.innerHTML = `<div class="fc-empty">
        <h3>沒有符合條件的提案</h3>
        <button type="button" class="btn btn-ghost btn-sm" data-pkg-filter="all">重設篩選</button>
      </div>`;
      renderPackageDrawer(null);
      return;
    }

    dealsHost.innerHTML = `<div class="fc-pkg-grid">${radarDealsCache.map((p, idx) => {
      const selected = idx === pkgSelectedIdx;
      const leaveBadge = p.leaveDays === 0 ? '免請假' : `請${p.leaveDays}天`;
      const flightPct = Math.max(12, Math.min(88, Math.round((p.flightRt / Math.max(1, p.totalPerPerson)) * 100)));
      const mmdd = `${String(p.date).slice(5).replace('-', '/')}–${String(p.retDate).slice(5).replace('-', '/')}`;
      return `<article class="fc-pkg-card ${selected ? 'is-selected' : ''}" role="button" tabindex="0" data-pkg-select="${idx}" aria-pressed="${selected}">
        <div class="fc-pkg-top">
          <div class="fc-pkg-city">
            <h3>${esc(p.destination_label || p.destination)}</h3>
            <span class="fc-pkg-code">${esc(p.destination)}</span>
          </div>
          <div class="fc-pkg-badges">
            ${p.discount_pct >= 8 ? `<span class="fc-deal-pill fc-num">-${Math.round(p.discount_pct)}%</span>` : ''}
            <span class="fc-deal-pill is-muted">${esc(leaveBadge)}</span>
          </div>
        </div>

        <div class="fc-pkg-date fc-num">
          ${glyph('calendar', 13)}
          <span>${esc(mmdd)}</span>
          <span class="fc-muted">· ${p.days}天${p.nights}夜</span>
        </div>

        <div class="fc-cost-viz" title="機票 ${fmtMoney(p.flightRt)} ＋ 飯店 ${fmtMoney(p.stayPerPerson)}">
          <div class="fc-cost-bar" aria-hidden="true">
            <span class="fc-cost-seg is-flight" style="width:${flightPct}%"></span>
            <span class="fc-cost-seg is-stay" style="width:${100 - flightPct}%"></span>
          </div>
          <div class="fc-cost-legend fc-num">
            <span>${glyph('plane', 12)}${fmtMoney(p.flightRt)}</span>
            <span>${glyph('hotel', 12)}${fmtMoney(p.stayPerPerson)}</span>
          </div>
        </div>

        <div class="fc-pkg-total">
          <strong class="fc-num">${fmtMoney(p.totalPerPerson)}<small>/人</small></strong>
          <span class="fc-pkg-go" aria-hidden="true">→</span>
        </div>
      </article>`;
    }).join('')}</div>`;

    renderPackageDrawer(radarDealsCache[pkgSelectedIdx]);
  }

  function renderRadarWatchlist() {
    const host = $('fc-radar-watchlist');
    const sub = $('fc-radar-watch-sub');
    if (!host) return;
    const flights = (radarFlights || []).filter(f => !f.archived);
    const stays = radarStayDeals || [];
    if (sub) {
      sub.textContent = `${flights.length} 條航線${stays.length ? ` · ${stays.length} 筆住宿` : ''}`;
    }
    if (!flights.length && !stays.length) {
      host.innerHTML = `<div class="fc-empty">
        <h3>還沒有追蹤中的航線</h3>
        <button type="button" class="btn btn-ghost btn-sm" onclick="Workbench.quickTrackFlight()">＋ 追蹤航線</button>
      </div>`;
      return;
    }

    const flightRows = flights.slice(0, 6).map(f => {
      const price = f.current_price?.best_price;
      const url = f.current_price?.booking_url;
      const age = f.current_price?.provenance?.age_text || f.freshness?.label || '';
      const airline = f.current_price?.airline || '';
      const targetHit = f.target_price && price && price <= f.target_price;
      return `<div class="fc-watch-row">
        <div class="fc-watch-info">
          <strong>${esc(f.origin)} → ${esc(f.destination)} · ${esc(shortRange(f.date, f.return_date))}</strong>
          <small>${esc([f.return_date ? '來回' : '單程', airline, age].filter(Boolean).join(' · '))}</small>
        </div>
        <div class="fc-watch-price">
          <strong class="fc-num ${targetHit ? 'is-good' : ''}">${price != null ? fmtMoney(price) : '等待報價'}</strong>
          ${f.target_price ? `<small class="fc-num">目標 ${fmtMoney(f.target_price)}</small>` : ''}
        </div>
        <div class="fc-watch-acts">
          ${safeHttpUrl(url) ? `<a class="fc-link-btn" href="${esc(safeHttpUrl(url))}" target="_blank" rel="noopener">查價 ↗</a>` : ''}
          <button type="button" class="fc-deal-cta" data-radar-track-book="${esc(f.id)}">下單排行程</button>
        </div>
      </div>`;
    }).join('');

    const stayRows = stays.slice(0, 3).map(s => {
      const prop = s.property || {};
      const tr = s.track || {};
      const st = s.advice?.stats || {};
      return `<div class="fc-watch-row">
        <div class="fc-watch-info">
          <strong>${esc(prop.name || tr.city_name || '住宿')}</strong>
          <small>住宿 · ${esc(shortRange(tr.checkin, tr.checkout))} · ${esc(s.advice?.summary || s.signal_label || '')}</small>
        </div>
        <div class="fc-watch-price">
          <strong class="fc-num is-good">${st.current != null ? `${fmtMoney(st.current)}/晚` : '—'}</strong>
          ${st.total_twd != null ? `<small class="fc-num">共 ${fmtMoney(st.total_twd)}</small>` : ''}
        </div>
        <div class="fc-watch-acts">
          <button type="button" class="fc-link-btn" onclick="Workbench.tracking('stay')">查看 →</button>
        </div>
      </div>`;
    }).join('');

    host.innerHTML = `<div class="fc-watch-list">${flightRows}${stayRows}</div>`;
  }

  function updateWatchlistBadge() {
    const badge = $('fc-watchlist-count');
    if (!badge) return;
    const activeFlights = (radarFlights || []).filter(f => !f.archived).length;
    const activeStays = (radarStayTracks && radarStayTracks.length) ? radarStayTracks.length : (radarStayDeals || []).length;
    const activeFx = (radarFxItems || []).length;
    const total = activeFlights + activeStays + activeFx;
    badge.textContent = total ? String(total) : '';
    badge.hidden = total === 0;
  }

  function renderContextRibbon() {
    const host = $('fc-context-ribbon');
    if (!host) return;
    const items = [];

    // 1. Next upcoming trip as a sleek visual chip (replaces redundant separate top banner)
    const isPast = t => t.phase === 'done' || (t.return_date || t.depart_date) < tsTodayIso();
    const upcoming = (homeTrips || []).filter(t => !isPast(t));
    const nextTrip = JourneyModel.nextTrip(upcoming);
    if (nextTrip) {
      const shortCountdown = String(nextTrip.countdown || '').replace(/（.*?）/g, '').trim() || shortRange(nextTrip.depart_date, nextTrip.return_date);
      items.push(`<button type="button" class="fc-ribbon-item is-trip" data-jp-trip="${esc(nextTrip.id)}">
        ${glyph('briefcase', 13)}
        <span class="fc-ribbon-text"><strong>${esc(nextTrip.name)}</strong></span>
        <span class="fc-ribbon-tag fc-num">${esc(shortCountdown)}</span>
        <span class="fc-ribbon-arrow">→</span>
      </button>`);
    }

    // 2. FX low with visual mini percentile gauge bar
    const goodFx = (radarFxItems || []).filter(it => {
      const act = it.analysis?.action;
      return act === 'CHEAP' || act === 'GOOD' || it.analysis?.target?.hit;
    });
    goodFx.slice(0, 1).forEach(it => {
      const rate = it.analysis?.current ?? it.latest_rate ?? it.analysis?.latest_rate;
      const rateStr = rate != null ? (typeof fxRate === 'function' ? fxRate(Number(rate)) : Number(rate).toFixed(2)) : '';
      const pctPos = it.analysis?.percentile != null ? Math.max(4, Math.min(96, Math.round(it.analysis.percentile))) : 10;
      items.push(`<button type="button" class="fc-ribbon-item is-good" onclick="Workbench.tracking('fx')" title="近一年相對低點">
        <span class="fc-ribbon-dot"></span>
        <span class="fc-ribbon-text fc-num"><strong>${esc(it.base || it.pair)}</strong> ${esc(rateStr)}</span>
        <span class="fc-mini-gauge" aria-hidden="true"><i style="left:${pctPos}%"></i></span>
        <span class="fc-ribbon-tag is-good">低點</span>
      </button>`);
    });

    // 3. Stay opportunity compact visual chip
    if (radarStayDeals.length) {
      const s = radarStayDeals[0];
      const prop = s.property || {};
      const tr = s.track || {};
      const st = s.advice?.stats || {};
      if (st.current != null) {
        const shortName = tr.city_name ? `${tr.city_name}住宿` : (prop.name || '住宿').slice(0, 8);
        items.push(`<button type="button" class="fc-ribbon-item" onclick="Workbench.toggleWatchlistDrawer(true)" title="${esc(prop.name || '')}">
          ${glyph('hotel', 13)}
          <span class="fc-ribbon-text"><strong>${esc(shortName)}</strong></span>
          <span class="fc-ribbon-tag is-good fc-num">${fmtMoney(st.current)}/晚</span>
        </button>`);
      }
    }

    // 4. Urgent signal if any
    if (items.length < 3 && (homeSignals || []).length) {
      const s = homeSignals[0];
      const attr = s.trip_id
        ? `data-jp-trip="${esc(s.trip_id)}"`
        : `data-wb-watchlist-open="1"`;
      items.push(`<button type="button" class="fc-ribbon-item is-warn" ${attr}>
        <span class="fc-ribbon-dot"></span>
        <span class="fc-ribbon-text"><strong>${esc(s.title)}</strong></span>
        <span class="fc-ribbon-arrow">→</span>
      </button>`);
    }

    if (!items.length) {
      host.hidden = true;
      host.innerHTML = '';
      return;
    }
    host.hidden = false;
    host.innerHTML = items.slice(0, 3).join('');
  }

  function renderWatchlistDrawer() {
    const body = $('fc-watchlist-body');
    if (!body) return;
    const flights = (radarFlights || []).filter(f => !f.archived);
    const stays = (radarStayTracks && radarStayTracks.length) ? radarStayTracks : (radarStayDeals || []);
    const fxList = radarFxItems || [];

    const flightHtml = flights.length
      ? flights.map(f => {
          const price = f.current_price?.best_price;
          const url = f.current_price?.booking_url;
          const targetHit = f.target_price && price && price <= f.target_price;
          return `<div class="fc-drawer-row">
            <div class="fc-drawer-row-main">
              <strong>${esc(f.origin)} → ${esc(f.destination)}</strong>
              <small class="fc-num">${esc(shortRange(f.date, f.return_date))}${f.target_price ? ` · 目標 ${fmtMoney(f.target_price)}` : ''}</small>
            </div>
            <div class="fc-drawer-row-right">
              <strong class="fc-num ${targetHit ? 'is-good' : ''}">${price != null ? fmtMoney(price) : '等待報價'}</strong>
              <div class="fc-drawer-row-acts">
                ${safeHttpUrl(url) ? `<a class="fc-link-btn" href="${esc(safeHttpUrl(url))}" target="_blank" rel="noopener">查價 ↗</a>` : ''}
                <button type="button" class="fc-link-btn" data-radar-track-book="${esc(f.id)}" onclick="Workbench.toggleWatchlistDrawer(false)">下單排行程</button>
              </div>
            </div>
          </div>`;
        }).join('')
      : `<div class="fc-drawer-empty">尚無追蹤中的機票航線。</div>`;

    const stayHtml = stays.length
      ? stays.map(s => {
          const prop = s.property || {};
          const tr = s.track || s;
          const st = s.advice?.stats || {};
          const nightly = st.current ?? tr.latest_nightly ?? null;
          return `<div class="fc-drawer-row">
            <div class="fc-drawer-row-main">
              <strong>${esc(prop.name || tr.property_name || tr.city_name || '住宿追蹤')}</strong>
              <small class="fc-num">${esc(shortRange(tr.checkin, tr.checkout))}${s.advice?.summary ? ` · ${esc(s.advice.summary)}` : ''}</small>
            </div>
            <div class="fc-drawer-row-right">
              <strong class="fc-num is-good">${nightly != null ? `${fmtMoney(nightly)}/晚` : '觀測中'}</strong>
              <button type="button" class="fc-link-btn" onclick="Workbench.toggleWatchlistDrawer(false);Workbench.tracking('stay')">查看 →</button>
            </div>
          </div>`;
        }).join('')
      : `<div class="fc-drawer-empty">尚無追蹤中的住宿。</div>`;

    const fxTagMap = { CHEAP: '時機佳', GOOD: '偏低', NEUTRAL: '普通', EXPENSIVE: '偏貴' };
    const fxHtml = fxList.length
      ? fxList.map(it => {
          const rate = it.analysis?.current ?? it.latest_rate ?? it.analysis?.latest_rate;
          const rateStr = rate != null ? (typeof fxRate === 'function' ? fxRate(Number(rate)) : (Number(rate) >= 1 ? Number(rate).toFixed(2) : Number(rate).toFixed(4))) : '—';
          const act = it.analysis?.action || '';
          const good = act === 'CHEAP' || act === 'GOOD';
          return `<div class="fc-drawer-row">
            <div class="fc-drawer-row-main">
              <strong>${esc(it.base || it.pair)} / ${esc(it.quote || 'TWD')}</strong>
              <small>${it.analysis?.cheaper_than_pct != null ? `比近一年 ${Math.round(it.analysis.cheaper_than_pct)}% 日子便宜` : (it.label || '匯率追蹤中')}</small>
            </div>
            <div class="fc-drawer-row-right">
              <strong class="fc-num ${good ? 'is-good' : ''}">${esc(rateStr)}</strong>
              ${fxTagMap[act] ? `<small class="${good ? 'is-good' : 'fc-muted'}">${esc(fxTagMap[act])}</small>` : ''}
            </div>
          </div>`;
        }).join('')
      : `<div class="fc-drawer-empty">尚無追蹤中的外幣。</div>`;

    body.innerHTML = `
      <section class="fc-drawer-sec">
        <div class="fc-drawer-sec-head">
          <h3>機票追蹤 (${flights.length})</h3>
          <button type="button" class="fc-link-btn" onclick="Workbench.toggleWatchlistDrawer(false);Workbench.quickTrackFlight()">＋ 新增航線</button>
        </div>
        <div class="fc-drawer-list">${flightHtml}</div>
      </section>
      <section class="fc-drawer-sec">
        <div class="fc-drawer-sec-head">
          <h3>住宿追蹤 (${stays.length})</h3>
          <button type="button" class="fc-link-btn" onclick="Workbench.toggleWatchlistDrawer(false);Workbench.explore('stays')">＋ 搜住宿</button>
        </div>
        <div class="fc-drawer-list">${stayHtml}</div>
      </section>
      <section class="fc-drawer-sec">
        <div class="fc-drawer-sec-head">
          <h3>匯率盯盤 (${fxList.length})</h3>
          <button type="button" class="fc-link-btn" onclick="Workbench.toggleWatchlistDrawer(false);Workbench.tracking('fx')">換匯計算 →</button>
        </div>
        <div class="fc-drawer-list">${fxHtml}</div>
      </section>`;
  }

  async function toggleWatchlistDrawer(force) {
    const drawer = $('fc-watchlist-drawer');
    const backdrop = $('fc-watchlist-backdrop');
    const btn = $('fc-watchlist-btn');
    if (!drawer || !backdrop) return;
    const open = typeof force === 'boolean' ? force : drawer.hidden;
    drawer.hidden = !open;
    backdrop.hidden = !open;
    if (btn) btn.setAttribute('aria-expanded', String(open));
    document.body.classList.toggle('fc-watchlist-open', open);
    if (open) {
      renderWatchlistDrawer();
      // Fresh background refresh without blocking drawer open
      await Promise.allSettled([
        get('/api/flights').then(rows => { radarFlights = Array.isArray(rows) ? rows : []; }).catch(() => {}),
        get('/api/stays/tracks').then(d => { radarStayTracks = Array.isArray(d) ? d : (d?.tracks || []); }).catch(() => {}),
        get('/api/fx/tracked?series=30').then(d => { radarFxItems = d?.items || []; }).catch(() => {}),
      ]);
      updateWatchlistBadge();
      if (!drawer.hidden) renderWatchlistDrawer();
    }
  }

  /* ---------- Omni-Entry Bar (Single Unified Front Door) ---------- */
  function initOmniDefaults() {
    const d1 = addDaysIso(tsTodayIso(), 45);
    const d2 = addDaysIso(tsTodayIso(), 49);
    const fill = (id, val) => { const el = $(id); if (el && !el.value) el.value = val; };
    fill('fc-of-depart', d1);
    fill('fc-of-return', d2);
    fill('fc-os-in', d1);
    fill('fc-os-out', d2);
    fill('fc-ow-depart', d1);
  }

  function setOmniMode(mode) {
    const shell = $('fc-omni-shell');
    if (!shell) return;
    shell.querySelectorAll('[data-omni-mode]').forEach(btn => {
      const on = btn.dataset.omniMode === mode;
      btn.classList.toggle('active', on);
      btn.setAttribute('aria-selected', String(on));
    });
    shell.querySelectorAll('[data-omni-panel]').forEach(panel => {
      panel.hidden = panel.dataset.omniPanel !== mode;
    });
    const firstInput = shell.querySelector(`[data-omni-panel="${mode}"] input:not([type="date"]), [data-omni-panel="${mode}"] input`);
    firstInput?.focus();
  }

  async function submitOmniAsk(sampleText) {
    const input = $('fc-omni-ask');
    const text = (sampleText != null ? sampleText : input?.value || '').trim();
    if (!text) {
      input?.focus();
      toast('先說一句你想做的事：找便宜、建旅程、排行程、記帳或查匯率', 'info');
      return;
    }
    if (input) input.value = '';
    if (typeof openChatPanel === 'function') {
      await openChatPanel(text, true);
      return;
    }
    await go('plan');
    if (typeof loadPlan === 'function') await loadPlan();
    if (typeof switchPlanView === 'function') switchPlanView('ask');
    const nl = $('nl-text');
    if (nl) nl.value = text;
    if (typeof runParse === 'function') runParse();
  }

  async function submitOmniFlight() {
    const origin = ($('fc-of-origin')?.value || CONFIG.home_origin || 'TPE').trim().toUpperCase();
    const dest = ($('fc-of-dest')?.value || '').trim().toUpperCase();
    const depart = $('fc-of-depart')?.value || '';
    const ret = $('fc-of-return')?.value || '';
    if (!dest) { $('fc-of-dest')?.focus(); toast('請輸入目的地機場代碼，例如 NRT 或 KIX', 'info'); return; }
    if (!depart) { $('fc-of-depart')?.focus(); toast('請選擇出發日期', 'info'); return; }
    await explore('search');
    if ($('s-origin')) $('s-origin').value = origin;
    if ($('s-dest')) $('s-dest').value = dest;
    if ($('s-date')) $('s-date').value = depart;
    if ($('s-return')) $('s-return').value = ret;
    if (typeof doSearch === 'function') doSearch();
  }

  async function submitOmniStay() {
    const city = ($('fc-os-city')?.value || '').trim();
    const checkin = $('fc-os-in')?.value || '';
    const checkout = $('fc-os-out')?.value || '';
    const adults = $('fc-os-adults')?.value || '2';
    if (!city) { $('fc-os-city')?.focus(); toast('請輸入城市名稱或機場代碼，例如 大阪 或 TYO', 'info'); return; }
    if (!checkin || !checkout || checkout <= checkin) {
      $('fc-os-in')?.focus();
      toast('請確認入住與退房日期', 'info');
      return;
    }
    await explore('stays');
    if ($('st-city')) $('st-city').value = city;
    if ($('st-checkin')) $('st-checkin').value = checkin;
    if ($('st-checkout')) $('st-checkout').value = checkout;
    if ($('st-adults')) $('st-adults').value = adults;
    if (typeof doStaySearch === 'function') doStaySearch();
  }

  async function submitOmniWatch() {
    const origin = ($('fc-ow-origin')?.value || CONFIG.home_origin || 'TPE').trim().toUpperCase();
    const destination = ($('fc-ow-dest')?.value || '').trim().toUpperCase();
    const date = $('fc-ow-depart')?.value || '';
    const targetRaw = ($('fc-ow-target')?.value || '').trim();
    if (!/^[A-Z]{3}$/.test(destination)) {
      $('fc-ow-dest')?.focus();
      toast('請輸入 3 碼目的地機場代碼（例如 KIX、NRT、ICN）', 'info');
      return;
    }
    if (!date) { $('fc-ow-depart')?.focus(); toast('請選擇出發日期', 'info'); return; }
    try {
      await planPost('/api/flights', {
        origin, destination, date, return_date: null,
        cabin: 'ECONOMY', stops: 'ANY',
        target_price: targetRaw ? Number(targetRaw) : null,
      });
      if ($('fc-ow-dest')) $('fc-ow-dest').value = '';
      if ($('fc-ow-target')) $('fc-ow-target').value = '';
      toast(`已加入追蹤 ${origin} → ${destination}，降價時通知你`, 'success');
      await loadRadar();
    } catch (err) {
      toast(`加入追蹤失敗：${err.message}`, 'error');
    }
  }

  async function loadRadar() {
    initOmniDefaults();
    await Promise.allSettled([
      get('/api/holidays').then(data => {
        const set = new Set();
        (data?.holidays || []).forEach(h => {
          if (!h.range_start) return;
          const end = h.range_end || h.range_start;
          let cur = h.range_start;
          for (let i = 0; i < 20 && cur <= end; i++) {
            set.add(cur);
            cur = addDaysIso(cur, 1);
          }
        });
        radarHolidaySet = set;
      }).catch(() => {}),
      get('/api/watches/dashboard?trip_type=any').then(data => {
        radarWatchData = data;
        renderRadarDeals();
      }).catch(() => {
        const host = $('fc-radar-deals');
        if (host) host.innerHTML = '<div class="jp-empty"><h3>暫時無法讀取提案</h3><button type="button" class="btn btn-ghost" onclick="Workbench.reloadRadar()">重試</button></div>';
      }),
      get('/api/flights').then(rows => {
        radarFlights = Array.isArray(rows) ? rows : [];
        renderRadarWatchlist();
        updateWatchlistBadge();
      }).catch(() => {}),
      get('/api/stays/tracks').then(d => {
        radarStayTracks = Array.isArray(d) ? d : (d?.tracks || []);
        updateWatchlistBadge();
      }).catch(() => {}),
      get('/api/today?limit=4').then(data => {
        radarStayDeals = data?.stays?.cards || [];
        renderRadarWatchlist();
        renderContextRibbon();
      }).catch(() => {}),
      get('/api/fx/tracked?series=30').then(d => {
        radarFxItems = d?.items || [];
        updateWatchlistBadge();
        renderContextRibbon();
      }).catch(() => {}),
      get('/api/trips?include_past=true').then(data => {
        homeTrips = data.trips || [];
        renderActiveTripStrip(homeTrips);
      }).catch(() => {}),
      get('/api/signals').then(data => {
        renderSignalsStrip(data.signals || []);
        renderContextRibbon();
      }).catch(() => {}),
    ]);
  }

  /* ---------- 1-Click "我下單了，一鍵套用整包方案" Modal ---------- */
  async function bookDealIntoTrip(deal) {
    if (!deal) return;
    const origin = deal.origin || CONFIG.home_origin || 'TPE';
    const dest = deal.destination || deal.dest;
    const destLabel = deal.destination_label || dest;
    const depart = deal.date || deal.depart_date || '';
    const ret = deal.retDate || deal.return_date || addDaysIso(depart, pkgNights);
    const price = deal.flightRt != null ? Math.round(deal.flightRt)
      : deal.price_twd != null ? Math.round(deal.price_twd)
      : (deal.current_price?.best_price ? Math.round(deal.current_price.best_price) : '');
    const defaultName = `${origin === 'TPE' ? '台北' : origin} → ${destLabel}`;
    let chosenStyle = '美食吃爆＋輕鬆逛';

    openModal({
      title: '套用整包方案並開始無痛規劃',
      bodyHtml: `<p class="fc-muted" style="margin:0 0 14px;font-size:13px">已帶入去回程日期與機票行情。選一個旅行風格，建立後即可一鍵生成每日行程、推薦住宿區與高分餐廳。</p>
        <div class="nt-field">
          <label>這趟想怎麼玩？（將自動帶入 AI 排行程偏好）</label>
          <div class="fc-style-picks" id="bd-styles">
            ${['美食吃爆＋輕鬆逛', '經典必去＋不趕路', '深度散步＋咖啡店'].map((st, idx) =>
              `<button type="button" class="fc-pkg-pill ${idx===0?'active':''}" data-bd-style="${esc(st)}">${esc(st)}</button>`
            ).join('')}
          </div>
        </div>
        <div class="nt-field"><label for="bd-name">旅程名稱</label><input id="bd-name" value="${esc(defaultName)}" maxlength="80"></div>
        <div class="nt-row">
          <div class="nt-field"><label for="bd-depart">去程日期</label><input id="bd-depart" type="date" value="${esc(depart)}"></div>
          <div class="nt-field"><label for="bd-return">回程日期</label><input id="bd-return" type="date" value="${esc(ret)}"></div>
        </div>
        <div class="nt-row">
          <div class="nt-field"><label for="bd-adults">人數</label><input id="bd-adults" type="number" min="1" max="12" value="2"></div>
          <div class="nt-field"><label for="bd-rooms">房間數</label><input id="bd-rooms" type="number" min="1" max="6" value="1"></div>
        </div>
        <div class="nt-field"><label for="bd-price">實付機票總價（TWD，選填）</label><input id="bd-price" type="number" min="0" step="100" value="${esc(price)}" placeholder="留空之後再補"></div>
        <p id="bd-err" role="alert" style="color:var(--fc-danger);font-size:12.5px;margin:0"></p>`,
      confirmLabel: '建立並進入無痛規劃 →',
      onConfirm: async () => {
        const name = $('bd-name').value.trim() || defaultName;
        const d1 = $('bd-depart').value;
        const d2 = $('bd-return').value;
        const adults = Math.max(1, Number($('bd-adults').value || 2));
        const rooms = Math.max(1, Number($('bd-rooms').value || 1));
        const paid = $('bd-price').value.trim();
        if (!d1 || !d2 || d2 < d1) {
          $('bd-err').textContent = '請確認去回程日期（回程不可早於去程）。';
          return;
        }
        const btn = document.querySelector('[data-modal="confirm"]');
        if (btn) btn.disabled = true;
        try {
          const payload = {
            origin, destination: dest, depart_date: d1, return_date: d2,
            adults, rooms, name, status: 'booked',
          };
          if (deal._trackedFlightId) payload.flight_id = deal._trackedFlightId;
          const created = await planPost('/api/trips', payload);
          if (paid && Number(paid) > 0) {
            await planPatch(`/api/trips/${encodeURIComponent(created.id)}`, {
              status: 'booked',
              booked_flight_twd: Number(paid),
            }).catch(() => {});
          }
          pendingTripStyle = chosenStyle;
          closeModal(true);
          toast(`已建立「${created.name}」！照下方 4 步一鍵排好景點、住宿與餐廳`, 'success');
          await openJourney(created.id, false, 'overview');
        } catch (err) {
          $('bd-err').textContent = `建立失敗：${err.message}`;
          if (btn) btn.disabled = false;
        }
      },
    });

    $('bd-styles')?.addEventListener('click', e => {
      const btn = e.target.closest('[data-bd-style]');
      if (!btn) return;
      chosenStyle = btn.dataset.bdStyle;
      $('bd-styles').querySelectorAll('[data-bd-style]').forEach(b => b.classList.toggle('active', b === btn));
    });
  }

  /* ---------- Quick Track New Flight Modal (accessible from Radar / Topbar) ---------- */
  function quickTrackFlight() {
    const defDepart = addDaysIso(tsTodayIso(), 45);
    const defReturn = addDaysIso(tsTodayIso(), 50);
    openModal({
      title: '追蹤一條機票航線',
      bodyHtml: `<p class="fc-muted" style="margin:0 0 14px;font-size:13px">填好目的地與日期，系統每天自動幫你盯價；跌破目標價或創 30 日新低時通知。</p>
        <div class="nt-row">
          <div class="nt-field"><label for="qt-origin">出發地（機場代碼）</label><input id="qt-origin" value="${esc(CONFIG.home_origin || 'TPE')}" maxlength="3"></div>
          <div class="nt-field"><label for="qt-dest">目的地（例 NRT / KIX / ICN）</label><input id="qt-dest" placeholder="KIX" maxlength="3"></div>
        </div>
        <div class="nt-row">
          <div class="nt-field"><label for="qt-date">去程日期</label><input id="qt-date" type="date" value="${esc(defDepart)}"></div>
          <div class="nt-field"><label for="qt-return">回程日期（留空＝單程）</label><input id="qt-return" type="date" value="${esc(defReturn)}"></div>
        </div>
        <div class="nt-field"><label for="qt-target">目標票價（TWD，選填）</label><input id="qt-target" type="number" min="100" step="100" placeholder="例如 9000"></div>
        <p id="qt-err" role="alert" style="color:var(--fc-danger);font-size:12.5px;margin:0"></p>`,
      confirmLabel: '開始追蹤',
      onConfirm: async () => {
        const origin = ($('qt-origin').value || 'TPE').trim().toUpperCase();
        const destination = ($('qt-dest').value || '').trim().toUpperCase();
        const date = $('qt-date').value;
        const return_date = $('qt-return').value || null;
        const targetRaw = $('qt-target').value.trim();
        if (!/^[A-Z]{3}$/.test(destination)) { $('qt-err').textContent = '請填入 3 碼機場代碼（例如 NRT、KIX、ICN、BKK）。'; $('qt-dest').focus(); return; }
        if (!date) { $('qt-err').textContent = '請選擇去程日期。'; return; }
        if (return_date && return_date < date) { $('qt-err').textContent = '回程日期不可早於去程。'; return; }
        const btn = document.querySelector('[data-modal="confirm"]');
        if (btn) btn.disabled = true;
        try {
          await planPost('/api/flights', {
            origin, destination, date, return_date,
            cabin: 'ECONOMY', stops: 'ANY',
            target_price: targetRaw ? Number(targetRaw) : null,
          });
          closeModal(true);
          toast(`已開始追蹤 ${origin} → ${destination}`, 'success');
          loadRadar();
        } catch (err) {
          $('qt-err').textContent = `加入追蹤失敗：${err.message}`;
          if (btn) btn.disabled = false;
        }
      },
    });
    setTimeout(() => $('qt-dest')?.focus(), 40);
  }

  /* ---------- Painless 4-Step Trip Planner Deep Actions ---------- */
  async function painlessAction(kind) {
    if (!tripOpen()) return;
    if (kind === 'flight') {
      if (typeof openBookedForm === 'function') openBookedForm();
      else await switchTripView('bookings');
      return;
    }
    if (kind === 'generate') {
      await switchTripView('itinerary');
      if (typeof itinOpenWorkbench === 'function') {
        itinOpenWorkbench('itin-generate-workbench', 'itin-pref');
        const prefEl = $('itin-pref');
        if (prefEl && pendingTripStyle && !prefEl.value.trim()) {
          prefEl.value = pendingTripStyle;
          pendingTripStyle = '';
        }
      }
      return;
    }
    if (kind === 'stay-fit') {
      await switchTripView('itinerary');
      const fold = document.getElementById('itin-stay-disclosure');
      if (fold) {
        itinOpenWorkbench(fold.id);
        fold.scrollIntoView({ behavior: 'smooth', block: 'start' });
      } else {
        await switchTripView('bookings');
      }
      return;
    }
    if (kind === 'meals') {
      await switchTripView('itinerary');
      if (typeof itinMealOptions === 'function') itinMealOptions();
      return;
    }
  }

  /* ---------- Navigation Actions ---------- */
  async function go(key, options = {}) {
    if (key === 'radar') {
      activateTab('radar');
      if (!options.skipRoute) writeRoute('radar', Boolean(options.replace));
      return;
    }
    if (key === 'journeys') key = 'today';
    if (key === 'explore') return explore('prices');
    if (key === 'tracking') return tracking(trackKind || 'deals');
    if (key === 'stays') { stayMode = 'search'; }
    if (key === 'deals') { trackKind = 'deals'; }
    if (key === 'fx') { trackKind = 'fx'; }

    activateTab(key);
    const hashMap = {
      radar: 'radar',
      today: 'journeys',
      deals: 'tracking/deals',
      fx: 'tracking/fx',
      search: 'search',
      stays: stayMode === 'tracking' ? 'tracking/stay' : 'stays',
      plan: 'plan',
      calendar: 'calendar',
      status: 'status',
      usage: 'usage',
      assistant: 'assistant',
      trips: 'journeys',
    };
    if (!options.skipRoute) writeRoute(hashMap[key] || key, Boolean(options.replace));
  }

  async function tracking(kind = 'deals') {
    trackKind = ['deals', 'flight', 'stay', 'fx'].includes(kind) ? kind : 'deals';
    pendingTracking = true;
    try {
      if (trackKind === 'deals') {
        activateTab('deals');
      } else if (trackKind === 'flight') {
        trendsPurpose = 'tracking';
        if (await activateNav('tracking') === false) return;
      } else if (trackKind === 'stay') {
        stayMode = 'tracking';
        activateTab('stays');
      } else if (trackKind === 'fx') {
        activateTab('fx');
      }
      sync();
      writeRoute(`tracking/${trackKind}`);
      focusWorkspace();
    } finally {
      pendingTracking = false;
    }
  }

  async function explore(view = 'prices') {
    if (view === 'search') {
      activateTab('search');
      sync();
      writeRoute('search');
      focusWorkspace();
      return;
    }
    if (view === 'stays') {
      stayMode = 'search';
      activateTab('stays');
      sync();
      writeRoute('stays');
      focusWorkspace();
      return;
    }
    exploreView = view === 'dates' ? 'dates' : 'prices';
    trendsPurpose = 'explore';
    if (await activateNav('explore') === false) return;
    if (exploreView === 'dates' && typeof switchView === 'function') {
      switchView(typeof _trendView !== 'undefined' ? _trendView : 'cal');
    }
    sync();
    writeRoute(exploreView === 'dates' ? 'explore/dates' : 'explore');
    focusWorkspace();
  }

  async function openJourney(id, openAgent = false, view = 'overview') {
    await openTrip(id, view);
    sync();
    if (openAgent && tripOpen()) await openTripAgent();
  }

  async function planIdea(index) {
    const deal = currentIdeas[index];
    if (!deal) return;
    await go('plan');
    await loadPlan();
    $('rt-origin').value = deal.origin || CONFIG.home_origin;
    $('rt-dest').value = deal.dest;
    $('rt-date').value = deal.depart;
    $('rt-return').value = deal.return;
    switchPlanView('route');
    syncDateRangePairs();
    notice('rt-notice', `已帶入 ${esc(deal.dest_label || deal.dest)} 的日期，可立即搜尋即時票價或建立旅程。`, 'ok');
    focusWorkspace();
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
    const panel = $('fcChatPanel');
    if (!panel) return;
    const open = !panel.hidden;
    document.body.classList.toggle('fc-dock-open', open);
    document.body.classList.toggle('jp-dock-open', open);
    const btn = $('jp-agent-button');
    if (btn) btn.setAttribute('aria-expanded', String(open));
    const isMobile = open && window.matchMedia('(max-width: 820px)').matches;
    panel.setAttribute('aria-modal', String(isMobile));
    const main = $('workspace-main');
    if (main) main.inert = isMobile;
    const topbar = document.querySelector('.fc-topbar');
    if (topbar) topbar.inert = isMobile;
    const mobileNav = document.querySelector('.fc-mobile-nav');
    if (mobileNav) mobileNav.inert = isMobile;
    if (!open && panel.contains(document.activeElement)) btn?.focus();
  }

  function decorateTrip() {
    const row = document.querySelector('#trips-detail .ts-hero-row');
    if (row && tripOpen() && !row.querySelector('.jp-trip-cover')) {
      const cover = photo(currentTrip.trip, 'jp-trip-cover', true);
      if (cover) row.insertAdjacentHTML('beforeend', cover);
    }
    // Mirror mobile horizontal trip tabs inside #trips-detail
    const detail = $('trips-detail');
    const desktopTabs = document.querySelector('#jp-trip-navigation .ts-tabs');
    if (detail && desktopTabs) {
      let mobileHost = detail.querySelector('.fc-trip-mobile-tabs');
      if (!mobileHost) {
        const hero = detail.querySelector('.ts-hero');
        if (hero) {
          hero.insertAdjacentHTML('afterend', '<div class="fc-trip-mobile-tabs"></div>');
          mobileHost = detail.querySelector('.fc-trip-mobile-tabs');
        }
      }
      if (mobileHost) mobileHost.innerHTML = desktopTabs.outerHTML;
    }
    sync();
  }

  /* ---------- Command Palette (⌘K) ---------- */
  function buildCommandItems(query) {
    const q = String(query || '').trim().toLowerCase();
    const base = [
      { group: '快速動作', icon: 'bell', label: '追蹤一條新機票航線', hint: '追價', run: () => quickTrackFlight() },
      { group: '快速動作', icon: 'plus', label: '新增一趟旅程', hint: '建立', run: () => openNewTripModal() },
      { group: '快速動作', icon: 'sparkles', label: '開啟旅行助理', hint: 'AI', run: () => toggleAgent() },
      { group: '快速動作', icon: 'sun', label: '切換亮色／暗色主題', hint: '主題', run: () => $('btn-theme')?.click() },
      { group: '工作區', icon: 'zap', label: '好價雷達（首頁）', hint: '雷達', run: () => go('radar') },
      { group: '工作區', icon: 'briefcase', label: '我的旅程', hint: '旅程', run: () => go('journeys') },
      { group: '工作區', icon: 'zap', label: '追價中心 — 今日機會', hint: '追價', run: () => tracking('deals') },
      { group: '工作區', icon: 'plane', label: '追價中心 — 機票追蹤', hint: '追價', run: () => tracking('flight') },
      { group: '工作區', icon: 'hotel', label: '追價中心 — 住宿追蹤', hint: '追價', run: () => tracking('stay') },
      { group: '工作區', icon: 'wallet', label: '追價中心 — 匯率追蹤', hint: '追價', run: () => tracking('fx') },
      { group: '工作區', icon: 'chart', label: '探索與規劃 — 價格靈感看板', hint: '探索', run: () => explore('prices') },
      { group: '工作區', icon: 'globe', label: '探索與規劃 — 低價地圖與日曆', hint: '探索', run: () => explore('dates') },
      { group: '工作區', icon: 'search', label: '搜尋機票', hint: '搜尋', run: () => explore('search') },
      { group: '工作區', icon: 'hotel', label: '搜尋住宿', hint: '搜尋', run: () => explore('stays') },
      { group: '工作區', icon: 'sparkles', label: '請假與假期規劃', hint: '規劃', run: () => go('plan') },
      { group: '工作區', icon: 'calendar', label: '國定連假行事曆', hint: '規劃', run: () => go('calendar') },
      { group: '系統', icon: 'activity', label: '自動追蹤與排程狀態', hint: '系統', run: () => go('status') },
      { group: '系統', icon: 'creditCard', label: 'API 花費帳本', hint: '系統', run: () => go('usage') },
      { group: '系統', icon: 'sliders', label: '助理設定與對話紀錄', hint: '系統', run: () => go('assistant') },
    ];
    const trips = (homeTrips || []).map(t => ({
      group: '我的旅程',
      icon: 'route',
      label: `${t.name}（${t.origin} → ${t.destination}）`,
      hint: t.depart_date,
      run: () => openJourney(t.id),
    }));
    const all = [...trips, ...base];
    return q ? all.filter(it => `${it.label} ${it.hint} ${it.group}`.toLowerCase().includes(q)) : all;
  }

  function renderCmdList(query) {
    cmdItems = buildCommandItems(query);
    if (cmdIndex >= cmdItems.length) cmdIndex = 0;
    const host = $('fc-cmd-list');
    if (!host) return;
    if (!cmdItems.length) {
      host.innerHTML = '<div class="jp-loading">找不到相符的項目</div>';
      return;
    }
    let lastGroup = '';
    host.innerHTML = cmdItems.map((it, idx) => {
      const head = it.group !== lastGroup ? `<div class="fc-cmd-group">${esc(it.group)}</div>` : '';
      lastGroup = it.group;
      return `${head}<button type="button" class="fc-cmd-item ${idx === cmdIndex ? 'is-selected' : ''}" data-cmd-idx="${idx}">${glyph(it.icon, 16)}<span>${esc(it.label)}</span><small>${esc(it.hint)}</small></button>`;
    }).join('');
  }

  function openCmd() {
    const bd = $('fc-cmd-backdrop');
    if (!bd) return;
    bd.hidden = false;
    cmdIndex = 0;
    const input = $('fc-cmd-input');
    input.value = '';
    renderCmdList('');
    input.focus();
  }

  function closeCmd() {
    const bd = $('fc-cmd-backdrop');
    if (bd) bd.hidden = true;
  }

  function runCmd(idx) {
    const item = cmdItems[idx];
    closeCmd();
    if (item) item.run();
  }

  /* ---------- Hash Route Restoration ---------- */
  async function restoreRoute() {
    if (lastHash === location.hash) return;
    lastHash = location.hash;
    const route = JourneyModel.route(location.hash);
    if (route.page === 'trip') return;
    routing = true;
    try {
      if (route.page === 'tracking') await tracking(route.kind);
      else if (route.page === 'explore') await explore(route.view || 'prices');
      else await go(route.page, { skipRoute: true });
    } finally {
      routing = false;
    }
  }

  function toggleAddDrawer(kind) {
    const drawer = $('fc-add-' + kind);
    if (!drawer) return;
    drawer.hidden = !drawer.hidden;
    if (!drawer.hidden) {
      drawer.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
      $(kind === 'fx' ? 'fx-add-base' : 'm-origin')?.focus();
    }
  }

  /* ---------- Install Hooks & Event Wiring ---------- */
  function install() {
    const stayTitle = document.querySelector('#tab-stays .page-title');
    const stayCopy = document.querySelector('#tab-stays .page-copy');
    if (stayTitle) originalStayHeading = { title: stayTitle.textContent, copy: stayCopy?.textContent || '' };

    nativeCloseTrip = window.closeTrip;

    const baseLoadAssistant = window.loadAssistant;
    if (typeof baseLoadAssistant === 'function') {
      window.loadAssistant = async function (...args) {
        const res = await baseLoadAssistant(...args);
        await Promise.all([loadAssistantMemory(), loadMcpServers()]).catch(() => {});
        return res;
      };
    }

    // Wrap activateTab cleanly once
    const baseTab = window.activateTab;
    window.activateTab = function (name, opts) {
      if (!opts?.silent && tripOpen() && name !== 'trips') nativeCloseTrip({ push: false });
      if (name === 'stays' && !pendingTracking) stayMode = 'search';
      if (name === 'fx') trackKind = 'fx';
      if (name === 'deals') trackKind = 'deals';
      const result = baseTab(name, opts);
      sync();
      if (name === 'today') loadHome();
      if (name === 'radar') loadRadar();
      return result;
    };

    const baseNav = window.activateNav;
    window.activateNav = async function (key) {
      if (tripOpen()) nativeCloseTrip({ push: false });
      trendsPurpose = key === 'tracking' ? 'tracking' : 'explore';
      if (key === 'tracking') trackKind = 'flight';
      const result = await baseNav(key);
      if (result === false) return false;
      if (key === 'tracking' && typeof switchView === 'function') switchView('table');
      sync();
      return result;
    };

    const baseScope = window.switchTrendScope;
    if (typeof baseScope === 'function') {
      window.switchTrendScope = function (scope) {
        const result = baseScope(scope);
        trendsPurpose = typeof isBoardScope === 'function' && isBoardScope(scope) ? 'tracking' : 'explore';
        sync();
        return result;
      };
    }

    if (typeof nativeCloseTrip === 'function') {
      window.closeTrip = function (opts) {
        const result = nativeCloseTrip(opts);
        sync();
        if (opts?.push !== false) {
          activateTab('today', { silent: true });
          writeRoute('journeys', true);
          loadHome();
          sync();
        }
        return result;
      };
    }

    const baseCalendar = window.renderCalendar;
    if (typeof baseCalendar === 'function') {
      window.renderCalendar = function (deals, ...args) {
        const result = baseCalendar(deals, ...args);
        if (typeof isBoardScope === 'function' && !isBoardScope()) renderIdeas(deals);
        return result;
      };
    }

    const baseSwitchTripView = window.switchTripView;
    if (typeof baseSwitchTripView === 'function') {
      window.switchTripView = async function (...args) {
        const result = await baseSwitchTripView(...args);
        decorateTrip();
        return result;
      };
    }

    // Hydrate declarative icons
    document.querySelectorAll('[data-fc-icon]').forEach(el => {
      el.innerHTML = glyph(el.dataset.fcIcon, Number(el.dataset.fcSize) || 17);
    });

    // Wire native voice input on Home Omni-Entry bar
    if (typeof window.fcWireVoiceButton === 'function') {
      window.fcWireVoiceButton($('fc-omni-mic'), $('fc-omni-ask'), (spoken) => submitOmniAsk(spoken));
    }

    // Ensure labels link to adjacent controls
    document.querySelectorAll('label:not([for])').forEach(label => {
      const field = label.parentElement?.querySelector(':scope > input[id], :scope > select[id], :scope > textarea[id]');
      if (field) label.htmlFor = field.id;
    });

    // Global delegated click handler
    document.addEventListener('click', event => {
      const navBtn = event.target.closest('[data-fc-nav]');
      if (navBtn) {
        const target = navBtn.dataset.fcNav;
        if (target === 'agent') { toggleAgent(); return; }
        go(target);
        return;
      }

      const subBtn = event.target.closest('[data-fc-subtab]');
      if (subBtn) {
        const [wsKey, tabId] = subBtn.dataset.fcSubtab.split(':');
        const def = (WORKSPACE_SUBNAVS[wsKey] || []).find(t => t.id === tabId);
        if (def) def.action();
        return;
      }

      const addToggle = event.target.closest('[data-fc-toggle-add]');
      if (addToggle) {
        toggleAddDrawer(addToggle.dataset.fcToggleAdd);
        return;
      }

      const cmdItem = event.target.closest('[data-cmd-idx]');
      if (cmdItem) {
        runCmd(Number(cmdItem.dataset.cmdIdx));
        return;
      }

      const filter = event.target.closest('[data-jp-filter]');
      if (filter) { homeFilter = filter.dataset.jpFilter; homeMonth = null; renderHome(homeTrips); return; }

      const view = event.target.closest('[data-jp-home-view]');
      if (view) {
        homeView = view.dataset.jpHomeView;
        try { localStorage.setItem('fc-home-view', homeView); } catch (_) {}
        renderHome(homeTrips);
        return;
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
        return;
      }

      const pkgFilterBtn = event.target.closest('[data-pkg-filter]');
      if (pkgFilterBtn) {
        pkgFilter = pkgFilterBtn.dataset.pkgFilter || 'all';
        pkgSelectedIdx = 0;
        renderRadarDeals();
        return;
      }

      const omniModeBtn = event.target.closest('[data-omni-mode]');
      if (omniModeBtn) {
        setOmniMode(omniModeBtn.dataset.omniMode || 'ask');
        return;
      }

      const omniSampleBtn = event.target.closest('[data-omni-sample]');
      if (omniSampleBtn) {
        submitOmniAsk(omniSampleBtn.dataset.omniSample);
        return;
      }

      const pkgNightsBtn = event.target.closest('[data-pkg-nights]');
      if (pkgNightsBtn) {
        pkgNights = Number(pkgNightsBtn.dataset.pkgNights) || 3;
        document.querySelectorAll('[data-pkg-nights]').forEach(b => {
          b.setAttribute('aria-pressed', String(Number(b.dataset.pkgNights) === pkgNights));
        });
        renderRadarDeals();
        return;
      }

      const pkgSelectCard = event.target.closest('[data-pkg-select]');
      if (pkgSelectCard) {
        pkgSelectedIdx = Number(pkgSelectCard.dataset.pkgSelect) || 0;
        renderRadarDeals();
        $('fc-pkg-drawer')?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
        return;
      }

      const pkgLaunchBtn = event.target.closest('[data-pkg-launch]');
      if (pkgLaunchBtn) {
        const pkg = radarDealsCache[pkgSelectedIdx];
        if (pkg) bookDealIntoTrip(pkg);
        return;
      }

      const trackBookBtn = event.target.closest('[data-radar-track-book]');
      if (trackBookBtn) {
        const f = radarFlights.find(x => x.id === trackBookBtn.dataset.radarTrackBook);
        if (f) {
          bookDealIntoTrip({
            origin: f.origin,
            destination: f.destination,
            destination_label: f.destination_label || f.destination,
            date: f.date,
            return_date: f.return_date,
            price_twd: f.current_price?.best_price,
            _trackedFlightId: f.id,
          });
        }
        return;
      }

      const wbActionBtn = event.target.closest('[data-wb-action]');
      if (wbActionBtn) {
        const act = wbActionBtn.dataset.wbAction;
        if (act === 'del-mem') {
          deleteAssistantMemory(wbActionBtn.dataset.memScope, wbActionBtn.dataset.memKey, wbActionBtn.dataset.memTripId || '');
        } else if (act === 'test-mcp') {
          testMcpServer(wbActionBtn.dataset.mcpName);
        } else if (act === 'del-mcp') {
          deleteMcpServer(wbActionBtn.dataset.mcpName);
        }
        return;
      }

      const delTripBtn = event.target.closest('[data-wb-del-trip]');
      if (delTripBtn) {
        if (typeof deleteTripFromList === 'function') deleteTripFromList(event, delTripBtn.dataset.wbDelTrip);
        return;
      }

      if (event.target.closest('[data-wb-watchlist-open]')) {
        toggleWatchlistDrawer(true);
        return;
      }

      const jump = event.target.closest('[data-fc-jump]');
      if (jump) {
        const [tripId, viewKey] = jump.dataset.fcJump.split(':');
        if (tripId) openJourney(tripId, false, viewKey || 'overview');
        return;
      }

      const action = event.target.closest('[data-jp-create], [data-jp-trip], [data-jp-trip-agent], [data-jp-idea], [data-jp-retry], [data-jp-add-track], [data-jp-go], [data-jp-track]');
      if (!action) return;
      if (action.hasAttribute('data-jp-create')) openNewTripModal();
      else if (action.dataset.jpTrip) openJourney(action.dataset.jpTrip);
      else if (action.dataset.jpTripAgent) openJourney(action.dataset.jpTripAgent, true);
      else if (action.dataset.jpIdea) planIdea(Number(action.dataset.jpIdea));
      else if (action.hasAttribute('data-jp-retry')) loadHome();
      else if (action.hasAttribute('data-jp-add-track')) toggleAddDrawer(trackKind === 'fx' ? 'fx' : 'flight');
      else if (action.dataset.jpTrack) tracking(action.dataset.jpTrack);
      else if (action.dataset.jpGo) go(action.dataset.jpGo);
    });

    document.addEventListener('change', event => {
      if (event.target.matches('[data-jp-month]') && /^\d{4}-\d{2}$/.test(event.target.value)) {
        homeMonth = event.target.value;
        renderHome(homeTrips);
      }
    });

    // Keyboard shortcuts: ⌘K / Ctrl+K for Command Palette + Palette navigation + Package card activation
    document.addEventListener('keydown', event => {
      const pkgCard = event.target.closest?.('[data-pkg-select]');
      if (pkgCard && (event.key === 'Enter' || event.key === ' ')) {
        event.preventDefault();
        pkgCard.click();
        return;
      }
      if (event.key === 'Escape' && $('fc-watchlist-drawer') && !$('fc-watchlist-drawer').hidden) {
        event.preventDefault();
        toggleWatchlistDrawer(false);
        return;
      }
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        if ($('fc-cmd-backdrop')?.hidden) openCmd(); else closeCmd();
        return;
      }
      const cmdOpen = $('fc-cmd-backdrop') && !$('fc-cmd-backdrop').hidden;
      if (cmdOpen) {
        if (event.key === 'Escape') { event.preventDefault(); closeCmd(); return; }
        if (event.key === 'ArrowDown') { event.preventDefault(); cmdIndex = (cmdIndex + 1) % Math.max(1, cmdItems.length); renderCmdList($('fc-cmd-input').value); return; }
        if (event.key === 'ArrowUp') { event.preventDefault(); cmdIndex = (cmdIndex - 1 + Math.max(1, cmdItems.length)) % Math.max(1, cmdItems.length); renderCmdList($('fc-cmd-input').value); return; }
        if (event.key === 'Enter') { event.preventDefault(); runCmd(cmdIndex); return; }
      }
      // Mobile assistant focus trap
      const chatPanel = $('fcChatPanel');
      if (event.key === 'Tab' && chatPanel && !chatPanel.hidden && window.matchMedia('(max-width: 820px)').matches) {
        const focusable = [...chatPanel.querySelectorAll('button, a[href], textarea, input, select')].filter(el => !el.disabled && el.getClientRects().length);
        const first = focusable[0], last = focusable[focusable.length - 1];
        if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
        else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
      }
    });

    $('fc-cmd-input')?.addEventListener('input', e => {
      cmdIndex = 0;
      renderCmdList(e.target.value);
    });

    // Observers for dynamic trip view & chat dock
    if ($('trips-detail')) new MutationObserver(decorateTrip).observe($('trips-detail'), { childList: true });
    if ($('fcChatPanel')) new MutationObserver(syncDock).observe($('fcChatPanel'), { attributes: true, attributeFilter: ['hidden'] });
    window.addEventListener('resize', syncDock);
    window.addEventListener('popstate', restoreRoute);
    window.addEventListener('hashchange', restoreRoute);

    sync();
    syncDock();

    const rawHash = (location.hash || '').replace(/^#\/?/, '');
    if (!rawHash || rawHash === 'radar') {
      go('radar', { replace: true });
    } else {
      const initial = JourneyModel.route(location.hash);
      if (initial.page === 'today') {
        writeRoute('journeys', true);
        loadHome();
      } else if (initial.page !== 'trip') {
        restoreRoute();
      }
    }
  }

  /* ---------- Assistant Memory & MCP Server Bridge ---------- */
  async function loadAssistantMemory() {
    const host = $('ai-mem-list');
    if (!host) return;
    const tid = (typeof currentTrip !== 'undefined' && currentTrip?.trip?.id)
      ? currentTrip.trip.id
      : ($('ai-mem-trip-id')?.value || '').trim();
    const qs = tid ? `?trip_id=${encodeURIComponent(tid)}` : '';
    try {
      const res = await fetch(`${API}/api/memory${qs}`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      const userItems = data.user || [];
      const tripItems = data.trip || [];
      const retros = data.retrospectives || [];
      if (!userItems.length && !tripItems.length && !retros.length) {
        host.innerHTML = '<div class="fc-mem-hint">目前尚未儲存任何個人或旅程記憶。</div>';
        return;
      }
      const fmtVal = v => typeof v === 'string' ? v : JSON.stringify(v);
      let html = '';
      if (userItems.length) {
        html += '<div class="fc-mem-sec"><span>個人長期偏好</span>' + userItems.map(it =>
          `<div class="fc-mem-row"><code>${esc(it.key)}</code><span>${esc(fmtVal(it.value))}</span><button type="button" class="btn btn-ghost btn-sm" data-wb-action="del-mem" data-mem-scope="user" data-mem-key="${esc(it.key)}">刪除</button></div>`
        ).join('') + '</div>';
      }
      if (tripItems.length) {
        html += `<div class="fc-mem-sec"><span>旅程決策（${esc(tid)}）</span>` + tripItems.map(it =>
          `<div class="fc-mem-row"><code>${esc(it.key)}</code><span>${esc(fmtVal(it.value))}</span><button type="button" class="btn btn-ghost btn-sm" data-wb-action="del-mem" data-mem-scope="trip" data-mem-key="${esc(it.key)}" data-mem-trip-id="${esc(it.trip_id || tid)}">刪除</button></div>`
        ).join('') + '</div>';
      }
      if (retros.length) {
        html += '<div class="fc-mem-sec"><span>過往旅程覆盤</span>' + retros.map(r =>
          `<div class="fc-mem-row"><code>${esc(r.trip_id)}</code><span>${esc([r.pace_feedback, r.notes].filter(Boolean).join(' · ') || `評分 ${r.rating || '—'}`)}</span></div>`
        ).join('') + '</div>';
      }
      host.innerHTML = html;
    } catch (err) {
      host.innerHTML = `<div class="fc-mem-hint">載入記憶失敗：${esc(err.message)}</div>`;
    }
  }

  async function saveAssistantMemory() {
    const scope = $('ai-mem-scope')?.value || 'user';
    const tripId = ($('ai-mem-trip-id')?.value || '').trim()
      || ((typeof currentTrip !== 'undefined' && currentTrip?.trip?.id) ? currentTrip.trip.id : '');
    const key = ($('ai-mem-key')?.value || '').trim();
    const value = ($('ai-mem-val')?.value || '').trim();
    if (!key || !value) return;
    try {
      const res = await fetch(`${API}/api/memory`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ scope, key, value, trip_id: scope === 'trip' ? tripId : null }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      if ($('ai-mem-key')) $('ai-mem-key').value = '';
      if ($('ai-mem-val')) $('ai-mem-val').value = '';
      if (typeof notice === 'function') notice('ai-mem-notice', '記憶已儲存', 'ok');
      await loadAssistantMemory();
    } catch (err) {
      if (typeof notice === 'function') notice('ai-mem-notice', `儲存失敗：${err.message}`);
    }
  }

  async function deleteAssistantMemory(scope, key, tripId = '') {
    const qs = scope === 'trip' && tripId ? `?trip_id=${encodeURIComponent(tripId)}` : '';
    try {
      const res = await fetch(`${API}/api/memory/${encodeURIComponent(scope)}/${encodeURIComponent(key)}${qs}`, {
        method: 'DELETE',
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      await loadAssistantMemory();
    } catch (err) {
      if (typeof notice === 'function') notice('ai-mem-notice', `刪除失敗：${err.message}`);
    }
  }

  async function loadMcpServers() {
    const host = $('ai-mcp-list');
    if (!host) return;
    try {
      const res = await fetch(`${API}/api/mcp-servers`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      const servers = data.servers || [];
      if (!servers.length) {
        host.innerHTML = '<div class="fc-mem-hint">尚未設定外部 MCP 伺服器。可從下方新增 Tavily / Airbnb / Google Calendar 等 MCP。</div>';
        return;
      }
      host.innerHTML = servers.map(srv => {
        const envKeys = (srv.env_keys || []).map(k => `<code>${esc(k)}=***</code>`).join(' ');
        const argsStr = (srv.args || []).join(' ');
        return `<div class="fc-mem-row" style="justify-content:space-between;gap:8px;flex-wrap:wrap;padding:8px 0;border-bottom:1px solid var(--border)">
          <div>
            <strong>${esc(srv.name)}</strong>
            <span class="pill" style="margin-left:6px">${esc(srv.transport)}</span>
            <span class="pill ${srv.enabled ? 'ok' : ''}" style="margin-left:4px">${srv.enabled ? '啟用' : '停用'}</span>
            <div class="fc-mem-hint"><code>${esc(srv.target)} ${esc(argsStr)}</code> ${envKeys}</div>
          </div>
          <div style="display:flex;gap:6px">
            <button type="button" class="btn btn-ghost btn-sm" data-wb-action="test-mcp" data-mcp-name="${esc(srv.name)}">測試連線</button>
            <button type="button" class="btn btn-ghost btn-sm" data-wb-action="del-mcp" data-mcp-name="${esc(srv.name)}">刪除</button>
          </div>
        </div>`;
      }).join('');
    } catch (err) {
      host.innerHTML = `<div class="fc-mem-hint">載入 MCP 列表失敗：${esc(err.message)}</div>`;
    }
  }

  async function saveMcpServer() {
    const name = ($('ai-mcp-name')?.value || '').trim();
    const transport = $('ai-mcp-transport')?.value || 'stdio';
    const target = ($('ai-mcp-target')?.value || '').trim();
    const argsRaw = ($('ai-mcp-args')?.value || '').trim();
    const envRaw = ($('ai-mcp-env')?.value || '').trim();
    const enabled = Boolean($('ai-mcp-enabled')?.checked);
    if (!name || !target) return;
    const args = argsRaw ? argsRaw.split(/[\s,]+/).filter(Boolean) : [];
    let env = {};
    if (envRaw) {
      try { env = JSON.parse(envRaw); }
      catch (err) {
        if (typeof notice === 'function') notice('ai-mcp-notice', `環境變數 JSON 格式錯誤：${err.message}`);
        return;
      }
    }
    try {
      const res = await fetch(`${API}/api/mcp-servers/${encodeURIComponent(name)}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ transport, target, args, env, enabled }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      if (typeof notice === 'function') notice('ai-mcp-notice', `MCP 伺服器「${name}」已儲存`, 'ok');
      await loadMcpServers();
    } catch (err) {
      if (typeof notice === 'function') notice('ai-mcp-notice', `儲存失敗：${err.message}`);
    }
  }

  async function testMcpServer(name) {
    if (typeof notice === 'function') notice('ai-mcp-notice', `正在測試「${name}」連線…`, 'ok');
    try {
      const res = await fetch(`${API}/api/mcp-servers/${encodeURIComponent(name)}/test`, { method: 'POST' });
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || data.detail || '連線失敗');
      if (typeof notice === 'function') notice('ai-mcp-notice', `「${name}」連線成功，共偵測到 ${data.tool_count || 0} 個工具`, 'ok');
    } catch (err) {
      if (typeof notice === 'function') notice('ai-mcp-notice', `「${name}」測試失敗：${err.message}`);
    }
  }

  async function deleteMcpServer(name) {
    try {
      const res = await fetch(`${API}/api/mcp-servers/${encodeURIComponent(name)}`, { method: 'DELETE' });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      if (typeof notice === 'function') notice('ai-mcp-notice', `已移除 MCP「${name}」`, 'ok');
      await loadMcpServers();
    } catch (err) {
      if (typeof notice === 'function') notice('ai-mcp-notice', `刪除失敗：${err.message}`);
    }
  }

  const api = {
    go, tracking, explore, ask, toggleAgent, openJourney, planIdea,
    openCmd, closeCmd, quickTrackFlight, painlessAction,
    setOmniMode, submitOmniAsk, submitOmniFlight, submitOmniStay, submitOmniWatch,
    toggleWatchlistDrawer,
    loadAssistantMemory, saveAssistantMemory, deleteAssistantMemory,
    loadMcpServers, saveMcpServer, testMcpServer, deleteMcpServer,
    reloadHome: loadHome, reloadRadar: loadRadar,
  };
  window.Workbench = api;
  // Backwards-compatible alias for any callers referencing JourneyUI
  window.JourneyUI = api;

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', install);
  else install();
})();
