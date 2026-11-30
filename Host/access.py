"""Reaching Relay Host from another Mac, and this Mac's own name and kind, which the other Macs show.

Relay Host listens on 127.0.0.1 only. Another Mac reaches it over Tailscale: `tailscale serve` publishes the API on the
tailnet with HTTPS, at https://<this Mac>.<tailnet>.ts.net, and nothing goes on the public internet. status() reads how
that stands, from the Tailscale CLI, and enable() runs `tailscale serve` once everything it needs is there. Each answer
says what's missing in words a person can act on.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
from typing import Optional

from Host import HostError

log = logging.getLogger("relay.host")

TAILSCALE_APP = Path("/Applications/Tailscale.app/Contents/MacOS/Tailscale")
READ_SECONDS = 8.0
# `tailscale serve` waits, rather than fails, while Serve is off for the tailnet: it prints a link to turn it on and
# polls. Past this it's stopped, and the link it printed is passed on.
SERVE_SECONDS = 20.0
HTTPS_PORT = 443
LINK = re.compile(r"https://login\.tailscale\.com/\S+")

INSTALL = ("Install Tailscale on this Mac and on each Mac you'll use Relay from, signed in to the same account. "
           "Relay reaches this Mac over Tailscale, and nothing on the public internet.")


def binary() -> Optional[str]:
    """The Tailscale CLI: the app's own, which talks to the app, else one on the PATH."""
    if TAILSCALE_APP.exists():
        return str(TAILSCALE_APP)
    return shutil.which("tailscale")


def _run(cli: str, args: list, timeout: float) -> subprocess.CompletedProcess:
    """The CLI, as from a terminal: Tailscale.app's binary acts as its CLI only with TERM set, and otherwise tries to
    open the app ("The Tailscale GUI failed to start"), as it does under launchd, whose jobs have no TERM."""
    env = dict(os.environ, TERM=os.environ.get("TERM") or "dumb")
    return subprocess.run([cli, *args], capture_output=True, text=True, timeout=timeout, env=env)


def _json(cli: str, args: list) -> Optional[dict]:
    try:
        result = _run(cli, args, READ_SECONDS)
        value = json.loads(result.stdout) if result.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _proxy(serve: Optional[dict], dns: str) -> Optional[str]:
    """What the tailnet name's HTTPS root is published as, or None when nothing is."""
    web = (serve or {}).get("Web") or {}
    site = web.get(f"{dns}:{HTTPS_PORT}") if isinstance(web, dict) else None
    handlers = (site or {}).get("Handlers") if isinstance(site, dict) else None
    root = (handlers or {}).get("/") if isinstance(handlers, dict) else None
    if isinstance(root, dict):
        return root.get("Proxy") or root.get("Path") or root.get("Text") or "something else"
    return None


def _ours(proxy: Optional[str], port: int) -> bool:
    return proxy in (f"http://127.0.0.1:{port}", f"http://localhost:{port}", f"127.0.0.1:{port}",
                     f"localhost:{port}", f"http://127.0.0.1:{port}/", f"http://localhost:{port}/")


def status(port: int) -> dict:
    """How another Mac can reach this host: `state` is `on` (published, at `address`), `ready` (enable() can publish
    it), or `unavailable`, with `reason` (missing, stopped, signed_out, no_https, taken, error) and `detail`, a sentence
    that says what to do. `address` is the tailnet HTTPS address whenever Tailscale knows it."""
    cli = binary()
    if cli is None:
        return {"state": "unavailable", "reason": "missing", "address": None, "detail": INSTALL}
    found = _json(cli, ["status", "--json"])
    if found is None:
        return {"state": "unavailable", "reason": "error", "address": None,
                "detail": "Relay couldn't read Tailscale's status. Open Tailscale and check that it's running."}
    backend = found.get("BackendState")
    if backend in ("NeedsLogin", "NeedsMachineAuth"):
        return {"state": "unavailable", "reason": "signed_out", "address": None,
                "detail": "Sign in to Tailscale on this Mac, with the account your other Macs use."}
    if backend != "Running":
        return {"state": "unavailable", "reason": "stopped", "address": None,
                "detail": "Tailscale isn't connected on this Mac. Open Tailscale and connect."}
    dns = str((found.get("Self") or {}).get("DNSName") or "").rstrip(".")
    if not dns:
        return {"state": "unavailable", "reason": "error", "address": None,
                "detail": "Tailscale didn't say this Mac's name on the tailnet. Turn on MagicDNS in Tailscale's admin "
                          "console, under DNS."}
    address = f"https://{dns}"
    if not found.get("CertDomains"):
        return {"state": "unavailable", "reason": "no_https", "address": address,
                "detail": "Turn on HTTPS for your tailnet: in Tailscale's admin console, open DNS and enable HTTPS "
                          "Certificates. Then try again."}
    proxy = _proxy(_json(cli, ["serve", "status", "--json"]), dns)
    if _ours(proxy, port):
        return {"state": "on", "reason": None, "address": address, "detail": None}
    if proxy is not None:
        return {"state": "unavailable", "reason": "taken", "address": address,
                "detail": f"Tailscale already publishes {proxy} at {address}. Relay needs that address: remove it "
                          f"with tailscale serve --https={HTTPS_PORT} off, then try again."}
    return {"state": "ready", "reason": None, "address": address,
            "detail": f"Relay publishes this Mac's Relay Host at {address}, to your tailnet only."}


def enable(port: int) -> dict:
    """Publish the API on the tailnet with `tailscale serve`, and return the status after. HostError (409) when it
    can't be: what's missing, in the status's words, or what Tailscale said."""
    before = status(port)
    if before["state"] == "on":
        return before
    if before["state"] != "ready":
        raise HostError(before["detail"], 409)
    cli = binary()
    try:
        ran = _run(cli, ["serve", "--bg", f"--https={HTTPS_PORT}", f"http://127.0.0.1:{port}"], SERVE_SECONDS)
        said = f"{ran.stdout}\n{ran.stderr}"
        failed = ran.returncode != 0
    except subprocess.TimeoutExpired as waited:
        said = "\n".join(part.decode(errors="replace") if isinstance(part, bytes) else (part or "")
                         for part in (waited.stdout, waited.stderr))
        failed = True
    except OSError as error:
        raise HostError(f"Relay couldn't run Tailscale: {error}.", 409) from None
    if failed:
        turn_on = LINK.search(said)
        if turn_on:
            raise HostError(f"Turn on Tailscale Serve for your tailnet at {turn_on.group(0)}, then try again.", 409)
        last = next((line.strip() for line in reversed(said.splitlines()) if line.strip()), "")
        raise HostError("Tailscale couldn't publish Relay Host" + (f": {last}" if last else "."), 409)
    after = status(port)
    log.info("published Relay Host on the tailnet at %s", after.get("address"))
    return after


# This Mac

_machine: Optional[dict] = None
_machine_lock = threading.Lock()


def _text(args: list) -> Optional[str]:
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=READ_SECONDS)
    except (OSError, subprocess.SubprocessError):
        return None
    out = result.stdout.strip()
    return out if result.returncode == 0 and out else None


def machine() -> dict:
    """This Mac's name, as Sharing settings has it ("Charles's Mac mini"), and its kind ("Mac mini", "MacBook Pro"),
    read once per process: the other Macs show both, and pick its picture by the kind."""
    global _machine
    with _machine_lock:
        if _machine is None:
            model = None
            profile = _text(["/usr/sbin/system_profiler", "SPHardwareDataType", "-json"])
            try:
                model = json.loads(profile)["SPHardwareDataType"][0].get("machine_name") if profile else None
            except (ValueError, KeyError, IndexError, TypeError):
                model = None
            name = _text(["/usr/sbin/scutil", "--get", "ComputerName"])
            _machine = {"name": name, "model": model if isinstance(model, str) else None}
        return dict(_machine)


def where() -> str:
    """The Mac Relay Host runs on, as its notices name it to a screen on any Mac: its own name, "Charles's MacBook Pro",
    or "the Mac that runs Relay" when it can't be read."""
    return machine().get("name") or "the Mac that runs Relay"
