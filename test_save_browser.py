"""Revision/save regressions in Chromium, against a throwaway server only.
Requires Playwright + Chromium in the test environment (no app dependency).
"""
import asyncio
import os
import tempfile
from playwright.async_api import async_playwright
from test_share import start_server


async def run(port):
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True, executable_path=os.environ.get('GLYPH_TEST_CHROME'), args=['--no-sandbox'])
        ctx = await browser.new_context()
        base = f'http://127.0.0.1:{port}'
        async def api(method, path, data=None):
            resp = await ctx.request.fetch(base + path, method=method, data=data)
            assert resp.ok, (resp.status, await resp.text())
            return await resp.json()
        await api('POST', '/api/auth/signup', {'username': 'owner', 'password': 'test-password-long'})
        note = await api('PUT', '/api/notes/race', {'title': 'Race', 'body': 'initial'})
        await api('PUT', '/api/notes/other', {'title': 'Other', 'body': 'other'})
        page = await ctx.new_page()
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.on('dialog', lambda d: d.dismiss())
        await page.goto(base)
        await page.wait_for_function('typeof ME !== "undefined" && ME === "owner" && !!active')
        await page.evaluate('openNote("race")')
        await page.evaluate('active.body = "normal save"; scheduleSave(); saveNow()')
        current = await api('GET', '/api/notes/race')
        assert current['body'] == 'normal save' and current['revision'] != note['revision']
        print('ok normal save carries loaded revision')

        # Pause the PUT before it reaches the server, then edit during the request.
        reached, release = asyncio.Event(), asyncio.Event()
        async def hold(route):
            if route.request.method == 'PUT':
                reached.set(); await release.wait()
            await route.continue_()
        await page.route('**/api/notes/race', hold)
        task = asyncio.create_task(page.evaluate('active.body="first"; scheduleSave(); saveNow()'))
        await reached.wait()
        await page.evaluate('active.body="second"; scheduleSave()')
        release.set(); await task
        await page.unroute('**/api/notes/race', hold)
        await page.evaluate('saveNow()')
        assert (await api('GET', '/api/notes/race'))['body'] == 'second'
        assert await page.evaluate('!lcPending().has("race")')
        print('ok in-flight edits survive and save using the acknowledged revision')

        # Delayed completion must never assign a revision to a different active note.
        reached.clear(); release.clear()
        await page.route('**/api/notes/race', hold)
        task = asyncio.create_task(page.evaluate('active.body="before navigation"; scheduleSave(); saveNow()'))
        await reached.wait()
        await page.evaluate('openNote("other")')
        other_revision = await page.evaluate('active.revision')
        release.set(); await task
        await page.unroute('**/api/notes/race', hold)
        assert await page.evaluate('active.id') == 'other'
        assert await page.evaluate('active.revision') == other_revision
        assert (await api('GET', '/api/notes/race'))['body'] == 'before navigation'
        print('ok navigating during a save cannot contaminate the next note')

        await page.evaluate('openNote("race")')
        # This request is an independent client, representing a collaborator's save.
        current = await api('GET', '/api/notes/race')
        await api('PUT', '/api/notes/race', {'title': 'Race', 'body': 'remote winner', 'base_revision': current['revision']})
        await page.evaluate('active.body="local loser"; scheduleSave(); saveNow()')
        assert (await api('GET', '/api/notes/race'))['body'] == 'remote winner'
        assert await page.evaluate('active.body === "local loser" && !!active.saveConflict && online')
        await page.evaluate('openNote("other");')
        await page.evaluate('openNote("race")')
        assert await page.evaluate('active.body === "local loser" && !!active.saveConflict')
        await page.evaluate('syncPending()')
        assert (await api('GET', '/api/notes/race'))['body'] == 'remote winner'
        print('ok rejected owner save stays local, is not marked offline, and cannot auto-retry')

        # Explicitly take the server copy; full local body survives in recovery storage.
        await page.evaluate('window.confirm = () => true; handleShareConflict(active.saveConflict.note)')
        assert await page.evaluate('active.body === "remote winner" && !lcPending().has("race")')
        assert await page.evaluate('LC.get("glyph:owner:conflict:race").body') == 'local loser'
        print('ok accepting server copy clears pending and retains a recovery copy')

        # Offline queued work must use its original revision after a reload/reconnect.
        await ctx.set_offline(True)
        await page.evaluate('active.body="offline local"; scheduleSave(); saveNow()')
        assert await page.evaluate('lcPending().has("race")')
        await ctx.set_offline(False)
        current = await api('GET', '/api/notes/race')
        await api('PUT', '/api/notes/race', {'title': 'Race', 'body': 'remote while offline', 'base_revision': current['revision']})
        await page.evaluate('window.confirm = () => false; syncPending()')
        assert (await api('GET', '/api/notes/race'))['body'] == 'remote while offline'
        assert await page.evaluate('active.body === "offline local" && !!active.saveConflict')
        await page.reload()
        await page.wait_for_function('typeof active !== "undefined" && active && active.id === "race"')
        assert await page.evaluate('active.body === "offline local" && !!active.saveConflict')
        print('ok stale offline replay conflicts and local work survives reload')

        # Explicit overwrite re-bases, unlike automatic replay.
        await page.evaluate('''let choices = [false, true]; window.confirm = () => choices.shift();
            handleShareConflict(active.saveConflict.note);''')
        await page.evaluate('saveNow()')
        assert (await api('GET', '/api/notes/race'))['body'] == 'offline local'
        print('ok explicit overwrite uses the conflict revision')

        # Existing-note metadata operations also carry revisions.
        await page.evaluate('openNote("other")')
        await page.evaluate('togglePinById("race")')
        assert (await api('GET', '/api/notes/race'))['pinned']
        await page.evaluate('setNoteIcon("race", "X")')
        assert (await api('GET', '/api/notes/race'))['icon'] == 'X'
        await page.evaluate('reparentNote("race", "other")')
        assert (await api('GET', '/api/notes/race'))['parent'] == 'other'
        print('ok pin, icon and move preserve revision checks')
        # Polling must not adopt a revision for text still displayed in a focused editor.
        await page.evaluate('openNote("race")')
        old_revision = await page.evaluate('active.revision')
        current = await api('GET', '/api/notes/race')
        await api('PUT', '/api/notes/race', {'title': 'Race', 'body': 'poll remote', 'base_revision': current['revision']})
        await page.evaluate('''() => {
            if (!$("#blockEditor")) { const host = document.createElement("div"); host.id="blockEditor";
              const input=document.createElement("input"); host.append(input); document.body.append(host); }
            const el=$("#blockEditor").querySelector("[contenteditable],input,textarea"); el.focus();
            lastTyped=0; lastInked=0;
        }''')
        await page.evaluate('pollActiveNote()')
        assert await page.evaluate('active.revision') == old_revision
        await page.evaluate('document.activeElement.blur(); pollActiveNote()')
        assert await page.evaluate('active.body') == 'poll remote'
        print('ok polling keeps displayed content paired with its revision')

        # Shared-editor saves go through the same client pipeline without owner caches.
        code = (await api('POST', '/api/notes/race/share'))['code']
        guest = await browser.new_context()
        await guest.request.post(base + '/api/auth/signup', data={'username':'editor','password':'test-password-long'})
        await guest.request.post(base + '/api/shared/join', data={'code':code})
        gp = await guest.new_page()
        gp.on('dialog', lambda d: d.dismiss())
        gp.on('pageerror', lambda e: errors.append(str(e)))
        await gp.goto(base)
        await gp.wait_for_function('typeof ME !== "undefined" && ME === "editor" && !!active')
        await gp.evaluate('openNote("@owner/race")')
        await gp.evaluate('active.body="shared edit"; scheduleSave(); saveNow()')
        assert (await api('GET', '/api/notes/race'))['body'] == 'shared edit'
        assert await gp.evaluate('!lcLoadNote("race") && !lcPending().has("race")')
        current = await api('GET', '/api/notes/race')
        await api('PUT', '/api/notes/race', {'title':'Race','body':'owner wins','base_revision':current['revision']})
        await gp.evaluate('active.body="stale shared edit"; scheduleSave(); saveNow()')
        assert await gp.evaluate('!!active.saveConflict && active.body === "stale shared edit"')
        assert (await api('GET', '/api/notes/race'))['body'] == 'owner wins'
        print('ok shared client saves and conflicts without polluting owner offline storage')
        assert not errors, errors
        print('ok no browser JavaScript errors')
        await browser.close()


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='glyph-browser-') as tmp:
        proc, port = start_server(tmp)
        try:
            asyncio.run(run(port))
        finally:
            proc.terminate(); proc.wait(timeout=10)
