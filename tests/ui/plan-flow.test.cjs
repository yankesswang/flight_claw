// Guards the intent-to-form handoff: a month is a search window, not a 30-night trip.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../../flightclaw/ui/js/plan.js'), 'utf8');
function handoff(parsed, initial = {}) {
  const fields = new Map(Object.entries(initial).map(([id, value]) => [id, { value }]));
  let view;
  const context = {
    document: {
      readyState: 'loading', addEventListener() {}, querySelectorAll() { return []; },
      getElementById(id) {
        if (!fields.has(id)) fields.set(id, { value: '' });
        return fields.get(id);
      },
    },
    notice() {}, CONFIG: { home_origin: 'TPE' },
  };
  context.window = context;
  vm.createContext(context);
  vm.runInContext(source, context);
  context.switchPlanView = selected => { view = selected; };
  vm.runInContext(`lastParse = ${JSON.stringify(parsed)}; applyParse();`, context);
  return { view, value: id => fields.get(id)?.value };
}

test('month + four nights keeps the month flexible and preserves party and destination', () => {
  const result = handoff({ mode: 'route', spec: {
    from_date: '2027-03-01', to_date: '2027-03-31', nights: 4,
    adults: 2, origin: 'TPE', destination: 'KIX', budget_twd: 20000,
  } });
  assert.equal(result.view, 'leave');
  assert.equal(result.value('lv-from'), '2027-03-01');
  assert.equal(result.value('lv-to'), '2027-03-31');
  assert.equal(result.value('lv-nmin'), 4);
  assert.equal(result.value('lv-nmax'), 4);
  assert.equal(result.value('lv-adults'), 2);
  assert.equal(result.value('lv-dest'), 'KIX');
  assert.ok(Number(result.value('lv-maxleave')) >= 4, 'an unrequested leave cap must not exclude weekdays');
});

test('explicit departure and return stay a specific route', () => {
  const result = handoff({ mode: 'route', spec: {
    origin: 'KHH', destination: 'KIX', depart_date: '2027-03-15', return_date: '2027-03-19', adults: 3,
  } });
  assert.equal(result.view, 'route');
  assert.equal(result.value('rt-origin'), 'KHH');
  assert.equal(result.value('rt-date'), '2027-03-15');
  assert.equal(result.value('rt-return'), '2027-03-19');
  assert.equal(result.value('rt-adults'), 3);
});

test('a new request without dates cannot inherit the prior route dates', () => {
  const result = handoff({ mode: 'route', spec: { destination: 'NRT', origin: 'TPE' } }, {
    'rt-date': '2027-01-01', 'rt-return': '2027-01-31',
  });
  assert.equal(result.value('rt-date'), '');
  assert.equal(result.value('rt-return'), '');
});
