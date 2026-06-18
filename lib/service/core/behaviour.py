#!/usr/bin/env python3
"""behaviour.py — the deviceless decision core + the async behaviour engine.

A behaviour is an intent sequence (or a goal) with reactive guards. The engine
is ONE loop; the decision (which Step to take) is a pure, sync, testable
`Planner.next(s)` over a Situation. Device I/O is injected behind the Sensor /
Effector Protocols, so the whole core runs WITHOUT a live game (FakeSensor /
FakeEffector — see the test suite). At the service layer the Effector's `wait`
is `asyncio.sleep`; in tests it is a no-op recorder.

Resolutions honoured (docs/affordance-behaviour-design.md "Binding resolutions"):
  #1 GoalPlanner is AFFORDANCE-keyed: it picks the highest-priority goal intent
     that is actually PRESENT in s["affordances"] this frame (by_intent != None).
     It NEVER indexes a {tag: intent} dict. tag is used only for termination/guards.
  #2 Blind coords come from behaviour config (env overrides), passed as Step
     params — they are NOT faked affordances.
  #4 A Step.done condition is VERIFIED post-act: Outcome.ok reflects the real
     check, not step-list exhaustion.
  #5 The LAN refresh-bounce is wired: JoinGuard injects back->lan on a stuck join.
  #6 The two share rows are distinct intents (blind params, in order).
  #7 Escape-as-confirm is MENU-ONLY — never sent mid-share (share uses Accept).
  #8 The wait sentinel is Step.wait: bool, never intent="__wait__".
"""
from __future__ import annotations

import os
import asyncio
from dataclasses import dataclass, field
from typing import Optional, Protocol, TypedDict

from core.affordance import IntentId, Situation, by_intent


# ---- the step + outcome -----------------------------------------------------
@dataclass
class Step:
    """One decision the planner wants enacted.

    `wait=True` is the wait sentinel (resolution #8): the engine sleeps `settle`
    and re-reads, performing NO act (no intent is consumed). For a real act,
    `intent` is the decision; if `blind` is set it carries the NORMALIZED (nx,ny)
    target for a blind click (resolution #2 — supplied by the behaviour, not by
    perception), denormalized against the live screen at act time. `via` forces
    click vs key (default "auto": prefer the affordance's hotkey when present).
    `done` is the optional success post-condition (resolution #4)."""
    intent: Optional[IntentId] = None
    wait: bool = False
    via: str = "auto"                       # "auto" | "click" | "key"
    blind: Optional[tuple[float, float]] = None   # normalized (nx, ny) blind target
    force_key: Optional[str] = None         # a literal key to send UNCONDITIONALLY
                                            # (macro keys with no affordance — e.g.
                                            # the join refresh-bounce Esc/l)
    settle: float = 2.0
    done: Optional[Done] = None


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
    async def click(self, x: int, y: int) -> None: ...
    async def key(self, k: str) -> None: ...
    async def wait(self, seconds: float) -> None: ...


# ---- the planner = the policy seam ------------------------------------------
class Planner(Protocol):
    """The IN-GAME POLICY SEAM. `next(s)` returns the Step to take given the live
    Situation, or None when the planner is done/idle. Pure, sync, testable."""
    def next(self, s: Situation) -> Optional[Step]: ...
    def on_acted(self, step: Step) -> None: ...     # engine notifies on a successful act


@dataclass
class ScriptPlanner:
    """Walk a fixed list of Steps in order; the engine calls on_acted to advance.
    `goal_tag` (if set) short-circuits to done when the live tag reaches it."""
    steps: list[Step]
    goal_tag: Optional[str] = None
    _i: int = 0

    def next(self, s: Situation) -> Optional[Step]:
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
    priority: list[IntentId]
    settle: dict[IntentId, float] = field(default_factory=lambda: {})

    def next(self, s: Situation) -> Optional[Step]:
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


# ---- the shared guards (lifted from drive.py) -------------------------------
WAIT_TAGS = {"loading", "unknown"}     # transient — wait + re-read, no progress
STUCK_LIMIT = 6                        # same actionable tag N times -> bail
MAX_STEPS = 40                         # hard cap on loop iterations
DIALOG_SETTLE = 2.0
WAIT_SETTLE = 2.0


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


# ---- the engine — one loop, capture/decide/act discipline -------------------
from typing import Callable
GuardFn = Callable[[Situation], Optional[Step]]


async def run_behaviour(sensor: Sensor, effector: Effector, planner: Planner,
                        goal: str = "", max_steps: int = MAX_STEPS,
                        guard_fn: GuardFn = guard) -> Outcome:
    """Drive `planner` against the live situation until done/goal/stuck/exhausted.

    Each iteration: capture ONE Situation, decide (guard wins, else planner),
    act on the affordance resolved from THAT SAME capture (no stale frame —
    resolution #10's capture+decide-as-one-unit), then honour the Step's `done`
    post-condition by re-reading and checking it (resolution #4: Outcome.ok is
    the real check, not exhaustion). `wait` steps sleep + re-read, no act."""
    last_tag: Optional[str] = None
    stuck = 0
    for step_n in range(1, max_steps + 1):
        s = await sensor.situation()
        tag = s["tag"]

        if goal and tag == goal:
            return _ok(goal, tag, step_n, "reached")

        # stuck-detection: an actionable tag that keeps recurring -> bail.
        if tag == last_tag and tag not in WAIT_TAGS:
            stuck += 1
            if stuck >= STUCK_LIMIT:
                return _fail(goal, tag, step_n, f"stuck in {tag}")
        else:
            stuck = 0
        last_tag = tag

        step = guard_fn(s) or planner.next(s)
        if step is None:
            return _ok(goal, tag, step_n, "planner done")

        if step.wait:
            await effector.wait(step.settle)
            continue

        # resolve the target from THIS capture (anchor/key off the live frame, or
        # the behaviour-supplied blind coord denormalized against the live screen).
        target = _resolve(s, step)
        if target is None:
            # required intent not affordable on this frame -> wait + retry.
            await effector.wait(step.settle)
            continue
        kind, x, y, key = target
        if kind == "key":
            await effector.key(key or "")
        else:
            await effector.click(x, y)
        planner.on_acted(step)
        await effector.wait(step.settle)

        # verify the step's done-condition against the POST-act situation
        # (resolution #4) — Outcome.ok reflects the real check.
        if step.done is not None:
            after = await sensor.situation()
            if step.done(after):
                return _ok(goal, after["tag"], step_n, "done")

    return _fail(goal, last_tag or "", max_steps, "exhausted")


def _resolve(s: Situation, step: Step) -> Optional[tuple[str, int, int, Optional[str]]]:
    """(kind, x, y, key) for the step, or None if not actionable this frame.
    Blind coords (resolution #2) are denormalized against the live screen here."""
    if step.force_key is not None:
        return ("key", 0, 0, step.force_key)
    if step.blind is not None:
        # blind click: behaviour-supplied normalized coord, not a faked affordance.
        nx, ny = step.blind
        # the screen size lives behind perception; behaviours carry native blind
        # coords via env (see _blind), so here nx/ny are already native when >1.
        return ("click", int(round(nx)), int(round(ny)), None)
    if step.intent is None:
        return None
    aff = by_intent(s, step.intent)
    if aff is None:
        return None
    if step.via == "key" or (step.via == "auto" and aff["key"]):
        return ("key", aff["cx"], aff["cy"], aff["key"])
    return ("click", aff["cx"], aff["cy"], None)


def _ok(goal: str, tag: str, steps: int, reason: str) -> Outcome:
    return {"ok": True, "goal": goal, "tag": tag, "steps_done": steps, "reason": reason}


def _fail(goal: str, tag: str, steps: int, reason: str) -> Outcome:
    return {"ok": False, "goal": goal, "tag": tag, "steps_done": steps, "reason": reason}


# ---- blind config (resolution #2 — DEBT: env-overridable native coords) ------
# These are NOT perception. They are the share/join blind targets ported from
# share.sh / join.sh, env-overridable exactly as before. Native 640 px (passed
# straight through _resolve, which treats blind coords already native). Backlog:
# capture chk_share_units_row1/2, btn_accept_allies, lan_game_row anchors to
# promote these to real kind="anchor" affordances.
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
    return (GoalPlanner(goal, priority=[
        "start_game", "create_game", "lan",
    ], settle={"start_game": 25.0}), goal)


def make_host() -> tuple[GoalPlanner, str]:
    """Drive the host to its lobby (no Start) — for the recon host leg."""
    return (GoalPlanner("lobby", priority=["lan", "create_game"]), "lobby")


def make_join(row: Optional[tuple[float, float]] = None) -> tuple[ScriptPlanner, str]:
    """Join a LAN game: select the (blind) first row, click Join; success = left
    `lan` (joiner lobby reads unknown — resolution #4 done-condition). The
    refresh-bounce (resolution #5) is layered by wrap_join below."""
    r = row if row is not None else _pair("JOIN_ROW", (160, 147))
    return (ScriptPlanner([
        Step("select_row", blind=r, settle=1.0),
        Step("join_game", settle=1.0, done=_left_lan),
    ], goal_tag=None), "")


def make_share() -> tuple[ScriptPlanner, str]:
    """In-game share: open Allies (F11 key), tick the two distinct Share-Units
    rows (blind, in order — resolution #6), Accept (blind click — NEVER Escape,
    resolution #7; checkboxes don't apply without Accept)."""
    r1, r2 = _share_boxes()
    accept = _pair("ACCEPT", (246, 376))
    return (ScriptPlanner([
        Step("open_allies", via="key", settle=1.2),
        Step("share_units_row1", blind=r1, settle=0.6),
        Step("share_units_row2", blind=r2, settle=0.6),
        Step("commit", blind=accept, settle=0.6),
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


# ---- service-layer effector wait (asyncio) ----------------------------------
async def aio_wait(seconds: float) -> None:
    """The service Effector.wait: asyncio.sleep on the event loop, NEVER on the
    device worker. Provided here so service.py reuses it."""
    await asyncio.sleep(seconds)
