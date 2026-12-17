#!/usr/bin/env node
// Execute the real inbox controller with synthetic HTTP responses; no browser or live accounts.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const source=fs.readFileSync(path.join(__dirname,'glyph_notifications.js'),'utf8');
const clone=value=>JSON.parse(JSON.stringify(value));
const item={id:1,workspace:'team-one',workspace_title:'Our team',entity:'task-one',kind:'task',parent:'',message:'A task for you',created:1,seen:0};
async function harness(push=false){
  const calls={requests:[],flushes:0,opens:[],entities:[],navigation:[],closed:0};
  const controls={feed:{username:'alice',notifications:[clone(item)],unread:1},registryUser:'alice',flush:true,error:null,pending:null,permission:'granted',pushEnabled:false,prompts:0,subscribed:0};
  const document={hidden:false,querySelector(){return null;},getElementById(){return null;},addEventListener(name,fn){calls[name]=fn;}};
  const W={async request(url,method='GET',data){calls.requests.push({url,method,data});if(url==='/api/workspaces')return {username:controls.registryUser,csrf:'fixture-csrf'};
    if(url==='/api/notifications'){if(controls.error)throw controls.error;if(controls.pending)return controls.pending;return clone(controls.feed);}
    if(url==='/api/notifications/read'){if(data.all){controls.feed.unread=0;controls.feed.notifications.forEach(row=>row.seen=1);}return {ok:true};}throw Error('Unexpected request');},
    modalClose(){calls.closed++;},async open(id){calls.opens.push(id);},navigate(...args){calls.navigation.push(args);},find(){return null;},async openEntity(id){calls.entities.push(id);}};
  const A={user:'alice',async flush(){calls.flushes++;return controls.flush;}};
  const window={GlyphWorkspaces:W,GlyphApp:A,GlyphShell:{}};
  const context={window,document,setInterval(fn){calls.tick=fn;},Error,Date,Math};
  if(push){
    let subscription=null;
    const registration={pushManager:{async getSubscription(){return subscription;},async subscribe(){controls.subscribed++;return subscription={endpoint:'https://fcm.googleapis.com/fcm/send/fixture',options:{},async unsubscribe(){subscription=null;return true;}};}}};
    context.navigator={serviceWorker:{async getRegistration(){return registration;},async register(){return registration;},ready:Promise.resolve(registration),addEventListener(){}}};
    context.Notification={async requestPermission(){controls.prompts++;return controls.permission;}};
    window.PushManager={};window.Notification=context.Notification;context.atob=value=>Buffer.from(value,'base64').toString('binary');
    const request=W.request;W.request=async(url,method='GET',data)=>{
      if(!url.startsWith('/api/push'))return request(url,method,data);calls.requests.push({url,method,data});
      if(url==='/api/push'&&method==='GET')return {available:true,public_key:Buffer.alloc(65,1).toString('base64url')};
      if(url==='/api/push'&&method==='POST'){controls.pushEnabled=true;return {ok:true};}
      if(url==='/api/push'&&method==='DELETE'){controls.pushEnabled=false;return {ok:true};}
      if(url==='/api/push/state')return {enabled:controls.pushEnabled};if(url==='/api/push/test')return {accepted:true};throw Error('Unexpected push request');
    };
  }
  vm.runInNewContext(source,context);
  const N=window.GlyphNotifications;await N.load();return {N,controls,calls,document};
}
let checks=0;
async function check(name,run){await run();checks++;console.log('  ok  '+name);}
(async()=>{
  await check('one feed refresh is shared by concurrent callers',async()=>{const {N,controls,calls}=await harness();let release;controls.pending=new Promise(resolve=>release=resolve);const first=N.load(),second=N.load();assert.equal(first,second);release(clone(controls.feed));await first;assert.equal(calls.requests.filter(r=>r.url==='/api/notifications').length,2);});
  await check('an account change clears cached alerts instead of showing another account',async()=>{const {N,controls}=await harness();controls.feed.username='bob';await N.load();assert.equal(N.items.length,0);assert.equal(N.unread,0);assert.match(N.error,/account changed/);});
  await check('session expiry removes notification previews and the unread count',async()=>{const {N,controls}=await harness();controls.error={status:401};await N.load();assert.equal(N.items.length,0);assert.equal(N.unread,0);assert.match(N.error,/Sign in/);});
  await check('opening an alert checks identity before flushing the current note',async()=>{const {N,controls,calls}=await harness();controls.registryUser='bob';await assert.rejects(N.openItem(clone(item)),/account changed/);assert.equal(calls.flushes,0);assert.equal(calls.opens.length,0);assert.equal(calls.requests.filter(r=>r.method==='POST').length,0);});
  await check('a blocked note save prevents notification navigation and read updates',async()=>{const {N,controls,calls}=await harness();controls.flush=false;await assert.rejects(N.openItem(clone(item)),/Save or resolve/);assert.equal(calls.opens.length,0);assert.equal(calls.requests.filter(r=>r.method==='POST').length,0);});
  await check('a task alert opens its own workspace and target after a successful save',async()=>{const {N,calls}=await harness();await N.openItem(clone(item));assert.deepEqual(calls.opens,['team-one']);assert.deepEqual(calls.entities,['task-one']);const update=calls.requests.find(r=>r.method==='POST');assert.deepEqual(clone(update.data),{workspace:'team-one',id:1});assert.equal(N.unread,0);});
  await check('a message alert opens its conversation rather than an unrelated record',async()=>{const {N,calls}=await harness();await N.openItem({...item,kind:'message',parent:'channel-one'});assert.deepEqual(clone(calls.navigation),[['chat','channel-one']]);assert.equal(calls.entities.length,0);});
  await check('mark all read uses the authenticated route and reloads the feed',async()=>{const {N,calls}=await harness();await N.markAll();assert.equal(N.unread,0);assert.deepEqual(clone(calls.requests.find(r=>r.method==='POST').data),{all:true});});
  await check('automatic refresh pauses while the tab is hidden',async()=>{const {N,calls,document}=await harness();const before=calls.requests.length;document.hidden=true;calls.tick();calls.visibilitychange();assert.equal(calls.requests.length,before);document.hidden=false;calls.visibilitychange();await N.load();assert.equal(calls.requests.length,before+1);});
  await check('phone permission is requested only by Enable and opt-out removes the server binding',async()=>{const {N,controls,calls}=await harness(true);assert.equal(controls.prompts,0);await N.enableDevice();assert.equal(controls.prompts,1);assert.equal(controls.subscribed,1);assert.equal((await N.device()).enabled,true);await N.testDevice();await N.disableDevice();assert.equal(controls.pushEnabled,false);assert.ok(calls.requests.some(row=>row.method==='DELETE'&&row.url==='/api/push'));});
  await check('denied phone permission cannot register a server subscription',async()=>{const {N,controls,calls}=await harness(true);controls.permission='denied';await assert.rejects(N.enableDevice(),/blocked/);assert.equal(controls.subscribed,0);assert.equal(calls.requests.filter(row=>row.url==='/api/push'&&row.method==='POST').length,0);});
  console.log('\n'+checks+' notification UI checks passed.');
})().catch(error=>{console.error(error);process.exitCode=1;});
