"""Claude Code releases: find the newest, download it into Relay's own folder, verify it, prune old copies, and say
which version a binary is, run as Relay runs every claude (version_of).

Relay pins its own binary under `root` (cfg.releases) because Claude Code's installer deletes old versions
from ~/.local/share/claude/versions. Nothing here writes outside `root`.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Optional
import urllib.request

from Contracts.claude import base_env
from Host import HostError

BASE = "https://downloads.claude.ai/claude-code-releases"
PLATFORM = "darwin-arm64"
_VERSION = re.compile(r"^\d+(\.\d+)*$")


def fetch_bytes(url: str, timeout: float = 600) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "Relay-Host"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read()
    except OSError:  # URLError, HTTPError and timeouts are all OSErrors
        raise HostError("Couldn't reach Claude's release server.") from None


def _key(version: str):
    return tuple(int(part) for part in version.split("."))


def is_version(text: str) -> bool:
    """Whether the text is a Claude Code version, such as 2.1.332, and nothing else."""
    return bool(_VERSION.fullmatch(text))


def newer(a: str, b: str) -> bool:
    return _key(a) > _key(b)


def version_of(binary: Optional[str], run=subprocess.run) -> Optional[str]:
    """The version a Claude Code binary reports, run as Relay runs it (env -i, with Contracts.claude's environment),
    or None when it doesn't run or says something else."""
    if not binary:
        return None
    try:
        env = [f"{k}={v}" for k, v in base_env().items()]
        words = run(["/usr/bin/env", "-i", *env, binary, "--version"], capture_output=True, text=True,
                    timeout=20).stdout.split()
    except (OSError, subprocess.SubprocessError):
        return None
    return words[0] if words and is_version(words[0]) else None


def latest(fetch=fetch_bytes) -> str:
    version = fetch(f"{BASE}/latest").decode("utf-8", "replace").strip()
    if not _VERSION.match(version):
        raise HostError("Claude's release server gave an answer Relay doesn't understand.")
    return version


def download(version: str, root: Path, fetch=fetch_bytes, run=subprocess.run) -> Path:
    if not _VERSION.match(version):
        raise HostError(f"{version} isn't a Claude Code version.")
    folder = root / version
    path = folder / "claude"
    made = []  # what this call created, newest last, so a failure removes only that
    try:
        try:
            entry = json.loads(fetch(f"{BASE}/{version}/manifest.json"))["platforms"][PLATFORM]
            wanted_size, wanted_sum = int(entry["size"]), str(entry["checksum"]).lower()
        except (KeyError, ValueError, TypeError):
            raise HostError(f"Claude's release information for {version} wasn't readable.") from None
        data = fetch(f"{BASE}/{version}/{PLATFORM}/claude")
        if len(data) != wanted_size or hashlib.sha256(data).hexdigest() != wanted_sum:
            raise HostError("The download didn't match Claude's checksum.")
        if not folder.exists():
            folder.mkdir(parents=True)
            made.append(folder)
        temporary = folder / ".claude.download"
        made.append(temporary)
        temporary.write_bytes(data)
        os.chmod(temporary, 0o755)
        made.append(path)
        os.replace(temporary, path)
        if version_of(str(path), run) != version:  # as a pinned one is checked: nothing of the host's own reaches it
            raise HostError(f"The downloaded Claude Code {version} didn't run, so Relay didn't keep it.")
        return path
    except BaseException:
        for item in reversed(made):
            if item.is_dir():
                shutil.rmtree(item, ignore_errors=True)
            else:
                item.unlink(missing_ok=True)
        raise


def kept(root: Path) -> list[str]:
    """The versions with a folder of their own under root, oldest first."""
    if not root.is_dir():
        return []
    return sorted((p.name for p in root.iterdir() if p.is_dir() and not p.is_symlink() and _VERSION.match(p.name)),
                  key=_key)


def prune(root: Path, keep: set[str]) -> list[str]:
    removed = sorted(name for name in kept(root) if name not in keep)
    for name in removed:
        shutil.rmtree(root / name)
    return removed
