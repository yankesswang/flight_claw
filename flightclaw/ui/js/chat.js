(function () {
  const apiBase = (typeof API === 'string') ? API : window.location.origin;

  const fab   = document.getElementById('fcChatFab');
  const panel = document.getElementById('fcChatPanel');
  const msgs  = document.getElementById('fcChatMsgs');
  const sugs  = document.getElementById('fcChatSugs');
  const input = document.getElementById('fcChatText');
  const send  = document.getElementById('fcChatSend');
  const modelBadge = document.getElementById('fcChatModel');

  const CONTEXT_SUGGESTIONS = {
    overview: ['檢查這趟旅程還缺什麼', '依優先順序安排下一步', '整理目前的機票、住宿與預算狀態'],
    itinerary: ['檢查每天的動線是否順路', '把太擁擠的日期排得輕鬆一點', '依照住宿位置重新安排景點'],
    bookings: ['檢查還沒完成的訂位', '找出住宿空缺的晚上', '整理航班與住宿資訊'],
    money: ['整理目前預算與實際花費', '找出尚未估價的項目', '幫我規劃同行分帳方式'],
    prep: ['補齊行前準備清單', '依出發日期安排待辦期限', '檢查報到、保險與交通準備'],
    search: ['找一組適合的機票', '比較機票與住宿的總成本', '把合適的結果加入追蹤'],
    tracking: ['哪些追蹤現在值得行動', '整理最近明顯降價的項目', '檢查目標價是否合理'],
    default: ['幫我規劃下一趟旅行', '找適合的機票與住宿', '檢查我目前追蹤中的機會'],
  };

  const CONTEXT_INTROS = {
    overview: ['先掌握整趟旅程', '我會以目前旅程為範圍，協助檢查缺口、整理優先順序或修改內容。'],
    itinerary: ['從每天的動線開始', '告訴我想保留的地點或旅行節奏，我可以協助重排行程。'],
    bookings: ['把訂位資訊整理清楚', '我可以找出住宿空缺、未完成訂位，或整理航班與住宿資料。'],
    money: ['先看清楚這趟要花多少', '我可以整理預算、實際花費與尚未估價的項目。'],
    prep: ['讓行前準備有順序', '我可以依出發日期整理待辦、期限與容易遺漏的準備。'],
    search: ['從條件開始比較', '說明日期、目的地或預算，我可以協助比較機票與住宿。'],
    tracking: ['把追蹤轉成下一步', '我可以整理價格變化，並找出目前值得處理的項目。'],
    default: ['從一個明確目標開始', '告訴我想去哪裡、何時出發，或目前最需要解決的旅行問題。'],
  };

  function contextState() {
    if (typeof currentTrip !== 'undefined' && currentTrip && currentTrip.trip) {
      const view = (typeof _tripView !== 'undefined' && _tripView) || 'overview';
      const def = (typeof TRIP_VIEW_GUIDANCE !== 'undefined' && TRIP_VIEW_GUIDANCE[view]) || {};
      return { key: view, label: `${currentTrip.trip.name} / ${def.label || '旅程'}` };
    }
    if (typeof _activeTab !== 'undefined') {
      if (_activeTab === 'search' || _activeTab === 'stays') return { key: 'search', label: '搜尋與比較' };
      if (_activeTab === 'trends') return { key: 'tracking', label: '探索與追蹤' };
    }
    return { key: 'default', label: '全站協助' };
  }

  function refreshContext() {
    const state = contextState();
    const badge = document.getElementById('fcChatContext');
    if (badge) badge.textContent = state.label;
    if (!panel.hidden && !panelView().length && !busy) renderAll();
  }

  // 對話紀錄與設定都存伺服器端（chat_messages / app_settings 表）。
  // hist 只是畫面快取；主頁「AI 助理」分頁與聊天面板共用同一份。
  let hist = [];
  let busy = false;
  let loaded = false;
  let cfg = null;

  function escHtml(s) {
    return String(s).replace(/[&<>"']/g, c => (
      { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
    ));
  }

  // 極簡 markdown：**粗體**、`code`、[文字](url)、裸網址、換行。
  // 連結先換成 \x00 佔位符，避免裸網址規則吃到已產生的 href。
  function mdRender(text) {
    const links = [];
    let s = String(text);
    s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, (m, label, url) => {
      links.push({ label, url });
      return '\x00' + (links.length - 1) + '\x00';
    });
    s = s.replace(/(https?:\/\/[^\s\x00<>"']+)/g, (m, url) => {
      links.push({ label: '訂票連結 ↗', url });
      return '\x00' + (links.length - 1) + '\x00';
    });
    s = escHtml(s);
    s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
    s = s.replace(/`([^`]+)`/g, '<code>$1</code>');
    s = s.replace(/\x00(\d+)\x00/g, (m, i) => {
      const l = links[Number(i)];
      if (!l) return m;
      return `<a href="${escHtml(l.url)}" target="_blank" rel="noopener">${escHtml(l.label)}</a>`;
    });
    // 逐行組 block：- 清單、1. 編號、### 標題、--- 分隔線、空行 = 段距
    const out = [];
    let prevBlank = false;
    for (const raw of s.split('\n')) {
      const line = raw.trimEnd();
      if (!line.trim()) {
        if (!prevBlank && out.length) out.push('<div class="md-gap"></div>');
        prevBlank = true;
        continue;
      }
      prevBlank = false;
      if (/^#{1,4}\s+/.test(line)) {
        out.push('<div class="md-h">' + line.replace(/^#{1,4}\s+/, '') + '</div>');
      } else if (/^[-–—]{3,}$/.test(line.trim())) {
        out.push('<div class="md-hr"></div>');
      } else if (/^\s*[-•*]\s+/.test(line)) {
        out.push('<div class="md-li">' + line.replace(/^\s*[-•*]\s+/, '') + '</div>');
      } else if (/^\s*\d+[.、)]\s+/.test(line)) {
        out.push('<div class="md-li md-num">' + line.trim() + '</div>');
      } else {
        out.push('<div class="md-p">' + line + '</div>');
      }
    }
    return out.join('');
  }

  // 複製訊息原文（markdown 原文，不是渲染後的 HTML）；成功給 1.2 秒 ✅ 回饋
  function copyText(text, btn) {
    const done = () => {
      const orig = btn.textContent;
      btn.textContent = btn.classList.contains('ai-copy') ? '✅ 已複製' : '✅';
      btn.classList.add('copied');
      setTimeout(() => { btn.textContent = orig; btn.classList.remove('copied'); }, 1200);
    };
    const fallback = () => {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed'; ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      try { document.execCommand('copy'); done(); } catch (e) {}
      document.body.removeChild(ta);
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done).catch(fallback);
    } else fallback();
  }

  // 一則 assistant 訊息的所有 reference 連結（依 url 去重、上限 6 顆）
  function collectRefs(m) {
    const seen = new Set();
    const refs = [];
    for (const a of m.actions || []) {
      for (const r of a.refs || []) {
        if (!r || !r.url || seen.has(r.url)) continue;
        seen.add(r.url);
        refs.push(r);
        if (refs.length >= 6) return refs;
      }
    }
    return refs;
  }

  function refsHtml(m) {
    const refs = collectRefs(m);
    if (!refs.length) return '';
    return '<div class="fc-refs">' + refs.map(r =>
      `<a href="${escHtml(r.url)}" target="_blank" rel="noopener">✈️ ${escHtml(r.label || '查看航班')}</a>`
    ).join('') + '</div>';
  }

  // 聊天面板只顯示當前 session 的訊息（主頁歷史紀錄顯示全部）。
  // 沒有 session_id 的是前端剛推進去、還沒重新抓的訊息 → 一定屬於當前對話。
  function panelView() {
    const sid = cfg && cfg.session_id;
    return hist.filter(m => m.transient || !m.session_id || !sid || m.session_id === sid);
  }

  function renderAll() {
    msgs.innerHTML = '';
    const view = panelView();
    const isEmpty = !view.length && !busy;
    panel.classList.toggle('is-empty', isEmpty);
    if (isEmpty) {
      const state = contextState();
      const intro = CONTEXT_INTROS[state.key] || CONTEXT_INTROS.default;
      const empty = document.createElement('div');
      empty.className = 'fc-agent-empty';
      empty.innerHTML = `<strong>${escHtml(intro[0])}</strong><p>${escHtml(intro[1])}</p>`;
      msgs.appendChild(empty);
    }
    for (const m of view) {
      if (m.role === 'assistant' && m.actions && m.actions.length) {
        const row = document.createElement('div');
        row.className = 'fc-acts';
        for (const a of m.actions) {
          const chip = document.createElement('span');
          chip.className = 'chip' + (a.ok === false ? ' bad' : '');
          chip.textContent = a.label || a.tool;
          row.appendChild(chip);
        }
        msgs.appendChild(row);
      }
      const div = document.createElement('div');
      div.className = m.role === 'user' ? 'fc-msg user' : ('fc-msg bot' + (m.error ? ' err' : ''));
      if (m.role === 'user') div.textContent = m.content;
      else div.innerHTML = mdRender(m.content);
      if (!m.transient) {
        const cp = document.createElement('button');
        cp.className = 'fc-copy';
        cp.textContent = '📋';
        cp.title = '複製訊息';
        cp.setAttribute('aria-label', '複製訊息');
        cp.onclick = (ev) => { ev.stopPropagation(); copyText(m.content, cp); };
        div.appendChild(cp);
      }
      msgs.appendChild(div);
      if (m.role === 'assistant') {
        const rh = refsHtml(m);
        if (rh) msgs.insertAdjacentHTML('beforeend', rh);
      }
    }
    if (busy) {
      const t = document.createElement('div');
      t.className = 'fc-typing';
      t.innerHTML = '<i></i><i></i><i></i>';
      msgs.appendChild(t);
    }
    sugs.innerHTML = '';
    if (isEmpty) {
      const state = contextState();
      for (const s of (CONTEXT_SUGGESTIONS[state.key] || CONTEXT_SUGGESTIONS.default)) {
        const b = document.createElement('button');
        b.textContent = s;
        b.onclick = () => submit(s);
        sugs.appendChild(b);
      }
    }
    msgs.scrollTop = msgs.scrollHeight;
  }

  function applyCfg() {
    if (!cfg) return;
    modelBadge.textContent = (cfg.model || 'gpt-4o-mini') + (cfg.api_key_set ? '' : ' ⚠');
    modelBadge.title = cfg.api_key_set
      ? `API key：${cfg.api_key_masked}${cfg.api_key_overridden ? '（UI 設定）' : '（.env）'}`
      : '尚未設定 API key —— 到「AI 助理」分頁設定';
  }

  async function fetchState() {
    const [h, s] = await Promise.all([
      fetch(`${apiBase}/api/chat/history?limit=200`).then(r => r.json()),
      fetch(`${apiBase}/api/chat/settings`).then(r => r.json()),
    ]);
    hist = (Array.isArray(h) ? h : []).map(m => ({
      role: m.role, content: m.content, actions: m.actions || [],
      ts: m.ts, session_id: m.session_id,
    }));
    cfg = s;
    applyCfg();
  }

  async function loadAll() {
    if (loaded) return;
    loaded = true;
    try {
      await fetchState();
      if (cfg && !cfg.api_key_set) {
        hist.push({ role: 'assistant', error: true, transient: true,
          content: '尚未設定 API key —— 點右上 ⚙️ 到「AI 助理」分頁完成設定。' });
      }
    } catch (e) { /* 服務沒起也別讓面板掛掉 */ }
    renderAll();
  }

  async function submit(text) {
    text = (text || '').trim();
    if (!text || busy) return;
    input.value = '';
    input.style.height = '';
    hist.push({ role: 'user', content: text });
    busy = true; send.disabled = true;
    renderAll();
    try {
      const res = await fetch(`${apiBase}/api/chat`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ message: text }),  // 上下文由伺服器讀 DB，前端不用帶
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || res.statusText);
      hist.push({ role: 'assistant', content: data.reply, actions: data.actions || [],
                  session_id: data.session_id });
      if (data.session_id) {
        // 剛剛推進去的 user 訊息補上 session，讓面板過濾規則一致
        const mine = hist.filter(x => x.role === 'user' && !x.session_id);
        for (const x of mine) x.session_id = data.session_id;
        if (cfg) cfg.session_id = data.session_id;
      }
      if (data.model && cfg) { cfg.model = data.model; applyCfg(); }
      // 聊天裡新增／移除了追蹤 → 背後的追蹤清單跟著刷新
      if (data.mutated && typeof loadTracked === 'function') {
        try { loadTracked(); } catch (e) {}
      }
      // 行程工具與 UI 編輯器共用同一份資料。聊天改完目前打開的旅程後，
      // 直接重抓後端結果，使用者不用關掉面板或手動重新整理才看得到。
      if (data.mutated && typeof loadItinerary === 'function'
          && typeof _itinTrip !== 'undefined' && _itinTrip) {
        try { await loadItinerary(_itinTrip); } catch (e) {}
      }
    } catch (e) {
      hist.push({ role: 'assistant', content: '⚠️ ' + (e.message || '連線失敗'), error: true });
    }
    busy = false; send.disabled = false;
    renderAll();
    input.focus();
  }

  async function clearHistoryConfirm() {
    const ok = await confirmModal(
      '清除全部對話紀錄？',
      '伺服器端的紀錄也會一併刪除，之後無法復原。',
      { confirmLabel: '清除紀錄' },
    );
    if (!ok) return false;
    try {
      await fetch(`${apiBase}/api/chat/history`, { method: 'DELETE' });
      hist = [];
      renderAll();
      return true;
    } catch (e) { toast('清除失敗：' + e.message, 'error'); return false; }
  }

  fab.onclick = () => {
    panel.hidden = !panel.hidden;
    fab.setAttribute('aria-expanded', String(!panel.hidden));
    if (!panel.hidden) { refreshContext(); loadAll(); renderAll(); input.focus(); }
  };
  document.getElementById('fcChatClose').onclick = () => {
    panel.hidden = true;
    fab.setAttribute('aria-expanded', 'false');
    fab.focus();
  };
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape' || panel.hidden) return;
    panel.hidden = true;
    fab.setAttribute('aria-expanded', 'false');
    fab.focus();
  });
  document.getElementById('fcChatClear').onclick = clearHistoryConfirm;
  document.getElementById('fcChatNew').onclick = async () => {
    if (busy) return;
    // 目前對話本來就是空的 → 不用真的開新 session
    if (cfg && !panelView().filter(m => !m.transient).length) { input.focus(); return; }
    try {
      const res = await fetch(`${apiBase}/api/chat/session`, { method: 'POST' });
      const d = await res.json();
      if (!res.ok) throw new Error(d.detail || res.statusText);
      if (cfg) cfg.session_id = d.session_id;
      renderAll();  // 面板清空、建議提示重新出現；舊訊息仍在主頁歷史紀錄
    } catch (e) { toast('開新對話失敗：' + (e.message || ''), 'error'); }
    input.focus();
  };
  document.getElementById('fcChatGear').onclick = () => {
    panel.hidden = true;
    // AI 助理不再佔導覽列（聊天球就是入口），設定頁只從這顆齒輪進，
    // 所以直接切分頁而不是去找一顆已經不存在的導覽按鈕。
    if (typeof activateTab === 'function') {
      activateTab('assistant');
      window.scrollTo({ top: 0, behavior: 'smooth' });
    }
  };
  send.onclick = () => submit(input.value);
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); submit(input.value); }
  });
  input.addEventListener('input', () => {
    input.style.height = '';
    input.style.height = Math.min(input.scrollHeight, 96) + 'px';
  });

  // ===== 主頁「AI 助理」分頁（設定 + 對話紀錄）=====
  // onclick 屬性與 tab 切換需要全域函式，統一在這裡掛到 window 上。

  function fmtTime(ts) {
    if (!ts) return '';
    try {
      return new Date(ts).toLocaleTimeString('zh-TW', { hour: '2-digit', minute: '2-digit' });
    } catch (e) { return ''; }
  }

  function fmtDay(ts) {
    try {
      return new Date(ts).toLocaleDateString('zh-TW',
        { year: 'numeric', month: 'long', day: 'numeric', weekday: 'short' });
    } catch (e) { return ''; }
  }

  function renderAssistantStats() {
    const elModel = document.getElementById('ai-stat-model');
    const elKey = document.getElementById('ai-stat-key');
    const elCount = document.getElementById('ai-stat-count');
    if (cfg) {
      elModel.textContent = cfg.model || '—';
      elKey.textContent = cfg.api_key_set ? (cfg.api_key_overridden ? 'UI ✓' : '.env ✓') : '未設定';
      // 收合狀態下的一行摘要：不展開也看得到目前用什麼
      const hint = document.getElementById('ai-set-summary');
      if (hint) hint.textContent =
        `${cfg.model || 'gpt-4o-mini'}｜key ${cfg.api_key_set ? '✓' : '未設定'}`;
    }
    elCount.textContent = String(hist.filter(m => !m.transient).length);
  }

  function fillAssistantSettings() {
    if (!cfg) return;
    document.getElementById('ai-model-list').innerHTML =
      (cfg.model_suggestions || []).map(m => `<option value="${escHtml(m)}">`).join('');
    const model = document.getElementById('ai-set-model');
    const key = document.getElementById('ai-set-key');
    const base = document.getElementById('ai-set-base');
    model.value = cfg.model || '';
    key.value = '';
    key.placeholder = cfg.api_key_set
      ? `已設定 ${cfg.api_key_masked}${cfg.api_key_overridden ? '（UI）' : '（.env）'}，留空＝不變`
      : '未設定，貼上 sk- 開頭的 key';
    base.value = cfg.base_url_overridden ? cfg.base_url : '';
    base.placeholder = cfg.base_url || 'https://api.openai.com/v1';
  }

  function renderAssistantLog() {
    const log = document.getElementById('ai-log');
    const rows = hist.filter(m => !m.transient);
    if (!rows.length) {
      log.innerHTML = `
        <div class="ai-empty">
          <div>還沒有對話紀錄。問一句「十月去東京哪天最便宜？」就開始了。</div>
          <button class="btn btn-primary" onclick="openChatPanel()">開啟聊天 ✈️</button>
        </div>`;
      return;
    }
    // 依 session（對話 thread）分組收合：一段對話一張卡片，預設收起，
    // 點標題展開細節；只有「進行中」的那段預設展開。
    const sessions = [];
    const byId = new Map();
    rows.forEach((m, idx) => {
      const sid = m.session_id || 'default';
      let g = byId.get(sid);
      if (!g) { g = { sid, items: [] }; byId.set(sid, g); sessions.push(g); }
      g.items.push({ m, idx });
    });
    sessions.reverse();  // 新對話排前面

    const rowHtml = ({ m, idx }) => {
      const role = m.role === 'user' ? 'user' : 'bot';
      const icon = m.role === 'user' ? '🙋' : '✈️';
      const body = m.role === 'user' ? escHtml(m.content) : mdRender(m.content);
      const chips = (m.role === 'assistant' && m.actions && m.actions.length)
        ? '<div class="fc-acts" style="margin:4px 0 0">' + m.actions.map(a =>
            `<span class="chip${a.ok === false ? ' bad' : ''}">${escHtml(a.label || a.tool)}</span>`
          ).join('') + '</div>'
        : '';
      const refs = m.role === 'assistant' ? refsHtml(m) : '';
      return `
          <div class="ai-row ${role}">
            <div class="ai-role">${icon}</div>
            <div class="ai-body">
              <div class="ai-text">${body}</div>
              ${chips}${refs}
              <div class="ai-time">${escHtml(fmtTime(m.ts))}<button class="ai-copy" data-idx="${idx}" aria-label="複製訊息">⧉ 複製</button></div>
            </div>
          </div>`;
    };

    let html = '';
    for (const g of sessions) {
      const firstUser = g.items.find(x => x.m.role === 'user');
      let title = firstUser ? firstUser.m.content.replace(/\s+/g, ' ').trim() : '（對話）';
      if (title.length > 42) title = title.slice(0, 42) + '…';
      const lastTs = g.items[g.items.length - 1].m.ts;
      const current = cfg && (cfg.session_id || 'default') === g.sid;
      html += `
        <details class="ai-sess"${current ? ' open' : ''}>
          <summary>
            <span class="ai-sess-arrow">▸</span>
            <span class="ai-sess-title">${escHtml(title)}</span>
            ${current ? '<span class="ai-sess-live">進行中</span>' : ''}
            <span class="ai-sess-meta">${escHtml(fmtDay(lastTs))} · ${g.items.length} 則</span>
          </summary>
          <div class="ai-sess-body">`;
      // 同一段對話跨天時才插日期分隔線
      let lastDay = fmtDay(g.items[0].m.ts);
      for (const item of g.items) {
        const day = fmtDay(item.m.ts);
        if (day && day !== lastDay) {
          html += `<div class="ai-day">${escHtml(day)}</div>`;
          lastDay = day;
        }
        html += rowHtml(item);
      }
      html += '</div></details>';
    }
    log.innerHTML = html;
    // 複製鈕走事件委派（innerHTML 重繪不會掉 handler）
    log.onclick = (ev) => {
      const btn = ev.target.closest('.ai-copy');
      if (!btn) return;
      const m = rows[Number(btn.dataset.idx)];
      if (m) copyText(m.content, btn);
    };
  }

  window.loadAssistant = async function () {
    try {
      await fetchState();
      loaded = true;  // 面板之後開啟不用重抓
    } catch (e) {
      if (typeof notice === 'function') notice('ai-log-notice', '無法載入：' + e.message);
      return;
    }
    if (typeof notice === 'function') { notice('ai-log-notice', ''); notice('ai-set-notice', ''); }
    renderAssistantStats();
    fillAssistantSettings();
    renderAssistantLog();
    // 設定不常改 → 每次進分頁預設收起；沒設 key 時才自動展開引導
    const fold = document.getElementById('ai-settings-fold');
    if (fold) fold.open = !(cfg && cfg.api_key_set);
  };

  window.openChatPanel = async function (prefill = '', sendNow = false) {
    panel.hidden = false;
    fab.setAttribute('aria-expanded', 'true');
    refreshContext();
    await loadAll();
    if (prefill) {
      input.value = prefill;
      input.dispatchEvent(new Event('input'));
    }
    renderAll();
    input.focus();
    if (prefill && sendNow) await submit(prefill);
  };

  window.openTripAgent = function () {
    const view = (typeof _tripView !== 'undefined' && _tripView) || 'overview';
    const item = (typeof TRIP_VIEW_GUIDANCE !== 'undefined' && TRIP_VIEW_GUIDANCE[view]) || {};
    const tripName = (typeof currentTrip !== 'undefined' && currentTrip && currentTrip.trip)
      ? currentTrip.trip.name : '這趟旅程';
    return window.openChatPanel(`${tripName}：${item.agent || '請檢查目前內容並提出下一步。'}`, false);
  };

  window.refreshAgentContext = refreshContext;

  window.clearAssistantLog = async function () {
    if (await clearHistoryConfirm()) {
      renderAssistantStats();
      renderAssistantLog();
    }
  };

  window.saveAssistantSettings = async function (reset) {
    const model = document.getElementById('ai-set-model');
    const key = document.getElementById('ai-set-key');
    const base = document.getElementById('ai-set-base');
    const body = reset
      ? { model: '', api_key: '', base_url: '' }
      : { model: model.value.trim(), base_url: base.value.trim() };
    if (!reset && key.value.trim()) body.api_key = key.value.trim();
    if (typeof setLoading === 'function') setLoading(reset ? 'ai-set-reset' : 'ai-set-save', true);
    try {
      const res = await fetch(`${apiBase}/api/chat/settings`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || res.statusText);
      cfg = data;
      applyCfg();
      renderAssistantStats();
      fillAssistantSettings();
      if (typeof notice === 'function')
        notice('ai-set-notice', reset ? '✅ 已還原為 .env 設定' : '✅ 設定已儲存', 'ok');
    } catch (e) {
      if (typeof notice === 'function') notice('ai-set-notice', '儲存失敗：' + (e.message || ''));
    } finally {
      if (typeof setLoading === 'function') setLoading(reset ? 'ai-set-reset' : 'ai-set-save', false);
    }
  };
})();
