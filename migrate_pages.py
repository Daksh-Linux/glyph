#!/usr/bin/env python3
"""One-off migration: give every existing child note a page card in its parent.

Sub-pages used to be a sidebar-only relationship (the child just carried `parent:` in its
frontmatter). Now a child is also meant to appear as a clickable <page:id> card inside the
parent's body. Notes created before that change have the parent link but no card, so they
look like they've vanished from the parent page.

This walks every user's vault and appends the missing card to each parent. It is idempotent —
a note that already has the card is left alone — so it's safe to re-run.

    python3 migrate_pages.py --dry-run    # show what would change
    python3 migrate_pages.py              # apply
"""

import os
import sys

import server

DRY = "--dry-run" in sys.argv


def migrate_vault(vault):
    """Returns (cards_added, parents_touched)."""
    notes = []
    for path in server.md_files(vault):
        try:
            notes.append((path, server.parse(path, vault)))
        except OSError:
            continue

    by_id = {n["id"]: (path, n) for path, n in notes}
    # child ids grouped under each parent, in the order they appear in the vault
    children = {}
    for _path, n in notes:
        parent = n.get("parent")
        if parent and parent in by_id:
            children.setdefault(parent, []).append(n["id"])

    added = 0
    touched = 0
    for parent_id, kids in children.items():
        ppath, pnote = by_id[parent_id]
        body = pnote["body"]
        missing = [k for k in kids if ("<page:%s>" % k) not in body]
        if not missing:
            continue
        touched += 1
        added += len(missing)
        print("  %-28s + %d card(s): %s" % (pnote["title"][:28], len(missing),
                                            ", ".join(by_id[k][1]["title"][:18] for k in missing)))
        if DRY:
            continue
        new_body = body.rstrip() + "\n\n" + "\n\n".join("<page:%s>" % k for k in missing) + "\n"
        strokes = []
        side = server.sidecar(vault, parent_id)
        if os.path.exists(side):
            try:
                import json
                with open(side, encoding="utf-8") as f:
                    strokes = json.load(f)
            except (OSError, ValueError):
                strokes = []
        server.write_note(vault, parent_id, pnote["title"], new_body, strokes,
                          pnote.get("parent"), pnote.get("pinned", False), pnote.get("icon", ""))
    return added, touched


def main():
    if not os.path.isdir(server.USERS_ROOT):
        print("no users directory at %s" % server.USERS_ROOT)
        return
    total_added = total_parents = 0
    for username in sorted(os.listdir(server.USERS_ROOT)):
        vault = server.user_vault(username)
        if not os.path.isdir(vault):
            continue
        print("%s:" % username)
        added, touched = migrate_vault(vault)
        if not added:
            print("  (nothing to do)")
        total_added += added
        total_parents += touched
    print("\n%s %d card(s) across %d parent note(s)%s" % (
        "would add" if DRY else "added", total_added, total_parents,
        " — dry run, nothing written" if DRY else ""))


if __name__ == "__main__":
    main()
