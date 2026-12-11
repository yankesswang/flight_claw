const {test} = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');

test('homepage creation saves basic journey facts and preserves them when a save fails', async () => {
  const values = {'nt-origin':'KHH','nt-dest':'KIX','nt-depart':'2027-03-01','nt-return':'2027-03-05','nt-adults':'3','nt-rooms':'2','nt-name':'關西旅行'};
  const fields = new Map(Object.entries(values).map(([id,value])=>[id,{value}]));
  for (const id of ['nt-save-error','nt-saving']) fields.set(id,{textContent:'',hidden:true});
  let options, resolveModal, payload, opened, attempts=0, closed=0, readyResolve;
  const ready = new Promise(resolve=>{readyResolve=resolve});
  const confirm={disabled:false}, cancel={disabled:false};
  const context = {
    document:{readyState:'loading',addEventListener(){},getElementById:id=>fields.get(id),querySelector:selector=>selector.includes('confirm')?confirm:cancel},
    CONFIG:{home_origin:'TPE'},escapeHtml:String,setupDateRangePair(){},toast(){},
    modalHost:()=>({setAttribute(){},removeAttribute(){}}),
    openModal:opts=>{options=opts;readyResolve();return new Promise(resolve=>resolveModal=resolve)},
    closeModal:value=>{closed++;resolveModal(value)},
    planPost:async(path,body)=>{assert.equal(path,'/api/trips');payload=body;if(++attempts===1)throw new Error('offline');return{id:'same-journey',name:body.name}},
  };
  context.window=context;
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(require.resolve('../../flightclaw/ui/js/trips.js'),'utf8'),context);
  context.tripAirportLabels=async()=>({KHH:'高雄',KIX:'大阪'});
  context.tripParseAirport=value=>value;
  context.tripFieldError=(id,message)=>!message;
  context.openTrip=async(id,view)=>{opened={id,view}};
  const pending=context.openNewTripModal();
  await ready;
  await options.onConfirm();
  assert.equal(closed,0);
  assert.match(fields.get('nt-save-error').textContent,/資料已保留/);
  assert.equal(fields.get('nt-dest').value,'KIX');
  assert.equal(confirm.disabled,false);
  await options.onConfirm();
  await pending;
  assert.deepEqual(JSON.parse(JSON.stringify(payload)),{origin:'KHH',destination:'KIX',depart_date:'2027-03-01',return_date:'2027-03-05',adults:3,rooms:2,name:'關西旅行'});
  assert.deepEqual(opened,{id:'same-journey',view:'overview'});
  assert.equal(closed,1);
});
