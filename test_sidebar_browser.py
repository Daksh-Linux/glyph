"""Exercise the personal page tree in Chromium against a disposable Glyph server."""
import asyncio
import os
from pathlib import Path
import shutil
import tempfile
from threading import Thread
from collections import deque

from playwright.async_api import async_playwright, expect
from test_share import start_server


async def check_tree(browser, base, width):
    context = await browser.new_context(viewport={"width": width, "height": 850}, has_touch=width < 600)
    account = await context.request.post(base + "/api/auth/signup", data={
        "username": f"reader{width}", "password": "synthetic-password-long",
    })
    assert account.ok, await account.text()
    for title, parent in [("Study", None), ("Physics", "study"), ("Friction", "physics"), ("Other", None)]:
        response = await context.request.put(base + "/api/notes/" + title.lower(), data={
            "title": title, "parent": parent, "body": title + " contents",
        })
        assert response.ok, await response.text()

    page = await context.new_page()
    await page.goto(base + "/#/n/friction")
    await page.wait_for_function("window.GlyphApp?.ref === 'friction'")
    await page.get_by_role("button", name="Reject optional cookies").click()
    if width < 600:
        await page.locator(".g-phone-top").get_by_role("button", name="Notes", exact=True).click()
    nav = page.locator("#glyphNav")

    def button(name):
        return nav.get_by_role("button", name=name, exact=True)

    await expect(button("Friction")).to_be_visible()
    await expect(button("Collapse Physics")).to_have_attribute("aria-expanded", "true")
    await button("Collapse Physics").click()
    await expect(button("Friction")).to_have_count(0)
    await expect(button("Other")).to_be_visible()
    await page.evaluate("loadList()")
    await expect(button("Expand Physics")).to_have_attribute("aria-expanded", "false")
    await button("Collapse Study").click()
    await expect(button("Physics")).to_have_count(0)
    await expect(button("Expand Study")).to_be_focused()
    await page.keyboard.press("Enter")
    await expect(button("Expand Physics")).to_be_visible()
    await expect(button("Friction")).to_have_count(0)
    await button("Expand Physics").click()
    await expect(button("Friction")).to_be_visible()
    assert await page.evaluate("GlyphApp.ref") == "friction"

    search = nav.get_by_role("searchbox")
    for command, count in [("collapse all folders", 0), ("expand all folders", 1)]:
        await search.fill(command)
        await search.press("Enter")
        await expect(button("Friction")).to_have_count(count)

    await button("Physics").click()
    await page.wait_for_function("GlyphApp.ref === 'physics'")
    if width < 600:
        await page.locator(".g-phone-top").get_by_role("button", name="Notes", exact=True).click()
    await check_selection(page, context, base, width)
    await check_cleanup_settings(page, context, base, width)
    await check_tabs(page, context, base, width)
    await context.close()
    print(f"Passed nested page navigation at {width}px")

async def check_selection(page, context, base, width):
    nav = page.locator("#glyphNav")
    def button(label):
        return nav.get_by_role("button", name=label, exact=True)

    async def pick(*titles):
        await button("Select").click()
        for title in titles:
            await nav.get_by_role("checkbox", name=title, exact=True).check()

    async def submit(action, values=None, confirm=None):
        await button(action).click()
        dialog = page.get_by_role("dialog")
        for field, value in (values or {}).items():
            control = dialog.get_by_label(field, exact=True)
            if field == "Group name":
                await control.fill(value)
            else:
                await control.select_option(value)
        await dialog.get_by_role("button", name=confirm or action, exact=True).click()
        try:
            await expect(dialog).to_have_count(0)
        except AssertionError:
            print(await dialog.inner_text())
            raise

    async def note(note_id):
        response = await context.request.get(base + "/api/notes/" + note_id)
        assert response.ok, await response.text()
        return await response.json()

    fold = button("Your Pages")
    await fold.click()
    await expect(fold).to_have_attribute("aria-expanded", "false")
    await expect(button("Study")).to_have_count(0)
    await page.reload()
    await page.wait_for_function("GlyphApp.ref === 'physics'")
    if width < 600:
        await page.locator(".g-phone-top").get_by_role("button", name="Notes", exact=True).click()
    await expect(fold).to_have_attribute("aria-expanded", "false")
    await fold.click()
    await expect(button("Physics")).to_be_visible()
    await button("Select").click()
    await button("Select visible").click()
    checks = nav.get_by_role("checkbox")
    assert await checks.count() == await nav.locator("input:checked").count()
    await button("Clear").click()
    await expect(nav.locator("input:checked")).to_have_count(0)
    await button("Done").click()
    await pick("Study", "Physics", "Other")
    await submit("Group", {"Group name": "Courses"})
    group_id = (await note("study"))["parent"]
    assert group_id and (await note("other"))["parent"] == group_id
    assert (await note("physics"))["parent"] == "study"
    assert (await note(group_id))["body"].count("<page:") == 2

    await pick("Other")
    await submit("Arrange", {"Placement": "first"})
    assert (await note("other"))["order"] < (await note("study"))["order"]
    await pick("Study", "Other")
    await submit("Pin")
    assert (await note("study"))["pinned"] and (await note("other"))["pinned"]
    await pick("Study", "Other")
    await submit("Unpin")
    await pick("Other")
    await submit("Move", {"Destination": "physics"})
    assert (await note("other"))["parent"] == "physics"
    assert "<page:other>" not in (await note(group_id))["body"]
    assert "<page:other>" in (await note("physics"))["body"]

    await pick("Physics", "Other")
    await button("Trash selected pages").click()
    await page.get_by_role("dialog").get_by_role("button", name="Cancel").click()
    assert (await note("physics"))["parent"] == "study"
    await submit("Trash selected pages", confirm="Move to Trash")
    await expect(button("Friction")).to_be_visible()
    await expect(button("Physics")).to_have_count(0)
    trash = await (await context.request.get(base + "/api/trash")).json()
    trashed = trash if isinstance(trash, list) else trash["notes"]
    assert {"physics", "other"}.issubset({n["id"] for n in trashed})
    await button("Trash").click()
    modal = page.locator("#modalScrim")
    await modal.locator("li").filter(has_text="Physics").get_by_role("button", name="restore").click()
    await expect(modal.locator("li").filter(has_text="Physics")).to_have_count(0)
    await page.keyboard.press("Escape")
    await page.evaluate("openNote('physics')")
    await page.evaluate("() => { active.body = 'Restored physics'; scheduleSave(); return saveNow(); }")
    assert (await note("physics"))["body"] == "Restored physics"
    assert (await note("friction"))["parent"] == "physics"
    print(f"Passed section folding, selection, group, move, arrange, pin and Trash at {width}px")


async def check_cleanup_settings(page, context, base, width):
    endpoint = base + "/api/settings/empty-notes"
    account = page.get_by_role("button", name="Settings" if width < 600 else "Account and preferences", exact=True)
    dialog = page.get_by_role("dialog", name="Settings")
    toggle = dialog.get_by_role("switch", name="Auto-delete blank untitled notes")
    amount = dialog.get_by_role("spinbutton", name="Keep for")
    unit = dialog.get_by_role("combobox", name="Time unit")
    save = dialog.get_by_role("button", name="Save changes")
    async def open_settings():
        await account.click()
        await dialog.get_by_role("button", name="Files, import & trash", exact=False).click()
        await expect(toggle).to_be_enabled()
    await open_settings()
    await expect(toggle).not_to_be_checked()
    await expect(amount).to_have_value("1")
    await toggle.check()
    await amount.fill("0")
    await expect(save).to_be_disabled()
    await unit.select_option("60")
    await amount.fill("8")
    await save.click()
    await expect(dialog.get_by_role("status")).to_have_text("Saved")
    current = {"enabled":True, "retention_minutes":480}
    assert await (await context.request.get(endpoint)).json() == current
    await page.reload()
    await open_settings()
    await expect(toggle).to_be_checked()
    await expect(amount).to_have_value("8")
    await expect(unit).to_have_value("60")
    # Simulate a newer save on another device while this settings screen is open.
    changed = {"enabled":True, "retention_minutes":2880}
    assert (await context.request.post(endpoint, data={**changed, "previous":current})).ok
    await toggle.uncheck()
    await save.click()
    await expect(dialog.get_by_role("status")).to_contain_text("another device")
    await expect(amount).to_have_value("2")
    await expect(unit).to_have_value("1440")
    await toggle.uncheck()
    await save.click()
    await expect(dialog.get_by_role("status")).to_have_text("Saved")
    assert await (await context.request.get(endpoint)).json() == {**changed, "enabled":False}
    print(f"Passed saved cleanup preferences and stale-device handling at {width}px")


async def check_tabs(page, context, base, width):
    names = ["One", "Two", "Three", "Four", "Five", "Six", "A long title that should fit in one tab"]
    for i, name in enumerate(names):
        result = await context.request.put(f"{base}/api/notes/tab{i}", data={"title": name, "body": "Draft"})
        assert result.ok
    await page.goto(base + "/#/n/tab0")
    await page.reload()
    strip = page.get_by_role("navigation", name="Personal open pages")
    def tab(name):
        return strip.get_by_role("button", name=name, exact=True)
    await expect(tab("One")).to_have_attribute("aria-current", "page")
    for i, name in enumerate(names[1:], 1):
        if width < 600:
            await page.locator(".g-phone-top").get_by_role("button", name="Notes", exact=True).click()
        await page.locator("#glyphNav").get_by_role("button", name=name, exact=True).click()
        await expect(tab(name)).to_have_attribute("aria-current", "page")
    assert await strip.locator(".g-tab-close").count() == len(names)
    bounds = await tab(names[-1]).evaluate("""b => {
        const item=b.parentElement.getBoundingClientRect(), list=b.closest('.g-tab-list').getBoundingClientRect();
        return {visible:item.right<=list.right+1 && item.left>=list.left-1, width:item.width};
    }""")
    assert bounds["visible"] and bounds["width"] <= 181, bounds
    await tab("Two").hover()
    await tab("Close Two tab").click()
    await expect(tab("Two")).to_have_count(0)
    await expect(tab(names[-1])).to_have_attribute("aria-current", "page")
    await page.locator("#blockEditor [contenteditable=true]").first.fill("Keep these changes")
    await tab("Close " + names[-1] + " tab").click()
    await expect(tab("Six")).to_have_attribute("aria-current", "page")
    saved = await context.request.get(base + "/api/notes/tab6")
    assert saved.ok and "Keep these changes" in (await saved.json())["body"]
    await tab("Three").click()
    await tab("Close Three tab").press("Enter")
    await expect(tab("Four")).to_have_attribute("aria-current", "page")
    for name in ["One", "Four", "Five", "Six"]:
        await tab(name).hover()
        await tab("Close " + name + " tab").click()
    await page.wait_for_function("GlyphApp.ref === null && location.hash === '#/notes'")
    await page.reload()
    await expect(page.locator("#glyphNav").get_by_role("button", name="Two", exact=True)).to_be_visible()
    assert await page.evaluate("GlyphApp.ref") is None
    await page.locator("#glyphNav").get_by_role("button", name="Two", exact=True).click()
    await expect(tab("Two")).to_have_attribute("aria-current", "page")
    await tab("New note").click()
    await page.wait_for_function("GlyphApp.note?.title.startsWith('untitled')")
    await expect(strip.locator("[aria-current=page]")).to_have_text("untitled")
    print(f"Passed tab switching, overflow, closing, draft saving and reopening at {width}px")


async def run(port):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(executable_path=os.environ.get("GLYPH_TEST_CHROME"))
        for width in (1280, 390):
            await check_tree(browser, f"http://127.0.0.1:{port}", width)
        await browser.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="glyph-sidebar-") as tmp:
        source = Path(__file__).parent
        for asset in ("glyph_team.js", "glyph_notifications.js"):
            shutil.copy2(source / asset, tmp)
        shutil.copytree(source / "icons", Path(tmp) / "icons")
        server, port = start_server(tmp)
        log = deque(maxlen=60)
        Thread(target=log.extend, args=(server.stderr,), daemon=True).start()
        try:
            asyncio.run(run(port))
        except Exception:
            print(b"".join(log).decode(errors="replace"))
            raise
        finally:
            server.terminate()
            server.wait()
