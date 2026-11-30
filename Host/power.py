"""Keeping the Mac awake while Relay Host runs, when asked (the keepAwake setting).

A Mac that sleeps takes every Remote Control server and chat off the network, and Claude Code gives up on a server after
about ten minutes without one. With keepAwake on, the host keeps one `caffeinate -s -w <its pid>` running: it holds the
Mac awake while it's on power (a laptop on battery still sleeps), lets the display sleep, and ends by itself when the host
does, however the host ends. Only Relay Host's own process holds one, never a command.
"""
from __future__ import annotations

import logging
import os
import subprocess
import threading
from typing import Optional

from Host.db import HostDB

log = logging.getLogger("relay.host")

CAFFEINATE = "/usr/bin/caffeinate"
SETTING = "keep_awake"


class KeepAwake:
    def __init__(self, db: HostDB, holds: bool = True, command: Optional[list] = None):
        self.db = db
        self.holds = holds  # Relay Host's own process; a command's never holds the Mac awake
        self.command = command or [CAFFEINATE, "-s", "-w", str(os.getpid())]
        self._process: Optional[subprocess.Popen] = None
        self._lock = threading.Lock()

    def wanted(self) -> bool:
        return self.db.setting(SETTING, False) is True

    def holding(self) -> bool:
        with self._lock:
            return self._process is not None and self._process.poll() is None

    def sync(self) -> None:
        """Hold the Mac awake while the setting asks for it, and let go once it doesn't: from the daemon's loop, and at
        once when the setting changes. A caffeinate that ended is started again."""
        if not self.holds:
            return
        want = self.wanted()
        with self._lock:
            alive = self._process is not None and self._process.poll() is None
            if want and not alive:
                try:
                    self._process = subprocess.Popen(self.command, stdin=subprocess.DEVNULL,
                                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    log.info("keeping this Mac awake while it's on power, as asked")
                except OSError as error:
                    self._process = None
                    log.warning("couldn't keep this Mac awake: %s", error)
            elif not want and alive:
                self._stop()
                log.info("letting this Mac sleep again, as asked")

    def stop(self) -> None:
        with self._lock:
            self._stop()

    def _stop(self) -> None:
        process, self._process = self._process, None
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
