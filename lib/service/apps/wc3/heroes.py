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

from typing import TypedDict


class Barracks(TypedDict):
    name: str                       # HUD label (verify/detect the right barracks)
    blind: tuple[float, float]      # normalized fallback coord on the fixed grid


class HeroSpec(TypedDict):
    barracks: str                   # a BARRACKS key
    col: int                        # card cell column (1-based, left->right)
    row: int                        # card cell row (1-based, top->bottom)


# Barracks type -> its HUD name (for verify/detect) + blind fallback coord on the
# fixed grid (normalized). Confirmed live: strength -> Muradin/Halahk,
# intelligence -> Clawed the Mur'gul ("the frog").
BARRACKS: dict[str, Barracks] = {
    "strength":     {"name": "High Strength Barracks",      "blind": (0.297, 0.35)},
    "agility":      {"name": "High Agility Range Barracks",  "blind": (0.484, 0.35)},
    "intelligence": {"name": "High Intelligence Barracks",   "blind": (0.700, 0.35)},
}

# Hero key -> barracks type + card cell (1-based). Aliases welcome (frog == clawed).
# Verified: clawed = INT col2/row2 = "Clawed, Mur'gul Shadowcaster" (the purple frog).
HEROES: dict[str, HeroSpec] = {
    "clawed":  {"barracks": "intelligence", "col": 2, "row": 2},
    "frog":    {"barracks": "intelligence", "col": 2, "row": 2},   # alias of clawed
    "muradin": {"barracks": "strength",     "col": 2, "row": 2},
    "halahk":  {"barracks": "strength",     "col": 2, "row": 1},
}

# Command-card icon centres, NORMALIZED. 4 columns x 3 rows; measured at 640x480
# (cols ~496/533/570/607 px, rows ~378/415/452 px). col2/row2 = (0.833,0.865) was
# verified to land on the intended icon.
CARD_COL_X: tuple[float, ...] = (0.775, 0.833, 0.891, 0.949)
CARD_ROW_Y: tuple[float, ...] = (0.788, 0.865, 0.942)


def card_cell(col: int, row: int) -> tuple[float, float]:
    """The normalized click target for command-card cell (col,row), 1-based."""
    return (CARD_COL_X[col - 1], CARD_ROW_Y[row - 1])
