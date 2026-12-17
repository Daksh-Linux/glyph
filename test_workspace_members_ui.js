#!/usr/bin/env node
// Real role-dialog controller; synthetic data, no browser or network.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
function harness(actor='owner'){
  const calls={requests:[],dialog:null};
  const W={workspace:{id:'team-one',role:actor},views:{},el(){return {textContent:''};},field(host,label,value,type,options){return {value,options};},
    modal(title,build,submit,label){calls.dialog={title,values:build({append(){}}),submit,label};},async request(url,method,data){calls.requests.push({url,method,data});}};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,'workspace_settings.js'),'utf8'),{window:{GlyphWorkspaces:W}});
  return {W,calls};
}
let checks=0;
async function check(name,run){await run();checks++;console.log('  ok  '+name);}
(async()=>{
  await check('owner can choose Admin or Member but a choice alone does not save',async()=>{const {W,calls}=harness();W.changeMemberRole({username:'teammate',role:'member'});const d=calls.dialog;assert.equal(d.label,'Save role');assert.deepEqual(Array.from(d.values.role.options,item=>item.value),['admin','member','viewer']);d.values.role.value='admin';assert.equal(calls.requests.length,0);await d.submit(d.values);assert.equal(calls.requests[0].data.role,'admin');});
  await check('an admin can be changed back to Member',async()=>{const {W,calls}=harness();W.changeMemberRole({username:'teammate',role:'admin'});const d=calls.dialog;assert.equal(d.values.role.value,'admin');d.values.role.value='member';await d.submit(d.values);assert.equal(calls.requests[0].data.role,'member');});
  await check('Save targets the member and workspace shown when the dialog opened',async()=>{const {W,calls}=harness();W.changeMemberRole({username:'teammate',role:'member'});W.workspace={id:'another-team',role:'owner'};await calls.dialog.submit(calls.dialog.values);assert.equal(calls.requests[0].url,'/api/workspaces/team-one/members/teammate');assert.equal(calls.requests[0].method,'PUT');});
  await check('admin dialog never offers ownership or promotion to Admin',()=>{const {W,calls}=harness('admin');W.changeMemberRole({username:'teammate',role:'viewer'});assert.deepEqual(Array.from(calls.dialog.values.role.options,item=>item.value),['member','viewer']);});
  console.log('\n'+checks+' member role UI checks passed.');
})().catch(error=>{console.error(error);process.exitCode=1;});
