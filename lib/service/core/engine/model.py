#!/usr/bin/env python3
"""model.py — the GAME-STATE TWIN schema (app-agnostic, pure types).

A typed model of the live game, updated FROM the frame each read; decisions read
the twin, not raw pixels. Phase 1 = the VISIBLE twin from CHEAP CV (no VLM, no
OCR): the command-card cells and whether something is selected. Schema is
generic-RTS-ish TypedDicts the app coupler fills (apps/wc3/coupler.read_state).

UNKNOWN is first-class (None): a single cheap frame can't read everything (a
unit's hp/mana fraction, its name, whether the selection is a hero) — those stay
None until phase 2 fills them. Never fake certainty the frame can't give.

Pure types: no device, no app import — core/ stays reusable by any app.
"""
from __future__ import annotations

from typing import NotRequired, TypedDict


class Slot(TypedDict):
    """One command-card cell — a cell of the 12-cell command card (the bottom-right
    HUD, a FIXED screen position the whole game). The command card is the PRIMARY
    in-game control surface: most in-game actions go through clicking a cell (or
    pressing its hotkey). This Slot models one cell across TWO READ TIERS:

      CHEAP (filled EVERY frame by the maintainer, ~1.5Hz coupler.read_state):
        col, row    — the grid position.
        nx, ny      — the FIXED HUD click coord of this cell (heroes.card_cell);
                      ALWAYS filled (the cell never moves), so /cell can act on it.
        brightness  — mean grayscale of the cell box (the cheap-CV signal).
        occupied    — an icon is present (brightness above the empty floor).
        ready       — occupied AND lit (above the ready floor — not dimmed/cooldown).

      RICH (NOT read every frame — filled later by an on-demand hover/discover pass;
      ALWAYS PRESENT but default None until that pass runs, so the twin JSON shape
      is stable and every reader sees the keys):
        hotkey      — the cell's command key. CUSTOM per ability in this map (NOT
                      positional), so it is NOT derivable from col/row — only a
                      hover/discover read can fill it. None = not yet read.
        tooltip     — the cell's hover text. None = not yet read.
        identity    — what ability/hero this cell is. None = not yet read.
    """
    col: int                # card cell column (1-based, left->right)
    row: int                # card cell row (1-based, top->bottom)
    nx: float               # the FIXED HUD click coord (normalized) — ALWAYS filled
    ny: float               # the FIXED HUD click coord (normalized) — ALWAYS filled
    brightness: float       # mean grayscale of the cell box (the cheap-CV signal)
    occupied: bool          # an icon is present (brightness above the empty floor)
    ready: bool             # occupied AND lit (above the ready floor — not dimmed/cooldown)
    hotkey: str | None      # RICH: the cell's command key (CUSTOM, not positional); None until hover/discover
    tooltip: str | None     # RICH: the cell's hover text; None until hover/discover
    identity: str | None    # RICH: what ability/hero this cell is; None until hover/discover


class CellAction(TypedDict):
    """The PURE resolution of "act on card cell (col,row) via `via`" against a twin:
    either a click at the cell's fixed HUD coord, or a key press of its hotkey.
    `kind` == "click" -> use (nx,ny); kind == "key" -> use `key`. The service runs
    whichever the resolver picked; the decision itself is deviceless + testable."""
    kind: str                  # "click" | "key"
    nx: float | None           # click coord (set when kind == "click")
    ny: float | None           # click coord (set when kind == "click")
    key: str | None            # hotkey to press (set when kind == "key")


def resolve_cell(card: list[Slot], col: int, row: int,
                 via: str) -> CellAction | None:
    """PURE: given the maintained card + a (col,row,via), decide HOW to trigger the
    cell. None == no such cell (caller -> 400/clear error). Otherwise:

      via == "key" AND the slot has a hotkey -> press that hotkey.
      else (via == "click", OR via == "key" but the hotkey is unknown/None) ->
           click the slot's fixed HUD coord (nx,ny). The hotkey is CUSTOM per
           ability + only filled by a later discover pass, so "key" gracefully
           falls back to the always-present click coord until then.

    No device, no app, no I/O — the service wraps this and runs the chosen op."""
    slot = next((s for s in card if s["col"] == col and s["row"] == row), None)
    if slot is None:
        return None
    if via == "key" and slot["hotkey"] is not None:
        return {"kind": "key", "nx": None, "ny": None, "key": slot["hotkey"]}
    return {"kind": "click", "nx": slot["nx"], "ny": slot["ny"], "key": None}


class Selection(TypedDict):
    """The currently-selected unit. None == UNKNOWN (honest: a cheap frame can't read it)."""
    present: bool                # something is selected (any card cell occupied)
    is_hero: bool | None         # selection is a hero (phase 2 — None for now)
    name: str | None             # the unit's HUD name (phase 2/OCR — None for now)
    hp_frac: float | None        # health bar fraction [0,1] (phase 2 — None for now)
    mana_frac: float | None      # mana bar fraction [0,1] (phase 2 — None for now)


class LobbySlot(TypedDict):
    """One game-lobby player slot (a row in the lobby's player list). Read with
    cheap CV off a lobby frame. `race`/`kind` are UNKNOWN (None / "empty") until
    the lobby templates land + the geometry is tuned live.

    nx/ny are the NORMALIZED click target of THIS row's race-dropdown — the ACT
    coord for the row (mirroring the 12-cell Slot, which carries its fixed HUD
    click coord). A behaviour reads them straight off the twin to open this row's
    race control, never re-deriving a coord that can move."""
    row: int                     # slot row index (1-based, top->bottom)
    kind: str                    # "open" | "computer" | "player" | "empty"
    race: str | None             # "human"|"orc"|"undead"|"nightelf"|"random" or None=unknown
    is_self: bool                # this slot is THIS instance's own player
    nx: float                    # NORMALIZED click target of this row's race-dropdown
    ny: float                    # NORMALIZED click target of this row's race-dropdown


class LobbyState(TypedDict):
    """The game-lobby twin for one frame: the player slots + the selected map.
    Filled only on a lobby screen (host OR joiner); else GameState.lobby is None."""
    slots: list[LobbySlot]       # the lobby's player-list rows
    map: str | None              # the selected map name (None=unknown until OCR/template)


def resolve_lobby_race(lobby: LobbyState | None,
                       human_offset: tuple[float, float]
                       ) -> tuple[tuple[float, float], tuple[float, float]] | None:
    """PURE: given the lobby twin + the Human-entry offset, resolve the race-set
    click pair for THIS instance's own slot — ((dropdown coord), (Human-entry
    coord)). The dropdown coord is the self slot's (nx,ny); the Human-entry coord
    is that plus `human_offset` (the 2nd item in the opened race list).

    None == no self slot to act on (lobby is None, or no slot has is_self True).
    No device, no app import, no I/O — the caller builds the chained click from the
    pair (mirrors resolve_cell: a deviceless, testable resolution off the twin)."""
    if lobby is None:
        return None
    slot = next((s for s in lobby["slots"] if s["is_self"]), None)
    if slot is None:
        return None
    drop = (slot["nx"], slot["ny"])
    human = (slot["nx"] + human_offset[0], slot["ny"] + human_offset[1])
    return drop, human


class MinimapState(TypedDict):
    """The minimap sub-model for one in_game frame, from CHEAP CV only (no OCR/VLM).
    The minimap (bottom-left HUD) is the highest-value cheap signal: enemy presence
    (red blips), own-force presence (own team colour), and the camera viewport box
    (the white rectangle = where the camera currently looks). Filled only in_game;
    GameState.minimap is None otherwise."""
    enemy_strength: float                  # enemy-colour pixel density/area in the minimap [0,1]
    own_strength: float                    # own-team-colour pixel density/area [0,1]
    camera: tuple[float, float] | None     # viewport-box centre, NORMALIZED 0..1 WITHIN the minimap; None=not found
    enemy_near_base: bool | None           # derived threat flag; None=unknown


class GameState(TypedDict):
    """The visible twin for one frame: phase tag, the selection, the 12 card cells,
    and (on a lobby screen) the lobby sub-model. `lobby` is None off a lobby
    screen; `card`/`selection` are the in-game fields (empty/all-None off in_game);
    `minimap` is the in-game minimap sub-model (None off in_game).
    Superset — /state consumers reading tag/selection/card stay valid."""
    tag: str                 # the derived phase tag (reuses phase detection)
    selection: Selection     # what (if anything) is selected (all-empty off in_game)
    card: list[Slot]         # the 12 command-card cells (empty list off in_game)
    lobby: LobbyState | None  # the lobby sub-model on a lobby screen, else None
    minimap: MinimapState | None  # the minimap sub-model in_game, else None
    # ---- in_game-only routine-sensing fields (None off in_game) ----
    # The player gold amount. None == UNKNOWN/unread: an exact integer read needs
    # digit-OCR (not yet built — phase 2), so it stays None for now. A routine rule
    # that gates on gold treats None as "can't tell" and must not fire on it.
    gold: int | None
    # The hero is in STOP/idle mode — derived in the coupler from a command-card
    # "Stop" cell being lit. None off in_game / until calibrated (so a routine rule
    # keying on idleness only fires once the coupler actually reads it).
    stop_idle: bool | None
    # A hero skill point is unspent/available — derived in the coupler from the
    # learn-button cell (4,2) GLOW (bright when a point is waiting). None off
    # in_game OR when the glow read is AMBIGUOUS/uncalibrated (UNKNOWN is honest).
    # A routine rule gating on it (e.g. upskill) treats None as "can't tell".
    skill_point: bool | None
    # We OWN a hero at all — derived in the coupler from the PERSISTENT left-edge
    # hero-list ICON (a portrait button WC3 shows on the screen's left edge for every
    # hero you own, ALWAYS, independent of selection or camera). True = the icon cell
    # reads bright (a portrait is there); False = dark/empty (no hero owned). None off
    # in_game OR when the read can't support a verdict (UNKNOWN is honest). DISTINCT
    # from selection.is_hero (selection-based, false-positives on a starting unit at
    # game start): this reads the left-edge OWNED-hero icon specifically. A routine
    # pick rule gates on this (True -> a hero already exists -> don't re-pick).
    hero_present: bool | None
    # The player gold is ZERO — derived in the coupler by an ANCHOR CV-COMPARE
    # (template match of the gold==0 number field, gold_zero.png) over the gold-number
    # band, NOT a brightness read. True = gold reads 0 (the box matches the all-zero
    # anchor); False = gold is non-zero (the box differs); None off in_game OR when the
    # read can't support a verdict (UNKNOWN is honest). DISTINCT from `gold` (the exact
    # integer, still None pending digit-OCR): this is just the zero/non-zero question a
    # send_gold rule needs to skip an empty treasury. A routine rule gating on it treats
    # None as "can't tell" and must not fire on it.
    gold_zero: bool | None


class Decision(TypedDict):
    """One recommended action read off the twin (the situation->decision layer; the
    app's policy fills it — see apps/wc3/policy.decide). Generic structure so the
    core seam stays app-agnostic; `target` is a NORMALIZED click coord or None."""
    action: str                        # "cast"|"select_hero"|"retreat"|"alert"|"wait"|"idle"
    ability: str | None                # the ability name when action=="cast"
    reason: str                        # human-legible why (shown at GET /decide)
    target: tuple[float, float] | None  # NORMALIZED activate coord for a cast, else None
    # The cast AIM coord (where the ability lands), distinct from `target` (the
    # command-card ICON to click to activate it). Filled by the policy only for a
    # cast; NotRequired so non-cast Decision literals stay valid + /decide readers
    # that predate it don't break. The actor's enact reads it via .get().
    aim_target: NotRequired[tuple[float, float] | None]


# ---- cross-frame events (the STATEFUL twin) ---------------------------------
# A single GameState snapshot can't tell you what CHANGED — only diff_events,
# fed the previous + current snapshot, can. These tunable floors gate the
# noisy continuous signals (hp/mana fractions wobble a little frame to frame).
HP_DROP = 0.05      # hp_frac fall above this -> hp_dropped (implies under attack)
HP_RISE = 0.05      # hp_frac rise above this -> hp_recovered
MANA_DROP = 0.05    # mana_frac fall above this -> mana_spent (implies a cast)


class Event(TypedDict):
    """One cross-frame delta the snapshot alone can't express (derived by
    diff_events from prev->cur). `kind` is a small vocabulary
    (phase_change/selection_changed/hp_dropped/hp_recovered/mana_spent/
    ability_used/ability_ready/enemy_appeared/defeat); `detail` is human-legible
    specifics."""
    kind: str
    detail: str


class Twin(TypedDict):
    """The maintained, stateful view returned by GET /state: the latest snapshot
    plus the recent cross-frame events. A superset of GameState (current's fields
    are spread alongside `events` in the payload) so existing readers don't break."""
    current: GameState
    events: list[Event]


def diff_events(prev: GameState | None, cur: GameState) -> list[Event]:
    """PURE cross-frame delta: what CHANGED from `prev` to `cur`, derived only from
    the existing GameState fields. No device, no app, no I/O. prev=None means the
    first observation -> a single phase_change to cur.tag (nothing to diff against).

    Rules (small + legible):
      * tag changed              -> phase_change "<prev> -> <cur>"
                                    (+ a "defeat" event if cur.tag == "defeat")
      * the IN-GAME-ONLY deltas below fire ONLY when BOTH prev and cur are
        in-game frames (a non-empty card both sides — the phase-aware twin leaves
        the card EMPTY off in_game, so a lobby/menu frame yields no spurious
        selection/hp/mana/ability events):
          * selection present/is_hero/name changed -> selection_changed
          * hp_frac both known, drop > HP_DROP   -> hp_dropped (under attack)
                                rise > HP_RISE   -> hp_recovered
          * mana_frac both known, drop > MANA_DROP -> mana_spent (a cast)
          * per card slot (matched by col,row): ready True->False -> ability_used
                                                ready False->True -> ability_ready
    """
    if prev is None:
        return [{"kind": "phase_change", "detail": f"-> {cur['tag']}"}]
    events: list[Event] = []

    if prev["tag"] != cur["tag"]:
        events.append({"kind": "phase_change",
                       "detail": f"{prev['tag']} -> {cur['tag']}"})
        if cur["tag"] == "defeat":
            events.append({"kind": "defeat", "detail": "side wiped"})

    # The remaining deltas are IN-GAME-ONLY. The phase-aware twin fills the card
    # only on an in_game frame, so a non-empty card both sides == both in-game;
    # gate on it so lobby/menu frames never emit selection/hp/mana/ability noise.
    if not (prev["card"] and cur["card"]):
        return events

    ps, cs = prev["selection"], cur["selection"]
    if (ps["present"] != cs["present"] or ps["is_hero"] != cs["is_hero"]
            or ps["name"] != cs["name"]):
        events.append({"kind": "selection_changed",
                       "detail": f"present={cs['present']} hero={cs['is_hero']} name={cs['name']}"})

    php, chp = ps["hp_frac"], cs["hp_frac"]
    if php is not None and chp is not None:
        if php - chp > HP_DROP:
            events.append({"kind": "hp_dropped",
                           "detail": f"{php:.2f} -> {chp:.2f} (under attack)"})
        elif chp - php > HP_RISE:
            events.append({"kind": "hp_recovered", "detail": f"{php:.2f} -> {chp:.2f}"})

    pmp, cmp = ps["mana_frac"], cs["mana_frac"]
    if pmp is not None and cmp is not None and pmp - cmp > MANA_DROP:
        events.append({"kind": "mana_spent", "detail": f"{pmp:.2f} -> {cmp:.2f} (cast)"})

    # Minimap threat edge: enemy_near_base rising into True (from False/None/no
    # minimap) -> enemy_appeared. Gated on both minimap blocks present (both in_game,
    # already implied by the non-empty-card guard above) so menu/lobby never fires it.
    pmm, cmm = prev["minimap"], cur["minimap"]
    if (pmm is not None and cmm is not None
            and cmm["enemy_near_base"] is True
            and pmm["enemy_near_base"] is not True):
        events.append({"kind": "enemy_appeared",
                       "detail": f"enemy_strength {pmm['enemy_strength']:.3f} -> "
                                 f"{cmm['enemy_strength']:.3f} (near base)"})

    prev_slots = {(s["col"], s["row"]): s for s in prev["card"]}
    for s in cur["card"]:
        was = prev_slots.get((s["col"], s["row"]))
        if was is None:
            continue
        if was["ready"] and not s["ready"]:
            events.append({"kind": "ability_used",
                           "detail": f"slot {s['col']},{s['row']}"})
        elif not was["ready"] and s["ready"]:
            events.append({"kind": "ability_ready",
                           "detail": f"slot {s['col']},{s['row']}"})
    return events
