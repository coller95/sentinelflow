#!/usr/bin/env python3
"""behaviour.py — the deviceless decision ENGINE + the async behaviour loop.

A behaviour is an intent sequence (or a goal) with reactive guards. The engine
is ONE loop; the decision (which Step to take) is a pure, sync, testable
`Planner.next(s)` over a Situation. Device I/O is injected behind the Sensor /
Effector Protocols, so the whole core runs WITHOUT a live game (FakeSensor /
FakeEffector — see the test suite). At the service layer the Effector's `wait`
is `asyncio.sleep`; in tests it is a no-op recorder.

This module is the ENGINE — app-agnostic: it holds Step/Outcome, the device
ports (Sensor/Effector), the Planner seam, the two reusable planners
(ScriptPlanner/GoalPlanner), and `run_behaviour`. It carries NO WC3 flow
knowledge — the flow factories (make_drive/host/join/share), the guards, the
blind config, JoinGuard, and the planner registry live in apps/wc3/flows.py. The
engine intent type is plain `str` (the closed Literal lives in the app layer).

Resolutions honoured (docs/affordance-behaviour-design.md "Binding resolutions"):
  #1 GoalPlanner is AFFORDANCE-keyed: it picks the highest-priority goal intent
     that is actually PRESENT in s["affordances"] this frame (by_intent != None).
     It NEVER indexes a {tag: intent} dict. tag is used only for termination/guards.
  #2 Blind coords come from behaviour config (env overrides), passed as Step
     params — they are NOT faked affordances.
  #4 A Step.done condition is VERIFIED post-act: Outcome.ok reflects the real
     check, not step-list exhaustion.
  #8 The wait sentinel is Step.wait: bool, never intent="__wait__".
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol, TypedDict, cast

from core.engine.affordance import Situation, by_intent


# ---- the step + outcome -----------------------------------------------------
@dataclass
class Step:
    """One decision the planner wants enacted.

    `wait=True` is the wait sentinel (resolution #8): the engine sleeps `settle`
    and re-reads, performing NO act (no intent is consumed). For a real act,
    `intent` is the decision; if `blind` is set it carries the NORMALIZED (nx,ny)
    target for a blind click (resolution #2 — supplied by the behaviour, not by
    perception). Coords stay normalized through the engine; the SINGLE denorm seam
    (the Effector / service._job_click) multiplies by the live screen at act time.
    `via` forces click vs key (default "auto": prefer the affordance's hotkey when
    present). `done` is the optional success post-condition (resolution #4)."""
    intent: str | None = None
    wait: bool = False
    via: str = "auto"                       # "auto" | "click" | "key"
    blind: tuple[float, float] | None = None   # normalized (nx, ny) blind target
    force_key: str | None = None         # a literal key to send UNCONDITIONALLY
                                            # (macro keys with no affordance — e.g.
                                            # the join refresh-bounce Esc/l)
    repeat: int = 1                         # click this many times back-to-back in
                                            # ONE iteration (no re-capture between) —
                                            # e.g. the +100/click resource-send box
    chain: list[tuple[float, float]] | None = None   # DISTINCT blind clicks fired
                                            # back-to-back in ONE iteration (no
                                            # capture between) — e.g. open a lobby
                                            # dropdown then pick an entry before it
                                            # auto-closes. Overrides blind/repeat.
    chain_delay: float = 0.0                # wait between chain clicks (let the
                                            # dropdown list render before the pick)
    settle: float = 2.0
    done: Done | None = None


class Done(Protocol):
    """Post-act success check (resolution #4): given the situation AFTER the act,
    is the step's goal satisfied? Pure + sync."""
    def __call__(self, s: Situation) -> bool: ...


class Outcome(TypedDict):
    ok: bool
    goal: str
    tag: str
    steps_done: int
    reason: str


# ---- the injected device ports (deviceless core) ----------------------------
class Sensor(Protocol):
    async def situation(self) -> Situation: ...     # one capture+detect+read_situation


class Effector(Protocol):
    async def click(self, nx: float, ny: float) -> None: ...   # NORMALIZED [0,1]
    async def rclick(self, nx: float, ny: float) -> None: ...   # right-click = move/attack order
    async def key(self, k: str) -> None: ...
    async def wait(self, seconds: float) -> None: ...


# ---- the planner = the policy seam ------------------------------------------
class Planner(Protocol):
    """The IN-GAME POLICY SEAM. `next(s)` returns the Step to take given the live
    Situation, or None when the planner is done/idle. Pure, sync, testable."""
    def next(self, s: Situation) -> Step | None: ...
    def on_acted(self, step: Step) -> None: ...     # engine notifies on a successful act


# A planner whose policy depends on SCALAR sensings (not just anchors) declares
# the NORMALIZED regions to sample per frame; the service Sensor reads each via
# the generic brightness sensor and fills Situation["state"][name] before the
# planner decides. Region = (nx0,ny0,nx1,ny1). Kept app-agnostic: the engine
# never knows WHAT a region means (e.g. an ability cooldown) — only the app's
# planner does. A planner without this attr samples nothing (state stays {}).
StateRegions = dict[str, tuple[float, float, float, float]]


def planner_regions(planner: Planner) -> StateRegions:
    """The state regions a planner wants sampled, or {} if it declares none.
    Duck-typed (optional capability) so ScriptPlanner/GoalPlanner stay unchanged."""
    regions: object = getattr(planner, "sensor_regions", {})
    if not isinstance(regions, dict):
        return {}
    return cast(StateRegions, regions)


HARD_STEP_CEILING = 1_000_000   # absolute backstop for any planner-declared cap


def planner_max_steps(planner: Planner) -> int:
    """A planner's desired loop cap, or 0 if it declares none (use the default).
    Duck-typed (optional). Lets a long-running planner (e.g. a maintain-the-cycle
    caster) outlast the default MAX_STEPS without changing the flow/coupler API;
    clamped to HARD_STEP_CEILING as a runaway backstop."""
    n: object = getattr(planner, "max_steps", 0)
    if not isinstance(n, int) or n <= 0:
        return 0
    return min(n, HARD_STEP_CEILING)


@dataclass
class ScriptPlanner:
    """Walk a fixed list of Steps in order; the engine calls on_acted to advance.
    `goal_tag` (if set) short-circuits to done when the live tag reaches it.
    `max_steps` > 0 makes the run LONG-RUNNING (opts out of stuck-detection): a fixed
    blind-click script on a STATIC panel (e.g. share — many clicks while the phase
    reads `unknown`) progresses through its own steps, so a recurring tag is NOT
    stuck; the script still self-terminates when its steps exhaust. 0 = bounded."""
    steps: list[Step]
    goal_tag: str | None = None
    max_steps: int = 0
    _i: int = 0

    def next(self, s: Situation) -> Step | None:
        if self.goal_tag is not None and s["tag"] == self.goal_tag:
            return None
        if self._i >= len(self.steps):
            return None
        return self.steps[self._i]

    def on_acted(self, step: Step) -> None:
        self._i += 1

    def reset(self) -> None:
        self._i = 0


@dataclass
class GoalPlanner:
    """Affordance-keyed goal driver (RESOLUTION #1). A goal = a PRIORITY-ORDERED
    list of intents (`priority`); `next` returns a Step for the FIRST intent that
    is actually affordable on THIS frame. It MUST NOT index a {tag: intent} dict —
    `tag` is only used to terminate (goal reached)."""
    goal_tag: str
    priority: list[str]
    settle: dict[str, float] = field(default_factory=lambda: {})

    def next(self, s: Situation) -> Step | None:
        if s["tag"] == self.goal_tag:
            return None
        for intent in self.priority:
            # RESOLUTION #1 selection line: the first goal intent present in the
            # live move-set this frame (by_intent != None) — never advance.get(tag).
            if by_intent(s, intent) is not None:
                return Step(intent, settle=self.settle.get(intent, 2.0))
        return None    # no affordance advances us -> engine bails ("no advance")

    def on_acted(self, step: Step) -> None:
        return None


# ---- the engine — one loop, capture/decide/act discipline -------------------
STUCK_LIMIT = 6                        # same actionable tag N times -> bail
MAX_STEPS = 40                         # hard cap on loop iterations

GuardFn = Callable[[Situation], Step | None]


async def run_behaviour(sensor: Sensor, effector: Effector, planner: Planner,
                        goal: str = "", max_steps: int = MAX_STEPS,
                        guard_fn: GuardFn | None = None,
                        wait_tags: frozenset[str] = frozenset()) -> Outcome:
    """Drive `planner` against the live situation until done/goal/stuck/exhausted.

    Each iteration: capture ONE Situation, decide (guard wins, else planner),
    act on the affordance resolved from THAT SAME capture (no stale frame —
    resolution #10's capture+decide-as-one-unit), then honour the Step's `done`
    post-condition by re-reading and checking it (resolution #4: Outcome.ok is
    the real check, not exhaustion). `wait` steps sleep + re-read, no act.

    `wait_tags` are the app's transient tags (e.g. loading/unknown — see
    apps/wc3/intents.py WAIT_TAGS): an actionable tag that recurs is "stuck",
    but a wait_tag recurring is expected and never trips stuck-detection."""
    # a planner may declare a higher cap (a long-running maintain-the-cycle loop).
    # Such a planner OWNS its termination (its own count + terminal-tag stop), so it
    # opts OUT of affordance stuck-detection: on the same actionable tag (in_game)
    # it intentionally acts every frame (e.g. re-cast on cooldown-ready), which is
    # not "stuck". Bounded planners keep the stuck guard.
    declared = planner_max_steps(planner)
    long_running = declared > 0
    max_steps = declared or max_steps
    last_tag: str | None = None
    stuck = 0
    for step_n in range(1, max_steps + 1):
        s = await sensor.situation()
        tag = s["tag"]

        if goal and tag == goal:
            return _ok(goal, tag, step_n, "reached")

        # stuck-detection: an actionable tag that keeps recurring -> bail. Skipped
        # for long-running planners (they own termination — see above).
        if not long_running and tag == last_tag and tag not in wait_tags:
            stuck += 1
            if stuck >= STUCK_LIMIT:
                return _fail(goal, tag, step_n, f"stuck in {tag}")
        else:
            stuck = 0
        last_tag = tag

        step = (guard_fn(s) if guard_fn is not None else None) or planner.next(s)
        if step is None:
            return _ok(goal, tag, step_n, "planner done")

        if step.wait:
            stuck = 0   # planner-issued wait is deliberate polling, not stuck
            await effector.wait(step.settle)
            continue

        # resolve the target from THIS capture (anchor/key off the live frame, or
        # the behaviour-supplied blind coord) — all NORMALIZED [0,1]; the service
        # Effector is the single seam that denorms to pixels against the live screen.
        target = _resolve(s, step)
        if target is None:
            # required intent not affordable on this frame -> wait + retry.
            await effector.wait(step.settle)
            continue
        kind, nx, ny, key = target
        if kind == "key":
            await effector.key(key or "")
        elif step.chain:
            # DISTINCT blind clicks back-to-back, no capture between (open a lobby
            # dropdown then pick the entry before it auto-closes). chain_delay lets
            # the opened list render before the pick lands.
            for i, (cx, cy) in enumerate(step.chain):
                if i and step.chain_delay:
                    await effector.wait(step.chain_delay)
                await effector.click(cx, cy)
        else:
            # repeat>1: fire the same blind click back-to-back in THIS iteration —
            # no re-capture/detect between (the +100/click resource-send box).
            for _ in range(max(1, step.repeat)):
                await effector.click(nx, ny)
        planner.on_acted(step)
        await effector.wait(step.settle)

        # verify the step's done-condition against the POST-act situation
        # (resolution #4) — Outcome.ok reflects the real check.
        if step.done is not None:
            after = await sensor.situation()
            if step.done(after):
                return _ok(goal, after["tag"], step_n, "done")

    return _fail(goal, last_tag or "", max_steps, "exhausted")


def _resolve(s: Situation, step: Step) -> tuple[str, float, float, str | None] | None:
    """(kind, nx, ny, key) for the step — coords NORMALIZED [0,1] — or None if not
    actionable this frame. Everything above the metal is normalized: blind coords
    (resolution #2) are already normalized (behaviour config, see flows.py), and
    affordance coords come normalized off the frame. The SINGLE denorm seam is the
    Effector (service._job_click/_job_move), which multiplies by the live screen."""
    if step.force_key is not None:
        return ("key", 0.0, 0.0, step.force_key)
    if step.blind is not None:
        # blind click: behaviour-supplied NORMALIZED coord, not a faked affordance.
        nx, ny = step.blind
        return ("click", nx, ny, None)
    if step.intent is None:
        return None
    aff = by_intent(s, step.intent)
    if aff is None:
        return None
    if step.via == "key" or (step.via == "auto" and aff["key"]):
        return ("key", aff["nx"], aff["ny"], aff["key"])
    return ("click", aff["nx"], aff["ny"], None)


def _ok(goal: str, tag: str, steps: int, reason: str) -> Outcome:
    return {"ok": True, "goal": goal, "tag": tag, "steps_done": steps, "reason": reason}


def _fail(goal: str, tag: str, steps: int, reason: str) -> Outcome:
    return {"ok": False, "goal": goal, "tag": tag, "steps_done": steps, "reason": reason}


# ---- service-layer effector wait (asyncio) ----------------------------------
async def aio_wait(seconds: float) -> None:
    """The service Effector.wait: asyncio.sleep on the event loop, NEVER on the
    device worker. Provided here so service.py reuses it."""
    await asyncio.sleep(seconds)
