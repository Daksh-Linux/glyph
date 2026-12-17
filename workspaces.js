/* Glyph Workspaces: shared state and navigation. No framework or external requests. */
(() => {
  'use strict';
  const W = window.GlyphWorkspaces = {
    workspaces: [], entities: [], members: [], workspace: null, csrf: '', user: '',
    section: 'overview', selected: '', view: 'list', filters: {}, sort: 'updated',
    cursor: 0, polling: false, loading: false, modalOpen: false, generation: 0
  };
  W.el = (tag, cls, value) => { const e = document.createElement(tag); if (cls) e.className = cls; if (value != null) e.textContent = value; return e; };
  W.add = (parent, ...children) => { children.filter(Boolean).forEach(c => parent.append(c)); return parent; };
  W.button = (label, action, cls = 'ws-button') => { const b = W.el('button', cls, label); b.type = 'button'; b.onclick = async () => { try { await action(); } catch (e) { W.error(e); } }; return b; };
  W.items = kind => W.entities.filter(e => e.kind === kind);
  W.find = id => W.entities.find(e => e.id === id);
  W.editable = () => W.workspace && W.workspace.role !== 'viewer';
  W.manages = () => W.workspace && ['owner', 'admin'].includes(W.workspace.role);
  W.path = tail => '/api/workspaces/' + W.workspace.id + (tail ? '/' + tail : '');
  W.date = value => value ? new Date(value).toLocaleString() : '';
  W.today = () => { const d = new Date(); return [d.getFullYear(), String(d.getMonth() + 1).padStart(2, '0'), String(d.getDate()).padStart(2, '0')].join('-'); };
  W.error = error => {
    const node = W.el('div', 'ws-toast', error.message || String(error)); node.setAttribute('role', 'alert');
    document.body.append(node); setTimeout(() => node.remove(), 7000);
  };
  W.request = async (path, method = 'GET', data, raw = false) => {
    const headers = {};
    if (method !== 'GET') headers['X-Glyph-CSRF'] = W.csrf;
    if (data !== undefined && !raw) headers['Content-Type'] = 'application/json';
    const response = await fetch(path, {method, headers, credentials: 'same-origin',
      body: data === undefined ? undefined : raw ? data : JSON.stringify(data)});
    const result = await response.json().catch(() => ({}));
    if (!response.ok) { const e = new Error(result.error || 'Request failed (' + response.status + ')'); e.status = response.status; e.current = result.current; throw e; }
    return result;
  };
  W.create = (kind, data) => W.request(W.path('entities'), 'POST', {kind, data});
  W.update = (item, data) => W.request(W.path('entities/' + item.id), 'PUT', {...data, base_revision: item.revision});
  W.download = (value, name, type = 'application/json') => {
    const url = URL.createObjectURL(new Blob([value], {type})); const a = W.el('a'); a.href = url; a.download = name; a.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  W.link = (label, path) => { const a = W.el('a', 'ws-link', label); a.href = path; a.download = ''; return a; };
  W.field = (host, label, value = '', type = 'text', options = null) => {
    const wrapper = W.el('label', 'ws-field'); wrapper.append(W.el('span', '', label));
    const input = W.el(options ? 'select' : type === 'textarea' ? 'textarea' : 'input');
    if (options) options.forEach(option => { const o = W.el('option', '', typeof option === 'string' ? option : option.label); o.value = typeof option === 'string' ? option : option.value; input.append(o); });
    else if (type !== 'textarea') input.type = type;
    input.value = value == null ? '' : String(value); if (type === 'checkbox') input.checked = !!value;
    input.setAttribute('aria-label', label); wrapper.append(input); host.append(wrapper); return input;
  };
  W.modal = (title, build, submit, label = 'Save') => {
    if (W.modalNode) W.modalNode.remove();
    W.modalOpen = true;
    const backdrop = W.el('div', 'ws-modal-backdrop'), form = W.el('form', 'ws-modal');
    form.setAttribute('role', 'dialog'); form.setAttribute('aria-modal', 'true');
    const heading = W.el('h2', '', title); heading.id = 'wsModalTitle'; form.setAttribute('aria-labelledby', heading.id);
    const close = () => { backdrop.remove(); W.modalNode = null; W.modalOpen = false; W.refresh().catch(W.error); };
    W.modalClose = close;
    const header = W.el('div', 'ws-modal-head'); W.add(header, heading, W.button('Close', close)); form.append(header);
    const body = W.el('div', 'ws-modal-body'); form.append(body); const values = build(body) || {};
    const error = W.el('div', 'ws-form-error'); error.setAttribute('role', 'alert'); form.append(error);
    const footer = W.el('div', 'ws-modal-actions'); const save = W.el('button', 'ws-button ws-primary', label); save.type = 'submit';
    W.add(footer, W.button('Cancel', close), submit ? save : null); form.append(footer);
    form.onsubmit = async event => {
      event.preventDefault(); if (!submit) return; save.disabled = true; error.replaceChildren();
      try { await submit(values); close(); }
      catch (e) {
        error.append(W.el('p', '', e.message));
        if (e.status === 409) error.append(W.button('Download my unsaved edit', () => {
          const inputs = {}; form.querySelectorAll('input,textarea,select').forEach((input, index) => inputs[input.getAttribute('aria-label') || index] = input.type === 'checkbox' ? input.checked : input.value);
          W.download(JSON.stringify(inputs, null, 2), 'glyph-recovery.json');
        }));
      } finally { save.disabled = false; }
    };
    backdrop.onclick = e => { if (e.target === backdrop) close(); };
    form.onkeydown = e => {
      e.stopPropagation(); if (e.key === 'Escape') { e.preventDefault(); close(); }
      if (e.key === 'Tab') {
        const nodes = [...form.querySelectorAll('button,input,textarea,select,a[href]')].filter(n => !n.disabled && n.getClientRects().length);
        const first = nodes[0], last = nodes[nodes.length - 1];
        if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
        else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
      }
    };
    backdrop.append(form); document.body.append(backdrop); W.modalNode = backdrop;
    setTimeout(() => (body.querySelector('input,textarea,select,button') || header.querySelector('button')).focus(), 0);
    return values;
  };
  W.confirm = (title, message, action) => W.modal(title, host => host.append(W.el('p', '', message)), action, 'Confirm');
  W.refresh = async (render = true) => {
    if (!W.workspace || W.loading || W.modalOpen) return;
    W.loading = true; const id = W.workspace.id, generation = W.generation;
    try {
      let cursor = '', more = true, entities = [], first;
      while (more) {
        const page = await W.request('/api/workspaces/' + id + '/state?cursor=' + encodeURIComponent(cursor));
        if (id !== W.workspace?.id || generation !== W.generation) return;
        if (!first) first = page; entities.push(...page.entities); cursor = page.cursor; more = page.has_more;
      }
      W.entities = entities; W.members = first.members; W.workspace = first.workspace; W.cursor = first.event_cursor;
      if (render && !W.root.hidden && W.section !== 'assistant') W.render();
    } catch (e) {
      if (generation !== W.generation || id !== W.workspace?.id) return;
      if ([401, 403, 404].includes(e.status)) { W.close(); W.workspace = null; W.entities = []; }
      throw e;
    } finally { if (generation === W.generation) W.loading = false; }
  };
  W.navigate = (section, selected = '') => {
    W.section = section; W.selected = selected; W.filters = {}; W.view = 'list'; W.render();
    if (section === 'chat' && selected) W.request(W.path('read'), 'POST', {channel_id: selected}).catch(W.error);
  };
  W.open = async id => {
    const opening=++W.generation;
    if (window.GlyphWorkspaceEditor && !await window.GlyphWorkspaceEditor.flush()) throw new Error('Save or resolve your document before switching workspaces.');
    const result = await W.request('/api/workspaces'); W.csrf = result.csrf; W.user = result.username; W.workspaces = result.workspaces;
    if(opening!==W.generation)return;
    W.entities = []; W.cursor = 0; W.loading = false;
    W.workspace = W.workspaces.find(w => w.id === id && !w.archived) || W.workspaces.find(w => !w.archived) || null;
    W.section = 'overview'; W.selected = ''; W.root.hidden = false;
    if (W.workspace) { await W.refresh(false); W.render(); } else W.render();
    window.history.replaceState(null, '', W.workspace ? '#/workspaces/' + W.workspace.id : '#/workspaces');
  };
  W.close = () => {
    W.root.hidden = true;
    if (!window.GlyphWorkspaceEditor?.current()) history.replaceState(null, '', window.GlyphWorkspaceEditor?.personalHash() || '#/');
  };
  W.newWorkspace = () => W.modal('Create a workspace', body => ({title: W.field(body, 'Workspace name')}), async v => {
    const workspace = await W.request('/api/workspaces', 'POST', {title: v.title.value});
    W.modalOpen = false; await W.open(workspace.id);
  }, 'Create workspace');
  W.joinWorkspace = () => W.modal('Join a workspace', body => ({code: W.field(body, 'Invitation code')}), async v => {
    const workspace = await W.request('/api/workspaces/join', 'POST', {code: v.code.value.trim()});
    W.modalOpen = false; await W.open(workspace.id);
  }, 'Join workspace');
  W.projectForm = item => W.modal(item ? 'Edit project' : 'New project', body => ({
    title: W.field(body, 'Project name', item?.title), description: W.field(body, 'Description', item?.body, 'textarea')
  }), async v => { const data = {title: v.title.value, body: v.description.value}; if (item) await W.update(item, data); else await W.create('project', data); });
  W.remove = item => W.confirm('Delete '+item.kind,'Delete '+(item.title||item.name)+'? Remove contained records, discussions, and attachments first.',async()=>{
    await W.request(W.path('entities/'+item.id),'DELETE',{base_revision:item.revision});
    W.entities=W.entities.filter(e=>e.id!==item.id);if(W.selected===item.id)W.selected='';
  });
  W.listForm = item => W.modal(item?'Edit task list':'New task list', body => ({
    title: W.field(body, 'List name',item?.title), project: W.field(body, 'Project', item?.project_id || (W.section === 'projects' ? W.selected : ''), 'text', [{value:'', label:'No project'}, ...W.items('project').map(p => ({value:p.id,label:p.title}))]),
    statuses: W.field(body, 'Statuses, separated by commas', item?.statuses.join(', ') || 'To do, In progress, Done')
  }), async v => { const data={title:v.title.value, project_id:v.project.value || null, statuses:v.statuses.value.split(',').map(s=>s.trim()).filter(Boolean)};
    if(item)await W.update(item,data);else{const created=await W.create('list',data);W.section='tasks';W.selected=created.id;}});
  W.render = () => {
    const active = document.activeElement, focusId = W.root.contains(active) && active.id;
    const value = focusId && 'value' in active ? active.value : null, selection = active?.selectionStart;
    W.root.replaceChildren(); const aside = W.el('aside', 'ws-sidebar'); const brand = W.el('div', 'ws-brand', 'glyph / workspaces'); aside.append(brand);
    const switcher = W.el('select', 'ws-switcher'); switcher.setAttribute('aria-label', 'Workspace');
    W.workspaces.filter(w => !w.archived).forEach(workspace => { const o = W.el('option', '', workspace.title); o.value=workspace.id; switcher.append(o); });
    if (W.workspace) switcher.value=W.workspace.id; switcher.onchange=()=>W.open(switcher.value).catch(W.error); aside.append(switcher);
    W.add(aside, W.button('+ Create workspace', W.newWorkspace), W.button('Join with invitation', W.joinWorkspace));
    if (W.workspace) {
      const sections = [['overview','Overview'],['projects','Projects'],['tasks','Tasks'],['planner','Smart Planner'],['trackers','Trackers'],['docs','Documents'],['chat','Team chat'],['inbox','Inbox'],['activity','Activity'],['assistant','Assistant'],['settings','Settings']];
      const nav = W.el('nav', 'ws-nav'); nav.setAttribute('aria-label','Workspace navigation');
      sections.forEach(([key,label]) => nav.append(W.button(label, ()=>W.navigate(key), 'ws-nav-item' + (W.section===key?' active':'')))); aside.append(nav);
      aside.append(W.el('small','ws-role', W.user + ' · ' + W.workspace.role));
    }
    aside.append(W.button('← Personal notes', async()=>{await window.GlyphWorkspaceEditor.personal();W.close();}, 'ws-button ws-personal'));
    const content = W.el('div','ws-content'), header = W.el('header','ws-header');
    W.add(header, W.el('div','ws-heading', W.workspace?.title || 'Your team’s shared home'), W.button('Close', W.close));
    const search = W.el('input','ws-search'); search.placeholder='Search this workspace'; search.setAttribute('aria-label','Search this workspace'); search.id='wsSearch';
    search.onkeydown=async e=>{ if(e.key==='Enter'){ e.preventDefault(); const response=await W.request(W.path('search')+'?q='+encodeURIComponent(search.value)); W.showSearch(response.results); }};
    if(W.workspace) header.append(search); content.append(header);
    W.main=W.el('main','ws-main'); content.append(W.main); W.add(W.root,aside,content);
    if (!W.workspace) {
      W.add(W.main,W.el('div','ws-eyebrow','MAKE ROOM FOR WORK'),W.el('h1','','A shared place to move things forward.'),W.el('p','ws-muted','Bring projects, conversations, documents, and the details that matter into one workspace.'),W.add(W.el('div','ws-toolbar'),W.button('Create your first workspace',W.newWorkspace,'ws-button ws-primary'),W.button('Join with invitation',W.joinWorkspace)));
      W.workspaces.filter(w=>w.archived===2&&w.role==='owner').forEach(w=>W.main.append(W.button('Finish deleting '+w.title,async()=>{await W.request('/api/workspaces/'+w.id,'DELETE',{base_revision:w.revision});await W.open();})));
      W.workspaces.filter(w=>w.archived===1&&w.role==='owner').forEach(w=>W.main.append(W.button('Restore '+w.title,async()=>{await W.request('/api/workspaces/'+w.id,'PUT',{archived:false,base_revision:w.revision});await W.open(w.id);})));
    } else if(W.views[W.section]) W.views[W.section](W.main);
    if(focusId){const restored=document.getElementById(focusId); if(restored&&value!==null){restored.value=value;restored.focus();if(typeof selection==='number'&&restored.setSelectionRange)try{restored.setSelectionRange(selection,selection);}catch(e){}}}
  };
  W.views = {};
  W.showSearch = results => W.modal('Search results', body => {
    if(!results.length) body.append(W.el('p','ws-muted','No matching records.'));
    results.forEach(item=>body.append(W.button(item.title+' · '+item.kind,async()=>{ W.modalClose(); await W.openEntity(item.id); },'ws-result')));
  });
  W.openEntity=async id=>{ const item=W.find(id)||await W.request(W.path('entities/'+id));
    if(item.kind==='task') W.taskForm(item);
    else if(item.kind==='record') W.recordForm(item);
    else if(item.kind==='doc') W.openDocument(item);
    else if(item.kind==='message') W.navigate('chat',item.channel_id);
    else if(item.kind==='comment') W.openEntity(item.task_id);
    else if(item.kind==='project') W.navigate('projects',item.id);
    else if(item.kind==='list') W.navigate('tasks',item.id);
    else if(item.kind==='tracker') W.navigate('trackers',item.id);
    else if(item.kind==='channel') W.navigate('chat',item.id);
    else if(item.kind==='file') location.assign(W.path('files/'+item.id));
  };
  W.mountLauncher = () => {
    const anchor=document.getElementById('sideSearch');
    if(anchor&&!document.getElementById('glyphWorkspacesLauncher')){
      const launcher=W.button('▦  Workspaces',()=>W.open(W.workspace?.id),'side-search'); launcher.id='glyphWorkspacesLauncher'; anchor.after(launcher);
    }
  };
  W.root=W.el('section','ws-root'); W.root.id='glyphWorkspaces'; W.root.hidden=true; W.root.setAttribute('aria-label','Glyph Workspaces');
  W.root.addEventListener('keydown',e=>e.stopPropagation()); document.body.append(W.root);
  new MutationObserver(W.mountLauncher).observe(document.body,{childList:true,subtree:true}); W.mountLauncher();
  setInterval(async()=>{
    if((W.root.hidden&&!window.GlyphWorkspaceEditor?.current())||document.hidden||!W.workspace||W.polling||W.modalOpen||W.loading)return;
    W.polling=true;
    const generation=W.generation,id=W.workspace.id;
    try{const response=await W.request(W.path('events')+'?cursor='+W.cursor); if(generation===W.generation&&id===W.workspace?.id&&response.cursor!==W.cursor){await W.refresh();}}
    catch(e){if(generation===W.generation&&id===W.workspace?.id&&[401,403,404].includes(e.status)){W.close();W.entities=[];W.workspace=null;W.error(e);}}
    finally{W.polling=false;}
  },2000);
  window.addEventListener('load',async()=>{
    if(location.hash.startsWith('#/workspaces')){
      const parts=location.hash.split('/');
      try{await W.open(parts[2]);if(parts[3]==='documents'&&W.find(parts[4]))await W.openDocument(W.find(parts[4]));else if(W.views[parts[3]])W.navigate(parts[3],decodeURIComponent(parts[4]||''));}catch(e){W.error(e);}
    }
  });
})();
