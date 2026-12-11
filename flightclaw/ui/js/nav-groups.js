/* 主導覽群組：11 個入口收斂成 5 個。
 *
 * 每個入口對使用者都是一次「這是什麼」的決策；舊導覽把搜尋機票、搜尋住宿、
 * 我的追蹤、假期探索、旅程、匯率、行事曆、AI 助理全部平鋪在第一層，等於每次
 * 抬頭都要重新讀一遍選單。這裡照「使用者在問什麼」收斂：
 *
 *   今日機會 —— 今天要不要行動（獨立分頁）
 *   搜尋     —— 我要主動查一條（機票／住宿）
 *   假期探索 —— 有什麼假期、去哪便宜（低價探索／連假行事曆）
 *   行程規劃 —— 怎麼安排整趟（獨立分頁，自帶子檢視）
 *   我的     —— 我追的、我訂的、我要換的（追蹤看板／旅程／匯率）
 *
 * 所有 section 與元素 id 都沒動：這個檔案只在 activateTab / markNav 外面各包
 * 一層（plan.js 用過的同一招，boot.js 不必為它改動邏輯），在被打開的 section
 * 頂端畫一條成員切換列，並讓群組按鈕記得你上次停在哪個成員。 */

const NAV_GROUPS = {
  search: {
    members: [
      { key: 'search',   label: '機票' },
      { key: 'stays',    label: '住宿' },
    ],
  },
  explore: {
    members: [
      { key: 'explore',  label: '低價探索', nav: true },
      { key: 'calendar', label: '連假行事曆' },
    ],
  },
  mine: {
    members: [
      { key: 'tracking', label: '追蹤看板', nav: true },
      { key: 'trips',    label: '旅程' },
      { key: 'fx',       label: '匯率' },
    ],
  },
};

/* 成員 key → 它顯示在哪個 section。低價探索與追蹤看板共用 tab-trends
 * （同一套機器，差在 scope；見 boot.js 的 activateNav）。 */
const GROUP_MEMBER_SECTION = {
  search: 'search', stays: 'stays',
  explore: 'trends', calendar: 'calendar',
  tracking: 'trends', trips: 'trips', fx: 'fx',
};

const _groupOfMember = {};
Object.entries(NAV_GROUPS).forEach(([groupKey, def]) => {
  def.members.forEach(m => { _groupOfMember[m.key] = groupKey; });
});

/* 群組按鈕記得上次停在哪個成員；tab-trends 另外記目前是探索還是追蹤，
 * 因為 activateTab('trends') 本身分不出這兩種。 */
const _lastMemberByGroup = {};
let _trendsMember = 'explore';

function activateGroup(groupKey) {
  const def = NAV_GROUPS[groupKey];
  if (!def) return;
  const remembered = _lastMemberByGroup[groupKey];
  const member = def.members.find(m => m.key === remembered) || def.members[0];
  activateGroupMember(member.key);
}

function activateGroupMember(key) {
  const groupKey = _groupOfMember[key];
  if (groupKey) _lastMemberByGroup[groupKey] = key;
  const member = groupKey
    ? NAV_GROUPS[groupKey].members.find(m => m.key === key)
    : null;
  if (member && member.nav) {
    activateNav(key).catch(e => toast(String(e.message || e), 'error'));
  } else {
    activateTab(key);
  }
}

/* 成員切換列，畫在 section 頂端（.page-head 之前）。每次切換整條重畫：
 * 同一時間只有一個 section 可見，留著舊的只會在共用 section 上留下錯的列。 */
function renderGroupSubnav(memberKey) {
  document.querySelectorAll('.group-subnav').forEach(el => el.remove());
  const groupKey = _groupOfMember[memberKey];
  if (!groupKey) return;
  const section = document.getElementById('tab-' + GROUP_MEMBER_SECTION[memberKey]);
  if (!section) return;

  const bar = document.createElement('div');
  bar.className = 'group-subnav';
  bar.setAttribute('role', 'tablist');
  NAV_GROUPS[groupKey].members.forEach(m => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.textContent = m.label;
    btn.setAttribute('role', 'tab');
    btn.setAttribute('aria-selected', m.key === memberKey ? 'true' : 'false');
    if (m.key === memberKey) btn.classList.add('active');
    btn.addEventListener('click', () => {
      if (m.key !== memberKey) activateGroupMember(m.key);
    });
    bar.appendChild(btn);
  });
  const head = section.querySelector(':scope > .page-head');
  if (head) head.insertAdjacentElement('afterend', bar);
  else section.prepend(bar);
}

/* 群組按鈕的高亮。boot.js 的 activateTab 只認 data-tab / data-nav，永遠不會
 * 點亮 data-group 的按鈕，所以亮暗完全由這裡管。 */
function syncGroupNav(memberKey) {
  const groupKey = memberKey ? (_groupOfMember[memberKey] || null) : null;
  document.querySelectorAll('header nav button[data-group]').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.group === groupKey);
  });
  renderGroupSubnav(memberKey);
}

function installGroupNav() {
  if (typeof activateTab !== 'function' || activateTab._groupWrapped) return;

  /* activateTab：一般分頁走這裡。'trends' 分不出探索／追蹤，用 _trendsMember
   * 補上（markNav 的包裝負責更新它，而 activateNav 一定先呼叫 markNav）。 */
  const origTab = window.activateTab;
  const wrappedTab = (name, opts) => {
    origTab(name, opts);
    if (name === 'trends') { syncGroupNav(_trendsMember); return; }
    if (_groupOfMember[name]) {
      _lastMemberByGroup[_groupOfMember[name]] = name;
      syncGroupNav(name);
    } else {
      syncGroupNav(null);
    }
  };
  wrappedTab._groupWrapped = true;
  window.activateTab = wrappedTab;

  /* markNav：boot.js 在 activateNav 與 rememberScope 裡用它標 'tracking' /
   * 'explore'——在 tab-trends 裡點一個追蹤看板 scope 也會經過這裡，所以
   * 子分頁列會跟著 scope 在「低價探索」與「追蹤看板」之間換。 */
  const origMark = window.markNav;
  const wrappedMark = (key) => {
    origMark(key);
    if (key === 'tracking' || key === 'explore') {
      _trendsMember = key;
      _lastMemberByGroup[_groupOfMember[key]] = key;
      syncGroupNav(key);
    }
  };
  window.markNav = wrappedMark;
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', installGroupNav);
} else {
  installGroupNav();
}
