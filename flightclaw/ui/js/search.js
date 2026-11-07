// ---- Search ----
let _lastSearchData = null;
let _lastSearchParams = null;
/* 結果要能畫在不只一個地方 —— 搜尋分頁一份，行程規劃的「單一航線」分頁一份。
   render 時記住是畫給誰的，換排序才不會把結果丟到另一個分頁的容器裡。 */
let _lastSearchOpts = null;
let _searchFlightSelections = new Map();
let _searchFlightSelectionSeq = 0;

async function doSearch() {
  const origin = document.getElementById('s-origin').value.trim().toUpperCase();
  const dest   = document.getElementById('s-dest').value.trim().toUpperCase();
  const date   = document.getElementById('s-date').value;
  const ret    = document.getElementById('s-return').value;
  const cabin  = document.getElementById('s-cabin').value;
  const stops  = document.getElementById('s-stops').value;

  // 住宿提示與機票搜尋並行，而且不因機票失敗而消失 —— 目的地是京都（UKY）
  // 這種沒有機場的城市時，機票搜尋必然失敗（甚至不必填出發地），但住宿照樣
  // 要能查、能追蹤。只有在有回程時才成立（沒有退房日就沒有晚數）。
  if (typeof renderSearchStayHint === 'function') renderSearchStayHint(dest, date, ret);

  if (!origin || !dest || !date) {
    notice('search-notice', dest && date && ret
      ? '沒填出發地，只查了住宿；要查機票請填出發地。'
      : '請填寫出發地、目的地和日期');
    return;
  }

  notice('search-notice', '');
  document.getElementById('search-results').innerHTML = '';
  setLoading('btn-search', true);

  try {
    const res = await fetch(`${API}/api/search`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({ origin, destination: dest, date, return_date: ret || null, cabin, stops, results: 6 }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || res.statusText);
    _lastSearchData = data;
    _lastSearchParams = { origin, dest, date, ret, cabin, stops };
    renderSearchResults(data, { origin, dest, date, ret, cabin, stops });
  } catch(e) {
    notice('search-notice', e.message);
  } finally {
    setLoading('btn-search', false);
  }
}

function minutesOf(time) {
  const match = String(time || '').match(/^(\d{1,2}):(\d{2})$/);
  if (!match) return 24 * 60 + 1;
  return Number(match[1]) * 60 + Number(match[2]);
}

function flightDepartureMinutes(f) {
  return minutesOf(f?.legs?.[0]?.departure_time);
}

function sortedFlights(flights, sortKey) {
  const items = (flights || []).slice();
  if (sortKey === 'departure') {
    return items.sort((a, b) =>
      flightDepartureMinutes(a) - flightDepartureMinutes(b) ||
      (a.price ?? Number.MAX_SAFE_INTEGER) - (b.price ?? Number.MAX_SAFE_INTEGER)
    );
  }
  return items.sort((a, b) =>
    (a.price ?? Number.MAX_SAFE_INTEGER) - (b.price ?? Number.MAX_SAFE_INTEGER) ||
    flightDepartureMinutes(a) - flightDepartureMinutes(b)
  );
}

function rerenderSearchResults() {
  if (_lastSearchData && _lastSearchParams) {
    renderSearchResults(_lastSearchData, _lastSearchParams, _lastSearchOpts || {});
  }
}

function rememberSearchFlight(f, params, label) {
  const key = `search-flight-${++_searchFlightSelectionSeq}`;
  _searchFlightSelections.set(key, { flight: f, params: { ...params }, label });
  return key;
}

function flightCard(f, params, label, { canPairStay = false } = {}) {
  const selectionKey = rememberSearchFlight(f, params, label);
  const legs = (f.legs || []).map(l => `
    <div class="leg">
      <span class="time">${l.departure_time}</span>
      <span class="airport">${l.departure_airport}</span>
      <span class="arrow">→</span>
      <span class="time">${l.arrival_time}</span>
      <span class="airport">${l.arrival_airport}</span>
      <span class="airline">${l.airline} ${l.flight_number}</span>
    </div>
  `).join('');

  return `
    <div class="card flight-card">
      <div class="card-header">
        <div>
          <div class="route">${label}</div>
          <div class="route-meta">${fmtDuration(f.duration)} · ${f.stops} 次中轉</div>
        </div>
        <!-- Google prices a round trip as a whole, so this figure is the whole
             itinerary, not this leg alone — label it so the 去程/回程 cards
             don't read as two fares waiting to be added together. -->
        <div class="price">${fmt(f.price)}<small>TWD${f.price_is_total ? ' 來回總價' : ''}</small></div>
      </div>
      <div class="legs">${legs}</div>
      <div class="flight-actions">
        ${f.booking_url ? `<a href="${f.booking_url}" target="_blank" class="btn btn-ghost btn-sm">訂票</a>` : ''}
        <button class="btn btn-track btn-sm" onclick="prefillTrack('${params.origin}','${params.dest}','${params.date}','${params.ret||''}','${params.cabin}','${params.stops||'ANY'}')">＋ 追蹤</button>
        ${canPairStay && params.ret ? `<button class="btn btn-primary btn-sm"
          onclick="openSearchFlightStay('${selectionKey}')">選這班・搭配住宿</button>` : ''}
      </div>
    </div>
  `;
}

function renderSearchResults(data, params, { host = 'search-results', sortId = 's-sort' } = {}) {
  const el = document.getElementById(host);
  if (!el) return;
  _lastSearchData = data; _lastSearchParams = params; _lastSearchOpts = { host, sortId };
  const { outbound = [], returns = [], mode } = data;
  const sortKey = document.getElementById(sortId)?.value || 'price';
  const sortedOutbound = sortedFlights(outbound, sortKey);
  const sortedReturns = sortedFlights(returns, sortKey);
  // 不清空：兩個分頁可能同時有畫好的結果，清掉會讓另一邊的「選這班」失效。
  if (_searchFlightSelections.size > 400) _searchFlightSelections = new Map();

  if (!outbound.length && !returns.length) {
    el.innerHTML = '<div class="empty">找不到航班，請嘗試不同日期或路線。</div>';
    return;
  }

  const outLabel = `${params.origin} → ${params.dest}`;
  const retLabel = `${params.dest} → ${params.origin}`;

  const total = outbound.length + returns.length;
  let html = `
    <div class="results-head">
      <div class="results-meta">
        <span><span class="results-count">${total}</span> 組搜尋結果</span>
        <span>${mode === 'round_trip' ? '來回航班' : '單程航班'} · ${params.cabin}</span>
      </div>
      <div class="results-controls">
        <span>排序</span>
        <select class="sort-control" onchange="document.getElementById('${sortId}').value=this.value;rerenderSearchResults()">
          <option value="price" ${sortKey === 'price' ? 'selected' : ''}>價格低到高</option>
          <option value="departure" ${sortKey === 'departure' ? 'selected' : ''}>出發時間早到晚</option>
        </select>
      </div>
    </div>
  `;

  if (outbound.length) {
    html += `<div class="leg-section-label" style="margin-bottom:10px">去程 · ${fmtDate(params.date)}</div>`;
    html += `<div class="results-grid">${sortedOutbound.map(f =>
      flightCard(f, params, outLabel, { canPairStay: mode === 'round_trip' })).join('')}</div>`;
  }

  if (returns.length) {
    html += `<hr class="divider">`;
    html += `<div class="leg-section-label" style="margin-bottom:10px">回程 · ${fmtDate(params.ret)}</div>`;
    html += `<div class="results-grid">${sortedReturns.map(f => flightCard(f, { ...params, origin: params.dest, dest: params.origin }, retLabel)).join('')}</div>`;
  }

  el.innerHTML = html;
}
