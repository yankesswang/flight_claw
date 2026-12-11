/* Travel workspace: existing API and feature modules remain the owners of actions. */
(function () {
  'use strict';
  const home = document.getElementById('ws-upcoming');
  if (!home) return;
  const esc = value => escapeHtml(String(value == null ? '' : value));
  const glyph = name => typeof icon === 'function' ? icon(name, { size: 18 }) : '';
  const photos = {
    KIX: { file: 'osaka-night.webp', alt: '大阪道頓堀的河岸夜景', credit: 'Sakai Yayoi / CC0' },
    OSA: { file: 'osaka-night.webp', alt: '大阪道頓堀的河岸夜景', credit: 'Sakai Yayoi / CC0' },
    VIE: { file: 'vienna.webp', alt: '維也納的城市天際線', credit: 'Boris Maric / CC0' },
  };
  function tripPhoto(trip, index = 0, cls = '') {
    const photo = photos[trip.destination] || photos[trip.city_code];
    if (!photo) return '';
    const file = index % 2 && ['KIX', 'OSA'].includes(trip.destination) ? 'osaka-canal.webp' : photo.file;
    return `<img class="ws-destination-photo ${cls}" src="ui/images/destinations/${file}" alt="${esc(photo.alt)}" title="${esc(photo.credit)}" width="960" height="640" loading="lazy" decoding="async">`;
  }
  const labels = { today: '旅行首頁', trips: '我的旅程', search: '搜尋機票', stays: '搜尋住宿', trends: '探索與價格追蹤', plan: '新增旅程', fx: '匯率與換匯', calendar: '假期行事曆', status: '系統狀態', usage: 'API 花費', assistant: '助理設定' };
  document.querySelectorAll('[data-ws-icon]').forEach(el => { el.innerHTML = glyph(el.dataset.wsIcon); });


  function syncNavigation() {
    const visible = document.querySelector('main > section.visible');
    const key = visible?.id.replace('tab-', '') || 'today';
    const scope = typeof _trendsMember !== 'undefined' ? _trendsMember : 'explore';
    const crumb = document.getElementById('ws-breadcrumb');
    crumb.textContent = key === 'trends' ? (scope === 'tracking' ? '價格追蹤' : '探索目的地') : labels[key] || '旅行首頁';
    if (key === 'trends') {
      document.getElementById('trends-title').textContent = scope === 'tracking' ? '機票價格追蹤' : '探索目的地';
      document.getElementById('trends-copy').textContent = scope === 'tracking'
        ? '查看你關心的航線、歷史價格與目標價，決定何時出發。'
        : '從日期、假期和預算出發，找下一趟值得去的地方。';
    }
    document.querySelectorAll('.ws-sidebar nav button').forEach(btn => {
      const selected = btn.dataset.tab === key || (key === 'trends' && btn.dataset.nav === scope);
      btn.classList.toggle('active', selected);
      if (selected) btn.setAttribute('aria-current', 'page');
      else btn.removeAttribute('aria-current');
    });
    // The sidebar now exposes these destinations directly; don't repeat a "我的" strip.
    if (['trips', 'fx'].includes(key) || (key === 'trends' && scope === 'tracking')) {
      visible?.querySelector('.group-subnav')?.setAttribute('hidden', '');
    }
  }

  function syncExploreOptions() {
    const range = document.getElementById('trend-custom-range');
    if (range) range.closest('.flow-date-details').hidden = range.style.display === 'none';
    const active = document.querySelector('#tab-trends button[id^="view-"].active-view');
    const parts = [active?.textContent.trim() || '日曆'];
    const cost = document.querySelector('#cost-mode button.active-view');
    if (cost) parts.push(cost.textContent.trim());
    const ids = ['tr-nights', 'tr-month', 'tr-date-start', 'tr-date-end', 'tr-min-price', 'tr-max-price'];
    const filters = ids.filter(id => document.getElementById(id)?.value).length;
    const dests = typeof _trendSelectedDests !== 'undefined' ? _trendSelectedDests.size : 0;
    const destinations = typeof _trendDestinations !== 'undefined' ? _trendDestinations.length : 0;
    if (filters || (dests > 0 && dests < destinations)) parts.push('已套用篩選');
    const summary = document.getElementById('flow-options-summary');
    if (summary) summary.textContent = parts.join(' · ');
  }

  async function get(path) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 15000);
    try {
      const res = await fetch(`${API}${path}`, { signal: controller.signal });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      return await res.json();
    } finally { clearTimeout(timer); }
  }

  function renderTrips(rows) {
    const active = rows.filter(t => t.phase !== 'done').sort((a, b) =>
      Number(b.phase === 'travelling') - Number(a.phase === 'travelling') || String(a.depart_date).localeCompare(String(b.depart_date)));
    if (!active.length) {
      home.innerHTML = '<div class="ws-empty"><h2>下一趟想去哪裡？</h2><p>先說目的地和時間，讓助理陪你開始。</p><button type="button" class="btn btn-primary" data-ws-start>開始規劃</button></div>'
        + (rows.length ? '<button type="button" class="ws-text-button" data-ws-all>查看以前的旅程 →</button>' : '');
      home.querySelector('[data-ws-start]').addEventListener('click', () => activateTab('plan'));
    } else {
      const t = active[0];
      const phase = { planning: '規劃中', booked: '已訂', travelling: '旅行中' }[t.phase] || '規劃中';
      const action = t.phase === 'travelling' ? '查看今天行程' : '繼續安排';
      const photo = tripPhoto(t, 0, 'ws-featured-photo').replace('loading="lazy"', 'loading="eager"');
      home.innerHTML = `<article class="ws-featured ${photo ? 'has-photo' : ''}" aria-labelledby="ws-featured-title">
        ${photo}<div class="ws-featured-copy"><div class="ws-featured-status"><span>${esc(phase)}</span><span>${esc(t.countdown)}</span></div>
        <h2 id="ws-featured-title">${esc(t.name)}</h2>
        <p class="ws-featured-dates">${esc(t.depart_date)}${t.return_date ? ` — ${esc(t.return_date)}` : ''}</p>
        <p class="ws-featured-people">${esc(t.adults)} 人${t.nights ? ` · ${esc(t.nights)} 晚` : ''}</p>
        <button type="button" class="btn btn-primary" data-trip-id="${esc(t.id)}" data-trip-view="${t.phase === 'travelling' ? 'itinerary' : 'overview'}" aria-label="${esc(action)}：${esc(t.name)}">${esc(action)} <span aria-hidden="true">→</span></button></div>
      </article><div class="ws-other-trips"><span>${active.length > 1 ? `還有 ${active.length - 1} 趟旅程規劃中` : '每一趟的行程、訂位與花費都在旅程裡。'}</span><button type="button" class="ws-text-button" data-ws-all>全部旅程 →</button></div>`;
      const btn = home.querySelector('[data-trip-id]');
      btn.addEventListener('click', () => openTrip(btn.dataset.tripId, btn.dataset.tripView));
    }
    home.querySelector('[data-ws-all]')?.addEventListener('click', () => activateTab('trips'));
  }

  function renderReminders(rows) {
    const host = document.getElementById('ws-attention-list');
    host.closest('.ws-attention').hidden = !rows.length;
    if (!rows.length) { host.innerHTML = ''; return; }
    host.innerHTML = rows.slice(0, 3).map(row => `<div class="ws-reminder">${glyph('bell')}<div><strong>${esc(row.title)}</strong><p>${esc(row.why_now || row.detail || '')}</p></div></div>`).join('');
    const btn = document.createElement('button');
    btn.type = 'button'; btn.className = 'ws-text-button'; btn.textContent = '到旅程查看提醒 →';
    btn.addEventListener('click', () => activateTab('trips')); host.appendChild(btn);
  }

  function renderPriceSummary(data) {
    const flights = (data.all || []).length;
    const stays = (data.stays?.cards || []).length;
    const urgent = (data.stays?.cards || []).some(c => c.signal === 'FINAL_CALL');
    document.getElementById('ws-price-summary').textContent = flights || stays
      ? [flights ? `${flights} 筆機票動態` : '', stays ? `${stays} 筆住宿動態` : ''].filter(Boolean).join(' · ')
      : '目前沒有新的價格機會';
    // Expiring cancellation deadlines stay visible even though routine prices are folded.
    if (urgent) document.querySelector('.ws-price-details').open = true;
  }

  async function loadHome() {
    await Promise.allSettled([
      get('/api/trips?include_past=true').then(data => renderTrips(data.trips || [])).catch(() => {
        home.innerHTML = '<div class="ws-empty">旅程暫時無法載入。<br><button type="button" class="btn btn-ghost" data-ws-retry>重新載入</button></div>';
        home.querySelector('[data-ws-retry]').addEventListener('click', loadHome);
      }),
      get('/api/signals').then(data => renderReminders(data.signals || [])).catch(() => {
        document.querySelector('.ws-attention').hidden = false;
        document.getElementById('ws-attention-list').innerHTML = '<p class="ws-small">提醒暫時無法載入，請重新整理。</p>';
      }),
      get('/api/today?limit=3').then(renderPriceSummary).catch(() => {
        document.getElementById('ws-price-summary').textContent = '價格動態暫時無法載入';
      }),
    ]);
  }

  function decorateTripList() {
    const list = typeof tripListCache !== 'undefined' ? tripListCache : [];
    document.querySelectorAll('#trips-list .trip-card').forEach((card, index) => {
      if (card.querySelector('.ws-destination-photo')) return;
      const trip = list.find(t => card.getAttribute('aria-label') === `打開旅程：${t.name}`);
      if (trip) card.insertAdjacentHTML('afterbegin', tripPhoto(trip, index, 'ws-list-photo'));
    });
  }
  function decorateTripDetail() {
    const hero = document.querySelector('#trips-detail .ts-hero-row');
    if (!hero || hero.querySelector('.ws-destination-photo')) return;
    if (typeof currentTrip !== 'undefined' && currentTrip?.trip) {
      hero.insertAdjacentHTML('beforeend', tripPhoto(currentTrip.trip, 0, 'ws-detail-photo'));
    }
  }
  function install() {
    // The existing navigation wrappers finish installing first.
    const originalTab = window.activateTab;
    window.activateTab = function (name, opts) {
      if (typeof currentTrip !== 'undefined' && currentTrip && (name !== 'trips' || !opts?.silent)) closeTrip();
      const before = document.querySelector('main > section.visible')?.id;
      const result = originalTab(name, opts); syncNavigation();
      if (!opts?.silent && before !== document.querySelector('main > section.visible')?.id) {
        window.scrollTo({ top: 0, behavior: 'instant' });
        document.getElementById('workspace-main').focus({ preventScroll: true });
      }
      if (name === 'today') loadHome();
      return result;
    };
    const originalScope = window.switchTrendScope;
    window.switchTrendScope = function (scope) { const result = originalScope(scope); syncNavigation(); syncExploreOptions(); return result; };
    const originalNav = window.activateNav;
    window.activateNav = async function (key) {
      const result = await originalNav(key);
      window.scrollTo({ top: 0, behavior: 'instant' });
      document.getElementById('workspace-main').focus({ preventScroll: true });
      return result;
    };
    const originalMark = window.markNav;
    window.markNav = function (key) { const result = originalMark(key); syncNavigation(); return result; };
    syncNavigation(); loadHome(); syncExploreOptions();
    const options = document.querySelector('.flow-explore-options');
    options.addEventListener('input', syncExploreOptions);
    options.addEventListener('change', syncExploreOptions);
    const updateOptions = new MutationObserver(syncExploreOptions);
    document.querySelectorAll('#cost-mode, #view-cal, #view-map, #view-chart, #view-table, #tr-dest-summary').forEach(el => {
      updateOptions.observe(el, { childList: true, attributes: true, subtree: true, attributeFilter: ['class'] });
    });
    document.querySelectorAll('label:not([for])').forEach(label => {
      const field = label.parentElement.querySelector('input[id], select[id], textarea[id]');
      if (field) label.htmlFor = field.id;
    });
    const mobileTools = document.getElementById('ws-mobile-tools');
    mobileTools.querySelectorAll('[data-ws-tab]').forEach(btn => btn.addEventListener('click', () => {
      mobileTools.hidePopover(); activateTab(btn.dataset.wsTab);
    }));
    mobileTools.querySelector('[data-ws-new]').addEventListener('click', () => {
      mobileTools.hidePopover(); activateTab('plan');
    });
    document.getElementById('ws-mobile-theme').addEventListener('click', () => FlightClawTheme.cycle());
    new MutationObserver(decorateTripList).observe(document.getElementById('trips-list'), { childList: true });
    new MutationObserver(decorateTripDetail).observe(document.getElementById('trips-detail'), { childList: true, subtree: true });
    decorateTripList(); decorateTripDetail();
    // One persistent assistant entry, with focus restored when its panel closes.
    const chat = document.getElementById('fcChatPanel');
    const toggle = document.querySelector('.ws-agent-toggle');
    new MutationObserver(() => {
      toggle.setAttribute('aria-expanded', String(!chat.hidden));
      if (chat.hidden && chat.contains(document.activeElement)) toggle.focus();
    }).observe(chat, { attributes: true, attributeFilter: ['hidden'] });
    // Keep navigation context apparent while secondary tools stay folded by default.
    document.querySelectorAll('.ws-tools nav button').forEach(btn => btn.addEventListener('click', () => {
      document.querySelector('.ws-tools').open = false;
      document.getElementById('workspace-main').focus({ preventScroll: true });
    }));

  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', install);
  else install();
})();
