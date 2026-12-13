/* Price charts use actual TWD values for a single comparable itinerary.
 * No chart dependency: SVG remains readable when the external CDN is offline.
 */
(function (root) {
  'use strict';
  const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const money = value => `NT$${Math.round(value).toLocaleString('zh-TW')}`;
  const valid = value => typeof value === 'number' && Number.isFinite(value);
  const date = value => new Date(value).toLocaleDateString('zh-TW', {month:'numeric',day:'numeric',timeZone:'Asia/Taipei'});
  function zone(card, minimum = 4) {
    if (!card.distribution || card.sample_days < minimum) return { label: '資料累積中', tone: 'unknown' };
    if (card.distribution.min === card.distribution.max && card.price_twd === card.distribution.median) return { label: '與歷史價位持平', tone: 'normal' };
    if (card.price_twd <= card.distribution.p25) return { label: '歷史便宜區', tone: 'low' };
    if (card.price_twd <= card.distribution.p75) return { label: '歷史中間區', tone: 'normal' };
    return { label: '歷史偏高區', tone: 'high' };
  }
  function change(card) {
    if (!valid(card.discount_pct)) return '尚無歷史基準';
    if (card.discount_pct === 0) return '與歷史中位價相同';
    return `比歷史中位價${card.discount_pct > 0 ? '便宜' : '高'} ${Math.abs(card.discount_pct)}%`;
  }
  function decision(card, watch) {
    if (!card) return {tone:'unknown',label:'尚待觀測',title:'目前還沒有足夠的價格，先持續追蹤',detail:'有近期報價後，這裡會直接告訴你哪個航程值得留意。',threshold:null,gap:null};
    const city = card.destination_label || card.destination || '這張票';
    if (card.stale) return {tone:'unknown',label:'先重新查價',title:`${city}的報價已過期，先確認現價`,detail:'這筆觀測已超過 26 小時，暫不把它當成目前的優惠。',threshold:null,gap:null};
    if (card.sample_days < watch.min_samples || !valid(card.baseline_twd)) return {tone:'unknown',label:'還不能判斷',title:`${city}還在累積資料，暫不判斷優惠`,detail:`目前只有 ${card.sample_days} 天歷史樣本，至少 ${watch.min_samples} 天才比較價格位置。`,threshold:null,gap:null};
    const threshold = Math.max(0, Math.floor(Math.min(
      card.baseline_twd * (1-watch.min_discount_pct/100),
      card.baseline_twd-watch.min_saving_twd,
      watch.budget_twd ?? Infinity,
      Math.ceil(card.baseline_twd)-1,
    )));
    const gap = Math.max(0, Math.ceil(card.price_twd-threshold));
    if (card.special_low && card.within_budget) return {tone:'good',label:'符合低價條件',title:`${city}出現值得查看的低價`,detail:`${change(card)}，已符合你設定的優惠與預算門檻。購買前再確認一次票價。`,threshold,gap};
    if (watch.budget_twd && card.price_twd > watch.budget_twd) return {tone:'observe',label:'先觀察',title:`${city}還超出預算，先繼續追蹤`,detail:`目前高於你的 ${money(watch.budget_twd)} 預算，尚未符合通知條件。`,threshold,gap};
    if (card.discount_pct > 0) return {tone:'observe',label:'先觀察',title:`${city}比平常便宜，還沒到特價`,detail:`目前便宜 ${card.discount_pct}%，還沒同時達到便宜 ${watch.min_discount_pct}%、節省 ${money(watch.min_saving_twd)} 的門檻。`,threshold,gap};
    return {tone:'high',label:'先等等',title:`${city}目前沒有價格優勢`,detail:`${change(card)}，可以先持續追蹤，等價格更合適再考慮。`,threshold,gap};
  }
  function position(card, minimum = 4, width = 800, threshold = null) {
    const band = card.distribution;
    if (!band || card.sample_days < minimum) return `<div class="wd-chart-empty">目前 ${money(card.price_twd)}，已有 ${card.sample_days} 天歷史樣本。累積至少 ${minimum} 天後，顯示可靠的歷史價位區間。</div>`;
    const hasTarget = valid(threshold) && threshold > 0;
    const lo = Math.min(card.price_twd, band.min, hasTarget ? threshold : Infinity), hi = Math.max(card.price_twd, band.max, hasTarget ? threshold : 0);
    const pad = Math.max((hi-lo)*.12, hi*.025, 1);
    const left = width < 600 ? 15 : 30, right = width - left;
    const scale = v => left + (v-lo+pad)/(hi-lo+2*pad)*(right-left);
    const x = scale(card.price_twd), mid = scale(band.median);
    const description = `目前 ${money(card.price_twd)}；歷史最低 ${money(band.min)}，中位 ${money(band.median)}，最高 ${money(band.max)}。中間一半的每日觀測價格在 ${money(band.p25)} 到 ${money(band.p75)}。${change(card)}。`;
    return `<svg class="wd-position-svg ${hasTarget?'wd-position-with-target':''}" viewBox="0 0 ${width} ${hasTarget?150:115}" role="img" aria-label="${escape(description)}${hasTarget?` 你的提醒門檻 ${money(threshold)}。`:''}">
      <line class="wd-svg-rail" x1="${left}" y1="62" x2="${right}" y2="62"/>
      <rect class="wd-svg-cheap" x="${left}" y="49" width="${scale(band.p25)-left}" height="26" rx="3"/>
      <rect class="wd-svg-normal" x="${scale(band.p25)}" y="49" width="${Math.max(2,scale(band.p75)-scale(band.p25))}" height="26"/>
      <rect class="wd-svg-expensive" x="${scale(band.p75)}" y="49" width="${Math.max(0,right-scale(band.p75))}" height="26" rx="3"/>
      <line class="wd-svg-whisker" x1="${scale(band.min)}" y1="62" x2="${scale(band.max)}" y2="62"/>
      <rect class="wd-svg-band" x="${scale(band.p25)}" y="45" width="${Math.max(2,scale(band.p75)-scale(band.p25))}" height="34" rx="3"/>
      ${[...new Set([band.min,band.max])].map(v=>`<line class="wd-svg-tick" x1="${scale(v)}" y1="51" x2="${scale(v)}" y2="73"/>`).join('')}
      <line class="wd-svg-median" x1="${mid}" y1="37" x2="${mid}" y2="88"/>
      <line class="wd-svg-current" x1="${x}" y1="32" x2="${x}" y2="86"/>
      <circle class="wd-svg-dot" cx="${x}" cy="62" r="8"/>
      <text class="wd-svg-label" x="${x}" y="21" text-anchor="${x<100?'start':x>width-100?'end':'middle'}">目前 ${money(card.price_twd)}</text>
      <text class="wd-svg-muted" x="${left}" y="108">較便宜</text><text class="wd-svg-muted" x="${right}" y="108" text-anchor="end">較昂貴</text>
      ${hasTarget?`<line class="wd-svg-target" x1="${scale(threshold)}" y1="39" x2="${scale(threshold)}" y2="120"/><text class="wd-svg-target-label" x="${scale(threshold)}" y="143" text-anchor="${scale(threshold)>width-180?'end':'start'}">提醒門檻 ${money(threshold)}</text>`:''}
      <title>${escape(description)}</title></svg>
      <dl class="wd-band-values"><div><dt>歷史最低</dt><dd>${money(band.min)}</dd></div><div><dt>歷史中位</dt><dd>${money(band.median)}</dd></div><div><dt>歷史最高</dt><dd>${money(band.max)}</dd></div></dl>
      <div class="wd-range-legend"><span class="wd-legend-low">便宜區</span><span class="wd-legend-normal">一般區</span><span class="wd-legend-high">偏高區</span></div><details class="wd-chart-note"><summary>圖表說明</summary><p>${hasTarget?'圓點是目前票價；灰色虛線是歷史中位價，綠色虛線是提醒門檻。':'圓點是目前票價，虛線是歷史中位價。'}價位區間依同航程的歷史報價分布劃分，不代表未來價格預測。</p></details>`;
  }
  function trend(card, width = 800) {
    const points = (card.history || []).filter(p=>valid(p.price_twd) && Number.isFinite(Date.parse(p.observed_at)));
    if (points.length < 2) return '<div class="wd-chart-empty">目前只有一次每日報價，尚不足以畫出價格走勢。</div>';
    const prices = points.map(p=>p.price_twd);
    const lo = Math.min(...prices), hi = Math.max(...prices), pad = Math.max((hi-lo)*.16, hi*.025, 1);
    const start = Date.parse(points[0].observed_at), end = Date.parse(points.at(-1).observed_at);
    const left = width < 600 ? 58 : 76, right = width - 30;
    const x = p=>left+(Date.parse(p.observed_at)-start)/Math.max(1,end-start)*(right-left);
    const y = v=>24+(hi+pad-v)/(hi-lo+2*pad)*143;
    const path = points.map((p,i)=>`${i?'L':'M'}${x(p).toFixed(2)},${y(p.price_twd).toFixed(2)}`).join(' ');
    const ticks = [hi,(hi+lo)/2,lo].filter((v,i,a)=>a.indexOf(v)===i);
    return `<svg class="wd-trend-svg" viewBox="0 0 ${width} 210" role="img" aria-label="同航程近 30 天每日報價走勢，共 ${points.length} 個觀測日，從 ${money(points[0].price_twd)} 到 ${money(points.at(-1).price_twd)}">
      ${ticks.map(v=>`<line class="wd-svg-grid" x1="${left}" y1="${y(v)}" x2="${right}" y2="${y(v)}"/><text class="wd-svg-muted" x="${left-10}" y="${y(v)+4}" text-anchor="end">${Math.round(v).toLocaleString('zh-TW')}</text>`).join('')}
      ${valid(card.baseline_twd)?`<line class="wd-svg-median" x1="${left}" y1="${y(card.baseline_twd)}" x2="${right}" y2="${y(card.baseline_twd)}"/>`:''}
      <path class="wd-svg-line" d="${path}"/>
      ${points.map(p=>`<circle class="wd-svg-point" cx="${x(p)}" cy="${y(p.price_twd)}" r="4"><title>${date(p.observed_at)} ${money(p.price_twd)}</title></circle>`).join('')}
      <circle class="wd-svg-dot" cx="${x(points.at(-1))}" cy="${y(points.at(-1).price_twd)}" r="6"/>
      <text class="wd-svg-muted" x="${left}" y="199">${date(points[0].observed_at)}</text><text class="wd-svg-muted" x="${right}" y="199" text-anchor="end">${date(points.at(-1).observed_at)}</text>
      </svg><details class="wd-chart-note"><summary>圖表說明</summary><p>單位：TWD／人。每天取最後一筆有效報價，缺資料的日期不補值；虛線為歷史中位價。</p></details>
      <details class="wd-daily-data"><summary>查看每日報價數字</summary><table><thead><tr><th scope="col">觀測日（台北時間）</th><th scope="col">票價</th></tr></thead><tbody>${points.map(p=>`<tr><td>${escape(new Date(p.observed_at).toLocaleDateString('zh-TW',{timeZone:'Asia/Taipei'}))}</td><td>${money(p.price_twd)}</td></tr>`).join('')}</tbody></table></details>`;
  }
  function countries(groups, selected) {
    const ready = groups.filter(g=>g.best), pending = groups.filter(g=>!g.best);
    const active = ready.length ? `<div class="wd-country-grid">${ready.map(g=>`<button type="button" class="wd-country-card wd-country-ready" data-wd-country="${escape(g.country)}" aria-pressed="${selected===g.country}"><span class="wd-country-title">${escape(g.country)}<span class="wd-country-check" aria-hidden="true">${selected===g.country?'✓':'→'}</span></span><span class="wd-country-price">${money(g.best.price_twd)}</span><span class="wd-country-destination">${escape(g.best.destination_label)} · ${g.best.return_date?'來回':'單程'}</span><span class="wd-country-change">${g.best.stale?'上次報價 · 待重新查價':g.comparable===false?'歷史資料累積中':change(g.best).replace('比歷史中位價','')}</span></button>`).join('')}</div>` : '';
    const waiting = pending.length ? `<div class="wd-pending-countries"><span>尚無報價</span>${pending.map(g=>`<button type="button" class="wd-country-card wd-country-pending" data-wd-country="${escape(g.country)}" aria-pressed="${selected===g.country}" title="尚未取得有效報價；${g.tracked_count ?? g.count} 筆已涵蓋航程">${escape(g.country)}<span>尚無報價</span></button>`).join('')}</div>` : '';
    return active + waiting;
  }
  function tierBadges(card) {
    if (!card) return '';
    const badges = [];
    if (card.airline_tier) {
      const tierLabel = card.airline_tier === 'FSC' ? '傳統航空 FSC' : card.airline_tier === 'LCC' ? '廉價航空 LCC' : '混合 Hybrid';
      badges.push(`<span class="wd-badge wd-badge-tier">${escape(tierLabel)}</span>`);
    }
    if (valid(card.all_in_twd) && valid(card.price_twd) && card.all_in_twd !== card.price_twd) {
      badges.push(`<span class="wd-badge wd-badge-allin">All-in 估 ${money(card.all_in_twd)}</span>`);
    }
    if (card.fsc_moat && card.fsc_moat.recommended) {
      badges.push(`<span class="wd-badge wd-badge-moat" title="${escape(card.fsc_moat.reason || '')}">✈ 建議直上傳統航空（含行李差 ${money(card.fsc_moat.gap_twd)}）</span>`);
    }
    if (valid(card.value_score)) {
      badges.push(`<span class="wd-badge wd-badge-value">CP ${card.value_score}/100</span>`);
    }
    if (valid(card.usable_play_hours)) {
      badges.push(`<span class="wd-badge wd-badge-hours">首尾日可玩 ${card.usable_play_hours}h</span>`);
    }
    if (card.is_redeye) {
      badges.push(`<span class="wd-badge wd-badge-redeye">紅眼時段</span>`);
    }
    return badges.length ? `<div class="wd-badges">${badges.join(' ')}</div>` : '';
  }
  function flexCurve(scan, width = 800) {
    if (!scan || !Array.isArray(scan.rows) || !scan.rows.length) {
      return '<div class="wd-chart-empty">尚無彈性天數掃描資料。</div>';
    }
    const priced = scan.rows.filter(r => valid(r.flight_twd));
    if (!priced.length) {
      return `<div class="wd-chart-empty">${escape(scan.summary || '此區間尚無足夠票價資料。')}</div>`;
    }
    const vals = [];
    for (const r of priced) {
      vals.push(r.flight_twd);
      if (scan.include_stay_band && valid(r.total_twd)) vals.push(r.total_twd);
    }
    const lo = Math.min(...vals), hi = Math.max(...vals);
    const pad = Math.max((hi - lo) * 0.16, hi * 0.025, 1);
    const left = width < 600 ? 58 : 76, right = width - 30;
    const minD = priced[0].days, maxD = priced.at(-1).days;
    const x = d => left + (d - minD) / Math.max(1, maxD - minD) * (right - left);
    const y = v => 24 + (hi + pad - v) / (hi - lo + 2 * pad) * 143;
    const flightPath = priced.map((r, i) => `${i ? 'L' : 'M'}${x(r.days).toFixed(2)},${y(r.flight_twd).toFixed(2)}`).join(' ');
    const hasNet = scan.include_stay_band && priced.some(r => valid(r.total_twd) && r.total_twd !== r.flight_twd);
    const netPoints = hasNet ? priced.filter(r => valid(r.total_twd)) : [];
    const netPath = netPoints.map((r, i) => `${i ? 'L' : 'M'}${x(r.days).toFixed(2)},${y(r.total_twd).toFixed(2)}`).join(' ');
    const ticks = [hi, (hi + lo) / 2, lo].filter((v, i, a) => a.indexOf(v) === i);
    const bestRow = priced.find(r => r.days === (scan.best_net_days ?? scan.best_flight_days)) || priced[0];
    return `<div class="wd-flex-summary"><p><strong>${escape(scan.summary || '')}</strong></p></div>
      <svg class="wd-trend-svg wd-flex-svg" viewBox="0 0 ${width} 210" role="img" aria-label="彈性天數成本曲線，共 ${priced.length} 個天數選擇">
        ${ticks.map(v => `<line class="wd-svg-grid" x1="${left}" y1="${y(v)}" x2="${right}" y2="${y(v)}"/><text class="wd-svg-muted" x="${left - 10}" y="${y(v) + 4}" text-anchor="end">${Math.round(v).toLocaleString('zh-TW')}</text>`).join('')}
        ${netPath ? `<path class="wd-svg-line wd-svg-net-line" d="${netPath}" stroke-dasharray="5 3"/>` : ''}
        <path class="wd-svg-line" d="${flightPath}"/>
        ${priced.map(r => `<circle class="${r.days === bestRow.days ? 'wd-svg-dot' : 'wd-svg-point'}" cx="${x(r.days)}" cy="${y(r.flight_twd)}" r="${r.days === bestRow.days ? 6 : 4}"><title>${r.days} 天 · 機票 ${money(r.flight_twd)}${valid(r.stay_total_twd) ? ` · 住宿 ${money(r.stay_total_twd)}` : ''}</title></circle>`).join('')}
        ${priced.map(r => `<text class="wd-svg-muted" x="${x(r.days)}" y="199" text-anchor="middle">${r.days}天</text>`).join('')}
      </svg>
      <div class="wd-table-wrap"><table class="wd-table">
        <thead><tr><th scope="col">天數</th><th scope="col">去回日期</th><th scope="col">機票</th><th scope="col">住宿 P50</th><th scope="col">總成本</th><th scope="col">較基準淨省</th><th scope="col">狀態</th></tr></thead>
        <tbody>${priced.map(r => `<tr class="${r.days === bestRow.days ? 'wd-good' : ''}"><td><strong>${r.days} 天</strong></td><td>${escape(r.depart_date)} → ${escape(r.return_date)}</td><td>${money(r.flight_twd)}<small>${escape(r.airline_zh || r.airline || '')}</small></td><td>${valid(r.stay_total_twd) ? `${money(r.stay_total_twd)}<small>${money(r.stay_nightly_twd)}/晚</small>` : '—'}</td><td>${valid(r.total_twd) ? `<strong>${money(r.total_twd)}</strong>` : '—'}</td><td>${valid(r.net_savings_twd) ? (r.net_savings_twd > 0 ? `+${money(r.net_savings_twd)}` : r.net_savings_twd < 0 ? `-${money(Math.abs(r.net_savings_twd))}` : '基準') : '—'}</td><td>${r.verified ? '已驗證實價' : r.basis === 'observed' ? '已追蹤來回' : '單程相加'}</td></tr>`).join('')}</tbody>
      </table></div>`;
  }
  const api = { zone, change, decision, position, trend, countries, tierBadges, flexCurve };
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.WatchCharts = api;
})(typeof window !== 'undefined' ? window : globalThis);
