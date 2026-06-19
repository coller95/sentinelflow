#!/usr/bin/env python3
"""plans.py — the INTENTION, as data. Every orchestration declared once.

The bot's verbs already exist as named behaviours (drive/join/share/pick_hero/
learn/cast) and the cross-instance recon is just an ordered interleaving of those
verbs across two instances. Both used to be code (play.py + orchestrate.py); they
are the SAME idea — an ordered sequence of phase-gated verbs — so they belong here
as DATA. A generic runner (core/runner.py) executes a `list[Step]`; the plan IS the
policy. Adding/altering an opening is editing this file, never the runner.

A Step (core.runner.Step) targets one instance REF (resolved by the runner's
roster), may BOOT it, run a named BEHAVIOUR (goal optional), and/or GATE on a phase
tag (`until`, incl. the special "!lan"). Coords/keys live in the flows (flows.py) —
the plan only names verbs + gates, so it reads like the intention, not mechanics.
"""
from __future__ import annotations

import os
import sys

# add lib/service (the package root) so `from core.runner import ...` resolves.
_SVC = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _SVC not in sys.path:
    sys.path.insert(0, _SVC)

from core.runner import Step  # noqa: E402

# The JOINER autopilot (single instance, all steps target "self"): the human hosts
# a LAN game; the bot joins and plays the fixed opening. Each step mirrors exactly
# what was hand-driven this session:
#   1. drive to the LAN screen (so the host's game list is visible).
#   2. join — selects the row, clicks Join, AND sets the bot's race to Human
#      (JoinGuard). Then GATE on in_game: the "wait for the human to press Start"
#      beat (long timeout — the human may take a while).
#   3. share units with the ally (F11 -> tick -> Accept).
#   4. pick the frog hero (Clawed; registry-verified barracks).
#   5. learn the 2nd skill (F1 -> learn button -> card cell col2/row1).
#   6. cast stack_buff FOREVER (maintain the +20-all-stats cycle until the game
#      ends). Terminal — runs until defeat/leave; the long timeout reflects that.
GAME_PLAN: list[Step] = [
    Step("to LAN",       behaviour="drive", goal="lan", until="lan", timeout=60),
    Step("join + race",  behaviour="join",  until="in_game", timeout=300),
    Step("share units",  behaviour="share"),
    Step("pick frog",    behaviour="pick_hero", goal="frog"),
    Step("learn skill",  behaviour="learn", goal="F1 2 1"),
    Step("cast forever", behaviour="cast", goal="frog stack_buff forever", timeout=86_400),
]


# The cross-instance RECON: a 2-instance LAN session (host + join). A faithful port
# of orchestrate.recon's ORDER — the joiner must be IN before the host Starts (no
# race), which holds purely by step order:
#   1. boot both instances (infra; gate each on main_menu — the boot gate).
#   2. drive the HOST to its lobby (host behaviour, goal=lobby).
#   3. drive the JOINER to LAN, then run the join behaviour, then VERIFY it left
#      the lan screen ("!lan" — the joiner lobby has no Start so detect reads
#      unknown; "joined" == "left lan").
#   4. host STARTS — only now, joiner confirmed in. Both load -> in_game.
RECON_PLAN: list[Step] = [
    Step("boot host",  target="host", boot=True, until="main_menu", timeout=45),
    Step("boot join",  target="join", boot=True, until="main_menu", timeout=45),
    Step("host->lobby", target="host", behaviour="host", goal="lobby", until="lobby"),
    Step("join->lan",  target="join", behaviour="drive", goal="lan", until="lan"),
    Step("join",       target="join", behaviour="join", until="!lan", timeout=20),
    Step("host start", target="host", behaviour="start", goal="in_game"),
    Step("host loads", target="host", until="in_game", timeout=60),
    Step("join loads", target="join", until="in_game", timeout=60),
]


# Plan registry — `run.py <plan> ...`. Add a plan = one entry.
PLANS: dict[str, list[Step]] = {
    "game": GAME_PLAN,
    "recon": RECON_PLAN,
}


def get_plan(name: str = "game") -> list[Step]:
    """Resolve a named plan (default the full game autopilot)."""
    p = PLANS.get(name)
    if p is None:
        raise ValueError(f"unknown plan {name!r} (known: {sorted(PLANS)})")
    return p
