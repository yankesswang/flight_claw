/* 行程規劃：什麼時間去、去哪裡、要花多少、值不值得。
 *
 * 這一頁的五個分頁對應五個真實的問題，順序就是它們被問到的順序：
 *
 *   說一句話    我知道要什麼，但不想填七個欄位
 *   請假最佳化  日期我可以挑，那哪一天最划算
 *   目的地推薦  我不知道要去哪
 *   單一航線    航線與日期都定了，這班多少錢
 *   比較        我有兩三個選項，幫我算清楚
 *
 * 兩個貫穿全頁的規則，因為它們是這個功能可信與否的分界：
 *
 *   1. **觀測值與估算值永遠不同樣式。** 機票是有人報過的價，「一天吃三餐多少」
 *      不是。`.basis-observed` 是實線、`.basis-estimated` 是虛線且較暗，
 *      任何地方都不例外 —— 混在一起顯示的總價是騙人的。
 *   2. **沒有結果時要說「為什麼沒有」。** 篩掉的目的地帶著理由回來，因為
 *      使用者需要知道要放寬哪一個條件，而不是看著一片空白重猜。
 *
 * 這個檔案在 boot.js 之後載入，並且把自己接進既有的分頁機制（見底部的
 * installPlanNav）—— 這樣 boot.js 不用為了兩個新分頁被改動。
 */

const PLAN_VIEWS = ['ask', 'leave', 'discover', 'route', 'compare'];
let planView = 'ask';
let planTags = { tags: [], suits: [], styles: [] };
let lastParse = null;
let compareBasket = [];

/* ---------- 共用小工具 ---------- */

function planMoney(value) {
  if (value == null) return '—';
  return 'NT$' + Math.round(value).toLocaleString();
}

function planRange(low, high) {
  if (low == null || high == null) return '—';
  if (Math.round(low) === Math.round(high)) return planMoney(low);
  return `${planMoney(low)}–${planMoney(high)}`;
}

async function planGet(path) {
  const res = await fetch(`${API}${path}`);
  if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || res.statusText);
  return res.json();
}

async function planPost(path, body) {
  const res = await fetch(`${API}${path}`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || res.statusText);
  return res.json();
}

function planBusy(elId, text = '計算中…') {
  const el = document.getElementById(elId);
  if (el) el.innerHTML = `<div class="plan-empty"><span class="spinner"></span> ${escapeHtml(text)}</div>`;
}

function planEmpty(elId, text) {
  const el = document.getElementById(elId);
  if (el) el.innerHTML = `<div class="plan-empty">${escapeHtml(text)}</div>`;
}

/* 今天與 N 天後，給日期輸入框當預設值。 */
function planToday(offsetDays = 0) {
  const d = new Date();
  d.setDate(d.getDate() + offsetDays);
  return d.toISOString().slice(0, 10);
}

/* ---------- 分頁切換 ---------- */

function switchPlanView(view) {
  planView = PLAN_VIEWS.includes(view) ? view : 'ask';
  document.querySelectorAll('#plan-subnav button').forEach(btn => {
    btn.classList.toggle('active-view', btn.dataset.view === planView);
  });
  document.querySelectorAll('#tab-plan .plan-view').forEach(sec => {
    sec.style.display = sec.dataset.view === planView ? '' : 'none';
  });
  if (planView === 'compare') renderCompareBasket();
}

/* ---------- 說一句話 ---------- */

async function runParse() {
  const text = document.getElementById('nl-text').value.trim();
  const box = document.getElementById('nl-result');
  if (!text) { box.innerHTML = ''; return; }
  try {
    lastParse = await planPost('/api/plan/parse', { text });
  } catch (e) {
    inlineError('nl-notice', `解析失敗：${e.message}`);
    return;
  }
  inlineError('nl-notice', '');
  const p = lastParse;
  const chips = (p.understood || []).map(u =>
    `<span class="nl-chip">${escapeHtml(u.label)}：<b>${escapeHtml(String(u.value))}</b>`
    + ` <span style="opacity:.6">←「${escapeHtml(u.matched)}」</span></span>`).join('');
  const missing = (p.missing || []).length
    ? `<div class="nl-missing">還缺這些（可以直接在下面的表單補，或再講一次）：<ul>`
      + p.missing.map(m => `<li>${escapeHtml(m)}</li>`).join('') + '</ul></div>'
    : '';
  const unclear = (p.unclear || []).length
    ? `<div class="nl-missing">${p.unclear.map(escapeHtml).join('<br>')}</div>` : '';

  box.innerHTML = `
    <div class="nl-confirm">
      <div class="nl-line">${escapeHtml(p.confirm || '沒有解析到任何條件')}</div>
      <div class="nl-chips">${chips}</div>
      ${missing}${unclear}
      <div style="margin-top:12px;display:flex;gap:8px;flex-wrap:wrap">
        <button class="btn btn-primary btn-sm" onclick="applyParse()">就是這樣，開始找 →</button>
        <button class="btn btn-ghost btn-sm" onclick="document.getElementById('nl-text').focus()">再講一次</button>
        <span style="align-self:center;font-size:12px;color:var(--muted)">
          會用「${escapeHtml(p.mode_label || '')}」</span>
      </div>
    </div>`;
}

/* 解析結果 → 實際去跑那支功能。這一步刻意要使用者按一下，因為把一句可能被
   誤解的話直接變成一次搜尋，錯了他也不知道是哪裡錯。 */
function applyParse() {
  if (!lastParse) return;
  const s = lastParse.spec || {};
  const set = (id, value) => { const el = document.getElementById(id); if (el && value != null) el.value = value; };

  if (lastParse.mode === 'leave' || lastParse.mode === 'leave_anywhere') {
    set('lv-from', s.from_date); set('lv-to', s.to_date);
    set('lv-dest', s.destination || ''); set('lv-origin', s.origin);
    if (s.max_leave != null) set('lv-maxleave', s.max_leave);
    if (s.nights != null) { set('lv-nmin', s.nights); set('lv-nmax', s.nights); }
    else if (s.nights_max != null) { set('lv-nmin', Math.max(1, s.nights_max - 2)); set('lv-nmax', s.nights_max); }
    switchPlanView('leave');
    runLeave();
    return;
  }
  set('ds-from', s.from_date); set('ds-to', s.to_date); set('ds-origin', s.origin);
  if (s.nights != null) set('ds-nights', s.nights);
  else if (s.nights_max != null) set('ds-nights', s.nights_max);
  if (s.budget_twd) set('ds-budget', s.budget_twd);
  if (s.adults) set('ds-adults', s.adults);
  const nonstop = document.getElementById('ds-nonstop');
  if (nonstop) nonstop.checked = !!s.nonstop_only;
  const total = document.getElementById('ds-budget-total');
  if (total) total.checked = true;
  if (s.max_hours) set('ds-hours', s.max_hours);
  document.querySelectorAll('#ds-tags input').forEach(cb => {
    cb.checked = (s.want_tags || []).includes(cb.value);
  });
  document.querySelectorAll('#ds-suits input').forEach(cb => {
    cb.checked = (cb.value === 'family' && s.suits_family) || (cb.value === 'senior' && s.suits_senior);
  });
  switchPlanView('discover');
  runDiscover();
}

/* ---------- 情境模板 ---------- */

async function loadTemplates() {
  const host = document.getElementById('tpl-grid');
  if (!host) return;
  try {
    const data = await planGet('/api/plan/templates');
    host.innerHTML = data.templates.map((t, i) => `
      <button class="tpl-card" onclick="applyTemplate(${i})">
        <div class="t"><span class="i">${t.icon}</span>${escapeHtml(t.title)}</div>
        <div class="b">${escapeHtml(t.blurb)}</div>
        ${(t.needs || []).includes('destination')
          ? '<div class="n">按下去會帶好條件到「單一航線」，等你填目的地</div>' : ''}
        <div class="w">${escapeHtml(t.why)}</div>
      </button>`).join('');
    window._templates = data.templates;
  } catch (e) {
    inlineError('tpl-notice', `載入模板失敗：${e.message}`);
  }
}

function applyTemplate(index) {
  const t = (window._templates || [])[index];
  if (!t) return;
  const p = t.params || {};
  const set = (id, value) => { const el = document.getElementById(id); if (el && value != null) el.value = value; };

  if (t.mode === 'route') { applyRouteTemplate(t, p); return; }
  if (t.mode === 'leave' || t.mode === 'leave_anywhere') {
    set('lv-from', p.from_date); set('lv-to', p.to_date); set('lv-origin', p.origin);
    set('lv-nmin', p.nights_min); set('lv-nmax', p.nights_max); set('lv-maxleave', p.max_leave);
    const evening = document.getElementById('lv-evening');
    if (evening) evening.checked = !!p.depart_after_work;
    switchPlanView('leave');
    runLeave();
    return;
  }
  set('ds-from', p.from_date); set('ds-to', p.to_date); set('ds-origin', p.origin);
  set('ds-nights', p.nights); set('ds-budget', p.budget_twd || '');
  set('ds-hours', p.max_hours || '');
  set('ds-adults', p.adults || 2);
  const totalBox = document.getElementById('ds-budget-total');
  if (totalBox) totalBox.checked = !!p.budget_is_total;
  document.querySelectorAll('#ds-tags input').forEach(cb => {
    cb.checked = (p.want_tags || []).includes(cb.value);
  });
  document.querySelectorAll('#ds-suits input').forEach(cb => {
    cb.checked = (p.suits || []).includes(cb.value);
  });
  switchPlanView('discover');
  runDiscover();
}

/* 模板給的是一段區間，搜尋要的是一天。區間的第一天通常就是今天，而今天的
   機票查了必然是空的 —— 那會讓模板的第一印象變成「找不到航班」。所以往後推
   三週，除非模板本來就從更晚開始；不超過區間結尾。 */
function routeStartDate(p) {
  const soon = planToday(21);
  let start = (p.from_date && p.from_date > soon) ? p.from_date : soon;
  if (p.to_date && start > p.to_date) start = p.to_date;
  return start;
}

/* 單一航線的模板（商務艙撿便宜、回家探親）。
 *
 * 這裡原本把使用者丟到「搜尋」分頁再跳一個 toast —— 兩個問題：跳出了這一頁，
 * 而且什麼都沒填、什麼都沒送，落地看到的是一張空表單。現在條件填在本頁的
 * 「單一航線」分頁裡，模板知道的全部帶進去（出發地、艙等、日期），只留下模板
 * 不可能知道的那一格：目的地。有值就直接搜，沒有就把游標放進去並說清楚缺什麼。 */
function applyRouteTemplate(t, p) {
  const set = (id, value) => {
    const el = document.getElementById(id);
    if (!el || value == null || value === '') return;
    el.value = value;
  };

  const start = routeStartDate(p);
  set('rt-origin', p.origin || CONFIG.home_origin);
  set('rt-cabin', p.cabin || 'ECONOMY');
  set('rt-stops', p.nonstop_only ? 'NON_STOP' : 'ANY');
  set('rt-date', start);
  switchPlanView('route');

  const destEl = document.getElementById('rt-dest');
  const dest = (destEl && destEl.value.trim()) || '';
  const span = `${p.from_date} – ${p.to_date}`;

  if (!dest) {
    if (destEl) { destEl.focus(); destEl.select(); }
    notice('rt-notice',
      `<b>${escapeHtml(t.title)}</b>：已帶入${p.cabin === 'BUSINESS' ? '商務艙、' : ''}`
      + `出發地 ${escapeHtml(p.origin || CONFIG.home_origin)}，出發日先放 ${escapeHtml(start)}`
      + `（這個模板看的區間是 ${escapeHtml(span)}，日期可以自己改）。填目的地就能搜。`
      + (t.note ? `<br><span style="opacity:.75">${escapeHtml(t.note)}</span>` : ''), 'ok');
    return;
  }
  runRoute();
}

/* ---------- 單一航線 ---------- */

/* 借用搜尋分頁那支 /api/search 與它的結果卡片 —— 同一個問題不該有兩套答案的
   長相，而且「加入追蹤」「搭配住宿」那些動作在這裡一樣要能用。 */
async function runRoute() {
  const origin = document.getElementById('rt-origin').value.trim().toUpperCase()
                 || CONFIG.home_origin;
  const dest   = document.getElementById('rt-dest').value.trim().toUpperCase();
  const date   = document.getElementById('rt-date').value;
  const ret    = document.getElementById('rt-return').value;
  const cabin  = document.getElementById('rt-cabin').value;
  const stops  = document.getElementById('rt-stops').value;

  if (!dest || !date) {
    notice('rt-notice', '請填目的地與出發日期。');
    document.getElementById(dest ? 'rt-date' : 'rt-dest').focus();
    return;
  }

  notice('rt-notice', '');
  planBusy('rt-result', '查詢票價中…');
  setLoading('btn-rt-search', true);
  const params = { origin, dest, date, ret, cabin, stops };
  try {
    const data = await planPost('/api/search', {
      origin, destination: dest, date, return_date: ret || null, cabin, stops, results: 6,
    });
    renderSearchResults(data, params, { host: 'rt-result', sortId: 'rt-sort' });
  } catch (e) {
    notice('rt-notice', escapeHtml(e.message));
    planEmpty('rt-result', '');
  } finally {
    setLoading('btn-rt-search', false);
  }
}

/* ---------- 請假最佳化 ---------- */

function leaveValueLabel() {
  const el = document.getElementById('lv-value');
  const out = document.getElementById('lv-value-out');
  if (el && out) out.textContent = planMoney(el.value);
}

async function runLeave() {
  const params = new URLSearchParams({
    from_date: document.getElementById('lv-from').value,
    to_date: document.getElementById('lv-to').value,
    origin: document.getElementById('lv-origin').value || CONFIG.home_origin,
    nights_min: document.getElementById('lv-nmin').value,
    nights_max: document.getElementById('lv-nmax').value,
    max_leave: document.getElementById('lv-maxleave').value,
    leave_day_value: document.getElementById('lv-value').value,
    depart_after_work: document.getElementById('lv-evening').checked,
  });
  const dest = document.getElementById('lv-dest').value.trim().toUpperCase();
  if (dest) params.set('destination', dest);

  planBusy('lv-result');
  inlineError('lv-notice', '');
  let data;
  try {
    data = await planGet(`/api/plan/leave?${params}`);
  } catch (e) {
    inlineError('lv-notice', `算不出來：${e.message}`);
    planEmpty('lv-result', '');
    return;
  }
  renderLeave(data);
}

function renderLeave(data) {
  const host = document.getElementById('lv-result');
  if (!data.groups || !data.groups.length) {
    host.innerHTML = `<div class="plan-empty">這個區間裡沒有符合條件的組合。放寬「最多請幾天假」或把天數縮短再試。</div>`;
    return;
  }
  const parts = [];

  if (!data.calendar.complete) {
    parts.push(`<div class="notice warn" style="margin-bottom:14px">${escapeHtml(data.calendar.note)}</div>`);
  }
  if (data.destination && !data.has_prices) {
    parts.push(`<div class="notice warn" style="margin-bottom:14px">`
      + `${escapeHtml(data.destination)} 這段期間還沒有觀測價，下面只算得出請假天數與旅行長度，沒有票價比較。</div>`);
  }

  const best = data.best;
  if (best) {
    parts.push(`
      <div class="cmp-verdict">
        <b>最推薦：${escapeHtml(best.depart)} → ${escapeHtml(best.return_date)}</b><br>
        ${escapeHtml(best.why)}
        ${best.basis === 'ratio_only'
          ? '<br><span style="color:var(--muted);font-size:12px">（沒有票價資料，這是純粹依請假兌換率挑的）</span>' : ''}
      </div>`);
  }

  for (const g of data.groups) {
    const rows = g.plans.map(p => {
      const isBest = best && p.depart === best.depart && p.return_date === best.return_date;
      const hol = (p.holidays || []).map(h => `<span class="leave-hol">${escapeHtml(h)}</span>`).join('');
      const delta = p.vs_best_line
        ? `<span class="delta ${(p.vs_best_twd || 0) > 0 ? 'up' : 'down'}">${escapeHtml(p.vs_best_line)}</span>`
        : '';
      const flags = [
        p.requires_evening_flight ? '<span class="leave-note">需搭下班後的班機</span>' : '',
        p.back_to_work_next_day ? '<span class="leave-warn">隔天要上班</span>' : '',
        p.pinned_reason ? `<span class="leave-note">${escapeHtml(p.pinned_reason)}</span>` : '',
      ].filter(Boolean).join(' · ');
      return `
        <div class="leave-row ${isBest ? 'best' : ''}">
          <div class="dates">${escapeHtml(p.depart)}<span class="arrow">→</span>${escapeHtml(p.return_date.slice(5))}</div>
          <div class="days">${p.days} 天</div>
          <div class="price ${p.price_twd ? '' : 'none'}">${p.price_twd ? planMoney(p.price_twd) : '無觀測價'}</div>
          <div class="meta">${hol}${delta}${flags ? ` · ${flags}` : ''}
            ${p.cost_per_day ? `<br>折算後每天 ${planMoney(p.cost_per_day)}` : ''}</div>
          <div>
            <button class="btn btn-ghost btn-sm" onclick="addToCompare('${escapeHtml(data.destination || '')}','${p.depart}','${p.return_date}')"
              ${data.destination ? '' : 'disabled title="沒有指定目的地就沒得比較"'}>加入比較</button>
          </div>
        </div>`;
    }).join('');

    parts.push(`
      <div class="leave-group">
        <div class="leave-group-head">
          <span class="g-title">${escapeHtml(g.title)}</span>
          <span class="g-line">${escapeHtml(g.headline)}</span>
        </div>
        ${rows}
      </div>`);
  }

  parts.push(`<div style="font-size:11px;color:var(--muted);margin-top:10px">`
    + `共評估 ${data.candidates} 個日期組合。票價來自實際觀測，可能已經變動；`
    + `「折算後每天」是把一天假當成 ${planMoney(data.leave_day_value)} 算出來的。</div>`);
  host.innerHTML = parts.join('');
}

/* ---------- 目的地推薦 ---------- */

async function loadPlanTags() {
  try {
    planTags = await planGet('/api/plan/tags');
  } catch { return; }
  const optChip = (item) =>
    `<label class="opt-chip">
       <input type="checkbox" value="${item.key}">
       <svg class="tick" viewBox="0 0 16 16" fill="none" aria-hidden="true">
         <path d="M2.5 8.5 6 12 13.5 4.5" stroke="currentColor" stroke-width="2.4"
               stroke-linecap="round" stroke-linejoin="round"/>
       </svg>${escapeHtml(item.label)}</label>`;
  const tagHost = document.getElementById('ds-tags');
  if (tagHost) tagHost.innerHTML = planTags.tags.map(optChip).join('');
  const suitHost = document.getElementById('ds-suits');
  if (suitHost) suitHost.innerHTML = planTags.suits.map(optChip).join('');
  const styleHost = document.getElementById('ds-style');
  if (styleHost && !styleHost.options.length) {
    styleHost.innerHTML = planTags.styles.map(s =>
      `<option value="${s.key}" ${s.key === 'standard' ? 'selected' : ''}>${escapeHtml(s.label)}</option>`).join('');
  }
}

function checkedValues(hostId) {
  return Array.from(document.querySelectorAll(`#${hostId} input:checked`)).map(el => el.value);
}

async function runDiscover() {
  const params = new URLSearchParams({
    from_date: document.getElementById('ds-from').value,
    to_date: document.getElementById('ds-to').value,
    origin: document.getElementById('ds-origin').value || CONFIG.home_origin,
    nights: document.getElementById('ds-nights').value,
    adults: document.getElementById('ds-adults').value,
    style: document.getElementById('ds-style').value || 'standard',
    nonstop_only: document.getElementById('ds-nonstop').checked,
    budget_is_total: document.getElementById('ds-budget-total').checked,
  });
  const budget = document.getElementById('ds-budget').value;
  if (budget) params.set('budget_twd', budget);
  const hours = document.getElementById('ds-hours').value;
  if (hours) params.set('max_hours', hours);
  const tags = checkedValues('ds-tags');
  if (tags.length) params.set('tags', tags.join(','));
  const suits = checkedValues('ds-suits');
  if (suits.length) params.set('suits', suits.join(','));

  planBusy('ds-result', '在算每個目的地的整趟成本…');
  inlineError('ds-notice', '');
  let data;
  try {
    data = await planGet(`/api/plan/destinations?${params}`);
  } catch (e) {
    inlineError('ds-notice', `查不出來：${e.message}`);
    planEmpty('ds-result', '');
    return;
  }
  renderDiscover(data);
}

function renderDiscover(data) {
  const host = document.getElementById('ds-result');
  const parts = [];

  if (data.error) {
    parts.push(`<div class="notice warn">${escapeHtml(data.error)}</div>`);
  } else if (data.headline) {
    parts.push(`<div class="cmp-verdict">${escapeHtml(data.headline)}
      <div style="font-size:12px;color:var(--muted);margin-top:6px">
        評估了 ${data.considered} 個有觀測價的目的地，${data.passed} 個通過你的條件，
        下面每一個都是在某一個面向上真的最好的那一個。</div></div>`);
  }

  if ((data.options || []).length) {
    parts.push('<div class="dest-grid">' + data.options.map(o => {
      const facts = [];
      if (o.flight_time) facts.push(`<span class="fact">飛 ${o.flight_time.hours} 小時（估算）</span>`);
      facts.push(`<span class="fact">${o.nonstop === 'yes' ? '有直飛' : '直飛未確認'}</span>`);
      if (o.weather && o.weather.available) {
        facts.push(`<span class="fact">${o.weather.temp_min}–${o.weather.temp_max}°C</span>`);
        if (o.weather.rain_day_pct != null) {
          facts.push(`<span class="fact ${o.weather.rain_day_pct > 45 ? 'warn' : ''}">雨天約 ${o.weather.rain_day_pct}%</span>`);
        }
      }
      (o.weather?.risks || []).forEach(r => facts.push(`<span class="fact warn">${escapeHtml(r.label)}</span>`));
      (o.season || []).forEach(s => facts.push(`<span class="fact good">${escapeHtml(s.name)}</span>`));
      (o.warnings || []).forEach(w => facts.push(`<span class="fact warn">${escapeHtml(w.name)}</span>`));
      (o.tag_labels || []).slice(0, 3).forEach(t => facts.push(`<span class="fact">${escapeHtml(t)}</span>`));

      return `
        <div class="dest-card">
          <span class="angle">${escapeHtml(o.angle_label)}</span>
          <div class="city">${escapeHtml(o.city_name || o.destination)}<small>${escapeHtml(o.destination)} · ${escapeHtml(o.country || '')}</small></div>
          <div class="why">${escapeHtml(o.why)}</div>
          <div class="facts">${facts.join('')}</div>
          <div class="total">${planRange(o.trip_total_low, o.trip_total_high)}
            <small>整趟估算 · ${escapeHtml(o.depart)} → ${escapeHtml(o.return_date)} · 機票 ${planMoney(o.flight_twd)}</small></div>
          <div class="dest-actions">
            <button class="btn btn-ghost btn-sm" onclick="showCostBreakdown('${o.destination}','${o.depart}','${o.return_date}',${data.adults || 2})">成本明細</button>
            <button class="btn btn-ghost btn-sm" onclick="addToCompare('${o.destination}','${o.depart}','${o.return_date}')">加入比較</button>
            <button class="btn btn-track btn-sm" onclick="createTripFrom('${o.destination}','${o.depart}','${o.return_date}',${data.adults || 2})">建立旅程</button>
          </div>
        </div>`;
    }).join('') + '</div>');
  }

  if ((data.rejected || []).length) {
    parts.push(`
      <details style="margin-top:16px">
        <summary style="cursor:pointer;color:var(--muted);font-size:13px">
          為什麼其他地方沒有出現（${data.rejected.length} 個）</summary>
        <ul class="rejected-list" style="margin-top:8px">
          ${data.rejected.map(r =>
            `<li><b>${escapeHtml(r.city_name || r.destination)}</b>：${escapeHtml((r.reasons || []).join('、'))}</li>`).join('')}
        </ul>
      </details>`);
  }
  host.innerHTML = parts.join('');
}

/* ---------- 成本明細（抽屜） ---------- */

async function showCostBreakdown(dest, depart, back, adults) {
  try {
    const params = new URLSearchParams({ destination: dest, depart, adults });
    if (back) params.set('return_date', back);
    const data = await planGet(`/api/trip-cost?${params}`);
    openModal({
      title: `${data.city_name || dest} · 整趟成本`,
      bodyHtml: costBreakdownHtml(data),
      confirmLabel: '知道了',
      cancelLabel: '關閉',
      onConfirm: () => closeModal(true),
    });
  } catch (e) {
    toast(`算不出來：${e.message}`, 'error');
  }
}

function costBreakdownHtml(data) {
  const lines = data.lines.map(l => `
    <div class="cost-line basis-${l.basis}">
      <div class="l">${escapeHtml(l.label)}
        ${l.note ? `<span class="note">${escapeHtml(l.note)}</span>` : ''}
        ${l.source ? `<span class="note">來源：${escapeHtml(l.source)}</span>` : ''}</div>
      <div class="n">${planRange(l.low, l.high)}</div>
    </div>`).join('');
  return `
    <div class="cost-lines">${lines}</div>
    <div class="cost-total">
      <span class="k">整趟（${data.adults} 人 ${data.days} 天）</span>
      <span class="v">${planRange(data.total.low, data.total.high)}</span>
    </div>
    <div class="cost-total" style="border-top:0;padding-top:0">
      <span class="k">每人</span>
      <span class="v" style="font-size:15px">${planRange(data.per_person.low, data.per_person.high)}</span>
    </div>
    <div class="cost-legend">
      <span class="obs"><i></i>實際報價 ${planMoney(data.observed_twd)}</span>
      <span class="est"><i></i>估算 ${planMoney(data.estimated_twd)}（占 ${data.estimated_share}%）</span>
      <span class="fix"><i></i>規費</span>
    </div>
    <div style="font-size:11px;color:var(--muted);margin-top:8px">
      實線的那幾行是真的有人報過的價，虛線的是區域行情估算。查到真實房價之後，住宿那一行會自動換成實線。
    </div>`;
}

/* ---------- 比較 ---------- */

function addToCompare(dest, depart, back) {
  if (!dest) { toast('先指定一個目的地', 'error'); return; }
  const key = `${dest}|${depart}|${back || ''}`;
  if (compareBasket.some(o => `${o.destination}|${o.depart}|${o.return_date || ''}` === key)) {
    toast('這個組合已經在比較清單裡了', 'info');
    return;
  }
  if (compareBasket.length >= 6) { toast('一次最多比較 6 個', 'error'); return; }
  compareBasket.push({ destination: dest, depart, return_date: back || null });
  toast(`已加入比較（${compareBasket.length} 個）`, 'success',
        { action: { label: '去比較', onClick: () => { switchPlanView('compare'); } } });
  renderCompareBasket();
}

function removeFromCompare(index) {
  compareBasket.splice(index, 1);
  renderCompareBasket();
}

function renderCompareBasket() {
  const host = document.getElementById('cmp-basket');
  if (!host) return;
  if (!compareBasket.length) {
    host.innerHTML = `<div class="plan-empty">還沒有東西可以比。到「請假最佳化」或「目的地推薦」按「加入比較」，
      或直接在下面手動加一個組合。</div>`;
    return;
  }
  host.innerHTML = compareBasket.map((o, i) => `
    <div class="leave-row" style="grid-template-columns:1fr auto">
      <div class="dates">${escapeHtml(o.destination)} · ${escapeHtml(o.depart)}
        <span class="arrow">→</span>${escapeHtml(o.return_date || '單程')}</div>
      <button class="btn btn-ghost btn-sm" onclick="removeFromCompare(${i})">移除</button>
    </div>`).join('');
}

function addManualCompare() {
  const dest = document.getElementById('cmp-dest').value.trim().toUpperCase();
  const depart = document.getElementById('cmp-depart').value;
  const back = document.getElementById('cmp-return').value;
  if (!dest || !depart) { toast('目的地與出發日期是必填的', 'error'); return; }
  addToCompare(dest, depart, back || null);
}

async function runCompare() {
  if (compareBasket.length < 2) { toast('至少要兩個選項才能比較', 'error'); return; }
  planBusy('cmp-result');
  let data;
  try {
    data = await planPost('/api/plan/compare', {
      options: compareBasket,
      adults: Number(document.getElementById('cmp-adults').value) || 2,
      rooms: Number(document.getElementById('cmp-rooms').value) || 1,
      style: document.getElementById('cmp-style').value || 'standard',
    });
  } catch (e) {
    inlineError('cmp-notice', `比不出來：${e.message}`);
    planEmpty('cmp-result', '');
    return;
  }
  const parts = [];
  if (data.verdict) parts.push(`<div class="cmp-verdict">${escapeHtml(data.verdict)}</div>`);
  parts.push('<div class="cmp-cols">' + (data.options || []).map(o => `
    <div class="cmp-col ${o.destination === data.winner ? 'win' : ''}">
      <div class="h">${escapeHtml(o.city_name || o.destination)}
        ${o.destination === data.winner ? '<span class="badge">最划算</span>' : ''}</div>
      <div style="font-size:12px;color:var(--muted);margin-bottom:8px">
        ${escapeHtml(o.depart)} → ${escapeHtml(o.return_date || '')} · ${o.days} 天</div>
      ${costBreakdownHtml(o)}
    </div>`).join('') + '</div>');
  document.getElementById('cmp-result').innerHTML = parts.join('');
}

/* ---------- 建立旅程（跨到「我的旅程」分頁） ---------- */

async function createTripFrom(dest, depart, back, adults) {
  try {
    const trip = await planPost('/api/trips', {
      destination: dest, depart_date: depart, return_date: back, adults: adults || 2,
    });
    toast('已建立旅程，行前清單也產生好了', 'success',
          { action: { label: '去看看', onClick: () => openTrip(trip.id) } });
  } catch (e) {
    toast(`建立失敗：${e.message}`, 'error');
  }
}

/* ---------- 首次進入 ---------- */

let _planLoaded = false;

async function loadPlan() {
  if (!_planLoaded) {
    _planLoaded = true;
    // 預設值填一個「從現在起三個月」的合理區間，讓使用者按下去就有東西看。
    const defaults = {
      'lv-from': planToday(7), 'lv-to': planToday(97),
      'ds-from': planToday(14), 'ds-to': planToday(104),
      'lv-origin': CONFIG.home_origin, 'ds-origin': CONFIG.home_origin,
      'rt-origin': CONFIG.home_origin, 'rt-date': planToday(21),
    };
    Object.entries(defaults).forEach(([id, value]) => {
      const el = document.getElementById(id);
      if (el && !el.value) el.value = value;
    });
    // 預設值是直接寫 .value 進去的，沒有 change 事件，「到」的下界要自己補。
    syncDateRangePairs();
    leaveValueLabel();
    await Promise.all([loadTemplates(), loadPlanTags()]);
  }
  switchPlanView(planView);
}

/* ---------- 接進既有的分頁機制 ----------
 *
 * boot.js 的 activateTab 只認得它自己那份 TAB_SECTIONS。與其去改那個檔案
 * （另一個人正在動它），不如在這裡把兩個新分頁加進去，並包一層 activateTab。
 * 這個檔案在 boot.js 之後載入，所以那時候 activateTab 已經是全域函式。
 */
function installPlanNav() {
  if (typeof TAB_SECTIONS !== 'undefined' && !TAB_SECTIONS.includes('plan')) {
    TAB_SECTIONS.push('plan', 'trips');
  }
  if (typeof activateTab !== 'function' || activateTab._planWrapped) return;
  const original = activateTab;
  const wrapped = function (name, options) {
    original(name, options);
    if (options && options.silent) return;
    if (name === 'plan') loadPlan();
    if (name === 'trips' && typeof loadTrips === 'function') loadTrips();
  };
  wrapped._planWrapped = true;
  window.activateTab = wrapped;
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', installPlanNav);
} else {
  installPlanNav();
}
