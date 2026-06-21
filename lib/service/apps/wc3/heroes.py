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

import os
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
    # learn order T first (user's build), then E, W, Q, R. T is an ultimate not
    # learnable at L1, but make_upskill presses each key in order and a locked/maxed
    # skill is a HARMLESS no-op — so a fixed sequence spends each level's point on the
    # highest-priority CURRENTLY-learnable skill (T as soon as it unlocks).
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
# An in-game ability = a castable command-card icon with a cooldown. The MODEL is
# now CELL-DERIVED: the ONLY positional datum is the command-card `cell` (col,row)
# the ability sits in. Everything else DERIVES from the fixed card grid + the
# generic twin cell.ready signal:
#   - the activate click          = card_cell(cell)                (ability_activate)
#   - the cooldown brightness box = the SAME box the coupler card read uses, around
#     card_cell(cell)                                              (ability_cooldown_region)
#   - the ready threshold         = the generic card ready floor   (ability_ready_threshold)
# So discovery only has to fill cell/hotkey/targeted/target per hero (the tooltip
# sweep), not hand-measure coords/regions/thresholds. All coords/regions
# NORMALIZED [0,1]. Adding an ability is one CELL line here.

# Half-extent of a card cell brightness box, NORMALIZED, around the cell centre.
# THE single source of truth — the coupler card read (_CELL_HALF_W/_CELL_HALF_H in
# coupler.py) imports THESE, so the derived cooldown_region samples the SAME box the
# twin's cell.ready reads (they cannot drift).
CELL_HALF_W: float = 0.025
CELL_HALF_H: float = 0.035

# The generic card "ready" floor (mean cell brightness above this == off cooldown),
# shared with the coupler twin (READY_FLOOR / SF_CARD_READY_FLOOR). The option model
# + cast planner read THIS instead of a per-ability hand-measured threshold.
CARD_READY_FLOOR: float = float(os.environ.get("SF_CARD_READY_FLOOR", "40.0"))


class AbilitySpec(TypedDict):
    hero: str                            # a HEROES key (the owner)
    select_key: str                      # hotkey that selects the hero (e.g. "F1")
    cell: tuple[int, int]                # command-card cell (col,row, 1-based) — the
                                         # ONLY positional field; everything derives.
    hotkey: str | None                   # the ability's OWN hotkey to press; None ->
                                         # click the cell to activate.
    targeted: bool                       # True == needs an aim click after activation
    target: tuple[float, float] | None   # the aim coord when targeted (else None)


# (hero, ability) -> spec. Verified LIVE (2-instance recon, this session):
# clawed/frog stack_buff = +20 all stats to a friendly unit (stacks); cast confirmed
# ("A blessing of the night", +20 Str/Agi/Int in the stat panel). Its old hand-measured
# activate (0.833,0.948) maps, via the SAME nearest-grid logic the policy uses
# (_slot_of: col nearest 0.833 -> col2, row nearest 0.948 -> row3), to CELL (2,3) —
# so cell=(2,3). card_cell(2,3)=(0.833,0.942) ~= the old activate (0.833,0.948) (ny
# off by 0.006, ~3px) and the derived box ~= the old (0.805,0.917,0.8625,0.975)
# (ny0 off by 0.010) — both map to the SAME card cell, and the box is now BYTE-
# IDENTICAL to the twin's cell.ready box (the guarantee that matters). The ability
# ready floor is now the GENERIC card READY_FLOOR (40), not the old per-ability 44:
# policy.decide already keyed readiness off the twin's cell.ready (READY_FLOOR=40),
# so consolidating drops a redundant 2nd threshold rather than changing policy.
# targeted=True (an aim click follows); hotkey=None (the Dark map binds NO in-game
# cast hotkey to stack_buff — live-verified keys w/x do nothing; "w" is the LEARN
# key — so it's activated by clicking the cell). target = the HERO PORTRAIT
# (0.284,0.900) beside the minimap: VERIFIED LIVE 2026-06-21 as a valid cast target
# (arm via the cell, then click the portrait -> ability_used slot 2,3, slot ready->
# cooldown, mana drop). This is CAMERA-INDEPENDENT — a fixed UI element — replacing
# the old battlefield aim (0.461,0.406) that only landed if the F1+portrait centring
# framed the hero exactly (a missed centre cast on empty ground / the wrong unit).
# LIVE CALIBRATION (frog, joined a real host game, this session): the learn menu
# (select hero F1, press `o`) shows the skills with hotkeys + tooltips. Read with a
# TALLER tip region than the in-game default — SF_TIP_REGION="330 150 640 345" (the
# learn tooltip's NAME/hotkey sit higher than the command-tooltip box). At LEVEL 1
# frog exposes 4 skills, all TARGETED on a unit:
#   Q "Blade of Tides"     — boost a friendly unit's damage (learn cell 1,1)
#   W "Antibius Growth"    — +all-stats, STACKS infinitely  == this stack_buff entry
#   E "Guardian Angel"     — heal + armor + AOE slow/damage  (learn cell 3,1)
#   R "Magical Knot"       — paralyze + DPS an enemy          (learn cell 4,1)
# T (the user's other spam target) is NOT available at level 1 — a higher-level/
# ultimate skill; calibrate its cell once a leveled frog has it learned.
# VERIFIED end to end: learning W placed its spell button at MAIN-card cell (2,3)
# (== this spec's cell) and `cast frog stack_buff` fired it (ability_used slot 2,3).
ABILITIES: dict[tuple[str, str], AbilitySpec] = {
    ("clawed", "stack_buff"): {
        "hero": "clawed",
        "select_key": "F1",
        "cell": (2, 3),
        "hotkey": None,
        "targeted": True,
        "target": (0.284, 0.900),   # the hero PORTRAIT beside the minimap (camera-independent)
    },
}


def ability_activate(spec: AbilitySpec) -> tuple[float, float]:
    """The normalized click target that activates the ability = its card cell."""
    return card_cell(*spec["cell"])


def ability_cooldown_region(spec: AbilitySpec) -> tuple[float, float, float, float]:
    """The NORMALIZED brightness box around the ability's card cell — the SAME box
    (CELL_HALF_W/CELL_HALF_H) the coupler twin reads for cell.ready, so the option
    model's cooldown sample agrees with the twin's readiness read."""
    cx, cy = card_cell(*spec["cell"])
    return (cx - CELL_HALF_W, cy - CELL_HALF_H, cx + CELL_HALF_W, cy + CELL_HALF_H)


def ability_ready_threshold() -> float:
    """The generic card ready floor used for ALL abilities (no per-ability value);
    a cell brighter than this is off cooldown. Shared with the coupler READY_FLOOR."""
    return CARD_READY_FLOOR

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

# Dark-map command-card SKILL SLOT -> hotkey convention: the 5 basic-skill slots are
# learned by the keys q/w/e/r/t (slot 1=q, 2=w, 3=e, 4=r, 5=t). So "the 2nd skill"
# is hotkey "w" — the stack_buff enabler we FRONT-LOAD in make_upskill (prepended to
# the hero's stated order so its point is spent first each pass; once that skill maxes
# at rank 3 the extra press is a harmless WC3 no-op and the stated order takes over).
SKILL_SLOT_HOTKEYS: tuple[str, ...] = ("q", "w", "e", "r", "t")
# The 2nd skill's hotkey ("w"), env-overridable (SF_UPSKILL_FRONTLOAD). Named/derived
# from the slot convention rather than a bare literal in flows.py.
SECOND_SKILL_KEY = os.environ.get("SF_UPSKILL_FRONTLOAD", SKILL_SLOT_HOTKEYS[1])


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


def pickable_heroes() -> list[str]:
    """The DISTINCT pick-ready hero names — the fleet's selectable roster for the
    simple/pick flow (e.g. the dashboard hero dropdown). Aliases are collapsed by
    canonical key (the FIRST alias seen wins, so the int_top hero shows as "frog",
    not its canonical "clawed"); registry order is preserved. Currently the 6
    live-verified picks: frog, admiral, thief, lord, assassin, child."""
    seen: set[str] = set()
    out: list[str] = []
    for h in HEROES:
        if not is_pick_ready(h):
            continue
        canon = _HERO_CANON.get(h, h)
        if canon in seen:
            continue
        seen.add(canon)
        out.append(h)
    return out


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
            "threshold": ability_ready_threshold(),
            "gate_anchor": "hud_menubar",
            "activate": ability_activate(ab),
            "select_key": ab["select_key"],
            "unavailable_reason": "on cooldown",
        })
    return specs


def ability_cooldown_regions() -> dict[str, tuple[float, float, float, float]]:
    """The cooldown brightness region per ability state_key (cd_<hero>_<ability>),
    so /situation can sample them into Situation["state"] for the state-detector
    options — independent of any running planner."""
    return {f"cd_{hero}_{ability}": ability_cooldown_region(ab)
            for (hero, ability), ab in ABILITIES.items()}
