"""Route app launches without moving, replaying, or reconstructing user work."""
from pathlib import Path
import time
import uuid

from storage import RelayError, eligible, read_json, remaining


def record_focus(store, account_id):
    account = store.account(account_id)
    if not account or not account.get("loggedIn") or account.get("duplicateOf"):
        return
    pointer = {"accountId": account_id, "nativeSessionId": account.get("selectedSessionId")}
    native = pointer["nativeSessionId"]
    if isinstance(native, str) and native.startswith("local_"):
        try:
            uuid.UUID(native.removeprefix("local_"))
            root = Path(account["desktopProfileDir"]) / "claude-code-sessions" / account["desktopAccountUuid"]
            paths = list(root.glob("*/" + native + ".json"))
            if len(paths) == 1:
                cli = read_json(paths[0], {}).get("cliSessionId")
                if cli:
                    pointer["cliSessionId"] = str(uuid.UUID(cli))
        except (RelayError, ValueError, OSError):
            pass
    previous = store.state().get("workspace", {})
    if {k: v for k, v in previous.items() if k != "updatedAt"} != pointer:
        store.mutate(lambda state: state.update(workspace=dict(pointer, updatedAt=time.time())))


def resolve_account(store):
    state = store.state()
    handoff = read_json(store.guard_path, {})
    if handoff.get("phase") == "preparing":
        raise RelayError("Relay is finishing the account switch. Open Claude again in a moment.")
    accounts = state["accounts"]
    pointer = state.get("workspace", {})
    session_id = pointer.get("cliSessionId")
    if session_id:
        # The pointer is private local metadata, but validate before using it as a filename.
        try:
            session_id = str(uuid.UUID(session_id))
        except (ValueError, TypeError, AttributeError):
            session_id = None
    if session_id:
        guard = read_json(store.root / "conversation-guards" / (session_id + ".json"), {})
        if handoff.get("sessionId") == session_id:
            guard = handoff
        if guard.get("phase") in {"complete", "cancelled"} and guard.get("permittedConfig"):
            owner = next((a for a in accounts if str(Path(a["configDir"]).resolve()) ==
                          str(Path(guard["permittedConfig"]).resolve())), None)
            if not owner or not owner.get("loggedIn") or owner.get("duplicateOf"):
                raise RelayError("Reconnect this conversation's owning account in Relay to continue its saved work.")
            return dict(owner, resumeCurrentWorkspace=True)
        from history import live_writers
        writers = live_writers(store, session_id)
        busy = [writer for writer in writers if writer["status"] != "idle"]
        if len({writer["accountId"] for writer in busy}) > 1:
            raise RelayError("This conversation has work running in more than one account. Open Relay to review its copies.")
        if writers:
            writer = min(busy or writers, key=lambda writer: (writer["started"], writer["pid"]))
            owner = next((a for a in accounts if a["id"] == writer["accountId"] and a.get("loggedIn") and not a.get("duplicateOf")), None)
            if owner:
                return dict(owner, resumeCurrentWorkspace=True)
    current = next((a for a in accounts if a["id"] == pointer.get("accountId") and
                    a.get("loggedIn") and not a.get("duplicateOf") and not a.get("desktopIsolationError")), None)
    if current:
        # Launch means focus: even an exhausted account can contain an unsent draft or running work.
        return dict(current, resumeCurrentWorkspace=True)
    now = time.time()
    usage = {a["id"]: read_json(store.usage / (a["id"] + ".json"), {}) for a in accounts}
    candidates = [a for a in accounts if eligible(a, usage[a["id"]], now) and
                  not a.get("desktopIsolationError") and not a.get("continuityIssues") and
                  not a.get('toolSetupIssue') and not a.get('remoteSetupIssue')]
    known = [a for a in candidates if remaining(usage[a["id"]], now) is not None and
             now - usage[a["id"]].get("updatedAt", 0) <= 900]
    pool = known or candidates
    if not pool:
        raise RelayError("No available Claude account is connected. Open Relay to check usage or add an account.")
    return next((a for a in pool if a["id"] == state.get("preferredAccountId")), pool[0])
