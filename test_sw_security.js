#!/usr/bin/env node
// Execute the real worker in an isolated browser-like VM; no live app requests.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, 'sw.js'), 'utf8');
const origin = 'https://glyph.example.test';
const shell = ['/manifest.json', '/icons/192.png', '/icons/512.png', '/codex.js', '/codex.css', '/cookies.js', '/cookies.css', '/workspaces.js?v=92', '/workspaces.css', '/workspace_views.js?v=92', '/workspace_settings.js?v=92', '/chatgpt.js', '/glyph_shell.css?v=97', '/glyph_app_bridge.js?v=97', '/glyph_shell.js?v=98', '/glyph_team.js?v=92', '/glyph_planner.js?v=92', '/glyph_planner.css?v=92', '/glyph_notifications.js?v=92', '/glyph_diary.js?v=92'];
const cacheName = /const CACHE\s*=\s*["']([^"']+)["']/.exec(source)[1];
let checks = 0;

function response(label, overrides = {}) {
  return {
    label, ok: true, status: 200, redirected: false, type: 'basic',
    ...overrides,
    clone() { return response(this.label, this); },
  };
}

function harness() {
  const handlers = new Map();
  const buckets = new Map();
  const calls = { matches: [], puts: [], opens: [], adds: [], deletes: [], fetches: [], claims: 0, skips: 0, notifications: [], windows: [], openedWindows: [] };
  const key = request => typeof request === 'string' ? new URL(request, origin).href : request.url;
  const bucket = name => {
    if (!buckets.has(name)) buckets.set(name, new Map());
    return buckets.get(name);
  };
  const caches = {
    async open(name) {
      calls.opens.push(name);
      return {
        async addAll(urls) {
          calls.adds.push(...urls);
          for (const url of urls) bucket(name).set(key(url), response('installed:' + url));
        },
        async put(request, value) {
          calls.puts.push(key(request));
          bucket(name).set(key(request), value);
        },
      };
    },
    async match(request) {
      calls.matches.push(key(request));
      for (const entries of buckets.values()) if (entries.has(key(request))) return entries.get(key(request));
      return undefined;
    },
    async keys() { return [...buckets.keys()]; },
    async delete(name) { calls.deletes.push(name); return buckets.delete(name); },
  };
  const state = { network: response('network') };
  const self = {
    registration: {showNotification(title,options){calls.notifications.push({title,options});return Promise.resolve();}},
    location: { origin, href: origin + '/sw.js' },
    addEventListener(name, callback) { handlers.set(name, callback); },
    skipWaiting() { calls.skips++; return Promise.resolve(); },
  };
  const clients = { claim() { calls.claims++; return Promise.resolve(); },matchAll:async()=>calls.windows,openWindow:async url=>calls.openedWindows.push(url) };
  vm.runInNewContext(source, {
    self, caches, clients, URL,
    fetch: async request => {
      calls.fetches.push(key(request));
      if (state.network instanceof Error) throw state.network;
      return state.network;
    },
  }, { filename: 'sw.js' });

  return {
    calls, buckets, state,
    seed(name, url, value = response('cached-private')) { bucket(name).set(key(url), value); },
    async event(name, url, method = 'GET', extra = {}) {
      const waits = [];
      let intercepted = false;
      let promisedResponse;
      handlers.get(name)({
        ...extra,
        request: { url: new URL(url || '/', origin).href, method },
        waitUntil(promise) { waits.push(promise); },
        respondWith(promise) {
          assert.equal(intercepted, false, 'respondWith is called once');
          intercepted = true;
          promisedResponse = promise;
        },
      });
      const result = intercepted ? await promisedResponse : undefined;
      await Promise.all(waits);
      // Worker cache writes may continue in .then callbacks after its response resolves.
      await new Promise(resolve => setImmediate(resolve));
      return { intercepted, result };
    },
  };
}

async function check(label, fn) {
  await fn();
  checks++;
  console.log('  ok  ' + label);
}

(async () => {
  await check('background push shows a private generic alert without fetching account data',async()=>{
    const h=harness();await h.event('push');assert.equal(h.calls.notifications.length,1);
    assert.equal(h.calls.notifications[0].title,'Glyph');assert.match(h.calls.notifications[0].options.body,/Open your inbox/);assert.equal(h.calls.fetches.length,0);
  });
  await check('an alert click focuses the existing page without replacing its draft URL',async()=>{
    const h=harness(),messages=[];let focused=false,closed=false;
    h.calls.windows.push({url:origin+'/#/n/draft',postMessage:value=>messages.push(value),focus:async()=>{focused=true;}});
    await h.event('notificationclick',null,'GET',{notification:{close(){closed=true;}}});
    assert.equal(focused,true);assert.equal(closed,true);assert.equal(messages[0].type,'glyph-open-notifications');assert.equal(h.calls.openedWindows.length,0);
  });
  await check('an alert click opens the inbox when all Glyph pages are closed',async()=>{
    const h=harness();await h.event('notificationclick',null,'GET',{notification:{close(){}}});assert.deepEqual(h.calls.openedWindows,['/#notifications']);
  });
  await check('new worker version invalidates the vulnerable v49 cache', async () => {
    assert.notEqual(cacheName, 'glyph-v49');
  });
  await check('install caches exactly the public PWA shell assets', async () => {
    const h = harness();
    await h.event('install');
    assert.deepEqual(h.calls.adds, shell);
    assert.equal(h.calls.skips, 1);
  });
  await check('fresh install retains versioned editor assets while offline', async () => {
    const h = harness();
    await h.event('install');
    await h.event('activate');
    h.state.network = new Error('offline');
    for (const url of shell.filter(url => url.includes('?v='))) {
      const event = await h.event('fetch', url);
      assert.equal(event.intercepted, true);
      assert.equal(event.result.label, 'installed:' + url);
    }
    assert.deepEqual(h.calls.fetches, []);
  });
  await check('activation removes old private cache entries and keeps the new cache', async () => {
    const h = harness();
    h.seed('glyph-v49', '/users/alice/vault/private.md');
    h.seed('glyph-v48', '/users.json');
    h.seed(cacheName, '/icons/192.png');
    await h.event('activate');
    assert.deepEqual([...h.buckets.keys()], [cacheName]);
    assert.equal(h.calls.claims, 1);
  });

  const excluded = [
    '/users.json', '/shares.json', '/contact_messages.jsonl', '/server.py',
    '/users/alice/vault/private.md', '/users/alice/vault/.glyph/secret.json',
    '/.gitignore', '/unknown', '/icons/unknown.png', '/icons/../users.json',
    '/icons/%2e%2e%2fusers.json', '/api/notes', '/api/file/picture.png',
    '/api/chatgpt/status', '/api/chatgpt/pair/complete', '/users/.glyph-plan/host.json', '/glyph-source.zip',
    '/api/me', '/api/push', '/api/push/state', '/api/push/test', '/api/notifications', '/api/notifications/read', '/api/diary?scope=personal&note_id=private', '/api/diary/ask', '/api/diary/checks', '/users/alice/.diary/history.sqlite3', '/login', '/signup', '/legal', '/contact', '/sw.js',
  ];
  for (const url of excluded) {
    await check('excluded URL bypasses all worker cache access: ' + url, async () => {
      const h = harness();
      h.seed('glyph-v49', url);
      const event = await h.event('fetch', url);
      assert.equal(event.intercepted, false);
      assert.deepEqual(h.calls.matches, []);
      assert.deepEqual(h.calls.puts, []);
      assert.deepEqual(h.calls.fetches, []);
    });
  }
  for (const url of ['https://other.example.test/', 'https://other.example.test/icons/192.png']) {
    await check('cross-origin requests bypass the worker: ' + url, async () => {
      const h = harness();
      h.seed('glyph-v49', url);
      assert.equal((await h.event('fetch', url)).intercepted, false);
      assert.deepEqual(h.calls.matches, []);
      assert.deepEqual(h.calls.fetches, []);
    });
  }
  for (const [method, url] of [['POST', '/'], ['PUT', '/manifest.json'], ['DELETE', '/icons/192.png'], ['HEAD', '/icons/512.png']]) {
    await check('non-GET requests bypass the worker: ' + method + ' ' + url, async () => {
      const h = harness();
      assert.equal((await h.event('fetch', url, method)).intercepted, false);
      assert.deepEqual(h.calls.matches, []);
      assert.deepEqual(h.calls.fetches, []);
    });
  }

  for (const url of shell) {
    await check('public shell cache hit remains available offline: ' + url, async () => {
      const h = harness();
      h.seed(cacheName, url, response('public-shell'));
      h.state.network = new Error('offline');
      const event = await h.event('fetch', url);
      assert.equal(event.intercepted, true);
      assert.equal(event.result.label, 'public-shell');
      assert.deepEqual(h.calls.fetches, []);
    });
    await check('public shell network success is cached: ' + url, async () => {
      const h = harness();
      const event = await h.event('fetch', url);
      assert.equal(event.result.label, 'network');
      assert.deepEqual(h.calls.puts, [origin + url]);
    });
  }
  for (const overrides of [{ ok: false, status: 404 }, { redirected: true }, { type: 'opaque' }]) {
    await check('unsafe shell response is returned without caching: ' + JSON.stringify(overrides), async () => {
      const h = harness();
      h.state.network = response('unsafe', overrides);
      assert.equal((await h.event('fetch', '/manifest.json')).result.label, 'unsafe');
      assert.deepEqual(h.calls.puts, []);
    });
  }
  for (const url of ['/', '/index.html']) {
    await check('app HTML remains network-first and refreshes its offline copy: ' + url, async () => {
      const h = harness();
      h.seed(cacheName, url, response('old-index'));
      assert.equal((await h.event('fetch', url)).result.label, 'network');
      assert.deepEqual(h.calls.puts, [origin + url]);
      assert.deepEqual(h.calls.matches, []);
    });
    await check('app HTML falls back to its cache while offline: ' + url, async () => {
      const h = harness();
      h.seed(cacheName, url, response('offline-index'));
      h.state.network = new Error('offline');
      assert.equal((await h.event('fetch', url)).result.label, 'offline-index');
    });
    await check('login redirect is returned without poisoning HTML cache: ' + url, async () => {
      const h = harness();
      h.seed(cacheName, url, response('old-index'));
      h.state.network = response('login', { redirected: true });
      assert.equal((await h.event('fetch', url)).result.label, 'login');
      assert.deepEqual(h.calls.puts, []);
      assert.deepEqual(h.calls.matches, []);
    });
  }
  console.log('\n' + checks + ' service worker security checks passed.');
})().catch(err => { console.error(err); process.exitCode = 1; });
