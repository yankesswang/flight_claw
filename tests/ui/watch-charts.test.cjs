const {test} = require('node:test');
const assert = require('node:assert/strict');
const charts = require('../../flightclaw/ui/js/watch-charts.js');
const card = {price_twd:7000, baseline_twd:13000, discount_pct:46.2, sample_days:4,
  distribution:{min:10000,p25:11500,median:13000,p75:14500,max:16000},
  history:[{observed_at:'2026-11-10T00:00:00Z',price_twd:10000},{observed_at:'2026-11-16T00:00:00Z',price_twd:7000}]};

test('price zones use the same itinerary quartiles and require enough history',()=>{
  assert.equal(charts.zone(card).label,'歷史便宜區');
  assert.equal(charts.zone({...card,price_twd:13000}).label,'歷史中間區');
  assert.equal(charts.zone({...card,price_twd:16000}).label,'歷史偏高區');
  assert.equal(charts.zone({...card,sample_days:1}).label,'資料累積中');
  assert.doesNotMatch(charts.position({...card,sample_days:1}),/<svg/);
});

test('position and trend charts use readable mobile viewboxes and expose raw data',()=>{
  const position=charts.position(card,4,360), trend=charts.trend(card,360);
  assert.match(position,/viewBox="0 0 360 115"/);
  assert.match(position,/NT\$7,000/);
  assert.match(position,/歷史中位/);
  assert.match(trend,/viewBox="0 0 360 210"/);
  assert.match(trend,/查看每日報價數字/);
  assert.match(trend,/NT\$10,000/);
  assert.doesNotMatch(position+trend,/NaN|Infinity/);
});

test('flat histories render a finite scale instead of dividing by zero',()=>{
  const flat={...card,price_twd:10000,distribution:{min:10000,p25:10000,median:10000,p75:10000,max:10000},history:card.history.map(p=>({...p,price_twd:10000}))};
  assert.equal(charts.zone(flat).label,'與歷史價位持平');
  assert.doesNotMatch(charts.position(flat)+charts.trend(flat),/NaN|Infinity/);
});

test('country comparison shows an honest empty state and escapes user-facing names',()=>{
  const result=charts.countries([{country:'<script>',count:0,fresh_count:0,best:null}],null);
  assert.doesNotMatch(result,/<script>/);
  assert.match(result,/&lt;script&gt;/);
  assert.match(result,/尚未取得有效報價/);
});

const watch = {min_samples:4,min_discount_pct:15,min_saving_twd:500,budget_twd:null};
test('an ordinary discount leads with observe and the exact remaining price gap',()=>{
  const result=charts.decision({...card,destination_label:'大阪',price_twd:16494,baseline_twd:17820,discount_pct:7.4,sample_days:27,special_low:false,within_budget:true},watch);
  assert.equal(result.tone,'observe');
  assert.match(result.title,/還沒到特價/);
  assert.equal(result.threshold,15147);
  assert.equal(result.gap,1347);
});

test('strong visual recommendations require fresh evidence and the users budget',()=>{
  const eligible={...card,destination_label:'大阪',special_low:true,within_budget:true};
  assert.equal(charts.decision(eligible,watch).tone,'good');
  assert.equal(charts.decision({...eligible,stale:true},watch).tone,'unknown');
  assert.equal(charts.decision({...eligible,sample_days:1},watch).tone,'unknown');
  const over=charts.decision({...eligible,within_budget:false},{...watch,budget_twd:6000});
  assert.equal(over.tone,'observe');assert.match(over.title,/超出預算/);
  assert.equal(over.threshold,6000);
});

test('the displayed threshold honors both savings and discount and never invents a prediction',()=>{
  const result=charts.decision({...card,price_twd:9500,baseline_twd:10000,discount_pct:5}, {...watch,min_discount_pct:1,min_saving_twd:1000});
  assert.equal(result.threshold,9000);
  assert.equal(result.gap,500);
  const empty=charts.decision(null,watch);
  assert.equal(empty.threshold,null);assert.equal(empty.tone,'unknown');
  const flat=charts.decision({...card,price_twd:10000,baseline_twd:10000,discount_pct:0},{...watch,min_discount_pct:0,min_saving_twd:0});
  assert.equal(flat.threshold,9999);
});

test('position chart includes a reminder threshold even below the observed historical low',()=>{
  const result=charts.position(card,4,360,5000);
  assert.match(result,/viewBox="0 0 360 150"/);
  assert.match(result,/提醒門檻 NT\$5,000/);
  assert.match(result,/wd-svg-target/);
  assert.doesNotMatch(result,/NaN|Infinity/);
});

 test('first country quote displays its price while history accumulates',()=>{
  const result=charts.countries([{country:'韓國',comparable:false,best:{...card,sample_days:0,discount_pct:null}}],null);
  assert.match(result,/NT\$7,000/);
  assert.match(result,/歷史資料累積中/);
  assert.doesNotMatch(result,/待更新|便宜/);
 });
 test('stale country quote stays visible and is labeled',()=>{
  const result=charts.countries([{country:'韓國',comparable:false,best:{...card,stale:true}}],null);
  assert.match(result,/NT\$7,000/);
  assert.match(result,/上次報價 · 待重新查價/);
 });
