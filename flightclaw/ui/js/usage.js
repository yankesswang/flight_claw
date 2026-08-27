/* API 花費 —— 目前只算 LLM（OpenAI）的錢。
 *
 * 這頁存在的理由是一個很具體的問題：帳單會來，但帳單不會告訴你是「你昨晚在 AI
 * 助理裡聊了兩小時」還是「排程每天早上自己跑掉的」。這兩件事該做的處置完全相
 * 反 —— 前者是你自己決定要不要少用，後者是去把排程調鬆一點 —— 但在對帳單上
 * 長得一模一樣。
 *
 * 只算 LLM 是刻意的：token 數是 API 回的、單價是公告價，這是唯一一塊不用估的
 * 錢。Composio / SerpApi 那些單價取決於方案，先不擺上來 —— 一個看起來很精確
 * 的謊比一個標明是估算的數字危險。過濾在後端（vendors=openai），所以總額、
 * 每日、歸戶五張表加總得起來。
 *
 * 版面的順序就是問題的順序：
 *   1. KPI —— 花了多少、照這速度一個月多少、燒了多少 token
 *   2. 每天 —— 錢是平均滴的還是某一天噴的
 *   3. 誰花的（自動跑的跟你按的分開）＋ 用哪個模型
 *   4. 花在哪一趟、明細、單價表（折疊）
 */

let _usageData = null;
let _usageDays = 30;
let _usageBusy = false;

const USAGE_RANGES = [7, 30, 90];

/* 目前只把 LLM 的錢擺上來。要把地圖/住宿的估算加回來，改這裡再把
 * 頁尾那行說明拿掉即可 —— 後端本來就記著所有 vendor 的用量。 */
const USAGE_VENDORS = 'openai';

async function loadUsage() {
  const host = document.getElementById('usage-body');
  if (!host) return;
  if (!_usageData) host.innerHTML = '<div class="skeleton-block"></div>';
  _usageBusy = true;
  try {
    const res = await fetch(`${API}/api/usage/summary?days=${_usageDays}&vendors=${USAGE_VENDORS}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    _usageData = await res.json();
    inlineError('usage-notice', '');
    renderUsage();
  } catch (e) {
    host.innerHTML = '';
    inlineError('usage-notice', `讀取 API 花費失敗：${e.message}`);
  } finally {
    _usageBusy = false;
  }
}

function setUsageRange(days) {
  if (_usageBusy || days === _usageDays) return;
  _usageDays = days;
  _usageData = null;
  loadUsage();
}

/* ---------- 格式 ---------- */

/* 這頁的金額大多是幾分錢。統一 $0.00 會讓一整欄都是 0.00，看不出誰比誰貴；
 * 統一四位小數又會讓 $12 變成 $12.0000。所以小錢多給兩位。 */
function usd(value) {
  const n = Number(value || 0);
  if (n === 0) return '$0';
  if (n < 0.01) return `$${n.toFixed(4)}`;
  if (n < 1) return `$${n.toFixed(3)}`;
  return `$${n.toFixed(2)}`;
}

function usageNum(value) {
  return Number(value || 0).toLocaleString('en-US');
}

/* token 量在 KPI 上要一眼讀得出數量級，1,234,567 讀不出來，1.23M 讀得出來。
 * 明細表裡仍用完整數字 —— 那裡要的是精確。 */
function tok(value) {
  const n = Number(value || 0);
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(n >= 10_000_000 ? 1 : 2)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(n >= 100_000 ? 0 : 1)}k`;
  return String(n);
}

function pct(share) {
  const n = Number(share || 0) * 100;
  if (n > 0 && n < 1) return '<1%';
  return `${Math.round(n)}%`;
}

function usageBar(share, tone = '') {
  const width = Math.max(1, Math.min(100, Number(share || 0) * 100));
  return `<span class="usage-bar"><span class="usage-bar-fill ${tone}" style="width:${width}%"></span></span>`;
}

function usageWhen(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  return d.toLocaleString('zh-TW', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' });
}

/* ---------- 結論＋KPI ---------- */

function usageHero(s) {
  const t = s.totals || {};
  const actors = s.by_actor || [];
  const top = actors[0];
  const automated = actors.filter(a => a.automated).reduce((sum, a) => sum + a.usd, 0);
  const autoShare = t.usd ? automated / t.usd : 0;

  let title;
  if (!t.calls) {
    title = `過去 ${s.days} 天 LLM 沒有花到錢`;
  } else if (top) {
    title = `過去 ${s.days} 天 LLM 花了 ${usd(t.usd)}，最大宗是「${top.label}」`;
  } else {
    title = `過去 ${s.days} 天 LLM 花了 ${usd(t.usd)}`;
  }

  // 「自動跑掉的」是這頁唯一一個會讓人去改設定的數字，所以它排第一行。
  const lines = [];
  if (t.calls && automated > 0) {
    lines.push({
      level: autoShare >= 0.5 ? 'warn' : 'ok',
      text: `其中 ${usd(automated)}（${pct(autoShare)}）是排程自己跑掉的，你沒有按任何東西`,
    });
  } else if (t.calls) {
    lines.push({ level: 'ok', text: '這段期間的花費全部來自你自己的操作，沒有排程在背景燒錢' });
  }
  if (t.failed) {
    lines.push({
      level: 'warn',
      text: `有 ${usageNum(t.failed)} 次呼叫失敗 —— 被限流或出錯的呼叫一樣要付錢`,
    });
  }
  const unknown = actors.find(a => a.actor === 'unknown');
  if (unknown && unknown.usd > 0) {
    lines.push({
      level: 'ok',
      text: `${usd(unknown.usd)} 沒有歸戶（多半是歸戶功能上線前的舊紀錄）`,
    });
  }
  for (const gap of s.unpriced || []) {
    lines.push({
      level: 'warn',
      text: `${gap.label} 有 ${usageNum(gap.calls)} 次呼叫沒有定價（${(gap.models || []).join('、') || '未知模型'}），計 0 沒算進總額`,
    });
  }

  const level = lines.some(l => l.level === 'warn') ? 'warn' : 'ok';
  const glyph = level === 'ok' ? '✓' : '!';
  const ranges = USAGE_RANGES.map(d =>
    `<button class="btn btn-sm ${d === _usageDays ? 'btn-primary' : 'btn-ghost'}"
             onclick="setUsageRange(${d})">${d} 天</button>`).join('');

  return `<section class="status-verdict ${level}">
    <div class="status-verdict-head">
      <span class="status-verdict-glyph">${glyph}</span>
      <div class="status-verdict-copy">
        <h2>${escapeHtml(title)}</h2>
        <p>只計 LLM（OpenAI）。地圖、住宿等其他 API 的呼叫仍有記錄，但暫不計價。</p>
      </div>
      <div class="usage-ranges">${ranges}</div>
    </div>
    ${lines.length ? `<ul class="status-issues">${lines.map(l => `
      <li class="status-issue">
        <span class="status-issue-mark ${l.level}"></span>
        <span class="status-issue-text">${escapeHtml(l.text)}</span>
      </li>`).join('')}</ul>` : ''}
  </section>`;
}

function usageKpis(s) {
  const t = s.totals || {};
  const spentDays = (s.daily || []).filter(d => d.usd > 0).length;
  const tokens = (t.input_tokens || 0) + (t.output_tokens || 0);
  const perCall = t.calls ? t.usd / t.calls : 0;

  const tiles = [
    {
      label: `${s.days} 天總花費`,
      value: usd(t.usd),
      sub: t.calls
        ? `${usageNum(t.calls)} 次呼叫 · 平均一次 ${usd(perCall)}`
        : '沒有任何付費呼叫',
      accent: true,
    },
    {
      label: '平均每天',
      value: usd(t.per_day),
      sub: `${s.days} 天裡 ${spentDays} 天真的有花到錢`,
    },
    {
      label: '照這速度一個月',
      value: usd(t.projected_month),
      sub: '用這段期間的日均推估',
    },
    {
      label: 'Tokens',
      value: tok(tokens),
      sub: `輸入 ${tok(t.input_tokens)} · 輸出 ${tok(t.output_tokens)}`,
    },
  ];

  return `<div class="usage-kpis">${tiles.map(k => `
    <div class="usage-kpi ${k.accent ? 'accent' : ''}">
      <div class="usage-kpi-label">${escapeHtml(k.label)}</div>
      <div class="usage-kpi-value">${escapeHtml(k.value)}</div>
      <div class="usage-kpi-sub">${escapeHtml(k.sub)}</div>
    </div>`).join('')}</div>`;
}

/* ---------- 每天 ---------- */

/* 後端只回有花錢的日子。直接畫那幾根會得到一張說謊的圖：三天有花費就變成三塊
 * 佔滿整個寬度的色塊，看起來像「天天都在燒錢」。所以這裡把整個查詢區間補滿，
 * 沒花錢的日子畫成空的 —— 空白本身就是資訊。 */
function usageDailySeries(s) {
  const byDate = Object.fromEntries((s.daily || []).map(d => [d.date, d]));
  const out = [];
  // 起點跟後端的 since 對齊（now - days），這樣軸上的兩個日期跟總額講的是同一段。
  const start = Date.now() - (s.days - 1) * 86400000;
  for (let i = 0; i < s.days; i += 1) {
    const iso = new Date(start + i * 86400000).toISOString().slice(0, 10);
    out.push(byDate[iso] || { date: iso, usd: 0, calls: 0 });
  }
  return out;
}

function usageDailyCard(s) {
  const t = s.totals || {};
  if (!t.calls) return '';
  const series = usageDailySeries(s);
  const peakDay = series.reduce((best, d) => (d.usd > best.usd ? d : best), series[0]);
  const peak = Math.max(peakDay.usd, 0.000001);
  const avgPct = Math.min(99, Math.round(((t.per_day || 0) / peak) * 100));

  const bars = series.map(d => {
    // 有花錢的日子至少 2%，否則一天幾分錢會被畫成完全看不見的一條線；
    // 沒花錢的日子則必須是 0，不能給它一個象徵性的高度。
    const height = d.usd > 0 ? Math.max(2, Math.round((d.usd / peak) * 100)) : 0;
    const title = d.usd > 0
      ? `${d.date}：${usd(d.usd)}（${usageNum(d.calls)} 次）`
      : `${d.date}：沒有花費`;
    return `<span class="usage-day ${d === peakDay && d.usd > 0 ? 'peak' : ''}" title="${escapeHtml(title)}">
      ${height ? `<span class="usage-day-fill" style="height:${height}%"></span>` : ''}
    </span>`;
  }).join('');

  const spent = series.filter(d => d.usd > 0).length;
  return `<section class="status-card usage-card-wide">
    <div class="usage-chart-head">
      <h3>每天花多少</h3>
      <div class="usage-chart-legend">
        <span><i class="usage-dot peak"></i>峰值 ${peakDay.date.slice(5)} · ${usd(peakDay.usd)}</span>
        <span><i class="usage-dash"></i>日均 ${usd(t.per_day)}</span>
      </div>
    </div>
    <p class="usage-card-copy">${s.days} 天裡有 ${spent} 天真的花到錢，空的日子就是沒花。一根特別高的通常是那天排了一次行程或聊得特別久。</p>
    <div class="usage-days">
      ${avgPct > 0 ? `<span class="usage-avg-line" style="bottom:${avgPct}%"></span>` : ''}
      ${bars}
    </div>
    <div class="usage-days-axis"><span>${escapeHtml(series[0].date)}</span><span>${escapeHtml(series[series.length - 1].date)}</span></div>
  </section>`;
}

/* ---------- 誰花的 ---------- */

function usageActorCard(s) {
  const actors = s.by_actor || [];
  if (!actors.length) {
    return `<section class="status-card">
      <h3>誰花的</h3>
      <div class="status-line muted-cell">這段期間沒有紀錄。</div>
    </section>`;
  }

  const rows = actors.map(a => {
    const tokens = (a.input_tokens || 0) + (a.output_tokens || 0);
    const notes = [`${usageNum(a.calls)} 次`, `${tok(tokens)} tokens`];
    if (a.failed) notes.push(`<span class="bad-text">${usageNum(a.failed)} 次失敗</span>`);
    return `<div class="usage-rank-row">
      <div class="usage-rank-head">
        <b>${escapeHtml(a.label)}</b>
        ${a.automated ? '<span class="chip usage-auto">排程自動</span>' : ''}
        <span class="usage-rank-amount">${usd(a.usd)}<i>${pct(a.share)}</i></span>
      </div>
      ${usageBar(a.share, a.automated ? 'auto' : '')}
      <div class="usage-rank-sub">${notes.join(' · ')}</div>
    </div>`;
  }).join('');

  return `<section class="status-card">
    <h3>誰花的</h3>
    <p class="usage-card-copy">金色長條是排程自己跑的，藍色是你按出來的 —— 想省錢，先看金色。</p>
    ${rows}
  </section>`;
}

/* ---------- 用哪個模型 ---------- */

function usageModelCard(s) {
  const models = s.by_model || [];
  if (!models.length) return '';
  const grand = (s.totals || {}).usd || 0;
  const llmPricing = ((s.pricing || {}).llm) || {};

  const rows = models.map(m => {
    const share = grand ? m.usd / grand : 0;
    const price = llmPricing[m.model];
    const priceNote = price
      ? `$${price.input}／$${price.output} per 1M`
      : '<span class="bad-text">無定價，計 0</span>';
    return `<div class="usage-rank-row">
      <div class="usage-rank-head">
        <b class="mono">${escapeHtml(m.model)}</b>
        <span class="usage-rank-amount">${usd(m.usd)}<i>${pct(share)}</i></span>
      </div>
      ${usageBar(share, 'model')}
      <div class="usage-rank-sub">${usageNum(m.calls)} 次 · ${tok(m.input_tokens)}→${tok(m.output_tokens)} tokens · ${priceNote}</div>
    </div>`;
  }).join('');

  return `<section class="status-card">
    <h3>用哪個模型</h3>
    <p class="usage-card-copy">同樣一句話，貴的模型跟便宜的差 20 倍。這裡看得出錢是不是花在刀口上。</p>
    ${rows}
  </section>`;
}

/* ---------- 花在哪一趟 ---------- */

function usageSubjectCard(s) {
  const subjects = s.by_subject || [];
  if (!subjects.length) return '';
  return `<section class="status-card usage-card-wide">
    <h3>花在哪一趟／哪個對話</h3>
    <p class="usage-card-copy">「這趟京都排了三次，到底花了多少」——就是這張表。</p>
    <table class="mini-table">
      <thead><tr><th>對象</th><th>來自</th><th>金額</th><th>次數</th></tr></thead>
      <tbody>${subjects.map(row => `<tr>
        <td class="mono">${escapeHtml(row.subject)}</td>
        <td class="muted-cell">${escapeHtml(row.label)}</td>
        <td class="mono">${usd(row.usd)}</td>
        <td class="mono">${usageNum(row.calls)}</td>
      </tr>`).join('')}</tbody>
    </table>
  </section>`;
}

/* ---------- 明細與算式 ---------- */

function usageRecentCard(s) {
  const rows = s.recent || [];
  if (!rows.length) return '';
  return `<details class="usage-fold">
    <summary>最近 ${usageNum(rows.length)} 筆明細</summary>
    <table class="mini-table usage-recent">
      <thead><tr><th>時間</th><th>誰</th><th>模型</th><th>tokens 入→出</th><th>金額</th></tr></thead>
      <tbody>${rows.map(r => `<tr class="${r.ok ? '' : 'usage-failed'}">
        <td class="mono muted-cell">${usageWhen(r.at)}</td>
        <td>${escapeHtml(r.actor_label)}${r.subject ? `<i class="usage-subject-tag">${escapeHtml(r.subject)}</i>` : ''}</td>
        <td class="mono">${escapeHtml(r.model || r.operation)}${r.ok ? '' : ' <span class="chip bad">失敗</span>'}</td>
        <td class="mono muted-cell">${usageNum(r.input_tokens)}→${usageNum(r.output_tokens)}</td>
        <td class="mono">${usd(r.usd)}</td>
      </tr>`).join('')}</tbody>
    </table>
  </details>`;
}

function usagePricingCard(s) {
  const llm = ((s.pricing || {}).llm) || {};
  return `<details class="usage-fold">
    <summary>這些數字是怎麼算出來的</summary>
    <div class="usage-note usage-note-lead">
      這頁沒有一塊錢是從帳單抄來的，全部是「token 數 × 公告單價」。token 數是
      OpenAI API 回的，所以這是整個系統裡最準的一本帳。單價改了會回溯重算整段
      歷史 —— 要改就改 <span class="mono">usage.py</span> 的
      <span class="mono">LLM_PRICING</span>，不開放從畫面改。
      地圖（Composio）、住宿（SerpApi／Amadeus）的呼叫仍逐筆記著用量，
      只是單價取決於方案、估不準，所以暫時不擺上來。
    </div>
    <table class="mini-table usage-llm-price">
      <thead><tr><th>模型</th><th>輸入／1M tokens</th><th>輸出／1M tokens</th></tr></thead>
      <tbody>${Object.entries(llm).map(([model, p]) => `<tr>
        <td class="mono">${escapeHtml(model)}</td>
        <td class="mono">$${p.input}</td>
        <td class="mono">$${p.output}</td>
      </tr>`).join('')}</tbody>
    </table>
  </details>`;
}

/* ---------- 組裝 ---------- */

function renderUsage() {
  const s = _usageData;
  const host = document.getElementById('usage-body');
  if (!host || !s) return;
  host.innerHTML = `
    ${usageHero(s)}
    ${usageKpis(s)}
    <div class="status-grid usage-grid">
      ${usageDailyCard(s)}
      ${usageActorCard(s)}
      ${usageModelCard(s)}
      ${usageSubjectCard(s)}
    </div>
    ${usageRecentCard(s)}
    ${usagePricingCard(s)}
  `;
}

/* ---------- 接進既有的分頁機制 ----------
 *
 * 跟 plan.js 同一招，理由也一樣：boot.js 的 TAB_SECTIONS 是寫死的，而那個檔案
 * 正在被別人動。這裡自己註冊，boot.js 一行都不用改。這個檔案排在 boot.js 之後
 * 載入，所以 activateTab 那時已經是全域函式。
 */
function installUsageNav() {
  if (typeof TAB_SECTIONS !== 'undefined' && !TAB_SECTIONS.includes('usage')) {
    TAB_SECTIONS.push('usage');
  }
  if (typeof activateTab !== 'function' || activateTab._usageWrapped) return;
  const original = activateTab;
  const wrapped = function (name, options) {
    original(name, options);
    if (options && options.silent) return;
    // 不輪詢。這頁看的是累積花費，不是即時狀態 —— 每 30 秒重掃一次整張表，
    // 只為了看一個幾小時才會動的數字，是拿伺服器成本去省一次點擊。
    if (name === 'usage') loadUsage();
  };
  wrapped._usageWrapped = true;
  window.activateTab = wrapped;
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', installUsageNav);
} else {
  installUsageNav();
}
