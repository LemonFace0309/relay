from __future__ import annotations

import argparse
import contextlib
import fcntl
import importlib
import os
import signal
from pathlib import Path
import sys

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from Contracts import claude  # noqa: E402
from Contracts.c6_background_signin import cleanup_agent  # noqa: E402
from Contracts.report import Context, ContractResult, render_table, write_results  # noqa: E402
from Contracts.sandbox import make_plan, make_sandbox, seed_trust, write_overlay  # noqa: E402
from Contracts.tmux_session import BG_SOCKET, SOCKET, TMUX_FLOOR, Tmux, tmux_version  # noqa: E402

MODULES = {"C1": "c1_prompt_delivery", "C2": "c2_approvals", "C3": "c3_live_progress",
           "C4": "c4_cross_plan_resume", "C5": "c5_usage_signal", "C6": "c6_background_signin"}
PLAN_IDS = ("a", "b")
SUBSCRIPTION_LOGIN = "claude.ai"  # authMethod for a Claude subscription sign-in
RECORDER_LOG = "recorder-errors.log"
RECORDER_LOG_KEEP = 4000
# Ignored while the servers are being killed, so a second Ctrl+C or a closing terminal can't cut cleanup short.
CLEANUP_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
# One run at a time per user, whatever its --root and however it was started: the tmux servers' names are fixed,
# and a GUI session and an SSH login see different $TMPDIRs, so the lock lives in the user's Library.
LOCK_PATH = Path.home() / "Library" / "Caches" / "relay-contracts.lock"


class RunInProgress(Exception):
    def __init__(self, pid: str):
        super().__init__(pid)
        self.pid = pid


@contextlib.contextmanager
def run_lock(path: Path):
    """Hold the suite's run lock, or raise RunInProgress with the holder's pid. Every run, --check included, starts by
    stopping the suite's tmux servers and rewriting the sandbox's settings, which would break a run in progress.
    flock's lock goes when its process does, however that process ends."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RunInProgress(os.pread(fd, 32, 0).decode(errors="replace").strip() or "unknown") from None
        os.ftruncate(fd, 0)
        os.pwrite(fd, str(os.getpid()).encode(), 0)
        yield
    finally:
        os.close(fd)


def preflight(plans: dict[str, Path], tmux_bin: str = "tmux") -> list[str]:
    problems = []
    try:
        version = tmux_version(tmux_bin)
        if version < TMUX_FLOOR:
            problems.append("tmux %d.%d is too old: need %d.%d or newer."
                            % (version + TMUX_FLOOR))
    except Exception as e:
        problems.append(f"tmux not usable: {type(e).__name__}: {e}")
    try:
        claude.claude_bin()
    except Exception as e:
        problems.append(f"claude not found: {e}")
        return problems
    emails = {}
    for plan_id, plan_dir in plans.items():
        status = claude.auth_status(plan_dir)
        if not status.get("loggedIn"):
            problems.append(f"Plan {plan_id} isn't signed in. Run: {claude.signin_command(plan_dir)}")
            continue
        method = status.get("authMethod")
        if method is not None and method != SUBSCRIPTION_LOGIN:
            problems.append(f"Plan {plan_id} is signed in with {method}, not a Claude subscription. "
                            f"Run: {claude.signin_command(plan_dir)}")
        if status.get("email"):
            # Relay tells accounts apart by email and organization: one email can hold a personal plan and a Team seat.
            emails[plan_id] = (str(status["email"]).lower(), status.get("orgId"))
    if len(emails) == len(plans) > 1 and len(set(emails.values())) == 1:
        # The contracts compare two subscriptions; the same account twice proves nothing about a move between them.
        last = list(plans)[-1]
        problems.append(f"Plans {' and '.join(plans)} are signed in to the same account. Sign plan {last} in to "
                        f"your other account: {claude.signin_command(plans[last])}")
    return problems


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except FileNotFoundError:
        return 0


def run_one(contract_id: str, ctx: Context) -> ContractResult:
    log = ctx.sandbox.events / RECORDER_LOG
    before = _size(log)
    try:
        module = importlib.import_module(f"Contracts.{MODULES[contract_id]}")
        result = module.run(ctx)
    except Exception as e:
        result = ContractResult(contract_id, "ERROR", {}, f"harness error: {type(e).__name__}: {e}")
    if _size(log) != before:
        # The recorder failed during this contract, so a missing record may be the harness's fault.
        with open(log, "rb") as f:
            f.seek(before if _size(log) > before else 0)
            new = f.read().decode("utf-8", errors="replace")
        observed = {**result.observed, "recorder_errors": new[-RECORDER_LOG_KEEP:]}
        was = f"{result.status}: {result.notes}" if result.notes else result.status
        result = ContractResult(result.id, "ERROR", observed,
                                f"the recorder logged errors during this contract (was {was})")
    return result


class _Terminated(BaseException):
    def __init__(self, code: int):
        super().__init__(code)
        self.code = code


def _raise_terminated(signum, frame):
    raise _Terminated(128 + signum)


def _kill_servers(tmuxes: list[Tmux]) -> None:
    for t in tmuxes:
        try:
            t.kill_server()
        except Exception as e:
            print(f"Could not stop tmux server {t.socket}: {e}", file=sys.stderr)


def _cleanup(tmuxes: list[Tmux], root: Path) -> None:
    _kill_servers(tmuxes)
    try:
        cleanup_agent(root)
    except Exception as e:
        print(f"Could not remove the C6 LaunchAgent: {e}", file=sys.stderr)


def _version_changed(results: list[ContractResult], version: str, now: str) -> list[ContractResult]:
    note = (f"Claude Code changed from {version} to {now} during the run, so no result here is valid "
            f"for either version; run again")
    return [ContractResult(r.id, "ERROR", {**r.observed, "status_before_version_check": r.status,
                                           "notes_before_version_check": r.notes}, note) for r in results]


def _contracts(ids: list[str], ctx: Context, tmuxes: list[Tmux], binary: str) -> int:
    results: list[ContractResult] = []
    previous: dict = {}
    try:
        for sig in (signal.SIGTERM, signal.SIGHUP):
            previous[sig] = signal.signal(sig, _raise_terminated)
        version = claude.claude_version(binary)
        print(f"Claude Code {version}: {binary}", flush=True)
        ctx.claude_version = version
        for contract_id in ids:
            results.append(run_one(contract_id, ctx))
        try:
            now = claude.claude_version(binary)
        except Exception as e:
            now = f"unknown ({type(e).__name__}: {e})"
        if now != version:
            results = _version_changed(results, version, now)
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return 130
    except _Terminated as e:
        print("Terminated.", file=sys.stderr)
        return e.code
    finally:
        held = {sig: signal.signal(sig, signal.SIG_IGN) for sig in CLEANUP_SIGNALS}
        try:
            _cleanup(tmuxes, ctx.sandbox.root)
        finally:
            for sig in CLEANUP_SIGNALS:
                signal.signal(sig, previous.get(sig, held[sig]))
    path, kept = write_results(results, version, REPO / "Contracts" / "results")
    print(render_table(results))
    for line in kept:
        print(line)
    print(f"Results: {path}")
    return 0 if all(r.status == "PASS" for r in results) else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="Contracts.run")
    parser.add_argument("contracts", nargs="*", metavar="ID")
    parser.add_argument("--long", action="store_true")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--root", type=Path)
    args = parser.parse_args(argv)
    ids = args.contracts or list(MODULES)
    unknown = [i for i in ids if i not in MODULES]
    if unknown:
        parser.error("unknown contract(s): " + ", ".join(unknown))

    pinned = claude.pin_problem(os.environ.get(claude.BIN_ENV))
    if pinned:
        print(pinned)
        return 2
    try:
        with run_lock(LOCK_PATH):
            return _locked_main(args, ids)
    except RunInProgress as e:
        print(f"A contract run is in progress (pid {e.pid}). Try again when it finishes.")
        return 2
    except OSError as e:
        print(f"Couldn't take the run lock at {LOCK_PATH}: {e}")
        return 2


def _locked_main(args: argparse.Namespace, ids: list[str]) -> int:
    sb = make_sandbox(args.root)
    plans = {plan_id: make_plan(sb, plan_id) for plan_id in PLAN_IDS}
    for plan_dir in plans.values():
        seed_trust(plan_dir, sb.project)
    write_overlay(sb)
    tmuxes = [Tmux(SOCKET), Tmux(BG_SOCKET)]
    _cleanup(tmuxes, sb.root)

    # Resolve the binary once: every launch in this run, the background probe's too, uses it.
    saved = os.environ.get(claude.BIN_ENV)
    try:
        try:
            binary = claude.claude_bin()
        except Exception:
            binary = ""  # preflight reports it
        else:
            os.environ[claude.BIN_ENV] = binary
        problems = preflight(plans)
        if problems:
            for problem in problems:
                print(problem)
            return 2
        if args.check:
            print("Ready")
            return 0
        ctx = Context(sandbox=sb, tmux=tmuxes[0], plans=plans, long=args.long, claude_bin=binary)
        return _contracts(ids, ctx, tmuxes, binary)
    finally:
        if saved is None:
            os.environ.pop(claude.BIN_ENV, None)
        else:
            os.environ[claude.BIN_ENV] = saved


if __name__ == "__main__":
    sys.exit(main())
