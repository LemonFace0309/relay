#!/usr/bin/env python3
"""Rehearse shared history on a private copy of both Claude apps' conversation lists.

Copies every conversation record of both apps, plus Relay's state and its sync
manifest, into a new temporary folder and runs Relay's real history sync there:
first with both apps open (as they usually are), then as if each app had been
reopened. It then checks that every conversation is in both accounts (except
ones deleted in one account), that no copy lacks a title another copy has, and
that only Relay-made copies changed. Nothing outside the temporary folder is
written and no app is touched.

    /usr/bin/python3 -B scripts/rehearse_history.py
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from unittest.mock import patch

ENGINE = Path(__file__).resolve().parents[1] / "Engine"
sys.path.insert(0, str(ENGINE))

from desktop import DesktopStore  # noqa: E402
from storage import atomic_json, read_json  # noqa: E402

REAL_ROOT = Path.home() / "Library/Application Support/Claude Relay/Desktop"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def records(folder):
    out = {}
    for path in folder.glob("local_*.json"):
        record = read_json(path, {})
        if isinstance(record, dict):
            out[record.get("cliSessionId") or record.get("sessionId")] = (path, record)
    return out


def blank(title):
    return not isinstance(title, str) or not title.strip()


def main():
    restore = "--restore-deleted" in sys.argv[1:]  # rehearse bringing back conversations deleted in one app
    sandbox = Path(tempfile.mkdtemp(prefix="relay-history-")).resolve()
    try:
        state = read_json(REAL_ROOT / "state.json")
        manifest = read_json(REAL_ROOT / "history-index.json", {"version": 1, "profiles": {}, "sessions": {}})
        root = sandbox / "relay"
        for account in state["accounts"]:
            real = Path(account["desktopProfileDir"])
            copy = sandbox / ("desktop-original" if account.get("isDefault") else "desktop-profiles/" + account["id"])
            shutil.copytree(real / "claude-code-sessions", copy / "claude-code-sessions", symlinks=True)
            if (real / "config.json").is_file():
                shutil.copy2(real / "config.json", copy / "config.json")
            previous = manifest["profiles"].get(account["id"])
            if previous and restore:
                previous["deleted"] = []
            if previous and previous.get("directory", "").startswith(str(real)):
                previous["directory"] = str(copy) + previous["directory"][len(str(real)):]
            account["desktopProfileDir"] = str(copy)
            account["configDir"] = str(sandbox / "config" / account["id"])
        atomic_json(root / "state.json", state)
        atomic_json(root / "history-index.json", manifest)
        store = DesktopStore(root, sandbox / "claude", sandbox / "desktop-original")
        before = {p: digest(p) for p in sandbox.rglob("local_*.json")}
        catalogs = {}
        from history import _catalog
        for account in store.state()["accounts"]:
            catalogs[account["id"]] = _catalog(account)
        labels = {a["id"]: a["label"] for a in state["accounts"]}

        with patch("history.process_alive", return_value=True):
            store.synchronize_history()
        after_open = {p: digest(p) for p in sandbox.rglob("local_*.json")}
        rewritten_while_open = [p for p in before if after_open.get(p) != before[p]]
        offered = {labels[a["id"]]: a.get("historyPendingReload") for a in store.state()["accounts"]}
        with patch("history.process_alive", return_value=False):
            store.synchronize_history()

        mirrors = {aid: set(p.get("mirrors", {})) for aid, p in read_json(root / "history-index.json")["profiles"].items()}
        deleted = {aid: set(p.get("deleted", [])) for aid, p in read_json(root / "history-index.json")["profiles"].items()}
        lists = {aid: records(folder) for aid, folder in catalogs.items() if folder}
        everything = set().union(*lists.values())
        problems = []
        for aid, entries in lists.items():
            missing = everything - set(entries) - deleted.get(aid, set())
            problems += ["%s is missing %s" % (labels[aid], entries2) for entries2 in sorted(missing)]
        titles = {}
        for entries in lists.values():
            for key, (_, record) in entries.items():
                if not blank(record.get("title")):
                    titles.setdefault(key, record["title"])
        for aid, entries in lists.items():
            for key, (_, record) in entries.items():
                if blank(record.get("title")) and key in titles:
                    problems.append("%s copy of “%s” has no title" % (labels[aid], titles[key]))
        managed = {Path(folder).resolve() for folder in catalogs.values() if folder}
        for path, old in before.items():
            changed = digest(path) != old
            if changed and path.parent.resolve() not in managed:
                problems.append("a file outside the managed lists changed: %s" % path.name)
            if changed and path.parent.resolve() in managed:
                aid = next(a for a, f in catalogs.items() if f and Path(f).resolve() == path.parent.resolve())
                key = (read_json(path, {}) or {}).get("cliSessionId") or path.stem
                if key not in mirrors.get(aid, set()):
                    problems.append("%s's own conversation was rewritten: %s" % (labels[aid], path.name))
        for path in sandbox.rglob("local_*.json"):
            record = read_json(path, None)
            if not isinstance(record, dict) or record.get("sessionId") != path.stem:
                problems.append("invalid record %s" % path.name)

        for aid, entries in lists.items():
            print("%s: %d conversations (%d deleted there and kept deleted)" %
                  (labels[aid], len(entries), len(deleted.get(aid, set()) & everything)))
        print("with both apps open: %d existing records rewritten (must be 0); reload offered: %s" %
              (len(rewritten_while_open), offered))
        created = len([p for p in sandbox.rglob("local_*.json") if p not in before])
        print("new shared copies created: %d" % created)
        if rewritten_while_open:
            problems.append("records rewritten while their app was open")
        print("PROBLEMS:" if problems else "OK: every conversation is in both accounts with its title.")
        for problem in problems[:40]:
            print("  -", problem)
        return 1 if problems else 0
    finally:
        shutil.rmtree(sandbox, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
