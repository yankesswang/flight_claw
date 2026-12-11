/* Journey-scoped entry to the existing flight and accommodation trackers. */
(function () {
  'use strict';
  const $ = id => document.getElementById(id);
  const esc = value => escapeHtml(String(value ?? ''));
  const client = { get: path => planGet(path), post: (path, body) => planPost(path, body), patch: (path, body) => planPatch(path, body) };
  const field = (id, label, input) => `<div class="nt-field"><label for="${id}">${label}</label>${input}</div>`;
  let loading = 0;

  function panel(data) {
    const t = data.trip;
    return `<section class="jw-section" aria-labelledby="jw-title"><div class="jp-section-heading"><div><h2 id="jw-title">價格追蹤</h2></div></div>
      <div class="jw-grid">${[['flight','plane','機票',t.flight_id],['stay','hotel','住宿',t.stay_track_id]].map(([kind,glyph,label,id]) => `<article class="jw-card ${id ? '' : 'ja-watch-empty'}"><div class="jw-card-head">${icon(glyph,{size:20})}<h3>${label}追蹤</h3><span>${id ? '追蹤中' : '未追蹤'}</span></div><div id="jw-${kind}-state" class="jw-state">${id ? '正在讀取追蹤內容…' : kind === 'flight' ? `${esc(t.origin)} → ${esc(t.destination)}<br>${esc(t.depart_date)}${t.return_date ? ` — ${esc(t.return_date)}` : ' · 單程'}` : `<strong class="ja-stay-location">${esc(t.destination_label || t.city_code || t.destination)}</strong><span>${t.adults} 人 · ${t.rooms} 間房</span>`}</div><button type="button" class="btn ${id ? 'btn-ghost' : 'btn-primary'}" onclick="TripWatches.add('${kind}')">${id ? '更換追蹤' : `＋ 新增${label}追蹤`}</button></article>`).join('')}</div>
      <div class="jw-next"><button type="button" class="jp-text-button" onclick="switchTripView('itinerary')">規劃行程 →</button></div></section>`;
  }
  async function load(trip) {
    const token = ++loading;
    await Promise.allSettled([
      trip.flight_id && client.get('/api/flights').then(rows => {
        if (token !== loading || currentTrip?.trip.id !== trip.id) return;
        const host = $('jw-flight-state'); if (!host) return;
        const f = rows.find(row => row.id === trip.flight_id);
        host.innerHTML = f ? `<strong>${esc(f.origin)} → ${esc(f.destination)}</strong><span>${esc(f.date)}${f.return_date ? ` — ${esc(f.return_date)}` : ' · 單程'}</span>${f.current_price?.best_price != null ? `<div class="ja-watch-price"><small>觀測票價</small><b>${esc(planMoney(f.current_price.best_price))}</b></div>` : '<span>等待報價</span>'}${f.alert_summary ? `<details class="jw-rule"><summary>通知條件</summary><small>${esc(f.alert_summary)}</small></details>` : ''}` : '原本的機票追蹤已不存在，請重新選擇。';
      }).catch(() => { if (token === loading && $('jw-flight-state')) $('jw-flight-state').textContent = '暫時無法讀取機票追蹤，請重新整理。'; }),
      trip.stay_track_id && client.get('/api/stays/tracks').then(data => {
        if (token !== loading || currentTrip?.trip.id !== trip.id) return;
        const host = $('jw-stay-state'); if (!host) return;
        const row = data.tracks.find(row => row.track.id === trip.stay_track_id);
        const s = row?.track;
        host.innerHTML = s ? `<strong>${esc(row.property?.name || s.city_name || s.city_code)}${s.kind === 'property' ? '' : ' · 房價帶'}</strong><span>${esc(s.checkin)} — ${esc(s.checkout)}</span><span>${s.adults} 人 · ${s.rooms} 間房</span><small>${s.kind === 'property' ? row.latest?.nightly_twd != null ? `最近觀測 ${esc(planMoney(row.latest.nightly_twd))}／晚` : '尚無報價，等待更新' : '城市房價帶'}</small>` : '原本的住宿追蹤已不存在，請重新選擇。';
      }).catch(() => { if (token === loading && $('jw-stay-state')) $('jw-stay-state').textContent = '暫時無法讀取住宿追蹤，請重新整理。'; }),
    ]);
  }
  async function add(kind) {
    const trip = currentTrip?.trip;
    if (!trip) return;
    await switchTripView('bookings');
    let rows;
    try {
      rows = kind === 'flight' ? await client.get('/api/flights') : await client.get('/api/stays/tracks');
    } catch (error) { toast(`無法載入追蹤：${error.message}`, 'error'); return; }
    if (currentTrip?.trip.id !== trip.id) return;
    if (kind === 'stay') await ensureStayReference();
    const matches = kind === 'flight' ? TripWatchService.flights(trip, rows) : TripWatchService.stays(trip, rows.tracks);
    const selectedId = kind === 'flight' ? trip.flight_id : trip.stay_track_id;
    const candidates = matches.map(row => {
      const s = kind === 'flight' ? row : row.track;
      const label = kind === 'flight' ? `${s.origin} → ${s.destination} · ${s.date}` : `${row.property?.name || s.city_name || s.city_code}${s.kind === 'property' ? '' : ' · 城市房價帶'} · ${s.checkin} — ${s.checkout}`;
      return `<option value="${esc(s.id)}"${s.id === selectedId ? ' selected' : ''}>${esc(label)}</option>`;
    }).join('');
    const pending = openModal({
      title: `這趟旅程的${kind === 'flight' ? '機票' : '住宿'}追蹤`,
      bodyHtml: `<p class="jw-modal-context">${esc(trip.name)}<br>${esc(trip.depart_date)}${trip.return_date ? ` — ${esc(trip.return_date)}` : ''} · ${trip.adults} 人 · ${trip.rooms} 間房</p>
        ${field('jw-choice','追蹤項目',`<select id="jw-choice"><option value="new">${kind === 'flight' ? '這趟航線' : '城市房價帶（非指定飯店）'}</option>${candidates}</select>`)}
        <div id="jw-create-fields">${kind === 'flight' ? `<p class="jp-muted">${esc(trip.origin)} → ${esc(trip.destination)} · 首次查價</p>` : `${field('jw-city','住宿城市',`<input id="jw-city" value="${esc(trip.city_code || trip.destination)}" list="jw-cities"><datalist id="jw-cities">${Object.values(_cityMeta).map(c => `<option value="${esc(c.code)}">${esc(c.name)}</option>`).join('')}</datalist>`)}<div class="nt-row">${field('jw-in','入住','<input id="jw-in" type="date" value="'+esc(trip.depart_date)+'">')}${field('jw-out','退房','<input id="jw-out" type="date" value="'+esc(trip.return_date || '')+'">')}</div>`}
        ${field('jw-target',kind === 'flight' ? '目標票價（TWD／人，選填）' : '目標房價（TWD／晚，選填）','<input id="jw-target" type="number" min="1" step="1" placeholder="不限">')}</div>
        ${selectedId ? '<small class="jp-muted">原追蹤會保留</small>' : ''}
        <span id="jw-reuse" class="jw-reuse" hidden>沿用現有追蹤條件</span><p id="jw-error" role="alert"></p><p id="jw-saving" role="status" hidden>正在儲存追蹤，請稍候…</p>`,
      confirmLabel: '儲存追蹤',
      onConfirm: async () => {
        const confirm = document.querySelector('[data-modal="confirm"]');
        if (confirm.disabled) return;
        const choice = $('jw-choice').value;
        const targetText = $('jw-target').value;
        const target = targetText ? Number(targetText) : null;
        if (choice === 'new' && target !== null && (!Number.isFinite(target) || target <= 0)) { $('jw-error').textContent = '目標價格請填大於 0 的數字。'; $('jw-target').focus(); return; }
        const checkin = $('jw-in')?.value, checkout = $('jw-out')?.value;
        const city = kind === 'stay' ? stayCityOf(($('jw-city').value || '').trim().toUpperCase()) : null;
        if (kind === 'stay' && choice === 'new' && !city) { $('jw-error').textContent = '請從建議清單選擇有效的住宿城市。'; $('jw-city').focus(); return; }
        if (kind === 'stay' && choice === 'new' && (!checkin || !checkout || checkout <= checkin || checkin < trip.depart_date || trip.return_date && checkout > trip.return_date)) {
          $('jw-error').textContent = '請填寫旅程範圍內的入住與退房日期，退房須晚於入住。'; $('jw-out').focus(); return;
        }
        confirm.disabled = true; modalHost().setAttribute('aria-busy','true'); $('jw-saving').hidden = false; $('jw-error').textContent = '';
        const cancel = document.querySelector('[data-modal="cancel"]'); cancel.disabled = true;
        try {
          if (choice !== 'new') await TripWatchService.attach(client, trip.id, kind, choice);
          else if (kind === 'flight') await TripWatchService.flight(client, trip, target);
          else await TripWatchService.stay(client, trip, {city,checkin,checkout,target});
          modalHost().removeAttribute('aria-busy');
          closeModal(true);
        } catch (error) {
          $('jw-error').textContent = `尚未完成旅程關聯：${error.message}。可再次儲存，已建立的追蹤會沿用。`;
        } finally { modalHost().removeAttribute('aria-busy'); confirm.disabled = false; cancel.disabled = false; if ($('jw-saving')) $('jw-saving').hidden = true; }
      },
    });
    if (kind === 'flight' && matches.length && !selectedId) $('jw-choice').value = matches[0].id;
    $('jw-choice').focus();
    $('jw-choice').addEventListener('change', () => updateFields());
    const updateFields = () => {
      $('jw-create-fields').hidden = $('jw-choice').value !== 'new' || kind === 'flight' && matches.length > 0;
      if (kind !== 'stay') return;
      const city = stayCityOf(($('jw-city').value || '').trim().toUpperCase());
      const existing = rows.tracks.map(row => row.track).find(s => s.kind === 'band' && !s.area_id &&
        s.city_code === city && s.checkin === $('jw-in').value && s.checkout === $('jw-out').value && s.adults === trip.adults && s.rooms === trip.rooms);
      const field = $('jw-target');
      if (existing && $('jw-choice').value === 'new') { field.value = existing.target_nightly || ''; field.disabled = true; }
      else { if (field.disabled) field.value = ''; field.disabled = false; }
      $('jw-reuse').hidden = !existing || $('jw-choice').value !== 'new';
    };
    updateFields();
    if (kind === 'stay') { setupDateRangePair('jw-in','jw-out'); ['jw-city','jw-in','jw-out'].forEach(id => $(id).addEventListener('input', updateFields)); }
    if (await pending) {
      toast('已加入旅程','success');
      if (currentTrip?.trip.id === trip.id) await openTrip(trip.id,'bookings',{push:false});
    }
  }
  window.TripWatches = { panel, load, add };
})();
