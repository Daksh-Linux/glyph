/* One phone Team home, using the existing workspace APIs and editor. */
(() => {
  'use strict';
  const W=window.GlyphWorkspaces,S=window.GlyphShell;
  const T=window.GlyphTeam={query:'',workspace:null,searchVersion:0,timer:null};
  const kinds={project:['folder','Project'],list:['table','Task list'],tracker:['table','Tracker'],doc:['page','Document'],task:['check','Task'],message:['chat','Message'],comment:['chat','Comment'],channel:['chat','Conversation'],record:['table','Record'],file:['page','File']};
  T.row=item=>{
    const [icon,label]=kinds[item.kind]||['page','Page'];
    const row=S.button('',icon,async()=>{await W.openEntity(item.id);S.render();},'g-button g-team-page');
    const copy=W.el('span','g-team-page-copy');copy.append(W.el('strong','',item.title||label),W.el('small','',label));
    row.append(copy,W.el('span','g-team-chevron','›'));row.setAttribute('aria-label',(item.title||label)+', '+label);return row;
  };
  T.list=host=>{
    clearTimeout(T.timer);T.searchVersion++;
    if(T.query.trim()){
      host.replaceChildren(W.el('p','g-team-empty','Searching…'));
      T.timer=setTimeout(()=>T.search(T.query.trim(),host),250);return;
    }
    host.replaceChildren();
    const pages=W.entities.filter(item=>['project','list','tracker','doc'].includes(item.kind));
    pages.sort((a,b)=>b.updated-a.updated||a.title.localeCompare(b.title));
    pages.forEach(item=>host.append(T.row(item)));
    if(!pages.length)host.append(W.el('p','g-team-empty',W.editable()?'Your shared pages will appear here. Tap New page to get started.':'This team has not added any shared pages yet.'));
  };
  T.search=async(query,host)=>{
    const version=++T.searchVersion,id=W.workspace?.id,generation=W.generation;
    const current=()=>version===T.searchVersion&&id===W.workspace?.id&&generation===W.generation&&S.area==='workspace'&&W.section==='overview'&&host.isConnected;
    if(!id)return;
    try{
      const result=await W.request('/api/workspaces/'+id+'/search?q='+encodeURIComponent(query));
      if(!current())return;
      host.replaceChildren();result.results.forEach(item=>host.append(T.row(item)));
      if(!result.results.length)host.append(W.el('p','g-team-empty','No matches. Try another word.'));
    }catch(error){if(current())host.replaceChildren(W.el('p','g-team-empty',error.status===404?'This workspace is no longer available.':'Search could not refresh. Try again.'));}
  };
  T.archived=host=>{
    const archived=W.workspaces.filter(item=>item.archived&&item.role==='owner');if(!archived.length)return;
    const details=W.el('details','g-team-archived');details.append(W.el('summary','','Archived workspaces'));
    for(const item of archived){
      if(item.archived===1)details.append(S.button('Restore '+item.title,'layers',async()=>{await W.request('/api/workspaces/'+item.id,'PUT',{archived:false,base_revision:item.revision});await W.open(item.id);}));
      else details.append(S.button('Finish deleting '+item.title,'trash',()=>W.confirm('Finish deleting workspace','Permanently finish deleting '+item.title+'?',async()=>{await W.request('/api/workspaces/'+item.id,'DELETE',{base_revision:item.revision});await W.open();})));
    }host.append(details);
  };
  T.render=host=>{
    host.replaceChildren();host.classList.add('g-team-home');
    if(T.workspace!==W.workspace?.id){T.workspace=W.workspace?.id;T.query='';T.searchVersion++;}
    const brand=W.el('div','g-brand'),mark=W.el('span','g-mark');mark.append(S.icon('book'));brand.append(mark,W.el('span','','glyph'));host.append(brand);
    host.append(W.el('h1','','Team'),W.el('p','g-team-caption','Your shared pages, tasks and conversations.'));
    if(!W.workspace){
      host.append(S.button('Create a workspace','plus',W.newWorkspace,'g-button g-primary g-team-new'),S.button('Join with an invitation','layers',W.joinWorkspace,'g-button g-outline g-team-join'));
      T.archived(host);return;
    }
    const label=W.el('label','g-team-switcher');label.append(W.el('span','','Workspace'));
    const picker=W.el('select');picker.setAttribute('aria-label','Workspace');
    for(const workspace of W.workspaces.filter(item=>!item.archived)){const option=W.el('option','',workspace.title);option.value=workspace.id;picker.append(option);}
    picker.value=W.workspace.id;picker.onchange=()=>W.open(picker.value).catch(W.error);label.append(picker);host.append(label);
    const workspaceActions=W.el('div','g-team-workspaces');workspaceActions.append(S.button('Create workspace','plus',W.newWorkspace),S.button('Join workspace','layers',W.joinWorkspace));host.append(workspaceActions);
    const search=W.el('div','g-search g-team-search'),input=W.el('input');search.append(S.icon('search'));input.id='glyphTeamSearch';input.type='search';input.placeholder='Search this team…';input.setAttribute('aria-label','Search this team');input.value=T.query;search.append(input);host.append(search);
    if(W.editable())host.append(S.button('New page','plus',S.newWorkspacePage,'g-button g-primary g-team-new'));
    const quick=W.el('nav','g-team-shortcuts');quick.setAttribute('aria-label','Team tools');
    for(const [section,title,icon] of [['tasks','Tasks','check'],['chat','Chat','chat'],['settings','Members','settings']])quick.append(S.button(title,icon,()=>S.navigate(section)));
    host.append(quick);
    const mine=W.items('task').filter(task=>{const list=W.find(task.list_id);return task.assignee===W.user&&(!list||task.status!==list.statuses[list.statuses.length-1]);});
    if(mine.length)host.append(S.button(mine.length+' tasks assigned to you','check',async()=>{await S.navigate('tasks');W.filters.assignee=W.user;W.render();},'g-button g-team-assigned'));
    const heading=W.el('h2','g-team-pages-title',T.query.trim()?'Search results':'Shared pages'),list=W.el('div','g-team-pages');host.append(heading,list);
    input.oninput=()=>{T.query=input.value;heading.textContent=T.query.trim()?'Search results':'Shared pages';T.list(list);};T.list(list);
    const footer=W.el('div','g-team-footer');footer.append(S.button('Workspace activity','activity',()=>S.navigate('activity')));host.append(footer);T.archived(host);
  };
  const overview=W.views.overview,render=W.render;
  W.views.overview=host=>S.isPhone()?T.render(host):overview(host);
  W.render=()=>{render();if(S.isPhone()&&!W.workspace&&!W.root.hidden)T.render(W.main);};
})();
