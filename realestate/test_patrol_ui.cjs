// Run with node --test realestate/test_patrol_ui.cjs. No credentials or network.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
function fixture() {
  const nodes=new Map(), calls=[];
  const document={getElementById(id){
    if (!nodes.has(id)) nodes.set(id,{style:{},classList:{toggle(k,value){this[k]=value}}});
    return nodes.get(id);
  }};
  let reply={lastRun:'2026/12/13 16:04',lastResult:'完了'};
  const env=vm.createContext({document, URLSearchParams, AbortController, setTimeout, clearTimeout,
    setInterval(){}, localStorage:{getItem(){return null},setItem(){}},
    async fetch(url,options) {
      assert.equal(options.cache,'no-store');
      const action=new URL(url).searchParams.get('action');
      calls.push(action);
      return {ok:true,json:async()=>action==='requestScrape'?{ok:true,requested:42}:reply};
    }
  });
  vm.runInContext(fs.readFileSync(__dirname+'/../docs/reins/workspace.js','utf8'),env);
  const patrol=env.createPatrol('', 'demo',()=>({gasUrl:'https://example.invalid',token:'demo'}),()=>calls.push('reload'));
  return {env,patrol,calls,nodes,set(data){reply={...reply,...data}}};
}
test('JST schedule includes grace and overnight rollover',()=>{
  const {env}=fixture();
  for (const [time,expected] of [['08:29','13T16'],['08:30','14T08'],['12:30','14T12'],['16:30','14T16']]) {
    assert.equal(env.lastDuePatrol(Date.parse('2026-12-14T'+time+':00+09:00')),Date.parse('2026-12-'+expected+':00:00+09:00'));
  }
  assert.ok(Number.isNaN(env.patrolTime('2026/02/31 08:00')));
});
test('one request, no endless polling after failure, refresh on partial success',async()=>{
  const {patrol,calls,nodes,set}=fixture();
  set({status:'⚠️ 巡回失敗',requested:42,processed:42,pending:false});
  await Promise.all([patrol.request(),patrol.request()]);
  assert.equal(calls.filter(c=>c==='requestScrape').length,1);
  assert.equal(nodes.get('scrape-btn').disabled,false);
  assert.match(nodes.get('scrape-status').textContent,/巡回失敗/);
  assert.ok(!calls.includes('reload'));
  set({status:'⚠️ 一部取得失敗'});
  await patrol.request();
  assert.equal(calls.filter(c=>c==='reload').length,1);
});
test('partial results and cache warning survive a status refresh',async()=>{
  const {env,patrol,nodes,set}=fixture();
  vm.runInContext("Date.now=()=>Date.parse('2026-12-14T08:30:00+09:00')",env);
  const run=nodes.get('last-run');
  await patrol.refresh();
  assert.match(run.textContent,/遅れ/);
  set({lastRun:'2026/12/14 08:02',lastResult:'未取得'});
  await patrol.refresh();
  assert.ok(run.classList.warn);
  patrol.listState('保存済みの一覧');
  set({lastResult:'完了'});
  await patrol.refresh();
  assert.match(run.textContent,/保存済み/);
  patrol.listState('');
  assert.equal(run.classList.warn,false);
});
test('revalidate the workspace, bypass data requests and use offline fallback',async()=>{
  const calls=[],events={};
  const scope='https://example.invalid/portal/';
  const self={registration:{scope},addEventListener(name,fn){events[name]=fn}};
  vm.runInNewContext(fs.readFileSync(__dirname+'/../docs/reins/sw.js','utf8'),{
    self,URL,fetch:async (r,opts)=>{
      calls.push(opts.cache);
      if(opts.cache==='no-cache') throw Error('offline');
      return {ok:true};
    }
  });
  const visit=async(url,destination)=>{
    let task;
    events.fetch({request:{url,destination,method:'GET',mode:'cors'},respondWith(p){task=p}});
    return task;
  };
  await visit(scope+'data','');
  await visit('https://different.invalid/portal/workspace.js','script');
  await visit('https://example.invalid/other/watch.js','script');
  assert.deepEqual(calls,[]);
  assert.ok((await visit(scope+'watch.js?v=4','script')).ok);
  assert.deepEqual(calls,['no-cache','force-cache']);
});
