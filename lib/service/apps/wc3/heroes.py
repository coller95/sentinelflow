#!/usr/bin/env python3
"""heroes.py — the Dark-map hero-pick REGISTRY (app data, declarative).

Picking a hero = select the right-typed barracks (its command card holds that
attribute's heroes) -> click the hero's card cell -> the hero spawns. This module
is just the DATA: which barracks each hero lives in, and where each barracks /
card cell sits. The flow that drives it is flows.make_pick_hero; adding a hero is
one line here, no new code.

All coords NORMALIZED [0,1] (the whole control plane is). The barracks `blind`
coords + card geometry were measured live at 640x480 on the fixed 3x4 barracks
grid; they are env-overridable and will be superseded by name-detection (anchor
the "High <Attr> Barracks" HUD label so the barracks self-locates). `name` is the
HUD label used to VERIFY the right barracks is selected (and, later, to detect it).
"""
from __future__ import annotations

from typing import NotRequired, TypedDict

from core.engine.affordance import OptionSpec


class Barracks(TypedDict):
    name: str                       # HUD label (verify/detect the right barracks)
    type: str                       # strength|agility|intelligence -> verify anchor
                                    # barracks_<type> (the two same-type barracks
                                    # share a HUD name, so the anchor is the TYPE).
    blind: tuple[float, float]      # normalized fallback coord on the fixed grid


class HeroSpec(TypedDict):
    barracks: NotRequired[str]      # a BARRACKS key — OMITTED = barracks UNKNOWN
                                    # (pick_hero refuses; upskill still works).
    skills: list[str]               # learn-key priority order (empty = no skill order)
    col: NotRequired[int]           # card cell column (1-based) — OMITTED = cell NOT
                                    # measured live on OUR render yet (pick_hero refuses).
    row: NotRequired[int]           # card cell row (1-based) — same: omitted = unmeasured.
    spawn_anchor: NotRequired[str]  # anchor present once the hero is spawned+selected
                                    # (the hero NAME text) — POST-click spawn verify.
                                    # Omitted -> no spawn verify (pre-click only).


# Barracks key -> its HUD name (for verify/detect), barracks TYPE (-> verify anchor
# barracks_<type>), + blind coord on the fixed grid (normalized). There are SIX
# barracks in a 3-col x 2-row layout: two Strength + two Intelligence each share a
# HUD name (disambiguated only by position), the two Agility differ (Range vs Melee).
# Coords are LIVE-VERIFIED THIS SESSION at the minimap-reset base reference (camera
# reset to base via a minimap click, then each barracks clicked + its HUD name read).
BARRACKS: dict[str, Barracks] = {
    "strength_top":        {"name": "High Strength Barracks",     "type": "strength",     "blind": (0.250, 0.167)},
    "strength_bottom":     {"name": "High Strength Barracks",     "type": "strength",     "blind": (0.250, 0.375)},
    "agility_range":       {"name": "High Agility Range Barracks", "type": "agility",      "blind": (0.445, 0.167)},
    "agility_melee":       {"name": "High Agility Melee Barracks", "type": "agility",      "blind": (0.445, 0.375)},
    "intelligence_top":    {"name": "High Intelligence Barracks", "type": "intelligence", "blind": (0.641, 0.188)},
    "intelligence_bottom": {"name": "High Intelligence Barracks", "type": "intelligence", "blind": (0.641, 0.375)},
}

# Hero key -> ONE unified record: barracks type, learn-key skill order, and (when
# MEASURED LIVE on our render) the command-card cell (col,row) + spawn anchor.
# Aliases welcome (frog == clawed). A hero is PICK-READY iff it has BOTH a barracks
# key AND a (col,row) cell; omitting either makes pick_hero refuse loudly rather
# than guess (has_pick_cell / barracks_of / flows.make_pick_hero). Skill orders are
# render-independent key hotkeys, so upskill works wherever a non-empty order exists.
#
# LIVE-VERIFIED THIS SESSION (user-given, in_game at the minimap-reset base
# reference): frog/clawed/admiral/thief/lord/assassin/child barracks + command-card
# cells. No two pick-ready heroes share a (barracks, col, row) cell.
HEROES: dict[str, HeroSpec] = {
    # --- PICK-READY (barracks + cell live-verified this session) ---
    "frog":     {"barracks": "intelligence_top", "skills": ["t", "e", "w", "q", "r"],
                 "col": 2, "row": 2, "spawn_anchor": "hero_clawed"},  # alias of clawed
    "clawed":   {"barracks": "intelligence_top", "skills": ["t", "e", "w", "q", "r"],
                 "col": 2, "row": 2, "spawn_anchor": "hero_clawed"},
    "admiral":  {"barracks": "strength_bottom", "skills": ["t", "e", "r", "w", "q"],
                 "col": 4, "row": 1},
    "thief":    {"barracks": "agility_melee", "skills": ["r", "q", "e", "t", "w"],
                 "col": 3, "row": 1},
    "lord":     {"barracks": "strength_bottom", "skills": ["t", "w", "r", "e", "q"],
                 "col": 2, "row": 1},
    "assassin": {"barracks": "agility_melee", "skills": ["t", "r", "e", "w", "q"],
                 "col": 2, "row": 1},
    "child":    {"barracks": "intelligence_top", "skills": [],  # no skill order (upskill refuses)
                 "col": 4, "row": 2},
    # --- LEGACY, UNVERIFIED on the 6-barracks reference -> barracks OMITTED so
    #     is_pick_ready is False (pick_hero refuses). halahk's old provisional cell
    #     (strength,2,1) COLLIDED with lord's verified cell; the user does not need
    #     either. Kept (not deleted) for the record; skills stay empty. ---
    "muradin":  {"skills": []},   # legacy/unverified -> barracks unknown -> pick refuses
    "halahk":   {"skills": []},   # legacy/unverified -> barracks unknown -> pick refuses
}

# Command-card icon centres, NORMALIZED. 4 columns x 3 rows; measured at 640x480
# (cols ~496/533/570/607 px, rows ~378/415/452 px). col2/row2 = (0.833,0.865) was
# verified to land on the intended icon.
CARD_COL_X: tuple[float, ...] = (0.775, 0.833, 0.891, 0.949)
CARD_ROW_Y: tuple[float, ...] = (0.788, 0.865, 0.942)


def card_cell(col: int, row: int) -> tuple[float, float]:
    """The normalized click target for command-card cell (col,row), 1-based."""
    return (CARD_COL_X[col - 1], CARD_ROW_Y[row - 1])


# The hero command-card "learn skills" (+) button = cell col4/row2 (verified live:
# F1 selects the hero, clicking here opens the skill-learn panel — a fixed 3x4
# grid of learnable skills at the SAME card geometry, so card_cell(col,row)
# addresses a skill in the opened panel too).
LEARN_BUTTON: tuple[float, float] = card_cell(4, 2)


# --- ABILITY REGISTRY -------------------------------------------------------
# An in-game ability = a castable command-card icon with a cooldown. The MODEL
# (discover -> record -> infer): discovery measured the facts below; we RECORD
# them here so the runtime INFERS readiness cheaply (read the cooldown_region's
# brightness via the generic state sensor; mean > ready_threshold == ready).
# All coords/regions NORMALIZED [0,1]. Adding an ability is one line here.

class AbilitySpec(TypedDict):
    hero: str                                        # a HEROES key (the owner)
    select_key: str                                  # hotkey that selects the hero (e.g. "F1")
    activate: tuple[float, float]                    # command-card cell to activate the ability
    cooldown_region: tuple[float, float, float, float]  # (nx0,ny0,nx1,ny1) the icon's brightness box
    ready_threshold: float                           # mean brightness above this == off cooldown
    target: tuple[float, float] | None               # cast target (None = no target / self)


# (hero, ability) -> spec. Verified LIVE (2-instance recon, this session):
# clawed/frog stack_buff = +20 all stats to a friendly unit (stacks); cast confirmed
# ("A blessing of the night", +20 Str/Agi/Int in the stat panel). Command-card
# row3/col2 (0.833,0.948). LIVE CORRECTIONS to the discovery estimates:
#  - target: (0.5,0.45) MISSED the hero; (0.461,0.406) lands on it after F1+F1
#    centres the camera (select_key pressed twice -> hero at this point).
#  - ready_threshold: the cooldown box reads ~51 READY vs ~33-36 ON COOLDOWN (NOT
#    the ~9 first guessed — that was the "must target a unit" error state). 30 does
#    NOT separate (33>30 reads ready mid-cooldown); 44 is the clean midpoint.
ABILITIES: dict[tuple[str, str], AbilitySpec] = {
    ("clawed", "stack_buff"): {
        "hero": "clawed",
        "select_key": "F1",
        "activate": (0.833, 0.948),
        "cooldown_region": (0.805, 0.917, 0.8625, 0.975),
        "ready_threshold": 44.0,
        "target": (0.461, 0.406),
    },
}

# Hero aliases resolve through HEROES, but the ABILITIES table is keyed by the
# canonical hero name; this maps any alias to the canonical key for lookup.
_HERO_CANON: dict[str, str] = {"frog": "clawed"}


# --- UPSKILL: per-hero learn-priority key order ------------------------------
# ABSORBED game knowledge (a sibling bot's Dark-map config) re-expressed as OUR
# data, now folded into the unified HEROES table (each record's "skills"): open the
# skill menu with OPEN_SKILLS_KEY, press each skill hotkey in that PRIORITY ORDER
# (spend whatever points are available, top-of-list first), close with Esc. Pure
# game hotkeys (no pixel coords) -> portable; flow = flows.make_upskill. (Child uses
# card-cell clicks not keys in the source -> empty skill order until cells are
# measured live on OUR render.)
OPEN_SKILLS_KEY = "o"


def skill_order(hero: str) -> list[str] | None:
    """The upskill learn-key order for `hero` (alias-resolved), or None if the hero
    is unknown OR has no skill order (empty list — e.g. child/muradin/halahk)."""
    spec = HEROES.get(_HERO_CANON.get(hero, hero), HEROES.get(hero))
    if spec is None or not spec["skills"]:
        return None
    return list(spec["skills"])


def has_pick_cell(hero: str) -> bool:
    """True iff the resolved hero record has BOTH a measured card cell (col, row).
    False = the cell is UNMEASURED on our render -> pick_hero must refuse (no guess)."""
    spec = HEROES.get(_HERO_CANON.get(hero, hero), HEROES.get(hero))
    return spec is not None and "col" in spec and "row" in spec


def barracks_of(hero: str) -> Barracks | None:
    """The resolved hero's Barracks entry (alias-aware), or None if the hero is
    unknown OR its barracks is not yet resolved on our render."""
    spec = HEROES.get(_HERO_CANON.get(hero, hero), HEROES.get(hero))
    if spec is None or "barracks" not in spec:
        return None
    return BARRACKS[spec["barracks"]]


def is_pick_ready(hero: str) -> bool:
    """True iff the hero has BOTH a resolved barracks AND a measured card cell ->
    pick_hero can build it without guessing. False -> pick_hero refuses."""
    return barracks_of(hero) is not None and has_pick_cell(hero)


# --- LANES: minimap push targets ---------------------------------------------
# ABSORBED: lane-push minimap points (normalized; they fall INSIDE our minimap
# region 0.0125..0.1875 / 0.7875..0.9604, so plausibly compatible) + the shared
# attack-move screen target. Each lane = click the minimap point, attack-move (A)
# to the target, recenter (F1 F1). Coords from the source bot's resolution ->
# env-overridable + NEEDS LIVE VERIFY on OUR render. Flow = flows.make_go_lane.
ATTACK_MOVE_KEY = "a"
LANE_MINIMAP: dict[int, tuple[float, float]] = {
    1: (0.061, 0.838), 2: (0.083, 0.841), 3: (0.121, 0.841), 4: (0.140, 0.841),
}
LANE_TARGET: tuple[float, float] = (0.659, 0.410)   # attack-move screen destination


def find_ability(hero: str, ability: str) -> AbilitySpec | None:
    """Look up an AbilitySpec by (hero, ability), resolving hero aliases."""
    return ABILITIES.get((_HERO_CANON.get(hero, hero), ability))


def ability_option_specs() -> list[OptionSpec]:
    """Derive the STATE-gated OptionSpecs from ABILITIES: each (hero, ability)
    becomes a state-detector option whose availability is read off
    Situation["state"][f"cd_<hero>_<ability>"] (the cooldown brightness) vs the
    ability's ready_threshold — available == OFF cooldown. gate_anchor=hud_menubar
    so the option only appears in-game (menus never show ability options). The
    matching cooldown region per state_key is exposed by option_state_regions()
    (apps/wc3/intents.py) so /situation samples it even with no planner running.

    The state_key namespace (cd_<hero>_<ability>) is DISTINCT from the "cooldown"
    key CastPlanner uses for its own sensor — so this surface sampling never
    collides with a running cast planner's region."""
    specs: list[OptionSpec] = []
    for (hero, ability), ab in ABILITIES.items():
        specs.append({
            "intent": f"cast_{ability}",
            "detector": "state",
            "state_key": f"cd_{hero}_{ability}",
            "threshold": ab["ready_threshold"],
            "gate_anchor": "hud_menubar",
            "activate": ab["activate"],
            "select_key": ab["select_key"],
            "unavailable_reason": "on cooldown",
        })
    return specs


def ability_cooldown_regions() -> dict[str, tuple[float, float, float, float]]:
    """The cooldown brightness region per ability state_key (cd_<hero>_<ability>),
    so /situation can sample them into Situation["state"] for the state-detector
    options — independent of any running planner."""
    return {f"cd_{hero}_{ability}": ab["cooldown_region"]
            for (hero, ability), ab in ABILITIES.items()}
