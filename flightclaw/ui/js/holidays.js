(function () {
  const apiBase = (typeof API === 'string') ? API : window.location.origin;

  function escHol(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, c => (
      { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
    ));
  }

  function fmtHolDate(iso) {
    if (!iso) return '';
    try {
      return new Date(iso + 'T00:00:00').toLocaleDateString('zh-TW', { month: 'numeric', day: 'numeric', weekday: 'short' });
    } catch (e) { return iso; }
  }

  let _holLoaded = false;
  let _holData = null;

  /* 連假逐日展開，給「假期探索」的票價日曆疊國定假日用。
   *
   * /api/holidays 給的是區間（2027-02-04～2027-02-10），但日曆是一格一天，
   * 每格都要能回答「這天算不算連假」。展開一次存成 {日期: 資訊}，行事曆分頁
   * 與票價日曆共用同一份資料 —— 兩邊顯示的連假範圍不會有機會對不上。
   *
   * 用 UTC 逐日推進而不是本機時區：這個 app 也在非台灣時區跑過，本機有日光
   * 節約時間時 setDate(+1) 會在切換日多跳或少跳一天，整段連假就位移了。
   *
   * _holDays 的三個狀態要分清楚：null＝還沒載、{}＝載過但沒資料或失敗（不要
   * 一直重試）、有內容＝可用。票價日曆靠這個判斷要不要等資料回來再重畫一次。 */
  let _holDays = null;
  let _holDaysPromise = null;

  function isoUTC(d) {
    return d.toISOString().slice(0, 10);
  }

  function buildDayMap(entries) {
    const map = {};
    (entries || []).forEach(h => {
      if (!h.range_start || !h.range_end) return;
      const [sy, sm, sd] = h.range_start.split('-').map(Number);
      const [ey, em, ed] = h.range_end.split('-').map(Number);
      const end = Date.UTC(ey, em - 1, ed);
      for (let t = Date.UTC(sy, sm - 1, sd); t <= end; t += 86400000) {
        const iso = isoUTC(new Date(t));
        if (map[iso]) continue;   // 國定假日不該重疊；真重疊了先到先得，不靜靜蓋掉
        map[iso] = {
          name: h.name,
          year: h.year,
          start: h.range_start,
          end: h.range_end,
          days: h.days,
          note: h.note,
          isFirst: iso === h.range_start,
          isLast: iso === h.range_end,
        };
      }
    });
    return map;
  }

  /* 目前已知的連假逐日表；還沒載入回傳 null（呼叫端自己決定要不要等）。 */
  window.holidayDays = function () { return _holDays; };

  /* 官方已公布「完整年度行事曆」的年份。票價日曆用它分辨「這個月沒有國定連假」
   * 與「這一年的行事曆還沒公布」—— 後者被畫成前者，等於叫人放棄一段可能存在的
   * 假期。還沒載入時回空陣列，呼叫端就當作「不知道」處理。 */
  window.holidayPublishedYears = function () {
    return (_holData && _holData.published_years) || [];
  };

  /* 載入（並快取）連假逐日表。失敗就固定成空表 —— 日曆少了假日標記還是能用，
   * 不值得為了它擋住票價，也不該每次重畫都再打一次 API。 */
  window.ensureHolidayDays = function () {
    if (_holDays) return Promise.resolve(_holDays);
    if (_holDaysPromise) return _holDaysPromise;
    _holDaysPromise = (async () => {
      try {
        if (!_holData) {
          const res = await fetch(`${apiBase}/api/holidays`);
          const data = await res.json();
          if (!res.ok) throw new Error(data.detail || res.statusText);
          _holData = data;
          _holLoaded = true;
        }
        _holDays = buildDayMap(_holData.holidays);
      } catch (e) {
        _holDays = {};
      }
      return _holDays;
    })();
    return _holDaysPromise;
  };

  window.loadHolidayCalendar = async function () {
    const list = document.getElementById('hol-list');
    if (_holLoaded && _holData) { renderHolidays(_holData); return; }
    if (typeof notice === 'function') notice('hol-notice', '');
    list.innerHTML = '<div class="hol-empty">載入中…</div>';
    try {
      const res = await fetch(`${apiBase}/api/holidays`);
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || res.statusText);
      _holData = data;
      _holLoaded = true;
      _holDays = buildDayMap(data.holidays);
      renderHolidays(data);
    } catch (e) {
      list.innerHTML = '';
      if (typeof notice === 'function') notice('hol-notice', '無法載入行事曆：' + (e.message || ''));
    }
  };

  function renderHolidays(data) {
    const list = document.getElementById('hol-list');
    const items = data.holidays || [];
    if (!items.length) {
      list.innerHTML = '<div class="hol-empty">目前沒有資料</div>';
      return;
    }
    const nextIdx = items.findIndex(h => !h.is_past);
    const nextLabelEl = document.getElementById('hol-next-label');
    if (nextLabelEl) {
      nextLabelEl.textContent = nextIdx >= 0
        ? `${items[nextIdx].name} ${items[nextIdx].range_start.slice(5)}`
        : '—';
    }
    let html = '';
    let lastYear = null;
    items.forEach((h, idx) => {
      if (h.year !== lastYear) {
        html += `<div class="hol-year-sep">${h.year} 年（民國 ${h.year - 1911} 年）</div>`;
        lastYear = h.year;
      }
      const isNext = idx === nextIdx;
      html += `
        <div class="hol-card${h.is_past ? ' past' : ''}${isNext ? ' next' : ''}"
             data-start="${escHol(h.range_start)}" data-end="${escHol(h.range_end)}"
             data-name="${escHol(h.name)}" role="button" tabindex="0">
          <div class="hol-card-main">
            <div class="hol-card-name">
              ${escHol(h.name)}${isNext ? '<span class="hol-next-badge">🔜 最近</span>' : ''}
            </div>
            <div class="hol-card-range">${fmtHolDate(h.range_start)} → ${fmtHolDate(h.range_end)}</div>
            ${h.note ? `<div class="hol-card-note">${escHol(h.note)}</div>` : ''}
          </div>
          <div class="hol-days">${h.days} 天</div>
          <button type="button" class="btn btn-ghost btn-sm hol-go" title="帶著這段日期去搜尋航班">🔍 查機票</button>
        </div>`;
    });
    list.innerHTML = html;

    list.querySelectorAll('.hol-card').forEach(card => {
      const go = () => jumpToSearch(card.dataset.start, card.dataset.end, card.dataset.name);
      card.addEventListener('click', (ev) => {
        if (ev.target.closest('.hol-go')) return;  // 按鈕有自己的 handler，避免觸發兩次
        go();
      });
      card.addEventListener('keydown', (ev) => {
        if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); go(); }
      });
      const btn = card.querySelector('.hol-go');
      if (btn) btn.addEventListener('click', (ev) => { ev.stopPropagation(); go(); });
    });
  }

  function jumpToSearch(start, end, name) {
    // 直接呼叫 activateTab：搜尋現在收在「搜尋」群組底下，導覽列上沒有
    // 專屬按鈕可以點。group 子分頁列會由 nav-groups.js 的包裝自己跟上。
    if (typeof activateTab === 'function') activateTab('search');
    const dateEl = document.getElementById('s-date');
    const retEl = document.getElementById('s-return');
    const destEl = document.getElementById('s-dest');
    if (dateEl) { dateEl.value = start; dateEl.dispatchEvent(new Event('change', { bubbles: true })); }
    if (retEl) { retEl.value = end; retEl.dispatchEvent(new Event('change', { bubbles: true })); }
    if (destEl && !destEl.value) destEl.focus();
    if (typeof notice === 'function') {
      notice('search-notice', `已帶入「${escHol(name)}」的日期（${start} ～ ${end}），請填目的地後搜尋。`, 'ok');
    }
  }
})();
