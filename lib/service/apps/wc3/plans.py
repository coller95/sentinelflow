#!/usr/bin/env python3
"""plans.py — the INTENTION, as data. The same-every-game flow declared once.

The bot's verbs already exist as named behaviours (join/share/pick_hero/learn/
cast). What was missing is the INTENTION that owns the whole repeatable game — the
ordered sequence of those verbs with the phase-gates between them. The flow is the
SAME every game, so it belongs here as DATA (discover -> record -> infer): a list
of PlaySteps a generic runner (play.py) executes. No game logic in the runner; the
plan IS the policy.

A PlayStep is either a BEHAVIOUR step (`flow` set -> POST /behaviour {flow, goal})
or a pure WAIT (`flow` None -> just gate on `until`). After running the flow, the
runner polls /phase until `until` (a phase tag) if set — that is how "wait for the
human host to Start" is expressed: run nothing, gate on `until="in_game"`.

Coords/keys live in the flows (apps/wc3/flows.py) — the plan only names verbs +
their gates, so it reads like the intention, not the mechanics.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PlayStep:
    """One step of a plan. `flow` = a named behaviour (make_planner name) to run,
    with optional `goal`; None = a pure wait step. `until` = a phase tag to poll
    for AFTER the flow (None = don't wait). `timeout` bounds both the behaviour and
    the `until` poll. `required` = abort the whole plan if this step fails (False =
    log + continue)."""
    label: str
    flow: str | None = None
    goal: str | None = None
    until: str | None = None
    timeout: float = 120.0
    required: bool = True


# The JOINER autopilot: the human hosts a LAN game; the bot joins and plays the
# fixed opening. Each step mirrors exactly what was hand-driven this session:
#   1. drive to the LAN screen (so the host's game list is visible).
#   2. join — the join behaviour selects the row, clicks Join, AND sets the bot's
#      race to Human (JoinGuard). Then GATE on in_game: this is the "wait for the
#      human to press Start" beat (long timeout — the human may take a while).
#   3. share units with the ally (F11 -> tick -> Accept).
#   4. pick the frog hero (Clawed; registry-verified barracks).
#   5. learn the 2nd skill (F1 -> learn button -> card cell col2/row1).
#   6. cast stack_buff FOREVER (maintain the +20-all-stats cycle until the game
#      ends). Terminal — runs until defeat/leave; the long timeout reflects that.
GAME_PLAN: list[PlayStep] = [
    PlayStep("to LAN",      flow="drive", goal="lan", until="lan", timeout=60),
    PlayStep("join + race", flow="join",  until="in_game", timeout=300),
    PlayStep("share units", flow="share"),
    PlayStep("pick frog",   flow="pick_hero", goal="frog"),
    PlayStep("learn skill", flow="learn", goal="F1 2 1"),
    PlayStep("cast forever", flow="cast", goal="frog stack_buff forever", timeout=86_400),
]


# Plan registry — `sf play <name> [plan]`. Add a plan = one entry.
PLANS: dict[str, list[PlayStep]] = {
    "game": GAME_PLAN,
}


def get_plan(name: str = "game") -> list[PlayStep]:
    """Resolve a named plan (default the full game autopilot)."""
    p = PLANS.get(name)
    if p is None:
        raise ValueError(f"unknown plan {name!r} (known: {sorted(PLANS)})")
    return p
