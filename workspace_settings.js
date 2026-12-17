/* Membership, workspace selection for connectors, and an optional personal AI key. */
(() => {
  'use strict';
  const W=window.GlyphWorkspaces;
  W.changeMemberRole=member=>{
    const workspace=W.workspace.id,owner=W.workspace.role==='owner';
    W.modal('Change role for '+member.username,host=>{
      const role=W.field(host,'Role',member.role,'text',(owner?['admin','member','viewer']:['member','viewer']).map(value=>({value,label:value[0].toUpperCase()+value.slice(1)})));
      const help=W.el('p','ws-muted');host.append(help);
      const explain=()=>{help.textContent={admin:'Admins can edit shared work and manage members and workspace settings.',member:'Members can edit shared pages, tasks and conversations.',viewer:'Viewers can read shared work without editing it.'}[role.value];};role.onchange=explain;explain();
      return {role};
    },async values=>{await W.request('/api/workspaces/'+workspace+'/members/'+encodeURIComponent(member.username),'PUT',{role:values.role.value});},'Save role');
  };
  W.views.settings=host=>{
    W.add(host,W.el('div','ws-eyebrow','YOUR WORKSPACE, YOUR TEAM'),W.el('h1','','Members & settings'));
    const info=W.el('section','ws-card');W.add(info,W.el('h3','',W.workspace.title),W.el('p','ws-muted','Owner: '+W.workspace.owner));
    if(W.manages())info.append(W.button('Rename workspace',()=>W.modal('Rename workspace',body=>({title:W.field(body,'Workspace name',W.workspace.title)}),async v=>{
      await W.request(W.path(''),'PUT',{title:v.title.value,base_revision:W.workspace.revision});const index=W.workspaces.findIndex(w=>w.id===W.workspace.id);if(index>=0)W.workspaces[index].title=v.title.value;
    })));
    info.append(W.link('Export workspace ZIP',W.path('export')));host.append(info);
    host.append(W.el('h2','','Members'));
    W.members.forEach(member=>{
      const row=W.el('div','ws-settings-row ws-member-row');W.add(row,W.el('strong','',member.username),W.el('span','ws-pill',member.role[0].toUpperCase()+member.role.slice(1)));
      if(W.manages()&&member.role!=='owner'&&(W.workspace.role==='owner'||member.role!=='admin')){
        const actions=W.el('div','ws-inline');
        W.add(actions,W.button('Change role',()=>W.changeMemberRole(member)),W.button('Remove',()=>W.confirm('Remove '+member.username,'This person will lose workspace access immediately.',async()=>{
          await W.request(W.path('members/'+encodeURIComponent(member.username)),'PUT',{role:null});
        }),'ws-button ws-danger'));
        if(W.workspace.role==='owner')actions.append(W.button('Make owner',()=>W.confirm('Transfer ownership','Transfer this workspace to '+member.username+'? You will become an admin.',async()=>{
          await W.request(W.path(''),'PUT',{owner:member.username,base_revision:W.workspace.revision});
        })));row.append(actions);
      }host.append(row);
    });
    if(W.manages()){
      host.append(W.button('Invite a teammate',W.invite));
      const invitationList=W.el('div');host.append(invitationList);
      W.request(W.path('invites')).then(response=>{
        response.invitations.forEach(invitation=>{const row=W.el('div','ws-settings-row');W.add(row,W.el('span','ws-muted',invitation.role+' invitation · expires '+W.date(invitation.expires*1000)),W.button('Revoke',async()=>{await W.request(W.path('invites/'+invitation.id),'DELETE',{});row.remove();}));invitationList.append(row);});
      }).catch(W.error);
    }
    host.append(W.el('h2','','ChatGPT connections'));
    W.add(host,W.el('p','ws-muted','Connect ChatGPT to your Glyph workspace using the existing Glyph connection. Select the workspaces each connection may access below. Existing note-only connections stay note-only.'),W.button('Connection setup',()=>{W.close();window.openCodexPanel?.();}),W.button('Create workspace access token',W.connectorToken));
    const connectionList=W.el('div');host.append(connectionList);
    W.request('/api/workspaces/connections').then(response=>{
      response.connections.forEach(connection=>{
        const card=W.el('section','ws-card');W.add(card,W.el('h3','',connection.name),W.el('p','ws-muted',connection.scopes.join(', ')));
        if(connection.scopes.some(scope=>scope.startsWith('workspaces:'))){
          const inputs=[];W.workspaces.filter(w=>!w.archived).forEach(workspace=>{const input=W.field(card,workspace.title,connection.workspaces.includes(workspace.id),'checkbox');inputs.push([workspace.id,input]);});
          card.append(W.button('Save workspace access',async()=>{await W.request('/api/workspaces/connections','POST',{connection:connection.id,workspaces:inputs.filter(([,input])=>input.checked).map(([id])=>id)});W.error(new Error('Workspace access saved.'));}));
        }else card.append(W.el('p','ws-muted','Reconnect with workspace permissions, or create a separate workspace token.'));
        connectionList.append(card);
      });if(!response.connections.length)connectionList.append(W.el('p','ws-muted','No external connections yet.'));
    }).catch(W.error);
    if(W.workspace.role==='owner'){
      host.append(W.el('h2','','Archive workspace'));
      W.add(host,W.el('p','ws-muted','Archiving removes the workspace from active use while keeping its data available for restoration.'),W.button('Archive workspace',()=>W.confirm('Archive workspace','Archive this workspace for all members? You can restore it from the workspace home.',async()=>{
        await W.request(W.path(''),'PUT',{archived:true,base_revision:W.workspace.revision});W.modalOpen=false;await W.open();
      }),'ws-button ws-danger'));
      host.append(W.button('Delete workspace permanently',()=>W.modal('Delete workspace permanently',body=>{
        body.append(W.el('p','ws-muted','This deletes the workspace and its attachments for every member. Export a copy first. Type the workspace name to confirm.'));
        return{title:W.field(body,'Workspace name to delete')};
      },async v=>{if(v.title.value!==W.workspace.title)throw new Error('Type the exact workspace name.');await W.request(W.path(''),'DELETE',{base_revision:W.workspace.revision});W.modalOpen=false;await W.open();},'Delete permanently'),'ws-button ws-danger'));
    }
    W.workspaces.filter(w=>w.archived===2&&w.role==='owner').forEach(w=>host.append(W.button('Finish deleting '+w.title,async()=>{await W.request('/api/workspaces/'+w.id,'DELETE',{base_revision:w.revision});await W.open();})));
    W.workspaces.filter(w=>w.archived===1&&w.role==='owner').forEach(workspace=>host.append(W.button('Restore '+workspace.title,async()=>{
      await W.request('/api/workspaces/'+workspace.id,'PUT',{archived:false,base_revision:workspace.revision});await W.open(workspace.id);
    })));
  };
  W.invite=()=>W.modal('Invite a teammate',body=>{
    body.append(W.el('p','ws-muted','Create a single-use invitation, valid for seven days. Share it with the person you want to join.'));
    const role=W.field(body,'Role','member','text',W.workspace.role==='owner'?['admin','member','viewer']:['member','viewer']);
    const output=W.el('div');W.add(body,W.button('Generate invitation',async()=>{
      const result=await W.request(W.path('invites'),'POST',{role:role.value});output.replaceChildren();
      const code=W.field(output,'Invitation code',result.code);code.readOnly=true;
      output.append(W.button('Copy code',()=>navigator.clipboard.writeText(result.code)));
    }),output);
  });
  W.connectorToken=()=>W.modal('Create a workspace connection',body=>{
    body.append(W.el('p','ws-muted','For clients that accept a bearer token. The token is shown once and can be revoked from Connection setup.'));
    const name=W.field(body,'Connection name','Workspace assistant'),write=W.field(body,'Allow changes to tasks, documents, and records',false,'checkbox'),inputs=[];
    W.workspaces.filter(w=>!w.archived).forEach(workspace=>inputs.push([workspace.id,W.field(body,workspace.title,workspace.id===W.workspace.id,'checkbox')]));
    const output=W.el('div');W.add(body,W.button('Create token',async()=>{
      const selected=inputs.filter(([,input])=>input.checked).map(([id])=>id);
      const result=await W.request('/api/workspaces/connections/token','POST',{name:name.value,write:write.checked,workspaces:selected});
      output.replaceChildren();const token=W.field(output,'Access token',result.token);token.readOnly=true;
      W.add(output,W.el('p','ws-muted','Server URL: '+location.origin+'/mcp'),W.button('Copy token',()=>navigator.clipboard.writeText(result.token)));
    }),output);
  });
  W.views.assistant=host=>{
    W.add(host,W.el('div','ws-eyebrow','TURN CONTEXT INTO A NEXT STEP'),W.el('h1','','Workspace assistant'));
    const settings=W.el('section','ws-card'),conversation=W.el('section');W.add(host,settings,conversation);
    W.request('/api/workspaces/assistant/config').then(status=>{
      if(W.section!=='assistant'||!host.isConnected)return;
      if(status.provider==='chatgpt')status={configured:false,model:null,models:[]};
      W.add(settings,W.el('h3','',status.configured?'Your API key is connected':'Connect your own API key'),W.el('p','ws-muted','Optional. OpenAI API usage is billed separately. Your key stays in server memory for this signed-in session and is cleared on logout or server restart.'));
      if(!status.configured){
        const key=W.field(settings,'OpenAI API key','','password');key.autocomplete='off';
        settings.append(W.button('Connect key',async()=>{
          const value=key.value;key.value='';await W.request('/api/workspaces/assistant/config','POST',{api_key:value});W.render();
        }));
      }else{
        const model=W.field(settings,'Model',status.model||'','text',[{value:'',label:'Choose a Responses-compatible model'},...status.models]);
        W.add(settings,W.button('Use model',async()=>{await W.request('/api/workspaces/assistant/config','POST',{model:model.value});W.render();}),W.button('Disconnect key',async()=>{await W.request('/api/workspaces/assistant/config','DELETE',{});W.render();}));
      }
      if(status.model){
        conversation.append(W.el('p','ws-muted','The assistant uses this workspace’s most recent work records and document excerpts. Private direct messages and personal notes are excluded. Suggested changes wait for your Apply action.'));
        const prompt=W.field(conversation,'What would you like to work on?','','textarea'),answer=W.el('div');
        const send=W.button('Ask assistant',async()=>{
          send.disabled=true;answer.replaceChildren(W.el('p','ws-muted','Working…'));
          try{
            const result=await W.request(W.path('assistant'),'POST',{message:prompt.value});answer.replaceChildren(W.el('p','ws-assistant-answer',result.answer));
            answer.append(W.el('p','ws-muted','Context: '+result.context.included+' of '+result.context.total+' work records; document excerpts up to '+result.context.document_excerpt_limit+' characters.'));
            result.proposals.forEach(proposal=>{
              const card=W.el('section','ws-card');W.add(card,W.el('h3','',(proposal.entity_id?'Update ':'Create ')+proposal.kind),W.el('pre','ws-code',JSON.stringify(proposal.data,null,2)));
              if(W.editable()){
                const apply=W.button('Apply this change',async()=>{apply.disabled=true;try{await W.request(W.path('assistant/apply'),'POST',{token:proposal.token});apply.textContent='Applied';await W.refresh(false);}catch(e){apply.disabled=false;throw e;}});card.append(apply);
              }answer.append(card);
            });
          }catch(e){answer.replaceChildren(W.el('p','ws-form-error',e.message));}finally{send.disabled=false;}
        },'ws-button ws-primary');W.add(conversation,send,answer);
      }
      W.add(conversation,W.el('h2','','Use your existing ChatGPT account'),W.el('p','ws-muted','Workspace settings lets you connect ChatGPT to approved workspace data. That is separate from the optional API key used here.'));
    }).catch(W.error);
  };
})();
