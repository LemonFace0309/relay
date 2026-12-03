"""What a chat is titled by: its first prompt without the @-mentions of files Claude's apps put at its start. A module of
its own, so the database's session object and a notice can read a title as the ingest does."""
from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Optional

MENTION = re.compile(r'@"([^"]*)"\s*|@(\S+)\s*')  # an @-mention of a file: quoted (spaces allowed) or one word
UPLOAD_NAME = re.compile(r"[0-9a-f]{8}-(.+)", re.DOTALL)


def readable_title(prompt: str) -> str:
    """What a chat is titled by, from its first prompt: the prompt without the @-mentions of files at its start, which
    Claude's apps put there for an attachment (`@"/…/uploads/<chat>/4c888deb-Plan.docx" Help me with this`). A prompt
    of only mentions is titled by the first one's file name, without the upload's 8-hex prefix. A mention cut off
    before its closing quote, or an unquoted one cut off by a stored title's limit ("…"), has no name to give, so "".
    An @ anywhere else stays."""
    rest, first, last = prompt.lstrip(), None, None
    while rest.startswith("@"):
        found = MENTION.match(rest) if not rest.startswith('@"') or rest.find('"', 2) > 0 else None
        if found is None:
            if rest.startswith('@"'):
                return ""  # a stored title cut off inside the quotes
            break
        last = found
        if first is None:
            first = found.group(1) if found.group(1) is not None else found.group(2)
        rest = rest[found.end():]
    if rest.strip() or first is None:
        return rest
    if last.group(2) is not None and last.group(2).endswith("\u2026"):
        return ""  # a stored title cut off inside the mention's last word
    path = Path(first)
    upload = UPLOAD_NAME.fullmatch(path.name) if path.parent.parent.name == "uploads" else None
    return upload.group(1) if upload else path.name


def custom_title(transcript: Optional[str]) -> Optional[str]:
    """The chat's own title, as Claude's apps list it: what Claude Code keeps in custom-title.json beside the
    transcript, which Relay names a chat it brings back with and a rename in Claude's apps writes. None without one."""
    if not transcript:
        return None
    try:
        custom = json.loads((Path(transcript).with_suffix("") / "custom-title.json").read_text())
    except (OSError, ValueError):
        return None
    title = custom.get("customTitle") if isinstance(custom, dict) else None
    return " ".join(title.split()) if isinstance(title, str) and title.strip() else None
