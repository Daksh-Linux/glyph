/* Tasks, tracker records, documents and conversations share the workspace model. */
(() => {
  'use strict';
  const W = window.GlyphWorkspaces;
  const heading = (host, eyebrow, title) => W.add(host, W.el('div','ws-eyebrow',eyebrow), W.el('h1','',title));
  const empty = (host, message) => host.append(W.el('p','ws-empty',message));
  const table = (host, headings) => {
    const scroll=W.el('div','ws-table-scroll'), element=W.el('table','ws-table'), head=W.el('thead'), row=W.el('tr');
    headings.forEach(title=>row.append(W.el('th','',title))); head.append(row); element.append(head);
    const body=W.el('tbody'); element.append(body); scroll.append(element); host.append(scroll); return body;
  };
  W.views.overview = host => {
    heading(host,'WORK, IN VIEW','A clearer picture of your day.');
    const tasks=W.items('task'), today=W.today();
    const done=t=>{const list=W.find(t.list_id);return list&&t.status===list.statuses[list.statuses.length-1];};
    const mine=tasks.filter(t=>t.assignee===W.user&&!done(t)), overdue=tasks.filter(t=>t.due_date&&t.due_date<today&&!done(t));
    const stats=W.el('div','ws-grid ws-stats');
    [['Assigned to you',mine.length],['Overdue',overdue.length],['Open tasks',tasks.filter(t=>!done(t)).length],['Team members',W.members.length]].forEach(([label,value])=>{
      const card=W.el('section','ws-card'); W.add(card,W.el('div','ws-muted',label),W.el('div','ws-stat',value));stats.append(card);
    }); host.append(stats);
    const statuses=W.el('div','ws-toolbar');[...new Set(tasks.map(t=>t.status))].forEach(status=>statuses.append(W.el('span','ws-pill',status+' · '+tasks.filter(t=>t.status===status).length)));host.append(statuses);
    const actions=W.el('div','ws-toolbar ws-create-actions'); if(W.editable())W.add(actions,W.button('+ Project',()=>W.projectForm()),W.button('+ Task list',W.listForm),W.button('+ Tracker',()=>W.trackerForm()),W.button('+ Document',W.documentForm));host.append(actions);
    host.append(W.el('h2','','Assigned to you'));
    if(!mine.length)empty(host,'No open tasks assigned to you.');else renderTaskTable(host,mine);
    host.append(W.el('h2','','Upcoming deadlines'));
    const upcoming=tasks.filter(t=>t.due_date&&t.due_date>=today&&!done(t)).sort((a,b)=>a.due_date.localeCompare(b.due_date)).slice(0,8);
    upcoming.forEach(item=>host.append(W.button(item.title+' · '+item.due_date,()=>W.taskForm(item),'ws-result')));
  };
  W.views.projects=host=>{
    const selected=W.find(W.selected);heading(host,'A PLACE FOR EACH OUTCOME',selected?.title||'Projects');
    if(W.editable())host.append(W.button('+ New project',()=>W.projectForm(), 'ws-button ws-primary'));
    if(selected){
      if(selected.body)host.append(W.el('p','ws-muted',selected.body));
      if(W.editable())W.add(host,W.button('Edit project',()=>W.projectForm(selected)),W.button('Delete project',()=>W.remove(selected)),W.button('+ Task list',()=>W.listForm()));
      W.items('list').filter(l=>l.project_id===selected.id).forEach(l=>host.append(W.button(l.title,()=>W.navigate('tasks',l.id),'ws-result')));
      W.items('doc').filter(d=>d.project_id===selected.id).forEach(d=>host.append(W.button(d.title,()=>W.openDocument(d),'ws-result')));
      return;
    }
    const grid=W.el('div','ws-grid');
    W.items('project').forEach(p=>{
      const card=W.el('article','ws-card');W.add(card,W.el('h3','',p.title),W.el('p','ws-muted',p.body||'Give the work a shared direction.'),W.button('Open project →',()=>W.navigate('projects',p.id)));grid.append(card);
    });host.append(grid);if(!W.items('project').length)empty(host,'Create a project, then add task lists and documents.');
  };
  const filterTasks=tasks=>{
    const q=(W.filters.query||'').toLowerCase();
    const filtered=tasks.filter(t=>(!q||(t.title+' '+t.body+' '+(t.labels||[]).join(' ')).toLowerCase().includes(q))&&
      (!W.filters.status||t.status===W.filters.status)&&(!W.filters.assignee||t.assignee===W.filters.assignee)&&(!W.filters.priority||t.priority===W.filters.priority));
    const priorities={urgent:0,high:1,normal:2,low:3};
    return filtered.sort((a,b)=>W.sort==='title'?a.title.localeCompare(b.title):W.sort==='due_date'?(a.due_date||'9999').localeCompare(b.due_date||'9999'):W.sort==='priority'?priorities[a.priority]-priorities[b.priority]:b.updated-a.updated);
  };
  const controls=host=>{
    const toolbar=W.el('div','ws-toolbar ws-task-controls');
    const list=W.el('select');list.setAttribute('aria-label','Task list');
    [{id:'',title:'All task lists'},...W.items('list')].forEach(l=>{const o=W.el('option','',l.title);o.value=l.id;list.append(o);});list.value=W.selected;
    list.onchange=()=>{W.selected=list.value;W.filters={};W.render();};toolbar.append(list);
    ['list','board','table','calendar'].forEach(view=>toolbar.append(W.button(view[0].toUpperCase()+view.slice(1),()=>{W.view=view;W.render();},'ws-button'+(W.view===view?' active':''))));
    if(W.editable()){
      W.add(toolbar,W.button('+ Task',()=>W.taskForm()),W.button('+ List',()=>W.listForm()));
      const selected=W.find(W.selected);if(selected?.kind==='list')W.add(toolbar,W.button('Edit list',()=>W.listForm(selected)),W.button('Delete list',()=>W.remove(selected)));
    }host.append(toolbar);
    const filterPanel=W.el('details','ws-task-filters'),filterSummary=W.el('summary','','Filters & sorting');filterPanel.open=!matchMedia('(max-width:760px), (max-width:950px) and (max-height:500px)').matches||Object.values(W.filters).some(Boolean);filterPanel.append(filterSummary);host.append(filterPanel);
    const filters=W.el('div','ws-toolbar');
    const search=W.el('input');search.placeholder='Filter tasks';search.setAttribute('aria-label','Filter tasks');search.value=W.filters.query||'';
    search.onchange=()=>{W.filters.query=search.value;W.render();};filters.append(search);
    const select=(label,key,values)=>{
      const input=W.el('select');input.setAttribute('aria-label',label);
      [{value:'',label},...values.map(v=>typeof v==='string'?{value:v,label:v}:v)].forEach(v=>{const o=W.el('option','',v.label);o.value=v.value;input.append(o);});
      input.value=W.filters[key]||'';input.onchange=()=>{W.filters[key]=input.value;W.render();};filters.append(input);
    };
    const statuses=[...new Set(W.items('list').filter(l=>!W.selected||l.id===W.selected).flatMap(l=>l.statuses))];
    select('All statuses','status',statuses);select('All assignees','assignee',W.members.map(m=>m.username));select('All priorities','priority',['low','normal','high','urgent']);
    const sort=W.el('select');sort.setAttribute('aria-label','Sort tasks');
    [['updated','Recently updated'],['title','Title'],['due_date','Due date'],['priority','Priority']].forEach(([value,label])=>{const o=W.el('option','',label);o.value=value;sort.append(o);});sort.value=W.sort;sort.onchange=()=>{W.sort=sort.value;W.render();};filters.append(sort);
    const saved=W.el('select');saved.setAttribute('aria-label','Saved views');saved.append(W.el('option','','Saved views'));
    W.items('view').filter(v=>v.list_id===(W.selected||null)).forEach(v=>{const o=W.el('option','',v.title);o.value=v.id;saved.append(o);});
    saved.onchange=()=>{const item=W.find(saved.value);if(item){W.view=item.view_type;W.filters=item.filters;W.sort=item.sort;W.render();}};filters.append(saved);
    if(W.editable())filters.append(W.button('Save view',()=>W.modal('Save this view',body=>({title:W.field(body,'View name')}),async v=>{
      await W.create('view',{title:v.title.value,view_type:W.view,list_id:W.selected||null,filters:W.filters,sort:W.sort});
    })));filterPanel.append(filters);
  };
  W.views.tasks=host=>{
    heading(host,'ONE SET OF TASKS, DIFFERENT PERSPECTIVES',W.find(W.selected)?.title||'Tasks');controls(host);
    const tasks=filterTasks(W.items('task').filter(t=>!W.selected||t.list_id===W.selected));
    if(!W.items('list').length){empty(host,'Create a task list to get started.');return;}
    if(W.view==='board')renderBoard(host,tasks);
    else if(W.view==='calendar')renderCalendar(host,tasks);
    else if(!tasks.length)empty(host,'No tasks match this view.');
    else renderTaskTable(host,tasks,W.view==='table');
  };
  function renderTaskTable(host,tasks,detailed=false){
    const labels=['Task','Status','Assignee','Due','Priority',...(detailed?['List','Labels']:[])],body=table(host,labels);
    if(!detailed)body.closest('.ws-table-scroll').classList.add('ws-task-list');
    tasks.forEach(task=>{const row=W.el('tr');const title=W.el('td');title.append(W.button((task.parent_task?'↳ ':'')+task.title,()=>W.taskForm(task)));row.append(title);
      [task.status,task.assignee||'Unassigned',task.due_date||'—',task.priority,...(detailed?[W.find(task.list_id)?.title||'',(task.labels||[]).join(', ')]:[])].forEach(value=>row.append(W.el('td','',value)));
      [...row.children].forEach((cell,index)=>{cell.dataset.label=labels[index];});
      if(task.due_date&&task.due_date<W.today())row.children[3].className='ws-overdue';body.append(row);
    });
  }
  function renderBoard(host,tasks){
    const board=W.el('div','ws-board'),statuses=[...new Set(W.items('list').filter(l=>!W.selected||l.id===W.selected).flatMap(l=>l.statuses))];
    statuses.forEach(status=>{
      const column=W.el('section','ws-column');const group=tasks.filter(t=>t.status===status);W.add(column,W.el('h3','',status+' · '+group.length));
      column.ondragover=e=>{if(W.editable())e.preventDefault();};column.ondrop=async e=>{e.preventDefault();const task=W.find(e.dataTransfer.getData('text/plain'));if(!task||task.kind!=='task')return;try{await W.update(task,{status});await W.refresh();}catch(error){W.error(error);}};
      group.forEach(task=>{
        const card=W.el('article','ws-task-card');card.draggable=!!W.editable();card.ondragstart=e=>e.dataTransfer.setData('text/plain',task.id);
        const name=W.button(task.title,()=>W.taskForm(task),'ws-result');W.add(card,name,W.el('small','',task.assignee||'Unassigned'),W.el('small',task.due_date&&task.due_date<W.today()?'ws-overdue':'',task.due_date||'No due date'));
        if(W.editable()){
          const move=W.el('select');move.setAttribute('aria-label','Move '+task.title);(W.find(task.list_id)?.statuses||statuses).forEach(s=>{const option=W.el('option','',s);option.value=s;move.append(option);});move.value=task.status;
          move.onchange=async()=>{try{await W.update(task,{status:move.value});await W.refresh();}catch(e){move.value=task.status;W.error(e);}};card.append(move);
        }column.append(card);
      });board.append(column);
    });host.append(board);
  }
  function renderCalendar(host,tasks,open=task=>W.taskForm(task)){
    W.month=W.month||new Date(new Date().getFullYear(),new Date().getMonth(),1);
    const toolbar=W.el('div','ws-toolbar');W.add(toolbar,W.button('← Previous',()=>{W.month=new Date(W.month.getFullYear(),W.month.getMonth()-1,1);W.render();}),W.el('strong','',W.month.toLocaleDateString(undefined,{month:'long',year:'numeric'})),W.button('Next →',()=>{W.month=new Date(W.month.getFullYear(),W.month.getMonth()+1,1);W.render();}));host.append(toolbar);
    const calendar=W.el('div','ws-calendar');['Sun','Mon','Tue','Wed','Thu','Fri','Sat'].forEach(day=>calendar.append(W.el('div','ws-day-head',day)));
    const start=new Date(W.month.getFullYear(),W.month.getMonth(),1-W.month.getDay());
    for(let i=0;i<42;i++){
      const date=new Date(start.getFullYear(),start.getMonth(),start.getDate()+i),key=[date.getFullYear(),String(date.getMonth()+1).padStart(2,'0'),String(date.getDate()).padStart(2,'0')].join('-');
      const cell=W.el('section','ws-day'+(date.getMonth()!==W.month.getMonth()?' outside':'')+(key===W.today()?' today':''));cell.append(W.el('small','',date.getDate()));
      tasks.filter(t=>(t.due_date||t.start_date)===key).forEach(task=>cell.append(W.button(task.title,()=>open(task))));calendar.append(cell);
    }host.append(calendar);
  }
  W.taskForm=task=>{
    const lists=W.items('list');if(!lists.length){W.listForm();return;}
    W.modal(task?'Task details':'New task',body=>{
      const title=W.field(body,'Task title',task?.title),description=W.field(body,'Description',task?.body,'textarea');
      const row=W.el('div','ws-two');body.append(row);
      const list=W.field(row,'Task list',task?.list_id||W.selected||lists[0].id,'text',lists.map(l=>({value:l.id,label:l.title})));if(task)list.disabled=true;
      const status=W.field(row,'Status',task?.status||(W.find(list.value)||lists[0]).statuses[0],'text',(W.find(list.value)||lists[0]).statuses);
      list.onchange=()=>{status.replaceChildren();W.find(list.value).statuses.forEach(s=>{const o=W.el('option','',s);o.value=s;status.append(o);});};
      const assignee=W.field(row,'Assignee',task?.assignee||'','text',[{value:'',label:'Unassigned'},...W.members.map(m=>({value:m.username,label:m.username}))]);
      const priority=W.field(row,'Priority',task?.priority||'normal','text',['low','normal','high','urgent']);
      const start=W.field(row,'Start date',task?.start_date,'date'),due=W.field(row,'Due date',task?.due_date,'date');
      const parent=W.field(body,'Parent task',task?.parent_task||'','text',[{value:'',label:'No parent task'},...W.items('task').filter(t=>t.list_id===list.value&&t.id!==task?.id).map(t=>({value:t.id,label:t.title}))]);
      const labels=W.field(body,'Labels, separated by commas',(task?.labels||[]).join(', '));
      const checklist=W.field(body,'Checklist: one item per line; [x] marks done',(task?.checklist||[]).map(c=>(c.done?'[x] ':'[ ] ')+c.text).join('\n'),'textarea');
      if(task){
        const subtasks=W.items('task').filter(t=>t.parent_task===task.id);if(subtasks.length){body.append(W.el('h3','','Subtasks'));subtasks.forEach(t=>body.append(W.button(t.title,()=>W.taskForm(t),'ws-result')));}
        discussion(body,task);attachments(body,task);
        if(W.editable())body.append(W.button('Delete task',()=>W.confirm('Delete task','Delete this task? Contained discussions and attachments must be removed first.',async()=>{await W.request(W.path('entities/'+task.id),'DELETE',{base_revision:task.revision});}),'ws-button ws-danger'));
      }
      if(!W.editable())body.querySelectorAll('input,select,textarea').forEach(e=>e.disabled=true);
      return {title,description,list,status,assignee,priority,start,due,parent,labels,checklist};
    },W.editable()?async v=>{
      const data={title:v.title.value,body:v.description.value,list_id:v.list.value,status:v.status.value,assignee:v.assignee.value||null,priority:v.priority.value,
        start_date:v.start.value||null,due_date:v.due.value||null,parent_task:v.parent.value||null,labels:v.labels.value.split(',').map(s=>s.trim()).filter(Boolean),
        checklist:v.checklist.value.split('\n').map(s=>s.trim()).filter(Boolean).map(s=>({done:/^\[x\]/i.test(s),text:s.replace(/^\[[ x]\]\s*/i,'')}))};
      if(task)await W.update(task,data);else await W.create('task',data);
    }:null);
  };
  function discussion(host,task){
    host.append(W.el('h3','','Discussion'));const thread=W.el('div');host.append(thread);
    const paint=()=>{thread.replaceChildren();W.items('comment').filter(c=>c.task_id===task.id).sort((a,b)=>a.created-b.created).forEach(c=>thread.append(messageNode(c)));};paint();
    if(W.editable()){
      const input=W.field(host,'Add a comment — use @username to mention','','textarea');host.append(W.button('Post comment',async()=>{
        const saved=await W.create('comment',{task_id:task.id,body:input.value});W.entities.push(saved);input.value='';paint();
      }));
    }
  }
  function attachments(host,item){
    host.append(W.el('h3','','Attachments'));const files=W.el('div');host.append(files);
    const append=f=>{const row=W.el('div','ws-inline');row.append(W.link(f.name+' ('+Math.ceil(f.size/1024)+' KB)',W.path('files/'+f.id)));
      if(W.editable())row.append(W.button('Remove attachment',async()=>{await W.request(W.path('entities/'+f.id),'DELETE',{base_revision:f.revision});W.entities=W.entities.filter(e=>e.id!==f.id);row.remove();}));files.append(row);};
    W.items('file').filter(f=>f.attached_to===item.id).forEach(append);
    if(W.editable()){
      const input=W.field(host,'Attach a file, up to 25 MB','','file');input.onchange=async()=>{
        const file=input.files[0];if(!file)return;
        try{if(file.size>25*1024*1024)throw new Error('Choose a file up to 25 MB.');const saved=await W.request(W.path('files')+'?name='+encodeURIComponent(file.name)+'&entity='+item.id,'POST',file,true);W.entities.push(saved);append(saved);input.value='';}catch(e){W.error(e);}
      };
    }
  }
  const templates={
    blank:[{id:'Name',label:'Name',type:'text'}],
    customers:[{id:'Name',label:'Customer',type:'text'},{id:'Contact',label:'Contact',type:'text'},{id:'Status',label:'Stage',type:'status',options:['New','Contacted','Proposal','Won','Lost']},{id:'Owner',label:'Owner',type:'person'},{id:'FollowUp',label:'Follow up',type:'date'}],
    products:[{id:'SKU',label:'SKU',type:'text'},{id:'Name',label:'Product',type:'text'},{id:'Supplier',label:'Supplier',type:'text'},{id:'Price',label:'Price',type:'currency',currency:'USD'},{id:'Stock',label:'Stock reference',type:'number'},{id:'LeadTime',label:'Lead time',type:'text'}],
    orders:[{id:'Reference',label:'Reference',type:'text'},{id:'Customer',label:'Customer',type:'text'},{id:'Status',label:'Status',type:'status',options:['Enquiry','Quoted','Confirmed','In progress','Delivered']},{id:'Total',label:'Total',type:'currency',currency:'USD'},{id:'Due',label:'Due',type:'date'}],
    project:[{id:'Name',label:'Item',type:'text'},{id:'Status',label:'Status',type:'status'},{id:'Owner',label:'Owner',type:'person'},{id:'Due',label:'Due date',type:'date'},{id:'Done',label:'Done',type:'checkbox'}]
  };
  W.trackerForm=()=>W.modal('New tracker',body=>({title:W.field(body,'Tracker name'),template:W.field(body,'Starting structure','blank','text',[{value:'blank',label:'Blank'},{value:'customers',label:'Customer pipeline'},{value:'products',label:'Products'},{value:'orders',label:'Quotes and orders'},{value:'project',label:'Project tracker'}])}),async v=>{
    const item=await W.create('tracker',{title:v.title.value,fields:templates[v.template.value]});W.section='trackers';W.selected=item.id;
  });
  W.views.trackers=host=>{
    const tracker=W.find(W.selected)||W.items('tracker')[0];heading(host,'STRUCTURE THAT FITS YOUR WORK',tracker?.title||'Trackers');
    const toolbar=W.el('div','ws-toolbar');W.items('tracker').forEach(t=>toolbar.append(W.button(t.title,()=>{W.selected=t.id;W.filters={};W.render();})));if(W.editable())toolbar.append(W.button('+ Tracker',W.trackerForm));host.append(toolbar);
    if(!tracker){empty(host,'Build a tracker for any repeatable workflow.');return;}W.selected=tracker.id;
    const actions=W.el('div','ws-toolbar');if(W.editable())W.add(actions,W.button('+ Record',()=>W.recordForm(null,tracker)),W.button('+ Field',()=>W.fieldForm(tracker)),W.button('Import CSV',()=>W.importCSV(tracker)));
    actions.append(W.link('Export CSV',W.path('trackers/'+tracker.id+'/export')));if(W.editable())actions.append(W.button('Delete tracker',()=>W.remove(tracker)));const search=W.el('input');search.placeholder='Filter records';search.setAttribute('aria-label','Filter records');search.value=W.filters.query||'';search.onchange=()=>{W.filters.query=search.value;W.render();};actions.append(search);host.append(actions);
    const statusField=tracker.fields.find(f=>f.type==='status'),personField=tracker.fields.find(f=>f.type==='person');
    for(const [label,key,field,options] of [['All statuses','status',statusField,statusField?.options],['All people','assignee',personField,W.members.map(m=>m.username)]]){
      if(!field)continue;const input=W.el('select');input.setAttribute('aria-label',label);[{value:'',label},...(options||[]).map(value=>({value,label:value}))].forEach(option=>{const node=W.el('option','',option.label);node.value=option.value;input.append(node);});input.value=W.filters[key]||'';input.onchange=()=>{W.filters[key]=input.value;W.render();};actions.append(input);
    }
    const sort=W.el('select');sort.setAttribute('aria-label','Sort records');[['updated','Recently updated'],['title','Title']].forEach(([value,label])=>{const option=W.el('option','',label);option.value=value;sort.append(option);});sort.value=W.sort;sort.onchange=()=>{W.sort=sort.value;W.render();};actions.append(sort);
    const saved=W.el('select');saved.setAttribute('aria-label','Saved tracker views');const placeholder=W.el('option','','Saved views');placeholder.value='';saved.append(placeholder);
    W.items('view').filter(v=>v.tracker_id===tracker.id).forEach(v=>{const option=W.el('option','',v.title);option.value=v.id;saved.append(option);});saved.onchange=()=>{const view=W.find(saved.value);if(view){W.filters={...view.filters};W.sort=view.sort;W.view=view.view_type;W.render();}};actions.append(saved);
    if(W.editable())actions.append(W.button('Save tracker view',()=>W.modal('Save tracker view',body=>({title:W.field(body,'View name')}),async v=>{await W.create('view',{title:v.title.value,view_type:W.view,tracker_id:tracker.id,filters:W.filters,sort:W.sort});})));
    const records=W.items('record').filter(r=>r.tracker_id===tracker.id&&JSON.stringify(r.values).toLowerCase().includes((W.filters.query||'').toLowerCase())&&(!W.filters.status||!statusField||r.values[statusField.id]===W.filters.status)&&(!W.filters.assignee||!personField||r.values[personField.id]===W.filters.assignee)).sort((a,b)=>W.sort==='title'?a.title.localeCompare(b.title):b.updated-a.updated);
    ['list','board','table','calendar'].forEach(view=>actions.append(W.button(view[0].toUpperCase()+view.slice(1),()=>{W.view=view;W.render();},'ws-button'+(W.view===view?' active':''))));
    if(W.view==='board'){
      const field=tracker.fields.find(f=>f.type==='status');
      if(!field){empty(host,'Add a status field to use the board.');return;}
      const board=W.el('div','ws-board');
      ['',...field.options].forEach(status=>{const column=W.el('section','ws-column');column.append(W.el('h3','',status||'Not set'));
        column.ondragover=e=>e.preventDefault();column.ondrop=async e=>{e.preventDefault();const record=W.find(e.dataTransfer.getData('text/plain'));if(record?.tracker_id===tracker.id&&W.editable())try{await W.update(record,{values:{...record.values,[field.id]:status||null}});await W.refresh();}catch(error){W.error(error);}};
        records.filter(r=>(r.values[field.id]||'')===status).forEach(record=>{const card=W.el('article','ws-task-card');card.append(W.button(record.title,()=>W.recordForm(record,tracker)));card.draggable=W.editable();card.ondragstart=e=>e.dataTransfer.setData('text/plain',record.id);
          if(W.editable()){const choice=W.field(card,'Move '+record.title,status,'text',[{value:'',label:'Not set'},...field.options]);choice.onchange=async()=>{try{await W.update(record,{values:{...record.values,[field.id]:choice.value||null}});await W.refresh();}catch(error){W.error(error);}};}column.append(card);});board.append(column);});host.append(board);return;
    }
    if(W.view==='calendar'){
      const field=tracker.fields.find(f=>f.type==='date');if(!field){empty(host,'Add a date field to use the calendar.');return;}
      host.append(W.el('p','ws-muted','Calendar uses '+field.label));
      renderCalendar(host,records.map(record=>({...record,due_date:record.values[field.id]})),record=>W.recordForm(W.find(record.id),tracker));return;
    }
    const tbody=table(host,['Record',...tracker.fields.map(f=>f.label)]),totals={};
    records.forEach(record=>{const row=W.el('tr'),name=W.el('td');name.append(W.button(record.title,()=>W.recordForm(record,tracker)));row.append(name);
      tracker.fields.forEach(field=>{
        let value=record.values[field.id];if(field.type==='formula')value=record.computed?.[field.id]?.error||record.computed?.[field.id]?.value||'';
        if(field.type==='currency'&&value){const key=field.label+' · '+value.currency;totals[key]=(totals[key]||0)+Number(value.amount);try{value=new Intl.NumberFormat(undefined,{style:'currency',currency:value.currency}).format(value.amount);}catch(e){value=value.amount+' '+value.currency;}}
        else if(field.type==='checkbox')value=value?'✓':'—';else if(field.type==='record')value=W.find(value)?.title||value;
        row.append(W.el('td','',value??'—'));
      });tbody.append(row);
    });
    const summary=W.el('p','ws-muted',records.length+' records');Object.entries(totals).forEach(([currency,total])=>summary.append(document.createTextNode(' · '+currency+' '+total.toLocaleString(undefined,{maximumFractionDigits:2}))));host.append(summary);
  };
  W.fieldForm=tracker=>W.modal('Add a tracker field',body=>({
    label:W.field(body,'Field label'),id:W.field(body,'Field ID, e.g. UnitPrice'),type:W.field(body,'Field type','text','text',['text','number','currency','date','checkbox','status','person','record','formula']),
    options:W.field(body,'Status options, separated by commas','To do, In progress, Done'),currency:W.field(body,'Default currency code','USD'),formula:W.field(body,'Formula, e.g. [Quantity] * [UnitPrice]')
  }),async v=>{
    const field={id:v.id.value.trim(),label:v.label.value,type:v.type.value};if(field.type==='status')field.options=v.options.value.split(',').map(s=>s.trim()).filter(Boolean);if(field.type==='currency')field.currency=v.currency.value.toUpperCase();if(field.type==='formula')field.formula=v.formula.value;
    await W.update(tracker,{fields:[...tracker.fields,field]});
  });
  W.recordForm=(record,chosen)=>{
    const tracker=chosen||W.find(record.tracker_id);if(!tracker)return;
    W.modal(record?'Edit record':'New record',body=>{
      const title=W.field(body,'Record title',record?.title),inputs={};
      tracker.fields.forEach(field=>{
        const value=record?.values[field.id];
        if(field.type==='formula'){body.append(W.el('p','ws-muted',field.label+': '+field.formula));return;}
        if(field.type==='currency'){
          const row=W.el('div','ws-two');body.append(row);inputs[field.id]={amount:W.field(row,field.label+' amount',value?.amount,'number'),currency:W.field(row,field.label+' currency',value?.currency||field.currency)};inputs[field.id].amount.step='any';
        }else{
          const options=field.type==='status'?[{value:'',label:'Not set'},...field.options]:field.type==='person'?[{value:'',label:'Unassigned'},...W.members.map(m=>m.username)]:field.type==='record'?[{value:'',label:'No linked record'},...W.items('record').filter(r=>r.id!==record?.id).map(r=>({value:r.id,label:r.title}))]:null;
          inputs[field.id]=W.field(body,field.label,value,field.type==='number'?'number':field.type==='checkbox'?'checkbox':field.type==='date'?'date':'text',options);
          if(field.type==='number')inputs[field.id].step='any';
        }
      });
      if(record){attachments(body,record);if(W.editable())body.append(W.button('Delete record',()=>W.remove(record)));}if(!W.editable())body.querySelectorAll('input,select').forEach(e=>e.disabled=true);return{title,inputs};
    },W.editable()?async v=>{
      const values={};tracker.fields.forEach(field=>{const input=v.inputs[field.id];if(!input)return;
        values[field.id]=field.type==='currency'?(input.amount.value===''?null:{amount:input.amount.value,currency:input.currency.value.toUpperCase()}):field.type==='checkbox'?input.checked:input.value||null;
      });const data={title:v.title.value,tracker_id:tracker.id,values};if(record)await W.update(record,data);else await W.create('record',data);
    }:null);
  };
  W.importCSV=tracker=>W.modal('Import CSV',body=>{
    body.append(W.el('p','ws-muted','Column headings must use these field IDs: '+tracker.fields.map(f=>f.id).join(', ')+'. The import is atomic: invalid rows leave the tracker unchanged.'));
    const file=W.field(body,'CSV file','','file'),source=W.field(body,'CSV content','','textarea');file.accept='.csv,text/csv';file.onchange=async()=>{if(file.files[0])source.value=await file.files[0].text();};return{source};
  },async v=>{const result=await W.request(W.path('trackers/'+tracker.id+'/import'),'POST',{csv:v.source.value});W.error(new Error('Imported '+result.imported+' records.'));},'Import records');
  W.documentForm=()=>W.modal('New document',body=>({title:W.field(body,'Document title'),project:W.field(body,'Project','','text',[{value:'',label:'No project'},...W.items('project').map(p=>({value:p.id,label:p.title}))])}),async v=>{
    await W.create('doc',{title:v.title.value,body:'',project_id:v.project.value||null});W.section='docs';
  },'Create document');
  W.views.docs=host=>{
    heading(host,'KNOWLEDGE, CLOSE TO THE WORK','Documents');if(W.editable())host.append(W.button('+ Document',W.documentForm,'ws-button ws-primary'));
    W.items('doc').forEach(doc=>{const card=W.el('article','ws-result');W.add(card,W.button(doc.title,()=>W.openDocument(doc)),W.el('small','ws-muted','Updated '+W.date(doc.updated)),W.link('Download Markdown',W.path('documents/'+doc.id+'/export')));if(W.editable())card.append(W.button('Delete document',()=>W.remove(doc)));host.append(card);});
    if(!W.items('doc').length)empty(host,'Create a shared handbook, meeting note, or project document.');
  };
  W.openDocument=async doc=>{
    await window.GlyphWorkspaceEditor.open(W.workspace.id,doc.id);W.root.hidden=true;
    history.replaceState(null,'','#/workspaces/'+W.workspace.id+'/documents/'+doc.id);
    W.installDocNavigation();
  };
  W.installDocNavigation=()=>{
    const current=window.GlyphWorkspaceEditor?.current();if(!current)return;const main=document.getElementById('main');if(!main||document.getElementById('workspaceDocNavigation'))return;
    const nav=W.el('div','ws-toolbar');nav.id='workspaceDocNavigation';nav.style.padding='8px 22px';
    W.add(nav,W.button('← Workspace documents',()=>W.open(current.workspace).then(()=>W.navigate('docs'))),W.link('Export Markdown','/api/workspaces/'+current.workspace+'/documents/'+current.id+'/export'));
    const item=W.find(current.id);if(item)nav.append(W.button('Document attachments',()=>W.modal('Document attachments',host=>attachments(host,item))));
    main.prepend(nav);
  };
  new MutationObserver(()=>W.installDocNavigation()).observe(document.getElementById('main'),{childList:true});
  function messageNode(message){
    const node=W.el('article','ws-message'),header=W.el('div','ws-message-head');W.add(header,W.el('strong','',message.author),W.el('time','',W.date(message.created)));W.add(node,header,W.el('div','ws-message-body',message.body));
    if(message.author===W.user&&W.editable()){
      const actions=W.el('div','ws-inline');W.add(actions,W.button('Edit',()=>W.modal('Edit message',body=>({body:W.field(body,'Message',message.body,'textarea')}),async v=>{await W.update(message,{body:v.body.value});})),
        W.button('Delete',()=>W.confirm('Delete message','Delete your message?',async()=>{await W.request(W.path('entities/'+message.id),'DELETE',{base_revision:message.revision});})));node.append(actions);
    }return node;
  }
  W.views.chat=host=>{
    heading(host,'KEEP THE CONVERSATION WITH THE WORK','Team chat');
    const layout=W.el('div','ws-chat-layout'),channels=W.el('div','ws-channel-list');
    W.items('channel').forEach(channel=>channels.append(W.button((channel.participants.length?'✉ ':'# ')+channel.title+(channel.unread?' · '+channel.unread:''),()=>W.navigate('chat',channel.id))));
    if(W.editable())channels.append(W.button('+ Channel or DM',()=>W.modal('Start a conversation',body=>({title:W.field(body,'Conversation name'),person:W.field(body,'Direct message to','','text',[{value:'',label:'Shared channel — everyone'},...W.members.filter(m=>m.username!==W.user).map(m=>m.username)])}),async v=>{
      const channel=await W.create('channel',{title:v.title.value,participants:v.person.value?[W.user,v.person.value]:[]});W.selected=channel.id;
    })));
    const thread=W.el('div');W.add(layout,channels,thread);host.append(layout);
    const channel=W.find(W.selected)||W.items('channel')[0];if(!channel){empty(thread,'Create a channel to begin.');return;}W.selected=channel.id;thread.append(W.el('h2','',channel.title));
    W.items('message').filter(m=>m.channel_id===channel.id).sort((a,b)=>a.created-b.created).forEach(message=>thread.append(messageNode(message)));
    if(W.editable()){
      const compose=W.el('form','ws-compose'),input=W.el('textarea');input.id='wsMessageInput';input.placeholder='Write a message. Mention a teammate with @username.';input.setAttribute('aria-label','Message');
      const send=W.el('button','ws-button ws-primary','Send');send.type='submit';W.add(compose,input,send);thread.append(compose);
      compose.onsubmit=async e=>{e.preventDefault();send.disabled=true;try{await W.create('message',{channel_id:channel.id,body:input.value});input.value='';await W.request(W.path('read'),'POST',{channel_id:channel.id});await W.refresh();}catch(error){W.error(error);}finally{send.disabled=false;}};
    }
  };
  W.views.inbox=host=>{
    heading(host,'WHAT NEEDS YOUR ATTENTION','Inbox');const list=W.el('div');host.append(list);
    W.request(W.path('notifications')).then(response=>{
      if(W.section!=='inbox')return;
      response.notifications.forEach(n=>list.append(W.button((n.seen?'':'● ')+n.message+' · '+W.date(n.created),()=>W.openEntity(n.entity),'ws-result')));
      if(!response.notifications.length)empty(list,'You’re all caught up.');
      host.append(W.button('Mark all read',async()=>{await W.request(W.path('read'),'POST',{notifications:true});W.render();}));
    }).catch(W.error);
  };
  W.views.activity=host=>{
    heading(host,'A SHARED RECORD OF PROGRESS','Activity');
    const list=W.el('div');host.append(list);let cursor=0;
    const more=W.button('Load more',async()=>{const response=await W.request(W.path('events')+'?cursor='+cursor);response.events.forEach(event=>list.append(W.el('p','ws-muted',W.date(event.created)+' · '+event.actor+' · '+event.action+' · '+event.title)));cursor=response.cursor;more.disabled=response.events.length===0;});host.append(more);more.click();
  };
})();
