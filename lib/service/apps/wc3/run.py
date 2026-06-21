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
                                       self-host + in-game routine; defaults sf1 11 sf2 12).
                                       LOOPS: re-hosts a fresh game each time a side is
                                       wiped (routine hits `defeat`). SF_PLAY_MAX_GAMES
                                       caps it (0 == forever).

Exit code is the runner's (0 ok, 1 aborted, 2 usage).
"""
from __future__ import annotations

import os
import subprocess
import sys

# add lib/service (the package root) so `from core.*` / `from apps.*` resolve.
_SVC = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _SVC not in sys.path:
    sys.path.insert(0, _SVC)

from core.runner import run_plan  # noqa: E402

from apps.wc3.plans import get_plan  # noqa: E402

# the repo root holds the `sf` lifecycle CLI (lib/service -> ../.. -> root).
_SF = os.path.join(os.path.dirname(os.path.dirname(_SVC)), "sf")
# How many games the offline `play` loop runs before stopping. 0 == forever (the
# autonomous-offline default — the daemon/Ctrl-C bounds it); a positive N caps it.
_PLAY_MAX_GAMES = int(os.environ.get("SF_PLAY_MAX_GAMES", "0"))


def _down(name: str) -> None:
    """Lifecycle `sf down <name>` (kill the stack, keep the prefix) — the between-
    games RESET so the next play boots from a clean main_menu."""
    subprocess.run([_SF, "down", name], check=False, timeout=60,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _play_loop(roster: dict[str, tuple[str, int]]) -> int:
    """Autonomous OFFLINE self-play, looped. Run the play plan (self-host -> both
    in_game -> routine on the host); when the routine RETURNS the game is over (it
    hit a stop_tag — `defeat` when the side is wiped, now a real detected phase), so
    DOWN both instances and re-run from a fresh boot. Reboot is deterministic — it
    sidesteps any defeat->score->lan navigation and the question of where each
    instance landed at game-end. Loops _PLAY_MAX_GAMES times (0 == forever)."""
    plan = get_plan("play")
    game = 0
    while True:
        game += 1
        print(f">> [play-loop] game {game} starting", flush=True)
        rc = run_plan(plan, roster)
        print(f">> [play-loop] game {game} ended (rc={rc}); resetting instances", flush=True)
        if _PLAY_MAX_GAMES and game >= _PLAY_MAX_GAMES:
            return rc
        for name, _octet in roster.values():
            _down(name)                       # clean slate -> the next boot starts at main_menu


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

    if plan_name == "play":
        # the offline self-play LOOP: re-host a fresh game each time the routine
        # ends (the side was wiped -> `defeat`). recon/game run ONCE (below).
        return _play_loop(roster)

    plan = get_plan(plan_name)
    return run_plan(plan, roster)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
