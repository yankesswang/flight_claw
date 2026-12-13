const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function setup() {
  const currentTrip = {
    trip: { depart_date: '2027-01-01', return_date: '2027-01-07' },
    stays: [
      { id: 1, name: '京都', checkin_date: '2027-01-01', checkout_date: '2027-01-03' },
      { id: 2, name: '大阪', checkin_date: '2027-01-05', checkout_date: '2027-01-07' },
    ],
  };
  const ctx = vm.createContext({ currentTrip, escapeHtml: String, icon: () => '' });
  vm.runInContext(fs.readFileSync(require.resolve('../../flightclaw/ui/js/bookings.js'), 'utf8'), ctx);
  return ctx;
}

test('night actions exclude checkout and return dates', () => {
  const ctx = setup();
  assert.match(ctx.bkNightHtml('2027-01-02'), /bkEditStay\(1\)/);
  assert.match(ctx.bkNightHtml('2027-01-03'), /bkEditStay\(null, '2027-01-03'\)/);
  assert.equal(ctx.bkNightHtml('2027-01-07'), '');
  ctx.currentTrip.stays[0].checkout_date = '2027-01-06';
  assert.match(ctx.bkNightHtml('2027-01-05'), /住宿重疊/);
});

test('a gap ends at the next check-in', async () => {
  const ctx = setup();
  let fields;
  Object.assign(ctx, {
    openModal: () => null, bkStayForm: () => '', bkLocatedLine() {},
    bkFill(values) { fields = values; },
  });
  await ctx.bkEditStay(null, '2027-01-03');
  assert.equal(fields['bk-s-in'], '2027-01-03');
  assert.equal(fields['bk-s-out'], '2027-01-05');
});
