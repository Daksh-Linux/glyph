/* Self-hosted ChatGPT account management and chat. Credentials never enter this UI. */
(() => {
  'use strict';
  const W=window.GlyphWorkspaces,C=window.GlyphChatGPT={};
  const request=(tail,data)=>W.request('/api/chatgpt/'+tail,data===undefined?'GET':'POST',data);
  const output=response=>W.el('p','ws-assistant-answer',response);
  C.accounts=async(host,repaint)=>{
    const status=await request('status');if(!host.isConnected)return status;
    W.add(host,W.el('h3','','Your ChatGPT account'),W.el('p','ws-muted','Use your eligible ChatGPT plan. No OpenAI API key is required. Your account’s plan limits and app permissions apply.'));
    if(!status.enabled){host.append(W.el('p','ws-muted','This self-hosted installation has not enabled ChatGPT sign-in. See the open-source setup guide.'));return status;}
    if(status.profiles.length){
      const picker=W.field(host,'ChatGPT account',status.active,'text',status.profiles.map(p=>({value:p.id,label:p.label})));
      picker.onchange=async()=>{try{await request('select',{profile_id:picker.value});repaint();}catch(e){W.error(e);}};
      const active=status.profiles.find(p=>p.id===status.active);
      W.add(host,W.el('p','ws-muted',!active?.connected?'This registration is disconnected. Reconnect to use it.':active?.plan_enabled?'ChatGPT plan permission is enabled. A completed response verifies the selected model.':'Identity is connected; ChatGPT plan permission is not enabled.'),
        W.button('Reconnect selected account',()=>pair(active.id)),W.button('Disconnect selected account',async()=>{
          const result=await request('disconnect',{profile_id:active.id});
          if(!result.remote_revocation_confirmed)W.error(new Error('Disconnected in Glyph. Remote revocation was not confirmed; disconnect Glyph in ChatGPT Settings too.'));
          repaint();
        }));
    }
    const pairArea=W.el('div');host.append(W.button(status.profiles.length?'Add another ChatGPT account':'Continue with ChatGPT',()=>pair()),pairArea);
    const usage=W.el('a','ws-link','Manage ChatGPT usage and access');usage.href=status.usage_url;usage.target='_blank';usage.rel='noopener noreferrer';host.append(usage);
    async function pair(profile){
      const value=await request('link',profile?{profile_id:profile}:{});pairArea.replaceChildren();
      W.add(pairArea,W.el('p','ws-muted','Connect once from your computer using the Glyph sign-in helper. It opens OpenAI in your browser and securely connects this Glyph account. This code expires in ten minutes.'),W.link('Download open-source Glyph and sign-in helper','/glyph-source.zip'));
      const code=W.field(pairArea,'Connection code',value.code);code.readOnly=true;
      const command='python glyph_chatgpt_link.py --server '+location.origin+' --code '+value.code;
      pairArea.append(W.el('pre','ws-code',command));
      W.add(pairArea,W.button('Copy setup command',()=>navigator.clipboard.writeText(command)),W.button('I finished connecting',repaint));
      let count=0;const timer=setInterval(async()=>{
        if(!pairArea.isConnected||++count>300){clearInterval(timer);return;}if(document.hidden)return;
        try{const next=await request('status');if(next.active!==status.active||next.generation!==status.generation){clearInterval(timer);repaint();}}catch(e){clearInterval(timer);W.error(e);}
      },2000);
    }
    return status;
  };
  C.open=async()=>{
    const session=await W.request('/api/workspaces');W.csrf=session.csrf;W.user=session.username;
    let history=[];
    W.modal('ChatGPT in Glyph',body=>{
      const accounts=W.el('section','ws-card'),conversation=W.el('section');W.add(body,accounts,conversation);
      async function paint(){
        history=[];accounts.replaceChildren();conversation.replaceChildren();
        const status=await C.accounts(accounts,paint);if(!body.isConnected||!status.connected||!status.plan_enabled)return;
        const model=W.field(conversation,'ChatGPT model',status.models[0]?.slug||'','text',status.models.map(m=>({value:m.slug,label:m.display_name})));
        const transcript=W.el('div');transcript.setAttribute('aria-live','polite');conversation.append(transcript);
        conversation.append(W.el('p','ws-muted','This conversation stays in this tab. Responses are drafts; this chat cannot change your notes or send messages.'));
        const note=window.glyphCodexContext?.();
        const include=W.field(conversation,'Include the current personal note',false,'checkbox');include.disabled=!note;
        const prompt=W.field(conversation,'Message to ChatGPT','','textarea');
        const send=W.button('Send to ChatGPT',async()=>{
          if(!prompt.value.trim())return;send.disabled=true;const message=prompt.value;
          try{
            const result=await request('answer',{message,history,model:model.value,profile_id:status.active,generation:status.generation,include_current_note:include.checked,note_id:note?.id});
            W.add(transcript,W.el('strong','','You'),output(message),W.el('strong','','ChatGPT'),output(result.answer),W.button('Copy response',()=>navigator.clipboard.writeText(result.answer)));
            history.push({role:'user',content:message},{role:'assistant',content:result.answer});prompt.value='';
          }finally{send.disabled=false;}
        },'ws-button ws-primary');conversation.append(send);
      }
      setTimeout(()=>paint().catch(W.error),0);
    });
  };
  const apiAssistant=W.views.assistant;
  W.views.assistant=host=>{
    const choice=W.field(host,'Assistant connection',C.source||'chatgpt','text',[{value:'chatgpt',label:'ChatGPT subscription'},{value:'api',label:'OpenAI API key'}]);
    choice.onchange=()=>{C.source=choice.value;W.render();};
    if(choice.value==='api'){apiAssistant(host);return;}
    W.add(host,W.el('div','ws-eyebrow','YOUR CHATGPT PLAN, WITH YOUR WORK'),W.el('h1','','Workspace assistant'));
    const accounts=W.el('section','ws-card'),work=W.el('section');W.add(host,accounts,work);
    C.accounts(accounts,()=>W.render()).then(async status=>{
      if(!host.isConnected||!status.connected||!status.plan_enabled)return;
      const config=await W.request('/api/workspaces/assistant/config');if(!host.isConnected)return;
      const model=W.field(work,'ChatGPT model',config.provider==='chatgpt'?config.model:status.models[0]?.slug||'','text',status.models.map(m=>({value:m.slug,label:m.display_name})));
      W.add(work,W.el('p','ws-muted','Uses recent records and document excerpts from this workspace. Personal notes and private DMs are excluded. Proposed changes wait for Apply.'));
      const prompt=W.field(work,'What would you like to work on?','','textarea'),answer=W.el('div');
      const send=W.button('Ask ChatGPT',async()=>{
        send.disabled=true;
        try{
          await W.request('/api/workspaces/assistant/config','POST',{provider:'chatgpt',model:model.value,profile_id:status.active,generation:status.generation});
          const result=await W.request(W.path('assistant'),'POST',{message:prompt.value});answer.replaceChildren(output(result.answer));
          answer.append(W.el('p','ws-muted','Context: '+result.context.included+' of '+result.context.total+' work records.'));
          result.proposals.forEach(proposal=>{const card=W.el('section','ws-card');W.add(card,W.el('h3','',(proposal.entity_id?'Update ':'Create ')+proposal.kind),W.el('pre','ws-code',JSON.stringify(proposal.data,null,2)));
            if(W.editable()){const apply=W.button('Apply this change',async()=>{apply.disabled=true;try{await W.request(W.path('assistant/apply'),'POST',{token:proposal.token});apply.textContent='Applied';await W.refresh(false);}catch(e){apply.disabled=false;throw e;}});card.append(apply);}answer.append(card);});
        }finally{send.disabled=false;}
      },'ws-button ws-primary');W.add(work,send,answer);
    }).catch(W.error);
  };
  function launcher(){const anchor=document.getElementById('codexQuick');if(anchor&&!document.getElementById('glyphChatGPTLauncher')){const button=W.button('ChatGPT · chat in Glyph',C.open,'side-search');button.id='glyphChatGPTLauncher';anchor.before(button);}}
  new MutationObserver(launcher).observe(document.body,{childList:true,subtree:true});launcher();
})();
