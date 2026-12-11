const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
function viewContext(){
  const context={escapeHtml:String,icon:()=>'',document:{addEventListener(){}},window:{}};
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(require.resolve('../../flightclaw/ui/js/itinerary-view.js'),'utf8'),context);
  return context;
}
test('a clean itinerary does not show a redundant success report',()=>{
  const context=viewContext();
  assert.equal(context.itvAuditHtml({problemDays:new Set(),overflowCount:0,duplicates:[]},[]),'');
});
test('actual issues retain their count and direct navigation',()=>{
  const context=viewContext();
  const html=context.itvAuditHtml({problemDays:new Set([3]),overflowCount:2,duplicates:[]},[]);
  assert.match(html,/1 天需確認/);
  assert.match(html,/itvJumpToDay\(3\)/);
  assert.match(html,/候補 2 項/);
  assert.doesNotMatch(html,/itv-audit-stats/);
});
test('the overview map is optional and retains its factual scope',()=>{
  const context=viewContext();
  const html=context.itvShapeHtml({days:[{},{}],areas:[{name:'大阪',kind:'base',days:[1,2],stops:4}]});
  assert.match(html,/<details class="itv-shape"/);
  assert.doesNotMatch(html,/<details[^>]*\sopen(?:\s|>)/);
  assert.match(html,/2 天 · 1 個區域/);
  assert.doesNotMatch(html,/日次的顏色/);
});
test('jumping to an issue reveals that day’s actual warning',()=>{
  const context=viewContext();
  let focused=false,scrolled=false;
  const alerts={open:false};
  context.document.getElementById=()=>({querySelector:()=>alerts,scrollIntoView(){scrolled=true},focus(){focused=true}});
  context.document.querySelectorAll=()=>[];
  context.itvJumpToDay(3);
  assert.equal(alerts.open,true);assert.equal(scrolled,true);assert.equal(focused,true);
});
test('daily reminders preserve both opening-hour warnings and duplicate-place facts',()=>{
  const context=viewContext();
  const html=context.itvDayHtml({day_index:1,date:'2027-01-01',totals:{},items:[],overflow:[],meals:[],bookings:[],warnings:['景點 16:00 關門'],area:{name:'大阪',why:'區域介紹'}}, {problemDays:new Set([1]),duplicates:[[{name:'大阪城',day:1},{name:'大阪城',day:3}]]});
  assert.match(html,/2 項提醒/);
  assert.match(html,/景點 16:00 關門/);
  assert.match(html,/大阪城：與第 3 天重複/);
  assert.match(html,/<details class="itv-day-alerts">/);
  assert.match(html,/<summary>區域簡介<\/summary>/);
});
