#!/usr/bin/python3
"""Relay's bundled, dependency-free local bridge and terminal launcher (Python 3.9+)."""
from __future__ import annotations
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

# A signed app's Resources directory is immutable, including Python bytecode caches.
sys.dont_write_bytecode = True

from storage import Store, RelayError, account_environment, find_claude, locked


def install_cli():
    directory = Path.home() / ".local/bin"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "relay"
    marker = "# Claude Relay launcher"
    if path.exists() and marker not in path.read_text(errors="replace"):
        raise RelayError("A different relay command already exists in ~/.local/bin. It was kept intact.")
    contents = "#!/bin/sh\n" + marker + "\nexec " + shlex.join([sys.executable, str(Path(__file__).resolve())]) + ' "$@"\n'
    with locked(directory / ".claude-relay-install.lock"):
        temporary = directory / ".claude-relay-launcher.tmp"
        temporary.write_text(contents)
        temporary.chmod(0o755)
        temporary.replace(path)
    return str(path)


def api(store, action, payload):
    store.initialize()
    if action == "initialize":
        if not store.state()["accounts"]:
            store.import_default()
    elif action == "import":
        store.import_default()
    elif action == "add":
        account = store.add_account(payload.get("label", "Account 2"))
        return dict(store.snapshot(), createdAccountId=account["id"])
    elif action == "refresh":
        store.refresh_auth()
    elif action == "select":
        account_id = payload.get("id")
        account = store.account(account_id)
        if not account or not account.get("loggedIn") or account.get("duplicateOf"):
            raise RelayError("Sign in to a different subscription before selecting this account.")
        store.mutate(lambda state: state.update(preferredAccountId=account_id))
    elif action == "automatic":
        store.mutate(lambda state: state.update(automaticSwitching=payload.get("enabled") is True))
    elif action == "rename":
        label = str(payload.get("label", "")).strip()[:40]
        if not label:
            raise RelayError("Give this account a name.")
        store.mutate(lambda state: [a.update(label=label) for a in state["accounts"] if a["id"] == payload.get("id")])
    elif action == "remove":
        store.remove_account(payload.get("id"))
    elif action == "install-cli":
        return dict(store.snapshot(), installedCommand=install_cli())
    elif action not in {"snapshot", "doctor"}:
        raise RelayError("Unknown Relay action.")
    return store.snapshot()


def login(store, account_id):
    account = store.account(account_id)
    if not account:
        raise RelayError("This account is no longer in Relay.")
    # Avoid replacing an identity under a live owned process.
    for run in store.snapshot()["runs"]:
        if run.get("accountId") == account_id and run.get("phase") != "closed":
            raise RelayError("Close this account’s Relay sessions before signing in again.")
    result = subprocess.run([find_claude(), "auth", "login", "--claudeai"],
                            env=account_environment(account), cwd=str(store.root))
    store.refresh_auth(account_id)
    account = store.account(account_id)
    print("\nRelay · " + ("Signed in. Return to the menu bar." if account.get("loggedIn")
          else "Sign-in did not finish. You can try again from the menu bar."))
    return result.returncode


def main():
    args = sys.argv[1:]
    command = args.pop(0) if args else "run"
    store = Store()
    if command == "desktop-guard":
        from hooks import input_json
        from desktop import DesktopStore, guard_prompt
        try:
            reason = guard_prompt(DesktopStore(), input_json())
            if reason:
                print(json.dumps({"decision": "block", "reason": reason}))
        except (RelayError, OSError, ValueError):
            # A broken handoff record must not make an unrelated session unusable.
            pass
        return 0
    if command == "desktop-api":
        from desktop import desktop_api
        try:
            payload = json.load(sys.stdin)
            data = desktop_api(args[0] if args else "snapshot", payload if isinstance(payload, dict) else {})
            print(json.dumps({"ok": True, "data": data}, ensure_ascii=False, allow_nan=False))
        except (RelayError, OSError, ValueError, subprocess.TimeoutExpired) as error:
            print(json.dumps({"ok": False, "retryable": getattr(error, "retryable", False), "error": str(error) if isinstance(error, RelayError)
                              else "The desktop operation did not finish. Refresh Relay to see where your conversations are."}))
        return 0
    if command in {"hook", "statusline"}:
        from hooks import input_json, handle_event, handle_statusline
        try:
            data = input_json()
            (handle_event if command == "hook" else handle_statusline)(store, data)
        except (OSError, KeyError, ValueError, RelayError):
            # Monitoring must never block an actual Claude tool or leak a raw hook payload.
            pass
        return 0
    if command == "api":
        try:
            payload = json.load(sys.stdin)
            data = api(store, args[0] if args else "snapshot", payload if isinstance(payload, dict) else {})
            print(json.dumps({"ok": True, "data": data}, ensure_ascii=False, allow_nan=False))
        except (RelayError, OSError, ValueError, subprocess.TimeoutExpired) as error:
            print(json.dumps({"ok": False, "error": str(error) if isinstance(error, RelayError)
                              else "The local operation did not finish. Try again."}))
        return 0
    store.initialize()
    if command in {"--help", "-h", "help"}:
        print("Relay · Claude Code, across your subscriptions\n\n"
              "  relay [Claude options] [prompt]   Open an interactive session\n"
              "  relay --resume <uuid>            Resume the same saved conversation\n"
              "  relay --continue                 Continue this project’s latest conversation\n"
              "  relay accounts                   Show account readiness\n"
              "  relay doctor                     Check local setup\n"
              "  relay login <account-id>         Official Claude subscription sign-in\n\n"
              "Existing claude sessions are independent. Only Relay sessions switch automatically.")
        return 0
    if command in {"accounts", "doctor"}:
        store.refresh_auth()
        snapshot = store.snapshot()
        print("Relay · " + ("Claude Code found" if snapshot["claudeInstalled"] else "Install Claude Code"))
        for a in snapshot["accounts"]:
            label = "Duplicate account" if a.get("duplicateOf") else "Signed in" if a.get("loggedIn") else "Sign in needed"
            print("  %s  %s · %s" % (a["id"], a["label"], label))
        print("  Usage arrives passively after an API response in a Relay terminal.")
        return 0
    if command == "login":
        if not args:
            raise RelayError("Choose an account from the Relay menu first.")
        return login(store, args[0])
    if command != "run":
        args.insert(0, command)
    cwd = Path.cwd()
    account_id = None
    if len(args) >= 2 and args[0] == "--cwd":
        cwd = Path(args[1])
        args = args[2:]
    if len(args) >= 2 and args[0] == "--account":
        account_id = args[1]
        args = args[2:]
    if not store.state()["accounts"]:
        store.import_default()
    if args and args[0] in {"auth", "mcp", "plugin", "plugins", "doctor", "update", "upgrade", "--version", "-v"}:
        account = store.account(account_id or store.state().get("preferredAccountId"))
        if not account:
            raise RelayError("Choose a signed-in account in Relay first.")
        return subprocess.call([find_claude()] + args, env=account_environment(account))
    from supervisor import Supervisor
    return Supervisor(store, cwd, args, account_id).run_session()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except RelayError as error:
        print("Relay · " + str(error), file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, subprocess.TimeoutExpired):
        print("Relay · A local operation did not finish. Your saved conversations were kept.", file=sys.stderr)
        sys.exit(1)
