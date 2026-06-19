#!/usr/bin/env python3
"""play.py — the autopilot RUNNER: execute a plan (the intention) on one instance.

The single-instance sibling of orchestrate.py. Where orchestrate drives the
cross-instance recon, play runs ONE instance through a declared plan (plans.py) —
the same-every-game flow, no human except the host's Start. A CLIENT of the
per-instance service (owns no devices): for each PlayStep it kicks the named
behaviour over HTTP and gates on a phase tag, reusing orchestrate's proven client
helpers (run_behaviour = POST /behaviour + poll; wait_tag = poll /phase).

The runner carries NO game logic — the PLAN is the policy. Adding/altering the
opening is editing plans.py, never this file.

Invoked as `play.py <name> [plan]` (default plan "game"); `sf play` execs this.
Exit 0 == the plan ran to completion.
"""
from __future__ import annotations

import os
import sys

# add lib/service (the package root) so `from core.*` / `from apps.*` resolve.
_SVC = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _SVC not in sys.path:
    sys.path.insert(0, _SVC)

from apps.wc3.orchestrate import (  # noqa: E402
    Client,
    make_client,
    run_behaviour,
    tag_of,
    wait_tag,
)
from apps.wc3.plans import PlayStep, get_plan  # noqa: E402


def _log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def run_step(c: Client, step: PlayStep) -> bool:
    """Run one PlayStep: the behaviour (if any), then gate on `until` (if any).
    True == the step satisfied. A pure-wait step (flow None) just gates on `until`."""
    if step.flow is not None:
        _log(f">> [{c.name}] {step.label}: behaviour {step.flow}"
             + (f" {step.goal}" if step.goal else ""))
        out = run_behaviour(c, step.flow, step.goal, timeout=step.timeout)
        if not out.get("ok"):
            _log(f"!! [{c.name}] {step.label}: behaviour {step.flow} failed "
                 f"({out.get('reason', 'no reason')})")
            return False
    if step.until is not None:
        _log(f">> [{c.name}] {step.label}: waiting for phase '{step.until}' "
             f"(up to {step.timeout:.0f}s)")
        if not wait_tag(c, step.until, step.timeout):
            _log(f"!! [{c.name}] {step.label}: never reached '{step.until}' "
                 f"(tag={tag_of(c)})")
            return False
    return True


def run_plan(c: Client, plan: list[PlayStep]) -> int:
    """Run `plan` step by step on instance `c`. A failed REQUIRED step aborts (exit
    1); a failed optional step logs and continues. Returns a process exit code."""
    for step in plan:
        if not run_step(c, step):
            if step.required:
                _log(f"!! [{c.name}] plan aborted at '{step.label}'")
                return 1
            _log(f"   [{c.name}] '{step.label}' optional — continuing")
    _log(f">> [{c.name}] plan complete")
    return 0


def play(name: str, plan_name: str = "game") -> int:
    """Run a named plan on instance `name`. The instance must already be UP and at
    main_menu (bring it up with `sf up <name> <octet>` first)."""
    plan = get_plan(plan_name)
    c = make_client(name)
    _log(f">> [{name}] play: plan '{plan_name}' ({len(plan)} steps)")
    return run_plan(c, plan)


def main(argv: list[str]) -> int:
    """`play.py <name> [plan]` — default plan 'game'. `sf play <name>` execs this."""
    if len(argv) < 2:
        _log("usage: play.py <name> [plan]")
        return 2
    name = argv[1]
    plan_name = argv[2] if len(argv) > 2 else "game"
    return play(name, plan_name)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
