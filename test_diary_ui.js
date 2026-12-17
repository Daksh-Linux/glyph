#!/usr/bin/env node
// Run the actual diary orchestration and animation lifecycle with synthetic notes.
// No browser, provider, account files, or live app requests are used.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, 'glyph_diary.js'), 'utf8');
const start = source.indexOf('  function restore(job)');
const end = source.indexOf('  D.manageChecks=');
assert.ok(start >= 0 && end > start, 'Load the real restore/detach/dissolve/reveal/ask functions');
const orchestration = source.slice(start, end);
const connection = {model: 'fixture', profile_id: 'fixture', generation: 'fixture'};
const answer = () => ({answer: 'A complete fixture answer', sources: []});

function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return {promise, resolve, reject};
}

function element(text = '') {
  const classes = new Set();
  return {
    textContent: text, children: [], contentEditable: 'true', isConnected: true, style: {},
    classList: {add: name => classes.add(name), remove: name => classes.delete(name)},
    replaceChildren(...children) { this.children = children; this.textContent = ''; },
    append(child) { this.children.push(child); },
    removeAttribute(name) { if (name === 'contenteditable') this.contentEditable = 'inherit'; },
    animate() { return {cancel() { this.cancelled = true; }}; },
  };
}

function harness() {
  const original = {key: 'alice\0personal\0same-id', ref: 'same-id', scope: 'personal', note_id: 'same-id'};
  const destination = {key: 'alice\0workspace-fixture\0same-id', ref: '@workspace_fixture/same-id', scope: 'workspace-fixture', note_id: 'same-id'};
  const pages = new Map([
    [original.key, {block: {id: 'block', text: '@ChatGPT Original question'}, entries: []}],
    [destination.key, {block: {id: 'block', text: 'Unrelated workspace content'}, entries: []}],
  ]);
  let active = original;
  const nodes = new Map([...pages].map(([key, page]) => [key, element(page.block.text)]));
  const calls = {requests: [], replacements: [], renders: 0, lookups: 0, errors: []};
  const requestStarted = deferred(), lookupStarted = deferred();
  const controls = {flush: async () => true, lookup: async () => connection, provider: async () => answer()};
  const D = {job: null, paintMeta() {}, connection: async () => {
    calls.lookups++; lookupStarted.resolve(); return controls.lookup();
  }};
  const A = {
    editable: true,
    flush: () => controls.flush(),
    block: id => pages.get(active.key).block.id === id ? pages.get(active.key).block : undefined,
    closePopups() {},
    renderBlocks() {
      calls.renders++;
      nodes.get(active.key).isConnected = false;
      nodes.set(active.key, element(pages.get(active.key).block.text));
    },
    replacePrompt(ref, blockId, expected, text) {
      calls.replacements.push({ref, active: active.key});
      const page = pages.get(active.key);
      if (ref !== active.ref || page.block.id !== blockId || page.block.text !== expected) return [];
      page.block.text = text; this.renderBlocks(); return ['answer-block'];
    },
  };
  vm.runInNewContext(orchestration, {
    A, D, S: {panel: null}, W: {error: error => calls.errors.push(error.message)},
    identity: () => active, current: () => pages.get(active.key), matches: id => active.key === id.key,
    reduced: () => false, el: (tag, cls, text) => element(text),
    request: async (url, method, data) => { calls.requests.push({url, method, data}); requestStarted.resolve(); return controls.provider(); },
    clearTimeout() {}, cancelAnimationFrame() {}, NodeFilter: {SHOW_TEXT: 4},
    document: {createTextNode: text => element(text), querySelector: () => null, getElementById: () => null},
  }, {filename: 'glyph_diary.js'});
  return {
    D, controls, calls, original, destination, requestStarted, lookupStarted,
    page: id => pages.get((id || active).key), node: () => nodes.get(active.key),
    ask: () => D.ask(pages.get(active.key).block, nodes.get(active.key)),
    edit(text) { pages.get(active.key).block.text = text; nodes.get(active.key).textContent = text; },
    navigate() { nodes.get(active.key).isConnected = false; active = destination; },
  };
}

let passed = 0;
async function check(name, run) {
  await run(); passed++; console.log('  ok  ' + name);
}

(async () => {
  await check('completed answer replaces only its saved question', async () => {
    const h = harness(), response = deferred(); h.controls.provider = () => response.promise;
    const running = h.ask(); await h.requestStarted.promise;
    assert.equal(h.node().contentEditable, 'false', 'The question dissolves while inference is pending');
    assert.equal(h.page().block.text, '@ChatGPT Original question', 'Animation must not become saved text');
    assert.equal(h.calls.requests[0].data.message, 'Original question');
    response.resolve(answer()); await running;
    assert.equal(h.page().block.text, answer().answer);
    assert.equal(h.page().entries.length, 1);
    assert.equal(h.node().contentEditable, 'true');
    assert.equal(h.calls.replacements.length, 1);
    assert.equal(h.D.job, null);
  });

  for (const stage of ['flush', 'lookup']) {
    await check('prompt edited during ' + stage + ' remains editable and is not sent', async () => {
      const h = harness(), wait = deferred(); h.controls[stage] = () => wait.promise;
      const running = h.ask();
      if (stage === 'lookup') await h.lookupStarted.promise;
      h.edit('Question edited before inference'); wait.resolve(stage === 'flush' ? true : connection); await running;
      assert.equal(h.calls.requests.length, 0);
      assert.equal(h.calls.replacements.length, 0);
      assert.equal(h.page().block.text, 'Question edited before inference');
      assert.equal(h.node().textContent, 'Question edited before inference');
      assert.equal(h.node().contentEditable, 'true');
      assert.match(h.page().error, /question changed/i);
      assert.equal(h.D.job, null);
    });
  }

  await check('model edit during a pending answer restores current text and retains reply in history', async () => {
    const h = harness(), response = deferred(); h.controls.provider = () => response.promise;
    const running = h.ask(); await h.requestStarted.promise;
    h.edit('A later edit must win'); response.resolve(answer()); await running;
    assert.equal(h.page().block.text, 'A later edit must win');
    assert.equal(h.node().textContent, 'A later edit must win');
    assert.equal(h.node().contentEditable, 'true');
    assert.equal(h.calls.renders, 1, 'A rejected replacement must restore the canonical editor');
    assert.equal(h.page().entries[0].answer, answer().answer);
    assert.match(h.calls.errors[0], /page changed/i);
    assert.equal(h.D.job, null);
  });

  for (const detach of [false, true]) {
    await check('pending response cannot enter another area' + (detach ? ' after detach' : ' with identity guard'), async () => {
      const h = harness(), response = deferred(); h.controls.provider = () => response.promise;
      const running = h.ask(); await h.requestStarted.promise;
      if (detach) {
        h.D.detach();
        assert.equal(h.node().textContent, '@ChatGPT Original question');
        assert.equal(h.node().contentEditable, 'true');
      }
      h.navigate(); response.resolve(answer()); await running;
      assert.equal(h.calls.replacements.length, 0, 'Never even attempt insertion against another note');
      assert.equal(h.page().block.text, 'Unrelated workspace content');
      assert.equal(h.page().entries.length, 0);
      assert.equal(h.page(h.original).block.text, '@ChatGPT Original question');
      assert.equal(h.page(h.original).entries[0].answer, answer().answer);
      assert.equal(h.D.job, null);
    });
  }

  await check('navigation during account lookup does not send the old question', async () => {
    const h = harness(), lookup = deferred(); h.controls.lookup = () => lookup.promise;
    const running = h.ask(); await h.lookupStarted.promise;
    h.D.detach(); h.navigate(); lookup.resolve(connection); await running;
    assert.equal(h.calls.requests.length, 0);
    assert.equal(h.calls.replacements.length, 0);
    assert.equal(h.page().block.text, 'Unrelated workspace content');
    assert.equal(h.D.job, null);
  });

  await check('provider failure restores the saved question without recording a fake answer', async () => {
    const h = harness(); h.controls.provider = async () => { throw Error('Fixture provider failed'); };
    await h.ask();
    assert.equal(h.page().block.text, '@ChatGPT Original question');
    assert.equal(h.node().textContent, '@ChatGPT Original question');
    assert.equal(h.node().contentEditable, 'true');
    assert.equal(h.calls.replacements.length, 0);
    assert.equal(h.page().entries.length, 0);
    assert.match(h.page().error, /provider failed/i);
    assert.equal(h.D.job, null);
  });

  await check('failed save blocks account lookup and inference', async () => {
    const h = harness(); h.controls.flush = async () => false; await h.ask();
    assert.equal(h.calls.lookups, 0);
    assert.equal(h.calls.requests.length, 0);
    assert.equal(h.page().block.text, '@ChatGPT Original question');
    assert.equal(h.node().contentEditable, 'true');
    assert.equal(h.page().entries.length, 0);
    assert.equal(h.D.job, null);
  });
  console.log('\n' + passed + ' diary UI race checks passed.');
})().catch(error => { console.error(error); process.exitCode = 1; });
