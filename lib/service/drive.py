#!/usr/bin/env python3
"""drive.py — phase-driven behaviour: navigate one instance to a goal screen.

The driver is page-driven, not a hardcoded coordinate script (see CLAUDE.md):
each loop it captures the live frame, derives the phase, and clicks the anchor
that advances toward the goal — reading the click target off the frame, never a
fixed coord. Screens that shift (menus/lobby) and the time-bounded survival
state therefore can't desync it.

Goal: HOST a game to reach `in_game` on a single instance (the Dark map's
computer slot counts as the required opponent).

    main_menu --[Local Area Network]--> lan --[Create Game]--> map_select
              --[Create Game]--> lobby --[Start Game]--> loading --> in_game

`dialog` (an error/confirm popup) is dismissed via btn_ok first, whatever screen
it covers. `loading`/`unknown` are transient (mid-animation or the map loading
screen) → wait and re-read. If a phase doesn't change after several tries the
driver bails rather than clicking blindly forever.

Phase + click go through the control service (lib/sfctl.py -> service.py): one
`phase --json` gives the phase and the live anchor coords (preloaded templates,
no per-call cv2). Run via `sf drive <name>` (sets SF_NAME).

    SF_NAME=sf1 drive.py [GOAL]      GOAL defaults to in_game
"""
import os
import sys
import time
import json
import subprocess
from typing import cast

from detect import Found

LIB = os.path.dirname(os.path.abspath(__file__))
SFCTL = [sys.executable, os.path.join(LIB, "sfctl.py")]

# What to click to advance FROM each phase toward hosting. The value is an
# anchor name; its live coordinates come from the frame, so nothing is hardcoded.
ADVANCE: dict[str, str] = {
    "main_menu":  "btn_local_area_network",
    "lan":        "btn_create_game",
    "map_select": "btn_create_game",
    "lobby":      "btn_start_game",
}
# Seconds to wait after clicking out of a phase, before re-reading. Start Game
# kicks off the map load (tens of seconds); the rest are quick transitions.
SETTLE: dict[str, float] = {"lobby": 25.0}
SETTLE_DEFAULT = 2.0

WAIT_PHASES = {"loading", "unknown"}  # transient — wait, don't act
MAX_STEPS = 40                        # hard cap on loop iterations
STUCK_LIMIT = 6                       # same non-advancing phase N times → bail


def click(x: int, y: int) -> None:
    subprocess.run([*SFCTL, "click", str(x), str(y)], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def read_phase() -> tuple[str, float, Found]:
    # One service call: phase + live anchor coords (preloaded templates).
    out = subprocess.run([*SFCTL, "phase", "--json"], check=True,
                         capture_output=True, text=True).stdout
    d = cast("dict[str, object]", json.loads(out))
    return (cast(str, d["phase"]), cast(float, d["score"]),
            cast(Found, d.get("anchors", {})))


def main(argv: list[str]) -> int:
    goal = argv[1] if len(argv) > 1 else "in_game"
    last, stuck = None, 0

    for step in range(1, MAX_STEPS + 1):
        phase, score, found = read_phase()
        print(f"[{step:02d}] {phase} ({score:.2f})", flush=True)

        if phase == goal:
            print(f"reached {goal}", flush=True)
            return 0

        # Stuck-detection: count consecutive identical phases that didn't move us
        # on. A real load (loading/unknown) is allowed to dwell; an actionable
        # phase that keeps recurring means our click isn't landing → bail.
        if phase == last and phase not in WAIT_PHASES:
            stuck += 1
            if stuck >= STUCK_LIMIT:
                print(f"!! stuck in {phase} ({stuck}x) — giving up", file=sys.stderr)
                return 1
        else:
            stuck = 0
        last = phase

        if phase == "dialog":                 # popup over any screen — clear it first
            a = found.get("btn_ok")
            if a:
                click(a["cx"], a["cy"])
            time.sleep(SETTLE_DEFAULT)
            continue

        if phase in WAIT_PHASES:               # transient — let it settle
            time.sleep(SETTLE_DEFAULT)
            continue

        target = ADVANCE.get(phase)
        if not target:
            print(f"!! no advance rule for {phase} — giving up", file=sys.stderr)
            return 1
        a = found.get(target)
        if not a:                              # rule's button not on the frame yet
            time.sleep(SETTLE_DEFAULT)
            continue
        click(a["cx"], a["cy"])
        time.sleep(SETTLE.get(phase, SETTLE_DEFAULT))

    print(f"!! exhausted {MAX_STEPS} steps without reaching {goal}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
