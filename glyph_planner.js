/* Private personal planning, using Glyph’s existing shell and request helper. */
(() => {
  'use strict';
  const W=window.GlyphWorkspaces, S=window.GlyphShell, A=window.GlyphApp;
  const P=window.GlyphPlanner={date:W.today(),view:S.isPhone()?'day':'week',workspace:'personal',user:null,
    state:null,draft:null,host:null,busy:false,error:'',message:'',version:0,loadVersion:0,explicitDate:false,scroll:null,useAI:false,reschedule:false,coachOpen:true};
  const el=W.el, button=(text,action,cls='g-button g-outline')=>S.button(text,null,action,cls);
  const labels={add:'New',move:'Moved',remove:'Remove',previous:'Previous',fixed:'Commitment',planner:'Approved'};
  const days=['Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday'];
  const counts=changes=>Object.fromEntries(['add','move','remove'].map(action=>[action,changes.filter(change=>change.action===action).length]));
  const dateShift=(value,amount)=>{const date=new Date(value+'T12:00:00Z');date.setUTCDate(date.getUTCDate()+amount);return date.toISOString().slice(0,10);};
  const localValue=(seconds,tz)=>{
    const parts=Object.fromEntries(new Intl.DateTimeFormat('en-CA',{timeZone:tz,year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).formatToParts(new Date(seconds*1000)).map(part=>[part.type,part.value]));
    return `${parts.year}-${parts.month}-${parts.day}T${parts.hour}:${parts.minute}`;
  };
  const timeLabel=(seconds,tz)=>new Intl.DateTimeFormat(undefined,{timeZone:tz,hour:'numeric',minute:'2-digit',timeZoneName:'short'}).format(new Date(seconds*1000));
  const interval=(event,tz)=>timeLabel(event.start,tz)+' – '+timeLabel(event.end,tz);
  const datedInterval=(event,tz)=>localValue(event.start,tz).slice(0,10)+' · '+interval(event,tz);
  const offsetValue=(seconds,tz)=>{const offset=Math.round((Date.parse(localValue(seconds,tz)+'Z')/1000-seconds)/60);return (offset<0?'-':'+')+String(Math.floor(Math.abs(offset)/60)).padStart(2,'0')+':'+String(Math.abs(offset)%60).padStart(2,'0');};
  const withOffset=(value,offset)=>{if(offset&&!/^[+-](?:[01]\d|2[0-3]):[0-5]\d$/.test(offset))throw Error('Use a UTC offset such as -07:00, or leave it blank.');return value+offset;};
  const request=(tail,method='POST',data={})=>W.request('/api/planner'+tail,method,{workspace:P.workspace,...data});
  const context=()=>{const version=P.version,workspace=P.workspace,user=P.user,host=P.host;return ()=>version===P.version&&workspace===P.workspace&&user===A.user&&S.area==='personal'&&S.screen==='planner'&&host===P.host&&host?.isConnected;};

  // Layout uses elapsed minutes from each local midnight: DST days can be 23 or 25 hours.
  P.geometry=(event,day)=>({top:(Math.max(event.start,day.start)-day.start)/60,
    height:(Math.min(event.end,day.end)-Math.max(event.start,day.start))/60});
  P.layout=(items,day)=>{
    const sorted=items.filter(item=>item.event.start<day.end&&item.event.end>day.start).map(item=>({...item,...P.geometry(item.event,day)})).sort((a,b)=>a.top-b.top||b.height-a.height);
    let cluster=[],ends=[],until=-Infinity;
    const finish=()=>{for(const item of cluster)item.lanes=ends.length;};
    for(const item of sorted){if(item.top>=until){finish();cluster=[];ends=[];until=-Infinity;}let lane=ends.findIndex(end=>end<=item.top);if(lane<0)lane=ends.length;ends[lane]=item.top+item.height;item.lane=lane;cluster.push(item);until=Math.max(until,item.top+item.height);}
    finish();return sorted;
  };
  P.counts=counts;
  P.currentItems=()=>{
    const changes=P.draft?.changes||[],byId=new Map(changes.map(change=>[change.id,change]));
    const items=P.state.events.map(event=>({event,change:byId.get(event.id),status:byId.get(event.id)?.action==='move'?'previous':byId.get(event.id)?.action==='remove'?'remove':event.kind}));
    for(const change of changes)if(change.action!=='remove')items.push({event:change.event,change,status:change.action});
    return items;
  };
  P.deviceTimezone=()=>Intl.DateTimeFormat().resolvedOptions().timeZone||'UTC';
  P.initializeTimezone=async state=>{
    if(state.timezone_saved!==false||state.preferences.timezone===P.deviceTimezone())return false;
    await request('/preferences','POST',{preferences:{...state.preferences,timezone:P.deviceTimezone()},base_version:state.calendar_version});return true;
  };
  P.load=async()=>{
    if(P.state&&(P.state.date!==P.date||P.state.view!==P.view))P.state=null;
    const validContext=context(),epoch=++P.loadVersion,date=P.date,view=P.view;
    const current=()=>validContext()&&epoch===P.loadVersion&&date===P.date&&view===P.view;P.busy=true;P.render();
    try{
      const state=await W.request('/api/planner?'+new URLSearchParams({workspace:P.workspace,date:P.date,view:P.view,...(P.draft?{draft_id:P.draft.id}:{})}));
      if(!current())return;P.state=state;
      if(await P.initializeTimezone(state)){if(current()){P.state=null;await P.load();}return;}
      if(!current())return;
      if(P.draft&&state.approved_draft?.id===P.draft.id){P.draft=null;P.message='This plan was already approved. Your saved calendar is up to date.';}
      if(!P.explicitDate&&state.preferences){const today=localValue(Date.now()/1000,state.preferences.timezone).slice(0,10);P.explicitDate=true;if(today!==P.date){P.date=today;await P.load();}}
    }catch(error){if(current())P.error=error.message;}
    finally{if(current()){P.busy=false;P.render();}}
  };
  P.act=async action=>{
    if(P.busy)return;const current=context();P.busy=true;P.error='';P.message='';P.render();
    try{await action(current);}catch(error){if(current())P.error=error.message;}
    finally{if(current()){P.busy=false;P.render();}}
  };
  const abandon=async()=>{if(P.draft){const draft=P.draft,user=P.user;try{await request('/reject','POST',{id:draft.id,revision:draft.revision});}catch(error){if(error.status!==404)throw error;}if(P.user===user&&A.user===user&&P.draft?.id===draft.id&&P.draft.revision===draft.revision)P.draft=null;}};
  const changeView=(date,view)=>{
    const action=()=>P.act(async current=>{await abandon();if(!current())return;P.date=date;P.view=view;P.explicitDate=true;await P.load();});
    if(P.draft)W.confirm('Discard this draft?','Changing the calendar view discards these unapproved suggestions. Your approved events stay saved.',action);else action();
  };
  P.generate=(view=P.view,date=P.date)=>P.act(async current=>{
    await abandon();if(!current())return;const previous={view:P.view,date:P.date,state:P.state};P.view=view;P.date=date;P.explicitDate=true;
    try{const draft=await request('/generate','POST',{date,view,reschedule:P.reschedule,use_ai:P.useAI});if(current()){P.draft=draft;await P.load();}}
    catch(error){if(current()){P.view=previous.view;P.date=previous.date;P.state=previous.state;}throw error;}
  });
  P.plan=(view,date=P.date)=>{const run=()=>P.generate(view,date);if(P.draft)W.confirm('Replace this draft?','Generate a new plan from your current tasks and commitments? Approved events stay saved.',run);else return run();};
  P.today=()=>localValue(Date.now()/1000,P.state?.preferences.timezone||Intl.DateTimeFormat().resolvedOptions().timeZone).slice(0,10);
  P.nextWeek=date=>{const weekday=(new Date(date+'T12:00:00Z').getUTCDay()+6)%7;return dateShift(date,7-weekday);};
  P.changeView=changeView;
  P.approve=()=>P.act(async()=>{
    const user=P.user,draft=P.draft;
    const result=await request('/approve','POST',{id:draft.id,revision:draft.revision});
    if(P.user!==user||A.user!==user)return;
    if(P.draft?.id===draft.id&&P.draft.revision===draft.revision)P.draft=null;
    P.message=`Saved ${result.counts.add} additions, ${result.counts.move} moves, and ${result.counts.remove} removals.`;
    if(S.area==='personal'&&S.screen==='planner')await P.load();
  });
  P.reject=()=>P.act(async current=>{await abandon();if(current())P.message='Draft rejected. Your calendar is unchanged.';});
  P.changeDraft=async(tail,data={})=>{
    const active=context(),draft=P.draft,user=P.user,result=await request(tail,'POST',{id:draft.id,revision:draft.revision,...data});
    if(P.user===user&&A.user===user&&P.draft?.id===draft.id&&P.draft.revision===draft.revision){P.draft=result;if(!active()&&S.area==='personal'&&S.screen==='planner'&&P.host?.isConnected)P.render();}
    return result;
  };
  P.undo=()=>P.draft?.can_undo?P.act(async current=>{await P.changeDraft('/undo');if(current())P.message='Last draft edit undone. Your saved calendar is unchanged.';}):Promise.resolve();
  P.edit=data=>P.changeDraft('/draft',data);
  P.saveInputs=async(tail,data,apply=()=>{})=>{
    const current=context();await request(tail,'POST',data);if(!current())return;apply();
    try{await abandon();}catch(error){P.error='Your changes were saved, but the old draft could not be discarded. Refresh and regenerate before approval.';}
    await P.load();
  };
  P.cardInterval=(event,tz)=>{
    const label=seconds=>{let text=localValue(seconds,tz).slice(11);if(offsetValue(event.start,tz)!==offsetValue(event.end,tz)){const name=new Intl.DateTimeFormat('en',{timeZone:tz,timeZoneName:'short'}).formatToParts(new Date(seconds*1000)).find(part=>part.type==='timeZoneName').value;text+=' '+name;}return text;};
    return label(event.start)+'–'+label(event.end);
  };
  P.goalCoverage=()=>{
    const tasks=new Map(P.state.tasks.map(task=>[task.id,task])),first=P.state.days[0].start,last=P.state.days[P.state.days.length-1].end;
    return (P.state.preferences.goal_priorities||[]).filter(goal=>goal.active&&P.state.tasks.some(task=>task.goal_id===goal.id)).map(goal=>{
      const blocks=P.currentItems().filter(item=>!['previous','remove'].includes(item.status)&&item.event.kind==='planner'&&tasks.get(item.event.task_id)?.goal_id===goal.id);
      return {goal,blocks:blocks.length,minutes:Math.round(blocks.reduce((sum,item)=>sum+Math.max(0,Math.min(item.event.end,last)-Math.max(item.event.start,first))/60,0))};
    });
  };
  P.reviewText=(draft,state)=>{
    if(draft.base_revision!==state.revision)return 'Your tasks or calendar changed after this draft. Regenerate to recheck the proposed times.';
    if(!draft.changes.length)return draft.unscheduled.length?'No new blocks fit this plan. Review the task reasons below or adjust your preferences.':'No calendar changes are needed for this draft.';
    if(draft.changes.every(change=>change.action==='remove'))return 'Review this requested removal. Your saved calendar stays unchanged until approval.';
    return 'Your proposed blocks use available time within your working hours. Fixed commitments are protected, and nothing changes until you approve.';
  };
  P.insight=(change,task,prefs)=>{
    if(change.action==='remove')return 'This removal was explicitly requested; fixed commitments cannot be removed by planning.';
    const start=localValue(change.event.start,prefs.timezone),end=localValue(change.event.end,prefs.timezone),focus=start.slice(0,10)===end.slice(0,10)&&start.slice(11)>=prefs.focus_start&&end.slice(11)<=prefs.focus_end;
    const parts=[change.edited?'You chose this time. Working hours, breaks, capacity and conflicts were rechecked.':change.action==='move'?'Moves unfinished planner-owned work into available time.':'Planned with working hours, breaks and daily capacity limits.'];
    if(focus&&['high','urgent'].includes(P.priority(task)))parts.push('Priority work fits your configured focus period.');
    const deadline=task?.effective_due_date||task?.due_date;
    if(deadline)parts.push(localValue(change.event.end-1,prefs.timezone).slice(0,10)<=deadline?'Scheduled before its '+deadline+' task or goal deadline.':'The current deadline is '+deadline+'; regenerate to recheck it.');
    if(task?.goal?.active)parts.push('Supports '+task.goal.title+' ('+task.goal.priority+' goal priority).');
    const analysis=P.draft?.analysis?.[change.event.task_id];if(analysis&&change.action==='add'&&!task?.duration_minutes){const actual=(change.event.end-change.event.start)/60;parts.push('AI estimated '+analysis.minutes+' minutes'+(actual!==analysis.minutes?'; this block is now '+actual+' minutes.':'.'));}
    if(task?.duration_minutes){const actual=(change.event.end-change.event.start)/60;parts.push('Entered estimate: '+task.duration_minutes+' minutes'+(actual!==task.duration_minutes?'; this block is now '+actual+' minutes.':'.'));}if(P.draft?.analysis?.[change.event.task_id])parts.push('AI suggests estimates and relative priority; the calendar rules verify available time.');return parts.join(' ');
  };
  P.priority=task=>task?.effective_priority||task?.priority||'normal';
  P.details=item=>{
    const {event,change,status}=item,tz=P.state.preferences.timezone;
    P.selected=event.id;for(const card of P.host.querySelectorAll('.gp-event'))card.dataset.selected=String(card.dataset.eventId===event.id);
    W.modal(event.title,host=>{
      host.append(el('p','gp-tag',labels[status]),el('p','',datedInterval(event,tz)),el('p','g-muted',tz));
      if(change?.previous&&change.action==='move')host.append(el('p','',`Previous: ${datedInterval(change.previous,tz)}. Proposed: ${datedInterval(change.event,tz)}.`));
      if(change)host.append(el('p','g-muted',P.insight(change,P.state.tasks.find(task=>task.id===change.event.task_id),P.state.preferences)));
      const source=P.state.tasks.find(task=>task.id===event.task_id);if(source)host.append(button('Edit task details',()=>{W.modalClose();P.task(source);}));
      if(!change){
        if(event.editable)host.append(button('Move this block',()=>{W.modalClose();P.move(event);}),button('Propose removal',()=>{W.modalClose();const action=()=>P.act(async current=>{await abandon();const draft=await request('/remove','POST',{event_id:event.id,date:P.date,view:P.view});if(current())P.draft=draft;});if(P.draft)W.confirm('Replace this draft?','This creates a separate removal proposal. Nothing is removed until approval.',action);else action();}));
        else host.append(el('p','g-muted','This commitment is protected from planner changes.'));
        return {};
      }
      const candidate=change.event;
      host.append(button('Discard this suggestion',()=>{W.modalClose();P.act(current=>P.edit({change_id:change.id,discard:true}));}));
      if(change.action==='remove')return {};
      const row=el('div','ws-two');host.append(row);
      const start=W.field(row,'Proposed start',localValue(candidate.start,tz),'datetime-local'),end=W.field(row,'Proposed end',localValue(candidate.end,tz),'datetime-local');
      const offsets=el('details');offsets.append(el('summary','','UTC offsets for repeated daylight-saving hours'));host.append(offsets);
      const startOffset=W.field(offsets,'Start UTC offset',offsetValue(candidate.start,tz)),endOffset=W.field(offsets,'End UTC offset',offsetValue(candidate.end,tz));start.oninput=()=>{startOffset.value='';};end.oninput=()=>{endOffset.value='';};
      const duration=W.field(host,'Duration (minutes)',(candidate.end-candidate.start)/60,'number');duration.min='5';duration.max='480';duration.step='5';
      let useDuration=false;duration.oninput=()=>{useDuration=true;};end.addEventListener('input',()=>{useDuration=false;});
      host.append(el('p','g-muted','Changing Duration recalculates the end from Start; editing End uses that time instead. Conflicts, breaks and capacity are rechecked.'));
      return {start,end,startOffset,endOffset,duration,useDuration:()=>useDuration};
    },change&&change.action!=='remove'?async values=>{
      const current=context();const data={change_id:change.id,start:withOffset(values.start.value,values.startOffset.value)};
      if(values.useDuration())data.duration_minutes=Number(values.duration.value);else data.end=withOffset(values.end.value,values.endOffset.value);
      await P.edit(data);if(current())P.render();
    }:undefined,'Update suggestion');
  };
  P.preferences=()=>W.modal('Planner preferences',host=>{
    const prefs=P.state.preferences,fields={};
    fields.timezone=W.field(host,'Time zone (IANA)',prefs.timezone);host.append(el('p','g-muted','For this device: '+Intl.DateTimeFormat().resolvedOptions().timeZone+'. All calendar labels use the selected time zone.'));
    const row=el('div','ws-two');host.append(row);
    for(const [key,label] of [['work_start','Work starts'],['work_end','Work ends'],['focus_start','Focus starts'],['focus_end','Focus ends']])fields[key]=W.field(row,label,prefs[key],'time');
    for(const [key,label] of [['default_minutes','Default task duration (minutes)'],['daily_minutes','Daily task capacity (minutes)'],['break_minutes','Break after each task (minutes)'],['buffer_minutes','Buffer between commitments (minutes)']])fields[key]=W.field(row,label,prefs[key],'number');
    for(const [key,label] of [['workdays','Scheduling days'],['visible_days','Visible days in Week view']]){const group=el('fieldset','gp-day-options');group.append(el('legend','',label));fields[key]=days.map((name,index)=>{const label=el('label'),check=el('input');check.type='checkbox';check.checked=prefs[key].includes(index);label.append(check,el('span','',name.slice(0,3)));group.append(label);return check;});host.append(group);}
    fields.snap_minutes=W.field(row,'Snap draft edits (minutes)',String(prefs.snap_minutes||15),'text',['5','10','15','30']);
    fields.goals=W.field(host,'Extra planning context (optional)',prefs.goals,'textarea');
    const advanced=el('fieldset','gp-advanced');advanced.append(el('legend','','Planning options'));host.append(advanced);
    fields.reschedule=W.field(advanced,'Reschedule incomplete planner blocks',P.reschedule,'checkbox');
    fields.useAI=W.field(advanced,'Use connected AI for estimates and priorities',P.useAI,'checkbox');fields.useAI.disabled=!P.state.ai.configured;
    advanced.append(el('p','g-muted','AI receives eligible task titles, descriptions, durations, priorities, deadlines, linked goals and focus preferences when enabled. Note bodies, calendar details and DMs are excluded.'));
    host.append(button('Use device time zone',()=>{fields.timezone.value=Intl.DateTimeFormat().resolvedOptions().timeZone;}));
    return fields;
  },async fields=>{
    const prefs={...P.state.preferences};for(const key of ['timezone','work_start','work_end','focus_start','focus_end','goals'])prefs[key]=fields[key].value;
    for(const key of ['default_minutes','daily_minutes','break_minutes','buffer_minutes','snap_minutes'])prefs[key]=Number(fields[key].value);
    for(const key of ['workdays','visible_days'])prefs[key]=fields[key].flatMap((input,index)=>input.checked?[index]:[]);
    await P.saveInputs('/preferences',{preferences:prefs,base_version:P.state.calendar_version},()=>{P.reschedule=fields.reschedule.checked;P.useAI=fields.useAI.checked;P.scroll=null;});
  },'Save preferences');
  P.commitment=()=>{
    const requestId=crypto.randomUUID(),tz=P.state.preferences.timezone;
    W.modal('Add a fixed commitment',host=>{
      const title=W.field(host,'Title'),row=el('div','ws-two');host.append(row);
      const start=W.field(row,'Start',P.date+'T09:00','datetime-local'),end=W.field(row,'End',P.date+'T10:00','datetime-local');
      const offsets=el('details');offsets.append(el('summary','','UTC offsets for repeated daylight-saving hours'));host.append(offsets);
      const startOffset=W.field(offsets,'Start UTC offset (optional)'),endOffset=W.field(offsets,'End UTC offset (optional)');
      const allDay=W.field(host,'All-day commitment',false,'checkbox');allDay.onchange=()=>{if(allDay.checked){start.value=start.value.slice(0,10)+'T00:00';end.value=dateShift(start.value.slice(0,10),1)+'T00:00';}};
      const repeat=W.field(host,'Repeat','none','text',['none','daily','weekly']),until=W.field(host,'Repeat until (optional)',dateShift(P.date,90),'date');
      host.append(el('p','g-muted',tz+' · All-day end dates are exclusive. Recurring times skipped by DST shift forward; repeated times keep the first occurrence’s fold. Fixed commitments are protected from planner changes.'));
      return {title,start,end,startOffset,endOffset,allDay,repeat,until};
    },async values=>{
      await request('/commitments','POST',{title:values.title.value,start:values.allDay.checked?values.start.value:withOffset(values.start.value,values.startOffset.value),end:values.allDay.checked?values.end.value:withOffset(values.end.value,values.endOffset.value),
        all_day:values.allDay.checked,timezone:tz,request_id:requestId,base_version:P.state.calendar_version,
        recurrence:values.repeat.value==='none'?null:{frequency:values.repeat.value,...(values.until.value?{until:values.until.value}:{})}});
      P.message='Commitment saved. Regenerate any existing draft to include it.';await P.load();
    },'Save commitment');
  };
  P.periodLabel=()=>{
    const dates=P.state?.days.map(day=>day.date)||[P.date],format=value=>new Intl.DateTimeFormat(undefined,{timeZone:'UTC',month:'short',day:'numeric',year:'numeric'}).format(new Date(value+'T12:00:00Z'));
    return P.view==='day'?format(P.date):format(dates[0])+' – '+format(dates[dates.length-1]);
  };
  P.editPlan=()=>W.modal('Edit proposed plan',host=>{
    for(const change of P.draft.changes)host.append(button(labels[change.action]+' · '+change.event.title+' · '+datedInterval(change.event,P.state.preferences.timezone),()=>{W.modalClose();P.details({event:change.event,change,status:change.action});}));
    return {};
  });
  P.schedule=task=>W.modal('Schedule '+task.title,host=>{
    const source=P.state.tasks.find(value=>value.id===task.id),date=source?.start_date>P.date?source.start_date:P.date;
    const start=W.field(host,'Proposed start',date+'T'+P.state.preferences.work_start,'datetime-local'),duration=W.field(host,'Duration (minutes)',task.minutes,'number');duration.min='5';duration.max='480';duration.step='5';
    const offset=W.field(host,'UTC offset (optional, for repeated hours)');if(source?.effective_due_date||source?.due_date)host.append(el('p','g-muted','Task/goal deadline: '+(source.effective_due_date||source.due_date)));host.append(el('p','g-muted','Add this task to your proposal. Working hours, deadlines, breaks and conflicts are checked; nothing is saved until approval.'));return {start,duration,offset};
  },async fields=>{const current=context();await P.edit({task_id:task.id,start:withOffset(fields.start.value,fields.offset.value),duration_minutes:Number(fields.duration.value)});if(current())P.render();},'Add to proposal');
  P.coach=host=>{
    const coach=el('aside','gp-coach');coach.setAttribute('aria-label','Planning coach');const head=el('header','gp-coach-head'),title=el('div');title.append(el('span','gp-coach-icon','✦'),el('h2','',Object.keys(P.draft?.analysis||{}).length?'AI Coach':'Planning coach'));
    const close=button('×',()=>{P.coachOpen=false;P.render();},'g-button gp-coach-close');close.setAttribute('aria-label','Close planning coach');head.append(title,close);coach.append(head);
    const draft=P.draft,prefs=P.state.preferences;
    coach.append(el('p','gp-coach-intro',draft?P.reviewText(draft,P.state):'Build your day around what matters. Add your tasks and goals, then preview a plan before saving it.'));
    coach.append(el('p','gp-ai-note',draft?draft.ai_status:P.useAI?'Connected AI will help estimate and prioritize eligible tasks.':P.state.ai.configured?'AI is connected. Turn on AI planning for task estimates and prioritization.':'Rules-based planning works now. Connect AI for task estimates and prioritization.'));
    const tasks=new Map(P.state.tasks.map(task=>[task.id,task]));
    if(draft){
      const facts=el('ul','gp-coach-facts'),active=draft.changes.filter(change=>change.action!=='remove');
      if(P.state.events.some(event=>event.kind==='fixed'))facts.append(el('li','','Existing fixed commitments stay protected.'));
      const priority=active.filter(change=>['high','urgent'].includes(P.priority(tasks.get(change.event.task_id))));
      if(priority.length)facts.append(el('li','',priority.length+' priority '+(priority.length===1?'task':'tasks')+' in this proposal: '+priority.slice(0,3).map(change=>change.event.title).join(', ')+'.'));
      const moved=draft.changes.filter(change=>change.action==='move');if(moved.length)facts.append(el('li','',moved.length+' flexible '+(moved.length===1?'block has':'blocks have')+' proposed time changes.'));
      if(draft.unscheduled.length)facts.append(el('li','',draft.unscheduled.length+' '+(draft.unscheduled.length===1?'task needs':'tasks need')+' another time. Review the reasons below.'));coach.append(facts);
    }
    const coverage=P.goalCoverage(),goals=el('details','gp-goal-coverage');goals.open=true;goals.append(el('summary','','Goals in this plan'));
    if(coverage.length)for(const value of coverage){const row=button('',()=>P.goalForm(value.goal),'g-button gp-goal-row'),dot=el('span','gp-goal-dot'),text=el('span');dot.dataset.tone=P.tone(value.goal.id);text.append(el('strong','',value.goal.title),el('small','',value.goal.priority+' priority · '+value.blocks+' blocks · '+value.minutes+' min'));row.append(dot,text);goals.append(row);}
    else goals.append(el('p','g-muted','Link a personal task to a goal to see its scheduled time here.'));goals.append(button('Manage goals',P.goals));coach.append(goals);
    if(draft?.changes.length){const details=el('details','gp-decisions');details.append(el('summary','','Why these times?'));for(const change of draft.changes){const row=el('article');row.append(el('strong','',change.event.title),el('span','',datedInterval(change.event,prefs.timezone)),el('p','',P.insight(change,tasks.get(change.event.task_id),prefs)),button('Review block',()=>P.details({event:change.event,change,status:change.action})));details.append(row);}coach.append(details);}
    if(draft?.unscheduled.length){const details=el('details','gp-coach-unscheduled');details.open=true;details.append(el('summary','','Tasks not scheduled ('+draft.unscheduled.length+')'));for(const task of draft.unscheduled){const row=el('article');row.append(el('strong','',task.title),el('p','g-muted',task.reason));details.append(row);}coach.append(details);}
    if(prefs.goals)coach.append(el('p','gp-goals','Your planning context: '+prefs.goals));host.append(coach);
  };
  P.tone=id=>{let value=0;for(const char of id||'')value=(value*31+char.charCodeAt(0))>>>0;return ['blue','sage','lilac','peach','rose'][value%5];};
  P.render=()=>{
    const host=P.host;if(!host?.isConnected)return;
    const previous=host.querySelector('.gp-calendar-scroll');if(previous?.dataset.positioned==='true')P.scroll={key:previous.dataset.key,row:previous.scrollTop/Number(previous.dataset.scale),left:previous.scrollLeft};
    host.replaceChildren();host.append(el('h1','gp-sr-only','Smart Planner'));
    const controls=el('section','gp-controls');controls.setAttribute('aria-label','Planner controls');host.append(controls);
    const primary=el('div','gp-primary-actions'),eligible=P.state?.tasks.some(task=>!task.completed);
    for(const [view,label] of [['day','Plan My Day'],['week','Plan My Week']]){const control=button(label,()=>P.plan(view),view===P.view?'g-button g-primary':'g-button g-outline');control.disabled=!eligible;primary.append(control);}controls.append(primary);
    const navigation=el('div','gp-date-navigation');navigation.setAttribute('role','group');navigation.setAttribute('aria-label','Calendar dates');
    const previousDay=button('‹',()=>changeView(dateShift(P.date,P.view==='day'?-1:-7),P.view)),nextDay=button('›',()=>changeView(dateShift(P.date,P.view==='day'?1:7),P.view));previousDay.setAttribute('aria-label','Previous '+P.view);nextDay.setAttribute('aria-label','Next '+P.view);
    const datePicker=el('label','gp-date-picker');datePicker.append(el('span','',P.periodLabel()));const date=el('input');date.type='date';date.value=P.date;date.setAttribute('aria-label','Selected planning date');date.onchange=()=>{if(date.value)changeView(date.value,P.view);};datePicker.append(date);
    navigation.append(previousDay,datePicker,nextDay,button('Today',()=>changeView(P.today(),P.view)));controls.append(navigation);
    const secondary=el('div','gp-secondary-actions'),views=el('div','gp-view-switch');views.setAttribute('role','group');views.setAttribute('aria-label','Calendar view');for(const view of ['day','week']){const control=button(view==='day'?'Day':'Week',()=>changeView(P.date,view));control.setAttribute('aria-pressed',String(P.view===view));views.append(control);}
    secondary.append(views,button('Add task',()=>P.task()),button('Add commitment',P.commitment),button('Preferences',P.preferences));controls.append(secondary);
    if(P.error){const error=el('p','gp-error',P.error);error.setAttribute('role','alert');error.tabIndex=-1;host.append(error);}
    if(P.message){const message=el('p','gp-message',P.message);message.setAttribute('role','status');host.append(message);}
    if(!P.state){const loading=el('div','gp-loading',P.busy?'Loading your calendar…':'Your calendar could not load.');loading.setAttribute('role','status');host.append(loading,button('Refresh',()=>P.act(()=>P.load())));host.setAttribute('aria-busy',String(P.busy));host.querySelectorAll('button,input').forEach(control=>control.disabled=P.busy||control.textContent!=='Refresh');return;}
    const prefs=P.state.preferences,context=el('div','gp-context-line');context.append(button(prefs.timezone,P.preferences,'g-button gp-timezone'),el('span','',prefs.work_start+'–'+prefs.work_end),button('Working hours',P.focusHours,'g-button'),button('Refresh',()=>P.act(()=>P.load()),'g-button'));
    const ready=P.state.ai.configured&&P.state.ai.model;
    if(ready)context.append(button(P.useAI?'AI planning on':'Rules only',()=>{P.useAI=!P.useAI;P.render();},'g-button gp-ai-status'),button('AI settings',P.connection,'g-button'));
    else context.append(button('Connect AI',P.connection,'g-button gp-ai-status'));
    const coachToggle=button(P.coachOpen?'Coach visible':'Show coach',()=>{P.coachOpen=!P.coachOpen;P.render();},'g-button');coachToggle.setAttribute('aria-expanded',String(P.coachOpen));context.append(coachToggle);
    const today=P.today(),weekday=(new Date(today+'T12:00:00Z').getUTCDay()+6)%7,nextWeek=P.nextWeek(today);
    if(P.view==='week'&&weekday>=4&&P.date>=dateShift(nextWeek,-7)&&P.date<nextWeek){const plan=button('Plan next week · '+nextWeek,()=>P.plan('week',nextWeek),'g-button');plan.disabled=!eligible;context.append(plan);}host.append(context);
    if(!eligible){const empty=el('section','gp-empty');empty.append(el('h2','','Make room for what matters'),el('p','','Add a personal task, link a goal, and preview your plan. Your existing commitments stay visible.'),button('Add your first task',()=>P.task(),'g-button g-primary'),button('Set a goal',()=>P.goalForm()));host.append(empty);}
    const workspace=el('div','gp-workbench');workspace.dataset.coach=String(P.coachOpen);workspace.dataset.draft=String(!!P.draft);const calendar=el('section','gp-calendar-panel');calendar.setAttribute('aria-label','Calendar and proposal');workspace.append(calendar);host.append(workspace);
    P.calendar(calendar);if(P.coachOpen)P.coach(workspace);
    if(P.draft){
      const summary=el('section','gp-review');summary.setAttribute('aria-label','Review proposed changes');const total=counts(P.draft.changes),copy=el('div','gp-review-copy'),totals=el('div','gp-review-counts');for(const [key,label] of [['add','added'],['move','moved'],['remove','removed']]){const count=el('strong','',total[key]+' '+label);count.dataset.status=key;totals.append(count);}copy.append(totals,el('small','','Unsaved draft · unapproved edits are lost on reload.'));summary.append(copy);
      const actions=el('div','gp-review-actions'),approve=button('Approve Plan',P.approve,'g-button gp-approve');approve.disabled=!P.draft.changes.length;
      if(P.state.revision!==P.draft.base_revision){approve.disabled=true;summary.append(el('p','gp-error','Your tasks or calendar changed. Use Plan My Day or Plan My Week to regenerate before approval.'));}
      const edit=button('Edit Plan',P.editPlan);edit.disabled=!P.draft.changes.length;const undo=button('Undo edit',P.undo);undo.disabled=!P.draft.can_undo;actions.append(undo,edit,button('Reject Plan',P.reject),approve);summary.append(actions);calendar.append(summary);
    }
    const legend=el('div','gp-legend');for(const [key,label] of [['fixed','Saved / commitment'],['add','New'],['move','Moved'],['remove','Removed']]){const item=el('span','gp-legend-item',label);item.dataset.status=key;legend.append(item);}legend.append(el('span','gp-hours-hint','Drafts: drag to move · '+(prefs.snap_minutes||15)+' min snap · click to edit'));calendar.append(legend);
    if(P.draft?.unscheduled.length){const section=el('section','gp-unscheduled-list');section.append(el('h2','','Unscheduled tasks · '+P.draft.unscheduled.length));for(const task of P.draft.unscheduled){const original=P.state.tasks.find(value=>value.id===task.id),row=el('article'),text=el('div','gp-unscheduled-title');text.append(el('strong','',task.title),el('small','',task.reason));const priority=el('span','gp-priority',P.priority(original));priority.dataset.priority=P.priority(original);row.append(text,priority,el('span','gp-task-meta',task.minutes+' min'),el('span','gp-task-meta',(original?.effective_due_date||original?.due_date)?'Due '+(original.effective_due_date||original.due_date):'No deadline'));
      const saved=P.state.events.find(event=>event.workspace===P.workspace&&event.task_id===task.id&&event.kind==='planner');const schedule=button(saved?'Review saved block':'Schedule',()=>saved?P.details({event:saved,status:'planner'}):P.schedule(task));schedule.disabled=!!saved&&!saved.editable;row.append(schedule);section.append(row);}host.append(section);}
    const tasks=el('details','gp-personal-tasks');tasks.append(el('summary','','Personal tasks · '+P.state.tasks.length));
    const active=P.state.tasks.filter(task=>!task.completed),done=P.state.tasks.filter(task=>task.completed);
    const taskButton=task=>{const control=button(task.title+(task.completed?' · Completed':' · '+P.priority(task)+(task.goal?.active?' · '+task.goal.title:'')+((task.effective_due_date||task.due_date)?' · Due '+(task.effective_due_date||task.due_date):'')),()=>P.task(task));control.setAttribute('aria-label','Edit personal task: '+task.title);return control;};
    for(const task of active)tasks.append(taskButton(task));if(done.length){const details=el('details');details.append(el('summary','','Completed tasks ('+done.length+')'));for(const task of done)details.append(taskButton(task));tasks.append(details);}if(P.state.tasks.length)host.append(tasks);
    host.setAttribute('aria-busy',String(P.busy));if(P.busy)host.querySelectorAll('button,input').forEach(control=>control.disabled=true);
  };
  // Weekly rows align local clock times; repeated DST minutes get their own rows.
  P.timeline=(infos,tz,view)=>{
    const key=tz+'|'+view+'|'+infos.map(info=>info.start+':'+info.end).join(',');if(P.axisCache?.key===key)return P.axisCache;
    const clock=new Intl.DateTimeFormat('en-GB',{timeZone:tz,hour:'2-digit',minute:'2-digit',hourCycle:'h23'}),perDay={},repeated=new Set();
    for(const info of infos){
      const entries=[],seen=new Map(),normal=info.end-info.start===86400;
      for(let stamp=info.start,index=0;stamp<info.end;stamp+=60,index++){
        const text=normal?null:clock.format(new Date(stamp*1000)),minute=normal?index:Number(text.slice(0,2))*60+Number(text.slice(3,5)),repeat=seen.get(minute)||0;
        seen.set(minute,repeat+1);if(repeat)repeated.add(minute);entries.push({stamp,minute,repeat});
      }perDay[info.date]={entries};
    }
    const rows=[],lookup=new Map(),normalRows=new Map();
    if(view==='day'){for(const entry of perDay[infos[0].date].entries){lookup.set(entry.minute+':'+entry.repeat,rows.length);if(!entry.repeat)normalRows.set(entry.minute,rows.length);rows.push(entry);}}
    else{
      for(let minute=0;minute<1440;minute++){
        normalRows.set(minute,rows.length);lookup.set(minute+':0',rows.length);rows.push({minute,repeat:0});
        if(repeated.has(minute)&&!repeated.has(minute+1)){let start=minute;while(repeated.has(start-1))start--;for(let extra=start;extra<=minute;extra++){lookup.set(extra+':1',rows.length);rows.push({minute:extra,repeat:1});}}
      }
    }
    const ticks=[];for(let row=0;row<rows.length;row++){const value=rows[row],previous=rows[row-1];if(value.minute%60===0||!row||value.repeat&&!previous.repeat)ticks.push({row,label:String(Math.floor(value.minute/60)).padStart(2,'0')+':'+String(value.minute%60).padStart(2,'0')+(value.repeat?' ↺':'')});}ticks.push({row:rows.length,label:'24:00'});
    for(const info of infos){
      const data=perDay[info.date];data.positions=data.entries.map(entry=>lookup.get(entry.minute+':'+entry.repeat));data.gaps=[];
      const occupied=new Set(data.positions);let start=null;
      for(let row=0;row<=rows.length;row++){if(row<rows.length&&!occupied.has(row)){if(start===null)start=row;}else if(start!==null){data.gaps.push({top:start,height:row-start});start=null;}}
    }
    return P.axisCache={key,rows,perDay,ticks,normalRows};
  };
  P.segments=(event,info,model)=>{
    const start=Math.max(event.start,info.start),end=Math.min(event.end,info.end),data=model.perDay[info.date],parts=[];
    for(let index=Math.max(0,Math.floor((start-info.start)/60));index<data.entries.length&&data.entries[index].stamp<end;index++){
      const stamp=data.entries[index].stamp,top=data.positions[index]+Math.max(0,(start-stamp)/60),bottom=data.positions[index]+Math.min(1,(end-stamp)/60),last=parts[parts.length-1];
      if(last&&Math.abs(last.top+last.height-top)<.00001)last.height=bottom-last.top;else if(bottom>top)parts.push({top,height:bottom-top});
    }return parts;
  };
  P.viewport=(prefs,available,model)=>{
    const minutes=value=>Number(value.slice(0,2))*60+Number(value.slice(3)),start=Math.max(0,minutes(prefs.work_start)-30),end=Math.min(1440,minutes(prefs.work_end)+30);
    const row=value=>{for(let minute=value;minute<1440;minute++)if(model.normalRows.has(minute))return model.normalRows.get(minute);return model.rows.length;};
    const first=row(start),last=row(end),scale=Math.max(.85,Math.min(1.1,available/Math.max(240,last-first)));
    return {scale,top:Math.max(0,first*scale-8)};
  };
  P.snapStamp=(info,model,row,step)=>{
    const snapped=Math.round(row/step)*step;
    if(snapped===model.rows.length)return info.end;
    const data=model.perDay[info.date],index=data.positions.indexOf(snapped);
    if(index<0)throw Error('Choose a real clock time inside this day. Clock-change gaps cannot be scheduled.');
    return data.entries[index].stamp;
  };
  P.proposeTime=(change,start,end)=>{
    const active=context();
    return P.act(async current=>{
      if(!Number.isFinite(start)||!Number.isFinite(end)||end-start<300||end-start>480*60)throw Error('Choose a duration between 5 minutes and 8 hours.');
      const tz=P.state.preferences.timezone;
      await P.edit({change_id:change.id,start:localValue(start,tz)+offsetValue(start,tz),end:localValue(end,tz)+offsetValue(end,tz)});
      if(current()){P.selected=change.event.id;P.message='Draft updated and rechecked. Approve the plan to save it.';}
    }).then(()=>{if(active())P.host.querySelector(P.error?'.gp-error':'.gp-event[data-event-id="'+change.event.id+'"]')?.focus();});
  };
  P.keyboardEdit=(event,change)=>{
    if(!event.altKey||!['ArrowUp','ArrowDown'].includes(event.key))return;
    event.preventDefault();const delta=(event.key==='ArrowUp'?-1:1)*(P.state.preferences.snap_minutes||15)*60;
    return P.proposeTime(change,change.event.start+(event.shiftKey?0:delta),change.event.end+delta);
  };
  P.interactive=(control,body,scroller,item,info,model,scale,part)=>{
    const change=item.change,step=P.state.preferences.snap_minutes||15;
    control.dataset.editable='true';control.setAttribute('aria-keyshortcuts','Alt+ArrowUp Alt+ArrowDown Alt+Shift+ArrowUp Alt+Shift+ArrowDown');control.onkeydown=event=>P.keyboardEdit(event,change);
    control.title+=' · Draft: drag to move. Alt+Up/Down moves; Alt+Shift+Up/Down resizes. Click for editing controls.';
    const handle=button('',()=>P.details(item),'gp-resize');handle.setAttribute('aria-label','Resize proposed task: '+item.event.title);handle.title='Drag to resize, or press Enter to edit duration';handle.onkeydown=event=>P.keyboardEdit(event,change);
    handle.style.top=(part.top+part.height)*scale-16+'px';handle.style.left=`calc(3px + (100% - 4px) * ${(item.lane+1)/item.lanes} - 32px)`;if(part.height*scale>=28)body.append(handle);
    let suppressClick=false;
    for(const target of [control,handle])target.addEventListener('click',event=>{if(suppressClick){event.preventDefault();event.stopImmediatePropagation();}},true);
    const begin=(down,resize)=>{
      if(down.button!==0||P.busy||!resize&&down.pointerType!=='mouse')return;
      const target=resize?handle:control,valid=context(),draftId=P.draft.id,revision=P.draft.revision;
      const offset=(down.clientY-body.getBoundingClientRect().top)/scale-(resize?part.top+part.height:part.top);
      let moved=false,hint=null,marker=null,candidate=null,failure='',dropBody=null;
      const cleanup=()=>{hint?.remove();marker?.remove();if(dropBody)delete dropBody.dataset.drop;delete control.dataset.dragging;target.style.pointerEvents='';target.onpointermove=null;target.onpointerup=null;target.onpointercancel=null;target.onlostpointercapture=null;document.removeEventListener('keydown',escape,true);if(target.hasPointerCapture(down.pointerId))target.releasePointerCapture(down.pointerId);setTimeout(()=>{suppressClick=false;},0);};
      const cancel=()=>{suppressClick=moved;cleanup();};
      const escape=event=>{if(event.key==='Escape'){event.preventDefault();cancel();}};
      target.setPointerCapture(down.pointerId);document.addEventListener('keydown',escape,true);
      target.onpointercancel=cancel;target.onlostpointercapture=cancel;
      target.onpointermove=event=>{
        if(Math.hypot(event.clientX-down.clientX,event.clientY-down.clientY)<5&&!moved)return;
        moved=true;suppressClick=true;event.preventDefault();control.dataset.dragging='true';target.style.pointerEvents='none';
        if(!hint){hint=el('div','gp-drag-hint');hint.setAttribute('role','status');P.host.append(hint);marker=el('span','gp-drop-marker');}
        const bounds=scroller.getBoundingClientRect();if(event.clientY>bounds.bottom-24)scroller.scrollTop+=12;else if(event.clientY<bounds.top+100)scroller.scrollTop-=12;
        if(!resize){if(event.clientX>bounds.right-24)scroller.scrollLeft+=12;else if(event.clientX<bounds.left+24)scroller.scrollLeft-=12;}
        if(dropBody)delete dropBody.dataset.drop;candidate=null;failure='';
        try{
          dropBody=resize?body:document.elementFromPoint(event.clientX,event.clientY)?.closest('.gp-day-body');
          if(!dropBody||dropBody.closest('.gp-calendar-scroll')!==scroller)throw Error('Drop inside the calendar day you want to use.');
          const day=P.state.days.find(day=>day.date===dropBody.dataset.date),row=(event.clientY-dropBody.getBoundingClientRect().top)/scale-offset;
          const stamp=P.snapStamp(day,model,row,step),start=resize?change.event.start:stamp,end=resize?stamp:stamp+(change.event.end-change.event.start);
          if(end-start<300||end-start>480*60)throw Error('Choose a duration between 5 minutes and 8 hours.');
          candidate={start,end};dropBody.dataset.drop='true';dropBody.append(marker);marker.style.top=Math.round(row/step)*step*scale+'px';
          hint.textContent=(resize?'Resize: ':'Move: ')+P.cardInterval(candidate,P.state.preferences.timezone)+' · '+Math.round((end-start)/60)+' min · release to validate';
        }catch(error){failure=error.message;hint.textContent=failure;marker.remove();}
        hint.style.left=Math.max(8,Math.min(event.clientX+14,window.innerWidth-270))+'px';hint.style.top=Math.max(8,Math.min(event.clientY+14,window.innerHeight-70))+'px';
      };
      target.onpointerup=()=>{
        const current=valid()&&P.draft?.id===draftId&&P.draft.revision===revision;cleanup();
        if(!moved||!current)return;
        if(!candidate){P.error=failure||'Choose a valid calendar time.';P.render();return;}
        if(candidate.start!==change.event.start||candidate.end!==change.event.end)P.proposeTime(change,candidate.start,candidate.end);
      };
    };
    control.onpointerdown=event=>begin(event,false);handle.onpointerdown=event=>begin(event,true);
  };
  P.calendar=host=>{
    const prefs=P.state.preferences,visible=P.state.days.filter(info=>P.view==='day'||prefs.visible_days.includes(info.weekday)),items=P.currentItems(),model=P.timeline(visible,prefs.timezone,P.view);
    const scroller=el('div','gp-calendar-scroll');scroller.setAttribute('role','region');scroller.setAttribute('aria-label',(P.view==='day'?'Daily':'Weekly')+' calendar in '+prefs.timezone);scroller.tabIndex=0;
    const key=[P.date,P.view,prefs.timezone,prefs.work_start,prefs.work_end].join('|');scroller.dataset.key=key;
    const grid=el('div','gp-calendar');grid.style.gridTemplateColumns=`56px repeat(${visible.length},minmax(${P.view==='day'?'230':'108'}px,1fr))`;scroller.append(grid);host.append(scroller);
    const top=scroller.getBoundingClientRect().top-P.host.getBoundingClientRect().top+P.host.scrollTop;
    const available=Math.max(S.isPhone()?420:460,Math.min(820,P.host.clientHeight-top-(P.draft?100:40)));
    scroller.style.height=available+'px';host.parentElement.style.setProperty('--gp-calendar-height',available+'px');
    const allDayHeight=Math.max(0,...visible.map(info=>Math.min(3,items.filter(item=>item.event.all_day&&item.event.start<info.end&&item.event.end>info.start).length)*30));
    const viewport=P.viewport(prefs,Math.max(240,(scroller.clientHeight||600)-64-allDayHeight),model),scale=viewport.scale,height=model.rows.length*scale;scroller.dataset.scale=String(scale);
    const axis=el('div','gp-axis'),corner=el('header','gp-day-heading gp-axis-heading','Time'),allDayLabel=el('div','gp-all-day','All day'),axisBody=el('div','gp-axis-body');allDayLabel.style.height=allDayHeight+'px';axisBody.style.height=height+'px';axis.append(corner,allDayLabel,axisBody);grid.append(axis);
    for(const tick of model.ticks){const label=el('span','gp-time-tick',tick.label);label.style.top=tick.row*scale+'px';axisBody.append(label);}
    const today=P.today(),dayLabel=new Intl.DateTimeFormat(undefined,{timeZone:'UTC',month:'short',day:'numeric'});
    for(const info of visible){
      const column=el('section','gp-column');column.dataset.today=String(info.date===today);const heading=el('header','gp-day-heading');heading.append(el('strong','',days[info.weekday].slice(0,3)),el('span','',dayLabel.format(new Date(info.date+'T12:00:00Z'))));
      const notes=[];if(info.date===today)notes.push('Today');if(info.end-info.start!==86400)notes.push(((info.end-info.start)/3600)+'h · DST');if(notes.length)heading.append(el('small','',notes.join(' · ')));column.append(heading);
      const allDay=el('div','gp-all-day');allDay.style.height=allDayHeight+'px';allDay.setAttribute('aria-label','All-day commitments for '+info.date);for(const item of items.filter(item=>item.event.all_day&&item.event.start<info.end&&item.event.end>info.start))allDay.append(button(item.event.title,()=>P.details(item)));column.append(allDay);
      const body=el('div','gp-day-body');body.dataset.date=info.date;body.style.height=height+'px';
      for(const tick of model.ticks){const line=el('span','gp-gridline');line.style.top=tick.row*scale+'px';body.append(line);}
      for(const gap of model.perDay[info.date].gaps){const band=el('div','gp-clock-gap','Clock change');band.style.top=gap.top*scale+'px';band.style.height=gap.height*scale+'px';band.title='These clock minutes do not occur on this date.';body.append(band);}
      for(const item of P.layout(items.filter(item=>!item.event.all_day),info))for(const part of P.segments(item.event,info,model)){
        const control=button('',()=>P.details(item),'gp-event');control.dataset.status=item.status;const task=P.state.tasks.find(task=>task.id===item.event.task_id);control.dataset.priority=P.priority(task);control.dataset.tone=item.event.kind==='fixed'?'neutral':P.tone(task?.goal_id||item.event.task_id);control.dataset.eventId=item.event.id;control.dataset.selected=String(P.selected===item.event.id);control.dataset.compact=String(part.height*scale<64);control.dataset.tiny=String(part.height*scale<27);control.style.top=part.top*scale+'px';control.style.height=part.height*scale+'px';control.style.left=`calc(3px + (100% - 4px) * ${item.lane/item.lanes})`;control.style.width=`calc((100% - 4px) / ${item.lanes} - 4px)`;
        control.append(el('span','gp-event-status',labels[item.status]),el('strong','',item.event.title),el('small','',P.cardInterval(item.event,prefs.timezone)+' · '+Math.round((item.event.end-item.event.start)/60)+'m'));control.setAttribute('aria-label',labels[item.status]+': '+item.event.title+', '+(task?P.priority(task)+' priority, ':'')+info.date+', '+interval(item.event,prefs.timezone));control.title=control.getAttribute('aria-label');body.append(control);
        if(item.change&&['add','move'].includes(item.status)&&part.height===(item.event.end-item.event.start)/60&&!P.busy&&P.draft.base_revision===P.state.revision)P.interactive(control,body,scroller,item,info,model,scale,part);
      }column.append(body);grid.append(column);
    }
    if(visible.some(info=>info.end-info.start!==86400))host.append(el('p','gp-dst-note','Clock-change days keep their real times. ↺ marks a repeated hour; shaded bands are clock minutes that do not occur on that date.'));
    const agendaItems=items.filter(item=>item.status!=='previous').sort((a,b)=>a.event.start-b.event.start);
    if(agendaItems.length){const agenda=el('details','gp-agenda');agenda.open=S.isPhone()&&P.view==='day';agenda.append(el('summary','','Schedule details · '+agendaItems.length+' events'));for(const item of agendaItems)agenda.append(button(labels[item.status]+' · '+item.event.title+' · '+(item.event.all_day?'All day · '+localValue(item.event.start,prefs.timezone).slice(0,10):datedInterval(item.event,prefs.timezone)),()=>P.details(item)));host.parentElement.after(agenda);}
    requestAnimationFrame(()=>{if(scroller.isConnected){const saved=P.scroll?.key===key?P.scroll:null;scroller.scrollTop=saved?saved.row*scale:viewport.top;scroller.scrollLeft=saved?saved.left:0;scroller.dataset.positioned='true';}});
  };
  P.goalForm=item=>W.modal(item?'Edit personal goal':'Add a personal goal',host=>{
    const title=W.field(host,'Goal title',item?.title),priority=W.field(host,'Goal priority',item?.priority||'normal','text',['low','normal','high','urgent']),due=W.field(host,'Goal deadline (optional)',item?.due_date,'date'),active=W.field(host,'Active goal',item?.active??true,'checkbox');
    host.append(el('p','g-muted','Linked tasks inherit this goal’s importance and earlier deadline. Existing approved blocks stay saved; generate a new plan to review changes.'));return {title,priority,due,active};
  },async fields=>{
    const goal={id:item?.id||crypto.randomUUID(),title:fields.title.value,priority:fields.priority.value,due_date:fields.due.value||null,active:fields.active.checked},prefs={...P.state.preferences,goal_priorities:[...(P.state.preferences.goal_priorities||[]).filter(value=>value.id!==goal.id),goal]};
    await P.saveInputs('/preferences',{preferences:prefs,base_version:P.state.calendar_version});
  },'Save goal');
  P.goals=()=>W.modal('Personal goals',host=>{
    host.append(el('p','g-muted','Only goals you create and explicitly associate with a task influence planning. Notes are not imported.'));
    const goals=P.state.preferences.goal_priorities||[];for(const goal of goals)host.append(button(goal.title+' · '+goal.priority+(goal.active?'':' · Archived')+(goal.due_date?' · Due '+goal.due_date:''),()=>{W.modalClose();P.goalForm(goal);}));
    if(!goals.length)host.append(el('p','','Add a goal, then choose it when adding or editing a personal task.'));
    host.append(button('Add goal',()=>{W.modalClose();P.goalForm();},'g-button g-primary'));return {};
  });
  P.task=item=>{
    const id=item?.id||crypto.randomUUID(),revision=item?.revision||0;
    W.modal(item?'Edit personal task':'Add a personal task',host=>{
      if(P.draft)host.append(el('p','g-muted','Saving task details discards this unapproved plan so it can be regenerated. Saved events stay unchanged.'));
      const title=W.field(host,'Task title',item?.title),description=W.field(host,'Task details (optional)',item?.description||'','textarea'),priority=W.field(host,'Task priority',item?.priority||'normal','text',['low','normal','high','urgent']);
      const goals=(P.state.preferences.goal_priorities||[]).filter(goal=>goal.active||goal.id===item?.goal_id),goal=W.field(host,'Related goal',item?.goal_id||'','text',[{value:'',label:'No goal'},...goals.map(goal=>({value:goal.id,label:goal.title+(goal.active?'':' (archived)')}))]);
      const duration=W.field(host,'Estimated duration in minutes (optional)',item?.duration_minutes||'','number');duration.min='5';duration.max='480';duration.step='5';
      host.append(el('p','g-muted','Leave duration blank to use an AI estimate when connected, or your default duration. Entered estimates take precedence; approved block durations are preserved when rescheduling.'));
      const row=el('div','ws-two');host.append(row);
      const start=W.field(row,'Earliest start (optional)',item?.start_date,'date'),due=W.field(row,'Task deadline (optional)',item?.due_date,'date'),completed=W.field(host,'Completed',item?.completed||false,'checkbox');
      return {title,description,priority,goal,duration,start,due,completed};
    },async fields=>{
      await P.saveInputs('/tasks',{id,base_revision:revision,title:fields.title.value,description:fields.description.value,priority:fields.priority.value,goal_id:fields.goal.value||null,duration_minutes:fields.duration.value?Number(fields.duration.value):null,start_date:fields.start.value||null,due_date:fields.due.value||null,completed:fields.completed.checked});
    },'Save task');
  };
  P.move=event=>{
    const open=()=>W.modal('Move '+event.title,host=>{
      const tz=P.state.preferences.timezone,start=W.field(host,'New start',localValue(event.start,tz),'datetime-local'),end=W.field(host,'New end',localValue(event.end,tz),'datetime-local'),offsets=el('details');offsets.append(el('summary','','UTC offsets for repeated daylight-saving hours'));host.append(offsets);
      const startOffset=W.field(offsets,'Start UTC offset',offsetValue(event.start,tz)),endOffset=W.field(offsets,'End UTC offset',offsetValue(event.end,tz));start.oninput=()=>startOffset.value='';end.oninput=()=>endOffset.value='';
      host.append(el('p','g-muted','This creates a proposal. Conflicts and permissions are checked again before approval.'));return {start,end,startOffset,endOffset};
    },async fields=>{
      await abandon();const current=context();const draft=await request('/move','POST',{event_id:event.id,date:P.date,view:P.view,base_revision:P.state.revision,start:withOffset(fields.start.value,fields.startOffset.value),end:withOffset(fields.end.value,fields.endOffset.value)});
      if(current()){P.draft=draft;P.render();}
    },'Propose move');
    if(P.draft)W.confirm('Replace this draft?','Prepare a move proposal instead of the current draft?',open);else open();
  };
  P.connection=()=>W.modal('Planner AI connection',host=>{
    const explanation=el('p','g-muted','AI interprets eligible task titles, descriptions, durations and linked goals. Calendar conflict checks stay deterministic; no calendar changes are saved before approval. Your key stays in the existing server-side signed-in session.'),provider=W.field(host,'AI connection type',P.state.ai.provider||'chatgpt','text',[{value:'chatgpt',label:'ChatGPT subscription'},{value:'api',label:'OpenAI API key'}]),panel=el('section');host.prepend(explanation);host.append(panel);
    const current=context();let paintVersion=0;
    async function use(config,valid){const status=await W.request('/api/workspaces/assistant/config','POST',config);if(!valid())return;P.state.ai=status;P.useAI=true;W.modalClose();await P.load();}
    async function paint(){
      const version=++paintVersion;const surface=el('div');panel.replaceChildren(surface);const valid=()=>version===paintVersion&&surface.isConnected&&current();
      if(provider.value==='api'){
        const key=W.field(surface,'OpenAI API key (optional when already connected)','','password');key.autocomplete='off';
        const selection=el('div');surface.append(selection);
        const models=status=>{selection.replaceChildren();const model=W.field(selection,'Planning model',status.model||'','text',[{value:'',label:'Choose a Responses-compatible model'},...(status.models||[]).map(value=>({value,label:value}))]);const save=button('Use this model',()=>use({model:model.value},valid),'g-button g-primary');save.disabled=!model.value;model.onchange=()=>save.disabled=!model.value;selection.append(save);};
        if(P.state.ai.provider==='api')models(P.state.ai);
        const load=button('Load available models',async()=>{if(!key.value)throw Error('Enter your API key to load its models.');load.disabled=true;try{const status=await W.request('/api/workspaces/assistant/config','POST',{api_key:key.value});if(valid()){P.state.ai=status;P.useAI=false;models(status);}}finally{key.value='';load.disabled=false;}});surface.append(load);return;
      }
      try{const status=await window.GlyphChatGPT.accounts(surface,paint);if(!valid()||!status.connected||!status.plan_enabled)return;
        const model=W.field(surface,'Planning model',P.state.ai.provider==='chatgpt'?P.state.ai.model||'':status.models[0]?.slug||'','text',status.models.map(item=>({value:item.slug,label:item.display_name})));
        surface.append(button('Use this model',()=>use({provider:'chatgpt',model:model.value,profile_id:status.active,generation:status.generation},valid),'g-button g-primary'));
      }catch(error){if(valid())surface.append(el('p','gp-error',error.message));}
    }
    provider.onchange=paint;paint();return {};
  });
  P.focusHours=()=>{if(!P.host)return;const previous=P.host.querySelector('.gp-calendar-scroll');if(previous)delete previous.dataset.positioned;P.scroll=null;P.host.scrollTop=0;P.render();};
  P.open=async()=>{
    if(S.area==='personal'&&S.screen==='planner'&&P.user===A.user&&P.host?.isConnected){if(!P.busy)P.focusHours();return;}
    if(A.localFile)throw Error('Save and close the local file before opening Smart Planner.');
    if(!await A.flush())throw Error('Save or resolve your page before opening the planner.');
    window.GlyphDiary?.detach();await window.GlyphWorkspaceEditor.personal();
    if(P.user!==A.user){P.user=A.user;P.state=null;P.draft=null;P.error='';P.message='';P.useAI=false;P.scroll=null;P.coachOpen=true;}
    if(!P.panel){P.panel=el('section','ws-main gp-root gp-personal');P.panel.setAttribute('aria-label','Personal Smart Planner');document.querySelector('.body').append(P.panel);}
    P.host=P.panel;P.scroll=null;P.host.scrollTop=0;const previous=P.host.querySelector('.gp-calendar-scroll');if(previous)delete previous.dataset.positioned;P.version++;P.busy=true;
    W.root.hidden=true;S.area='personal';S.screen='planner';S.focus=false;S.panel=null;S.closeMobileNav();S.render();P.render();
    history.replaceState(null,'','#/planner');const current=context();
    try{const session=await W.request('/api/workspaces');if(!current())return;W.csrf=session.csrf;W.user=session.username;await P.load();}
    catch(error){if(current()){P.error=error.message;P.busy=false;P.render();}}
  };
  W.views.planner=()=>P.open().catch(W.error);
  const refresh=W.refresh;
  W.refresh=(...args)=>S.screen==='planner'?Promise.resolve():refresh(...args);
  let resizePending=false;window.addEventListener('resize',()=>{if(resizePending||S.screen!=='planner'||!P.state)return;resizePending=true;requestAnimationFrame(()=>{resizePending=false;if(S.screen==='planner')P.render();});});
  const restore=()=>{if(location.hash==='#/planner')P.open().catch(W.error);};
  window.addEventListener('glyph:planner-ready',restore);
  if(window.glyphPlannerReady)restore();
})();
