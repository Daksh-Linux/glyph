/* One permission-filtered inbox. Device alerts remain an explicit opt-in. */
(() => {
  'use strict';
  const W=window.GlyphWorkspaces,S=window.GlyphShell,A=window.GlyphApp;
  const N=window.GlyphNotifications={items:[],unread:0,error:'',loading:null,host:null};
  N.paintBadge=()=>{
    const button=document.getElementById('glyphAlerts');if(!button)return;
    button.querySelector('.g-alert-badge')?.remove();
    if(N.unread){const count=W.el('span','g-alert-badge',N.unread>99?'99+':String(N.unread));count.setAttribute('aria-hidden','true');button.append(count);}
    button.setAttribute('aria-label',N.unread?'Notifications, '+N.unread+' unread':'Notifications');
  };
  N.load=()=>{
    if(N.loading)return N.loading;
    N.loading=(async()=>{try{
      const result=await W.request('/api/notifications');if(result.username!==A.user){N.items=[];N.unread=0;throw Error('account changed');}N.items=result.notifications;N.unread=result.unread;N.error='';
    }catch(error){if(error.status===401){N.items=[];N.unread=0;}N.error=error.status===401?'Sign in to see your notifications.':error.message==='account changed'?'Your account changed. Reload Glyph to continue.':'Notifications could not refresh. Try again.';}
    finally{N.loading=null;N.paintBadge();if(N.host?.isConnected)N.render();if(typeof location!=='undefined'&&A.user&&location.hash==='#notifications'){history.replaceState(null,'',location.pathname+location.search);N.open();}}})();
    return N.loading;
  };
  N.authorize=async()=>{const registry=await W.request('/api/workspaces');if(registry.username!==A.user){N.items=[];N.unread=0;N.error='Your account changed. Reload Glyph to continue.';N.paintBadge();N.render();throw Error(N.error);}W.csrf=registry.csrf;};
  N.markAll=async()=>{await N.authorize();await W.request('/api/notifications/read','POST',{all:true});await N.load();};
  N.openItem=async item=>{
    await N.authorize();if(!await A.flush())throw Error('Save or resolve your current note before opening this update.');
    await W.request('/api/notifications/read','POST',{workspace:item.workspace,id:item.id});
    if(!item.seen)N.unread=Math.max(0,N.unread-1);item.seen=1;N.paintBadge();
    W.modalClose();await W.open(item.workspace);
    if(item.kind==='message'){W.navigate('chat',item.parent);}
    else if(item.kind==='comment'){const task=W.find(item.parent);if(task)W.taskForm(task);else W.navigate('tasks');}
    else await W.openEntity(item.entity);
  };
  N.render=()=>{
    const host=N.host;if(!host)return;host.replaceChildren();
    const intro=W.el('p','g-notifications-intro','Recent mentions, assigned tasks and team updates.');host.append(intro);
    const controls=W.el('div','g-notification-controls'),read=S.button('Mark all read','check',N.markAll,'g-button g-outline');read.disabled=!N.unread;controls.append(S.button('Refresh','activity',N.load,'g-button g-outline'),read);host.append(controls);
    if(N.error){const error=W.el('p','g-status-error',N.error);error.setAttribute('role','alert');host.append(error);}
    if(!N.items.length){host.append(W.el('h3','','You’re all caught up'),W.el('p','g-muted','New updates from your workspaces will appear here.'));return;}
    const list=W.el('div','g-notification-list');
    for(const item of N.items){
      const button=S.button('',null,()=>N.openItem(item),'g-notification-item');button.dataset.unread=String(!item.seen);
      button.append(S.icon(item.kind==='message'?'chat':'bell'));
      const copy=W.el('span','g-notification-copy');copy.append(W.el('strong','',item.message),W.el('small','',item.workspace_title+' · '+new Date(item.created).toLocaleString()));
      button.append(copy);if(!item.seen){const marker=W.el('span','g-unread-dot');marker.setAttribute('aria-label','Unread');button.append(marker);}list.append(button);
    }
    host.append(list);
  };
  N.open=()=>{
    S.closeMobileNav();W.modal('Notifications',host=>{host.closest('form').classList.add('g-notifications');N.host=host;if(N.items.length||N.error)N.render();else host.append(W.el('p','','Loading notifications…'));N.load();});
  };
  N.pushSupported=()=>typeof navigator!=='undefined'&&'serviceWorker' in navigator&&'PushManager' in window&&'Notification' in window;
  N.device=async()=>{await N.authorize();const config=await W.request('/api/push'),registration=await navigator.serviceWorker.getRegistration('/');const subscription=await registration?.pushManager.getSubscription();let enabled=false;if(config.available&&subscription)enabled=(await W.request('/api/push/state','POST',{endpoint:subscription.endpoint})).enabled;return {config,registration,subscription,enabled};};
  N.enableDevice=async()=>{
    await N.authorize();const config=await W.request('/api/push');if(!config.available)throw Error('Phone alerts are not available on this server.');
    const permission=await Notification.requestPermission();if(permission!=='granted')throw Error('Phone alerts are blocked. Allow notifications for Glyph in your browser settings.');
    await navigator.serviceWorker.register('/sw.js');const registration=await navigator.serviceWorker.ready;
    const key=Uint8Array.from(atob(config.public_key.replace(/-/g,'+').replace(/_/g,'/')),char=>char.charCodeAt(0));
    let subscription=await registration.pushManager.getSubscription();
    if(subscription?.options.applicationServerKey){const previous=new Uint8Array(subscription.options.applicationServerKey);if(previous.length!==key.length||previous.some((byte,i)=>byte!==key[i])){await subscription.unsubscribe();subscription=null;}}
    subscription=subscription||await registration.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:key});
    await N.authorize();await W.request('/api/push','POST',{endpoint:subscription.endpoint});return subscription;
  };
  N.disableDevice=async()=>{const {subscription}=await N.device();if(subscription){await W.request('/api/push','DELETE',{endpoint:subscription.endpoint});await subscription.unsubscribe();}};
  N.testDevice=async()=>{const {subscription,enabled}=await N.device();if(!subscription||!enabled)throw Error('Enable phone alerts first.');await W.request('/api/push/test','POST',{endpoint:subscription.endpoint});};
  N.settings=host=>{
    host.append(W.el('p','g-notifications-intro','Your inbox collects mentions, assigned tasks and team updates from your workspaces.'),S.button('Open notifications','bell',()=>{W.modalClose();N.open();},'g-button g-primary'));
    const device=W.el('section','g-push-settings');device.append(W.el('h3','','Phone alerts'),W.el('p','g-settings-intro','Get an alert even after you close Glyph. Alert previews stay private: open your inbox to read the update.'));host.append(device);
    if(!N.pushSupported()){device.append(W.el('p','','This browser does not support phone alerts. On iPhone or iPad, add Glyph to your Home Screen and open it from there.'));return;}
    const status=W.el('p','','Checking this browser…'),controls=W.el('div','g-push-controls');status.setAttribute('role','status');device.append(status,controls);
    const paint=async()=>{try{
      const current=await N.device();if(!device.isConnected)return;controls.replaceChildren();
      if(!current.config.available){status.textContent='Phone alerts are unavailable on this server.';return;}
      status.textContent=current.enabled?'Phone alerts are on for this browser.':'Phone alerts are off. You choose when to turn them on.';
      const action=(label,run)=>S.button(label,'bell',async()=>{for(const b of controls.querySelectorAll('button'))b.disabled=true;try{const message=await run();await paint();if(typeof message==='string')status.textContent=message;}catch(error){status.textContent=error.message;for(const b of controls.querySelectorAll('button'))b.disabled=false;}},'g-button g-outline');
      controls.append(action(current.enabled?'Turn off phone alerts':'Enable phone alerts',()=>current.enabled?N.disableDevice():N.enableDevice()));
      if(current.enabled)controls.append(action('Send a test alert',async()=>{await N.testDevice();return 'Test accepted. Check this device for an alert.';}));
    }catch(error){status.textContent=error.message;}};paint();
  };
  if(typeof navigator!=='undefined'&&'serviceWorker' in navigator){
    navigator.serviceWorker.addEventListener('message',event=>{if(event.data?.type==='glyph-open-notifications'&&A.user)N.open();});
    if(N.pushSupported())N.device().catch(()=>{}); // renew an existing opt-in; never request permission here
  }
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)N.load();});
  setInterval(()=>{if(!document.hidden)N.load();},30000);
  N.load();
})();
