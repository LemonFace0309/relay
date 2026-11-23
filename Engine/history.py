"""Mirror native Code history catalogs, without account credentials or running jobs.

Transcripts and project memory already share the original Claude configuration.
Desktop's account/org-scoped JSON catalog is separate and must be indexed too.
"""
from __future__ import annotations

import hashlib
import calendar
from email.utils import parsedate
import json
import os
from pathlib import Path
import subprocess
import tempfile
import uuid

from storage import RelayError, atomic_json, locked, process_alive, read_json


# Persisted history and user-selected session settings. Deliberately excludes
# authentication, MCP credentials, pending input, scheduled work, bridge leases,
# process/shell IDs and quit auto-resume markers. Copying those can execute work.
HISTORY_FIELDS = set("""
sessionId cliSessionId priorCliSessionIds unarchivedCliSessionId
cwd originCwd harnessCwd harnessCwdContainmentSafe
createdAt lastActivityAt lastFocusedAt lastTurnEdgeAt latestUserFrameAt
title titleSource titleTurn previousTitles isArchived completedTurns
model effort effortInherited permissionMode bypassChosenInApp autoChosenInApp
enabledMcpTools chromePermissionMode chromeAllowedDomains
worktreePath worktreeName worktreeLazy sourceBranch branch writtenBranches
gitAnchors gitAnchorsFolderRealpath gitAnchorsLookupOnly folderPlace
shellFolders requestedAdditionalFolders
postTurnSummary postTurnSummaryFor lastAssistantUuid lastAssistantCliSessionId
lastTurnReport turnWrapUp rewindEdges transcriptModelStates
parentSessionId displayParentSessionId forkedFromSessionId scheduledTaskId
publishedArtifacts transcriptUnavailable fromCliTranscript adoptedFromOtherSurface
sshConfig wslConfig remoteControlSpawn
""".split())

HISTORY_CACHE_SCHEMA = hashlib.sha256("\n".join(sorted(HISTORY_FIELDS)).encode()).hexdigest()


def _uuid(value):
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value.lower()
    except (ValueError, AttributeError):
        return False


def _history(record):
    return {key: value for key, value in record.items() if key in HISTORY_FIELDS}


def _digest(record):
    return hashlib.sha256(json.dumps(_history(record), sort_keys=True,
        ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _catalog(account):
    identity = account.get("desktopAccountUuid")
    if not _uuid(identity) or not account.get("loggedIn") or account.get("duplicateOf"):
        return None
    root = Path(account["desktopProfileDir"]) / "claude-code-sessions" / identity
    if root.is_symlink() or not root.is_dir():
        return None
    directories = [p for p in root.iterdir() if p.is_dir() and not p.is_symlink() and _uuid(p.name)]
    selected = [p for p in directories if account.get("selectedSessionId") and
        (p / (account["selectedSessionId"] + ".json")).is_file()]
    populated = [p for p in directories if next(p.glob("local_*.json"), None)]
    candidates = selected or populated or directories
    # Never guess an organization when multiple independent catalogs are active.
    return candidates[0] if len(candidates) == 1 else None


def _inventory(directory, cache, next_cache):
    records, invalid = {}, 0
    for path in directory.glob("local_*.json"):
        try:
            stat = path.stat()
            if path.is_symlink() or stat.st_size > 10 * 1024 * 1024:
                invalid += 1
                continue
            stamp = [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]
            cached = cache.get(str(path), {})
            record = cached.get("record") if cached.get("stamp") == stamp else read_json(path, {})
            native = path.stem
            if (not isinstance(record, dict) or record.get("sessionId") != native or
                    not _uuid(native.removeprefix("local_"))):
                invalid += 1
                continue
            cli = record.get("cliSessionId") or record.get("unarchivedCliSessionId")
            if cli and not _uuid(cli):
                invalid += 1
                continue
            key = cli or native
            if key in records:
                invalid += 1
                continue
            records[key] = (path, record)
            next_cache[str(path)] = {"stamp": stamp, "record": _history(record)}
        except (OSError, RelayError, ValueError):
            invalid += 1
    return records, invalid


def _create(path, record):
    # Publish a complete JSON file atomically, without replacing a file Claude
    # may have just created. The temporary hard link is immediately removed.
    fd, temporary = tempfile.mkstemp(prefix=".relay-history-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w") as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(record, stream, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temporary, path)
            return True
        except FileExistsError:
            return False
    finally:
        os.unlink(temporary)


def _blank(title):
    return not isinstance(title, str) or not title.strip()


def _older_logins(accounts, catalogs):
    """Catalog folders of other accounts (or organizations) that once signed in to a managed app."""
    managed = {Path(directory).resolve() for directory in catalogs.values()}
    roots = {(Path(a["desktopProfileDir"]) / "claude-code-sessions").resolve()
             for a in accounts if a["id"] in catalogs}
    folders = []
    for root in sorted(roots):
        for account_dir in sorted(root.iterdir()) if root.is_dir() else []:
            if account_dir.is_symlink() or not account_dir.is_dir() or not _uuid(account_dir.name):
                continue
            for folder in sorted(account_dir.iterdir()):
                if (folder.is_dir() and not folder.is_symlink() and _uuid(folder.name) and
                        folder.resolve() not in managed):
                    folders.append(folder)
    return folders


def _sidebar_identity(record):
    return record.get("title"), bool(record.get("isArchived"))


def synchronize(store):
    with locked(store.root / "history-sync.lock"):
        state = store.state()
        manifest_path = store.root / "history-index.json"
        manifest = read_json(manifest_path, {"version": 1, "profiles": {}, "sessions": {}})
        cache_path = store.root / "history-read-cache.json"
        cache_document = read_json(cache_path, {})
        cache = cache_document.get("records", {}) if cache_document.get("schema") == HISTORY_CACHE_SCHEMA else {}
        next_cache = {}
        profiles = manifest["profiles"]
        catalogs, inventories, sources = {}, {}, {}
        unreadable = 0
        from desktop import desktop_version_supported
        for account in state["accounts"]:
            if account.get("desktopVersion") is not None and not desktop_version_supported(account["desktopVersion"]):
                continue
            directory = _catalog(account)
            if directory is None:
                continue
            account_id = account["id"]
            catalogs[account_id] = directory
            records, invalid = _inventory(directory, cache, next_cache)
            unreadable += invalid
            inventories[account_id] = records
            identity = str(directory)
            previous = profiles.get(account_id, {})
            if previous.get("directory") != identity:
                previous = {"directory": identity, "seen": [], "deleted": [], "mirrors": {}}
                profiles[account_id] = previous
            previous["deleted"] = sorted(set(previous.get("deleted", [])) |
                (set(previous.get("seen", [])) - set(records)))
            for key, (path, record) in records.items():
                # Native originals take priority over an untouched Relay mirror.
                rank = 0 if key not in previous["mirrors"] else 1
                if key not in sources or rank < sources[key][0]:
                    sources[key] = (rank, account_id, record)
                cli = record.get("cliSessionId") or record.get("unarchivedCliSessionId")
                if cli:
                    manifest["sessions"][cli] = True

        # Claude keeps a folder for every account that ever signed in to an app. Those
        # conversations are shared with every managed account too, read-only, and only
        # when no managed account has its own copy.
        older = {}
        for folder in _older_logins(state["accounts"], catalogs):
            records, invalid = _inventory(folder, cache, next_cache)
            unreadable += invalid
            for key, entry in records.items():
                older.setdefault(key, entry)
        for key, (_, record) in older.items():
            if key not in sources:
                sources[key] = (2, None, record)
                cli = record.get("cliSessionId") or record.get("unarchivedCliSessionId")
                if cli:
                    manifest["sessions"][cli] = True

        counts, resume_ids, changed, stale = {}, {}, set(), set()
        for account in state["accounts"]:
            account_id = account["id"]
            if account_id not in catalogs:
                continue
            directory, records, previous = catalogs[account_id], inventories[account_id], profiles[account_id]
            mirrors = previous["mirrors"]
            identities = {key: records[key][1]["sessionId"] if key in records else
                "local_" + key if _uuid(key) else key for key in sources}
            aliases = {record["sessionId"]: identities[key] for inventory in [*inventories.values(), older]
                for key, (_, record) in inventory.items() if key in identities}
            open_app = process_alive(account.get("desktopPid"))
            for key, (_, source_id, source) in sources.items():
                if source_id == account_id or key in previous["deleted"]:
                    continue
                current = records.get(key)
                if current and open_app and account_id in stale:
                    continue  # An open app's copies can only be offered a reload, and it already is.
                copied = dict(_history(source), sessionId=identities[key])
                for relation in ("parentSessionId", "displayParentSessionId", "forkedFromSessionId"):
                    if isinstance(copied.get(relation), str):
                        copied[relation] = aliases.get(copied[relation], copied[relation])
                if current:
                    path, record = current
                    mirror = mirrors.get(key)
                    if not mirror:
                        continue
                    digest = _digest(record)
                    if digest != mirror["digest"]:
                        # That app changed its copy; opening it is enough. Never replace
                        # what it owns, but fill in a title it never had.
                        if _blank(record.get("title")) and not _blank(copied.get("title")):
                            if open_app:
                                stale.add(account_id)
                            else:
                                atomic_json(path, dict(record, title=copied["title"]))
                                changed.add(account_id)
                        continue
                    # An app that is open owns its in-memory record. Never race
                    # its writes; offer a reload so the copy refreshes once it closes.
                    # Only a changed name or archive state is worth quitting Claude for;
                    # activity times change every turn.
                    if open_app:
                        if _sidebar_identity(copied) != _sidebar_identity(record):
                            stale.add(account_id)
                        continue
                    if _digest(copied) == digest:
                        continue
                    atomic_json(path, copied)
                else:
                    path = directory / (copied["sessionId"] + ".json")
                    if path.exists():
                        # A native view ID collision must not replace either chat.
                        if not _uuid(key):
                            unreadable += 1
                            continue
                        copied = dict(copied, sessionId="local_" + key)
                        path = directory / (copied["sessionId"] + ".json")
                    if not _create(path, copied):
                        continue
                records[key] = (path, copied)
                mirrors[key] = {"digest": _digest(copied), "file": path.name, "source": source_id}
                changed.add(account_id)
            previous["seen"] = sorted(records)
            counts[account_id] = len(records)
            selected = next((record for _, record in records.values()
                if record["sessionId"] == account.get("selectedSessionId") and not record.get("isArchived")), {})
            resume_ids[account_id] = selected.get("cliSessionId")
            if account_id in changed:
                # This is only a rebuildable hint. The records' archive flags
                # remain authoritative for Claude's next complete catalog load.
                (directory / "archived-sessions.idx").unlink(missing_ok=True)
        atomic_json(manifest_path, manifest)
        if next_cache != cache or cache_document.get("schema") != HISTORY_CACHE_SCHEMA:
            atomic_json(cache_path, {"schema": HISTORY_CACHE_SCHEMA, "records": next_cache})
        def update(current):
            current["desktop"]["historyUnreadableRecords"] = unreadable
            for account in current["accounts"]:
                if account["id"] in counts:
                    account["historySessionCount"] = counts[account["id"]]
                    account["historyResumeSessionId"] = resume_ids[account["id"]]
                    if account["id"] in changed | stale and account.get("desktopPid"):
                        account["historyPendingReload"] = True
        store.mutate(update)


def live_writers(store, session_id):
    writers = []
    for account in store.state()["accounts"]:
        root = Path(account["configDir"]).expanduser().resolve()
        for path in (root / "sessions").glob("*.json"):
            record = read_json(path, {})
            if record.get("sessionId") != session_id or not process_alive(record.get("pid")):
                continue
            actual = subprocess.run(["/bin/ps", "-p", str(record["pid"]), "-o", "lstart="],
                env=dict(os.environ, TZ="UTC", LC_ALL="C"), capture_output=True, text=True, timeout=3).stdout.strip()
            if not actual or (record.get("procStart") and
                    " ".join(actual.split()) != " ".join(str(record["procStart"]).split())):
                continue
            started = parsedate(actual)
            if started is None:
                raise RelayError("The conversation’s process identity could not be verified.")
            writers.append({"accountId": account["id"], "config": root, "label": account["label"], "pid": record["pid"],
                "started": calendar.timegm(started), "status": record.get("status")})
    return writers


def conflicting_writer(store, session_id, config):
    manifest = read_json(store.root / "history-index.json", {})
    if session_id not in manifest.get("sessions", {}):
        return None
    writers = live_writers(store, session_id)
    foreign = [writer for writer in writers if writer["config"] != config]
    if not foreign:
        return None
    active = next((writer for writer in foreign if writer["status"] != "idle"), None)
    # Native history browsing may open idle SDK copies in both accounts. The
    # oldest verified engine stays usable; younger idle copies cannot deadlock
    # it. A busy foreign writer always takes precedence over an idle copy.
    owner = active or min(writers, key=lambda writer: (writer["started"], writer["pid"]))
    if owner["config"] != config:
        return "This conversation is open in %s. Open that account in Relay, then use Switch to move it before sending another prompt here." % owner["label"]
    return None
