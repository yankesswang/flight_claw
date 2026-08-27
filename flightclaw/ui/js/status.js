/* 系統狀態 — 用人話回答「現在有沒有事要我處理」。
 *
 * 這頁原本是五張工程儀表板：排程表、來源成功率、24 小時限流計數、schema
 * 版本、job queue。數字都對，但要先知道系統怎麼跑才看得懂，於是「昨晚的
 * 掃描跑完了嗎」還是得自己從表格裡推。
 *
 * 現在預設先給一句結論（有沒有事要處理 → 是哪幾件 → 按鈕在旁邊），下面
 * 的卡片講「每天自動做的事」「抓價格順不順」「你的資料還在不在」。原本
 * 那些數字一個都沒刪，收進「技術細節」——debug 的時候一鍵打開。
 */

let _statusData = null;
let _statusTimer = null;

const STATUS_TECH_KEY = 'flightclaw.status.tech';
let _statusTech = false;
try { _statusTech = localStorage.getItem(STATUS_TECH_KEY) === '1'; } catch (_) {}

function toggleStatusTech() {
  _statusTech = !_statusTech;
  try { localStorage.setItem(STATUS_TECH_KEY, _statusTech ? '1' : '0'); } catch (_) {}
  renderStatus();
}

async function loadStatus() {
  const host = document.getElementById('status-body');
  if (!host) return;
  if (!_statusData) host.innerHTML = '<div class="skeleton-block"></div>';
  try {
    const res = await fetch(`${API}/api/system/status`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    _statusData = await res.json();
    renderStatus();
  } catch (e) {
    host.innerHTML = '';
    inlineError('status-notice', `讀取系統狀態失敗：${e.message}`);
  }
}

function startStatusPolling() {
  stopStatusPolling();
  // Slow poll: this page is a dashboard, not a live console, and every refresh
  // is a full scan of job_runs plus a filesystem walk of the backup directory.
  _statusTimer = setInterval(loadStatus, 30000);
}

function stopStatusPolling() {
  if (_statusTimer) { clearInterval(_statusTimer); _statusTimer = null; }
}

/* ---------- 講人話的對照表 ---------- */

/* 後端的 label（「每日追蹤刷新」「全年掃描」）說的是這支程式在做什麼；
 * 這裡說的是它替使用者做了什麼，以及為什麼要做。 */
const SCHEDULE_PLAIN = {
  daily_check:  { name: '重新查一次你在追蹤的機票', why: '有降價就發通知給你', unit: '條航線' },
  rolling_scan: { name: '把整年的出發日掃一遍',     why: '挖出你還沒追蹤、但便宜的日子', unit: '條航線' },
  stay_scan:    { name: '查一次住宿價格',           why: '看有沒有可以改訂的便宜房間', unit: '間住宿' },
  backup:       { name: '把資料備份起來',           why: '電腦出事的時候資料還在', unit: null },
};

const SOURCE_PLAIN = {
  google_flights: 'Google 機票',
  hotellook: 'Hotellook 訂房',
  amadeus: 'Amadeus 訂房',
  demo: '示範資料',
};

/* source_health 的分類標籤（「被限流 (429)」「疑似軟限流（連續空回應）」）
 * 對照的是 HTTP 現象；使用者要知道的是「這是誰的問題、會不會自己好」。 */
const CATEGORY_PLAIN = {
  ok: '正常',
  rate_limited: '查太密集被擋下來',
  soft_blocked: '一直回空的，八成也是被擋',
  connection: '連不上對方網站',
  no_flights: '那天沒有班機',
  not_on_sale: '票還沒開賣',
  invalid_price: '回來的價格不合理',
  error: '不明錯誤',
};

const JOB_KIND_PLAIN = {
  refresh_all: '刷新所有追蹤中的價格',
  refresh_board: '刷新一個看板',
  refresh_flight: '刷新單一航線',
  retry_failed: '重跑上次沒查到的',
  refresh_stays: '刷新住宿價格',
};

const JOB_STATUS_PLAIN = {
  queued: '排隊中', running: '進行中', done: '完成',
  error: '失敗', cancelled: '已取消', canceled: '已取消',
};

/* record_run.py 寫進去的是 ok | partial | failed，不是 error。 */
function runOk(run) {
  return run.status === 'ok' || run.status === 'partial';
}

function schedulePlain(entry) {
  return SCHEDULE_PLAIN[entry.kind] || { name: entry.label, why: '', unit: '項' };
}

function sourceLabel(name) {
  return SOURCE_PLAIN[name] || name;
}

function categoryLabel(src) {
  return CATEGORY_PLAIN[src.last_category] || src.last_category_label || src.last_category || '';
}

/* ---------- 格式 ---------- */

function dot(ok, warn = false) {
  const cls = ok ? 'ok' : (warn ? 'warn' : 'bad');
  return `<span class="status-dot ${cls}"></span>`;
}

function relTime(iso) {
  if (!iso) return '從未';
  const seconds = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 1000));
  if (seconds < 90) return '剛剛';
  if (seconds < 3600) return `${Math.round(seconds / 60)} 分鐘前`;
  if (seconds < 172800) return `${Math.round(seconds / 3600)} 小時前`;
  return `${Math.round(seconds / 86400)} 天前`;
}

function absTime(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  return d.toLocaleString('zh-TW', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' });
}

/* 「昨天 04:31」比「17 小時前」好讀，因為排程本來就是綁在時間點上的：
 * 使用者要對照的是「今天早上那次跑了沒」，不是經過了多久。 */
function whenLabel(iso) {
  if (!iso) return '還沒跑過';
  const d = new Date(iso);
  const now = new Date();
  const midnight = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const days = Math.round((midnight(now) - midnight(d)) / 86400000);
  const hm = `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
  if (days === 0) return `今天 ${hm}`;
  if (days === 1) return `昨天 ${hm}`;
  if (days === -1) return `明天 ${hm}`;
  return `${d.getMonth() + 1}/${d.getDate()} ${hm}`;
}

function bytes(n) {
  if (!n) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB'];
  let i = 0;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i += 1; }
  return `${n.toFixed(i ? 1 : 0)} ${units[i]}`;
}

function duration(seconds) {
  // Rows written before the record_run.py timezone fix have finished < started.
  if (seconds == null || seconds < 0) return '—';
  if (seconds < 90) return `${seconds} 秒`;
  if (seconds < 5400) return `${Math.round(seconds / 60)} 分鐘`;
  return `${(seconds / 3600).toFixed(1)} 小時`;
}

function tech(html) {
  return _statusTech ? `<div class="status-tech">${html}</div>` : '';
}

/* ---------- 結論 ---------- */

/* 每一項都是「使用者看得懂的一句話」＋「如果按得下去，按鈕在旁邊」。
 * 沒有按鈕的項目（排程沒跑、資料庫要升級）不假裝可以在這裡修好。 */
function statusIssues(s) {
  const out = [];

  for (const entry of s.schedules || []) {
    const plain = schedulePlain(entry);
    const run = entry.last_run;
    if (!run) {
      out.push({ level: 'warn', text: `「${plain.name}」還沒跑過` });
    } else if (entry.overdue) {
      out.push({ level: 'bad', text: `「${plain.name}」超過一天沒跑了，排程可能沒在運作` });
    } else if (!runOk(run)) {
      out.push({ level: 'bad', text: `「${plain.name}」上次跑到一半就停了` });
    }
  }

  const failed = s.failed_items || [];
  if (failed.length) {
    out.push({
      level: 'warn',
      text: `有 ${failed.length} 條航線上次沒查到價格`,
      actions: [
        { label: '重跑', primary: true, onclick: 'retryFailedItems()' },
        { label: '看是哪幾條', onclick: 'showFailedItems()' },
      ],
    });
  }

  for (const src of s.sources || []) {
    if (src.paused) {
      out.push({
        level: 'warn',
        text: `${sourceLabel(src.name)}${categoryLabel(src) ? `${categoryLabel(src)}，` : ''}先暫停一下再試`,
        actions: [{ label: '立刻重試', onclick: `resetSource('${escapeHtml(src.name)}')` }],
      });
    }
  }

  const fx = s.fx || {};
  if (fx.stale) {
    out.push({
      level: 'warn',
      text: '匯率不是最新的，換算成台幣會有一點誤差',
      actions: [{ label: '重新取得', onclick: 'refreshFx()' }],
    });
  }

  const t = s.telegram || {};
  if (!t.configured) {
    out.push({ level: 'warn', text: '還沒接上 Telegram，降價的時候不會主動通知你' });
  } else if (!t.healthy) {
    out.push({ level: 'bad', text: `Telegram 通知最近有 ${t.failed} 則送不出去` });
  }

  const b = s.backup || {};
  if (!b.healthy) {
    out.push({
      level: b.count ? 'warn' : 'bad',
      text: b.count ? '超過一天沒有備份了' : '還沒有任何備份',
      actions: [{ label: '現在備份', primary: true, onclick: 'runBackupNow()' }],
    });
  }

  if ((s.database?.pending_migrations || []).length) {
    out.push({ level: 'bad', text: '資料庫還沒升級到最新版本，重開一次服務就會自動處理' });
  }

  const fresh = s.freshness || {};
  if (fresh.age_seconds != null && fresh.age_seconds > 36 * 3600) {
    out.push({
      level: 'warn',
      text: `畫面上的價格是 ${relTime(fresh.newest_price_at)}抓的，已經不新了`,
      actions: [{ label: '重抓一次', onclick: 'startRefresh()' }],
    });
  }

  return out;
}

function verdictCard(s) {
  const issues = statusIssues(s);
  const broken = issues.some((i) => i.level === 'bad');
  const level = issues.length === 0 ? 'ok' : (broken ? 'bad' : 'warn');
  const glyph = level === 'ok' ? '✓' : (level === 'bad' ? '✕' : '!');
  const title = issues.length === 0
    ? '一切正常，不用做什麼'
    : broken
      ? `有 ${issues.length} 件事要處理`
      : `有 ${issues.length} 件事可以順手處理`;

  const fresh = s.freshness || {};
  const facts = [];
  if (fresh.newest_price_at) facts.push(`價格是 ${relTime(fresh.newest_price_at)}抓的`);
  if (fresh.tracked_routes) facts.push(`追蹤中 ${fresh.tracked_routes} 條航線`);
  const job = s.active_job;
  if (job) facts.push(`正在${JOB_KIND_PLAIN[job.kind] || '執行掃描'}：${job.processed}/${job.total}`);

  const list = issues.map((issue) => {
    const actions = (issue.actions || []).map((a) =>
      `<button class="btn ${a.primary ? 'btn-primary' : 'btn-ghost'} btn-sm" onclick="${a.onclick}">${escapeHtml(a.label)}</button>`
    ).join('');
    return `<li class="status-issue">
      <span class="status-issue-mark ${issue.level}"></span>
      <span class="status-issue-text">${escapeHtml(issue.text)}</span>
      ${actions ? `<span class="status-issue-actions">${actions}</span>` : ''}
    </li>`;
  }).join('');

  return `<section class="status-verdict ${level}">
    <div class="status-verdict-head">
      <span class="status-verdict-glyph">${glyph}</span>
      <div class="status-verdict-copy">
        <h2>${escapeHtml(title)}</h2>
        ${facts.length ? `<p>${escapeHtml(facts.join(' · '))}</p>` : ''}
      </div>
      <button class="btn btn-ghost btn-sm status-tech-toggle" onclick="toggleStatusTech()">
        ${_statusTech ? '收起技術細節' : '技術細節'}
      </button>
    </div>
    ${list ? `<ul class="status-issues">${list}</ul>` : ''}
  </section>`;
}

/* ---------- 卡片 ---------- */

function renderStatus() {
  const s = _statusData;
  inlineError('status-notice', '');
  document.getElementById('status-body').innerHTML =
    verdictCard(s)
    + `<div class="status-grid">${[
        scheduleCard(s),
        sourceCard(s),
        channelCard(s),
        backupCard(s),
        jobsCard(s),
      ].join('')}</div>`;
}

function scheduleResult(entry) {
  const run = entry.last_run;
  if (!run) return '還沒跑過';
  const plain = schedulePlain(entry);
  const when = whenLabel(run.started_at);
  if (!runOk(run) && !run.ok_count) return `${when} 跑到一半就停了`;
  if (!plain.unit) return run.failed_count ? `${when} 沒有成功` : `${when} 做完了`;
  const parts = [`${run.ok_count} ${plain.unit}查到價格`];
  if (run.failed_count) parts.push(`${run.failed_count} ${plain.unit}沒查到`);
  if (run.skipped_count) parts.push(`略過 ${run.skipped_count} ${plain.unit}`);
  return `${when} 跑完 · ${parts.join('、')}`;
}

function scheduleCard(s) {
  const rows = (s.schedules || []).map((entry) => {
    const plain = schedulePlain(entry);
    return `<div class="plain-row">
      <div class="plain-row-head">
        ${dot(entry.healthy, entry.overdue && !!entry.last_run)}
        <b>${escapeHtml(plain.name)}</b>
        <span class="plain-row-when">每天 ${escapeHtml(entry.at)}</span>
      </div>
      <div class="plain-row-sub">${escapeHtml(scheduleResult(entry))}</div>
      <div class="plain-row-why">${escapeHtml(plain.why ? `${plain.why} · ` : '')}下次 ${escapeHtml(whenLabel(entry.next_run_at))}</div>
      ${tech(`<span class="mono">${escapeHtml(entry.kind)}</span> · label「${escapeHtml(entry.label)}」`
        + (entry.last_run
            ? ` · status=${escapeHtml(entry.last_run.status)} · ok=${entry.last_run.ok_count}`
              + ` skipped=${entry.last_run.skipped_count} failed=${entry.last_run.failed_count}`
              + ` rate_limited=${entry.last_run.rate_limited_count}`
              + ` · ${duration(entry.last_run.duration_seconds)}`
              + (entry.last_run.error ? ` · <span class="bad-text">${escapeHtml(entry.last_run.error)}</span>` : '')
            : ' · 尚無 job_runs 記錄')
        + ` · 下次 ${absTime(entry.next_run_at)}`)}
    </div>`;
  }).join('');

  const failed = s.failed_items || [];
  const retry = failed.length
    ? `<div class="status-action">
         <button class="btn btn-primary btn-sm" onclick="retryFailedItems()">重跑沒查到的 ${failed.length} 條</button>
         <button class="btn btn-ghost btn-sm" onclick="showFailedItems()">看清單</button>
       </div>`
    : '';

  return `<article class="status-card">
    <h3>每天自動幫你做的事</h3>
    ${rows || '<div class="status-line muted-cell">沒有排程</div>'}
    ${retry}
  </article>`;
}

function sourceHealthSentence(src) {
  if (src.paused) {
    return `${categoryLabel(src) || '連續失敗'}，暫停到 ${whenLabel(src.paused_until)}`;
  }
  if (src.consecutive_failures) {
    return `連續 ${src.consecutive_failures} 次沒成功（${categoryLabel(src) || '原因不明'}）`;
  }
  if (src.last_ok_at) return `正常，上次成功 ${relTime(src.last_ok_at)}`;
  return '還沒有成功記錄';
}

function sourceCard(s) {
  const rows = (s.sources || []).map((src) => `
    <div class="plain-row">
      <div class="plain-row-head">
        ${dot(src.healthy, src.paused || src.consecutive_failures > 0)}
        <b>${escapeHtml(sourceLabel(src.name))}</b>
        ${src.paused
          ? `<button class="btn btn-ghost btn-sm plain-row-btn" onclick="resetSource('${escapeHtml(src.name)}')">立刻重試</button>`
          : ''}
      </div>
      <div class="plain-row-sub">${escapeHtml(sourceHealthSentence(src))}</div>
      ${tech(`<span class="mono">${escapeHtml(src.name)}</span> · 成功率 ${src.success_rate == null ? '—' : src.success_rate + '%'}`
        + ` (${src.ok_count}/${src.ok_count + src.fail_count}) · 連續失敗 ${src.consecutive_failures}`
        + ` · last_category=${escapeHtml(src.last_category || '—')}`
        + (src.paused_until ? ` · paused_until ${absTime(src.paused_until)}` : '')
        + (src.last_error ? ` · <span class="bad-text">${escapeHtml(src.last_error)}</span>` : ''))}
    </div>`).join('');

  const fx = s.fx || {};
  const fxSentence = {
    live: `匯率是即時的${fx.fetched_at ? `，${relTime(fx.fetched_at)}更新` : ''}`,
    stale: `匯率有點舊了${fx.fetched_at ? `（${relTime(fx.fetched_at)}更新）`: ''}，台幣金額會有一點誤差`,
    fallback: '抓不到即時匯率，先用內建的固定匯率換算',
    none: '還沒抓到匯率',
  }[fx.source] || `匯率來源：${fx.source}`;

  const limited = s.rate_limits || {};
  const limitLine = limited.rate_limited
    ? `<div class="status-line">${dot(false, true)}最近 ${limited.window_hours} 小時被擋了 ${limited.rate_limited} 次 —— 通常是暫時的，過一陣子會自己好</div>`
    : tech(`近 ${limited.window_hours} 小時：限流 ${limited.rate_limited} 次 · 失敗 ${limited.failed} 筆 · ${limited.runs} 次排程`);

  return `<article class="status-card">
    <h3>抓價格順不順</h3>
    ${rows || '<div class="status-line muted-cell">還沒有掃描記錄</div>'}
    <div class="status-line">
      ${dot(!fx.stale)}${escapeHtml(fxSentence)}
      <button class="btn btn-ghost btn-sm" onclick="refreshFx()">重新取得</button>
    </div>
    ${limitLine}
    ${fx.last_error ? tech(`fx 最後錯誤：<span class="bad-text">${escapeHtml(fx.last_error)}</span>`) : ''}
  </article>`;
}

function channelCard(s) {
  const t = s.telegram || {};
  const sentence = !t.configured
    ? '還沒接上 Telegram，所以價格變動不會主動通知你'
    : t.healthy
      ? `Telegram 正常${t.delivered ? `，最近 7 天送出 ${t.delivered} 則` : '，最近 7 天沒有要通知的事'}`
      : `Telegram 最近有 ${t.failed} 則送不出去`;
  return `<article class="status-card">
    <h3>降價通知</h3>
    <div class="status-line">
      ${dot(t.configured && t.healthy, t.configured && !t.healthy)}${escapeHtml(sentence)}
    </div>
    ${t.configured && t.last_ok_at ? `<div class="status-line muted-cell">最後一則成功送出是 ${relTime(t.last_ok_at)}</div>` : ''}
    ${!t.configured ? tech('需要設定環境變數 TELEGRAM_TOKEN 與 TELEGRAM_ADMIN_ID') : ''}
    ${tech(`近 ${t.window_hours} 小時：送出 ${t.delivered} · 失敗 ${t.failed}`
      + (t.last_failure_at ? ` · 最後失敗 ${absTime(t.last_failure_at)}` : '')
      + (t.last_error ? `<br><span class="bad-text">${escapeHtml(t.last_error)}</span>` : ''))}
  </article>`;
}

function backupCard(s) {
  const b = s.backup || {};
  const db = s.database || {};
  const sentence = b.latest
    ? `最新一份備份是 ${whenLabel(b.latest.created_at)}`
    : '還沒有任何備份';
  const keep = b.retention
    ? `舊的會自動清掉，只留最近 ${b.retention.daily} 天、${b.retention.weekly} 週、${b.retention.monthly} 個月各一份`
    : '';
  return `<article class="status-card">
    <h3>你的資料還在不在</h3>
    <div class="status-line">${dot(b.healthy, b.count > 0)}${escapeHtml(sentence)}</div>
    ${b.count ? `<div class="status-line muted-cell">目前存了 ${b.count} 份，共 ${bytes(b.total_bytes)}${keep ? ` · ${escapeHtml(keep)}` : ''}</div>` : ''}
    ${(db.pending_migrations || []).length
      ? `<div class="status-line bad-text">資料庫還沒升級到最新版本，重開一次服務就會自動處理</div>`
      : ''}
    <div class="status-action">
      <button class="btn btn-primary btn-sm" onclick="runBackupNow()">現在備份</button>
      <a class="btn btn-ghost btn-sm" href="${API}/api/backup/export.csv">下載 CSV</a>
      <a class="btn btn-ghost btn-sm" href="${API}/api/backup/export.json">下載 JSON</a>
      <button class="btn btn-ghost btn-sm" onclick="showRestoreHelp()">怎麼還原</button>
    </div>
    ${tech(`備份目錄 <span class="mono">${escapeHtml(b.directory || '—')}</span>`
      + (b.latest ? ` · 最新 ${absTime(b.latest.created_at)}（${bytes(b.latest.size_bytes)}）· 距今 ${b.age_hours}h` : '')
      + `<br>資料庫 <span class="mono">${escapeHtml(db.path || '—')}</span> · ${bytes(db.size_bytes)}`
      + ` (WAL ${bytes(db.wal_bytes)}) · schema v${db.schema_version}`
      + ((db.pending_migrations || []).length
          ? ` · <span class="bad-text">待套用 ${db.pending_migrations.join(', ')}</span>`
          : ' · 無待套用 migration'))}
  </article>`;
}

function jobsCard(s) {
  const jobs = s.recent_jobs || [];
  const rows = jobs.map((job) => {
    const label = JOB_KIND_PLAIN[job.kind] || job.kind;
    const state = JOB_STATUS_PLAIN[job.status] || job.status;
    const progress = job.total ? `${job.done}/${job.total}` : '—';
    return `<div class="plain-row">
      <div class="plain-row-head">
        ${dot(job.status === 'done' && !job.failed, job.status !== 'error')}
        <b>${escapeHtml(label)}</b>
        <span class="plain-row-when">${escapeHtml(relTime(job.created_at))}</span>
      </div>
      <div class="plain-row-sub">${escapeHtml(state)} · 查了 ${escapeHtml(progress)}${job.failed ? `（${job.failed} 條沒查到）` : ''}${job.elapsed_seconds != null ? ` · 花了 ${duration(job.elapsed_seconds)}` : ''}</div>
      ${tech(`<span class="mono">${escapeHtml(job.id)}</span> · kind=${escapeHtml(job.kind)} · status=${escapeHtml(job.status)}`
        + ` · done=${job.done} failed=${job.failed} skipped=${job.skipped} total=${job.total}`
        + ` · 開始 ${absTime(job.started_at)}`
        + (job.error ? `<br><span class="bad-text">${escapeHtml(job.error)}</span>` : ''))}
    </div>`;
  }).join('');

  return `<article class="status-card">
    <h3>你按過的刷新</h3>
    ${rows || '<div class="status-line muted-cell">還沒有手動刷新過</div>'}
    <div class="status-action">
      <button class="btn btn-primary btn-sm" onclick="startRefresh()">重新查一次所有價格</button>
    </div>
  </article>`;
}

/* ---------- 動作 ---------- */

function showFailedItems() {
  const items = _statusData?.failed_items || [];
  const rows = items.map((item) => `
    <tr>
      <td>${escapeHtml(item.route || item.flight_id)}</td>
      <td>${escapeHtml(CATEGORY_PLAIN[item.category] || item.category_label || item.category || '')}</td>
      <td class="muted-cell">${escapeHtml(item.message || '')}</td>
    </tr>`).join('');
  openModal({
    title: `上次沒查到價格的航線（${items.length}）`,
    bodyHtml: `<div class="modal-scroll"><table class="mini-table">
      <thead><tr><th>航線</th><th>原因</th><th>細節</th></tr></thead>
      <tbody>${rows || '<tr><td colspan="3">沒有失敗項目</td></tr>'}</tbody></table></div>`,
    confirmLabel: '重跑',
    cancelLabel: '關閉',
    onConfirm: () => { closeModal(true); retryFailedItems(); },
  });
}

async function resetSource(name) {
  try {
    await fetch(`${API}/api/system/sources/${encodeURIComponent(name)}/reset`, { method: 'POST' });
    toast(`${sourceLabel(name)} 已經可以再試了`, 'success');
    loadStatus();
  } catch (e) {
    toast(`解除失敗：${e.message}`, 'error');
  }
}

async function refreshFx() {
  try {
    const res = await fetch(`${API}/api/system/fx/refresh`, { method: 'POST' });
    const data = await res.json();
    toast(data.stale ? '還是抓不到即時匯率，先維持現有的' : '匯率更新好了', data.stale ? 'warn' : 'success');
    loadStatus();
  } catch (e) {
    toast(`更新匯率失敗：${e.message}`, 'error');
  }
}

async function runBackupNow() {
  toast('備份中…', 'info', { timeout: 2000 });
  try {
    const res = await fetch(`${API}/api/backup`, { method: 'POST' });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    toast(`備份好了（${bytes(data.created.size_bytes)}）`, 'success');
    loadStatus();
  } catch (e) {
    toast(`備份失敗：${e.message}`, 'error');
  }
}

async function showRestoreHelp() {
  let text = '';
  try {
    const res = await fetch(`${API}/api/backup`);
    text = (await res.json()).restore_instructions || '';
  } catch (_) {
    text = '無法讀取還原說明。';
  }
  const pre = document.createElement('pre');
  pre.className = 'restore-help';
  pre.textContent = text;
  openModal({
    title: '怎麼還原備份',
    bodyHtml: pre.outerHTML,
    confirmLabel: '知道了',
    cancelLabel: '關閉',
    onConfirm: () => closeModal(true),
  });
}
