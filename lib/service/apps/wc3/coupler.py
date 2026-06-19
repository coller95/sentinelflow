#!/usr/bin/env python3
"""coupler.py — WC3Coupler: binds the core engines to WC3's app data (app layer).

This is the WC3 implementation of core.coupler.Coupler. It owns ALL game
knowledge the service needs: the preloaded anchor templates, the phase rules +
canonical render res (apps/wc3/rules.py), the perception data tables
(apps/wc3/intents.py), and the named-behaviour flow registry (apps/wc3/flows.py).

The service stays app-agnostic — it never imports any of those directly; it
drives this Coupler:
  - load()        -> core.detect.load_anchors(this app's assets/anchors)
  - perceive()    -> derive_phase(PHASE_RULES) then read_situation(wc3 tables)
  - phase()       -> (tag, score, Found) for the /phase payloads
  - flow()        -> the make_*/guard selection (ported from flows.make_planner)
  - wait_tags     -> WC3 WAIT_TAGS
"""
from __future__ import annotations

import os

from core.device.sway import WindowMatch
from core.engine import detect
from core.engine.affordance import Situation, read_options
from core.engine.behaviour import GuardFn, Planner
from core.engine.detect import ACTION_THRESHOLD, Anchors, Found
from core.engine.model import Decision, GameState, Selection, Slot
from core.engine.perceive import Observation, TemplatePerceiver

from apps.wc3 import flows, heroes, policy
from apps.wc3.intents import (
    ANCHOR_INTENT,
    INTENT_HOTKEY,
    KEY_AFFORDANCES,
    OPTION_SPECS,
    WAIT_TAGS,
    option_state_regions,
)
from apps.wc3.rules import CANON, PHASE_RULES, WINDOW

# Command-card cell brightness floors for the GameState twin (mean grayscale of a
# cell box). MEASURED LIVE (capture agent, in_game, hero selected): empty row3
# cells read 6.3-20.4; occupied row1 cells 47.9-72.5; a borderline occupied cell
# (row2col2=32.7, neighbour-icon bleed) sits just above the empty floor. So
# EMPTY_FLOOR=25 (above the brightest empty), READY_FLOOR=40 (above the dimmest
# clearly-occupied). Env-overridable for re-tuning without a code change.
EMPTY_FLOOR: float = float(os.environ.get("SF_CARD_EMPTY_FLOOR", "25.0"))
READY_FLOOR: float = float(os.environ.get("SF_CARD_READY_FLOOR", "40.0"))

# Half-extent of a card cell box, NORMALIZED, around the cell centre. Rough — the
# brightness read just needs to sit inside one icon, not span its neighbours.
_CELL_HALF_W: float = 0.025
_CELL_HALF_H: float = 0.035

# Anchor that proves a HERO is the current selection (the bottom stats panel's
# "Intelligence:" stat label — only a hero unit shows the attribute stat block).
# Present (>= ACTION_THRESHOLD) in `found` -> selection.is_hero = True; it also
# gates the HP/mana reads (no hero selected -> no stat bars to read).
_HERO_ANCHOR: str = "hero_selected"

# HP / mana readers (MEASURED LIVE — WC3 1.26a has NO graphical bars; the portrait
# panel shows coloured TEXT "198/198" (green) / "448/448" (cream-white). We count
# the glyph-colour pixel density in the text box and rescale by the full-value
# baseline so a full bar reads ~1.0. Regions/colours/baselines are env-overridable.
def _region_env(var: str, default: tuple[float, float, float, float]
                ) -> tuple[float, float, float, float]:
    raw = os.environ.get(var)
    if not raw:
        return default
    p = tuple(float(x) for x in raw.split(","))
    if len(p) != 4:
        raise SystemExit(f"!! {var} must be nx0,ny0,nx1,ny1")
    return (p[0], p[1], p[2], p[3])


def _color_env(var: str, default: tuple[int, int, int]) -> tuple[int, int, int]:
    raw = os.environ.get(var)
    if not raw:
        return default
    p = tuple(int(x) for x in raw.split(","))
    if len(p) != 3:
        raise SystemExit(f"!! {var} must be b,g,r")
    return (p[0], p[1], p[2])


_HP_REGION = _region_env("SF_HP_REGION", (0.275, 0.9437, 0.3625, 0.9708))
_MANA_REGION = _region_env("SF_MANA_REGION", (0.275, 0.9792, 0.3625, 0.9958))
_HP_COLOR_BGR = _color_env("SF_HP_COLOR", (0, 162, 0))            # pure-green glyphs
_MANA_COLOR_BGR = _color_env("SF_MANA_COLOR", (241, 208, 187))    # cream-white glyphs
# Glyph-density at the FULL value (text, not a fill bar — peaks well below 1.0).
_HP_FULL_BASELINE = float(os.environ.get("SF_HP_FULL_BASELINE", "0.135"))
_MANA_FULL_BASELINE = float(os.environ.get("SF_MANA_FULL_BASELINE", "0.147"))

# This app's anchor crops live alongside it (apps/wc3/assets/anchors/*.png).
_ANCHOR_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "assets", "anchors")
# Discovery sprites for the SEE harness (apps/wc3/assets/sprites/*.png): static
# crops of WORLD objects to self-locate by multi-scale template match (e.g. a
# barracks), camera-independent — what a fixed `blind` coord cannot do. Empty dir
# -> sf see returns []. Distinct from anchors (HUD-fixed) on purpose.
_SPRITE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "assets", "sprites")


class WC3Coupler:
    """Coupler implementation for WC3. Holds the preloaded anchor templates (built
    on the worker thread by load()) and binds the core engines to the WC3 data
    tables."""

    wait_tags: frozenset[str] = WAIT_TAGS
    window_match: WindowMatch = WINDOW

    def __init__(self) -> None:
        self._anchors: Anchors = {}
        self._perceiver: TemplatePerceiver = TemplatePerceiver({})

    def load(self) -> None:
        """Preload the WC3 anchor templates AND the discovery sprites. Called inside
        the worker job (cv2 is thread-affine) before any perceive/phase/see call.
        load_anchors is the generic png->template loader; sprites reuse it. A
        missing/empty sprites dir yields an empty Perceiver (sf see -> [])."""
        self._anchors = detect.load_anchors(_ANCHOR_DIR)
        sprites = detect.load_anchors(_SPRITE_DIR) if os.path.isdir(_SPRITE_DIR) else {}
        self._perceiver = TemplatePerceiver(sprites)

    def perceive(self, frame: str, screen: tuple[int, int]) -> Situation:
        """One frame -> the WC3 Situation carrying the UNIFIED Option model:
        find_anchors, derive_phase, sample the option state-regions off the SAME
        frame, then read_options with the WC3 perception + option tables. The
        returned Situation has BOTH the available-only `affordances` (unchanged
        contract — by_intent reads this) AND the full can+cannot `options`.

        State sampling happens HERE (the coupler owns the WC3 region data) so
        /situation shows ability can/cannot even with no planner running; on a menu
        frame the gate_anchor (hud_menubar) is absent so nothing extra is computed
        beyond the cheap region reads, and no bogus ability option appears."""
        found = detect.find_anchors(frame, self._anchors, canon=CANON)
        tag, score = detect.derive_phase(found, PHASE_RULES)
        # Sample the state-option regions only when the in-game HUD is present —
        # every state option gates on hud_menubar, so on a menu frame there is
        # nothing to read (RISK 6: empty on menu frames, no extra capture work).
        state = ({name: detect.region_mean(frame, r)
                  for name, r in option_state_regions().items()}
                 if "hud_menubar" in found else {})
        affs, options = read_options(
            found, screen, tag, score, state,
            intent_map=ANCHOR_INTENT, hotkeys=INTENT_HOTKEY,
            key_specs=KEY_AFFORDANCES, option_specs=OPTION_SPECS)
        return {"tag": tag, "score": round(score, 4), "affordances": affs,
                "raw": found, "state": state, "options": options}

    def see(self, frame: str, screen: tuple[int, int],
            query: str | None) -> list[Observation]:
        """One frame -> DISCOVERED Observations via the WC3 TemplatePerceiver
        (multi-scale match over the loaded sprites). `query` narrows to one sprite
        label; None reports every sprite found. No sprites loaded -> []."""
        return self._perceiver.look(frame, screen, query=query)

    def option_state_regions(self) -> dict[str, tuple[float, float, float, float]]:
        """The coupler-owned state regions /situation samples so the STATE-detector
        options have evidence with no planner running (the ability cooldown
        regions). The engine never knows what a region means."""
        return option_state_regions()

    def phase(self, frame: str) -> tuple[str, float, Found]:
        """One frame -> (phase tag, score, anchor dict). The service rebuilds the
        /phase json|anchor|actions payloads from this Found."""
        found = detect.find_anchors(frame, self._anchors, canon=CANON)
        tag, score = detect.derive_phase(found, PHASE_RULES)
        return tag, score, found

    def read_state(self, frame: str, screen: tuple[int, int]) -> GameState:
        """One frame -> the GameState twin (phase 1b, cheap CV only).

        tag reuses the phase derivation (find_anchors + derive_phase, as phase()).
        card: each command-card cell (col 1..4, row 1..3) becomes a Slot — a small
        NORMALIZED box around the cell centre (heroes.card_cell), its mean
        brightness (detect.region_mean) deciding occupied (> EMPTY_FLOOR) and ready
        (occupied and > READY_FLOOR). selection.present = any cell occupied.

        Phase-1b fills the formerly-None fields from CHEAP CV:
          - is_hero: True iff the hero_selected anchor is present (>= ACTION_THRESHOLD)
            in this frame's found-anchors, else False (the stats panel only shows
            for a hero unit).
          - hp_frac/mana_frac: the coloured-glyph density of the portrait HP/mana
            TEXT boxes (detect.region_color_ratio), rescaled by the measured full
            baseline -> ~1.0 at full. Only read when a hero IS selected (no hero ->
            no stat text -> stays None, honest). name stays None (needs OCR/VLM).
        `screen` is unused (cheap CV is res-independent via normalized boxes) but
        kept for the read_state contract / phase 2."""
        _ = screen
        found = detect.find_anchors(frame, self._anchors, canon=CANON)
        tag, _score = detect.derive_phase(found, PHASE_RULES)
        card: list[Slot] = []
        for col in range(1, 5):
            for row in range(1, 4):
                cx, cy = heroes.card_cell(col, row)
                box = (cx - _CELL_HALF_W, cy - _CELL_HALF_H,
                       cx + _CELL_HALF_W, cy + _CELL_HALF_H)
                b = detect.region_mean(frame, box)
                occupied = b > EMPTY_FLOOR
                card.append({"col": col, "row": row, "brightness": b,
                             "occupied": occupied,
                             "ready": occupied and b > READY_FLOOR})
        hero = found.get(_HERO_ANCHOR)
        is_hero = hero is not None and hero["score"] >= ACTION_THRESHOLD
        # HP/mana text only exists when a hero is selected -> None otherwise (honest).
        hp_frac = (detect.region_color_ratio(frame, _HP_REGION, _HP_COLOR_BGR,
                                             full_baseline=_HP_FULL_BASELINE)
                   if is_hero else None)
        mana_frac = (detect.region_color_ratio(frame, _MANA_REGION, _MANA_COLOR_BGR,
                                               full_baseline=_MANA_FULL_BASELINE)
                     if is_hero else None)
        selection: Selection = {
            "present": any(s["occupied"] for s in card),
            "is_hero": is_hero, "name": None,
            "hp_frac": hp_frac, "mana_frac": mana_frac}
        return {"tag": tag, "selection": selection, "card": card}

    def decide(self, state: GameState) -> list[Decision]:
        """The twin -> recommended actions (the situation->decision layer). Pure;
        the WC3 policy lives in apps/wc3/policy.decide."""
        return policy.decide(state)

    def flow(self, name: str, goal: str) -> tuple[Planner, str, GuardFn]:
        """A named behaviour -> its (planner, resolved goal, guard_fn) — the WC3
        flow registry (flows.make_planner)."""
        return flows.make_planner(name, goal)
