/* Public UI adapter. The existing Markdown, revisions, offline queue and ink engine
   remain the only editor and persistence implementation. */
(() => {
  'use strict';
  const A = window.GlyphApp = {
    get user() { return ME; },
    get note() { return active; },
    get notes() { return notes; },
    get noteTree() { return buildTree(notes); },
    isExpanded: id => expanded.has(id),
    toggleExpand: id => toggleExpand(id),
    get pagesFolded() { return !!LC.get('glyph:' + ME + ':pagesFolded'); },
    set pagesFolded(value) { LC.set('glyph:' + ME + ':pagesFolded', !!value); },
    async organizePages(request) {
      if (!await flushEditor()) throw Error('Finish saving the current page before organizing notes.');
      if (lcPending().size) await syncPending();
      if (lcPending().size) throw Error('Sync your pending note edits before organizing pages.');
      let result;
      try { result = await api('POST', '/api/notes/organize', request); }
      catch (error) { throw Error(error.payload?.error || 'Could not reach Glyph. Check your connection and try again.'); }
      const removed = new Set(result.removed);
      const changed = new Set();
      for (const {before, ...update} of result.changed) {
        changed.add(update.id);
        const cached = lcLoadNote(update.id);
        if (cached && cached.revision === before && !lcPending().has(update.id)) {
          lcSaveNote(Object.assign(cached, update));
        }
      }
      for (const id of removed) {
        LC.del('glyph:' + ME + ':n:' + id);
        deletedIds.add(id);
        expanded.delete(id);
      }
      const shell = window.GlyphShell;
      shell.tabs.personal = shell.tabs.personal.filter(tab => !removed.has(tab.ref));
      const removedCurrent = active && !active.owner && removed.has(active.id);
      if (removedCurrent) {
        clearTimeout(saveTimer); saveTimer = null;
        active = null; activeId = null; ++noteNavigation;
        LC.del('glyph:' + ME + ':last');
        history.replaceState(null, '', '#/');
        renderMain(); renderBar(); renderStatus();
      }
      await loadList();
      if (result.reveal) {
        const byId = new Map(notes.map(n => [n.id, n.parent]));
        const seen = new Set();
        for (let id = result.reveal; id && !seen.has(id); id = byId.get(id)) {
          expanded.add(id); seen.add(id);
        }
      }
      if (active && !active.owner && changed.has(active.id)) {
        const current = active;
        // Never adopt a server revision over an edit made while the batch was running.
        const revision = current.revision;
        const fresh = await api('GET', notePath(current.id)).catch(() => null);
        if (fresh && current === active && revision === active.revision && !saveTimer && !lcPending().has(active.id)) {
          Object.assign(active, fresh);
          lcSaveNote(active);
          renderMain(); renderBar();
        }
      }
      if (removedCurrent && !active && !localFile && notes.length && shell.screen === 'note') {
        const next = notes.find(note => !removed.has(note.id));
        if (next) await openNote(next.id).catch(() => {});
      }
      renderList();
    },
    get ref() { return active && activeRef(); },
    get mode() { return mode; },
    get theme() { return currentTheme(); },
    get editable() { return !!active && active.role !== 'viewer' && !localFile; },
    get localFile() { return !!localFile; },
    get sharedAccount() { return SHARED_ACCOUNT; },
    get saveState() { return saveStatus; },
    get online() { return online; },
    icons: ICONS, escape: esc, flush: flushEditor, api,
    open: id => openNote(id),
    clearOpenNote() {
      ++noteNavigation;
      active = null; activeId = null;
      LC.del('glyph:' + ME + ':last');
      history.replaceState(null, '', '#/notes');
      renderMain(); renderBar(); renderList(); renderStatus();
    },
    renderNote: () => renderMain(),
    newNote: () => openNewNoteMenu(),
    blankNote: () => newNote(),
    menu: id => {window.GlyphShell?.closeMobileNav();return openNoteMenu(id);},
    search: () => openPalette(),
    searchField() {
      const host=document.createElement('div');host.id='searchBar';host.className='g-search';
      host.innerHTML=ICONS.search;
      const input=document.createElement('input');input.id='searchBarInput';input.type='search';input.placeholder='Search notes…';input.setAttribute('aria-label','Search notes and commands');input.autocomplete='off';host.append(input);
      input.onfocus=()=>openPalette();
      input.oninput=()=>{renderPaletteResults(input.value);kickFullTextSearch(input.value);};
      input.onkeydown=event=>{if(event.key==='ArrowDown'){event.preventDefault();paletteSel=Math.min(paletteSel+1,paletteFiltered.length-1);paintPaletteSelection();}else if(event.key==='ArrowUp'){event.preventDefault();paletteSel=Math.max(0,paletteSel-1);paintPaletteSelection();}else if(event.key==='Enter'){event.preventDefault();runPaletteItem(paletteSel);}};
      return host;
    },
    themeToggle() { applyTheme(currentTheme() === 'dark' ? 'light' : 'dark'); renderBar(); },
    themeSet(value) { applyTheme(value); renderBar(); },
    modeSet: value => setMode(value === 'draw' ? 'draw' : 'insert'),
    info: () => openNoteInfoModal(),
    outline: () => openOutlineModal(),
    trash: () => openTrashModal(),
    friends: () => openFriendsModal(),
    graph: () => openGraphModal(),
    keepImport: () => openKeepImportModal(),
    appleImport: () => openAppleImportModal(),
    syncFile: () => syncLocalFileToNote(),
    help: () => openHelpModal(),
    deleteAccount: () => openDeleteAccountModal(),
    file: () => openLocalFile(),
    export: () => { location.assign('/api/export.zip'); },
    logout: () => logout(),
    formatItems: KBAR_ITEMS,
    textStyle(value) { if(!this.editable)return;const heading=/^h([123])$/.exec(value),block=currentBlock(),type=heading?'h':value,level=heading?+heading[1]:undefined;if(block?.type===type&&(type!=='h'||block.level===level))return;convertBlockType(block,type,level); },
    currentBlock: () => currentBlock(),
    block: id => blocks.find(b => b.id === id),
    focus: (id, offset) => focusBlock(id, offset),
    renderBlocks: () => renderEditorBlocks(),
    statusRefresh: () => renderStatus(),
    retrySave: () => saveNow(),
    resolveConflict: () => document.getElementById('resolveSaveConflict')?.click(),
    resize: () => scheduleInkResize(),
    addPrompt(text = '') {
      if (!this.editable) return null;
      setMode('insert');
      const b = {id: uid(), type: 'p', text};
      blocks.push(b); syncBody(); renderEditorBlocks(); focusBlock(b.id, text.length);
      return b;
    },
    replacePrompt(ref, id, expected, answer) {
      if (ref !== this.ref || !this.editable) return [];
      const index = blocks.findIndex(b => b.id === id && b.text === expected);
      if (index < 0) return [];
      const replacement = parseBlocks(answer);
      if (!replacement.length) return [];
      blocks.splice(index, 1, ...replacement);
      if (index + replacement.length === blocks.length) blocks.push({id: uid(), type: 'p', text: ''});
      syncBody(); renderEditorBlocks();
      return replacement.map(b => b.id);
    },
    closePopups() { closeSlash(); closeWikiPopup(); },
    closeModal: () => closeModal()
  };
  const localView = renderLocalFileView;
  renderLocalFileView = function () { window.GlyphShell?.noteOpened(); return localView(); };
  const main = renderMain, bar = renderBar, list = renderList, opening = openNote, creating = newNote, status = renderStatus, palette = openPalette;
  newNote = async function (...args) {
    const before = activeRef();
    await creating(...args);
    if (activeRef() !== before) {
      history.replaceState(null, '', '#/n/' + encodeURIComponent(activeRef()));
      window.GlyphShell?.noteOpened();
    }
  };
  renderMain = function () { main(); window.GlyphShell?.noteRendered(); };
  renderBar = function () { if (window.GlyphShell) window.GlyphShell.renderBar(); else bar(); };
  renderList = function () { if (window.GlyphShell) window.GlyphShell.renderNav(); else list(); };
  renderStatus = function () { status(); window.GlyphShell?.finishStatus(); };
  openPalette = function () {
    const shell=window.GlyphShell;
    if(shell?.area==='workspace'){shell.workspaceSearch();return;}
    if(shell)shell.setNav(true);
    palette();
  };
  openNote = async function (id) {
    window.GlyphDiary?.detach();
    const before = activeRef();
    await opening(id);
    const workspaceDoc=window.GlyphWorkspaceEditor?.current();if(workspaceDoc)history.replaceState(null,'','#/workspaces/'+workspaceDoc.workspace+'/documents/'+workspaceDoc.id);
    if(activeRef()!==before||id===activeRef()){
      window.GlyphShell?.noteOpened();
      window.GlyphShell?.closeMobileNav();
    }
    if (activeRef() !== before) window.GlyphShell?.animatePage();
  };
})();
