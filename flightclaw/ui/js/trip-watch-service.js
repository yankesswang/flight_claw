/* Existing tracks are reused; the trip relation is persisted separately from booking facts. */
(function (root) {
  const service = {
    flights(trip, rows) {
      return (rows || []).filter(f => f.origin === trip.origin && f.destination === trip.destination &&
        f.date === trip.depart_date && (f.return_date || '') === (trip.return_date || ''));
    },
    stays(trip, rows) {
      return (rows || []).filter(row => {
        const s = row.track;
        return s && s.city_code === (trip.city_code || trip.destination) &&
          s.checkin >= trip.depart_date && (!trip.return_date || s.checkout <= trip.return_date) &&
          s.adults === trip.adults && s.rooms === trip.rooms;
      });
    },
    async attach(client, tripId, kind, trackId) {
      if (!['flight', 'stay'].includes(kind) || !trackId) throw new Error('請選擇有效的追蹤');
      return client.patch(`/api/trips/${encodeURIComponent(tripId)}`, {
        [kind === 'flight' ? 'flight_id' : 'stay_track_id']: trackId,
      });
    },
    async flight(client, trip, target) {
      const rows = await client.get('/api/flights');
      const existing = service.flights(trip, rows)[0];
      let track = existing;
      if (!track) {
        try {
          track = await client.post('/api/flights', {
            origin: trip.origin, destination: trip.destination, date: trip.depart_date,
            return_date: trip.return_date || null, cabin: 'ECONOMY', stops: 'ANY',
            target_price: target, board: trip.name,
          });
        } catch (error) {
          // Another view may have added it while the initial request was in flight.
          track = service.flights(trip, await client.get('/api/flights'))[0];
          if (!track) throw error;
        }
      }
      await service.attach(client, trip.id, 'flight', track.id);
      return track;
    },
    async stay(client, trip, values) {
      const rows = await client.get('/api/stays/tracks');
      const bands = (rows.tracks || []).map(row => row.track);
      const conflict = bands.find(s => s.kind === 'band' && !s.area_id && s.city_code === values.city &&
        s.checkin === values.checkin && s.checkout === values.checkout && s.adults === trip.adults && s.rooms !== trip.rooms);
      if (conflict) throw new Error(`相同日期與人數的房價帶追蹤已使用 ${conflict.rooms} 間房；請選擇其他追蹤或調整日期，以保留原追蹤條件`);
      let track = bands.find(s => s.kind === 'band' &&
        !s.area_id && s.city_code === values.city && s.checkin === values.checkin && s.checkout === values.checkout &&
        s.adults === trip.adults && s.rooms === trip.rooms);
      if (!track) track = await client.post('/api/stays/tracks', {
        kind: 'band', city: values.city, checkin: values.checkin, checkout: values.checkout,
        adults: trip.adults, rooms: trip.rooms, target_nightly: values.target, board: trip.name,
      });
      await service.attach(client, trip.id, 'stay', track.id);
      return track;
    },
  };
  if (typeof module === 'object' && module.exports) module.exports = service;
  else root.TripWatchService = service;
})(typeof window !== 'undefined' ? window : globalThis);
