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

from core.engine.affordance import Situation, by_intent
from core.engine.behaviour import GoalPlanner, GuardFn, Planner, ScriptPlanner, Step
from core.engine.model import resolve_lobby_race

from apps.wc3 import heroes
from apps.wc3.intents import IntentId
from apps.wc3.rules import CANON

# ---- the shared guards (lifted from drive.py) -------------------------------
DIALOG_SETTLE = 2.0
WAIT_SETTLE = 2.0
WAIT_TAGS = {"loading", "unknown"}     # transient — wait + re-read, no progress

# The watch_join LAN-game availability floor. Reads the SAME env var + default as
# the coupler's _LAN_GAME_FLOOR (which owns the brightness read) — defined HERE,
# NOT imported, because coupler imports flows (importing coupler back would be a
# circular import). Both layers agree via the shared SF_LAN_GAME_FLOOR env.
# Default 28.0 = LIVE-MEASURED separator (empty list ~21.5 / host present ~41.7);
# keep in sync with coupler._LAN_GAME_FLOOR.
WATCH_JOIN_FLOOR = float(os.environ.get("SF_LAN_GAME_FLOOR", "28.0"))


def guard(s: Situation) -> Step | None:
    """A reactive override Step, or None to defer to the planner. Lifts drive.py's
    preamble: clear dialogs (confirm — Escape-as-confirm is MENU-ONLY here,
    resolution #7), wait out transient loading/unknown."""
    if s["tag"] == "dialog":
        return Step("confirm", settle=DIALOG_SETTLE)
    if s["tag"] in WAIT_TAGS:
        return Step(wait=True, settle=WAIT_SETTLE)
    return None


def guard_in_game(s: Situation) -> Step | None:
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


# ---- blind config (resolution #2 — DEBT: env-overridable coords) -------------
# These are NOT perception. They are the share/join blind targets ported from
# share.sh / join.sh. Everything above the metal is NORMALIZED [0,1] now, so the
# defaults here are normalized (the native 640x480 px from share.sh/join.sh,
# divided by CANON). For ergonomics the env overrides STILL accept the SAME
# native-px string form ("384 101", "246 376 ...") — we normalize them on read by
# CANON — so existing env values keep working unchanged. Backlog: capture
# chk_share_units_row1/2, btn_accept_allies, lan_game_row anchors to promote
# these to real kind="anchor" affordances.
_CW, _CH = CANON   # the native res the px env strings are expressed in (640x480)


def _norm(px: float, py: float) -> tuple[float, float]:
    """Native px (CANON space) -> normalized [0,1]."""
    return (px / _CW, py / _CH)


def _pair(env: str, default: tuple[float, float]) -> tuple[float, float]:
    """A normalized (nx,ny) blind target. `default` is already normalized; an env
    override is the native-px form ("x y" in CANON space), normalized on read."""
    v = os.environ.get(env)
    if not v:
        return default
    parts = v.split()
    return _norm(float(parts[0]), float(parts[1]))


def _share_boxes() -> list[tuple[float, float]]:
    """EVERY Share-Units checkbox row, NORMALIZED — share with ALL allies (the user:
    'share to all players'). LIVE-CALIBRATED on a FULL lobby: the Share-Units column
    sits at x=384, the ally rows on a ~21px pitch from y=105 (Light Forces) down to
    y=276 (Player 10) — 9 rows covering Light Forces + Host + Player 5..10. Ticking a
    fixed 9-row column is safe for ANY lobby size: an empty slot has no checkbox and
    the enemy (Dark Forces) row is LOCKED, so the extra clicks are harmless no-ops.
    SHARE_BOXES env = "x1 y1 x2 y2 ..." native px pairs to override the whole set."""
    v = os.environ.get("SHARE_BOXES")
    if v:
        p = [float(x) for x in v.split()]
        return [_norm(p[i], p[i + 1]) for i in range(0, len(p) - 1, 2)]
    return [_norm(384.0, float(y)) for y in
            (105, 126, 148, 169, 190, 212, 233, 255, 276)]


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


def _race_select() -> tuple[tuple[float, float], tuple[float, float]]:
    """BLIND fallback for the bot's joiner-lobby race control, NORMALIZED: (own
    Random dropdown, the Human entry in the opened list). Used only when the
    `lobby_race_dropdown` anchor is NOT detected. Defaults captured live at 640x480
    (sf1 row 3: dropdown (200,87), Human (195,117)); RACE_DROPDOWN / RACE_HUMAN env
    = "x y" native px."""
    return (_pair("RACE_DROPDOWN", _norm(200, 87)), _pair("RACE_HUMAN", _norm(195, 117)))


def _human_offset() -> tuple[float, float]:
    """The Human entry's offset from the race dropdown's CENTRE, NORMALIZED — added
    to the detected dropdown coord to reach Human (2nd item in the opened list).
    Default (-6,+30) native (measured: dropdown (201,87) -> Human (195,117));
    RACE_HUMAN_OFFSET env = "dx dy" native px."""
    v = os.environ.get("RACE_HUMAN_OFFSET")
    if v:
        p = v.split()
        return (float(p[0]) / _CW, float(p[1]) / _CH)
    return (-6 / _CW, 30 / _CH)


def make_join(row: tuple[float, float] | None = None) -> tuple[ScriptPlanner, str]:
    """Join a LAN game: select the (blind) first row, click Join. Success = left
    `lan` (joiner lobby reads unknown). The post-join RACE-SET (set race to Human)
    and the refresh-bounce (resolution #5) are both layered by JoinGuard below — so
    join_game carries NO terminating `done` here (JoinGuard must run after it)."""
    r = row if row is not None else _pair("JOIN_ROW", _norm(160, 147))
    select_row: IntentId = "select_row"
    join_game: IntentId = "join_game"
    return (ScriptPlanner([
        Step(select_row, blind=r, settle=1.0),
        Step(join_game, settle=1.5),
    ], goal_tag=None), "")


def make_share() -> tuple[ScriptPlanner, str]:
    """In-game share with ALL allies: open Allies (F11 key), tick EVERY Share-Units
    row (blind, in order — resolution #6; locked/empty rows are harmless no-ops),
    Accept (blind click — NEVER Escape, resolution #7; checkboxes don't apply without
    Accept). Accept LIVE-CALIBRATED to (257,378) on the full-lobby panel."""
    boxes = _share_boxes()
    accept = _pair("ACCEPT", _norm(257, 378))
    open_allies: IntentId = "open_allies"
    row: IntentId = "share_units_row1"
    commit: IntentId = "commit"
    steps = [Step(open_allies, via="key", settle=1.2)]
    steps += [Step(row, blind=b, settle=0.4) for b in boxes]
    steps.append(Step(commit, blind=accept, settle=0.6))
    # long-running: the panel reads `unknown` for every blind click, so without this
    # the recurring-tag stuck guard aborts the share mid-way (it did at ~6 rows).
    return (ScriptPlanner(steps, goal_tag=None, max_steps=len(steps) + 5), "")


# The two Resource-Trading columns at 640x480: gold box x≈460, lumber (tree) box
# x≈518; both share the row geometry (row-1 at y≈100, pitch≈22 native px). Per-kind
# x overridable (GOLD_ROW1 / LUMBER_ROW1 = "x y" native); GOLD_PITCH the row pitch.
_RES_X = {"gold": 460.0, "lumber": 518.0}
_RES_ENV = {"gold": "GOLD_ROW1", "lumber": "LUMBER_ROW1"}


def _res_box(kind: str, row: int) -> tuple[float, float]:
    """The Resource-Trading box (gold or lumber) of ally `row` (1-based, top to
    bottom in the F11 Alliances panel), NORMALIZED. Default row-1 box per `kind`
    + (row-1)*pitch down the fixed grid. (Measured at 640x480 with `sf grid`; gold
    row 3 = the Host ally ≈ (460,144), the verified send target.)"""
    x, y1 = _pair(_RES_ENV[kind], _norm(_RES_X[kind], 100.0))
    pitch = float(os.environ.get("GOLD_PITCH", "22"))
    return (x, y1 + (row - 1) * (pitch / _CH))


def make_send_resource(kind: str, row: int, clicks: int) -> tuple[ScriptPlanner, str]:
    """In-game resource transfer (kind=gold|lumber) to ally `row`: open Allies (F11),
    click that row's box `clicks` times (each click QUEUES +100, auto-capped to what
    you hold — the box shows a running total), then Accept to COMMIT. The queued
    amount sends NOTHING without Accept (verified: clicks alone left the stockpile
    unchanged; only Accept committed it) — so this is one uninterrupted script ending
    in commit. `clicks` is the box-click count (so +100 each); clamped 1..30 (under
    the engine's MAX_STEPS)."""
    if kind not in _RES_X:
        raise ValueError(f"send_resource kind {kind!r} (want gold|lumber)")
    clicks = max(1, min(clicks, 30))                 # +100/click; cap 30 clicks
    box = _res_box(kind, row)
    accept = _pair("ACCEPT", _norm(246, 376))
    open_allies: IntentId = "open_allies"
    send: IntentId = "send_resource"
    commit: IntentId = "commit"
    # Three steps total (open, ALL clicks in one repeat-step, commit) — the clicks
    # fire back-to-back with NO capture/detect between them (resolution: blind
    # clicks need no perception), so the cost is ~3 captures regardless of `clicks`
    # instead of one per click. Settles trimmed (the panel is already open).
    steps = [
        Step(open_allies, via="key", settle=0.8),
        Step(send, blind=box, repeat=clicks, settle=0.4),
        Step(commit, blind=accept, settle=0.5),
    ]
    return (ScriptPlanner(steps, goal_tag=None), "")


def make_learn_skill(spec: str) -> tuple[ScriptPlanner, str]:
    """Learn a hero skill: select the hero (its select_key, e.g. F1), open the
    learn-skills panel (click the card's + button), click the skill's cell. `spec`
    = "<select_key> <col> <row>" (the learn-panel cell, 1-based on the fixed 3x4
    card grid — e.g. "F1 2 1" = the 2nd skill, top row). Blind clicks: the panel is
    HUD-fixed (resolution #2), no perception needed; one uninterrupted script (the
    panel stays open between the two clicks)."""
    parts = spec.split()
    if len(parts) != 3:
        raise ValueError("learn spec = '<select_key> <col> <row>' (e.g. 'F1 2 1')")
    select_key, col, row = parts[0], int(parts[1]), int(parts[2])
    cell = heroes.card_cell(col, row)
    select_hero: IntentId = "select_hero"
    open_learn: IntentId = "open_learn"
    learn: IntentId = "learn_skill"
    return (ScriptPlanner([
        Step(select_hero, via="key", force_key=select_key, settle=0.6),
        Step(open_learn, blind=heroes.LEARN_BUTTON, settle=0.8),
        Step(learn, blind=cell, settle=0.8),
    ], goal_tag=None), "")


def make_upskill(hero: str) -> tuple[ScriptPlanner, str]:
    """Spend skill points for `hero` (in-game): select the hero (F1), open the skill
    menu (heroes.OPEN_SKILLS_KEY), press the FRONT-LOADED 2nd-skill hotkey
    (heroes.SECOND_SKILL_KEY, "w" — the stack_buff enabler) THEN each skill hotkey in
    the hero's stated learn order (heroes.skill_order, from HEROES[hero]["skills"];
    top-priority first), close with Esc. Pressing a maxed/locked skill is a harmless
    WC3 no-op, so prepending "w" sinks each available point into the 2nd skill until
    it maxes at rank 3 (hero L1/3/5; the off-levels 2/4 carry no basic point so the
    extra press no-ops there too) — after which "w" no-ops and the run follows the
    stated order. One fixed sequence covers every level (no rank/level tracking). All
    KEYS (force_key) — no coords, so it's robust to camera/res. One uninterrupted
    script; the routine fires it REPEATEDLY (on a cooldown) so each level-up's fresh
    point gets spent."""
    order = heroes.skill_order(hero)
    if order is None:
        known = sorted(h for h in heroes.HEROES if heroes.skill_order(h))
        raise ValueError(f"no skill order for hero {hero!r} for upskill (known: {known})")
    keys = [heroes.SECOND_SKILL_KEY] + order
    select_hero: IntentId = "select_hero"
    open_skills: IntentId = "open_skills"
    learn_key: IntentId = "learn_skill_key"
    close_menu: IntentId = "close_menu"
    steps = [Step(select_hero, via="key", force_key="F1", settle=0.4),
             Step(open_skills, force_key=heroes.OPEN_SKILLS_KEY, settle=0.4)]
    steps += [Step(learn_key, force_key=k, settle=0.2) for k in keys]
    # ALWAYS RESET THE PANEL — close with TWO Escs, unconditionally the LAST steps,
    # never gated on a key being learnable. The "learn skills" mode (the red-+ at card
    # cell 4,2) is a NESTED sub-panel: a SINGLE Esc was observed live (2026-06-20) to
    # NOT reliably return to the plain HUD — the hero got STRANDED in the learn panel.
    # Two Escs back out of the learn sub-panel AND any residual mode/selection; a
    # redundant Esc on the plain in-game HUD is a harmless no-op (Esc is NOT the game
    # menu — that is F10). Each Esc gets its own settle so the close actually registers.
    # So EVERY upskill pass ends on the plain HUD whether or not a point was spent.
    steps.append(Step(close_menu, force_key="Escape", settle=0.4))
    steps.append(Step(close_menu, force_key="Escape", settle=0.4))
    return (ScriptPlanner(steps, goal_tag=None), "")


def _lane_minimap(n: int) -> tuple[float, float]:
    """Lane `n`'s minimap point, NORMALIZED. Default heroes.LANE_MINIMAP; env
    LANE_<n>="nx ny" overrides (live-tune per render)."""
    d = heroes.LANE_MINIMAP.get(n)
    if d is None:
        raise ValueError(f"unknown lane {n} (known: {sorted(heroes.LANE_MINIMAP)})")
    return _pair(f"LANE_{n}", d)


def make_go_lane(spec: str) -> tuple[ScriptPlanner, str]:
    """Push lane `spec` (1-4) (in-game): click the lane's minimap point, attack-move
    (heroes.ATTACK_MOVE_KEY) to the lane target, recenter on the hero (F1 F1 — the
    select-twice camera-centre idiom). Blind minimap/target coords (resolution #2),
    KEYS for the orders. ABSORBED coords -> env-overridable, NEEDS LIVE VERIFY."""
    n = int(spec)
    mm = _lane_minimap(n)
    tgt = _pair("LANE_TARGET", heroes.LANE_TARGET)
    move_minimap: IntentId = "move_minimap"
    attack_move: IntentId = "attack_move"
    lane_target: IntentId = "lane_target"
    select_hero: IntentId = "select_hero"
    return (ScriptPlanner([
        Step(move_minimap, blind=mm, settle=0.4),
        Step(attack_move, force_key=heroes.ATTACK_MOVE_KEY, settle=0.2),
        Step(lane_target, blind=tgt, settle=0.4),
        Step(select_hero, via="key", force_key="F1", settle=0.2),
        Step(select_hero, via="key", force_key="F1", settle=0.2),
    ], goal_tag=None), "")


PICK_THRESHOLD = 0.85    # spawn-anchor match floor (the hero NAME text matches ~1.0)

# The PRE-click barracks NAME verify floor — DELIBERATELY lower than detect's 0.85
# ACTION_THRESHOLD. The "High X Barracks" name crop is legible but template-matches
# the live HUD at only ~0.7-0.8 (trailing-background noise drops it under 0.85), so
# the action gate would call it ABSENT and abort every otherwise-reliable pick. The
# camera-reset makes the blind barracks select deterministic, so this verify is now
# ADVISORY (warn-and-proceed below, never raise); the POST-click spawn anchor remains
# the real success guard. Env BARRACKS_VERIFY tunes the advisory floor.
BARRACKS_VERIFY = float(os.environ.get("BARRACKS_VERIFY", "0.62"))

# Clicking this minimap point recentres the camera on base, so the blind barracks
# coords land at the SAME camera reference they were measured at (barracks are
# WORLD objects — their screen position tracks the camera; without a reset the
# blind coord hits the wrong building and the barracks_<type> verify aborts the
# pick). User-measured base minimap point (640x480 px (25,460) == normalized
# (0.039,0.958)); env BASE_RESET overrides in native px.
BASE_RESET = _pair("BASE_RESET", _norm(25, 460))
RESET_SETTLE = 1.2       # let the camera finish moving to base before the select


@dataclass
class PickHeroPlanner:
    """Pick an in-game hero: select the typed barracks, VERIFY its HUD name matches
    the expected type, click the hero's card cell, then VERIFY THE HERO SPAWNED
    (post-click) and RETRY the click if it did not.

    Two verifies, two distinct failure modes:
      - PRE-click (`verify`, the barracks_<type> name anchor): the right barracks is
        selected — guards the Muradin-vs-frog trap. ADVISORY now: the name crop
        matches the live HUD at only ~0.7-0.8, so a weak/absent score (< the dedicated
        BARRACKS_VERIFY floor) only WARNS and proceeds (the camera-reset makes the
        select deterministic; the post-click spawn anchor is the real guard).
      - POST-click (`spawn`, the hero NAME anchor): clicking the cell auto-selects
        the spawned hero, so its name appears IFF the spawn took. Absent after the
        click -> the click missed (the silent failure that cascaded in the autopilot
        test) -> RETRY the cell click up to `max_retries`, then RAISE. `spawn` empty
        = no post-verify (pre-click-only, the old behaviour)."""
    barracks: tuple[float, float]
    cell: tuple[float, float]
    verify: str
    spawn: str = ""
    # The base minimap reset coord. None = skip the reset (preserves the raw-spec /
    # no-reset path where the caller supplies its own coords + makes no camera
    # assumption); set -> click it FIRST to recentre the camera on base so the blind
    # barracks coord fires from its measured reference.
    reset: tuple[float, float] | None = None
    max_retries: int = 2
    # Opt OUT of the engine's affordance stuck-detection (read by
    # behaviour.planner_max_steps): pick DELIBERATELY acts several times on the same
    # in_game tag (reset -> select -> pick -> re-select retries), which the generic
    # stuck guard would mis-read as "stuck in in_game" and abort before the
    # spawn-verify can give its accurate verdict. The bound still caps a runaway.
    max_steps: int = 18
    # phase: "reset" -> click base minimap (only when reset given, first entry);
    # "select" -> click barracks; "pick" -> verify barracks + click cell;
    # "verify" -> confirm spawn (post cell-click).
    _phase: str = "select"
    _retries: int = 0

    def __post_init__(self) -> None:
        # Start at "reset" only when a reset coord is given; the raw 4-token spec
        # (no reset) still starts at "select" (no camera assumption).
        if self.reset is not None:
            self._phase = "reset"

    def _spawned(self, s: Situation) -> bool:
        """The hero's spawn anchor is present (hero spawned + auto-selected)."""
        a = s["raw"].get(self.spawn)
        return a is not None and a["score"] >= PICK_THRESHOLD

    def next(self, s: Situation) -> Step | None:
        select_barracks: IntentId = "select_barracks"
        pick: IntentId = "pick_hero"
        reset: IntentId = "move_minimap"
        if self._phase == "reset":
            # blind click the base minimap point to recentre the camera (no
            # affordance needed). Only the FIRST entry resets — a verify retry goes
            # straight back to select (the camera is already at base).
            assert self.reset is not None
            return Step(reset, blind=self.reset, settle=RESET_SETTLE)
        if self._phase == "select":
            return Step(select_barracks, blind=self.barracks, settle=2.0)
        if self._phase == "pick":
            # ADVISORY barracks verify (no longer fatal): read the RAW anchor score
            # against the dedicated BARRACKS_VERIFY floor (lower than the 0.85 action
            # gate by_intent uses — the name crop matches ~0.7-0.8). The camera-reset
            # makes the blind select deterministic and the post-click spawn anchor is
            # the real guard, so a weak/absent name only WARNS — we still click the cell.
            if self.verify:
                a = s["raw"].get(self.verify)
                score = a["score"] if a else 0.0
                if score < BARRACKS_VERIFY:
                    print(f"!! pick_hero: {self.verify} weak/absent ({score:.2f} < "
                          f"{BARRACKS_VERIFY}) — proceeding (reset-based select; "
                          "spawn-verify guards)", flush=True)
            return Step(pick, blind=self.cell, settle=1.5)
        # _phase == "verify": a cell-click happened. Confirm the hero spawned.
        if not self.spawn or self._spawned(s):
            return None                                   # spawned (or no verify) -> done
        if self._retries < self.max_retries:
            # RE-SELECT the barracks then re-click the cell (a missed cell click
            # often means the barracks lost selection — re-clicking the cell alone
            # would hit an empty/again-deselected card). on_acted drives the retry
            # back through select -> pick.
            self._retries += 1
            self._phase = "select"
            return Step(select_barracks, blind=self.barracks, settle=2.0)
        raise RuntimeError(f"pick_hero: {self.spawn!r} not detected after "
                           f"{self.max_retries} retries — hero did not spawn (cell click missed)")

    def on_acted(self, step: Step) -> None:
        if step.intent == "move_minimap":
            self._phase = "select"
        elif step.intent == "select_barracks":
            self._phase = "pick"
        elif step.intent == "pick_hero":
            self._phase = "verify"


@dataclass
class CastPlanner:
    """Cast a hero ability WHEN READY (the in-game INFERENCE loop, server-side).

    The policy is state-driven, not affordance-driven: each frame the sensor fills
    `s["state"]["cooldown"]` with the ability icon's mean brightness (the service
    samples `sensor_regions` off the same capture). If it is above `ready_threshold`
    the ability is OFF cooldown -> emit ONE chained click (activate the icon, then
    click the cast target — back-to-back so the target-cursor doesn't lapse), count
    one cast; else it is on cooldown -> emit a wait Step (the engine sleeps + re-
    reads). Stops at `count` casts. The hero is selected up front (select_key,
    twice — the second press centres the camera, per the in-game facts).

    `sensor_regions` (read by core.behaviour.planner_regions) declares the one
    region the engine must sample: the cooldown brightness box. This keeps the WC3
    ability POLICY in the coupler (matching pick_hero/share) — the engine stays
    app-agnostic and never learns what "cooldown" means."""
    select_key: str
    activate: tuple[float, float]
    target: tuple[float, float]
    cooldown_region: tuple[float, float, float, float]
    ready_threshold: float
    count: int                          # casts to do; <=0 = INDEFINITE (maintain the cycle)
    settle: float
    wait_settle: float
    max_steps: int = 0                  # engine loop cap (read by behaviour.planner_max_steps)
    sensor_regions: dict[str, tuple[float, float, float, float]] = field(default_factory=lambda: {})
    _recenter: int = 0                  # select-key presses done THIS ready-cycle (centre cam)
    _cast: int = 0

    def __post_init__(self) -> None:
        self.sensor_regions = {"cooldown": self.cooldown_region}

    def next(self, s: Situation) -> Step | None:
        select_hero: IntentId = "select_hero"
        cast_ability: IntentId = "cast_ability"
        # graceful STOP when the game ends / we leave in-game (defeat -> dialog/menu).
        # In-game the tag is in_game, unknown (a panel covers the HUD), or loading;
        # anything else means the hero/game is gone -> end the maintain loop.
        if s["tag"] not in ("in_game", "unknown", "loading"):
            return None
        if self.count > 0 and self._cast >= self.count:     # count<=0 = run forever
            return None
        brightness = s["state"].get("cooldown", 0.0)
        if brightness <= self.ready_threshold:              # ON COOLDOWN -> wait + re-poll
            self._recenter = 0                              # re-centre fresh next ready-cycle
            return Step(wait=True, settle=self.wait_settle)
        # READY: re-centre the camera on the hero RIGHT BEFORE the cast (the hero
        # moves; the 2nd select-key press centres the camera on its CURRENT spot, so
        # the fixed screen-centre target lands wherever the hero wandered), THEN cast.
        if self._recenter < 2:
            return Step(select_hero, via="key", force_key=self.select_key, settle=0.4)
        # activate the icon then click the (now-centred-on-hero) target, back-to-back
        # (chained so the target-cursor doesn't lapse between the two clicks).
        return Step(cast_ability, blind=self.activate,
                    chain=[self.activate, self.target], settle=self.settle)

    def on_acted(self, step: Step) -> None:
        if step.chain is not None:          # a real cast -> count it, re-centre next time
            self._cast += 1
            self._recenter = 0
        elif step.force_key is not None:    # a re-centre select press
            self._recenter += 1


def make_cast(spec: str) -> tuple[CastPlanner, str]:
    """Build a CastPlanner from `spec` = "<hero> <ability> [count]". `count` may be
    a number, or 0 / "forever" / "loop" to MAINTAIN THE CYCLE indefinitely (cast
    each time the cooldown is done, until the game ends — defeat/leave in-game).
    Resolves the AbilitySpec from the WC3 registry (apps.wc3.heroes). Env overrides
    (normalized): CAST_TARGET="nx ny", CAST_SETTLE (post-cast), CAST_WAIT (re-poll)."""
    parts = spec.split()
    if len(parts) < 2:
        raise ValueError("cast spec = '<hero> <ability> [count|forever]'")
    hero, ability = parts[0], parts[1]
    raw = parts[2] if len(parts) > 2 else "5"
    count = 0 if raw.lower() in ("forever", "loop") else int(raw)   # <=0 => indefinite
    ab = heroes.find_ability(hero, ability)
    if ab is None:
        raise ValueError(f"unknown ability {hero}/{ability} (see apps/wc3/heroes.py ABILITIES)")
    target = ab["target"] or (0.5, 0.45)
    if os.environ.get("CAST_TARGET"):
        tx, ty = os.environ["CAST_TARGET"].split()
        target = (float(tx), float(ty))
    # Per cast costs up to ~(cooldown/wait_settle) wait steps + the cast; give a
    # generous cap so a bounded run never trips the engine ceiling, and a large one
    # for the indefinite maintain loop (which really ends on the terminal-tag stop).
    indefinite = count <= 0
    cap = 100_000 if indefinite else count * 40 + 20
    return (CastPlanner(
        select_key=ab["select_key"], activate=heroes.ability_activate(ab), target=target,
        cooldown_region=heroes.ability_cooldown_region(ab),
        ready_threshold=heroes.ability_ready_threshold(),
        count=(0 if indefinite else count), settle=float(os.environ.get("CAST_SETTLE", "0.6")),
        wait_settle=float(os.environ.get("CAST_WAIT", "1.0")), max_steps=cap), "")


def make_pick_hero(spec: str) -> tuple[PickHeroPlanner, str]:
    """Build a PickHeroPlanner. `spec` is a registry hero key ("frog"/"clawed"/
    "muradin"/...) or a raw "<barracks_nx> <barracks_ny> <col> <row>". Registry mode
    verifies the barracks name (barracks_<type> anchor); raw mode skips verify."""
    parts = spec.split()
    if len(parts) == 1:
        name = parts[0].lower()
        h = heroes.HEROES.get(name)
        if h is None:
            raise ValueError(f"unknown hero {name!r} (known: {sorted(heroes.HEROES)})")
        if "barracks" not in h or "col" not in h or "row" not in h:
            ready = sorted(k for k in heroes.HEROES if heroes.is_pick_ready(k))
            raise ValueError(
                f"hero {name!r} is not pick-ready — its barracks and/or command-card "
                f"cell (col,row) must be measured LIVE on our render before pick_hero "
                f"can click it (do NOT guess). Pick-ready heroes: {ready}.")
        b = heroes.BARRACKS[h["barracks"]]
        return (PickHeroPlanner(b["blind"],
                                heroes.card_cell(h["col"], h["row"]),
                                f"barracks_{b['type']}", spawn=h.get("spawn_anchor", ""),
                                reset=BASE_RESET), "")
    if len(parts) == 4:
        # RAW spec: caller-supplied coords, no camera assumption -> no reset.
        return (PickHeroPlanner((float(parts[0]), float(parts[1])),
                                heroes.card_cell(int(parts[2]), int(parts[3])), "",
                                reset=None), "")
    raise ValueError("pick_hero spec = '<hero>' or '<barracks_nx> <barracks_ny> <col> <row>'")


def _left_lan(s: Situation) -> bool:
    """Join done-condition (resolution #4): the joiner actually left `lan`. The
    joiner lobby has no Start button -> detect reads `unknown`; `dialog` means
    the join didn't take, so 'joined' = tag not in {lan, dialog}."""
    return s["tag"] not in ("lan", "dialog")


# ---- the join refresh-bounce wrapper (resolution #5) ------------------------
# The join budget. The LAN list isn't live (CLAUDE.md) and a HUMAN host may take a
# long time to appear, so the DEFAULT is effectively UNBOUNDED — keep bouncing
# (Esc -> `l`) until the host shows and the join takes. Cap with SF_JOIN_BOUNCES=<n>
# (0/unset = infinite). max_steps is set so the engine treats the join as
# LONG-RUNNING (opts out of stuck-detection on the recurring `lan` tag). The runner
# Step `timeout` is the real wall-clock ceiling (recon's short join timeout bounds
# it regardless of these caps).
_INFINITE_STEPS = 1_000_000


def _join_bounces() -> int:
    """The bounce cap: SF_JOIN_BOUNCES (>0), else infinite (a human host is slow)."""
    n = int(os.environ.get("SF_JOIN_BOUNCES", "0"))
    return n if n > 0 else _INFINITE_STEPS


@dataclass
class JoinGuard:
    """Wraps the join ScriptPlanner to inject the LAN refresh-bounce (back->lan)
    when a join attempt doesn't take — porting join.sh's refresh_lan loop as
    data, not prose. The LAN game list is not live (CLAUDE.md): a stale/empty
    list needs Esc->main, `l`->lan to repopulate.

    Model = join.sh's retry loop: run one select_row+join_game CYCLE; if it left
    `lan` we are joined -> inject the RACE-SET (open own dropdown, pick Human) ONCE,
    then we are done; if we are STILL in `lan` after the cycle exhausts, inject the
    bounce (Escape -> `l`) and RESET the inner script for another attempt. The bounce
    fires per failed cycle, not mid-cycle, and is capped at max_bounces."""
    inner: ScriptPlanner
    race: tuple[tuple[float, float], tuple[float, float]] = ((0.0, 0.0), (0.0, 0.0))
    max_bounces: int = field(default_factory=_join_bounces)
    # >0 => the engine runs the join LONG (opts out of stuck-detection on recurring
    # `lan`), so infinite bounces actually get to fire (see planner_max_steps).
    max_steps: int = _INFINITE_STEPS
    _bounces: int = 0
    _navs: int = 0
    _joined: bool = False
    _settled: bool = False
    _raced: bool = False
    _bounce_q: list[Step] = field(default_factory=lambda: [])

    def next(self, s: Situation) -> Step | None:
        if self._bounce_q:
            return self._bounce_q.pop(0)
        # main->lan NAV: a behaviour `join` started from the main menu has no way
        # into the LAN screen (make_join begins at the game list). Until we have
        # left lan (joined), if we are sitting on main_menu press `l` to enter LAN.
        # Bounded by the bounce cap so it can never loop forever; doesn't consume an
        # inner step / a bounce.
        if not self._joined and s["tag"] == "main_menu" and self._navs < self.max_bounces:
            self._navs += 1
            return Step(force_key="l", settle=2.0)
        step = self.inner.next(s)
        if step is not None:
            return step
        # the script ran a full select+join cycle. If we LEFT lan we joined the
        # lobby: set the race to Human ONCE (open the dropdown then pick Human as a
        # chained click — the list auto-closes ~1s, so no capture between), then done.
        if _left_lan(s):
            self._joined = True            # in the lobby -> stop the main->lan nav
            # First SETTLE: the join->lobby transition isn't instant; firing the
            # dropdown click on the very first lobby frame was flaky (UI not ready ->
            # open didn't register -> race stayed Random). Wait one beat so the lobby
            # renders AND _race_target detects the dropdown on a stable frame.
            if not self._settled:
                self._settled = True
                return Step(wait=True, settle=1.5)
            if not self._raced:
                self._raced = True
                drop, human = self._race_target(s)
                set_race: IntentId = "set_race"
                # chain_delay 0.8: the dropdown list render lag is inconsistent —
                # 0.4 sometimes dropped the Human pick (race stayed Random). 0.8
                # matched the reliable manual timing. Still < the ~1s auto-close.
                return Step(set_race, blind=drop, chain=[drop, human],
                            chain_delay=0.8, settle=1.0)
            return None
        # still in lan -> the join didn't take -> bounce + retry.
        if s["tag"] == "lan" and self._bounces < self.max_bounces:
            self._bounces += 1
            self.inner.reset()         # reset for the next attempt
            self._bounce_q = [Step(force_key="Escape", settle=2.0),
                              Step(force_key="l", settle=2.0)]
            return self._bounce_q.pop(0)
        return None

    def _race_target(self, s: Situation) -> tuple[tuple[float, float], tuple[float, float]]:
        """The (dropdown, Human) click coords for the race-set, NORMALIZED.

        Priority:
          1. the TWIN — resolve_lobby_race off s["lobby"] (the self slot's own
             race-dropdown coord + the Human offset). Race-independent self
             detection picks the bot's row, so this is the robust target.
          2. else the DETECTED `set_race` affordance off the live frame (the bot's
             editable blue 'Random ▼') + the Human offset.
          3. else the blind row-3 fallback (self.race)."""
        twin = resolve_lobby_race(s.get("lobby"), _human_offset())
        if twin is not None:
            return twin
        aff = by_intent(s, "set_race")
        if aff is not None:
            drop = (aff["nx"], aff["ny"])
            dx, dy = _human_offset()
            return drop, (aff["nx"] + dx, aff["ny"] + dy)
        return self.race

    def on_acted(self, step: Step) -> None:
        # bounce + race-set steps don't advance the inner script; real join steps do.
        if step.intent in ("select_row", "join_game"):
            self.inner.on_acted(step)

    def reset(self) -> None:
        """Clear ALL run state so this guard can be re-armed for a fresh join
        cycle (the persistent watchdog re-arms after a kick). Resets the bounce /
        nav counters, the joined/settled/raced latches, the queued bounce, and the
        inner ScriptPlanner."""
        self._bounces = 0
        self._navs = 0
        self._joined = False
        self._settled = False
        self._raced = False
        self._bounce_q = []
        self.inner.reset()


# ---- the watch-and-join poll loop (sit on LAN, refresh, join when host appears) -
@dataclass
class WatchJoinPlanner:
    """PERSISTENT rejoin WATCHDOG: SIT on the LAN screen, poll for the host game,
    join when it appears — and KEEP watching so that after the host KICKS us back
    to the lobby/menu we AUTO-REJOIN, terminating only when the host actually STARTS
    the game (lobby -> loading -> in_game).

    The LAN game list does NOT live-refresh (CLAUDE.md), so each ~10s POLL cycle
    BOUNCES it (Escape -> main, `l` -> back to LAN) to repopulate, then checks
    availability via Situation["state"]["lan_game"] (the coupler's race-column-style
    brightness read of the top game rows; > `floor` == a host game is present). When
    the host appears we WAIT `prejoin_wait` once (let the list settle) then DELEGATE
    to the wrapped JoinGuard, which owns the actual select/join/race-set + the
    lan-bounce retry — we never duplicate any of that here.

    Persistent lifecycle (state machine off s["tag"], IN ORDER):
      - a queued refresh step pending           -> emit it
      - TERMINAL SUCCESS: tag in {in_game, loading} -> None (host Started; STOP).
        Checked BEFORE any kick handling so a normal Start is never read as a kick.
      - SUPERVISING (_joined): we already joined and sit in the lobby watching —
          * lobby                 -> a wait Step (keep watching)
          * lan / main_menu        -> a KICK: one-shot (persist=False) -> None;
                                      else re-arm and FALL THROUGH to POLL.
          * else (transient flicker) -> a wait Step (do NOT re-arm on a flicker).
      - JOINING (_joining latch): full delegation to JoinGuard until it exhausts;
          on exhaustion, tag past lan -> JOINED (start supervising); still at
          lan/main_menu -> gave up -> re-arm + FALL THROUGH to POLL.
      - POLL (not joining, not joined):
          * past lan (joined/lobby/etc.)  -> delegate to JoinGuard (race-set)
          * main_menu                     -> `l` back to LAN (bounded by max_navs)
          * lan + host NOT available       -> queue the Esc/`l` refresh bounce
          * lan + host available, not waited -> the one-time prejoin wait
          * lan + host available, waited   -> COMMIT: latch + delegate the join

    The `_joining` latch hands ALL further control to the inner JoinGuard for the
    duration of one join attempt: without it the wrapper would (a) intercept
    JoinGuard's own Esc->`l` lan-bounce — catching the Escape's transient main_menu
    and firing its OWN `l`, desyncing the two-step bounce — and (b) let a transient
    brightness dip on the HIGHLIGHTED select row (the lan_game region overlaps the
    JOIN_ROW target) drop `avail` and cancel the in-progress join.

    `persist` (default True) re-arms after a kick for the persistent watchdog;
    persist=False keeps the OLD one-shot behaviour (terminate on first kick)."""
    inner: JoinGuard
    floor: float
    refresh_s: float = 8.0
    prejoin_wait: float = 5.0
    max_navs: int = 6
    persist: bool = True
    # engine loop cap (read by behaviour.planner_max_steps): a PERSISTENT watchdog
    # must OUTLAST the default MAX_STEPS=40 across many kick/rejoin cycles (each
    # cycle spends several steps) — 5000 steps covers a long session. >0 also makes
    # the run long_running (opts out of stuck-detection; harmless here — the
    # lan<->main / lobby tags alternate, never tripping the same-tag stuck guard).
    max_steps: int = 5000
    _navs: int = 0
    _waited: bool = False
    _joining: bool = False
    _joined: bool = False
    _refresh_q: list[Step] = field(default_factory=lambda: [])

    def next(self, s: Situation) -> Step | None:
        tag = s["tag"]
        if self._refresh_q:
            return self._refresh_q.pop(0)
        # TERMINAL SUCCESS: the host Started (lobby -> loading -> in_game). STOP
        # watching. MUST precede kick handling so a normal Start is never a "kick".
        # In_game is the REAL terminal; `loading` is a defensive belt — in the wired
        # behaviour guard_in_game waits `loading` out BEFORE it reaches the planner,
        # so the loading arm normally never fires (it guards a planner used without
        # that guard, e.g. a unit test).
        if tag in ("in_game", "loading"):
            return None
        # SUPERVISING: we have joined and sit in the lobby keeping watch.
        if self._joined:
            if tag == "lobby":
                return Step(wait=True, settle=2.0)             # sit + keep watching
            if tag in ("lan", "main_menu"):
                if not self.persist:
                    return None                                # one-shot: done
                self._rearm()                                  # kicked -> re-poll
                # FALL THROUGH to POLL below.
            else:
                return Step(wait=True, settle=1.0)             # transient flicker -> wait
        # JOINING: committed -> JoinGuard owns nav/bounce/select/join/race-set.
        elif self._joining:
            step = self.inner.next(s)
            if step is not None:
                return step
            # inner exhausted: decide joined-vs-gave-up by tag.
            if tag not in ("lan", "main_menu"):
                self._joining = False
                self._joined = True
                return Step(wait=True, settle=2.0)             # reached lobby -> supervise
            self._rearm()                                      # gave up at lan -> re-poll
            # FALL THROUGH to POLL below.
        # POLL: not joining, not joined (or just re-armed) — find/commit a join.
        if tag not in ("lan", "main_menu"):
            # joined / past lan -> JoinGuard finishes (race-set in the joiner lobby).
            return self.inner.next(s)
        if tag == "main_menu":
            if self._navs < self.max_navs:
                self._navs += 1
                return Step(force_key="l", settle=2.0)
            return None
        # tag == "lan": check host availability via the brightness state read.
        avail = s.get("state", {}).get("lan_game", 0.0) > self.floor
        if not avail:
            # no host yet -> bounce the list (Esc->main, `l`->lan); the refresh_s
            # settle on `l` paces the cycle to ~10s. Reset the pre-join wait so the
            # next time a host appears we wait the full prejoin_wait again.
            self._waited = False
            self._refresh_q = [Step(force_key="Escape", settle=2.0),
                               Step(force_key="l", settle=self.refresh_s)]
            return self._refresh_q.pop(0)
        if not self._waited:
            self._waited = True
            return Step(wait=True, settle=self.prejoin_wait)   # the 5s pre-join wait, ONCE
        self._joining = True                                   # COMMIT: latch, then delegate
        return self.inner.next(s)                              # delegate the actual join

    def _rearm(self) -> None:
        """Fresh POLL cycle + fresh JoinGuard after a kick / a gave-up join."""
        self._joining = False
        self._joined = False
        self._waited = False
        self._navs = 0
        self._refresh_q = []
        self.inner.reset()

    def on_acted(self, step: Step) -> None:
        # JoinGuard filters to its own select_row/join_game intents, so our nav /
        # refresh / wait steps are harmless no-ops there.
        self.inner.on_acted(step)


def make_watch_join() -> tuple[WatchJoinPlanner, str]:
    """Build the persistent watch-and-rejoin watchdog: wrap a fresh JoinGuard (same
    as the `join` behaviour — JoinGuard(make_join, race=blind fallback)) in a
    WatchJoinPlanner that polls LAN availability against WATCH_JOIN_FLOOR before
    delegating the join, and re-arms on every kick (persist=True)."""
    pj, _ = make_join()
    inner = JoinGuard(pj, race=_race_select())
    return WatchJoinPlanner(inner, floor=WATCH_JOIN_FLOOR, persist=True), ""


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
        # guard_in_game (NOT the menu guard): the joiner lobby reads `unknown` and
        # we must ACT there (set race), not wait it out — so unknown must reach the
        # JoinGuard planner. Dialogs still cleared; lan-bounce lives in JoinGuard.
        pj, gj = make_join()
        return JoinGuard(pj, race=_race_select()), gj, guard_in_game
    if name == "watch_join":
        # SIT on LAN, poll the (non-live) game list by bouncing it, and join when the
        # host appears (delegating to JoinGuard). Same guard as join: unknown/lan must
        # reach the planner (act there), not be waited out.
        p, g = make_watch_join()
        return p, g, guard_in_game
    if name == "send_resource":
        # goal = "<kind> <row> <clicks>" (kind=gold|lumber; clicks = +100 each). In-
        # game guard (the Alliances panel reads unknown — blind clicks not blocked).
        parts = goal.split()
        if len(parts) < 3:
            raise ValueError("send_resource needs goal '<gold|lumber> <row> <clicks>'")
        p, g = make_send_resource(parts[0], int(parts[1]), int(parts[2]))
        return p, g, guard_in_game
    if name == "pick_hero":
        # goal = "<hero>" (registry) or "<barracks_nx> <barracks_ny> <col> <row>".
        p, g = make_pick_hero(goal)
        return p, g, guard_in_game
    if name == "cast":
        # goal = "<hero> <ability> [count]". State-driven (cooldown brightness);
        # in-game guard (the panel-free HUD reads in_game, but unknown frames mid-
        # cast must not be waited out by the planner — guard_in_game leaves unknown).
        p, g = make_cast(goal)
        return p, g, guard_in_game
    if name == "learn":
        # goal = "<select_key> <col> <row>" (e.g. "F1 2 1"). In-game guard (the open
        # learn panel covers hud_menubar -> phase reads unknown; blind clicks must
        # not be waited out).
        p, g = make_learn_skill(goal)
        return p, g, guard_in_game
    if name == "upskill":
        # goal = "<hero>" (frog/admiral/thief/lord/assassin). Key-only sequence; the
        # open skill menu covers the HUD -> in-game guard (don't wait out unknown).
        p, g = make_upskill(goal)
        return p, g, guard_in_game
    if name in ("go_lane", "lane"):
        # goal = "<1-4>". Minimap push + attack-move; in-game guard.
        p, g = make_go_lane(goal)
        return p, g, guard_in_game
    raise ValueError(f"unknown behaviour {name!r} (want drive|host|start|join|watch_join|"
                     "share|send_resource|pick_hero|cast|learn|upskill|go_lane)")
