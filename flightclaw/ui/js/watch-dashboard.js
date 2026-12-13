/* Country scopes, price positions and notification rules share one dataset. */
(function () {
  'use strict';
  const $ = id => document.getElementById(id);
  const esc = value => escapeHtml(String(value ?? ''));
  const money = value => value == null ? '—' : `NT$${Math.round(value).toLocaleString()}`;
  const suggested = ['日本', '韓國', '越南', '泰國'];
  let data = null, options = null, selected = null, editing = null, request = 0;
  let country = '', tripType = 'any', selectedFlight = null, loadedAt = 0, chartView = 'position', formReturnFocus = null;

  async function api(path, method = 'GET', body) {
    const response = await fetch(`${API}/api/watches${path}`, {
      method, headers: { 'Content-Type': 'application/json' },
      ...(body ? { body: JSON.stringify(body) } : {}),
    });
    if (response.status === 204) return null;
    const value = await response.json();
    if (!response.ok) throw new Error(Array.isArray(value.detail) ? value.detail.map(x => x.msg).join('；') : value.detail || '無法完成請求');
    return value;
  }
  async function load() {
    const token = ++request;
    $('wd-status').textContent = '正在整理票價資料…';
    $('wd-load-error').hidden = true;
    $('wd-content').setAttribute('aria-busy', 'true');
    try {
      const query = new URLSearchParams({ trip_type: tripType });
      if (country) query.set('country', country);
      const next = await api(`/dashboard?${query}`);
      if (token !== request) return;
      data = next; loadedAt = Date.now();
      if (!data.watches.some(g => g.watch.id === selected)) selected = data.watches[0]?.watch.id;
      render();
      $('wd-status').textContent = `看板更新於 ${new Date(data.generated_at).toLocaleTimeString('zh-TW', {hour:'2-digit',minute:'2-digit'})}`;
    } catch (error) {
      if (token === request) {
        $('wd-load-error').textContent = `目前無法取得最新資料：${error.message}。請展開「追蹤範圍與設定」重新整理。`;
        $('wd-load-error').hidden = false;
      }
    } finally {
      if (token === request) $('wd-content').setAttribute('aria-busy', 'false');
    }
  }
  function currentGroup() { return data?.watches.find(g => g.watch.id === selected); }
  function chartCards(group) {
    const cards = [...group.cards];
    for (const g of group.country_summary) {
      if (g.best && (!country || g.country === country) && !cards.some(c => c.flight_id === g.best.flight_id)) cards.unshift(g.best);
    }
    return cards;
  }
  function featured(group) {
    return chartCards(group).sort((a,b) => {
      const rank = c => (c.stale ? 0 : c.sample_days >= group.watch.min_samples ? 2 : 1);
      return Number(b.special_low && b.within_budget)-Number(a.special_low && a.within_budget) || rank(b)-rank(a) || (b.discount_pct || 0)-(a.discount_pct || 0);
    })[0] || null;
  }
  function shortDates(c) {
    const depart = c.date.replace(/-/g, '/');
    const ret = c.return_date ? c.return_date.slice(5).replace('-', '/') : '';
    return `${depart}${ret ? `–${ret}` : ''} · ${c.return_date ? '來回' : '單程'}`;
  }
  function brief(group) {
    const c = featured(group), w = group.watch, verdict = WatchCharts.decision(c,w);
    const action = !c ? 'alert' : verdict.tone === 'good' || c.stale ? 'quote' : !w.notifications || w.paused ? 'alert' : 'trend';
    const actionLabel = !c ? '追蹤設定' : action === 'quote' ? '查票價 ↗' : action === 'alert' ? '設定提醒' : '看走勢';
    const status = verdict.tone === 'good' ? '值得看' : verdict.tone === 'observe' ? '先觀察' : verdict.tone === 'high' ? '偏高' : c?.stale ? '需更新' : '資料不足';
    const line = !c ? '等待近期報價' : c.stale ? '上次觀測票價' : verdict.tone === 'good' ? WatchCharts.change(c).replace('歷史中位價','平常') : verdict.gap > 0 ? `再降 ${money(verdict.gap)} 達提醒門檻` : `${c.sample_days}/${w.min_samples} 天歷史樣本`;
    return `<section class="wd-brief wd-brief-compact wd-brief-${verdict.tone}" aria-labelledby="wd-brief-title"><div class="wd-brief-main"><div class="wd-brief-top"><h2 id="wd-brief-title">${esc(c?.destination_label || c?.destination || '等待報價')}</h2><span class="wd-verdict-label">${status}</span></div>${c ? `<strong class="wd-main-price">${money(c.price_twd)}</strong>` : ''}<p class="wd-brief-gap">${esc(line)}</p>${c ? `<p class="wd-brief-route">${esc(shortDates(c))}／人</p>${WatchCharts.tierBadges(c)}` : ''}</div>
      <div class="wd-brief-actions">${action==='quote' && c ? `<a class="btn btn-primary" href="${esc(c.booking_url)}" target="_blank" rel="noopener">${actionLabel}</a>` : `<button type="button" class="btn btn-primary" data-wd-brief-action="${action}" ${c ? `data-brief-flight="${esc(c.flight_id)}"` : ''}>${actionLabel}</button>`}</div>
      <details class="wd-brief-evidence"><summary>判斷依據</summary><p>${esc(verdict.detail)}</p>${verdict.threshold !== null ? `<p>提醒門檻 ${money(verdict.threshold)} 以下。依折扣、節省金額與預算計算，並非票價預測。</p>` : ''}<p>${w.notifications && !w.paused ? '提醒已開啟' : '提醒尚未開啟'}${c ? ` · ${c.sample_days} 天歷史樣本` : ''}</p>${c ? `<button type="button" class="wd-brief-secondary" data-wd-inspect="${esc(c.flight_id)}">看價格圖 ↓</button>` : ''}</details></section>`;
  }
  function label(c) {
    return `${c.destination_label || c.destination} · ${shortDates(c)}`;
  }
  function charts(group) {
    const cards = chartCards(group);
    if (!cards.length) return '';
    if (!cards.some(c => c.flight_id === selectedFlight)) selectedFlight = cards[0].flight_id;
    return `<section class="wd-chart-section" aria-labelledby="wd-chart-title">
      <div class="wd-chart-heading"><div><h3 id="wd-chart-title">價格位置</h3></div></div>
      <label class="wd-chart-picker" for="wd-chart-flight"><span>航程</span><select id="wd-chart-flight">${cards.map(c => `<option value="${esc(c.flight_id)}" ${c.flight_id === selectedFlight ? 'selected' : ''}>${esc(label(c))}</option>`).join('')}</select></label>
      <div id="wd-chart-detail"></div></section>`;
  }
  function setChartView(next, focus = false) {
    chartView = next;
    document.querySelectorAll('[data-wd-chart-view]').forEach(button => {
      const active = button.dataset.wdChartView === chartView;
      button.setAttribute('aria-selected', String(active)); button.tabIndex = active ? 0 : -1;
      if (active && focus) button.focus();
    });
    const position = $('wd-position-panel'), trend = $('wd-trend-panel');
    if (position) position.hidden = chartView !== 'position';
    if (trend) trend.hidden = chartView !== 'trend';
  }
  function drawCharts() {
    const group = currentGroup(), host = $('wd-chart-detail');
    if (!group || !host) return;
    const c = chartCards(group).find(c => c.flight_id === selectedFlight);
    if (!c) return;
    const zone = WatchCharts.zone(c, group.watch.min_samples);
    const verdict = WatchCharts.decision(c, group.watch);
    const width = host.clientWidth < 600 ? 360 : 800;
    host.innerHTML = `<div class="wd-price-story"><div><h4>${esc(c.destination_label)} <span>${esc(c.origin)} → ${esc(c.destination)}</span></h4><p>${esc(c.date)}${c.return_date ? ` → ${esc(c.return_date)} · 來回` : ' · 單程'}／人</p><span class="wd-zone wd-zone-${zone.tone}">${c.stale ? '歷史快取 · ' : ''}${zone.label}</span>${WatchCharts.tierBadges(c)}</div><div class="wd-price-value"><strong>${money(c.price_twd)}</strong><p>${esc(WatchCharts.change(c))}</p></div></div>
      ${c.stale ? '<p class="wd-stale-note">這筆報價已超過 26 小時，購買前請重新查價。</p>' : ''}
      <details class="wd-chart-explain"><summary>判斷依據</summary><p>${esc(verdict.detail)}</p></details>
      <div class="wd-chart-tabs" role="tablist" aria-label="價格圖表"><button type="button" id="wd-position-tab" role="tab" aria-controls="wd-position-panel" data-wd-chart-view="position">價位區間</button><button type="button" id="wd-trend-tab" role="tab" aria-controls="wd-trend-panel" data-wd-chart-view="trend">價格走勢</button></div>
      <div class="wd-chart-panels"><article class="wd-chart-panel" id="wd-position-panel" role="tabpanel" aria-labelledby="wd-position-tab">${WatchCharts.position(c, group.watch.min_samples, width, verdict.threshold)}</article><article class="wd-chart-panel" id="wd-trend-panel" role="tabpanel" aria-labelledby="wd-trend-tab">${WatchCharts.trend(c, width)}</article></div>
      <div class="wd-quote-meta"><span>${c.sample_days} 天樣本</span><details><summary>來源與時間</summary><p>${esc(c.source || '未知來源')} · ${c.stale ? '歷史快取' : '近期有效報價'}<br>${esc(new Date(c.observed_at).toLocaleString('zh-TW'))}</p></details></div>`;
    setChartView(chartView);
  }
  function table(group) {
    const cards = group.cards;
    if (!cards.length) return '<div class="wd-empty"><h3>這個範圍還沒有價格觀測</h3><p>可切換國家或單程／來回。既有全年掃描會補入涵蓋航點的票價；儲存條件本身不會立即查遍所有日期。</p></div>';
    return `<div class="wd-table-wrap" tabindex="0" role="region" aria-label="優惠票價比較表"><table class="wd-table">
      <caption>${esc(country || '全部追蹤國家')} · 目前票價與同航程近 30 天歷史比較${group.filtered_count > cards.length ? ` · 顯示前 ${cards.length} 筆，共 ${group.filtered_count} 筆` : ` · ${group.filtered_count} 筆`}</caption>
      <thead><tr><th scope="col">航程</th><th scope="col">目前票價</th><th scope="col">歷史中位價</th><th scope="col">優惠幅度</th><th scope="col">證據與狀態</th></tr></thead>
      <tbody>${cards.map(c => `<tr><td><span class="wd-country-label">${esc(c.country)}</span><a href="${esc(c.booking_url)}" target="_blank" rel="noopener">${esc(c.destination_label || c.destination)} (${esc(c.destination)})</a>${c.preferred ? '<small>偏好目的地</small>' : ''}<small>${esc(c.origin)} → ${esc(c.destination)} · ${esc(c.date)}${c.return_date ? ` → ${esc(c.return_date)}` : ' · 單程'}</small><small>${esc(c.cabin)} · ${esc(c.stops)} · ${esc(c.airline || '')}</small>${WatchCharts.tierBadges(c)}<button type="button" class="wd-view-chart" data-wd-flight="${esc(c.flight_id)}">查看價位圖</button></td>
        <td><strong>${money(c.price_twd)}</strong><small>${c.stale ? '歷史快取' : '近期觀測'}</small></td><td>${money(c.baseline_twd)}<small>${c.sample_days} 天歷史樣本</small></td>
        <td>${esc(WatchCharts.change(c))}<small>${c.saving_twd > 0 ? `省 ${money(c.saving_twd)}` : ''}</small>${c.percentile == null || c.sample_days < group.watch.min_samples ? '' : `<small>價位百分位 ${c.percentile}%</small>`}</td>
        <td><b class="${c.special_low ? 'wd-good' : ''}">${c.special_low ? '特別低價' : '持續觀察'}</b><small>${esc(c.reason)}</small><small>${esc(c.source || '未知來源')} · ${esc(new Date(c.observed_at).toLocaleString('zh-TW'))}</small></td></tr>`).join('')}</tbody></table></div>`;
  }
  function render() {
    const groups = data.watches;
    $('wd-tabs').innerHTML = groups.length > 1
      ? `<label class="wd-watch-picker">目前追蹤<select id="wd-watch-select">${groups.map(g=>`<option value="${esc(g.watch.id)}" ${g.watch.id===selected?'selected':''}>${esc(g.watch.name)}</option>`).join('')}</select></label>`
      : `<div class="wd-watch-name"><span>目前追蹤</span><strong>${esc(groups[0]?.watch.name || '尚未建立追蹤')}</strong></div>`;
    const group = currentGroup();
    $('wd-edit-button').hidden = !group;
    if (!group) {
      $('wd-brief-host').innerHTML = '';
      $('wd-content').innerHTML = '<div class="wd-empty"><h3>從想去的國家開始</h3><p>設定追蹤國家，讓價格位置圖幫你找到旅行機會。</p><button type="button" class="btn btn-primary" data-wd-new>建立第一個追蹤</button></div>';
      return;
    }
    $('wd-brief-host').innerHTML = brief(group);
    if (!selectedFlight) selectedFlight = featured(group)?.flight_id || null;
    const w = group.watch;
    const shown = country ? group.country_summary.find(g => g.country === country) : {
      fresh_count: group.country_summary.reduce((sum,g) => sum+g.fresh_count,0),
      special_count: group.country_summary.reduce((sum,g) => sum+g.special_count,0),
    };
    const scopeSummary = shown || {fresh_count:0,special_count:0};
    const area = (w.countries || []).join('、') || (w.destinations.length ? w.destinations.join('、') : '所有已涵蓋目的地');
    const scope = `${w.origin} 出發 · ${area} · ${w.start ? `${w.start} — ${w.end}` : '未來 365 天'}`;
    $('wd-scope-meta').innerHTML = `<p>${esc(scope)}${w.countries?.length && w.destinations.length ? ` · ${esc(w.destinations.join('、'))}` : ''} · ${w.paused ? '通知已暫停' : w.notifications ? '通知已開啟' : '通知關閉'}</p>`;
    $('wd-content').innerHTML = `<div class="wd-overview-heading"><div><h2>${country ? esc(country) : '目的地'}</h2><p>${scopeSummary.fresh_count} 筆報價 · ${scopeSummary.special_count} 筆特價</p></div><label>票價類型<select id="wd-trip-type">${[['any','單程與來回'],['oneway','只看單程'],['roundtrip','只看來回']].map(([v,l])=>`<option value="${v}" ${tripType===v?'selected':''}>${l}</option>`).join('')}</select></label></div>
      <section class="wd-country-overview" aria-label="各國優惠比較">${WatchCharts.countries(group.country_summary, country)}${country ? `<div class="wd-country-guide"><button type="button" data-wd-country="">清除篩選：${esc(country)} ×</button></div>` : ''}</section>
      ${chartCards(group).length ? charts(group) : `<div class="wd-empty" role="status"><h3>${country ? `${esc(country)}暫時沒有可比較的航程` : '這個範圍還沒有近期報價'}</h3><p>可以切換國家或單程／來回。掃描更新後，有效報價會出現在這裡。</p>${country ? '<button type="button" class="btn btn-ghost" data-wd-country="">查看全部國家</button>' : ''}</div>`}
      ${group.flex_scan ? `<section class="wd-chart-section wd-flex-section"><h3>彈性天數票價曲線</h3>${WatchCharts.flexCurve(group.flex_scan)}</section>` : ''}
      <details class="wd-data-fold" id="wd-flex-fold"><summary><span>錨定日期 × 彈性天數掃描</span><span>由票價決定玩幾天</span></summary>
        <form id="wd-flex-form" class="wd-form"><div class="wd-form-grid">
          <label>出發機場<input name="origin" value="${esc(w.origin || CONFIG.home_origin)}" maxlength="3" required></label>
          <label>目的地機場<input name="destination" value="${esc(w.destinations?.[0] || 'NRT')}" maxlength="3" required></label>
          <label>錨定日期<input name="anchor_date" type="date" value="${esc(w.anchor_date || '')}" required></label>
          <label>錨定側<select name="anchor_side"><option value="depart" ${w.anchor_side !== 'return' ? 'selected' : ''}>固定出發日</option><option value="return" ${w.anchor_side === 'return' ? 'selected' : ''}>固定回程日</option></select></label>
          <label>最短天數<input name="min_days" type="number" min="1" max="60" value="${esc(w.min_days ?? 4)}" required></label>
          <label>最長天數<input name="max_days" type="number" min="1" max="60" value="${esc(w.max_days ?? 10)}" required></label>
        </div>
        <label class="wd-check"><input name="include_stay_band" type="checkbox" checked>疊加住宿 P50 行情算淨省金額</label>
        <div class="wd-actions"><button class="btn btn-primary" type="submit">掃描彈性天數</button><button class="btn btn-ghost" type="button" data-wd-save-flex>存成彈性追蹤</button></div>
        <div id="wd-flex-result"></div></form>
      </details>
      <details class="wd-data-fold" id="wd-fare-list"><summary><span>完整票價列表</span><span>${group.filtered_count} 筆航程</span></summary>${table(group)}</details>
      ${group.monthly.length ? `<details class="wd-data-fold wd-months"><summary><span>各月觀測最低價</span><span>單程／來回分開比較</span></summary><ul>${group.monthly.map(c => `<li><b>${esc(c.month)}</b><span>${esc(c.country)} · ${esc(c.destination_label)} · ${c.return_date ? '來回' : '單程'}</span><strong>${money(c.price_twd)}</strong><small>${esc(c.date)}${c.return_date ? ` → ${esc(c.return_date)}` : ''}</small></li>`).join('')}</ul></details>` : ''}
      <details class="wd-data-fold wd-method"><summary><span>資料涵蓋與判定方式</span><span>${group.known_count.toLocaleString()} 筆已涵蓋航程</span></summary><dl class="wd-metrics"><div><dt>已涵蓋的未來航程</dt><dd>${group.known_count.toLocaleString()}</dd></div><div><dt>近期有效報價</dt><dd>${group.fresh_count}</dd></div><div><dt>特別低價</dt><dd>${group.special_count}</dd></div><div><dt>符合通知門檻</dt><dd>${group.eligible_count}</dd></div></dl><p>${esc(data.coverage.description)}</p><p>基準為同一航程、艙等與轉機條件，近 30 天內、最新觀測日之前的每日最後有效報價。便宜區為 P25 以下，中間區為 P25–P75，偏高區為 P75 以上。這是觀測價格分布，不是未來票價預測。</p><p>至少 ${w.min_samples} 天歷史資料、報價不超過 26 小時，且比歷史中位價便宜 ${w.min_discount_pct}%、節省至少 ${money(w.min_saving_twd)}，才標示特別低價。通知還需符合預算，每天最多 ${w.max_per_day} 則。</p></details>`;
    drawCharts();
  }
  function countryCheckbox(name, checked) {
    return `<label class="wd-country-choice"><input type="checkbox" name="countries" value="${esc(name)}" ${checked?'checked':''}><span>${esc(name)}</span></label>`;
  }
  function form(watch) {
    formReturnFocus = document.activeElement;
    editing = watch?.id || null;
    const w = watch || { name: '', mode: 'discovery', origin: CONFIG.home_origin, countries: suggested, destinations: [], preferred_destinations: [], min_discount_pct: 15, min_saving_twd: 500, min_samples: 4, max_per_day: 1, airline_tier: 'any', tiered_stats: false, anchor_date: '', anchor_side: '', min_days: '', max_days: '' };
    const countries = w.countries || [];
    const others = [...new Set([...(options?.countries || []), ...countries])].filter(c=>!suggested.includes(c));
    const input = (key, label, type = 'text', attrs = '') => `<label>${label}<input name="${key}" type="${type}" value="${esc(w[key] ?? '')}" ${attrs}></label>`;
    $('wd-form-host').innerHTML = `<form id="wd-form" class="wd-form"><h3>${watch ? '編輯追蹤' : '新增機票追蹤'}</h3>
      <fieldset class="wd-country-choices"><legend>追蹤國家（可複選；全部取消為不限國家）</legend><div>${suggested.map(c=>countryCheckbox(c,countries.includes(c))).join('')}</div>${others.length?`<details><summary>其他國家</summary><div>${others.map(c=>countryCheckbox(c,countries.includes(c))).join('')}</div></details>`:''}</fieldset>
      <div class="wd-form-grid"><label>追蹤模式<select name="mode"><option value="targeted" ${w.mode === 'targeted' ? 'selected' : ''}>指定條件追蹤</option><option value="discovery" ${w.mode === 'discovery' ? 'selected' : ''}>彈性探索</option></select></label>${input('name', '追蹤名稱', 'text', 'required maxlength="80"')}${input('origin', '出發機場代碼', 'text', 'required maxlength="3"')}
      <label>限定機場（選填，須在勾選國家內）<input name="destinations" value="${esc(w.destinations.join(', '))}" placeholder="留空追蹤勾選國家的涵蓋航點"></label>${input('start', '最早出發日（留空為不限）', 'date')}${input('end', '最晚回程／出發日', 'date')}
      <label>航程類型<select name="trip_type">${[['any','不限'],['oneway','單程'],['roundtrip','來回']].map(([v,label])=>`<option value="${v}" ${w.trip_type === v ? 'selected' : ''}>${label}</option>`).join('')}</select></label>${input('budget_twd','每人票價預算上限（TWD，選填）','number','min="1" step="1"')}
      <label>偏好目的地（優先排序，逗號分隔）<input name="preferred_destinations" value="${esc(w.preferred_destinations.join(', '))}" placeholder="NRT, CTS"></label>${input('min_discount_pct','比歷史中位價至少便宜（%）','number','required min="0" max="100" step="0.1"')}${input('min_saving_twd','至少節省（TWD）','number','required min="0" step="1"')}${input('min_samples','最少歷史樣本天數','number','required min="4" max="30" step="1"')}${input('max_per_day','每日最多通知幾則','number','required min="1" max="5" step="1"')}
      <label>航空分級<select name="airline_tier">${[['any','不限'],['FSC','傳統航空 FSC'],['LCC','廉價航空 LCC'],['hybrid','混合 Hybrid']].map(([v,label])=>`<option value="${v}" ${(w.airline_tier || 'any') === v ? 'selected' : ''}>${label}</option>`).join('')}</select></label>
      ${input('anchor_date', '錨定日期（選填）', 'date')}
      <label>錨定側<select name="anchor_side">${[['','未設定'],['depart','固定出發日'],['return','固定回程日']].map(([v,label])=>`<option value="${v}" ${(w.anchor_side || '') === v ? 'selected' : ''}>${label}</option>`).join('')}</select></label>
      ${input('min_days', '彈性最短天數（選填）', 'number', 'min="1" max="60" step="1"')}
      ${input('max_days', '彈性最長天數（選填）', 'number', 'min="1" max="60" step="1"')}</div>
      <p id="wd-mode-help">指定條件至少選擇國家、目的地或完整日期區間。彈性探索可不限日期；資料範圍以目前掃描為準。</p>
      <label class="wd-check"><input name="tiered_stats" type="checkbox" ${w.tiered_stats ? 'checked' : ''}>依航空分級（FSC/LCC）獨立計算 30 天中位數與 Modified Z-score</label>
      <label class="wd-check"><input name="notifications" type="checkbox" ${w.notifications ? 'checked' : ''}>符合偏好與重要優惠時，透過已設定的 Telegram 每日摘要通知我</label>
      <label class="wd-check"><input name="paused" type="checkbox" ${w.paused ? 'checked' : ''}>暫停這個追蹤的通知（Dashboard 保留）</label><p id="wd-error" role="alert"></p><div class="wd-actions"><button class="btn btn-primary" type="submit">儲存追蹤</button><button class="btn btn-ghost" type="button" data-wd-cancel>取消</button></div></form>`;
    const advanced = document.createElement('details');
    advanced.className = 'wd-form-advanced';
    advanced.innerHTML = '<summary>優惠門檻與進階條件</summary><div class="wd-form-grid"></div>';
    const f = $('wd-form');
    for (const name of ['destinations','preferred_destinations','min_discount_pct','min_saving_twd','min_samples','max_per_day','airline_tier','anchor_date','anchor_side','min_days','max_days']) {
      advanced.querySelector('.wd-form-grid').appendChild(f.elements[name].closest('label'));
    }
    f.querySelector('.wd-form-grid').after(advanced);
    if (watch) f.querySelector('.wd-actions').insertAdjacentHTML('beforeend','<button type="button" class="wd-delete-button" data-wd-delete>刪除此追蹤</button>');
    $('wd-form').elements.name.focus();
    $('wd-form').addEventListener('submit', save);
  }
  async function save(event) {
    event.preventDefault();
    const f = event.target, values = new FormData(f);
    const body = Object.fromEntries(values);
    body.countries = values.getAll('countries');
    for (const key of ['destinations', 'preferred_destinations']) body[key] = body[key].split(/[,，\s]+/).filter(Boolean);
    for (const key of ['start','end','anchor_date','anchor_side']) body[key] = body[key] || null;
    for (const key of ['budget_twd','min_discount_pct','min_saving_twd','min_samples','max_per_day','min_days','max_days']) body[key] = body[key] === '' ? null : Number(body[key]);
    body.tiered_stats = f.elements.tiered_stats.checked;
    body.notifications = f.elements.notifications.checked;
    body.paused = f.elements.paused.checked;
    const buttons = f.querySelectorAll('button'); buttons.forEach(b => b.disabled = true);
    $('wd-error').textContent = '儲存中…';
    try {
      const result = await api(editing ? `/${editing}` : '', editing ? 'PUT' : 'POST', body);
      selected = result.id; country = ''; tripType = 'any'; selectedFlight = null;
      $('wd-form-host').innerHTML = ''; await load();
    } catch (error) { $('wd-error').textContent = error.message; }
    finally { buttons.forEach(b => b.disabled = false); }
  }
  function init() {
    const host = $('watch-dashboard'); if (!host) return;
    host.innerHTML = `<div id="wd-brief-host"></div><p id="wd-load-error" role="alert" hidden></p><details class="wd-management"><summary>追蹤範圍與設定</summary><div class="wd-heading"><div id="wd-tabs"><span class="wd-loading">正在讀取追蹤…</span></div><div class="wd-actions"><button type="button" class="btn btn-ghost" data-wd-refresh>重新整理</button><button type="button" class="btn btn-ghost" data-wd-edit id="wd-edit-button" hidden>追蹤設定</button><button type="button" class="btn btn-primary" data-wd-new>＋ 新增追蹤</button></div></div><p id="wd-status" role="status"></p><div id="wd-scope-meta"></div></details><div id="wd-form-host"></div><div id="wd-content" aria-busy="false"><div class="wd-loading">正在整理各國報價…</div></div>`;
    api('/options').then(value=>{options=value;}).catch(()=>{});
    host.addEventListener('change', event => {
      if (event.target.id === 'wd-watch-select') { selected = event.target.value; country = ''; selectedFlight = null; load().then(() => $('wd-watch-select')?.focus({preventScroll:true})); }
      if (event.target.id === 'wd-chart-flight') { selectedFlight = event.target.value; drawCharts(); }
      if (event.target.id === 'wd-trip-type') { tripType = event.target.value; selectedFlight = null; load().then(() => $('wd-trip-type')?.focus({preventScroll:true})); }
    });
    host.addEventListener('submit', async event => {
      if (event.target.id !== 'wd-flex-form') return;
      event.preventDefault();
      const f = event.target, values = new FormData(f), out = $('wd-flex-result');
      out.innerHTML = '<p class="wd-loading">正在掃描彈性天數…</p>';
      try {
        const result = await api('/flex-scan', 'POST', {
          origin: String(values.get('origin') || '').trim().toUpperCase(),
          destination: String(values.get('destination') || '').trim().toUpperCase(),
          anchor_date: values.get('anchor_date'),
          anchor_side: values.get('anchor_side'),
          min_days: Number(values.get('min_days')),
          max_days: Number(values.get('max_days')),
          include_stay_band: f.elements.include_stay_band.checked,
        });
        out.innerHTML = WatchCharts.flexCurve(result);
      } catch (error) {
        out.innerHTML = `<p role="alert">${esc(error.message)}</p>`;
      }
    });
    host.addEventListener('click', async event => {
      const b = event.target.closest('button'); if (!b) return;
      if (b.hasAttribute('data-wd-save-flex')) {
        const f = $('wd-flex-form'); if (!f) return;
        const values = new FormData(f);
        const dest = String(values.get('destination') || '').trim().toUpperCase();
        const anchorDate = values.get('anchor_date');
        if (!dest || !anchorDate) return;
        b.disabled = true;
        try {
          const created = await api('', 'POST', {
            name: `${dest} 彈性 ${values.get('min_days')}-${values.get('max_days')}天`,
            mode: 'targeted',
            origin: String(values.get('origin') || '').trim().toUpperCase(),
            destinations: [dest],
            trip_type: 'roundtrip',
            anchor_date: anchorDate,
            anchor_side: values.get('anchor_side'),
            min_days: Number(values.get('min_days')),
            max_days: Number(values.get('max_days')),
            tiered_stats: true,
          });
          selected = created.id;
          await load();
        } catch (error) {
          $('wd-flex-result').innerHTML = `<p role="alert">${esc(error.message)}</p>`;
        } finally {
          b.disabled = false;
        }
        return;
      }
      if (b.hasAttribute('data-wd-inspect') || b.hasAttribute('data-wd-brief-action')) {
        if (b.dataset.wdBriefAction === 'alert') {
          form(currentGroup().watch);
          const checkbox = $('wd-form').elements.notifications;
          checkbox.focus(); checkbox.scrollIntoView({block:'center'});
        } else {
          selectedFlight = b.dataset.wdInspect || b.dataset.briefFlight;
          if (b.dataset.wdBriefAction === 'trend') chartView = 'trend';
          const select = $('wd-chart-flight');
          if (select) { select.value = selectedFlight; drawCharts(); $('wd-chart-title').scrollIntoView({block:'start'}); select.focus({preventScroll:true}); }
        }
        return;
      }
      if (b.hasAttribute('data-wd-chart-view')) { setChartView(b.dataset.wdChartView); return; }
      if (b.hasAttribute('data-wd-refresh')) load();
      if (b.hasAttribute('data-wd-new')) { await configReady; form(); }
      if (b.hasAttribute('data-wd-cancel')) { $('wd-form-host').innerHTML = ''; (formReturnFocus?.isConnected && formReturnFocus.getClientRects().length ? formReturnFocus : host.querySelector('[data-wd-brief-action]'))?.focus({preventScroll:true}); }
      if (b.dataset.wdSelect) { selected = b.dataset.wdSelect; country = ''; selectedFlight = null; await load(); }
      if (b.hasAttribute('data-wd-country')) {
        const requestedCountry = b.dataset.wdCountry; country = requestedCountry; selectedFlight = null; await load();
        if (country === requestedCountry && !host.hidden) {
          const cards = [...host.querySelectorAll('.wd-country-card')];
          (cards.find(c => c.dataset.wdCountry === country) || cards[0])?.focus({preventScroll:true});
        }
      }
      if (b.dataset.wdFlight) {
        selectedFlight = b.dataset.wdFlight;
        $('wd-chart-flight').value = selectedFlight; drawCharts();
        $('wd-chart-title').scrollIntoView({behavior:'auto',block:'start'});
        $('wd-chart-flight').focus({preventScroll:true});
      }
      if (b.hasAttribute('data-wd-edit')) form(currentGroup().watch);
      if (b.hasAttribute('data-wd-delete')) {
        if (!window.confirm('刪除此追蹤條件？')) return;
        b.disabled = true;
        try { await api(`/${selected}`, 'DELETE'); country = ''; await load(); }
        catch (error) { $('wd-status').textContent = error.message; b.disabled = false; }
      }
    });
    host.addEventListener('keydown', event => {
      if (!event.target.matches('[data-wd-chart-view]')) return;
      if (['ArrowLeft','ArrowRight','Home','End'].includes(event.key)) {
        event.preventDefault();
        setChartView(event.key === 'Home' ? 'position' : event.key === 'End' ? 'trend' : chartView === 'position' ? 'trend' : 'position', true);
      }
    });
    document.addEventListener('explore-workspace-change', () => { if (!host.hidden) drawCharts(); });
    new MutationObserver(() => {
      if ($('tab-trends').classList.contains('visible') && Date.now() - loadedAt > 30000) { loadedAt = Date.now(); load(); }
    }).observe($('tab-trends'), { attributes: true, attributeFilter: ['class'] });
    let compact = null;
    new ResizeObserver(() => { const next = host.clientWidth < 600; if (next !== compact) { compact = next; drawCharts(); } }).observe(host);
    setInterval(() => {
      if (document.hidden || !$('tab-trends').classList.contains('visible') ||
          $('wd-content').getAttribute('aria-busy') === 'true' ||
          $('wd-form-host').children.length ||
          host.contains(document.activeElement) && document.activeElement.matches('input, select, textarea') ||
          Date.now() - loadedAt < 30000) return;
      load();
    }, 30000);
    if ($('tab-trends').classList.contains('visible')) load();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
