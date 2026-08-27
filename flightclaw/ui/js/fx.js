/* 匯率追蹤頁。
 *
 * 這一頁只回答一句話：「現在換這筆錢，划不划算」。所以每張卡片的閱讀順序是
 * 結論 → 位置 → 金額 → 條件，而不是先給一排數字讓人自己算。位置條之所以存在，
 * 是因為「0.1978」對任何人都沒有意義，「近一年最低的兩成」才有。
 *
 * 走勢圖跟著追蹤清單一起回（/api/fx/tracked?series=180），不另外每張卡片打一次
 * ——否則卡片會先出現、圖再一張張跳出來，而那個閃爍沒有換到任何東西。
 */

let FX_STATE = { items: [], home: 'TWD', currencies: [] };
const _fxCharts = {};

/* 匯率的有效位數差三個數量級：0.0244（韓元）跟 32.1（美元）不能同一套格式。
 * 後端 _fmt_rate 用同一套規則，兩邊要一致，否則同一個數字在卡片與通知裡長不一樣。 */
function fxRate(rate) {
  if (rate == null) return '—';
  if (rate >= 100) return rate.toLocaleString(undefined, { maximumFractionDigits: 2 });
  if (rate >= 1) return String(Number(rate.toFixed(4)));
  return String(Number(rate.toFixed(6)));
}

/* 座標軸刻度要固定小數位。fxRate() 會把尾零去掉（0.2000 → 0.2），單獨看沒問題，
 * 但排成一欄刻度時 0.208 / 0.206 / 0.2 看起來像三種不同精度的數字。 */
function fxAxisFormatter(span) {
  const decimals = Math.min(6, Math.max(2, Math.ceil(-Math.log10(span || 1)) + 2));
  return value => value.toFixed(decimals);
}

/* 掃描用的匯率格式：小數位由數量級決定，不是由這個數字剛好有幾位小數決定。
 * 0.195743 / 0.208213 這種尾數在區間兩端只是雜訊 —— 那兩個數字要回答的是
 * 「大概到哪」，不是「精確到第六位」。 */
function fxRateCompact(rate) {
  if (rate == null) return '—';
  const decimals = rate >= 1 ? 2 : (rate >= 0.01 ? 4 : 6);
  return rate.toFixed(decimals);
}

function fxMoney(amount, quote) {
  if (amount == null) return '—';
  const symbol = quote === 'TWD' ? 'NT$' : quote + ' ';
  return symbol + Math.abs(Math.round(amount)).toLocaleString();
}

function fxSigned(amount, quote) {
  if (amount == null) return '—';
  return (amount >= 0 ? '+' : '−') + fxMoney(amount, quote);
}

function fxPct(value, digits = 2) {
  if (value == null) return '—';
  return (value >= 0 ? '+' : '−') + Math.abs(value).toFixed(digits) + '%';
}

const FX_ACTION_TAG = {
  CHEAP: 'buy', GOOD: 'watch', NEUTRAL: 'target', EXPENSIVE: 'wait', UNKNOWN: 'target',
};

/* 徽章上的字要一眼掃完。後端的 verdict 是一句話（「偏低，可以分批換」），
 * 那句話有用，但它屬於 title 與詳情視窗，不屬於一個 60px 寬的徽章。 */
const FX_ACTION_SHORT = {
  CHEAP: '時機佳', GOOD: '偏低', NEUTRAL: '普通', EXPENSIVE: '偏貴', UNKNOWN: '無資料',
};

/* 漲跌一律「箭頭＋數字＋顏色」三者齊全。只靠顏色的話，色覺障礙與灰階列印都讀不到
 * 方向 —— 而方向正是這一格唯一要講的事。 */
function fxDelta(pct) {
  if (pct == null) return { cls: '', text: '—' };
  if (Math.abs(pct) < 0.005) return { cls: '', text: '持平' };
  // 匯率跌 = 換同樣的外幣付得更少 = 對要出國的人是好事。
  const cls = pct < 0 ? 'is-good' : 'is-bad';
  return { cls, text: `${pct < 0 ? '▼' : '▲'} ${Math.abs(pct).toFixed(2)}%` };
}

async function fxApi(path, options) {
  const res = await fetch(`${API}${path}`, options);
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try { detail = (await res.json()).detail || detail; } catch (e) { /* 非 JSON 錯誤 */ }
    throw new Error(detail);
  }
  return res.status === 204 ? null : res.json();
}

async function loadFxTab() {
  try {
    if (!FX_STATE.currencies.length) {
      const meta = await fxApi('/api/fx/currencies');
      FX_STATE.currencies = meta.currencies;
      FX_STATE.home = meta.home_currency;
      fillFxSelectors();
    }
    const data = await fxApi('/api/fx/tracked?series=180');
    FX_STATE.items = data.items;
    FX_STATE.home = data.home_currency || FX_STATE.home;
    renderFxHead(data);
    renderFxCards(data.items);
    notice('fx-notice', '');
    loadFxBoard();
    runFxConvert();
  } catch (e) {
    inlineError('fx-notice', `載入匯率資料失敗：${e.message}`);
  }
}

function fillFxSelectors() {
  const options = FX_STATE.currencies
    .map(c => `<option value="${c.code}">${c.flag} ${c.code} ${escapeHtml(c.label)}</option>`)
    .join('');
  ['fx-add-base', 'fx-add-quote', 'fx-conv-from', 'fx-conv-to'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.innerHTML = options;
  });
  const base = document.getElementById('fx-add-base');
  const quote = document.getElementById('fx-add-quote');
  const from = document.getElementById('fx-conv-from');
  const to = document.getElementById('fx-conv-to');
  if (base) base.value = 'JPY';
  if (quote) quote.value = FX_STATE.home;
  if (from) from.value = 'JPY';
  if (to) to.value = FX_STATE.home;
}

function renderFxHead(data) {
  const stale = data.items.filter(i => i.analysis && i.analysis.stale).length;
  const cheap = data.items.filter(i => i.analysis && i.analysis.action === 'CHEAP').length;
  const el = document.getElementById('fx-head-stats');
  if (!el) return;
  el.innerHTML = `
    <div class="head-stat"><div class="head-stat-k">追蹤幣別</div><div class="head-stat-v">${data.items.length}</div></div>
    <div class="head-stat"><div class="head-stat-k">本位幣</div><div class="head-stat-v">${escapeHtml(data.home_currency)}</div></div>
    <div class="head-stat"><div class="head-stat-k">時機佳</div><div class="head-stat-v">${cheap}</div></div>
    ${stale ? `<div class="head-stat"><div class="head-stat-k">資料過期</div><div class="head-stat-v">${stale}</div></div>` : ''}
  `;
}

/* 位置條：把百分位畫成一條線上的一個點。左端是近一年最低、右端最高。
 * 這是整張卡片唯一不需要看數字就能讀懂的元素，所以它排在數字前面。 */
function fxPositionBar(analysis) {
  if (!analysis || analysis.percentile == null) return '';
  const pct = Math.max(0, Math.min(100, analysis.percentile));
  const stats = analysis.stats || {};
  return `
    <div class="fx-bar">
      <div class="fx-bar-cap">
        <span>近一年位置</span>
        <b>比 ${analysis.cheaper_than_pct.toFixed(0)}% 的日子便宜</b>
      </div>
      <div class="fx-bar-track">
        <div class="fx-bar-fill" style="width:${pct}%"></div>
        <div class="fx-bar-dot" style="left:${pct}%"></div>
      </div>
      <div class="fx-bar-ends">
        <span>${fxRateCompact(stats.low)}</span>
        <span>${fxRateCompact(stats.high)}</span>
      </div>
    </div>`;
}

/* 變動一排三格：標籤在上、數字在下。以前這裡是四顆藥丸形 chip，看起來像標籤而
 * 不像數據，眼睛得逐顆讀完才知道哪個是 30 天。 */
function fxDeltaStrip(analysis) {
  const changes = analysis.changes || {};
  const cells = [
    ['30 天', fxDelta(changes.d30 ? changes.d30.pct : null)],
    ['90 天', fxDelta(changes.d90 ? changes.d90.pct : null)],
    ['日波動', {
      cls: '',
      text: (analysis.stats || {}).volatility_30d != null
        ? `±${analysis.stats.volatility_30d.toFixed(2)}%` : '—',
    }],
  ];
  return `<div class="fx-deltas">${cells.map(([label, delta]) => `
    <div class="fx-delta">
      <span class="fx-delta-k">${label}</span>
      <span class="fx-delta-v ${delta.cls}">${delta.text}</span>
    </div>`).join('')}</div>`;
}

/* 事實列：一行一件事，左標籤右數值，數字對齊。取代原本那三段散文
 * （預算兩行 + 目標一行 + 一句把上面全部重講一遍的摘要）。 */
function fxFactRows(item) {
  const a = item.analysis || {};
  const pair = item.pair;
  const rows = [];

  if (item.target_rate) {
    const t = a.target || {};
    rows.push({
      icon: 'target', k: '目標匯率',
      v: `<b>${fxRate(item.target_rate)}</b>`,
      sub: t.hit ? '<span class="is-good">已達標</span>'
        : (t.gap_pct != null ? `還差 ${t.gap_pct.toFixed(2)}%` : ''),
      warn: t.seen_in_window === false ? '近一年沒出現過這個價位' : '',
    });
  } else {
    rows.push({ icon: 'target', k: '目標匯率', v: `<button class="fx-fact-set" onclick="toggleFxEditor('${pair}')">＋ 設定</button>` });
  }

  if (a.budget) {
    const diff = a.budget.vs_median;
    rows.push({
      icon: 'ticket', k: `換 ${a.budget.amount.toLocaleString()} ${item.base}`,
      v: `<b>${fxMoney(a.budget.quote_now, item.quote)}</b>`,
      sub: diff
        ? `<span class="${diff > 0 ? 'is-good' : 'is-bad'}">比中位數${diff > 0 ? '省' : '多花'} ${fxMoney(diff, item.quote)}</span>`
        : '',
    });
  } else {
    rows.push({ icon: 'ticket', k: '這趟要換多少', v: `<button class="fx-fact-set" onclick="toggleFxEditor('${pair}')">＋ 設定</button>`, sub: '填了才會換算成金額' });
  }

  rows.push({
    icon: item.paused ? 'bellOff' : 'bell', k: '通知條件',
    v: `<span class="fx-fact-rule">${escapeHtml(item.rule_text || '')}</span>`,
  });

  rows.push({
    icon: 'samples', k: '觀測資料',
    v: `${(a.samples || 0).toLocaleString()} 筆`,
    sub: `信心 ${a.confidence || '—'}`,
  });

  return `<dl class="fx-facts">${rows.map(row => `
    <div class="fx-fact">
      <dt class="fx-fact-k">${icon(row.icon, { size: 13 })}<span>${row.k}</span></dt>
      <dd class="fx-fact-v">${row.v}${row.sub ? `<span class="fx-fact-sub">${row.sub}</span>` : ''}${
        row.warn ? `<span class="fx-fact-warn">${icon('warn', { size: 12 })}${row.warn}</span>` : ''}</dd>
    </div>`).join('')}</dl>`;
}

function renderFxCards(items) {
  const host = document.getElementById('fx-cards');
  if (!host) return;
  if (!items.length) {
    host.innerHTML = `<div class="notice info">還沒有追蹤任何貨幣。上面選一個幣別加入，會立刻回填兩年歷史。</div>`;
    return;
  }
  host.innerHTML = items.map(item => {
    const a = item.analysis || {};
    const pair = item.pair;
    const id = pair.replace('/', '-');
    const d7 = fxDelta(a.changes && a.changes.d7 ? a.changes.d7.pct : null);
    const flags = [];
    if (a.stale) flags.push(`${icon('warn', { size: 12 })}資料已 ${a.age_days} 天沒更新`);
    if (a.current_source === 'cross') flags.push(`${icon('warn', { size: 12 })}交叉匯率，非市場報價`);

    return `
    <div class="fx-card" id="fx-card-${id}">
      <div class="fx-card-head">
        <div class="fx-pair">
          <span class="fx-flag">${item.flag}</span>
          <span class="fx-pair-code">${item.base}<span class="fx-pair-arrow">→</span>${item.quote}</span>
          <span class="fx-pair-label">${escapeHtml(item.label || '')}</span>
        </div>
        <span class="tag ${FX_ACTION_TAG[a.action] || 'target'} fx-verdict"
              title="${escapeHtml(a.verdict_note || a.verdict || '')}">${FX_ACTION_SHORT[a.action] || '無資料'}</span>
      </div>

      <div class="fx-hero">
        <div class="fx-hero-main">
          <div class="fx-hero-rate">${fxRate(a.current)}</div>
          <div class="fx-hero-unit">1 ${item.base} 兌 ${item.quote}</div>
        </div>
        <div class="fx-hero-side">
          <div class="fx-hero-delta ${d7.cls}">${d7.text}</div>
          <div class="fx-hero-unit">近 7 天</div>
        </div>
      </div>

      ${flags.length ? `<div class="fx-flags">${flags.map(f => `<span class="fx-stale">${f}</span>`).join('')}</div>` : ''}

      ${fxPositionBar(a)}

      <div class="fx-spark" onclick="openFxDetail('${pair}')" role="button" tabindex="0"
           aria-label="開啟 ${item.base} 對 ${item.quote} 的完整走勢"
           onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();openFxDetail('${pair}')}">
        <canvas id="fx-canvas-${id}" height="56"></canvas>
      </div>

      ${fxDeltaStrip(a)}
      ${fxFactRows(item)}

      <div class="fx-actions">
        <button class="btn btn-ghost btn-sm" onclick="openFxDetail('${pair}')">${icon('chart', { size: 13 })}走勢</button>
        <button class="btn btn-ghost btn-sm" onclick="toggleFxEditor('${pair}')">設定</button>
        <button class="btn btn-ghost btn-sm" onclick="refreshFxOne('${pair}')">${icon('refresh', { size: 13 })}更新</button>
        <button class="btn btn-danger btn-sm" onclick="removeFxCurrency('${pair}')">移除</button>
      </div>

      <div class="fx-editor" id="fx-editor-${id}" hidden>
        <div class="form-grid">
          <div>
            <label for="fx-t-${id}">目標匯率</label>
            <input id="fx-t-${id}" type="number" step="0.000001" value="${item.target_rate ?? ''}">
          </div>
          <div>
            <label for="fx-b-${id}">這趟要換多少 ${item.base}</label>
            <input id="fx-b-${id}" type="number" step="1000" value="${item.budget_amount ?? ''}">
          </div>
          <div>
            <label for="fx-c-${id}">落入近一年最低 N% 就通知</label>
            <input id="fx-c-${id}" type="number" step="1" value="${item.on_cheap_pct ?? ''}">
          </div>
          <div>
            <label for="fx-d-${id}">單日跌幅超過 N% 就通知</label>
            <input id="fx-d-${id}" type="number" step="0.1" value="${item.on_drop_pct ?? ''}">
          </div>
          <div>
            <label for="fx-m-${id}">每天最多通知</label>
            <input id="fx-m-${id}" type="number" step="1" min="0" value="${item.max_per_day ?? 1}">
          </div>
          <div>
            <label for="fx-p-${id}">暫停通知</label>
            <select id="fx-p-${id}">
              <option value="0" ${item.paused ? '' : 'selected'}>否</option>
              <option value="1" ${item.paused ? 'selected' : ''}>是</option>
            </select>
          </div>
          <div class="full">
            <button class="btn btn-primary btn-sm" onclick="saveFxSettings('${pair}')">儲存</button>
            <button class="btn btn-ghost btn-sm" onclick="toggleFxEditor('${pair}')">取消</button>
          </div>
        </div>
      </div>
    </div>`;
  }).join('');

  items.forEach(item => drawFxSpark(item));
}

function drawFxSpark(item) {
  const id = item.pair.replace('/', '-');
  const canvas = document.getElementById(`fx-canvas-${id}`);
  const rows = item.series || [];
  if (!canvas || rows.length < 2) return;
  if (_fxCharts[id]) { _fxCharts[id].destroy(); delete _fxCharts[id]; }

  const values = rows.map(r => r.rate);
  const low = Math.min(...values);
  const high = Math.max(...values);
  // Y 軸不從 0 起：匯率的波動常常只有數值的百分之幾，從 0 起會壓成一條直線。
  const pad = (high - low) * 0.15 || high * 0.01;
  const a = item.analysis || {};
  const color = a.action === 'CHEAP' ? themeColor('--green', '#15803D')
    : a.action === 'EXPENSIVE' ? themeColor('--red', '#DC2626')
    : themeColor('--blue', '#2563EB');

  const target = item.target_rate;
  const datasets = [{
    data: values,
    borderColor: color,
    backgroundColor: color + '22',
    borderWidth: 2,
    fill: true,
    tension: 0.25,
    pointRadius: 0,
    pointHoverRadius: 4,
  }];
  if (target) {
    // 目標線畫在同一張圖上，因為「還差多遠」是個空間問題，不是數字問題。
    datasets.push({
      data: values.map(() => target),
      borderColor: themeColor('--gold', '#F97316'),
      borderWidth: 1,
      borderDash: [4, 4],
      pointRadius: 0,
      fill: false,
    });
  }

  _fxCharts[id] = new Chart(canvas.getContext('2d'), {
    type: 'line',
    data: { labels: rows.map(r => r.date), datasets },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      animation: false,
      interaction: { mode: 'index', intersect: false },
      plugins: {
        legend: { display: false },
        tooltip: {
          displayColors: false,
          filter: ctx => ctx.datasetIndex === 0,
          callbacks: {
            title: ctx => rows[ctx[0].dataIndex].date,
            label: ctx => `1 ${item.base} = ${fxRate(ctx.parsed.y)} ${item.quote}`,
          },
        },
      },
      scales: {
        x: { display: false },
        y: { display: false, min: low - pad, max: Math.max(high + pad, target || 0) },
      },
    },
  });
}

/* status.js 也有一份同名的取色函式；這裡重新宣告會在載入時就爆掉，所以只在
 * 它不存在時才補上（載入順序改變時這頁仍然畫得出圖）。 */
if (typeof themeColor !== 'function') {
  window.themeColor = function (name, fallback) {
    const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return value || fallback;
  };
}

async function addFxCurrency() {
  const base = document.getElementById('fx-add-base').value;
  const quote = document.getElementById('fx-add-quote').value;
  const target = parseFloat(document.getElementById('fx-add-target').value);
  const budget = parseFloat(document.getElementById('fx-add-budget').value);
  if (base === quote) { toast('兩邊是同一種貨幣，沒有匯率可以追蹤。', 'warn'); return; }
  setLoading('btn-fx-add', true);
  try {
    const created = await fxApi('/api/fx/tracked', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        base, quote,
        target_rate: Number.isFinite(target) ? target : null,
        budget_amount: Number.isFinite(budget) ? budget : null,
      }),
    });
    const filled = created.backfill || {};
    toast(filled.ok
      ? `已加入 ${base}/${quote}，回填 ${filled.created} 天歷史。`
      : `已加入 ${base}/${quote}，但歷史回填失敗：${filled.error || '未知原因'}`,
      filled.ok ? 'success' : 'warn');
    document.getElementById('fx-add-target').value = '';
    document.getElementById('fx-add-budget').value = '';
    await loadFxTab();
  } catch (e) {
    toast(`加入失敗：${e.message}`, 'error');
  } finally {
    setLoading('btn-fx-add', false);
  }
}

async function refreshFxAll() {
  setLoading('btn-fx-refresh', true);
  try {
    const result = await fxApi('/api/fx/refresh', { method: 'POST' });
    const failed = (result.results || []).filter(r => !r.ok);
    toast(failed.length
      ? `更新完成，但 ${failed.length} 組失敗（${failed.map(f => f.pair).join('、')}）。`
      : `已更新 ${result.results.length} 組貨幣。`,
      failed.length ? 'warn' : 'success');
    await loadFxTab();
  } catch (e) {
    toast(`更新失敗：${e.message}`, 'error');
  } finally {
    setLoading('btn-fx-refresh', false);
  }
}

async function refreshFxOne(pair) {
  try {
    const result = await fxApi(`/api/fx/refresh/${pair}`, { method: 'POST' });
    if (!result.ok) { toast(`更新失敗：${result.error}`, 'error'); return; }
    toast(`${pair} 已更新為 ${fxRate(result.rate)}${result.source === 'cross' ? '（交叉匯率）' : ''}。`, 'success');
    await loadFxTab();
  } catch (e) {
    toast(`更新失敗：${e.message}`, 'error');
  }
}

function toggleFxEditor(pair) {
  const el = document.getElementById(`fx-editor-${pair.replace('/', '-')}`);
  if (el) el.hidden = !el.hidden;
}

async function saveFxSettings(pair) {
  const id = pair.replace('/', '-');
  const num = elId => {
    const value = parseFloat(document.getElementById(elId).value);
    return Number.isFinite(value) ? value : 0;   // 0 = 後端解讀為「關掉這個條件」
  };
  try {
    await fxApi(`/api/fx/tracked/${pair}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        target_rate: num(`fx-t-${id}`),
        budget_amount: num(`fx-b-${id}`),
        on_cheap_pct: num(`fx-c-${id}`),
        on_drop_pct: num(`fx-d-${id}`),
        max_per_day: parseInt(document.getElementById(`fx-m-${id}`).value, 10) || 0,
        paused: document.getElementById(`fx-p-${id}`).value === '1',
      }),
    });
    toast(`${pair} 設定已儲存。`, 'success');
    await loadFxTab();
  } catch (e) {
    toast(`儲存失敗：${e.message}`, 'error');
  }
}

async function removeFxCurrency(pair) {
  // 歷史留著：移除的是追蹤，不是這組貨幣曾經發生過的事。加回來時分布還在。
  if (!confirm(`取消追蹤 ${pair}？（歷史紀錄會保留，之後加回來分布還在）`)) return;
  try {
    await fxApi(`/api/fx/tracked/${pair}`, { method: 'DELETE' });
    toast(`已取消追蹤 ${pair}。`, 'success');
    await loadFxTab();
  } catch (e) {
    toast(`移除失敗：${e.message}`, 'error');
  }
}

async function loadFxBoard() {
  const host = document.getElementById('fx-board');
  if (!host) return;
  try {
    const data = await fxApi('/api/fx/board');
    const tracked = new Set(FX_STATE.items.map(i => i.pair));
    const crossCount = data.rows.filter(r => r.source === 'cross').length;
    host.innerHTML = data.rows.map(row => `
      <div class="fx-board-row">
        <span class="fx-board-code">${row.flag} ${row.base}</span>
        <span class="fx-board-label">${escapeHtml(row.label)}</span>
        <span class="fx-board-rate ${row.source === 'cross' ? 'is-cross' : ''}">${fxRateCompact(row.rate)}</span>
        ${tracked.has(row.pair)
          ? '<span class="fx-board-tracked">追蹤中</span>'
          : `<button class="btn btn-ghost btn-sm" onclick="quickTrackFx('${row.base}','${data.quote}')">追蹤</button>`}
      </div>`).join('')
      // 兩種來源同時出現在一張表上時要說清楚：1% 的差距在這件事上不是誤差。
      + (crossCount
        ? `<div class="fx-board-note">灰色的 ${crossCount} 筆來自每日 ${escapeHtml(data.quote)} 牌價，`
          + '與市場收盤價可能有 1% 內的差異；加入追蹤後就會換成市場報價與歷史分布。</div>'
        : '');
  } catch (e) {
    host.innerHTML = `<div class="notice error">牌價載入失敗：${escapeHtml(e.message)}</div>`;
  }
}

async function quickTrackFx(base, quote) {
  try {
    const created = await fxApi('/api/fx/tracked', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ base, quote }),
    });
    const filled = created.backfill || {};
    toast(filled.ok ? `已加入 ${base}/${quote}，回填 ${filled.created} 天歷史。`
                    : `已加入 ${base}/${quote}（歷史回填失敗）。`,
          filled.ok ? 'success' : 'warn');
    await loadFxTab();
  } catch (e) {
    toast(`加入失敗：${e.message}`, 'error');
  }
}

let _fxConvertTimer = null;

function runFxConvert() {
  clearTimeout(_fxConvertTimer);
  _fxConvertTimer = setTimeout(doFxConvert, 250);
}

async function doFxConvert() {
  const host = document.getElementById('fx-convert-result');
  if (!host) return;
  const amount = parseFloat(document.getElementById('fx-conv-amount').value);
  const from = document.getElementById('fx-conv-from').value;
  const to = document.getElementById('fx-conv-to').value;
  if (!Number.isFinite(amount) || !from || !to) { host.innerHTML = ''; return; }
  try {
    const data = await fxApi(`/api/fx/convert?amount=${amount}&from=${from}&to=${to}`);
    if (data.rate == null) {
      host.innerHTML = `<div class="notice error">找不到 ${from}/${to} 的匯率。</div>`;
      return;
    }
    const a = data.analysis;
    const positionLine = a && a.percentile != null
      ? `<div class="fx-conv-note">這個匯率比近一年 ${a.cheaper_than_pct.toFixed(0)}% 的日子便宜（${escapeHtml(a.verdict)}）。`
        + (a.budget ? `同樣金額在中位數匯率下是 ${fxMoney(data.converted + a.budget.vs_median, to)}，`
           + `<b class="${a.budget.vs_median >= 0 ? 'fx-good' : 'fx-bad'}">現在${a.budget.vs_median >= 0 ? '省' : '多花'} ${fxMoney(a.budget.vs_median, to)}</b>。` : '')
        + '</div>'
      : `<div class="fx-conv-note">這組貨幣還沒有歷史紀錄，只能給當下的數字 —— 加入追蹤後就會有分布可以比。</div>`;
    host.innerHTML = `
      <div class="fx-conv-main">${amount.toLocaleString()} ${from}
        = <b>${fxMoney(data.converted, to)}</b>
        <span class="fx-conv-rate">＠ ${fxRate(data.rate)}${data.rate_date ? '・' + data.rate_date : ''}
        ${data.source === 'cross' ? '・交叉匯率' : ''}</span></div>
      ${positionLine}`;
  } catch (e) {
    host.innerHTML = `<div class="notice error">換算失敗：${escapeHtml(e.message)}</div>`;
  }
}

/* ---- 完整走勢視窗 ----
 *
 * 卡片上那條 64px 的線只夠回答「大概往哪走」。要看「哪一天到底多少、目標線離現在
 * 多遠、換一個區間看起來還一樣嗎」，需要座標軸、可切換的區間，和逐日清單 —— 也就
 * 是機票 #track-detail 已經證明過的那一套，這裡沿用同一個外框與樣式，只換內容。
 */

const FX_DETAIL_RANGES = [
  { days: 30, label: '30 天' },
  { days: 90, label: '90 天' },
  { days: 365, label: '1 年' },
  { days: 3650, label: '全部' },
];

let _fxDetail = { pair: null, days: 365, rows: [] };
let _fxDetailChart = null;

async function openFxDetail(pair, days) {
  const item = FX_STATE.items.find(row => row.pair === pair);
  if (!item) { toast(`找不到 ${pair} 的追蹤資料。`, 'error'); return; }
  _fxDetail.pair = pair;
  _fxDetail.days = days || _fxDetail.days || 365;

  const backdrop = document.getElementById('fx-detail-backdrop');
  backdrop.classList.add('open');
  backdrop.setAttribute('aria-hidden', 'false');
  document.querySelector('#fx-detail .cal-popup-close')?.focus();

  document.getElementById('fx-detail-title').textContent =
    `${item.flag} ${item.base} → ${item.quote}　${item.label || ''}`;
  document.getElementById('fx-detail-sub').textContent = '載入中…';
  renderFxDetailRanges();

  try {
    const data = await fxApi(`/api/fx/history/${pair}?days=${_fxDetail.days}`);
    _fxDetail.rows = data.points || [];
    renderFxDetail(item);
  } catch (e) {
    document.getElementById('fx-detail-sub').textContent = `載入失敗：${e.message}`;
  }
}

function renderFxDetailRanges() {
  const host = document.getElementById('fx-detail-ranges');
  if (!host) return;
  host.innerHTML = FX_DETAIL_RANGES.map(range => `
    <button class="btn btn-ghost btn-sm ${range.days === _fxDetail.days ? 'active-view' : ''}"
            onclick="openFxDetail('${_fxDetail.pair}', ${range.days})">${range.label}</button>`).join('');
}

function renderFxDetail(item) {
  const rows = _fxDetail.rows;
  const a = item.analysis || {};
  const sub = document.getElementById('fx-detail-sub');
  if (!rows.length) {
    sub.textContent = '這個區間沒有任何紀錄。';
    document.getElementById('fx-detail-summary').textContent = '';
    document.getElementById('fx-detail-stats').innerHTML = '';
    document.getElementById('fx-detail-table').innerHTML = '';
    if (_fxDetailChart) { _fxDetailChart.destroy(); _fxDetailChart = null; }
    return;
  }

  const values = rows.map(r => r.rate);
  const low = Math.min(...values);
  const high = Math.max(...values);
  const sorted = [...values].sort((x, y) => x - y);
  const median = sorted.length % 2
    ? sorted[(sorted.length - 1) / 2]
    : (sorted[sorted.length / 2 - 1] + sorted[sorted.length / 2]) / 2;
  const current = values[values.length - 1];
  const lowRow = rows[values.indexOf(low)];
  const highRow = rows[values.indexOf(high)];
  const first = values[0];
  const sinceFirst = ((current - first) / first) * 100;

  sub.textContent = `${rows.length} 個報價日 · ${rows[0].date} 起 · `
    + `現價 ${fxRate(current)}（${rows[rows.length - 1].date}${
      rows[rows.length - 1].source === 'cross' ? '・交叉匯率' : ''}）`;
  document.getElementById('fx-detail-summary').textContent = a.summary || '';

  const target = item.target_rate;
  document.getElementById('fx-detail-stats').innerHTML = `
    <div class="track-detail-stat">
      <span class="track-detail-k">現價</span>
      <span class="track-detail-v">${fxRateCompact(current)}</span>
      <span class="track-detail-sub2">${escapeHtml(a.verdict || '')}</span>
    </div>
    <div class="track-detail-stat">
      <span class="track-detail-k">區間最低</span>
      <span class="track-detail-v">${fxRateCompact(low)}</span>
      <span class="track-detail-sub2">${lowRow.date}</span>
    </div>
    <div class="track-detail-stat">
      <span class="track-detail-k">區間最高</span>
      <span class="track-detail-v">${fxRateCompact(high)}</span>
      <span class="track-detail-sub2">${highRow.date}</span>
    </div>
    <div class="track-detail-stat">
      <span class="track-detail-k">中位數</span>
      <span class="track-detail-v">${fxRateCompact(median)}</span>
      <span class="track-detail-sub2 ${current <= median ? 'hist-good' : 'hist-high'}">
        現在${current <= median ? '低於' : '高於'} ${Math.abs((current - median) / median * 100).toFixed(2)}%</span>
    </div>
    <div class="track-detail-stat">
      <span class="track-detail-k">區間內變化</span>
      <span class="track-detail-v ${sinceFirst <= 0 ? 'hist-good' : 'hist-high'}">${fxPct(sinceFirst)}</span>
      <span class="track-detail-sub2">起始 ${fxRateCompact(first)}</span>
    </div>
    ${target ? `
    <div class="track-detail-stat">
      <span class="track-detail-k">目標</span>
      <span class="track-detail-v">${fxRateCompact(target)}</span>
      <span class="track-detail-sub2 ${current <= target ? 'hist-good' : ''}">
        ${current <= target ? '已達標' : `還差 ${((current - target) / target * 100).toFixed(2)}%`}</span>
    </div>` : ''}
    ${item.budget_amount ? `
    <div class="track-detail-stat">
      <span class="track-detail-k">換 ${item.budget_amount.toLocaleString()} ${item.base}</span>
      <span class="track-detail-v">${fxMoney(current * item.budget_amount, item.quote)}</span>
      <span class="track-detail-sub2">最低那天是 ${fxMoney(low * item.budget_amount, item.quote)}</span>
    </div>` : ''}
  `;

  drawFxDetailChart(item, rows, { low, high, median, target });
  renderFxDetailTable(item, rows);
}

function drawFxDetailChart(item, rows, stats) {
  const canvas = document.getElementById('fx-detail-canvas');
  if (!canvas) return;
  if (_fxDetailChart) { _fxDetailChart.destroy(); _fxDetailChart = null; }

  const values = rows.map(r => r.rate);
  const a = item.analysis || {};
  const color = a.action === 'CHEAP' ? themeColor('--green', '#15803D')
    : a.action === 'EXPENSIVE' ? themeColor('--red', '#DC2626')
    : themeColor('--blue', '#2563EB');
  // 上下各留一點空間，最低點與最高點才不會貼在框線上被切掉。
  const span = stats.high - stats.low || stats.high * 0.01;
  const pad = span * 0.12;

  const datasets = [{
    label: item.pair,
    data: values,
    borderColor: color,
    backgroundColor: color + '1F',
    borderWidth: 2,
    fill: true,
    tension: 0.2,
    // 最低與最高那兩天標出來：它們是「這個區間到底走過什麼」的兩個端點。
    pointRadius: values.map(v => (v === stats.low || v === stats.high ? 3.5 : 0)),
    pointBackgroundColor: values.map(v => (v === stats.low
      ? themeColor('--green', '#15803D') : themeColor('--red', '#DC2626'))),
    pointBorderWidth: 0,
    pointHoverRadius: 5,
  }, {
    label: '中位數',
    data: values.map(() => stats.median),
    borderColor: themeColor('--muted', '#64748B'),
    borderWidth: 1,
    borderDash: [5, 5],
    pointRadius: 0,
    fill: false,
  }];
  if (stats.target) {
    datasets.push({
      label: '目標',
      data: values.map(() => stats.target),
      borderColor: themeColor('--gold', '#F97316'),
      borderWidth: 1.5,
      borderDash: [4, 4],
      pointRadius: 0,
      fill: false,
    });
  }

  _fxDetailChart = new Chart(canvas.getContext('2d'), {
    type: 'line',
    data: { labels: rows.map(r => r.date), datasets },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      animation: false,
      interaction: { mode: 'index', intersect: false },
      plugins: {
        legend: { display: false },
        tooltip: {
          displayColors: false,
          filter: ctx => ctx.datasetIndex === 0,
          callbacks: {
            title: ctx => rows[ctx[0].dataIndex].date,
            label: ctx => `1 ${item.base} = ${fxRate(ctx.parsed.y)} ${item.quote}`,
            afterLabel: ctx => {
              const lines = [];
              const prev = ctx.dataIndex > 0 ? rows[ctx.dataIndex - 1].rate : null;
              if (prev) {
                const diff = (ctx.parsed.y - prev) / prev * 100;
                lines.push(diff === 0 ? '與前一個報價日持平' : `較前一日 ${fxPct(diff)}`);
              }
              if (item.budget_amount) {
                lines.push(`換 ${item.budget_amount.toLocaleString()} ${item.base}：`
                  + fxMoney(ctx.parsed.y * item.budget_amount, item.quote));
              }
              if (rows[ctx.dataIndex].source === 'cross') lines.push('來源：交叉匯率');
              return lines;
            },
          },
        },
      },
      scales: {
        x: {
          ticks: { color: themeColor('--muted', '#64748B'), maxRotation: 0, autoSkipPadding: 24 },
          grid: { display: false },
        },
        y: {
          min: stats.low - pad,
          max: stats.high + pad,
          ticks: {
            color: themeColor('--muted', '#64748B'),
            includeBounds: false,
            callback: fxAxisFormatter(span),
          },
          grid: { color: themeColor('--border', '#D8E1EC') },
        },
      },
    },
  });
}

function renderFxDetailTable(item, rows) {
  // 新到舊：要找的通常是「最近怎麼動的」，不是三年前的第一天。
  const recent = [...rows].reverse().slice(0, 60);
  const budget = item.budget_amount;
  const body = recent.map((row, index) => {
    const prev = recent[index + 1];
    const diff = prev ? (row.rate - prev.rate) / prev.rate * 100 : null;
    const tone = diff == null ? '' : (diff < 0 ? 'hist-good' : diff > 0 ? 'hist-high' : '');
    return `<tr>
      <td>${row.date}</td>
      <td>${fxRate(row.rate)}</td>
      <td class="${tone}">${diff == null ? '—' : (diff === 0 ? '持平' : fxPct(diff))}</td>
      ${budget ? `<td>${fxMoney(row.rate * budget, item.quote)}</td>` : ''}
      <td>${row.source === 'cross' ? '交叉匯率' : '市場收盤'}</td>
    </tr>`;
  }).join('');
  document.getElementById('fx-detail-table').innerHTML = `
    <table class="track-day-table">
      <thead><tr>
        <th>日期</th><th>匯率</th><th>較前一日</th>
        ${budget ? `<th>換 ${budget.toLocaleString()} ${item.base}</th>` : ''}
        <th>來源</th>
      </tr></thead>
      <tbody>${body}</tbody>
    </table>
    ${rows.length > recent.length ? `<div class="track-detail-hint">只列出最近 ${recent.length} 個報價日，這個區間共 ${rows.length} 天。</div>` : ''}`;
}

function hideFxDetail() {
  const backdrop = document.getElementById('fx-detail-backdrop');
  if (!backdrop) return;
  backdrop.classList.remove('open');
  backdrop.setAttribute('aria-hidden', 'true');
  if (_fxDetailChart) { _fxDetailChart.destroy(); _fxDetailChart = null; }
}

function isFxDetailOpen() {
  return !!document.getElementById('fx-detail-backdrop')?.classList.contains('open');
}

/* trends.js 也掛了一個 Escape listener（它收機票那兩層）。這裡只在匯率視窗開著時
 * 動手，其餘一律放行，兩個 listener 才不會互相收掉對方的視窗。 */
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && isFxDetailOpen()) hideFxDetail();
});
