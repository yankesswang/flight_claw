const {test} = require('node:test');
const assert = require('node:assert/strict');
const model = require('../../flightclaw/ui/js/journey-model.js');
const fs = require('node:fs');
const vm = require('node:vm');

test('home prioritizes a trip in progress and excludes completed trips', () => {
  const trips = [{id:'past',phase:'done',depart_date:'2026-01-01'}, {id:'future',phase:'planning',depart_date:'2026-12-01'}, {id:'now',phase:'travelling',depart_date:'2026-11-01'}];
  assert.equal(model.nextTrip(trips).id, 'now');
  assert.equal(model.nextTrip(trips.slice(0,1)), null);
  assert.equal(trips[0].id, 'past');
});
test('next action follows actual booking, lodging, and preparation state', () => {
  assert.equal(model.nextAction({trip:{phase:'planning'}}).view, 'bookings');
  const data = {trip:{phase:'booked',outbound_dep:'2027-01-29'},stay_coverage:{nights:4,covered:3}};
  assert.equal(model.nextAction(data).view, 'itinerary');
  data.stay_coverage.covered = 4;
  data.checklist_summary = {overdue:1};
  assert.equal(model.nextAction(data).view,'prep');
  data.trip.phase = 'travelling';
  assert.equal(model.nextAction(data).view,'itinerary');
  data.trip.phase = 'done';
  assert.equal(model.nextAction(data).view,'money');
});
test('exploration shows each destination once at its cheapest observed dates', () => {
  const deal = (dest, price, depart='2027-01-01') => ({dest, total_twd:price,depart,return:'2027-01-05'});
  const deals = [deal('KIX',20000),deal('ICN',10000),deal('KIX',12000,'2027-01-02'),deal('BAD',NaN),deal('ZERO',0),{dest:'NO_DATE',total_twd:1}];
  assert.deepEqual(model.ideas(deals).map(d=>[d.dest,d.total_twd,d.depart]),[['ICN',10000,'2027-01-01'],['KIX',12000,'2027-01-02']]);
});
test('deep links distinguish journey content from tracking categories', () => {
  assert.deepEqual(model.route('#/trip/my-trip/itinerary'),{page:'trip'});
  assert.deepEqual(model.route('#/tracking/stay'),{page:'tracking',kind:'stay'});
  assert.deepEqual(model.route('#/tracking/invalid'),{page:'tracking',kind:'flight'});
  assert.deepEqual(model.route('#/new'),{page:'plan'});
  assert.deepEqual(model.route('#/journeys'),{page:'today'});
});
test('an unfinished board request cannot navigate away from the user’s next page', async () => {
  let complete, boards = [], switched = 0;
  const context = {
    document:{readyState:'loading',addEventListener(){},querySelectorAll(){return []},getElementById(){return {classList:{add(){}}}}},
    scopeItems:()=>boards,
    loadBoardCounts:()=>new Promise(resolve=>{complete=()=>{boards=[{key:'board:test',kind:'board'}];resolve()}}),
    renderScopeItems(){},switchTrendScope(){switched++}, loadToday(){},
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(require.resolve('../../flightclaw/ui/js/boot.js'),'utf8'),context);
  const pending = context.activateNav('tracking');
  context.activateTab('today');
  complete();
  assert.equal(await pending,false);
  assert.equal(switched,0);
});

test('journey workflow moves from flight tracking to stay tracking to itinerary without buying', () => {
  const trip = {phase:'planning', status:'planning'};
  assert.equal(model.nextAction({trip}).track, 'flight');
  trip.flight_id = 'route-1';
  assert.equal(model.nextAction({trip}).track, 'stay');
  trip.stay_track_id = 'hotel-1';
  assert.equal(model.nextAction({trip}).view, 'itinerary');
  assert.equal(trip.status, 'planning');
  assert.equal(model.nextAction({trip:{phase:'planning',flight_id:'same-day',depart_date:'2027-03-01',return_date:'2027-03-01'}}).view,'itinerary');
});

test('journey calendar includes both travel boundaries across months and leap day', () => {
  const trips = [
    {id:'cross',depart_date:'2028-02-28',return_date:'2028-03-02'},
    {id:'one-way',depart_date:'2028-02-29'},
    {id:'invalid',depart_date:'2028-02-30'},
  ];
  const feb = model.calendarMonth(trips, '2028-02', '2028-02-01');
  assert.equal(feb.days.length, 29);
  assert.equal(feb.offset, 1);
  assert.deepEqual(feb.days[28].trips.map(t=>t.id), ['cross','one-way']);
  const march = model.calendarMonth(trips, '2028-03', '2028-02-01');
  assert.deepEqual(march.days[0].trips.map(t=>t.id), ['cross']);
  assert.equal(march.days[1].trips.length, 1);
  assert.equal(march.days[2].trips.length, 0);
  assert.equal(trips[0].id, 'cross');
});

test('calendar starts on the next travel month or latest past trip, with an empty fallback', () => {
  const trips = [{depart_date:'2026-12-30',return_date:'2027-01-03'}, {depart_date:'2025-05-01'}];
  assert.equal(model.calendarMonth(trips, null, '2026-11-16').month, '2026-12');
  assert.equal(model.calendarMonth(trips, null, '2027-01-02').month, '2027-01');
  assert.equal(model.calendarMonth(trips, null, '2027-02-01').month, '2026-12');
  const empty = model.calendarMonth([], null, '2026-11-16');
  assert.equal(empty.month, '2026-11');
  assert.ok(empty.days.every(d=>!d.trips.length));
  assert.equal(model.calendarMonth(trips, 'invalid', '2026-11-16').month, '2026-12');
});
