/* Startup: navigation, first paint, and the background work that follows.
 *
 * This used to be scattered — a tab handler near the top of the 8,600-line
 * script, a bootstrap IIFE at the very bottom, and a couple of bare calls in
 * between — which meant load order was an accident of where code happened to
 * sit in the file. Splitting the modules made that fragile, so all of it lives
 * here, last in the load order, where the order is stated rather than implied.
 */

/* Nav buttons address a section (`data-tab`) and may additionally pick a
 * starting scope inside it (`data-scope`). 我的追蹤 and 假期探索 are the same
 * section viewed through different data ranges — separating them in the nav
 * is the whole point of the restructure, but they share the machinery. */
const TAB_SECTIONS = ['radar', 'today', 'deals', 'search', 'stays', 'trends', 'fx', 'status', 'calendar', 'assistant'];

let _activeTab = null;
let _navRequest = 0;

function navButtons() {
  return document.querySelectorAll('header nav button, .header-utils button');
}

function activateTab(name, { scope = null, silent = false } = {}) {
  if (!silent) _navRequest++;
  const target = TAB_SECTIONS.includes(name) ? name : 'today';
  navButtons().forEach(btn => {
    const key = btn.dataset.nav || btn.dataset.tab;
    btn.classList.toggle('active', key === name);
  });
  document.querySelectorAll('main > section').forEach(s => s.classList.remove('visible'));
  const section = document.getElementById('tab-' + target);
  if (section) section.classList.add('visible');

  // Leaving the status page must stop its polling; it is the only view that
  // keeps a timer running.
  if (_activeTab === 'status' && target !== 'status') stopStatusPolling();
  _activeTab = target;

  if (silent) return;
  if (target === 'today' || target === 'deals') loadToday();
  if (target === 'status') { loadStatus(); startStatusPolling(); }
  if (target === 'trends') {
    if (scope) switchTrendScope(scope);
    else loadTrends();
  }
  if (target === 'calendar' && typeof loadHolidayCalendar === 'function') loadHolidayCalendar();
  if (target === 'assistant' && typeof loadAssistant === 'function') loadAssistant();
  if (target === 'stays' && typeof loadStayTab === 'function') loadStayTab();
  if (target === 'fx' && typeof loadFxTab === 'function') loadFxTab();
}

/* 我的追蹤 → the trends section pinned to a tracking board.
 * 假期探索 → the same section pinned to a scan window.
 *
 * They share one section because they share all the machinery (the same four
 * views, the same filters); what differs is which data range is selected. The
 * nav split is the user-facing point — 「我在追什麼」 and 「有什麼可以去」 are
 * different questions and used to be the same unlabelled row of chips. */
const _lastScopeByNav = { tracking: null, explore: null };

async function activateNav(key) {
  if (key !== 'tracking' && key !== 'explore') { activateTab(key); return; }

  const request = ++_navRequest;
  markNav(key);
  activateTab('trends', { silent: true });

  if (key === 'explore' && !scopeOfKind('win')) {
    await loadScanWindows().catch(() => {});
    if (request !== _navRequest) return false;
  }

  // Boards arrive from a separate request; on a cold start the click can beat
  // it, and falling through to "no boards" would be wrong rather than slow.
  if (key === 'tracking' && !scopeOfKind('board')) {
    await loadBoardCounts().catch(() => {});
    if (request !== _navRequest) return false;
    renderScopeItems();
  }

  const remembered = _lastScopeByNav[key];
  const kind = key === 'tracking' ? 'board' : 'win';
  const scope = (remembered && scopeExists(remembered)) ? remembered : scopeOfKind(kind);

  if (!scope) {
    if (key === 'tracking') {
      _trendScope = 'board:';
      document.getElementById('scope-items').textContent = '還沒有機票追蹤清單';
      document.getElementById('tracked-summary').innerHTML = '';
      document.getElementById('tracked-list').innerHTML = '<div class="jp-empty"><h2>先追蹤一條想搭的航線</h2><p>加入日期與目標價格，之後就能在這裡比較變化。</p><button type="button" class="btn btn-primary" data-jp-add-track>新增機票追蹤</button></div>';
      document.getElementById('trend-scan-controls').style.display = 'none';
      document.getElementById('trend-custom-range').style.display = 'none';
      updateBoardSelector();
      return;
    }
    loadTrends();
    return;
  }
  switchTrendScope(scope);
}

/* Remembers where each nav entry was left, so switching 我的追蹤 → 假期探索 →
 * 我的追蹤 returns to the board you were reading rather than the first one. */
function rememberScope(scope) {
  if (!scope) return;
  if (isBoardScope(scope)) _lastScopeByNav.tracking = scope;
  else if (isWindowScope(scope)) _lastScopeByNav.explore = scope;
  // Only restyle the nav when that section is what the user is actually
  // looking at. Startup loads the trends scopes in the background while 今日機會
  // is on screen; without this guard that background work stole the highlight.
  if (_activeTab !== 'trends') return;
  markNav(isBoardScope(scope) ? 'tracking' : 'explore');
}

function markNav(key) {
  navButtons().forEach(btn => {
    btn.classList.toggle('active', (btn.dataset.nav || btn.dataset.tab) === key);
  });
}

function scopeExists(key) {
  return scopeItems().some(item => item.key === key);
}

function scopeOfKind(kind) {
  return scopeItems().find(item => item.kind === kind)?.key || null;
}

function wireNav() {
  navButtons().forEach(btn => {
    btn.addEventListener('click', () => {
      // 群組按鈕（搜尋／假期探索／我的）交給 nav-groups.js：它記得每個群組
      // 上次停在哪個成員。activateGroup 在較晚載入的檔案裡，點擊時已存在。
      if (btn.dataset.group) {
        if (typeof activateGroup === 'function') activateGroup(btn.dataset.group);
        return;
      }
      if (btn.dataset.nav) activateNav(btn.dataset.nav).catch(e => toast(String(e.message || e), 'error'));
      else if (btn.dataset.tab) activateTab(btn.dataset.tab);
    });
  });
}

/* The trends section owns most of the app's data, so its scopes have to be
 * loaded before any nav button can pin one. Everything here is failure-tolerant
 * on purpose: a dead API should leave a usable shell with a visible error, not
 * a blank page. */
async function bootTrends() {
  try {
    await loadScanWindows();
    renderScopeItems();
    const initial = firstAvailableScope();
    if (initial && !_trendScope) switchTrendScope(initial);
    else if (!initial) inlineError('trends-notice', '目前沒有任何掃描窗口，按「管理 → ＋ 新增窗口」開一個。');
  } catch (e) {
    inlineError('trends-notice', `載入資料範圍失敗：${e.message}`);
  }
}

function boot() {
  wireNav();
  activateTab('today');
  if (typeof FlightClawTheme === 'object') {
    FlightClawTheme.bindButton(document.getElementById('btn-theme'));
  }
  // Reattach to a scan already in flight, so a reload mid-refresh picks the
  // progress bar back up instead of looking idle.
  resumeActiveJob();
  // 連假逐日表先暖起來：假期探索的日曆會把國定連假疊在票價上，等票價回來才去
  // 抓假日的話第一眼會是沒有標記的日曆、然後跳一下。這支失敗也不影響任何事。
  if (typeof ensureHolidayDays === 'function') ensureHolidayDays();
  // 住宿設定決定成本切換要不要出現。失敗就當作沒開，票價功能完全不受影響。
  if (typeof loadStayConfig === 'function') {
    loadStayConfig().then(() => renderCostToggle()).catch(() => {});
  }
  bootTrends();
  loadBoardCounts().catch(() => {});
  ensureTrackedIds();
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', boot);
} else {
  boot();
}
