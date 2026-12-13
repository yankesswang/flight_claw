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
    overview: ['檢查這趟旅程還缺什麼', '幫我找這趟缺餐的高分餐廳', '幫我記一筆拉麵 2,400 日幣', '行前清單加一項買日本 eSIM'],
    itinerary: ['檢查每天的動線是否順路', '依景點分布推薦適合住哪區', '幫我找 Day 2 晚餐的高分餐廳'],
    bookings: ['檢查還沒完成的訂位與缺房晚上', '登記一間已訂好的飯店', '整理航班與住宿資訊'],
    money: ['這趟目前總共花了多少？', '幫我記一筆機場快線 1,500 日幣', '整理同行分帳結算'],
    prep: ['查看未完成的行前待辦與天氣', '幫我新增一項辦旅平險待辦', '檢查出發前最急迫的準備'],
    search: ['這週有什麼最划算的機票提案？', '十月請兩天假去日本哪幾天最划算？', '把合適的航線加入追蹤'],
    tracking: ['我追蹤中的機票與住宿現在有降價嗎？', '日幣現在值得換嗎？十萬日幣多少台幣？', '檢查目標價是否合理'],
    default: ['這週有什麼便宜日本機票提案？', '日幣現在值得換嗎？十萬日幣多少台幣？', '十月請兩天假去日本哪幾天最划算？'],
  };

  const CONTEXT_INTROS = {
    overview: ['用說的完成這趟旅程所有事', '可直接請我排行程、推薦住宿區、找高分餐廳、登記飯店、記外幣花費或勾選待辦。'],
    itinerary: ['用說的調整每日行程', '告訴我想加的地點、調整節奏，或直接請我依景點推薦住宿區與高分餐廳。'],
    bookings: ['用說的管理航班與住宿', '直接說「我訂了 XX 飯店 1/29–2/2 一晚 4,200」我就會幫你寫入住宿覆蓋條。'],
    money: ['用說的隨時記帳與對帳', '直接說「剛吃拉麵 2,400 日幣」我就會自動換算台幣寫進這趟帳本。'],
    prep: ['用說的管理行前待辦', '直接說要加什麼待辦或哪項完成了，我會即時更新清單並同步畫面。'],
    search: ['用說的找好價與比較', '說明月份、預算或請幾天假，我會直接比價、算總預算或幫你盯價。'],
    tracking: ['用說的管追蹤與匯率', '可隨時問目前追蹤降價、換匯時機，或一句話新增機票／外幣追蹤。'],
    default: ['用說的就能完成所有旅行事', '查本週便宜提案、請假試算、建旅程、AI 排行程、找餐廳、記帳、查匯率都直接交給我。'],
  };

  function contextState() {
    if (typeof currentTrip !== 'undefined' && currentTrip && currentTrip.trip) {
      const view = (typeof _tripView !== 'undefined' && _tripView) || 'overview';
      const def = (typeof TRIP_VIEW_GUIDANCE !== 'undefined' && TRIP_VIEW_GUIDANCE[view]) || {};
      return {
        key: view,
        label: `${currentTrip.trip.name} / ${def.label || '旅程'}`,
        payload: {
          trip_id: currentTrip.trip.id,
          trip_name: currentTrip.trip.name,
          view,
          tab: 'trips',
        },
      };
    }
    const activeTab = (typeof _activeTab !== 'undefined' && _activeTab)
      || document.querySelector('main > section.visible')?.id.replace('tab-', '')
      || 'radar';
    if (activeTab === 'search' || activeTab === 'stays') {
      return { key: 'search', label: '搜尋與比較', payload: { tab: activeTab } };
    }
    if (activeTab === 'trends' || activeTab === 'fx' || activeTab === 'deals') {
      return { key: 'tracking', label: '追蹤與匯率', payload: { tab: activeTab } };
    }
    return { key: 'default', label: '全能旅行助理', payload: { tab: activeTab } };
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
  let streamState = null;

  function escHtml(s) {
    return String(s).replace(/[&<>"']/g, c => (
      { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
    ));
  }

  function safeHttpUrl(url) {
    const raw = String(url == null ? '' : url).trim();
    return (/^https?:\/\//i.test(raw) || raw.startsWith('/')) ? raw : '';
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
    const refs = collectRefs(m).filter(r => safeHttpUrl(r.url));
    const navTrip = m.navigate_trip_id;
    if (!refs.length && !navTrip) return '';
    const tripBtn = navTrip
      ? `<button type="button" class="fc-ref-jump" data-jump-trip="${escHtml(navTrip)}">開啟旅程畫布 →</button>`
      : '';
    return '<div class="fc-refs">' + tripBtn + refs.map(r => {
      const title = r.title || r.label || '查證來源';
      const src = r.source ? `<span class="fc-ref-src">${escHtml(r.source)}</span>` : '';
      const pub = r.published_at ? `<span class="fc-ref-date">${escHtml(r.published_at)}</span>` : '';
      const href = safeHttpUrl(r.url);
      return `<a class="fc-ref-badge" href="${escHtml(href)}" target="_blank" rel="noopener" title="${escHtml(title)}">${src}<span class="fc-ref-title">${escHtml(title)}</span>${pub}<span class="fc-ref-ext">↗</span></a>`;
    }).join('') + '</div>';
  }

  document.addEventListener('click', (ev) => {
    const btn = ev.target.closest?.('.fc-ref-jump[data-jump-trip]');
    if (!btn) return;
    const tripId = btn.dataset.jumpTrip;
    if (tripId && typeof Workbench !== 'undefined' && typeof Workbench.openJourney === 'function') {
      Workbench.openJourney(tripId);
    }
  });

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
      if (streamState) {
        const prog = document.createElement('div');
        prog.className = 'fc-stream-progress';
        const statusRow = document.createElement('div');
        statusRow.className = 'fc-stream-status';
        statusRow.innerHTML = `<span class="fc-stream-dot"></span><span>${escHtml(streamState.statusText || '處理中…')}</span>`;
        prog.appendChild(statusRow);
        if (streamState.steps && streamState.steps.length) {
          const stepsWrap = document.createElement('div');
          stepsWrap.className = 'fc-stream-steps';
          for (const st of streamState.steps) {
            const chip = document.createElement('span');
            chip.className = 'fc-step-chip' + (st.ok === false ? ' bad' : ' ok');
            const ms = (typeof st.duration_ms === 'number' && st.duration_ms > 0) ? ` · ${st.duration_ms}ms` : '';
            chip.textContent = `${st.ok === false ? '✗' : '✓'} ${st.label || st.tool}${ms}`;
            stepsWrap.appendChild(chip);
          }
          prog.appendChild(stepsWrap);
        }
        msgs.appendChild(prog);
        if (streamState.partialText) {
          const partialDiv = document.createElement('div');
          partialDiv.className = 'fc-msg bot fc-streaming-msg';
          partialDiv.innerHTML = mdRender(streamState.partialText);
          msgs.appendChild(partialDiv);
        }
      } else {
        const t = document.createElement('div');
        t.className = 'fc-typing';
        t.innerHTML = '<i></i><i></i><i></i>';
        msgs.appendChild(t);
      }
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

  const PROVIDER_LABELS = {
    claude_cli: 'Claude CLI (claude -p)',
    codex_cli: 'Codex CLI (codex)',
    local: '地端 LLM',
    openai: 'OpenAI / 相容 API',
  };
  let selectedProvider = 'openai';

  function applyCfg() {
    if (!cfg) return;
    const ready = cfg.ready !== undefined ? cfg.ready : cfg.api_key_set;
    const label = cfg.display_model || cfg.model || 'gpt-4o-mini';
    modelBadge.textContent = label + (ready ? '' : ' ⚠');
    modelBadge.title = ready
      ? `後端：${PROVIDER_LABELS[cfg.provider] || cfg.provider || 'openai'}`
      : (cfg.ready_reason || '尚未設定助理後端 —— 到「助理設定」選擇 claude -p、codex、地端 LLM 或填入 API Key');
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
      const ready = cfg && (cfg.ready !== undefined ? cfg.ready : cfg.api_key_set);
      if (cfg && !ready) {
        hist.push({ role: 'assistant', error: true, transient: true,
          content: cfg.ready_reason || '尚未設定助理後端 —— 到「助理設定」切換為 claude -p、codex、地端 LLM 或填入 API Key。' });
      }
    } catch (e) { /* 服務沒起也別讓面板掛掉 */ }
    renderAll();
  }

  async function syncAfterMutation() {
    // 全站即時同步：追蹤清單、提案首頁、旅程清單、以及正在檢視的旅程畫布
    if (typeof loadTracked === 'function') { try { loadTracked(); } catch (e) {} }
    if (typeof Workbench !== 'undefined') {
      try { Workbench.reloadRadar(); } catch (e) {}
      try { Workbench.reloadHome(); } catch (e) {}
    }
    if (typeof currentTrip !== 'undefined' && currentTrip && currentTrip.trip && typeof openTrip === 'function') {
      const activeId = currentTrip.trip.id;
      const activeView = (typeof _tripView !== 'undefined' && _tripView) || 'overview';
      try { await openTrip(activeId, activeView, { push: false }); } catch (e) {}
    } else if (typeof loadItinerary === 'function' && typeof _itinTrip !== 'undefined' && _itinTrip) {
      try { await loadItinerary(_itinTrip); } catch (e) {}
    }
  }

  function applyDonePayload(data) {
    hist.push({
      role: 'assistant',
      content: data.reply,
      actions: data.actions || [],
      navigate_trip_id: data.navigate_trip_id || null,
      session_id: data.session_id,
    });
    if (data.session_id) {
      const mine = hist.filter(x => x.role === 'user' && !x.session_id);
      for (const x of mine) x.session_id = data.session_id;
      if (cfg) cfg.session_id = data.session_id;
    }
    if (data.model && cfg) { cfg.model = data.model; applyCfg(); }
  }

  async function submitViaSse(text, ctx) {
    const res = await fetch(`${apiBase}/api/chat/stream`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'Accept': 'text/event-stream' },
      body: JSON.stringify({ message: text, context: ctx }),
    });
    if (res.status === 404 || res.status === 405) return { fallback: true };
    const ctype = (res.headers.get('Content-Type') || '').toLowerCase();
    if (!res.ok) {
      let detail = res.statusText;
      try {
        const errJson = await res.json();
        detail = errJson.detail || detail;
      } catch (_) {}
      throw new Error(detail);
    }
    if (!ctype.includes('text/event-stream') || !res.body || !res.body.getReader) {
      const data = await res.json();
      return { fallback: false, data };
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder('utf-8');
    let buffer = '';
    let donePayload = null;
    let streamErr = null;

    const handleFrame = (rawFrame) => {
      const lines = rawFrame.split(/\r?\n/);
      let evName = 'message';
      const dataLines = [];
      for (const line of lines) {
        if (line.startsWith('event:')) evName = line.slice(6).trim();
        else if (line.startsWith('data:')) dataLines.push(line.slice(5).trimStart());
      }
      if (!dataLines.length) return;
      let payload = null;
      try { payload = JSON.parse(dataLines.join('\n')); } catch (_) { return; }

      if (evName === 'status') {
        streamState.statusText = payload.message || (payload.stage === 'calling_tools' ? '執行工具中…' : '思考中…');
        renderAll();
      } else if (evName === 'tool_done') {
        streamState.steps.push(payload);
        renderAll();
      } else if (evName === 'delta') {
        streamState.partialText += (payload.text || '');
        renderAll();
      } else if (evName === 'done') {
        donePayload = payload;
      } else if (evName === 'error') {
        streamErr = new Error(payload.message || '執行失敗');
      }
    };

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let sepIdx;
      while ((sepIdx = buffer.search(/\r?\n\r?\n/)) >= 0) {
        const frame = buffer.slice(0, sepIdx);
        const match = buffer.slice(sepIdx).match(/^\r?\n\r?\n/);
        buffer = buffer.slice(sepIdx + (match ? match[0].length : 2));
        if (frame.trim()) handleFrame(frame);
      }
    }
    if (buffer.trim()) handleFrame(buffer);
    if (streamErr) throw streamErr;
    if (!donePayload) {
      if (streamState.partialText) {
        donePayload = { reply: streamState.partialText, actions: streamState.steps, mutated: false };
      } else {
        throw new Error('串流意外中斷，未收到完成訊息');
      }
    }
    return { fallback: false, data: donePayload };
  }

  async function submit(text) {
    text = (text || '').trim();
    if (!text || busy) return;
    input.value = '';
    input.style.height = '';
    hist.push({ role: 'user', content: text });
    busy = true; send.disabled = true;
    streamState = { statusText: '思考中…', steps: [], partialText: '' };
    renderAll();
    const ctx = contextState().payload || null;
    try {
      let data = null;
      const sseRes = await submitViaSse(text, ctx);
      if (sseRes.fallback) {
        const res = await fetch(`${apiBase}/api/chat`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ message: text, context: ctx }),
        });
        const body = await res.json();
        if (!res.ok) throw new Error(body.detail || res.statusText);
        data = body;
      } else {
        data = sseRes.data;
      }
      applyDonePayload(data);
      if (data.mutated) await syncAfterMutation();
    } catch (e) {
      hist.push({ role: 'assistant', content: '連線或執行失敗：' + (e.message || '請稍後再試'), error: true });
    }
    streamState = null;
    busy = false; send.disabled = false;
    renderAll();
    input.focus();
  }

  // 原生語音輸入（Web Speech API, zh-TW）：讓使用者真的能「用講的完成所有事」
  function wireVoiceButton(btn, targetInput, onFinal) {
    const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!btn || !targetInput || !SpeechRec) return;
    btn.hidden = false;
    let rec = null;
    let listening = false;
    btn.addEventListener('click', () => {
      if (listening && rec) {
        try { rec.stop(); } catch (_) {}
        return;
      }
      rec = new SpeechRec();
      rec.lang = 'zh-TW';
      rec.interimResults = true;
      rec.continuous = false;
      listening = true;
      btn.classList.add('is-listening');
      let finalText = '';
      rec.onresult = (ev) => {
        let interim = '';
        for (let i = ev.resultIndex; i < ev.results.length; i++) {
          const chunk = ev.results[i][0]?.transcript || '';
          if (ev.results[i].isFinal) finalText += chunk;
          else interim += chunk;
        }
        targetInput.value = (finalText + interim).trim();
        targetInput.dispatchEvent(new Event('input'));
      };
      rec.onerror = () => {
        listening = false;
        btn.classList.remove('is-listening');
      };
      rec.onend = () => {
        listening = false;
        btn.classList.remove('is-listening');
        const spoken = (finalText || targetInput.value || '').trim();
        if (spoken && typeof onFinal === 'function') onFinal(spoken);
      };
      try { rec.start(); } catch (_) {
        listening = false;
        btn.classList.remove('is-listening');
      }
    });
  }
  wireVoiceButton(document.getElementById('fcChatMic'), input, (spoken) => submit(spoken));
  window.fcWireVoiceButton = wireVoiceButton;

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
      const prov = cfg.provider || 'openai';
      const ready = cfg.ready !== undefined ? cfg.ready : cfg.api_key_set;
      elModel.textContent = cfg.display_model || cfg.model || '—';
      if (prov === 'claude_cli') elKey.textContent = ready ? 'claude -p ✓' : '未安裝';
      else if (prov === 'codex_cli') elKey.textContent = ready ? 'codex ✓' : '未安裝';
      else if (prov === 'local') elKey.textContent = '地端免 Key';
      else elKey.textContent = cfg.api_key_set ? (cfg.api_key_overridden ? 'UI ✓' : '.env ✓') : '未設定';
      const hint = document.getElementById('ai-set-summary');
      if (hint) hint.textContent = `${cfg.display_model || cfg.model || 'gpt-4o-mini'}｜${ready ? '已就緒' : '未設定'}`;
    }
    elCount.textContent = String(hist.filter(m => !m.transient).length);
  }

  function syncProviderFormUI(prov) {
    selectedProvider = prov || 'openai';
    const grid = document.getElementById('ai-provider-grid');
    if (grid) {
      grid.querySelectorAll('[data-ai-provider]').forEach(btn => {
        const active = btn.dataset.aiProvider === selectedProvider;
        btn.classList.toggle('is-active', active);
        btn.setAttribute('aria-checked', String(active));
      });
    }
    const isCli = selectedProvider === 'claude_cli' || selectedProvider === 'codex_cli';
    const isLocal = selectedProvider === 'local';
    const fieldBase = document.getElementById('ai-field-base');
    const fieldKey = document.getElementById('ai-field-key');
    const presets = document.getElementById('ai-local-presets');
    const lblModel = document.getElementById('ai-lbl-model');
    const lblKey = document.getElementById('ai-lbl-key');
    const modelInput = document.getElementById('ai-set-model');
    const baseInput = document.getElementById('ai-set-base');

    if (fieldBase) fieldBase.hidden = isCli;
    if (fieldKey) fieldKey.hidden = isCli;
    if (presets) presets.hidden = !isLocal;
    if (lblModel) {
      lblModel.textContent = isCli ? '模型（選填，留空使用 CLI 預設）'
        : isLocal ? '地端模型名稱（例如 qwen2.5:14b）' : '模型';
    }
    if (lblKey) lblKey.textContent = isLocal ? 'API Key（地端通常免填）' : 'API Key';
    if (modelInput) {
      modelInput.placeholder = selectedProvider === 'claude_cli' ? '留空＝預設（或 sonnet / haiku）'
        : selectedProvider === 'codex_cli' ? '留空＝預設（或 gpt-5.4 / o4-mini）'
        : isLocal ? 'qwen2.5:14b' : 'gpt-4o-mini';
    }
    if (baseInput && isLocal && (!baseInput.value || baseInput.value.includes('api.openai.com'))) {
      baseInput.placeholder = 'http://127.0.0.1:11434/v1';
    }
    // 更新模型建議清單
    const det = cfg?.detected || {};
    const localModels = [...(det.ollama?.models || []), ...(det.lmstudio?.models || [])];
    const sugMap = {
      claude_cli: ['sonnet', 'haiku', 'opus'],
      codex_cli: ['gpt-5.4', 'o4-mini'],
      local: localModels.length ? localModels : ['qwen2.5:14b', 'qwen2.5:7b', 'llama3.1:8b', 'gemma3:12b'],
      openai: ['gpt-4o-mini', 'gpt-4o', 'gpt-4.1-mini', 'gpt-4.1'],
    };
    const dl = document.getElementById('ai-model-list');
    if (dl) dl.innerHTML = (sugMap[selectedProvider] || []).map(m => `<option value="${escHtml(m)}">`).join('');
  }

  function fillAssistantSettings() {
    if (!cfg) return;
    const det = cfg.detected || {};
    const setSt = (id, text, ok) => {
      const el = document.getElementById(id);
      if (!el) return;
      el.textContent = text;
      el.classList.toggle('is-ok', Boolean(ok));
    };
    setSt('ai-st-claude', det.claude_cli?.available ? '已偵測 ✓' : '未安裝', det.claude_cli?.available);
    setSt('ai-st-codex', det.codex_cli?.available ? '已偵測 ✓' : '未安裝', det.codex_cli?.available);
    const localRunning = Boolean(det.ollama?.running || det.lmstudio?.running);
    const localCount = (det.ollama?.models?.length || 0) + (det.lmstudio?.models?.length || 0);
    setSt('ai-st-local',
      localRunning ? `運行中（${localCount} 模型）` : (det.ollama?.installed ? '已裝 Ollama（未啟動）' : '支援相容端點'),
      localRunning);
    setSt('ai-st-openai', cfg.api_key_set ? '已填 Key' : '需 API Key', cfg.api_key_set);

    const model = document.getElementById('ai-set-model');
    const key = document.getElementById('ai-set-key');
    const base = document.getElementById('ai-set-base');
    model.value = cfg.model || '';
    key.value = '';
    key.placeholder = cfg.api_key_set
      ? `已設定 ${cfg.api_key_masked}${cfg.api_key_overridden ? '（UI）' : '（.env）'}，留空＝不變`
      : '未設定';
    base.value = cfg.base_url_overridden ? cfg.base_url : (cfg.provider === 'local' ? cfg.base_url : '');
    base.placeholder = cfg.base_url || 'https://api.openai.com/v1';

    syncProviderFormUI(cfg.provider || 'openai');
  }

  document.getElementById('ai-provider-grid')?.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-ai-provider]');
    if (!btn) return;
    const prov = btn.dataset.aiProvider;
    const model = document.getElementById('ai-set-model');
    const base = document.getElementById('ai-set-base');
    if (prov === 'claude_cli' || prov === 'codex_cli') {
      if (model && /^(gpt-|o1|o3|o4|qwen|llama|gemma)/i.test(model.value.trim()) && prov === 'claude_cli') model.value = '';
      if (model && /^(claude|sonnet|opus|haiku|qwen|llama)/i.test(model.value.trim()) && prov === 'codex_cli') model.value = '';
    } else if (prov === 'local') {
      const det = cfg?.detected || {};
      if (base && (!base.value.trim() || base.value.includes('api.openai.com'))) {
        base.value = det.lmstudio?.running && !det.ollama?.running
          ? 'http://127.0.0.1:1234/v1' : 'http://127.0.0.1:11434/v1';
      }
      const firstLocal = det.ollama?.models?.[0] || det.lmstudio?.models?.[0];
      if (model && (!model.value.trim() || model.value.startsWith('gpt-'))) {
        model.value = firstLocal || 'qwen2.5:14b';
      }
    }
    syncProviderFormUI(prov);
  });

  window.applyLocalPreset = function (kind) {
    const base = document.getElementById('ai-set-base');
    const model = document.getElementById('ai-set-model');
    const det = cfg?.detected || {};
    if (kind === 'ollama') {
      if (base) base.value = 'http://127.0.0.1:11434/v1';
      if (model && det.ollama?.models?.[0]) model.value = det.ollama.models[0];
    } else if (kind === 'lmstudio') {
      if (base) base.value = 'http://127.0.0.1:1234/v1';
      if (model && det.lmstudio?.models?.[0]) model.value = det.lmstudio.models[0];
    }
  };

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
    if (fold) fold.open = true;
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
      ? { provider: '', model: '', api_key: '', base_url: '' }
      : {
          provider: selectedProvider,
          model: model.value.trim(),
          base_url: (selectedProvider === 'claude_cli' || selectedProvider === 'codex_cli') ? '' : base.value.trim(),
        };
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
        notice('ai-set-notice', reset ? '已還原為預設設定' : `已切換至 ${PROVIDER_LABELS[cfg.provider] || cfg.provider}`, 'ok');
    } catch (e) {
      if (typeof notice === 'function') notice('ai-set-notice', '儲存失敗：' + (e.message || ''));
    } finally {
      if (typeof setLoading === 'function') setLoading(reset ? 'ai-set-reset' : 'ai-set-save', false);
    }
  };

  // ===== 3-Layer 記憶快速存取（在聊天面板標題列掛載「記憶」抽屜，不改 index.html） =====
  (function initMemoryQuickAccess() {
    const head = panel ? panel.querySelector('.fc-chat-head') : null;
    if (!head || !panel) return;

    const memBtn = document.createElement('button');
    memBtn.id = 'fcChatMemoryBtn';
    memBtn.type = 'button';
    memBtn.textContent = '記憶';
    memBtn.title = '個人偏好與旅程記憶';
    memBtn.setAttribute('aria-label', '個人偏好與旅程記憶');
    const newBtn = document.getElementById('fcChatNew');
    if (newBtn && newBtn.parentNode === head) head.insertBefore(memBtn, newBtn);
    else head.appendChild(memBtn);

    const drawer = document.createElement('div');
    drawer.id = 'fcChatMemDrawer';
    drawer.className = 'fc-mem-drawer';
    drawer.hidden = true;
    drawer.innerHTML = `
      <div class="fc-mem-head">
        <strong>三層記憶（個人偏好 / 旅程決策 / 覆盤）</strong>
        <button type="button" class="fc-mem-close" aria-label="關閉記憶面板">×</button>
      </div>
      <div class="fc-mem-body" id="fcChatMemBody"></div>
      <form class="fc-mem-form" id="fcChatMemForm">
        <select id="fcMemScope" aria-label="記憶層級">
          <option value="user">個人長期偏好</option>
          <option value="trip">本趟旅程決策</option>
        </select>
        <input id="fcMemKey" type="text" placeholder="鍵名（例：diet_avoid）" required>
        <input id="fcMemVal" type="text" placeholder="內容（例：不吃生食與牛）" required>
        <button type="submit">記住</button>
      </form>
    `;
    if (msgs && msgs.parentNode === panel) panel.insertBefore(drawer, msgs);
    else panel.appendChild(drawer);

    const memBody = drawer.querySelector('#fcChatMemBody');
    const memForm = drawer.querySelector('#fcChatMemForm');
    const memClose = drawer.querySelector('.fc-mem-close');

    function currentTripId() {
      const ctx = contextState().payload || {};
      return ctx.trip_id || null;
    }

    function fmtMemVal(v) {
      if (typeof v === 'string') return v;
      try { return JSON.stringify(v); } catch (_) { return String(v); }
    }

    async function loadMemoryDrawer() {
      const tid = currentTripId();
      const qs = tid ? `?trip_id=${encodeURIComponent(tid)}` : '';
      memBody.innerHTML = '<div class="fc-mem-hint">載入記憶中…</div>';
      try {
        const res = await fetch(`${apiBase}/api/memory${qs}`);
        if (res.status === 404) {
          memBody.innerHTML = '<div class="fc-mem-hint">可直接對助理說「記住我偏愛近車站新飯店」來儲存偏好。</div>';
          return;
        }
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || res.statusText);
        const userItems = data.user || [];
        const tripItems = data.trip || [];
        const retros = data.retrospectives || [];
        if (!userItems.length && !tripItems.length && !retros.length) {
          memBody.innerHTML = '<div class="fc-mem-hint">尚無儲存的偏好或旅程記憶，可在下方新增。</div>';
          return;
        }
        let html = '';
        if (userItems.length) {
          html += '<div class="fc-mem-sec"><span>個人長期偏好</span>';
          html += userItems.map(it =>
            `<div class="fc-mem-row"><code>${escHtml(it.key)}</code><span>${escHtml(fmtMemVal(it.value))}</span><button type="button" class="fc-mem-del" data-scope="user" data-key="${escHtml(it.key)}" title="刪除">✕</button></div>`
          ).join('');
          html += '</div>';
        }
        if (tripItems.length) {
          html += '<div class="fc-mem-sec"><span>本趟旅程決策</span>';
          html += tripItems.map(it =>
            `<div class="fc-mem-row"><code>${escHtml(it.key)}</code><span>${escHtml(fmtMemVal(it.value))}</span><button type="button" class="fc-mem-del" data-scope="trip" data-key="${escHtml(it.key)}" title="刪除">✕</button></div>`
          ).join('');
          html += '</div>';
        }
        if (retros.length) {
          html += '<div class="fc-mem-sec"><span>過往旅程覆盤</span>';
          html += retros.map(r =>
            `<div class="fc-mem-row"><code>${escHtml(r.trip_id)}</code><span>${escHtml((r.pace_feedback || '') + (r.notes ? ' ' + r.notes : ''))}</span></div>`
          ).join('');
          html += '</div>';
        }
        memBody.innerHTML = html;
      } catch (e) {
        memBody.innerHTML = `<div class="fc-mem-hint">無法讀取記憶：${escHtml(e.message || '')}</div>`;
      }
    }

    memBtn.onclick = () => {
      drawer.hidden = !drawer.hidden;
      if (!drawer.hidden) loadMemoryDrawer();
    };
    memClose.onclick = () => { drawer.hidden = true; };

    memBody.addEventListener('click', async (ev) => {
      const del = ev.target.closest('.fc-mem-del');
      if (!del) return;
      const scope = del.dataset.scope;
      const key = del.dataset.key;
      const tid = currentTripId();
      const qs = (scope === 'trip' && tid) ? `?trip_id=${encodeURIComponent(tid)}` : '';
      try {
        await fetch(`${apiBase}/api/memory/${encodeURIComponent(scope)}/${encodeURIComponent(key)}${qs}`, {
          method: 'DELETE',
        });
        await loadMemoryDrawer();
      } catch (_) {}
    });

    memForm.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const scope = drawer.querySelector('#fcMemScope').value;
      const keyEl = drawer.querySelector('#fcMemKey');
      const valEl = drawer.querySelector('#fcMemVal');
      const key = keyEl.value.trim();
      const value = valEl.value.trim();
      if (!key || !value) return;
      const tid = currentTripId();
      if (scope === 'trip' && !tid) {
        if (typeof toast === 'function') toast('請先開啟一趟旅程再儲存旅程決策記憶', 'error');
        return;
      }
      try {
        const res = await fetch(`${apiBase}/api/memory`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ scope, key, value, trip_id: scope === 'trip' ? tid : null }),
        });
        if (res.status === 404) {
          drawer.hidden = true;
          submit(`請幫我記住${scope === 'trip' ? '這趟旅程' : '我的個人偏好'}：${key} = ${value}`);
          return;
        }
        if (res.ok) {
          keyEl.value = '';
          valEl.value = '';
          await loadMemoryDrawer();
        }
      } catch (_) {}
    });
  })();
})();
