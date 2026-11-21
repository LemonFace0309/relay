from __future__ import annotations

import argparse
import importlib
import signal
from pathlib import Path
import sys

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from Contracts import claude  # noqa: E402
from Contracts.report import Context, ContractResult, render_table, write_results  # noqa: E402
from Contracts.sandbox import make_plan, make_sandbox, seed_trust, write_overlay  # noqa: E402
from Contracts.tmux_session import BG_SOCKET, SOCKET, TMUX_FLOOR, Tmux, tmux_version  # noqa: E402

MODULES = {"C1": "c1_prompt_delivery", "C2": "c2_approvals", "C3": "c3_live_progress",
           "C4": "c4_cross_plan_resume", "C5": "c5_usage_signal", "C6": "c6_background_signin"}
PLAN_IDS = ("a", "b")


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
    for plan_id, plan_dir in plans.items():
        if not claude.auth_status(plan_dir).get("loggedIn"):
            problems.append(f"Plan {plan_id} isn't signed in. Run: {claude.signin_command(plan_dir)}")
    return problems


def run_one(contract_id: str, ctx: Context) -> ContractResult:
    try:
        module = importlib.import_module(f"Contracts.{MODULES[contract_id]}")
        return module.run(ctx)
    except Exception as e:
        return ContractResult(contract_id, "ERROR", {}, f"harness error: {type(e).__name__}: {e}")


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

    sb = make_sandbox(args.root)
    plans = {plan_id: make_plan(sb, plan_id) for plan_id in PLAN_IDS}
    for plan_dir in plans.values():
        seed_trust(plan_dir, sb.project)
    write_overlay(sb)
    tmuxes = [Tmux(SOCKET), Tmux(BG_SOCKET)]
    _kill_servers(tmuxes)

    problems = preflight(plans)
    if problems:
        for problem in problems:
            print(problem)
        return 2
    if args.check:
        print("Ready")
        return 0

    ctx = Context(sandbox=sb, tmux=tmuxes[0], plans=plans, long=args.long)
    results: list[ContractResult] = []
    previous = {sig: signal.signal(sig, _raise_terminated) for sig in (signal.SIGTERM, signal.SIGHUP)}
    try:
        version = claude.claude_version()
        for contract_id in ids:
            results.append(run_one(contract_id, ctx))
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return 130
    except _Terminated as e:
        print("Terminated.", file=sys.stderr)
        return e.code
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        _kill_servers(tmuxes)
    path = write_results(results, version, REPO / "Contracts" / "results")
    print(render_table(results))
    print(f"Results: {path}")
    return 0 if all(r.status == "PASS" for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
