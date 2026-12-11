const {test} = require('node:test');
const assert = require('node:assert/strict');
const watches = require('../../flightclaw/ui/js/trip-watch-service.js');
const trip = {id:'trip/one',name:'大阪',origin:'KHH',destination:'KIX',city_code:'OSA',depart_date:'2027-03-01',return_date:'2027-03-05',adults:3,rooms:2};
const flight = {id:'flight-1',origin:'KHH',destination:'KIX',date:'2027-03-01',return_date:'2027-03-05'};

test('matching a track requires the same origin, destination, and full date pair', () => {
  assert.deepEqual(watches.flights(trip,[flight,{...flight,id:'other-origin',origin:'TPE'},{...flight,id:'one-way',return_date:null}]),[flight]);
});
test('an existing route is linked to the exact journey without booking or another price search', async () => {
  let linked;
  const client = {get:async()=>[flight],post:async()=>assert.fail('must not create duplicate route'),patch:async(path,body)=>{linked={path,body}}};
  await watches.flight(client,trip,null);
  assert.deepEqual(linked,{path:'/api/trips/trip%2Fone',body:{flight_id:'flight-1'}});
});
test('a new route inherits journey parameters and only links after successful creation', async () => {
  let payload, patch;
  const client = {get:async()=>[],post:async(path,body)=>{assert.equal(path,'/api/flights');payload=body;return {id:'new'}},patch:async(path,body)=>{patch=body}};
  await watches.flight(client,trip,8000);
  assert.equal(payload.origin,'KHH');assert.equal(payload.return_date,trip.return_date);assert.equal(payload.target_price,8000);
  assert.deepEqual(patch,{flight_id:'new'});
  assert.equal(payload.status,undefined);
});
test('retry after a failed journey link reuses the created route', async () => {
  let tracks=[], creates=0, attempts=0;
  const client={get:async()=>tracks,post:async()=>{creates++;tracks=[flight];return flight},patch:async()=>{if(++attempts===1)throw new Error('offline')}};
  await assert.rejects(watches.flight(client,trip,null),/offline/);
  await watches.flight(client,trip,null);
  assert.equal(creates,1);assert.equal(attempts,2);
});
test('a failed route creation never changes a journey', async () => {
  const client={get:async()=>[],post:async()=>{throw new Error('provider failed')},patch:async()=>assert.fail('must not link failed request')};
  await assert.rejects(watches.flight(client,trip,null),/provider failed/);
});
test('stay candidates respect city, journey dates, people, and room count', () => {
  const track={id:'stay-1',city_code:'OSA',checkin:'2027-03-02',checkout:'2027-03-04',adults:3,rooms:2};
  const rows=[{track},{track:{...track,id:'wrong-city',city_code:'TYO'}},{track:{...track,id:'outside',checkout:'2027-03-06'}},{track:{...track,id:'wrong-rooms',rooms:1}}];
  assert.deepEqual(watches.stays(trip,rows),[rows[0]]);
});
test('city price tracking uses journey occupancy and is not a hotel booking', async () => {
  let payload, linked;
  const values={city:'OSA',checkin:'2027-03-02',checkout:'2027-03-04',target:3000};
  const client={get:async()=>({tracks:[]}),post:async(path,body)=>{assert.equal(path,'/api/stays/tracks');payload=body;return{id:'stay-1'}},patch:async(path,body)=>{linked=body}};
  await watches.stay(client,trip,values);
  assert.equal(payload.kind,'band');assert.equal(payload.adults,3);assert.equal(payload.rooms,2);
  assert.equal(payload.booked_price,undefined);assert.deepEqual(linked,{stay_track_id:'stay-1'});
});
test('retry preserves an existing city track and its notification settings', async () => {
  let linked;
  const track={id:'stay-1',kind:'band',city_code:'OSA',checkin:'2027-03-02',checkout:'2027-03-04',adults:3,rooms:2,target_nightly:2000};
  const client={get:async()=>({tracks:[{track}]}),post:async()=>assert.fail('must not overwrite existing track'),patch:async(path,body)=>{linked=body}};
  await watches.stay(client,trip,{city:'OSA',checkin:track.checkin,checkout:track.checkout,target:3000});
  assert.deepEqual(linked,{stay_track_id:'stay-1'});assert.equal(track.target_nightly,2000);
});
test('a room-count collision cannot silently overwrite another journey’s stay track', async () => {
  const existing={id:'shared',kind:'band',city_code:'OSA',checkin:'2027-03-02',checkout:'2027-03-04',adults:3,rooms:1};
  const client={get:async()=>({tracks:[{track:existing}]}),post:async()=>assert.fail('must preserve original occupancy'),patch:async()=>assert.fail('must not attach incompatible watch')};
  await assert.rejects(watches.stay(client,trip,{city:'OSA',checkin:existing.checkin,checkout:existing.checkout,target:null}),/保留原追蹤條件/);
  assert.equal(existing.rooms,1);
});
