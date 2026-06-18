#!/usr/bin/env python3
"""flows.py — WC3 behaviour flows: the flow factories, guards, blind config,
JoinGuard, and the named-behaviour planner registry (app layer).

The behaviour ENGINE (core.behaviour) is app-agnostic — it holds Step/Outcome,
the ports, the planners, and run_behaviour. All the WC3-specific flow knowledge
lives here: the four flow factories (make_drive/host/join/share), the two guards
(menu-safe + in-game), the share/join blind coords (env-overridable debt), the
join refresh-bounce wrapper (JoinGuard), and `make_planner` — the registry that
maps a named behaviour to its (planner, goal, guard_fn).

Intents are typed with the WC3 IntentId Literal (apps/wc3/intents.py); the engine
itself only sees plain str.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Optional

from core.affordance import Situation
from core.behaviour import (GoalPlanner, GuardFn, Planner, ScriptPlanner, Step)
from apps.wc3.intents import IntentId


# ---- the shared guards (lifted from drive.py) -------------------------------
DIALOG_SETTLE = 2.0
WAIT_SETTLE = 2.0
WAIT_TAGS = {"loading", "unknown"}     # transient — wait + re-read, no progress


def guard(s: Situation) -> Optional[Step]:
    """A reactive override Step, or None to defer to the planner. Lifts drive.py's
    preamble: clear dialogs (confirm — Escape-as-confirm is MENU-ONLY here,
    resolution #7), wait out transient loading/unknown."""
    if s["tag"] == "dialog":
        return Step("confirm", settle=DIALOG_SETTLE)
    if s["tag"] in WAIT_TAGS:
        return Step(wait=True, settle=WAIT_SETTLE)
    return None


def guard_in_game(s: Situation) -> Optional[Step]:
    """A guard variant for in-game behaviours (e.g. share): clears dialogs and
    waits out loading, but does NOT wait on unknown — in-game panels (Alliances)
    cover the HUD and make the phase read unknown; that is EXPECTED during share
    (resolution #7: Escape-as-confirm is MENU-ONLY; never sent mid-share). Without
    this the standard guard blocks every blind click after F11 opens the panel."""
    if s["tag"] == "dialog":
        return Step("confirm", settle=DIALOG_SETTLE)
    if s["tag"] == "loading":
        return Step(wait=True, settle=WAIT_SETTLE)
    return None


# ---- blind config (resolution #2 — DEBT: env-overridable native coords) ------
# These are NOT perception. They are the share/join blind targets ported from
# share.sh / join.sh, env-overridable exactly as before. Native 640 px (passed
# straight through the engine's _resolve, which treats blind coords already
# native). Backlog: capture chk_share_units_row1/2, btn_accept_allies,
# lan_game_row anchors to promote these to real kind="anchor" affordances.
def _pair(env: str, default: tuple[int, int]) -> tuple[float, float]:
    v = os.environ.get(env)
    if not v:
        return (float(default[0]), float(default[1]))
    parts = v.split()
    return (float(parts[0]), float(parts[1]))


def _share_boxes() -> tuple[tuple[float, float], tuple[float, float]]:
    """The two Share-Units checkbox rows. SHARE_BOXES = "x1 y1 x2 y2"."""
    v = os.environ.get("SHARE_BOXES")
    if not v:
        return ((384.0, 101.0), (384.0, 144.0))
    p = v.split()
    return ((float(p[0]), float(p[1])), (float(p[2]), float(p[3])))


# ---- the four flow factories ------------------------------------------------
def make_drive(goal: str = "in_game") -> tuple[GoalPlanner, str]:
    """`sf drive` / host-to-goal: affordance-keyed (resolution #1). Priority is
    the advancing order toward in_game; each intent resolved off the live frame.
    start_game settles long (the map load)."""
    priority: list[IntentId] = ["start_game", "create_game", "lan"]
    return (GoalPlanner(goal, priority=list(priority),
                        settle={"start_game": 25.0}), goal)


def make_host() -> tuple[GoalPlanner, str]:
    """Drive the host to its lobby (no Start) — for the recon host leg."""
    priority: list[IntentId] = ["lan", "create_game"]
    return (GoalPlanner("lobby", priority=list(priority)), "lobby")


def make_join(row: Optional[tuple[float, float]] = None) -> tuple[ScriptPlanner, str]:
    """Join a LAN game: select the (blind) first row, click Join; success = left
    `lan` (joiner lobby reads unknown — resolution #4 done-condition). The
    refresh-bounce (resolution #5) is layered by JoinGuard below."""
    r = row if row is not None else _pair("JOIN_ROW", (160, 147))
    select_row: IntentId = "select_row"
    join_game: IntentId = "join_game"
    return (ScriptPlanner([
        Step(select_row, blind=r, settle=1.0),
        Step(join_game, settle=1.0, done=_left_lan),
    ], goal_tag=None), "")


def make_share() -> tuple[ScriptPlanner, str]:
    """In-game share: open Allies (F11 key), tick the two distinct Share-Units
    rows (blind, in order — resolution #6), Accept (blind click — NEVER Escape,
    resolution #7; checkboxes don't apply without Accept)."""
    r1, r2 = _share_boxes()
    accept = _pair("ACCEPT", (246, 376))
    open_allies: IntentId = "open_allies"
    row1: IntentId = "share_units_row1"
    row2: IntentId = "share_units_row2"
    commit: IntentId = "commit"
    return (ScriptPlanner([
        Step(open_allies, via="key", settle=1.2),
        Step(row1, blind=r1, settle=0.6),
        Step(row2, blind=r2, settle=0.6),
        Step(commit, blind=accept, settle=0.6),
    ], goal_tag=None), "")


def _left_lan(s: Situation) -> bool:
    """Join done-condition (resolution #4): the joiner actually left `lan`. The
    joiner lobby has no Start button -> detect reads `unknown`; `dialog` means
    the join didn't take, so 'joined' = tag not in {lan, dialog}."""
    return s["tag"] not in ("lan", "dialog")


# ---- the join refresh-bounce wrapper (resolution #5) ------------------------
@dataclass
class JoinGuard:
    """Wraps the join ScriptPlanner to inject the LAN refresh-bounce (back->lan)
    when a join attempt doesn't take — porting join.sh's refresh_lan loop as
    data, not prose. The LAN game list is not live (CLAUDE.md): a stale/empty
    list needs Esc->main, `l`->lan to repopulate.

    Model = join.sh's retry loop: run one select_row+join_game CYCLE; if it left
    `lan` the engine's done-condition reports success; if we are STILL in `lan`
    after the cycle exhausts, inject the bounce (Escape -> `l`) and RESET the
    inner script for another attempt. The bounce fires per failed cycle, not
    mid-cycle, and is capped at max_bounces."""
    inner: ScriptPlanner
    max_bounces: int = 4
    _bounces: int = 0
    _bounce_q: list[Step] = field(default_factory=lambda: [])

    def next(self, s: Situation) -> Optional[Step]:
        if self._bounce_q:
            return self._bounce_q.pop(0)
        step = self.inner.next(s)
        if step is not None:
            return step
        # the script ran a full select+join cycle. If we left lan, we are done;
        # the engine's done-condition already returned ok. Reaching here with the
        # script exhausted AND still in lan means the join didn't take -> bounce.
        if s["tag"] == "lan" and self._bounces < self.max_bounces:
            self._bounces += 1
            self.inner.reset()         # reset for the next attempt
            self._bounce_q = [Step(force_key="Escape", settle=2.0),
                              Step(force_key="l", settle=2.0)]
            return self._bounce_q.pop(0)
        return None

    def on_acted(self, step: Step) -> None:
        # bounce steps don't advance the inner script; real join steps do.
        if step.intent in ("select_row", "join_game"):
            self.inner.on_acted(step)


# ---- the named-behaviour planner registry -----------------------------------
def make_planner(name: str, goal: str) -> tuple[Planner, str, GuardFn]:
    """Build the (planner, goal, guard_fn) for a named behaviour. Most behaviours
    use the standard guard; share uses guard_in_game (which does NOT wait on
    unknown, so blind clicks inside the Alliances panel are not blocked — see
    resolution #7)."""
    if name == "drive":
        p, g = make_drive(goal or "in_game")
        return p, g, guard
    if name == "host":
        p, g = make_host()
        return p, g, guard
    if name == "start":
        # from the lobby, click Start and ride loading -> in_game (recon host leg
        # 2, after the joiner is in). Same GoalPlanner as drive; lobby only
        # affords start_game, so it clicks Start and waits out the map load.
        p, g = make_drive(goal or "in_game")
        return p, g, guard
    if name == "share":
        p, g = make_share()
        return p, g, guard_in_game     # in-game guard: unknown OK (Alliances panel open)
    if name == "join":
        pj, gj = make_join()
        return JoinGuard(pj), gj, guard
    raise ValueError(f"unknown behaviour {name!r} (want drive|host|start|join|share)")
