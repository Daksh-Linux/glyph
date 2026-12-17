/* Navigation shell over Glyph's existing editor and workspace controllers. */
(() => {
  'use strict';
  const A=window.GlyphApp,W=window.GlyphWorkspaces;
  const mobile=matchMedia('(max-width:760px), (max-width:950px) and (max-height:500px)');
  const S=window.GlyphShell={area:'personal',panel:null,focus:false,tools:!mobile.matches,nav:!mobile.matches,tabs:{personal:[],workspace:[]}};
  const svg=paths=>'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">'+paths+'</svg>';
  const icons={book:svg('<path d="M12 5C9 3 5 3 2 4v15c3-1 7-1 10 1 3-2 7-2 10-1V4c-3-1-7-1-10 1zM12 5v15"/>'),layers:svg('<path d="m12 3 10 6-10 6L2 9zm-9 11 9 5 9-5M3 18l9 5 9-5"/>'),page:svg('<path d="M14 3H5v18h14V8zM14 3v5h5M8 12h8M8 16h8"/>'),sparkles:svg('<path d="m12 3 2.5 6.5L21 12l-6.5 2.5L12 21l-2.5-6.5L3 12l6.5-2.5zM20 2v4M18 4h4"/>'),home:svg('<path d="m3 10 9-7 9 7v11h-7v-7h-4v7H3z"/>'),inbox:svg('<path d="M5 4h14l3 12v4H2v-4zM2 16h6l2 3h4l2-3h6"/>'),check:svg('<circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/>'),chat:svg('<path d="M3 3h15v12H8l-5 4zM9 19h7l5 3V9"/>'),panel:svg('<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M15 4v16"/>'),focus:svg('<path d="M8 3H3v5M16 3h5v5M21 16v5h-5M8 21H3v-5"/>'),draw:svg('<path d="m4 15 11-11a3 3 0 0 1 4 4L8 19l-6 3zM13 6l5 5"/>'),write:svg('<path d="M4 4h16M12 4v16M8 20h8"/>'),settings:svg('<path d="M4 6h16M4 12h16M4 18h16"/><circle cx="8" cy="6" r="2"/><circle cx="16" cy="12" r="2"/><circle cx="10" cy="18" r="2"/>'),table:svg('<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M3 9h18M9 3v18"/>'),folder:svg('<path d="M3 6h7l2 3h9v12H3z"/>'),activity:svg('<path d="M2 12h5l3-9 5 18 3-9h4"/>')};
  icons.more=svg('<circle cx="5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/>');
  icons.back=svg('<path d="m14 6-6 6 6 6M8 12h13"/>');
  icons.branch=svg('<path d="m9 5 7 7-7 7"/>');
  icons.bell=svg('<path d="M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9M10 21h4"/>');
  S.isPhone=()=>mobile.matches;
  S.icon=name=>{const span=W.el('span','g-icon');span.innerHTML=icons[name]||A.icons[name]||icons.page;span.setAttribute('aria-hidden','true');return span;};
  S.button=(label,icon,action,cls='g-button')=>{const b=W.el('button',cls);b.type='button';if(icon)b.append(S.icon(icon));if(label){b.append(W.el('span','g-button-label',label));b.setAttribute('aria-label',label);}b.onclick=async()=>{try{await action();}catch(e){W.error(e);}};return b;};
  const button=S.button,icon=S.icon;
  const doc=()=>window.GlyphWorkspaceEditor.current();
  const title=()=>S.screen==='planner'?'Smart Planner':S.screen==='workspace'?(W.section==='planner'?'Smart Planner':W.workspace?.title||'Workspaces'):A.note?.title||'Personal Notes';
  const scope=()=>A.note?.owner?.startsWith('workspace_')?A.note.owner.slice(10):'';
  const rail=W.el('nav','g-rail');rail.setAttribute('aria-label','Glyph areas');document.body.prepend(rail);
  const nav=W.el('aside','g-nav');nav.id='glyphNav';nav.setAttribute('aria-label','Personal Notes sidebar');
  const backdrop=W.el('button','g-nav-backdrop');backdrop.type='button';backdrop.hidden=true;backdrop.setAttribute('aria-label','Dismiss sidebar');backdrop.onclick=()=>S.setNav(false,true);
  const context=W.el('aside','g-context');context.id='glyphContext';context.hidden=true;context.setAttribute('aria-label','Page context');
  const body=document.querySelector('.body');document.querySelector('.app').prepend(backdrop,nav);body.append(W.root,context);
  document.body.classList.add('glyph-modern');
  S.sync=()=>{if(window.GlyphPlanner?.panel)window.GlyphPlanner.panel.hidden=S.screen!=='planner';document.body.dataset.gArea=S.area;document.body.dataset.gScreen=S.screen||'note';document.body.dataset.gFocus=String(S.focus);document.body.dataset.gNav=String(S.nav);context.hidden=!S.panel||S.focus;backdrop.hidden=!mobile.matches||!S.nav||S.focus||S.screen==='notes';nav.setAttribute('aria-hidden',String(!S.nav||S.focus));document.querySelector('#bar [aria-controls="glyphNav"]')?.setAttribute('aria-expanded',String(S.nav&&!S.focus));requestAnimationFrame(A.resize);};
  S.setNav=(open,restoreFocus=false)=>{S.nav=!!open;if(mobile.matches&&S.nav){S.panel=null;S.focus=false;}S.sync();if(mobile.matches&&S.nav&&S.screen!=='notes')nav.querySelector('.g-nav-close')?.focus({preventScroll:true});else if(restoreFocus)document.querySelector('#bar [aria-controls="glyphNav"]')?.focus({preventScroll:true});};
  S.closeMobileNav=()=>{if(mobile.matches&&S.nav&&S.screen!=='notes')S.setNav(false);};
  S.showNotes=()=>{if(S.screen==='planner')history.replaceState(null,'',window.GlyphWorkspaceEditor.personalHash());if(S.area!=='personal')return S.switchArea('personal');window.GlyphDiary?.detach();S.screen='notes';S.nav=true;S.panel=null;S.focus=false;S.render();};
  S.noteOpened=()=>{if(S.screen==='planner'||mobile.matches&&S.screen==='notes'){S.screen='note';S.area=doc()?'workspace':'personal';W.root.hidden=true;S.nav=!mobile.matches;S.render();S.formatVisibility();}};
  S.animatePage=()=>{if(matchMedia('(prefers-reduced-motion:reduce)').matches)return;const node=S.screen==='workspace'?W.main:document.querySelector('#noteScroll');node?.animate([{opacity:.3,transform:'perspective(1000px) translateX(20px) rotateY(-.7deg)'},{opacity:1,transform:'translateX(0)'}],{duration:300,easing:'cubic-bezier(.2,.8,.2,1)'});};
  S.switchArea=async area=>{
    if(area===S.area){if(area==='personal'&&S.screen==='planner'){if(mobile.matches)S.showNotes();else if(A.notes.length)await A.open(A.notes[0].id);else{S.screen='note';A.renderNote();history.replaceState(null,'','#/');}}else if(mobile.matches){if(area==='personal')S.showNotes();else await S.navigate('overview');}return;}
    window.GlyphDiary?.detach();if(!await A.flush())throw Error('Save or resolve your current page before switching.');
    S.focus=false;S.panel=null;
    if(area==='workspace'){S.area=area;await W.open(W.workspace?.id);}
    else{await window.GlyphWorkspaceEditor.personal();W.close();S.area='personal';S.screen='note';S.noteRendered();}
    if(mobile.matches&&area==='personal')S.showNotes();else{S.closeMobileNav();S.render();}S.animatePage();
  };
  S.navigate=async(section,selected='')=>{if(section==='planner')return window.GlyphPlanner.open();if(section==='inbox'&&mobile.matches&&window.GlyphNotifications)return window.GlyphNotifications.open();window.GlyphDiary?.detach();if(!await A.flush())throw Error('Save or resolve this page before leaving.');if(!W.workspace){await W.open();return;}S.screen='workspace';W.root.hidden=false;W.navigate(section,selected);S.render();S.animatePage();};
  S.openDoc=async item=>{window.GlyphDiary?.detach();await W.openDocument(item);S.area='workspace';S.screen='note';S.noteRendered();};
  S.openTab=async tab=>{if(tab.workspace){if(tab.workspace!==W.workspace?.id)await W.open(tab.workspace);const item=W.find(tab.ref.split('/').pop());if(item?.kind==='doc'){await W.openDocument(item);return;}}await A.open(tab.ref);};
  const showingNote = () => S.screen !== 'workspace' && S.screen !== 'planner' && S.screen !== 'notes';
  let closingTab = false;
  async function closeTab(tab) {
    const area = S.area;
    const list = S.tabs[area];
    const index = list.indexOf(tab);
    if (closingTab || index < 0) return;
    const next = list[index + 1] || list[index - 1];
    closingTab = true;
    try {
      if (showingNote() && A.ref === tab.ref) {
        if (!await A.flush()) throw Error('Save or resolve your changes before closing this tab.');
        if (S.area !== area || !showingNote() || A.ref !== tab.ref) return;
        if (next) {
          await S.openTab(next);
          if (S.area !== area || A.ref !== next.ref || !showingNote()) return;
        } else {
          window.GlyphDiary?.detach();
          S.panel = null; S.focus = false;
          A.clearOpenNote();
          if (area === 'workspace') await S.navigate('overview');
        }
      }
      S.tabs[area] = S.tabs[area].filter(item => item !== tab);
      S.renderBar();
      if (document.activeElement === document.body || document.activeElement.closest('.g-tabs')) {
        const strip = document.querySelector('.g-tabs');
        (strip?.querySelector('[aria-current="page"]') || strip?.querySelector('.g-tab-add') ||
          nav.querySelector('.g-new-note'))?.focus({preventScroll:true});
      }
    } finally { closingTab = false; }
  }

  async function closePlannerTab() {
    const list = S.tabs.personal;
    const next = list.find(tab => tab.ref === A.ref) || list[list.length - 1];
    if (next) return S.openTab(next);
    if (!await A.flush() || S.screen !== 'planner') return;
    S.screen = 'note';
    A.clearOpenNote();
  }

  function renderTabs(bar) {
    const old = bar.querySelector('.g-tab-list');
    const offset = old?.scrollLeft || 0;
    const previous = old?.querySelector('[aria-current="page"]')?.dataset.tabKey;
    const focused = document.activeElement?.dataset.tabKey;
    const tabs = W.el('nav', 'g-tabs');
    tabs.setAttribute('aria-label', S.area === 'personal' ? 'Personal open pages' : 'Workspace open pages');
    const strip = W.el('div', 'g-tab-list');
    tabs.append(strip);
    function appendTab(key, label, name, open, close, selected) {
      const item = W.el('div', 'g-tab');
      const link = button(label, name, open, 'g-tab-open');
      link.title = label; link.dataset.tabKey = key;
      if (selected) link.setAttribute('aria-current', 'page');
      item.append(link);
      if (close) {
        const dismiss = button('', 'x', close, 'g-tab-close');
        dismiss.title = 'Close ' + label + ' tab';
        dismiss.setAttribute('aria-label', dismiss.title);
        dismiss.dataset.tabKey = 'close:' + key;
        item.append(dismiss);
      }
      strip.append(item);
    }

    const list = S.tabs[S.area], workspaceDoc = doc();
    if (A.note && showingNote() && (S.area === 'workspace') === !!workspaceDoc) {
      const tab = list.find(item => item.ref === A.ref);
      if (tab) tab.title = A.note.title;
      else list.push({ref:A.ref, title:A.note.title, workspace:workspaceDoc?.workspace});
    }
    for (const tab of list) {
      const selected = showingNote() && A.ref === tab.ref;
      appendTab(tab.ref, tab.title || 'Untitled', 'page', () => selected || S.openTab(tab), () => closeTab(tab), selected);
    }
    if (S.screen === 'planner') appendTab('/planner', 'Smart Planner', 'table', () => window.GlyphPlanner.open(), closePlannerTab, true);
    if (S.area === 'workspace') {
      const label = W.section === 'overview' ? 'Workspace home' : W.section === 'planner' ? 'Smart Planner' : W.section;
      appendTab('/workspace', label || 'Workspaces', 'layers', () => S.navigate(W.section, W.selected), null, S.screen === 'workspace');
    }
    if (S.area === 'personal' || W.editable()) {
      const personal = S.area === 'personal';
      const add = button('', 'plus', personal ? A.blankNote : W.documentForm, 'g-tab-add');
      add.title = personal ? 'New note' : 'New document';
      add.setAttribute('aria-label', add.title); add.dataset.tabKey = '/new';
      tabs.append(add);
    }
    bar.replaceChildren(tabs);
    strip.scrollLeft = offset;
    const activeTab = strip.querySelector('[aria-current="page"]');
    if (activeTab && activeTab.dataset.tabKey !== previous) {
      const item = activeTab.parentElement.getBoundingClientRect(), bounds = strip.getBoundingClientRect();
      if (item.right > bounds.right) strip.scrollLeft += item.right - bounds.right;
      else if (item.left < bounds.left) strip.scrollLeft += item.left - bounds.left;
    }
    if (focused) tabs.querySelector('[data-tab-key="' + CSS.escape(focused) + '"]')?.focus({preventScroll:true});
  }
  S.renderRail=()=>{
    rail.replaceChildren();
    for(const [area,label,name] of [['personal','Personal Notes','book'],['workspace','Workspaces','layers']]){const b=button('',name,()=>S.switchArea(area));b.setAttribute('aria-label',label);b.setAttribute('aria-pressed',String(S.area===area));b.append(W.el('span','g-rail-label',area==='personal'?'Notes':mobile.matches?'Team':'Workspaces'));rail.append(b);}
    rail.append(W.el('hr'));
    if(S.area==='workspace'&&!mobile.matches){const inbox=button('','inbox',()=>S.navigate('inbox'));inbox.setAttribute('aria-label','Workspace inbox');inbox.append(W.el('span','g-rail-label','Inbox'));rail.append(inbox);}
    const alerts=button('','bell',()=>window.GlyphNotifications?.open());alerts.id='glyphAlerts';alerts.setAttribute('aria-label','Notifications');alerts.append(W.el('span','g-rail-label','Alerts'));rail.append(alerts);
    const ai=button('','sparkles',()=>S.openPanel('ai'));ai.setAttribute('aria-label',S.area==='personal'?'Personal ChatGPT':'Workspace ChatGPT');ai.append(W.el('span','g-rail-label','ChatGPT'));rail.append(ai);
    const bottom=W.el('div','g-rail-bottom'),theme=button('',A.theme==='dark'?'sun':'moon',()=>A.themeToggle());theme.setAttribute('aria-label','Toggle dark mode');theme.classList.add('g-theme-shortcut');const account=button('',null,()=>{S.closeMobileNav();S.accountMenu();},'g-account-button');account.setAttribute('aria-label',mobile.matches?'Settings':'Account and preferences');account.title='Account & settings';account.append(W.el('span','g-avatar',(A.user||'G')[0].toUpperCase()),icon('settings'),W.el('span','g-rail-label','Settings'));bottom.append(theme,account);rail.append(bottom);window.GlyphNotifications?.paintBadge();
  };
  const navButton=(label,name,action,selected=false)=>{const b=button('',name,async()=>{await action();S.closeMobileNav();},'g-nav-button');b.append(W.el('span','g-label',label));if(selected)b.setAttribute('aria-current','page');return b;};
  const section=label=>{const host=W.el('div','g-nav-section');if(label)host.append(W.el('div','g-nav-label',label));nav.append(host);return host;};
  let selection = null, organizing = false;
  const control = (node, key) => { node.dataset.pageControl = key; return node; };

  function orderedPages(items = A.noteTree, level = 0, result = []) {
    for (const item of items) {
      result.push({item, level});
      orderedPages(item.children, level + 1, result);
    }
    return result;
  }

  function arrangedGroups(entries, selected, placement) {
    const groups = new Map();
    const previous = new Map();
    for (const {item} of entries) {
      const key = JSON.stringify([item.parent || null, !!item.pinned]);
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(item.id);
      previous.set(item.id, item.order || 0);
    }
    const changed = [];
    for (const ids of groups.values()) {
      if (!ids.some(id => selected.has(id))) continue;
      let order = ids.slice();
      if (placement === 'first' || placement === 'last') {
        const picked = ids.filter(id => selected.has(id)), rest = ids.filter(id => !selected.has(id));
        order = placement === 'first' ? picked.concat(rest) : rest.concat(picked);
      } else {
        if (placement === 'down') order.reverse();
        for (let i = 1; i < order.length; i++) {
          if (selected.has(order[i]) && !selected.has(order[i - 1])) {
            [order[i - 1], order[i]] = [order[i], order[i - 1]];
          }
        }
        if (placement === 'down') order.reverse();
      }
      if (order.some((id, i) => id !== ids[i])) {
        changed.push({ids:order, previous:order.map(id => previous.get(id))});
      }
    }
    return changed;
  }

  function pageAction(action) {
    if (organizing || !selection?.size) return;
    const entries = orderedPages(), selected = new Set(selection);
    const ids = entries.map(({item}) => item.id).filter(id => selected.has(id));
    const count = ids.length + (ids.length === 1 ? ' page' : ' pages');
    const request = {action, ids};
    const labels = {group:'Group', move:'Move', arrange:'Arrange', trash:'Move to Trash', pin:'Pin', unpin:'Unpin'};
    const title = action === 'trash' ? 'Move ' + count + ' to Trash?' : labels[action] + ' ' + count;
    if (action === 'group') request.group = crypto.randomUUID().replaceAll('-', '');
    const submit = async fields => {
      if (organizing) return;
      if (action === 'group') request.title = fields.title.value.trim();
      if (action === 'move') request.parent = fields.parent.value || null;
      if (action === 'arrange') request.groups = arrangedGroups(entries, selected, fields.placement.value);
      organizing = true;
      try {
        if (action !== 'arrange' || request.groups.length) await A.organizePages(request);
        selection = null;
        S.renderNav();
        nav.querySelector('[data-page-control="select"]')?.focus({preventScroll:true});
      } finally { organizing = false; }
    };
    W.modal(title, body => {
      if (action === 'group') {
        const title = W.field(body, 'Group name');
        title.required = true;
        return {title};
      }
      if (action === 'move') {
        const options = [{label:'Your Pages (top level)', value:''}];
        let skipBelow = Infinity;
        for (const {item, level} of entries) {
          if (level > skipBelow) continue;
          skipBelow = selected.has(item.id) ? level : Infinity;
          if (!selected.has(item.id)) options.push({label:'　'.repeat(Math.min(level, 6)) + (item.title || 'Untitled'), value:item.id});
        }
        return {parent:W.field(body, 'Destination', '', 'text', options)};
      }
      if (action === 'arrange') {
        body.append(W.el('p', '', 'Change the order within each parent. Pinned pages stay above other pages.'));
        return {placement:W.field(body, 'Placement', 'up', 'text', [
          {label:'Up one place', value:'up'}, {label:'Down one place', value:'down'},
          {label:'Move to top', value:'first'}, {label:'Move to bottom', value:'last'}
        ])};
      }
      const message = action === 'trash' ? 'Unchecked subpages stay in Your Pages. You can restore checked pages from Trash for 30 days.' :
        action === 'pin' ? 'Keep these pages at the top of their sibling lists.' : 'Return these pages to the regular page order.';
      body.append(W.el('p', '', message));
    }, submit, labels[action]);
    const modal = W.modalNode;
    // Keep the editor and selection behind the dialog until the request completes.
    for (const type of ['click', 'keydown']) {
      modal.addEventListener(type, event => {
        if (organizing) { event.preventDefault(); event.stopImmediatePropagation(); }
      }, true);
    }
  }

  function renderPersonalPages() {
    const sectionNode = section();
    sectionNode.classList.add('g-personal-pages');
    const header = W.el('div', 'g-pages-head');
    const folded = A.pagesFolded;
    const toggle = control(button('Your Pages', 'branch', () => {
      A.pagesFolded = !folded;
      S.renderNav();
    }, 'g-pages-toggle'), 'fold');
    toggle.setAttribute('aria-expanded', String(!folded));
    toggle.setAttribute('aria-controls', 'gPersonalPageList');
    header.append(toggle);
    if (selection) {
      const available = new Set(A.notes.map(item => item.id));
      for (const id of selection) if (!available.has(id)) selection.delete(id);
    }
    if (A.notes.length || selection) {
      const select = control(button(selection ? 'Done' : 'Select', null, () => {
        selection = selection ? null : new Set();
        if (selection) A.pagesFolded = false;
        S.renderNav();
      }, 'g-pages-action'), 'select');
      select.setAttribute('aria-pressed', String(!!selection));
      header.append(select);
    }
    const list = W.el('div', 'g-pages-list');
    list.id = 'gPersonalPageList';
    list.hidden = folded;
    sectionNode.append(header);
    if (selection && !folded) {
      const bar = W.el('div', 'g-selection-bar');
      const status = W.el('span', 'g-selection-count', selection.size + ' selected');
      status.setAttribute('role', 'status');
      const all = control(button('Select visible', null, () => {
        for (const check of list.querySelectorAll('input[type=checkbox]')) selection.add(check.value);
        S.renderNav();
      }, 'g-pages-action'), 'all');
      bar.append(status, all);
      if (selection.size) {
        const clear = control(button('Clear', null, () => { selection.clear(); S.renderNav(); }, 'g-pages-action'), 'clear');
        bar.append(clear);
        const actions = W.el('div', 'g-selection-actions');
        const pinned = A.notes.filter(n => selection.has(n.id)).every(n => n.pinned);
        for (const [action, label] of [['group','Group'], ['move','Move'], ['arrange','Arrange'], [pinned ? 'unpin' : 'pin',pinned ? 'Unpin' : 'Pin'], ['trash','Trash']]) {
          const actionButton = control(button(label, null, () => pageAction(action), 'g-pages-action'), action);
          if (action === 'trash') actionButton.setAttribute('aria-label', 'Trash selected pages');
          actions.append(actionButton);
        }
        bar.append(actions);
      }
      sectionNode.append(bar);
    }
    sectionNode.append(list);
    if (folded) return;
    appendNoteRows(list, A.noteTree, 0);
    if (!A.notes.length) list.append(W.el('p','g-notes-empty','Tap New note to write your first idea.'));
  }

  function appendNoteRows(pages, items, depth) {
    for (const item of items) {
      const label = item.title || 'Untitled';
      const row = W.el('div', 'g-note-row');
      row.style.paddingLeft = Math.min(depth, 5) * 10 + 'px';
      const hasChildren = item.children.length > 0;
      const open = hasChildren && A.isExpanded(item.id);
      if (hasChildren) {
        const toggle = button('', 'branch', () => A.toggleExpand(item.id), 'g-note-toggle');
        toggle.dataset.noteToggle = item.id;
        toggle.title = (open ? 'Collapse ' : 'Expand ') + label;
        toggle.setAttribute('aria-label', toggle.title);
        toggle.setAttribute('aria-expanded', String(open));
        row.append(toggle);
      }
      if (selection) {
        const pick = W.el('label', 'g-note-pick');
        const check = control(W.el('input'), 'pick-' + item.id);
        check.type = 'checkbox'; check.value = item.id; check.checked = selection.has(item.id);
        check.onchange = () => {
          if (check.checked) selection.add(item.id); else selection.delete(item.id);
          S.renderNav();
        };
        pick.append(check, W.el('span', 'g-label', label));
        row.append(pick);
      } else {
        const page = navButton(label, hasChildren ? null : 'page', () => A.open(item.id), S.screen !== 'planner' && A.ref === item.id);
        const more = button('', mobile.matches ? 'more' : 'settings', () => A.menu(item.id), 'g-note-menu');
        more.setAttribute('aria-label', 'Options for ' + label);
        row.append(page, more);
      }
      pages.append(row);
      if (open) appendNoteRows(pages, item.children, depth + 1);
    }
  }
  S.renderNav=()=>{
    if(mobile.matches&&S.area==='workspace'){S.nav=false;nav.replaceChildren();nav.setAttribute('aria-hidden','true');return;}
    const search=nav.querySelector('.g-search')||A.searchField(),input=search.querySelector('input'),searchFocused=document.activeElement===input,start=input.selectionStart,end=input.selectionEnd;
    const focusedToggle = document.activeElement?.dataset.noteToggle;
    const focusedControl = document.activeElement?.dataset.pageControl;
    const pagesScroll = nav.querySelector('.g-pages-list')?.scrollTop || 0;
    nav.replaceChildren();nav.setAttribute('aria-label',S.area==='personal'?'Personal Notes sidebar':'Workspace sidebar');
    const brand=W.el('div','g-brand'),mark=W.el('span','g-mark'),close=button('','x',()=>S.setNav(false,true),'g-button g-nav-close');close.setAttribute('aria-label','Close sidebar');mark.append(icon('book'));brand.append(mark,W.el('span','','glyph'),close);nav.append(brand);
    if(S.area==='personal'){
      const head=W.el('div','g-nav-head',mobile.matches?'My notes':'Personal Notes');head.append(W.el('small','',mobile.matches?'Your private place to write.':'Only you'));nav.append(head);
      const tools=section();
      if(mobile.matches){tools.append(search,button('New note','plus',A.blankNote,'g-button g-primary g-new-note'),navButton('Smart Planner','table',()=>window.GlyphPlanner.open(),S.screen==='planner'));}
      else tools.append(navButton('My notes','book',()=>A.notes.length?A.open(A.notes[0].id):A.newNote()),navButton('New note','plus',A.blankNote),navButton('Smart Planner','table',()=>window.GlyphPlanner.open(),S.screen==='planner'),search,navButton('ChatGPT','sparkles',()=>S.openPanel('ai')));
      renderPersonalPages();
    }else{
      const chooser=section('Workspaces'),picker=W.el('select');picker.setAttribute('aria-label','Workspace');
      for(const workspace of W.workspaces.filter(w=>!w.archived)){const option=W.el('option','',workspace.title);option.value=workspace.id;picker.append(option);}picker.value=W.workspace?.id||'';picker.onchange=()=>W.open(picker.value).catch(W.error);chooser.append(picker,navButton('Create workspace','plus',W.newWorkspace),navButton('Join with invitation','inbox',W.joinWorkspace));
      if(W.workspace){
        const tools=section();tools.append(navButton('Search workspace','search',S.workspaceSearch),navButton('Home','home',()=>S.navigate('overview'),S.screen==='workspace'&&W.section==='overview'),navButton('Inbox','inbox',()=>S.navigate('inbox')),navButton('My tasks','check',()=>{S.navigate('tasks').then(()=>{W.filters.assignee=W.user;W.render();}).catch(W.error);}));
        const pages=section('Workspace pages');
        for(const p of W.items('project'))pages.append(navButton(p.title,'folder',()=>S.navigate('projects',p.id)));
        for(const [kind,view,name] of [['list','tasks','table'],['tracker','trackers','table'],['doc','docs','page']])for(const item of W.items(kind)){pages.append(navButton(item.title,name,()=>kind==='doc'?S.openDoc(item):S.navigate(view,item.id),kind==='doc'?doc()?.id===item.id:S.screen==='workspace'&&W.selected===item.id));}
        if(!W.entities.length)pages.append(navButton('Documents','page',()=>S.navigate('docs')));
        pages.append(navButton('All projects','folder',()=>S.navigate('projects')),navButton('All tasks','check',()=>S.navigate('tasks')),navButton('Trackers','table',()=>S.navigate('trackers')),navButton('Team chat','chat',()=>S.navigate('chat')),navButton('ChatGPT','sparkles',()=>S.openPanel('ai')));
        if(W.editable())pages.append(navButton('New page','plus',S.newWorkspacePage));
      }
    }
    const footer=W.el('div','g-nav-footer');
    if(S.area==='workspace')footer.append(navButton('Members & settings','settings',()=>W.workspace?S.navigate('settings'):W.newWorkspace()));
    else footer.append(navButton('Trash','trash',A.trash),navButton(mobile.matches?'How to use Glyph':'Import, export & tools',mobile.matches?'book':'settings',mobile.matches?S.quickHelp:S.accountMenu));
    nav.append(footer);
    if (pagesScroll) nav.querySelector('.g-pages-list')?.scrollTo(0, pagesScroll);
    if (focusedControl) nav.querySelector('[data-page-control="' + CSS.escape(focusedControl) + '"]')?.focus({preventScroll:true});
    if (focusedToggle) nav.querySelector('[data-note-toggle="' + CSS.escape(focusedToggle) + '"]')?.focus({preventScroll:true});
    if(searchFocused&&S.area==='personal'){input.focus({preventScroll:true});if(start!==null)try{input.setSelectionRange(start,end);}catch(error){/* Search inputs may not support ranges. */}}
  };
  S.renderBar=()=>{
    const bar=document.getElementById('bar');if(!bar)return;
    bar.hidden = mobile.matches && (S.screen === 'notes' || S.area === 'workspace' && S.screen === 'workspace' && (!W.workspace || W.section === 'overview'));
    if(bar.hidden)bar.replaceChildren();else renderTabs(bar);
    if(mobile.matches){S.renderMobileBar(bar);return;}
    const top=W.el('div','g-topbar'),menu=button('','panel',()=>S.setNav(!S.nav));menu.setAttribute('aria-label','Toggle sidebar');menu.setAttribute('aria-controls','glyphNav');menu.setAttribute('aria-expanded',String(S.nav&&!S.focus));top.append(menu);
    const crumb=W.el('div','g-breadcrumb');crumb.append(W.el('small','',S.area==='personal'?'Personal Notes':W.workspace?.title||'Workspaces'),W.el('span','','/'),W.el('span','',title()));top.append(crumb);
    const actions=W.el('div','g-actions');
    if(S.screen!=='workspace'&&S.screen!=='planner'&&A.note){const modes=W.el('div','g-modes');for(const [key,label,name] of [['insert','Write','write'],['draw','Draw','draw']]){const b=button(label,name,()=>{A.modeSet(key);S.renderBar();S.formatVisibility();});b.setAttribute('aria-pressed',String(A.mode===key||key==='insert'&&A.mode==='normal'));b.disabled=!A.editable;modes.append(b);}actions.append(modes);const tools=button('Format','settings',()=>{S.tools=!S.tools;S.renderBar();S.formatVisibility();});tools.setAttribute('aria-label','Editor tools');tools.setAttribute('aria-pressed',String(!!S.tools));tools.setAttribute('aria-controls','kbar');tools.onmousedown=event=>event.preventDefault();actions.append(tools);const ai=button('ChatGPT','sparkles',()=>window.GlyphDiary?.toggle());ai.id='glyphHeaderAI';ai.setAttribute('aria-label','ChatGPT for this note');ai.setAttribute('aria-pressed','false');ai.onmousedown=event=>event.preventDefault();ai.disabled=true;actions.append(ai);}
    if(S.screen!=='workspace'&&S.screen!=='planner'&&A.note){const diary=W.el('div','g-header-diary'),tryInk=button('Try the ink effect','sparkles',()=>window.GlyphDiary?.preview()),sidebar=button('','panel',()=>S.openPanel('ai'));sidebar.setAttribute('aria-label','Open note ChatGPT sidebar');diary.append(tryInk,sidebar);actions.append(diary);}
    const focus=button('','focus',()=>{S.focus=!S.focus;S.sync();S.renderBar();});focus.setAttribute('aria-label','Focus mode');focus.setAttribute('aria-pressed',String(S.focus));const details=button('','panel',()=>S.openPanel('details'));details.setAttribute('aria-label','Page details');actions.append(focus,details);
    if(S.area==='workspace'){const activity=button('','activity',()=>S.openPanel('activity'));activity.setAttribute('aria-label','Workspace activity');actions.append(activity);}const more=button('','more',S.pageActions,'g-button g-mobile-actions');more.setAttribute('aria-label','Page actions');more.setAttribute('aria-haspopup','dialog');actions.append(more);top.append(actions);bar.append(top);S.renderRail();S.sync();window.GlyphDiary?.paintToggle();
  };
  S.saveLabel=()=>!A.editable?'Read only':A.saveState==='conflict'?'Resolve changes':!A.online?'Offline':({saving:'Saving…',offline:'Offline',error:'Retry save'}[A.saveState]||'All changes saved');
  S.paintPhoneSave=()=>{const host=document.querySelector('.g-phone-page');if(!host||S.screen==='workspace'||S.screen==='planner')return;const action=A.saveState==='conflict'?A.resolveConflict:A.saveState==='error'?A.retrySave:null;const previous=host.querySelector('.g-phone-save'),label=S.saveLabel();if(previous&&previous.textContent===label&&previous.tagName===(action?'BUTTON':'SMALL'))return;const status=action?button(label,null,action,'g-button g-phone-save g-save-action'):W.el('small','g-phone-save',label);previous?previous.replaceWith(status):host.append(status);};
  S.renderMobileBar=bar=>{
    const top=W.el('div','g-phone-top');
    const back=button(S.area==='personal'?'Notes':'Team','back',()=>S.area==='personal'?S.showNotes():S.navigate('overview'));
    const copy=W.el('div','g-phone-page');copy.append(W.el('strong','',title()));
    if(S.screen!=='workspace'&&S.screen!=='planner'&&A.note)copy.append(W.el('small','g-phone-save',S.saveLabel()));
    else copy.append(W.el('small','',S.area==='workspace'&&W.section!=='planner'?'Shared with your team':'Only you'));
    const more=button('More','more',S.pageActions);more.setAttribute('aria-label','Page actions');top.append(back,copy,more);bar.append(top);
    if(S.screen!=='workspace'&&S.screen!=='planner'&&A.note){
      const tools=W.el('div','g-phone-tools');tools.setAttribute('role','toolbar');tools.setAttribute('aria-label','Note tools');
      for(const [key,label,name] of [['insert','Write','write'],['draw','Draw','draw']]){
        const control=button(label,name,()=>{A.modeSet(key);S.renderBar();S.formatVisibility();});control.setAttribute('aria-pressed',String(A.mode===key||key==='insert'&&A.mode==='normal'));control.disabled=!A.editable;tools.append(control);
      }
      const format=button('Format','settings',()=>{S.tools=!S.tools;S.renderBar();S.formatVisibility();});format.setAttribute('aria-label','Editor tools');format.setAttribute('aria-controls','kbar');format.setAttribute('aria-pressed',String(S.tools));format.onmousedown=event=>event.preventDefault();tools.append(format);
      const ai=button('ChatGPT','sparkles',()=>window.GlyphDiary?.toggle());ai.id='glyphHeaderAI';ai.setAttribute('aria-label','ChatGPT for this note');ai.setAttribute('aria-pressed','false');ai.disabled=true;ai.onmousedown=event=>event.preventDefault();tools.append(ai);bar.append(tools);
    }
    S.paintPhoneSave();S.renderRail();S.sync();window.GlyphDiary?.paintToggle();
  };
  S.formatVisibility=()=>{
    const toolbar=document.getElementById('kbar');if(!toolbar)return;
    if(!toolbar.dataset.gBuilt)S.buildFormatting(toolbar);
    const scroll=document.getElementById('noteScroll');if(scroll&&toolbar.nextElementSibling!==scroll)scroll.before(toolbar);
    toolbar.hidden=!S.tools||A.mode==='draw';
    const extra=toolbar.querySelector('.g-format-more'),expand=toolbar.querySelector('.g-format-expand');if(extra&&mobile.matches)extra.hidden=false;if(expand){expand.hidden=mobile.matches;expand.setAttribute('aria-expanded',String(extra&&!extra.hidden));}
    S.syncStyle();
  };
  S.syncStyle=()=>{const picker=document.querySelector('#kbar select');if(!picker)return;const block=A.currentBlock(),value=block?.type==='h'?'h'+block.level:block?.type;picker.value=['p','h1','h2','h3','quote'].includes(value)?value:'p';picker.disabled=!A.editable;};
  S.buildFormatting=toolbar=>{
    toolbar.dataset.gBuilt='true';toolbar.replaceChildren();toolbar.setAttribute('role','toolbar');toolbar.setAttribute('aria-label','Writing tools');
    const row=W.el('div','g-format-row'),label=W.el('label','g-style-label','Style'),style=W.el('select');style.setAttribute('aria-label','Text style');
    for(const [value,text] of [['p','Paragraph'],['h1','Heading 1'],['h2','Heading 2'],['h3','Heading 3'],['quote','Quote']]){const option=W.el('option','',text);option.value=value;style.append(option);}
    style.disabled=!A.editable;style.onchange=()=>{A.textStyle(style.value);S.syncStyle();};label.append(style);row.append(label);
    const captions={'bold':'Bold','italic':'Italic','crossed out':'Strike','highlight':'Highlight','code words':'Code','bullet list':'Bullets','numbered list':'Numbering','link to another note':'Link'};
    const command=(host,prefix,text)=>{const item=A.formatItems.find(item=>item.title?.startsWith(prefix));if(!item)return;const control=button('',null,()=>{if(A.editable)item.run();});control.innerHTML=item.t;control.title=text||item.title;control.setAttribute('aria-label',text||item.title);control.disabled=!A.editable;const caption=text||captions[prefix];if(caption)control.append(W.el('span','g-format-caption'+(text?'':' g-phone-caption'),caption));host.append(control);};
    for(const prefix of ['bold','italic','crossed out','highlight','code words'])command(row,prefix);
    row.append(W.el('span','kdiv'));for(const prefix of ['bullet list','numbered list','link to another note'])command(row,prefix);
    const more=button('More',null,()=>{expanded.hidden=!expanded.hidden;more.setAttribute('aria-expanded',String(!expanded.hidden));});more.classList.add('g-format-expand');more.setAttribute('aria-expanded','false');row.append(more);toolbar.append(row);
    const expanded=W.el('div','g-format-more');expanded.hidden=true;
    for(const [name,items] of [['Insert',[['checklist','Checklist'],['add a picture','Image'],['new page inside','Subpage'],['table,','Table'],['fold-away','Toggle'],['quote','Quote'],['code box','Code'],['divider line','Divider'],['equation','Equation']]],['Arrange',[['move left','Outdent'],['move right','Indent'],['move this line up','Move up'],['move this line down','Move down'],['make a copy','Duplicate'],['delete this line','Delete']]]]){const group=W.el('div','g-format-row');group.append(W.el('span','g-format-label',name));for(const [prefix,text] of items)command(group,prefix,text);expanded.append(group);}
    const history=W.el('div','g-format-row');history.append(W.el('span','g-format-label','History'));command(history,'undo','Undo');command(history,'redo','Redo');expanded.append(history);toolbar.append(expanded);
    // Keep the canonical editor selection while using buttons, but allow native select menus.
    toolbar.onmousedown=event=>{if(!event.target.closest('select'))event.preventDefault();};
  };
  S.finishStatus=()=>{const status=document.getElementById('status');if(S.screen==='planner'){status.replaceChildren(W.el('span','','Personal Notes'),W.el('span','spacer'),W.el('span','','Smart Planner · Only you'));return;}S.paintPhoneSave();if(S.screen==='workspace'){status.replaceChildren(W.el('span','',W.workspace?.title||'Workspaces'),W.el('span','spacer'),W.el('span','',W.workspace?(W.workspace.role+' · '+W.entities.length+' work records'):'Create or join a workspace'));return;}const mode=status.querySelector('.mode');if(mode)mode.textContent=A.mode==='draw'?'Draw':'Write';if(S.area==='workspace')status.querySelector('.seg.dim.hide-sm')?.remove();status.querySelector('.cursor')?.remove();};
  S.noteRendered=()=>{
    if(S.screen==='planner'){S.sync();S.renderNav();return;}
    if(A.note){S.area=doc()?'workspace':'personal';if(S.screen!=='notes'||S.area!=='personal')S.screen='note';W.root.hidden=true;}
    else if(mobile.matches&&A.user){S.screen='notes';S.nav=true;}
    if(doc()){const banner=document.querySelector('#main .ro-banner');if(banner)banner.hidden=true;}
    S.sync();S.renderBar();S.renderNav();S.formatVisibility();A.statusRefresh();window.GlyphDiary?.mount();if(S.panel)S.renderContext();
    if(doc()&&W.workspace?.id!==doc().workspace)S.hydrateDocument();
  };
  S.hydrateDocument=async()=>{
    const ref=A.ref,current=doc(),generation=W.generation;if(!current||S.hydrating===ref)return;S.hydrating=ref;
    const valid=()=>A.ref===ref&&S.area==='workspace'&&S.screen==='note'&&generation===W.generation;
    try{
      const registry=await W.request('/api/workspaces');if(!valid())return;
      let cursor='',entities=[],first;
      do{const page=await W.request('/api/workspaces/'+current.workspace+'/state?cursor='+encodeURIComponent(cursor));if(!valid())return;if(!first)first=page;entities.push(...page.entities);cursor=page.has_more?page.cursor:'';}while(cursor);
      if(!valid())return;Object.assign(W,{workspaces:registry.workspaces,csrf:registry.csrf,user:registry.username,workspace:first.workspace,entities,members:first.members,cursor:first.event_cursor});
      history.replaceState(null,'','#/workspaces/'+current.workspace+'/documents/'+current.id);S.renderNav();S.renderBar();
    }catch(error){if(valid())W.error(error);}finally{if(S.hydrating===ref)S.hydrating=null;}
  };
  S.render=()=>{S.renderRail();S.renderNav();S.renderBar();S.renderContext();S.sync();A.statusRefresh();};
  S.openPanel=kind=>{S.closeMobileNav();S.panel=S.panel===kind?null:kind;S.focus=false;S.sync();S.renderContext();};
  S.renderContext=async()=>{
    const kind=S.panel;context.replaceChildren();if(!kind)return;
    const header=W.el('header','g-context-head');header.append(W.el('h2','',kind==='ai'?'ChatGPT':kind==='activity'?'Workspace activity':'Page details'));const close=button('','x',()=>{S.panel=null;S.sync();});close.setAttribute('aria-label','Close context panel');header.append(close);context.append(header);
    if(kind==='ai'){if(S.screen==='note'&&A.note)window.GlyphDiary?.sidebar(context);else{context.append(W.el('p','','Open a note to write with ChatGPT, or use the workspace assistant.'));if(S.area==='workspace'&&W.workspace)context.append(button('Workspace assistant','sparkles',()=>S.navigate('assistant')));else context.append(button('Connect ChatGPT','sparkles',()=>window.GlyphChatGPT.open()));}return;}
    if(kind==='details'){for(const [label,value] of [['Page',title()],['Location',S.area==='personal'?'Personal Notes':W.workspace?.title||'Workspaces'],['Access',S.area==='personal'?'Only you':W.workspace?.role||'Member'],['Last saved',S.screen!=='planner'&&A.note?.updated?new Date(A.note.updated*(doc()?1:1000)).toLocaleString():'—']]){const row=W.el('div','g-detail');row.append(W.el('small','',label),W.el('span','',value));context.append(row);}if(A.note&&S.screen==='note')context.append(button('Page outline','page',A.outline),button('More page details','settings',A.info));return;}
    if(!W.workspace)return;
    try{const id=W.workspace.id,result=await W.request(W.path('events')+'?cursor=0');if(S.panel!==kind||id!==W.workspace?.id)return;
      const events=result.events||[];for(const item of events.slice(-8).reverse()){const row=W.el('div','g-event');row.append(W.el('span','g-avatar',(item.actor||item.username||'G')[0].toUpperCase()));const text=W.el('div','',(item.actor||item.username||'Someone')+' · '+(item.action||item.type||'updated workspace'));text.append(W.el('small','',item.created?new Date(item.created).toLocaleString():''));row.append(text);context.append(row);}if(!events.length)context.append(W.el('p','g-muted','New workspace activity will appear here.'));
      context.append(W.el('h3','','Members'));for(const member of W.members){const row=W.el('div','g-member');row.append(W.el('span','g-avatar',member.username[0].toUpperCase()),W.el('span','',member.username));context.append(row);}context.append(button('Open team chat','chat',()=>S.navigate('chat')));
    }catch(e){context.append(W.el('p','g-status-error',e.message));}
  };
  S.workspaceSearch=()=>!W.workspace?W.error(Error('Create or join a workspace before searching.')):W.modal('Search workspace',host=>{const input=W.field(host,'Search this workspace'),results=W.el('div');host.append(results);let timer,version=0;input.oninput=()=>{clearTimeout(timer);const current=++version;timer=setTimeout(async()=>{try{const found=await W.request(W.path('search')+'?q='+encodeURIComponent(input.value));if(current!==version||!results.isConnected)return;results.replaceChildren();for(const item of found.results)results.append(W.button(item.title+' · '+item.kind,async()=>{W.modalClose();await W.openEntity(item.id);S.render();},'ws-result'));}catch(e){W.error(e);}},250);};});
  S.newWorkspacePage=()=>W.modal('New workspace page',host=>{for(const [label,action] of [['Document',W.documentForm],['Project',W.projectForm],['Task list',W.listForm],['Custom tracker',()=>W.trackerForm()]])host.append(W.button(label,()=>{W.modalClose();action();},'ws-result'));});
  S.pageActions=()=>{S.closeMobileNav();W.modal('Page actions',host=>{
    host.closest('form').classList.add('g-page-actions');
    const add=(label,name,action)=>host.append(button(label,name,()=>{W.modalClose();return action();},'g-nav-button'));
    if(S.screen!=='workspace'&&S.screen!=='planner'&&A.note){
      if(S.area==='personal'&&!A.localFile)add('Rename, move or delete this note','page',()=>A.menu(A.ref));
      if(A.editable)add(A.mode==='draw'?'Write on this page':'Draw on this page',A.mode==='draw'?'write':'draw',()=>A.modeSet(A.mode==='draw'?'insert':'draw'));
      add('Try the ink effect','sparkles',()=>window.GlyphDiary?.preview());
    }
    add('ChatGPT sidebar','sparkles',()=>S.openPanel('ai'));
    add(S.focus?'Leave focus mode':'Focus mode','focus',()=>{S.focus=!S.focus;S.sync();S.renderBar();});
    add('Page details','panel',()=>S.openPanel('details'));
    if(S.area==='workspace')add('Workspace activity','activity',()=>S.openPanel('activity'));
  });};
  S.quickHelp=()=>W.modal('A quick guide',host=>{
    host.classList.add('g-quick-guide');
    for(const [heading,copy] of [['1. Make a note','Tap Notes, then New note. Give it a name and start writing.'],['2. Write or draw','Write is for words. Draw is for sketches. Format changes how your words look.'],['3. Ask ChatGPT','Connect your account in Settings. Turn ChatGPT on in a note, write a question and press Enter.'],['4. Find your work','Notes are private. Workspaces are shared with your team. Your changes save as you write.']]){const step=W.el('section');step.append(W.el('h3','',heading),W.el('p','',copy));host.append(step);}
    host.append(button('Open the full guide','book',()=>{W.modalClose();A.help();},'g-button g-outline'));
  });
  function renderEmptyNoteSettings(host) {
    const section = W.el('section', 'g-cleanup-settings');
    const heading = W.el('h4', '', 'Blank untitled notes');
    const description = W.el('p', '', 'Unused blank notes move to Trash when the time you choose has passed. This also applies to existing blank drafts.');
    const toggleLabel = W.el('label', 'g-cleanup-toggle');
    const toggle = W.el('input');
    toggle.type = 'checkbox';
    toggle.setAttribute('role', 'switch');
    toggleLabel.append(toggle, W.el('span', '', 'Auto-delete blank untitled notes'));

    const duration = W.el('div', 'g-cleanup-duration');
    const label = W.el('label', '', 'Keep for');
    const amount = W.el('input');
    amount.id = 'gCleanupAmount'; amount.type = 'number'; amount.min = '1'; amount.step = '1';
    label.htmlFor = amount.id;
    const unit = W.el('select');
    unit.setAttribute('aria-label', 'Time unit');
    for (const [name, minutes] of [['Minutes', 1], ['Hours', 60], ['Days', 1440]]) {
      const option = W.el('option', '', name);
      option.value = String(minutes);
      unit.append(option);
    }
    duration.append(label, amount, unit);
    const actions = W.el('div', 'g-cleanup-actions');
    const save = W.el('button', 'g-button g-outline', 'Save changes');
    save.type = 'button';
    const status = W.el('span', 'g-muted', 'Loading settings…');
    status.setAttribute('role', 'status');
    actions.append(save, status);
    section.append(heading, description, toggleLabel, duration, actions);
    host.append(section);

    const path = '/api/settings/empty-notes';
    let saved, busy = true;
    const minutes = () => amount.valueAsNumber * Number(unit.value);
    const valid = () => amount.validity.valid && Number.isSafeInteger(minutes()) && minutes() > 0;
    const dirty = () => saved && (saved.enabled !== toggle.checked || saved.retention_minutes !== minutes());
    function refresh() {
      for (const field of [toggle, amount, unit]) field.disabled = busy || !saved;
      save.disabled = busy || (!!saved && (!dirty() || !valid()));
      save.textContent = saved || busy ? 'Save changes' : 'Retry';
    }
    function showSaved(value) {
      saved = value;
      toggle.checked = saved.enabled;
      const scale = [1440, 60, 1].find(n => saved.retention_minutes % n === 0);
      unit.value = String(scale);
      amount.value = String(saved.retention_minutes / scale);
    }
    async function load() {
      busy = true; status.textContent = 'Loading settings…'; refresh();
      try { showSaved(await A.api('GET', path)); status.textContent = ''; }
      catch { status.textContent = 'Could not load settings.'; }
      finally { busy = false; refresh(); }
    }
    function edited() {
      status.textContent = !valid() ? 'Enter a positive whole number.' : dirty() ? 'Unsaved changes' : '';
      refresh();
    }
    toggle.onchange = edited; amount.oninput = edited; unit.onchange = edited;
    amount.onkeydown = event => { if (event.key === 'Enter') { event.preventDefault(); save.click(); } };
    save.onclick = async () => {
      if (!saved) return load();
      if (busy || !valid() || !dirty()) return;
      busy = true; refresh(); status.textContent = 'Saving…';
      try {
        saved = await A.api('POST', path, {enabled:toggle.checked, retention_minutes:minutes(), previous:saved});
        status.textContent = 'Saved';
      } catch (error) {
        if (error.status === 409 && error.payload?.current) {
          showSaved(error.payload.current);
          status.textContent = 'Settings changed on another device. Review the latest values.';
        } else status.textContent = error.payload?.error || 'Could not save. Try again.';
      } finally { busy = false; refresh(); }
    };
    load();
  }

  S.accountMenu=()=>W.modal('Settings',host=>{
    const form=host.closest('form');form.classList.add('g-settings');
    const sidebar=W.el('nav','g-settings-nav');sidebar.setAttribute('aria-label','Settings sections');const content=W.el('section','g-settings-content');host.append(sidebar,content);
    const profile=W.el('div','g-settings-profile');profile.append(W.el('span','g-avatar',(A.user||'G')[0].toUpperCase()),W.el('strong','',A.user||'Glyph'),W.el('small','','Your Glyph account'));sidebar.append(profile);
    const run=action=>async()=>{W.modalClose();await action();};
    const personal=action=>async()=>{if(S.area!=='personal'||S.screen==='planner')await S.switchArea('personal');await action();};
    const row=(name,description,iconName,action,actionLabel='Open')=>{const entry=mobile.matches?button('',null,run(action),'g-setting-row g-setting-link'):W.el('div','g-setting-row'),copy=W.el('div','g-setting-copy');copy.append(W.el('strong','',name),W.el('p','',description));entry.append(icon(iconName),copy,mobile.matches?W.el('span','g-setting-action',actionLabel+' ›'):button(actionLabel,null,run(action),'g-button g-outline'));content.append(entry);};
    const pages={
      appearance:['Appearance','Make room for your way of working.',()=>{
        const themes=W.el('div','g-theme-options');themes.setAttribute('role','group');themes.setAttribute('aria-label','Color theme');
        for(const value of ['light','dark']){const choice=button('',null,()=>{A.themeSet(value);show('appearance');},'g-theme-choice');choice.dataset.themePreview=value;choice.setAttribute('aria-label',value==='light'?'Light theme':'Dark theme');choice.setAttribute('aria-pressed',String(A.theme===value));const preview=W.el('span','g-theme-preview');preview.append(W.el('i'),W.el('i'),W.el('i'));choice.append(preview,W.el('strong','',value==='light'?'Light':'Dark'));themes.append(choice);}content.append(themes,W.el('p','g-muted','Your theme is saved on this device.'));
      }],
      chatgpt:['AI & connections','A little help, right where you write.',()=>{row('ChatGPT','Connect ChatGPT or manage access to your account.','sparkles',()=>window.GlyphChatGPT.open(),'Manage');row('Codex','Connect Codex and write with the existing Glyph integration.','code',()=>window.openCodexPanel(),'Open');row('Follow-up checks','Review scheduled research and status checks across your pages.','activity',()=>window.GlyphDiary.manageChecks(),'Review');content.append(W.el('p','g-settings-note','Turn ChatGPT on for any note using the sparkle button beside Format. Your note history stays separate.'));}],
      notifications:['Notifications','Updates that matter to you.',()=>window.GlyphNotifications.settings(content)],
      notes:['Personal notes','Your writing, connections, and starting points.',()=>{row('Template library','Start a personal page from a reusable template.','page',personal(A.newNote),'Browse');row('Friends & projects','Open your shared personal projects and the people in them.','chat',personal(A.friends),'Open');row('Graph view','Explore links between your personal notes.','activity',personal(A.graph),'Open');}],
      workspaces:['Workspaces','Your personal pages and team work have their own space.',()=>{row('Create a workspace','Start a shared home for your team, pages, and projects.','layers',W.newWorkspace,'Create');row('Join a workspace','Use an invitation code from someone on your team.','inbox',W.joinWorkspace,'Join');if(W.workspace)row('Members & settings','Manage '+W.workspace.title+' and its members.','settings',()=>S.navigate('settings'),'Open');}],
      data:['Files, import & trash','Manage your personal notes and deleted pages.',()=>{renderEmptyNoteSettings(content);row('Open a local file','Open a file from your device in the personal editor.','page',personal(A.file),'Browse');if(A.localFile)row('Sync to Glyph','Copy your open local file into a new personal note.','page',personal(A.syncFile),'Copy');row('Import from Google Keep','Bring in your notes from a Google Keep export.','folder',personal(A.keepImport),'Import');row('Import from Apple Notes','Paste a note copied from Apple Notes.','page',personal(A.appleImport),'Import');row('Export vault (.zip)','Download all your personal notes and sketches as one archive.','book',A.export,'Export');row('Trash','Review and restore deleted personal notes.','trash',personal(A.trash),'Open');}],
      support:['Help & privacy','Find answers and control your preferences.',()=>{row('How to use Glyph','A short guide to writing, drawing and asking ChatGPT.','book',mobile.matches?S.quickHelp:A.help,'Read');row('Privacy & terms','Read how Glyph handles your data and the terms of use.','page',()=>window.open('/legal','_blank','noopener'),'Read');row('Contact','Get in touch with the Glyph team.','chat',()=>window.open('/contact','_blank','noopener'),'Open');row('Cookie preferences','Choose your cookie and privacy preferences.','settings',()=>window.openGlyphCookiePreferences(),'Manage');}],
      account:['Account','Manage your session and your Glyph data.',()=>{row('Sign out','End your Glyph session on this device.','logout',A.logout,'Sign out');row(A.sharedAccount?'Delete Glyph data':'Delete account',A.sharedAccount?'Review the existing confirmation before deleting your Glyph notes.':'Review the existing confirmation before deleting your account.','trash',A.deleteAccount,'Review');content.lastElementChild.classList.add('g-setting-danger');}]
    };
    const overview=()=>{sidebar.hidden=false;content.hidden=true;form.dataset.phoneSettings='overview';};
    const show=key=>{content.replaceChildren();sidebar.hidden=mobile.matches;content.hidden=false;form.dataset.phoneSettings='section';const [name,description,build]=pages[key];if(mobile.matches)content.append(button('All settings','back',overview,'g-button g-settings-back'));content.append(W.el('h3','',name),W.el('p','g-settings-intro',description));for(const node of sidebar.querySelectorAll('button'))node.setAttribute('aria-current',node.dataset.section===key?'page':'false');build();};
    const sections=[['appearance','Appearance','sun','Light or dark. Your choice.'],['notifications','Notifications','bell','Mentions, tasks and team updates.'],['chatgpt','ChatGPT & connections','sparkles','Connect ChatGPT and manage follow-ups.'],['notes','My notes','book','Templates, sharing and linked notes.'],['workspaces','Workspaces','layers','Create or join a team.'],['data','Files, import & trash','folder','Open, import, export or restore notes.'],['support','Help & privacy','chat','Learn the basics and get help.'],['account','Your account','settings','Sign out and manage your account.']];
    for(const [key,name,iconName,description] of sections){const tab=button('',iconName,()=>show(key),'g-nav-button');tab.dataset.section=key;const copy=W.el('span','g-settings-category');copy.append(W.el('strong','',name));if(mobile.matches)copy.append(W.el('small','',description));tab.append(copy);if(mobile.matches)tab.append(W.el('span','g-settings-chevron','›'));sidebar.append(tab);}
    if(mobile.matches){form.querySelector('.ws-modal-head button').textContent='Done';overview();}else show('appearance');
  });
  const oldRender=W.render,oldOpen=W.open,oldClose=W.close,oldNavigate=W.navigate,oldEntity=W.openEntity;
  W.navigate=(section,selected='')=>{if(section==='planner')return window.GlyphPlanner.open();S.area='workspace';S.screen='workspace';W.root.hidden=false;oldNavigate(section,selected);S.closeMobileNav();if(W.workspace)history.replaceState(null,'','#/workspaces/'+W.workspace.id+'/'+section+(selected?'/'+encodeURIComponent(selected):''));};
  W.openEntity=async id=>{if(!await A.flush())throw Error('Save or resolve your current page before opening another item.');await oldEntity(id);};
  W.render=()=>{oldRender();if(!W.root.hidden){S.area='workspace';S.screen='workspace';S.render();}};
  W.open=async id=>{window.GlyphDiary?.detach();await oldOpen(id);S.area='workspace';S.screen='workspace';S.closeMobileNav();S.render();};
  W.close=()=>{oldClose();S.screen='note';S.noteRendered();};
  const oldDocument=W.openDocument;W.openDocument=async item=>{await oldDocument(item);S.area='workspace';S.screen='note';S.noteRendered();};
  const oldRefresh=W.refresh;W.refresh=async repaint=>{await oldRefresh(repaint);if(S.area==='workspace'&&S.screen==='note')S.renderNav();};
  // The blue rail is the area switcher; remove the former duplicate launcher.
  W.mountLauncher=()=>{};document.getElementById('glyphWorkspacesLauncher')?.remove();
  // Retain the existing note actions, imports and account dialogs, with an obvious phone exit.
  const legacyScrim=document.getElementById('modalScrim');
  S.adaptLegacyModal=()=>{if(!mobile.matches)return;const heading=legacyScrim?.querySelector('.modal > h2');if(!heading)return;const modal=heading.parentElement,header=W.el('div','g-legacy-modal-head');heading.before(header);heading.id='gLegacyTitle';header.append(heading,button('Close',null,A.closeModal));modal.setAttribute('role','dialog');modal.setAttribute('aria-modal','true');modal.setAttribute('aria-labelledby',heading.id);for(const row of modal.querySelectorAll('.pick-list li')){row.setAttribute('role','button');row.tabIndex=0;row.addEventListener('keydown',event=>{if(event.target===row&&(event.key==='Enter'||event.key===' ')){event.preventDefault();row.click();}});}};
  if(legacyScrim)new MutationObserver(S.adaptLegacyModal).observe(legacyScrim,{childList:true});
  mobile.addEventListener('change',()=>{if(!mobile.matches&&S.screen==='notes')S.screen='note';S.nav=!mobile.matches;if(S.area==='workspace'&&S.screen==='workspace')W.render();else S.render();S.formatVisibility();});
  document.addEventListener('keydown',event=>{if(event.key!=='Escape'||W.modalOpen||document.querySelector('#modalScrim:not([hidden]),#paletteDropdown:not([hidden])'))return;if(mobile.matches&&S.nav&&S.screen!=='notes'){event.preventDefault();event.stopPropagation();S.setNav(false,true);return;}if(S.panel||S.focus){S.panel=null;S.focus=false;S.sync();}});
  document.addEventListener('focusin',event=>{if(event.target.closest('#blockEditor'))S.syncStyle();});
  S.noteRendered();
})();
