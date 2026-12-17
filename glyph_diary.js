/* Direct-on-page AI. Animation never becomes the saved source; failed or
   interrupted requests leave the original Markdown question recoverable. */
(() => {
  'use strict';
  const A=window.GlyphApp,W=window.GlyphWorkspaces,S=window.GlyphShell;
  const D=window.GlyphDiary={cache:new Map(),job:null,model:'',account:null};
  const b=S.button,el=W.el;
  const identity=()=>{const note=A.note;if(!note||A.localFile)return null;if(note.owner&&!note.owner.startsWith('workspace_'))return null;const scope=note.owner?note.owner.slice(10):'personal';return {scope,note_id:note.id,ref:A.ref,key:A.user+'\0'+scope+'\0'+note.id};};
  const current=()=>{const id=identity();if(!id)return null;if(!D.cache.has(id.key))D.cache.set(id.key,{enabled:false,entries:[],checks:[],loaded:false});return D.cache.get(id.key);};
  const matches=id=>identity()?.key===id.key;
  const reduced=()=>matchMedia('(prefers-reduced-motion:reduce)').matches;
  async function session(){if(!W.csrf){const result=await W.request('/api/workspaces');W.csrf=result.csrf;W.user=result.username;}}
  const request=async(path,method='GET',data)=>{await session();return W.request('/api/diary'+path,method,data);};
  D.load=async()=>{const id=identity(),state=current();if(!id||state.loading)return;state.loading=true;const before=JSON.stringify([state.enabled,state.entries,state.checks]);try{const value=await request('?scope='+encodeURIComponent(id.scope)+'&note_id='+encodeURIComponent(id.note_id));Object.assign(state,value,{loaded:true});if(matches(id)){D.paintMeta();const changed=before!==JSON.stringify([state.enabled,state.entries,state.checks]),panel=document.getElementById('glyphContext');if(S.panel==='ai'&&changed&&!panel.contains(document.activeElement)&&!panel.querySelector('details[open]'))S.renderContext();}}catch(error){state.error=error.message;if(matches(id))D.paintMeta();}finally{state.loading=false;}};
  D.mount=()=>{
    const surface=document.getElementById('noteSurface');if(!surface)return;
    if(!surface.querySelector('.g-note-meta')){const meta=el('div','g-note-meta'),hint=el('div','g-ink-hint');meta.id='glyphNoteMeta';hint.id='glyphInkHint';surface.prepend(meta,hint);}
    D.paintMeta();D.load();S.formatVisibility();
  };
  D.paintToggle=()=>{const toggle=document.getElementById('glyphHeaderAI'),state=current();if(!toggle)return;toggle.setAttribute('aria-pressed',String(!!state?.enabled));toggle.title=state?.enabled?'ChatGPT on · Click to turn off':'ChatGPT off · Click to turn on';toggle.disabled=!identity()||!A.editable||!state?.loaded||!!state?.saving;};
  D.toggle=async()=>{const id=identity(),state=current();if(!id||!state.loaded||state.saving||!A.editable)return;state.saving=true;D.paintToggle();try{const enabled=!state.enabled;await request('','POST',{scope:id.scope,note_id:id.note_id,enabled});state.enabled=enabled;if(matches(id)){D.paintMeta();if(S.panel==='ai')S.renderContext();}}finally{state.saving=false;D.paintToggle();}};
  D.paintMeta=()=>{
    D.paintToggle();
    const meta=document.getElementById('glyphNoteMeta'),hint=document.getElementById('glyphInkHint');if(!meta||!hint)return;
    const id=identity(),state=current();meta.replaceChildren();hint.replaceChildren();
    meta.append(el('span','',id?.scope==='personal'?'Personal page · Only you':A.editable?'Shared document':'Shared document · Read only'));
    if(!id){hint.append(el('span','','ChatGPT is available in personal notes and workspace documents.'));return;}
    const pending=D.job?.id.key===id.key;
    const label=pending?'The ink is answering…':state.error?state.error:'';
    hint.hidden=!label;
    hint.append(el('span',state.error?'g-status-error':'',label));const tools=el('span');
    if(pending)tools.append(b('Keep question','x',D.detach));
    if(pending)hint.append(tools);
  };
  D.connection=async()=>{await session();const status=await W.request('/api/chatgpt/status');if(!status.connected||!status.plan_enabled){S.panel='ai';S.sync();S.renderContext();throw Error('Connect your ChatGPT account in the sidebar, then ask again. Your question is preserved.');}D.account=status;if(!status.models.some(m=>m.slug===D.model))D.model=status.models[0]?.slug||'';return {profile_id:status.active,generation:status.generation,model:D.model};};
  function restore(job){clearTimeout(job.timer);cancelAnimationFrame(job.frame);job.animations.forEach(animation=>animation.cancel());if(job.node.isConnected){job.node.classList.remove('g-ink-pending');job.node.removeAttribute('contenteditable');A.renderBlocks();}}
  D.detach=()=>{const job=D.job;if(!job)return;D.job=null;job.detached=true;restore(job);D.paintMeta();};
  function dissolve(job){if(reduced())return;job.node.replaceChildren();job.node.classList.add('g-ink-pending');job.node.contentEditable='false';const letters=[];for(const char of job.prompt.slice(0,240)){if(/\s/.test(char)){job.node.append(document.createTextNode(char));continue;}const span=el('span','g-ink-letter',char);job.node.append(span);letters.push(span);}if(job.prompt.length>240){const rest=el('span','',job.prompt.slice(240));job.node.append(rest);letters.push(rest);}job.animations=letters.map((span,i)=>span.animate([{opacity:1,filter:'blur(0)'},{opacity:.2,filter:'blur(1px)',offset:.5},{opacity:0,filter:'blur(3px)',transform:'translateY(3px) scale(.9)'}],{duration:600,delay:Math.min(i,120)*3,easing:'ease-in',fill:'forwards'}));}
  function reveal(ids){if(reduced())return;let delay=0,count=0;for(const id of ids){const host=document.querySelector('#blockEditor [data-id="'+id+'"]');if(!host)continue;const walker=document.createTreeWalker(host,NodeFilter.SHOW_TEXT),textNodes=[];while(walker.nextNode())textNodes.push(walker.currentNode);for(const node of textNodes){if(!node.textContent.trim())continue;const fragment=document.createDocumentFragment();for(const word of node.textContent.match(/\S+\s*|\s+/g)||[]){if(++count>700){fragment.append(document.createTextNode(word));continue;}const span=el('span','g-ink-word',word);span.style.animationDelay=Math.min(delay,3500)+'ms';fragment.append(span);delay+=45;}node.replaceWith(fragment);}}}
  D.preview=()=>W.modal('The ink effect',host=>{
    host.closest('form').classList.add('g-ink-preview-modal');host.append(el('p','g-muted','An example of a question fading away and an answer writing itself.'));
    const sample=el('div','g-ink-preview-surface'),caption=el('small','g-muted','Animation sample'),question='What should I focus on next?',answer='Start with a clear goal, then choose the next small step.';host.append(sample,caption);
    const replay=b('Replay','sparkles',play,'g-button g-outline');host.append(replay);
    async function play(){replay.disabled=true;sample.classList.remove('g-ink-pending');sample.textContent=question;if(!reduced()){await new Promise(resolve=>setTimeout(resolve,600));if(!sample.isConnected)return;const job={node:sample,prompt:question,animations:[]};dissolve(job);await Promise.all(job.animations.map(animation=>animation.finished.catch(()=>{})));if(!sample.isConnected)return;}sample.classList.remove('g-ink-pending');sample.replaceChildren();answer.split(/(?<=\s)/).forEach((word,index)=>{const span=el('span','g-ink-word',word);span.style.animationDelay=index*50+'ms';sample.append(span);});replay.disabled=false;}
    requestAnimationFrame(()=>{if(!sample.isConnected)return;host.closest('form').querySelector('.ws-modal-head button').focus();play();});
  });
  D.ask=async(block,node)=>{
    const id=identity(),state=current();if(!id||!A.editable||D.job)return;
    const original=block.text,prompt=original.replace(/^\s*(?:@chatgpt|\/ai)\s*/i,'').trim();if(!prompt)return;
    state.error='';const job={id,blockId:block.id,prompt,original,node,animations:[],detached:false,timer:null,frame:null};D.job=job;A.closePopups();D.paintMeta();
    try{
      // Save the question through the normal revision guard before any ink disappears.
      if(!await A.flush())throw Error('Save or resolve this page before asking ChatGPT.');
      const connection=await D.connection();if(job.detached)return;if(!matches(id)||A.block(block.id)?.text!==original){restore(job);throw Error('Your question changed. Press Enter again when it is ready.');}dissolve(job);
      const result=await request('/ask','POST',{scope:id.scope,note_id:id.note_id,message:prompt,...connection});
      state.entries.unshift(result);
      if(!job.detached&&matches(id)){
        let answer=result.answer;
        if(result.sources.length)answer+='\n\nSources:\n'+result.sources.map(source=>'- ['+source.title.replace(/[\[\]\\]/g,'')+']('+source.url.replace(/[()\s]/g,c=>encodeURIComponent(c))+')').join('\n');
        const ids=A.replacePrompt(id.ref,block.id,original,answer);
        if(ids.length){reveal(ids);const live=document.getElementById('glyphDiaryLive');if(live)live.textContent='ChatGPT has written its answer into the page.';}
        else {restore(job);W.error(Error('The page changed while ChatGPT was answering. The complete reply is saved in this note’s history.'));}
      }
    }catch(error){state.error=error.message;if(!job.detached&&matches(id))restore(job);}
    finally{if(D.job===job)D.job=null;if(matches(id)){D.paintMeta();if(S.panel==='ai')S.renderContext();}}
  };
  D.manageChecks=async()=>{const result=await request('/checks');W.modal('Your follow-up checks',host=>{if(!result.checks.length)host.append(el('p','g-muted','No active follow-ups.'));for(const job of result.checks){const row=el('div','g-job');row.append(el('strong','',job.title),el('p','g-muted',job.frequency+' at '+job.local_time+' · '+job.timezone+' · '+job.state));row.append(b('Cancel follow-up','x',async()=>{await request('/checks','DELETE',{scope:job.scope,note_id:job.note,id:job.id});row.remove();}));host.append(row);}});};
  D.sidebar=host=>{
    const state=current(),id=identity();if(!state||!id){host.append(el('p','','Open a personal note or workspace document.'));return;}
    host.append(el('p','',A.note.title),el('p','g-muted','Write a question directly on the page. Its ink fades, then ChatGPT writes its answer in the same place.'));
    host.append(b('Connect / manage ChatGPT','sparkles',()=>window.GlyphChatGPT.open()));
    const modelHost=el('div');host.append(modelHost);
    session().then(()=>W.request('/api/chatgpt/status')).then(status=>{if(!modelHost.isConnected||!matches(id))return;if(status.connected&&status.plan_enabled){D.account=status;const label=el('label','','ChatGPT model'),picker=el('select');picker.setAttribute('aria-label','ChatGPT model');for(const model of status.models){const option=el('option','',model.display_name);option.value=model.slug;picker.append(option);}if(status.models.some(m=>m.slug===D.model))picker.value=D.model;else D.model=picker.value;picker.onchange=()=>{D.model=picker.value;};label.append(picker);modelHost.append(label);}else modelHost.append(el('p','g-muted','Connect an eligible ChatGPT account to ask from this page.'));}).catch(error=>modelHost.append(el('p','g-status-error',error.message)));
    if(A.editable)host.append(b('Write on the page','write',async()=>{if(!state.enabled){await request('','POST',{scope:id.scope,note_id:id.note_id,enabled:true});state.enabled=true;}D.paintMeta();A.addPrompt();}));
    const shortcuts=el('div','g-actions');for(const [label,prompt] of [['Research','Research this topic: '],['Check status',id.scope==='personal'?'Check the status of this note.':'Check the status of the work in this workspace.']])shortcuts.append(b(label,label==='Research'?'search':'check',()=>A.addPrompt('@ChatGPT '+prompt)));host.append(shortcuts);
    const schedule=el('details');schedule.append(el('summary','','Optional follow-up'));const form=el('div');schedule.append(form);host.append(schedule);
    const requestLabel=el('label','','What to check'),input=el('input');input.setAttribute('aria-label','Follow-up request');input.value=state.entries[0]?.prompt||'';requestLabel.append(input);form.append(requestLabel);
    const frequencyLabel=el('label','','Repeat'),frequency=el('select');frequency.setAttribute('aria-label','Follow-up frequency');for(const value of ['daily','weekly']){const o=el('option','',value==='daily'?'Daily':'Weekly');o.value=value;frequency.append(o);}frequencyLabel.append(frequency);form.append(frequencyLabel);
    const timeLabel=el('label','','Local time'),time=el('input');time.type='time';time.value='09:00';time.setAttribute('aria-label','Follow-up time');timeLabel.append(time);form.append(timeLabel);
    const zone=Intl.DateTimeFormat().resolvedOptions().timeZone;form.append(el('p','g-muted',zone+' · Results appear in this note’s history. Runs continue when Glyph is closed.'));
    form.append(b('Schedule follow-up','activity',async()=>{const connection=await D.connection();await request('/checks','POST',{scope:id.scope,note_id:id.note_id,message:input.value,frequency:frequency.value,local_time:time.value,timezone:zone,...connection});await D.load();}));
    for(const job of state.checks.filter(c=>c.state!=='cancelled')){const row=el('div','g-job');row.append(el('strong','',job.prompt),el('p','g-muted',job.frequency+' at '+job.local_time+' · '+job.timezone),el('p',job.state==='needs_attention'?'g-status-error':'g-muted',job.state==='needs_attention'?job.error:'Next: '+new Date(job.next_run*1000).toLocaleString()));row.append(b('Cancel follow-up','x',async()=>{await request('/checks','DELETE',{scope:id.scope,note_id:id.note_id,id:job.id});await D.load();}));host.append(row);}
    host.append(el('h3','','This note’s ink history'));
    if(!state.entries.length)host.append(el('p','g-muted','Questions remain recoverable here after their ink disappears.'));
    for(const entry of state.entries){const detail=el('details');detail.append(el('summary','',entry.prompt),el('p','',entry.answer));if(entry.scheduled)detail.append(el('small','','Scheduled check · '+new Date(entry.created*1000).toLocaleString()));const sources=el('div','g-sources');for(const source of entry.sources){const link=el('a','',source.title);link.href=source.url;link.target='_blank';link.rel='noopener noreferrer';sources.append(link);}detail.append(sources);if(A.editable){detail.append(b('Restore question','page',()=>A.addPrompt(entry.prompt)),b('Insert saved answer','write',()=>{const block=A.addPrompt(entry.answer);if(block)A.replacePrompt(A.ref,block.id,entry.answer,entry.answer);}));}host.append(detail);}
  };
  // Capture before the editor's Enter splitting handler. Shift+Enter and ordinary
  // typing remain native unless AI was explicitly enabled or named on this line.
  document.getElementById('main').addEventListener('keydown',event=>{
    if(event.isComposing||event.shiftKey||!['Enter',' '].includes(event.key))return;
    const node=event.target.closest('#blockEditor [contenteditable="true"]');if(!node||!identity()||!A.editable)return;
    const container=node.closest('[data-id]'),block=A.block(container?.dataset.id),state=current();if(!block||block.type!=='p')return;
    const selection=getSelection();if(!selection?.isCollapsed)return;
    const command=/^\s*(?:\/ai|@chatgpt)(?:\s|$)/i.test(block.text),bare=/^\s*(?:\/ai|@chatgpt)\s*$/i.test(block.text);
    if(event.key===' '&&bare){event.preventDefault();event.stopImmediatePropagation();A.closePopups();request('','POST',{scope:identity().scope,note_id:identity().note_id,enabled:true}).then(()=>{state.enabled=true;D.paintMeta();}).catch(W.error);return;}
    if(event.key==='Enter'&&block.text.trim()&&(state.enabled||command)&&!bare){event.preventDefault();event.stopImmediatePropagation();D.ask(block,node);}
  },true);
  document.addEventListener('keydown',event=>{if((event.ctrlKey||event.metaKey)&&event.key.toLowerCase()==='j'&&identity()){event.preventDefault();S.panel='ai';S.sync();S.renderContext();}});
  const live=el('div','g-live');live.id='glyphDiaryLive';live.setAttribute('role','status');live.setAttribute('aria-live','polite');document.body.append(live);
  setInterval(()=>{if(!document.hidden&&identity()&&S.panel==='ai'&&!D.job)D.load();},15000);
  D.mount();
})();
