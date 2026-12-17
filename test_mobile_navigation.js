#!/usr/bin/env node
// Real phone navigation/state helpers. Existing note objects must never be replaced by UI routing.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const source=fs.readFileSync(path.join(__dirname,'glyph_shell.js'),'utf8');
const fragment=(start,end)=>{const a=source.indexOf(start),b=source.indexOf(end,a+start.length);assert.ok(a>=0&&b>a);return source.slice(a,b);};
function harness(){
  const calls={render:0,detach:0,flush:0,workspace:0},draft={title:'My note',body:'An unsaved idea',revision:7};
  const A={notes:[],renderNote(){calls.main=(calls.main||0)+1;},note:draft,user:'alice',editable:true,online:true,saveState:'saved',statusRefresh(){},async flush(){calls.flush++;return false;}};
  const W={root:{hidden:true},workspace:null};let document=null;
  const S={area:'personal',screen:'note',panel:'details',nav:false,focus:true,render(){calls.render++;},sync(){},renderBar(){},renderNav(){},formatVisibility(){},renderContext(){},hydrateDocument(){},formatVisibility(){}};
  const context={S,A,W,window:{GlyphDiary:{detach(){calls.detach++;},mount(){}}},mobile:{matches:true},doc:()=>document,document:{querySelector(){return null;}},history:{replaceState(){}},Error};
  vm.createContext(context);
  for(const [start,end] of [['  S.showNotes=','  S.animatePage='],['  S.switchArea=','  S.navigate='],['  S.saveLabel=','  S.paintPhoneSave='],['  S.noteRendered=','  S.hydrateDocument=']])vm.runInContext(fragment(start,end),context);
  return {S,A,W,calls,draft,setPhone(value){context.mobile.matches=value;},setDocument(value){document=value;}};
}
let checks=0;
async function check(name,run){await run();checks++;console.log('  ok  '+name);}
(async()=>{
  await check('Notes opens the one full-screen navigator without replacing a draft',()=>{const {S,A,calls,draft}=harness();S.showNotes();assert.equal(S.screen,'notes');assert.equal(S.nav,true);assert.equal(S.panel,null);assert.equal(S.focus,false);assert.equal(A.note,draft);assert.equal(A.note.body,'An unsaved idea');assert.equal(calls.flush,0);});
  await check('a background repaint cannot force the user out of the notes list',()=>{const {S,A,draft}=harness();S.showNotes();S.noteRendered();assert.equal(S.screen,'notes');assert.equal(S.nav,true);assert.equal(A.note,draft);});
  await check('opening a chosen note returns to the editor and closes navigation',()=>{const {S}=harness();S.showNotes();S.noteOpened();assert.equal(S.screen,'note');assert.equal(S.nav,false);});
  await check('opening a note exits the personal planner on desktop and phone',()=>{const {S,W}=harness();S.screen='planner';W.root.hidden=false;S.noteOpened();assert.equal(S.screen,'note');assert.equal(W.root.hidden,true);});
  await check('desktop Personal Notes exits an empty planner through the canonical empty view',async()=>{const {S,A,calls,setPhone}=harness();setPhone(false);S.screen='planner';A.note=null;await S.switchArea('personal');assert.equal(S.screen,'note');assert.equal(calls.main,1);});
  await check('creating a note leaves the list only when the canonical creation succeeds',async()=>{
    const {S}=harness();S.showNotes();let ref='old',blocked=true;
    const bridge=fs.readFileSync(path.join(__dirname,'glyph_app_bridge.js'),'utf8');
    const start=bridge.indexOf('  newNote = async function'),end=bridge.indexOf('  renderMain =',start);
    let route='';const context={newNote:null,activeRef:()=>ref,creating:async()=>{if(!blocked)ref='new';},window:{GlyphShell:S},history:{replaceState(a,b,value){route=value;}}};
    vm.runInNewContext(bridge.slice(start,end),context);
    await context.newNote();assert.equal(S.screen,'notes');assert.equal(route,'');blocked=false;await context.newNote();assert.equal(S.screen,'note');assert.equal(S.nav,false);assert.equal(route,'#/n/new');
  });
  await check('a shared document never inherits the personal notes home state',()=>{const {S,setDocument,W}=harness();S.showNotes();setDocument({id:'doc',workspace:'team'});W.workspace={id:'team'};S.noteRendered();assert.equal(S.area,'workspace');assert.equal(S.screen,'note');});
  await check('a workspace switch is blocked when the canonical save guard rejects it',async()=>{const {S,A,calls,draft}=harness();await assert.rejects(S.switchArea('workspace'),/Save or resolve/);assert.equal(S.area,'personal');assert.equal(A.note,draft);assert.equal(calls.flush,1);});
  await check('the phone save indicator preserves offline, failure and conflict states',()=>{const {S,A}=harness();assert.equal(S.saveLabel(),'All changes saved');A.online=false;assert.equal(S.saveLabel(),'Offline');A.online=true;A.saveState='error';assert.equal(S.saveLabel(),'Retry save');A.saveState='conflict';assert.equal(S.saveLabel(),'Resolve changes');A.editable=false;assert.equal(S.saveLabel(),'Read only');});
  console.log('\n'+checks+' mobile navigation checks passed.');
})().catch(error=>{console.error(error);process.exitCode=1;});
