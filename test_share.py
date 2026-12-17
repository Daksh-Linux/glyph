#!/usr/bin/env python3
"""End-to-end tests for note sharing.

Modelled on tab's test_tab.py: this starts a REAL server on a spare port
against a throwaway copy of the app in /tmp, and drives it over HTTP, so it
exercises the same path a browser takes rather than calling functions
directly. Nothing here touches the live vault.

    python3 test_share.py

The point of this file is vault isolation. Sharing is the first feature that
lets one account read another's files, so every "can B reach A's note?" case
is written down as a test rather than reasoned about once and forgotten.
"""
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PASSED = []
FAILED = []


def ok(msg):
    PASSED.append(msg)
    print("  ok   %s" % msg)


def bad(msg, detail=""):
    FAILED.append(msg)
    print("  FAIL %s %s" % (msg, detail))


def check(cond, msg, detail=""):
    ok(msg) if cond else bad(msg, detail)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Client:
    """One logged-in account."""

    def __init__(self, port, name):
        self.port = port
        self.name = name
        self.cookie = None

    def raw(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Content-Type": "application/json"}
        if self.cookie:
            headers["Cookie"] = self.cookie
        payload = json.dumps(body) if body is not None else None
        conn.request(method, path, payload, headers)
        resp = conn.getresponse()
        raw = resp.read()
        setc = resp.getheader("Set-Cookie")
        if setc:
            self.cookie = setc.split(";")[0]
        conn.close()
        try:
            return resp.status, json.loads(raw) if raw else None
        except ValueError:
            return resp.status, None

    def call(self, method, path, body=None, expect=200):
        # Successful-save convenience: model a client that loaded the current revision.
        # raw() deliberately sends exactly its input for stale/missing revision tests.
        if method == "PUT" and expect == 200 and "base_revision" not in (body or {}):
            status, current = self.raw("GET", path)
            body = dict(body or {}, base_revision=current.get("revision") if status == 200 else None)
        status, data = self.raw(method, path, body)
        if status != expect:
            raise AssertionError("%s %s -> %s (wanted %s): %r"
                                 % (method, path, status, expect, data))
        return data

    def signup(self, password="hunter2hunter2"):
        self.call("POST", "/api/auth/signup",
                  {"username": self.name, "password": password})
        return self


def start_server(tmp):
    """A throwaway copy of the app, so users.json / shares.json / users/ are
    all created inside /tmp and the real ones are never opened."""
    for name in ("server.py", "index.html", "login.html", "legal.html",
                 "contact.html", "manifest.json", "sw.js", "codex.js", "codex.css", "cookies.js", "cookies.css",
                 "glyph_connect.py", "glyph_oauth.py", "glyph_tools.py", "glyph_chat.py", 'glyph_workspace_store.py', 'glyph_workspace_records.py', 'glyph_workspaces.py', 'glyph_workspace_routes.py', 'glyph_workspace_ai.py', 'glyph_workspace_tools.py', 'glyph_plan_oauth.py', 'glyph_plan_accounts.py', 'glyph_plan_routes.py', 'workspaces.js', 'workspaces.css', 'workspace_views.js', 'workspace_settings.js', 'chatgpt.js'):
        src = os.path.join(HERE, name)
        if os.path.exists(src):
            shutil.copy(src, os.path.join(tmp, name))
    for name in ('glyph_planner.py', 'glyph_planner_schedule.py', 'glyph_planner_routes.py', 'glyph_planner.js', 'glyph_planner.css', 'glyph_diary.py', 'glyph_push.py', 'glyph_app_bridge.js', 'glyph_shell.js', 'glyph_shell.css', 'glyph_diary.js'):
        shutil.copy(os.path.join(HERE, name), os.path.join(tmp, name))
    port = free_port()
    env = dict(os.environ, GLYPH_PORT=str(port), GLYPH_HOST="127.0.0.1")
    proc = subprocess.Popen([sys.executable, os.path.join(tmp, "server.py")],
                            env=env, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE)
    for _ in range(100):
        try:
            s = socket.create_connection(("127.0.0.1", port), timeout=0.2)
            s.close()
            return proc, port
        except OSError:
            if proc.poll() is not None:
                raise RuntimeError("server died: %s"
                                   % proc.stderr.read().decode()[-2000:])
            time.sleep(0.1)
    raise RuntimeError("server never came up")


def main():
    tmp = tempfile.mkdtemp(prefix="glyphtest-")
    proc, port = start_server(tmp)
    try:
        run(port)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n%d passed, %d failed" % (len(PASSED), len(FAILED)))
    if FAILED:
        print("\nfailures:")
        for f in FAILED:
            print("  - %s" % f)
    return 1 if FAILED else 0


def run(port):
    alice = Client(port, "alice").signup()
    bob = Client(port, "bob").signup()
    carol = Client(port, "carol").signup()

    note = alice.call("PUT", "/api/notes/n1",
                      {"title": "Alice private", "body": "secret text"})
    nid = note["id"]

    print("\nisolation (the thing that must never break)")
    status, _ = bob.raw("GET", "/api/notes/%s" % nid)
    check(status == 404, "B can't read A's note by id", "got %s" % status)
    status, _ = bob.raw("GET", "/api/shared/alice/%s" % nid)
    check(status == 404, "B can't read A's note via the shared route before joining",
          "got %s" % status)
    status, _ = bob.raw("PUT", "/api/shared/alice/%s" % nid, {"body": "hijack"})
    check(status == 404, "B can't write A's note before joining", "got %s" % status)
    check(bob.call("GET", "/api/shared")["notes"] == [],
          "B's shared-with-me list starts empty")
    status, _ = bob.raw("GET", "/api/notes/%s/share" % nid)
    check(status == 404, "B can't read the share status of A's note", "got %s" % status)

    print("\nsharing by invite code")
    share = alice.call("POST", "/api/notes/%s/share" % nid, {"role": "editor"})
    code = share["code"]
    check(len(code) == 8, "invite code is 8 characters", code)
    check(not set(code) & set("O0I1L"), "code avoids ambiguous characters", code)
    status, _ = bob.raw("POST", "/api/shared/join", {"code": "XXXXXXXX"})
    check(status == 404, "a wrong code joins nothing", "got %s" % status)
    status, _ = bob.raw("GET", "/api/shared/alice/%s" % nid)
    check(status == 404, "a wrong code left B with no access", "got %s" % status)

    joined = bob.call("POST", "/api/shared/join", {"code": code})
    check(joined["owner"] == "alice" and joined["id"] == nid, "B joins with the code")
    got = bob.call("GET", "/api/shared/alice/%s" % nid)
    check(got["body"] == "secret text", "B can now read the note")
    check(got["role"] == "editor", "B's role comes back as editor")
    listed = bob.call("GET", "/api/shared")["notes"]
    check(len(listed) == 1 and listed[0]["owner"] == "alice",
          "the note shows up in B's shared-with-me list")
    check(carol.call("GET", "/api/shared")["notes"] == [],
          "C, who never had the code, still sees nothing")
    status, _ = carol.raw("GET", "/api/shared/alice/%s" % nid)
    check(status == 404, "C still can't read the note", "got %s" % status)

    members = alice.call("GET", "/api/notes/%s/share" % nid)["members"]
    check([m["username"] for m in members] == ["bob"], "A sees B in the member list")

    print("\ncollaborating")
    bob.call("PUT", "/api/shared/alice/%s" % nid,
             {"title": "Alice private", "body": "bob was here"})
    check(alice.call("GET", "/api/notes/%s" % nid)["body"] == "bob was here",
          "B's edit lands in A's vault")
    check(bob.call("GET", "/api/shared")["notes"][0]["title"] == "Alice private",
          "the title survives B's save")

    # the owner's own filing of the note is not the collaborator's to change
    alice.call("PUT", "/api/notes/%s" % nid,
               {"title": "Alice private", "body": "bob was here", "pinned": True})
    bob.call("PUT", "/api/shared/alice/%s" % nid,
             {"title": "Alice private", "body": "second edit"})
    after = alice.call("GET", "/api/notes/%s" % nid)
    check(after["pinned"] is True, "a collaborator's save can't unpin the owner's note")
    check(after["body"] == "second edit", "...while still saving the text")

    print("\nconflict detection (glyph saves whole bodies — this is the guard)")
    fresh = bob.call("GET", "/api/shared/alice/%s" % nid)
    alice.call("PUT", "/api/notes/%s" % nid,
               {"title": "Alice private", "body": "alice typed meanwhile", "pinned": True})
    alice.call("PUT", "/api/notes/%s" % nid,
               {"title": "Alice private", "body": "alice typed meanwhile", "pinned": True})
    status, data = bob.raw("PUT", "/api/shared/alice/%s" % nid,
                           {"title": "Alice private", "body": "bob clobbers",
                            "base_revision": fresh["revision"]})
    check(status == 409, "a stale save is rejected with 409", "got %s" % status)
    check(data and data.get("note", {}).get("body") == "alice typed meanwhile",
          "...and the 409 carries the current note back for the client to reconcile")
    check(alice.call("GET", "/api/notes/%s" % nid)["body"] == "alice typed meanwhile",
          "...and A's text was NOT overwritten")
    current = bob.call("GET", "/api/shared/alice/%s" % nid)
    bob.call("PUT", "/api/shared/alice/%s" % nid,
             {"title": "Alice private", "body": "bob after reload",
              "base_revision": current["revision"]})
    check(alice.call("GET", "/api/notes/%s" % nid)["body"] == "bob after reload",
          "re-saving from the fresh copy succeeds")

    print("\nread-only role")

    print("\nexact revisions for owners and collaborators")
    owner_path = "/api/notes/" + nid
    shared_path = "/api/shared/alice/" + nid
    loaded = alice.call("GET", owner_path)
    saved = bob.call("PUT", shared_path, {"title": "Alice private", "body": "collaborator won",
                    "strokes": [{"points": [[1, 2]]}], "base_revision": loaded["revision"]})
    check(saved["revision"] != loaded["revision"], "every save changes revision")
    status, conflict = alice.raw("PUT", owner_path, {"title": "clobber", "body": "stale owner",
                               "strokes": [], "base_revision": loaded["revision"]})
    check(status == 409 and conflict["note"]["revision"] == saved["revision"],
          "owner cannot overwrite a collaborator's edit")
    unchanged = alice.call("GET", owner_path)
    check(unchanged["body"] == "collaborator won" and unchanged["strokes"],
          "rejected save preserves text and ink")
    for client, route in ((alice, owner_path), (bob, shared_path)):
        for base in (None, "", 999999999999, [], {}, True, "future-revision"):
            status, _ = client.raw("PUT", route, {"body": "bad", "base_revision": base})
            check(status == 409, "%s rejects invalid revision %r" % (client.name, base))
        status, _ = client.raw("PUT", route, {"body": "legacy", "base_updated": 999999999999})
        check(status == 409, client.name + " rejects omitted revision / legacy timestamp")
    # No sleeps: repeated identical saves (including in the same second) still invalidate readers.
    revisions = set()
    stamps = []
    for _ in range(8):
        result = alice.call("PUT", owner_path, {"title": "Alice private", "body": "identical"})
        revisions.add(result["revision"]); stamps.append(result["updated"])
    check(len(revisions) == 8 and len(set(stamps)) < 8,
          "identical same-second saves have distinct revisions")
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    base = alice.call("GET", owner_path)["revision"]
    barrier = Barrier(2)
    def race(client, route):
        barrier.wait()
        return client.raw("PUT", route, {"title": "Alice private", "body": client.name,
                                         "base_revision": base})[0]
    with ThreadPoolExecutor(2) as pool:
        a = pool.submit(race, alice, owner_path)
        b = pool.submit(race, bob, shared_path)
        statuses = sorted([a.result(), b.result()])
    check(statuses == [200, 409], "concurrent owner/editor saves have exactly one winner")

    n2 = alice.call("PUT", "/api/notes/n2", {"title": "Read only", "body": "look"})["id"]
    code2 = alice.call("POST", "/api/notes/%s/share" % n2, {"role": "viewer"})["code"]
    carol.call("POST", "/api/shared/join", {"code": code2})
    check(carol.call("GET", "/api/shared/alice/%s" % n2)["body"] == "look",
          "a viewer can read")
    status, _ = carol.raw("PUT", "/api/shared/alice/%s" % n2, {"body": "nope"})
    check(status == 403, "a viewer's write is refused with 403", "got %s" % status)
    check(alice.call("GET", "/api/notes/%s" % n2)["body"] == "look",
          "...and the note is untouched")

    print("\nrevoking")
    alice.call("DELETE", "/api/notes/%s/share/bob" % nid, expect=204)
    status, _ = bob.raw("GET", "/api/shared/alice/%s" % nid)
    check(status == 404, "a removed member loses access immediately", "got %s" % status)
    check(bob.call("GET", "/api/shared")["notes"] == [],
          "...and the note leaves their shared list")

    bob.call("POST", "/api/shared/join", {"code": code})
    alice.call("DELETE", "/api/notes/%s/share" % nid, expect=204)
    status, _ = bob.raw("GET", "/api/shared/alice/%s" % nid)
    check(status == 404, "unsharing entirely revokes everyone", "got %s" % status)
    check(alice.call("GET", "/api/notes/%s/share" % nid)["shared"] is False,
          "...and the note reports itself unshared")

    print("\nleaving, and tidying up after deletions")
    code3 = alice.call("POST", "/api/notes/%s/share" % nid)["code"]
    bob.call("POST", "/api/shared/join", {"code": code3})
    bob.call("DELETE", "/api/shared/alice/%s" % nid, expect=204)
    check(alice.call("GET", "/api/notes/%s/share" % nid)["members"] == [],
          "a collaborator can remove themselves")
    status, _ = alice.raw("DELETE", "/api/shared/alice/%s" % nid)
    check(status == 404, "the owner can't 'leave' their own note", "got %s" % status)

    bob.call("POST", "/api/shared/join", {"code": code3})
    alice.call("DELETE", "/api/notes/%s" % nid, expect=204)
    status, _ = bob.raw("GET", "/api/shared/alice/%s" % nid)
    check(status == 404, "trashing a note revokes its share", "got %s" % status)

    n4 = alice.call("PUT", "/api/notes/n4", {"title": "Doomed", "body": "x"})["id"]
    code4 = alice.call("POST", "/api/notes/%s/share" % n4)["code"]
    bob.call("POST", "/api/shared/join", {"code": code4})
    alice.call("DELETE", "/api/auth/account", {"password": "hunter2hunter2"})
    check(bob.call("GET", "/api/shared")["notes"] == [],
          "deleting the owner's account clears the shares they owned")

    print("\nmalformed input doesn't 500")
    for body in ({"code": None}, {"code": 12345}, {"code": ["x"]}, {}, {"code": "short"}):
        status, _ = bob.raw("POST", "/api/shared/join", body)
        if status >= 500:
            bad("join survives %r" % body, "got %s" % status)
            break
    else:
        ok("a malformed join code is a 4xx, never a 500")

    n5 = bob.call("PUT", "/api/notes/n5", {"title": "Bob", "body": "b"})["id"]
    code5 = bob.call("POST", "/api/notes/%s/share" % n5)["code"]
    carol.call("POST", "/api/shared/join", {"code": code5})
    for base in ("not-a-number", None, [], {"a": 1}):
        status, _ = carol.raw("PUT", "/api/shared/bob/%s" % n5,
                              {"title": "Bob", "body": "c", "base_revision": base})
        if status != 409:
            bad("save rejects base_revision=%r" % base, "got %s" % status)
            break
    else:
        ok("a malformed base_revision is rejected, never a 500")

    status, _ = carol.raw("GET", "/api/shared/bob/../../users.json")
    check(status == 404, "a traversal-shaped owner/id reaches nothing", "got %s" % status)

    print("\nshared project folders (recursive shares)")
    dave = Client(port, "dave").signup()
    proj = dave.call("PUT", "/api/notes/p1", {"title": "Project", "body": "root"})["id"]
    kid = dave.call("PUT", "/api/notes/p2",
                    {"title": "Task one", "body": "inner", "parent": proj})["id"]
    deep = dave.call("PUT", "/api/notes/p3",
                     {"title": "Sub detail", "body": "deep", "parent": kid})["id"]
    outside = dave.call("PUT", "/api/notes/p4", {"title": "Unrelated", "body": "private"})["id"]

    pcode = dave.call("POST", "/api/notes/%s/share" % proj,
                      {"role": "editor", "recursive": True})["code"]
    carol.call("POST", "/api/shared/join", {"code": pcode})
    check(carol.call("GET", "/api/shared/dave/%s" % kid)["body"] == "inner",
          "a recursive share reaches a child note")
    check(carol.call("GET", "/api/shared/dave/%s" % deep)["body"] == "deep",
          "...and a grandchild, not just one level")
    status, _ = carol.raw("GET", "/api/shared/dave/%s" % outside)
    check(status == 404, "...but NOT a sibling outside the folder", "got %s" % status)

    kids = carol.call("GET", "/api/shared/dave/%s/children" % proj)["notes"]
    ids = {n["id"] for n in kids}
    check(kid in ids and deep in ids and outside not in ids and proj not in ids,
          "the children listing is exactly the subtree", repr(sorted(ids)))
    check(all("parent" in n for n in kids), "each child carries its parent for the tree")

    made = carol.call("POST", "/api/shared/dave/%s/new" % proj,
                      {"title": "Carol's note", "body": "added by carol"})
    check(made["owner"] == "dave", "a collaborator's new note lands in the OWNER's vault")
    check(dave.call("GET", "/api/notes/%s" % made["id"])["body"] == "added by carol",
          "...and the owner can read it")
    check(any(n["id"] == made["id"] for n in
              carol.call("GET", "/api/shared/dave/%s/children" % proj)["notes"]),
          "...and it shows up in the project for everyone in it")
    check(bob.raw("GET", "/api/shared/dave/%s" % made["id"])[0] == 404,
          "...and is still invisible to someone not in the project")

    # a non-recursive share must not become a way to write files into a vault
    solo = dave.call("PUT", "/api/notes/p5", {"title": "Solo", "body": "one note"})["id"]
    scode = dave.call("POST", "/api/notes/%s/share" % solo, {"role": "editor"})["code"]
    bob.call("POST", "/api/shared/join", {"code": scode})
    status, _ = bob.raw("POST", "/api/shared/dave/%s/new" % solo, {"title": "sneak"})
    check(status == 403, "you can't create notes under a NON-recursive share", "got %s" % status)
    status, _ = bob.raw("GET", "/api/shared/dave/%s/children" % proj)
    check(status == 404, "someone in one share can't list another project's children",
          "got %s" % status)

    # read-only projects
    ro = dave.call("PUT", "/api/notes/p6", {"title": "Readonly proj", "body": "r"})["id"]
    dave.call("PUT", "/api/notes/p7", {"title": "ro child", "body": "rc", "parent": ro})
    rocode = dave.call("POST", "/api/notes/%s/share" % ro,
                       {"role": "viewer", "recursive": True})["code"]
    bob.call("POST", "/api/shared/join", {"code": rocode})
    status, _ = bob.raw("POST", "/api/shared/dave/%s/new" % ro, {"title": "nope"})
    check(status == 403, "a viewer can't add notes to a read-only project", "got %s" % status)
    rokid = bob.call("GET", "/api/shared/dave/%s/children" % ro)["notes"][0]["id"]
    status, _ = bob.raw("PUT", "/api/shared/dave/%s" % rokid, {"body": "edit"})
    check(status == 403, "a viewer can't edit a child of a read-only project", "got %s" % status)

    # moving a note out of a shared folder must revoke access to it
    dave.call("PUT", "/api/notes/%s" % deep,
              {"title": "Sub detail", "body": "deep", "parent": None})
    status, _ = carol.raw("GET", "/api/shared/dave/%s" % deep)
    check(status == 404, "moving a note OUT of the project revokes access to it",
          "got %s" % status)

    print("\nresponse shapes the client reads by name")
    # index.html renders the sidebar and the banner straight off these fields, and there is
    # no JS engine on this box to catch a rename — so the contract is pinned here instead.
    row = carol.call("GET", "/api/shared")["notes"][0]
    check(all(k in row for k in ("id", "owner", "title", "updated", "role")),
          "GET /api/shared rows carry id/owner/title/updated/role", repr(sorted(row)))
    note = carol.call("GET", "/api/shared/bob/%s" % n5)
    check(all(k in note for k in ("id", "title", "body", "strokes", "updated", "owner", "role")),
          "a shared note carries owner and role alongside the usual fields", repr(sorted(note)))
    check(note["owner"] == "bob" and note["role"] in ("viewer", "editor"),
          "...with sane values")
    stale = dict(note)
    bob.call("PUT", "/api/notes/%s" % n5, {"title": "Bob", "body": "bob moved it"})
    status, payload = carol.raw("PUT", "/api/shared/bob/%s" % n5,
                                {"title": "Bob", "body": "carol", "base_revision": stale["revision"]})
    check(status == 409 and isinstance(payload, dict) and "note" in payload
          and all(k in payload["note"] for k in ("body", "title", "updated")),
          "a 409 body is {error, note:{body,title,updated}} — what handleShareConflict() reads",
          repr(payload)[:200])
    info = bob.call("GET", "/api/notes/%s/share" % n5)
    check(all(k in info for k in ("shared", "code", "role", "members")),
          "share info carries shared/code/role/members", repr(sorted(info)))
    check(isinstance(info["members"], list) and "username" in info["members"][0]
          and "role" in info["members"][0],
          "...and each member is {username, role}", repr(info["members"])[:120])
    pinfo = dave.call("GET", "/api/notes/%s/share" % proj)
    check(pinfo.get("recursive") is True,
          "share info reports recursive for a project — renderSharedRow() branches on it")
    prow = [n for n in carol.call("GET", "/api/shared")["notes"] if n["id"] == proj][0]
    check(prow.get("recursive") is True,
          "...and so does the shared-with-me row")
    kid_row = carol.call("GET", "/api/shared/dave/%s/children" % proj)["notes"][0]
    check(all(k in kid_row for k in ("id", "owner", "title", "parent")),
          "children rows carry id/owner/title/parent", repr(sorted(kid_row)))
    created = carol.call("POST", "/api/shared/dave/%s/new" % proj, {"title": "shape check"})
    check(all(k in created for k in ("id", "title", "body", "owner", "role")),
          "a note created in a project comes back in the usual note shape",
          repr(sorted(created)))


if __name__ == "__main__":
    sys.exit(main())
