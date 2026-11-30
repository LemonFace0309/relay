"""The settings of Relay Host a screen can change (POST /v1/settings), as the state and the `settings` event carry them.

`keepAwake`: hold the Mac awake while it's on power, for as long as Relay Host runs (Host.power). Off unless asked:
Relay for Mac offers it as it sets up a Mac that stays on, such as a Mac mini.

The automatic move at a usage limit, which an earlier `settings` held, was removed on request on 26 November 2026 and
stays gone: moving is always by hand.
"""
from __future__ import annotations

from Host import HostError
from Host.db import HostDB
from Host.power import SETTING as KEEP_AWAKE

# The API's name for each setting, the key it's stored under, and its type.
FIELDS = {"keepAwake": (KEEP_AWAKE, bool)}


def current(db: HostDB) -> dict:
    return {name: db.setting(key, False) is True for name, (key, kind) in FIELDS.items()}


def change(db: HostDB, body: dict) -> dict:
    """Store the settings the body names, all or none: 400 for one Relay doesn't have, or a value of the wrong type.
    Each change is announced with a `settings` event carrying them all. Returns them all."""
    if not body:
        raise HostError("Name a setting to change: " + ", ".join(FIELDS) + ".", 400)
    for name, value in body.items():
        if name not in FIELDS:
            raise HostError(f"Relay has no setting {name}.", 400)
        if not isinstance(value, FIELDS[name][1]):
            raise HostError(f"{name} is true or false.", 400)
    before = current(db)
    with db.transaction():
        for name, value in body.items():
            db.set_setting(FIELDS[name][0], value)
        after = current(db)
        if after != before:
            db.add_event(None, "settings", {"settings": after})
    return after
