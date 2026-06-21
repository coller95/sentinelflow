#!/usr/bin/env python3
"""run.py — the WC3 CLI entry: resolve a named plan + roster, call the core runner.

The thin app-side spawn target. It owns no orchestration logic (that is DATA in
plans.py) and no execution logic (that is core/runner.py) — it just maps a CLI
invocation to a (plan, roster) and hands off to `run_plan`. The dashboard spawns
this; `sf` may too.

  run.py game <name>                -> roster {"self": (name, 0)}
  run.py recon [host ho join jo]    -> roster {"host": (h, ho), "join": (j, jo)}
                                       (defaults sf1 11 sf2 12)
  run.py play  [host ho join jo]    -> SAME roster as recon (the autonomous offline
                                       self-host + in-game routine; defaults sf1 11 sf2 12)

Exit code is the runner's (0 ok, 1 aborted, 2 usage).
"""
from __future__ import annotations

import os
import sys

# add lib/service (the package root) so `from core.*` / `from apps.*` resolve.
_SVC = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _SVC not in sys.path:
    sys.path.insert(0, _SVC)

from core.runner import run_plan  # noqa: E402

from apps.wc3.plans import get_plan  # noqa: E402


def main(argv: list[str]) -> int:
    """`run.py <plan> [args...]` — `game <name>`, `recon`/`play [host ho join jo]`."""
    if len(argv) < 2:
        print("usage: run.py game <name> | recon|play [host ho join jo]", file=sys.stderr)
        return 2
    plan_name = argv[1]
    args = argv[2:]

    if plan_name == "game":
        if not args:
            print("usage: run.py game <name>", file=sys.stderr)
            return 2
        roster: dict[str, tuple[str, int]] = {"self": (args[0], 0)}
    elif plan_name in ("recon", "play"):
        # `play` is the autonomous offline self-host: the SAME 2-instance {host, join}
        # roster as recon (recon brings both to in_game; play then plays the host).
        host = args[0] if len(args) > 0 else "sf1"
        host_octet = int(args[1]) if len(args) > 1 else 11
        join = args[2] if len(args) > 2 else "sf2"
        join_octet = int(args[3]) if len(args) > 3 else 12
        roster = {"host": (host, host_octet), "join": (join, join_octet)}
    else:
        # any other named plan defaults to a single "self" instance from arg 0.
        if not args:
            print(f"usage: run.py {plan_name} <name>", file=sys.stderr)
            return 2
        roster = {"self": (args[0], 0)}

    plan = get_plan(plan_name)
    return run_plan(plan, roster)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
