#!/usr/bin/env node
// Search must not render an old workspace's data after navigation or a later query.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
function node(tag,cls,text){return {tag,cls,text,children:[],attrs:{},isConnected:true,append(...values){this.children.push(...values);},replaceChildren(...values){this.children=values;},setAttribute(key,value){this.attrs[key]=value;}};}
function harness(){
  const calls={desktop:0,phone:0};let phone=true;
  const W={workspace:{id:'team-one'},generation:1,section:'overview',views:{overview(){calls.desktop++;}},render(){},el:node,async request(){return {results:[]};}};
  const S={area:'workspace',isPhone:()=>phone,button(label,icon,action){return node('button','',label);}};
  const window={GlyphWorkspaces:W,GlyphShell:S};vm.runInNewContext(fs.readFileSync(path.join(__dirname,'glyph_team.js'),'utf8'),{window,setTimeout,clearTimeout,encodeURIComponent});
  return {W,S,T:window.GlyphTeam,calls,host:node('div'),setPhone(value){phone=value;}};
}
let checks=0;
async function check(name,run){await run();checks++;console.log('  ok  '+name);}
(async()=>{
  await check('the existing desktop overview stays in use',()=>{const {W,T,calls,setPhone,host}=harness();T.render=()=>calls.phone++;setPhone(false);W.views.overview(host);assert.equal(calls.desktop,1);assert.equal(calls.phone,0);setPhone(true);W.views.overview(host);assert.equal(calls.phone,1);});
  await check('workspace search uses the permission-filtered endpoint',async()=>{const {W,T,host}=harness();let url;W.request=async value=>{url=value;return {results:[]};};await T.search('sample & plan',host);assert.equal(url,'/api/workspaces/team-one/search?q=sample%20%26%20plan');assert.match(host.children[0].text,/No matches/);});
  await check('a response from the previous workspace cannot enter the new screen',async()=>{const {W,T,host}=harness();let release;W.request=()=>new Promise(resolve=>release=resolve);const pending=T.search('private',host);W.workspace={id:'team-two'};W.generation++;release({results:[{id:'old',kind:'doc',title:'Previous team document'}]});await pending;assert.equal(host.children.length,0);});
  await check('the latest query wins when responses arrive out of order',async()=>{const {W,T,host}=harness();const releases=[];W.request=()=>new Promise(resolve=>releases.push(resolve));const first=T.search('first',host),second=T.search('second',host);releases[1]({results:[{id:'new',kind:'doc',title:'Latest answer'}]});await second;releases[0]({results:[{id:'old',kind:'doc',title:'Old answer'}]});await first;assert.equal(host.children[0].attrs['aria-label'],'Latest answer, Document');});
  await check('leaving Team or disconnecting its result container discards the answer',async()=>{const {W,S,T,host}=harness();let release;W.request=()=>new Promise(resolve=>release=resolve);const pending=T.search('idea',host);S.area='personal';host.isConnected=false;release({results:[{id:'old',kind:'doc',title:'Hidden result'}]});await pending;assert.equal(host.children.length,0);});
  console.log('\n'+checks+' Team UI checks passed.');
})().catch(error=>{console.error(error);process.exitCode=1;});
