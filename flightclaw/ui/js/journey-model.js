/* Shared UI decisions. No requests, mutations or generated travel facts. */
(function (root) {
  'use strict';
  const model = {
    calendarMonth(trips, month, today) {
      const validDate = value => /^\d{4}-\d{2}-\d{2}$/.test(value || '') &&
        Number.isFinite(Date.parse(value + 'T00:00:00Z')) && new Date(value + 'T00:00:00Z').toISOString().slice(0, 10) === value;
      const dated = (trips || []).filter(t => validDate(t.depart_date)).slice()
        .sort((a, b) => a.depart_date.localeCompare(b.depart_date));
      const next = dated.find(t => (validDate(t.return_date) && t.return_date >= t.depart_date ? t.return_date : t.depart_date) >= today);
      const fallback = next ? (next.depart_date < today ? today : next.depart_date) : dated[dated.length - 1]?.depart_date || today;
      const selected = validDate(month + '-01') ? month : fallback.slice(0, 7);
      const start = new Date(selected + '-01T00:00:00Z');
      const count = new Date(Date.UTC(start.getUTCFullYear(), start.getUTCMonth() + 1, 0)).getUTCDate();
      const days = Array.from({ length: count }, (_, i) => {
        const date = selected + '-' + String(i + 1).padStart(2, '0');
        return { date, trips: dated.filter(t => t.depart_date <= date &&
          (validDate(t.return_date) && t.return_date >= t.depart_date ? t.return_date : t.depart_date) >= date) };
      });
      return { month: selected, offset: (start.getUTCDay() + 6) % 7, days };
    },
    nextTrip(trips) {
      return (trips || []).filter(t => t.phase !== 'done').slice().sort((a, b) =>
        Number(b.phase === 'travelling') - Number(a.phase === 'travelling') ||
        String(a.depart_date || '').localeCompare(String(b.depart_date || '')))[0] || null;
    },
    nextAction(data) {
      const t = data.trip || {};
      if (t.phase === 'done') return { view: 'money', title: '旅費結算', detail: '', label: '整理旅費' };
      if (t.phase === 'travelling') return { view: 'itinerary', title: '今日行程', detail: '', label: '查看每日行程' };
      const coverage = data.stay_coverage || {};
      if (!t.flight_id && !t.outbound_dep && t.status !== 'booked') return { view: 'bookings', track: 'flight', title: '機票尚未追蹤', detail: '', label: '新增機票追蹤' };
      if ((!t.return_date || t.return_date !== t.depart_date) && !t.stay_track_id && !(coverage.covered > 0) && !t.stay_name) return { view: 'bookings', track: 'stay', title: '住宿尚未追蹤', detail: '', label: '新增住宿追蹤' };
      if ((data.checklist_summary || {}).overdue > 0) return { view: 'prep', title: '待辦已逾期', detail: '', label: '查看行前準備' };
      return { view: 'itinerary', title: '規劃每日行程', detail: '', label: '安排每日行程' };
    },
    ideas(deals, limit = 8) {
      const seen = new Set();
      return (deals || []).filter(d => d.dest && d.depart && d.return && Number.isFinite(d.total_twd) && d.total_twd > 0)
        .slice().sort((a, b) => a.total_twd - b.total_twd)
        .filter(d => { if (seen.has(d.dest)) return false; seen.add(d.dest); return true; }).slice(0, limit);
    },
    route(hash) {
      const parts = String(hash || '').replace(/^#\/?/, '').split('/');
      if (parts[0] === 'trip' && parts[1]) return { page: 'trip' };
      const map = { radar: 'radar', journeys: 'today', explore: 'explore', new: 'plan', plan: 'plan', trips: 'trips', search: 'search', stays: 'stays', calendar: 'calendar', assistant: 'assistant', status: 'status', usage: 'usage', deals: 'deals' };
      if (parts[0] === 'tracking') return { page: 'tracking', kind: ['deals', 'flight', 'stay', 'fx'].includes(parts[1]) ? parts[1] : 'flight' };
      if (parts[0] === 'explore' && parts[1] === 'dates') return { page: 'explore', view: 'dates' };
      return map[parts[0]] ? { page: map[parts[0]] } : { page: 'today' };
    },
  };
  if (typeof module === 'object' && module.exports) module.exports = model;
  else root.JourneyModel = model;
})(typeof window !== 'undefined' ? window : globalThis);
