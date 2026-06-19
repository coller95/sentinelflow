#!/usr/bin/env python3
"""actor.py — the TWIN ACTOR loop (app-agnostic): make the decision layer ACT.

policy.decide(GameState)->[Decision] is PURE — it says what to DO but does nothing.
`run_actor` is the loop that CLOSES THAT LOOP: each cycle it reads a fresh twin,
asks the policy, and ENACTS the top decision through the device. It is the sibling
of run_behaviour (core.engine.behaviour) — but where a behaviour walks a fixed
intent script/affordance goal, the actor is POLICY-DRIVEN: every cycle re-reads the
full twin (selection/card readiness/minimap threat) and re-decides, so it reacts to
the live situation (a freed cooldown, an enemy at the base) instead of replaying a
plan.

Deviceless core: the twin read is behind a `TwinSource` port, the act behind the
existing `Effector` port, and the WC3-specific Decision->device mapping behind an
injected `enact` callable (the app supplies it — core never learns what a "cast"
is). So the whole loop runs in tests with a FakeTwinSource + FakeEffector + a stub
enact, no live game.

Why a FRESH twin per cycle (not the service's maintained _twin_current): the policy
keys off per-slot cooldown readiness + threat, which change fast; a stale snapshot
would mis-decide. The maintained twin stays the /state display; the actor reads its
own coherent frame each cycle (one short device job, like run_behaviour's sensor).
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Protocol

from core.engine.behaviour import Effector, Outcome
from core.engine.model import Decision, GameState


class TwinSource(Protocol):
    """The twin read port: one capture+read_state -> a fresh GameState. Its own
    short device job at the service layer; a fixed/scripted value in tests."""
    async def twin(self) -> GameState: ...


# The injected policy (app: apps/wc3/policy.decide) and act mapper (app:
# WC3Coupler.enact). enact turns ONE Decision into device ops via the Effector;
# it owns all game knowledge (cast = activate+aim clicks, retreat = minimap
# recentre, select_hero = the hotkey) so core stays app-agnostic.
Policy = Callable[[GameState], list[Decision]]
Enact = Callable[[Decision, Effector], Awaitable[None]]

# Actions that need NO device act this cycle — the actor just settles and re-reads.
# (idle = nothing to do; alert = a surfaced warning with no enactable response yet.)
NOOP_ACTIONS = frozenset({"idle", "alert"})

MAX_STEPS = 200            # default cycle cap (a maintain loop; the caller may raise it)
ACTIVE_TAGS = frozenset({"in_game"})            # tags where the policy can act
WAIT_TAGS = frozenset({"unknown", "loading"})   # transient — settle + re-read, no act


async def run_actor(source: TwinSource, effector: Effector, policy: Policy,
                    enact: Enact, *, max_steps: int = MAX_STEPS, settle: float = 2.0,
                    active_tags: frozenset[str] = ACTIVE_TAGS,
                    wait_tags: frozenset[str] = WAIT_TAGS) -> Outcome:
    """Drive the policy against the live twin until the game leaves the actionable
    phase or the cycle cap is hit. Each cycle: read a fresh twin -> policy(twin) ->
    enact the top decision (or settle on a wait/no-op) -> re-read.

    Termination:
      * tag NOT in active_tags|wait_tags -> the game ended / left in_game -> ok
        ("left in_game (tag=...)"); the same gate makes starting OUTSIDE in_game a
        clean no-op return rather than a misfire.
      * max_steps reached -> ok ("ran N cycles") — for a maintain loop, exhausting
        the cap is the normal end, not a failure.
      * a device error propagates to the supervisor (recorded as failed there)."""
    acted = 0
    last_tag = ""
    for step_n in range(1, max_steps + 1):
        twin = await source.twin()
        tag = twin["tag"]
        last_tag = tag
        if tag not in active_tags and tag not in wait_tags:
            return _ok(tag, step_n, acted, f"left in_game (tag={tag})")

        decisions = policy(twin)
        if not decisions:                  # decide() shouldn't, but never crash on it
            return _fail(tag, step_n, acted, "policy returned no decisions")
        top = decisions[0]
        action = top["action"]
        if action == "wait" or action in NOOP_ACTIONS:
            await effector.wait(settle)    # transient/nothing-to-do — re-read next cycle
            continue
        await enact(top, effector)
        acted += 1
        await effector.wait(settle)
    return _ok(last_tag, max_steps, acted, f"ran {max_steps} cycles")


def _ok(tag: str, steps: int, acted: int, reason: str) -> Outcome:
    # steps_done reuses the Outcome shape; `acted` (real device acts) rides in reason.
    return {"ok": True, "goal": "act", "tag": tag, "steps_done": steps,
            "reason": f"{reason}; acted {acted}"}


def _fail(tag: str, steps: int, acted: int, reason: str) -> Outcome:
    return {"ok": False, "goal": "act", "tag": tag, "steps_done": steps,
            "reason": f"{reason}; acted {acted}"}
