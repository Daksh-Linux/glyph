#!/usr/bin/env node
// Execute the real boot routine with deferred account/list data, not a copy of its routing policy.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const html=fs.readFileSync(path.join(__dirname,'index.html'),'utf8'),start=html.indexOf('(async () => {',html.indexOf('/* ---- boot ---- */')),end=html.indexOf('\n})();',start)+6;
assert.ok(start>0&&end>start);const boot=html.slice(start,end);
async function run(hash,last='first'){
  const calls={opened:[],main:0,lists:0},context={location:{hash},window:{location:{},dispatchEvent(){}},Event:function(){},ME:null,SHARED_ACCOUNT:false,notes:[],sharedNotes:[],activeId:null,
    fetch:async()=>({ok:true,json:async()=>({username:'alice',shared_account:false})}),syncViewport(){},lcLoadList:()=>[],renderList(){},renderBar(){},renderStatus(){},
    loadSharedList:async()=>{},async loadList(){calls.lists++;context.notes=[{id:'first'},{id:'second'}];},LC:{get:()=>last},isSharedRef:ref=>ref.startsWith('@'),makeRef:(owner,id)=>'@'+owner+'/'+id,
    async openNote(id){calls.opened.push(id);context.location.hash='#/n/'+id;},renderMain(){calls.main++;}};
  await vm.runInNewContext(boot,context);return {calls,context};
}
(async()=>{
  let result=await run('#/workspaces/team-one/settings');assert.deepEqual(result.calls.opened,[]);assert.equal(result.context.location.hash,'#/workspaces/team-one/settings');assert.equal(result.context.ME,'alice');assert.equal(result.calls.lists,1);console.log('  ok  a workspace reload keeps its route instead of opening a personal note');
  result=await run('#/planner');assert.deepEqual(result.calls.opened,[]);assert.equal(result.context.window.glyphPlannerReady,true);console.log('  ok  a personal planner reload does not open a remembered note');
  result=await run('#/n/second');assert.deepEqual(result.calls.opened,['second']);console.log('  ok  an explicit personal-note link still wins over the remembered note');
  result=await run('','@removed/private');assert.deepEqual(result.calls.opened,['first']);console.log('  ok  a revoked remembered share still falls back to an accessible note');
  console.log('\n4 boot navigation checks passed.');
})().catch(error=>{console.error(error);process.exitCode=1;});
