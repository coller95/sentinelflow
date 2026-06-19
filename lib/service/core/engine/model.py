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

from typing import TypedDict


class Slot(TypedDict):
    """One command-card cell: its grid position, brightness, and cheap-CV state."""
    col: int            # card cell column (1-based, left->right)
    row: int            # card cell row (1-based, top->bottom)
    brightness: float   # mean grayscale of the cell box (the cheap-CV signal)
    occupied: bool      # an icon is present (brightness above the empty floor)
    ready: bool         # occupied AND lit (above the ready floor — not dimmed/cooldown)


class Selection(TypedDict):
    """The currently-selected unit. None == UNKNOWN (honest: a cheap frame can't read it)."""
    present: bool                # something is selected (any card cell occupied)
    is_hero: bool | None         # selection is a hero (phase 2 — None for now)
    name: str | None             # the unit's HUD name (phase 2/OCR — None for now)
    hp_frac: float | None        # health bar fraction [0,1] (phase 2 — None for now)
    mana_frac: float | None      # mana bar fraction [0,1] (phase 2 — None for now)


class GameState(TypedDict):
    """The visible twin for one frame: phase tag, the selection, the 12 card cells."""
    tag: str                 # the derived phase tag (reuses phase detection)
    selection: Selection     # what (if anything) is selected
    card: list[Slot]         # the 12 command-card cells (3 rows x 4 cols)


class Decision(TypedDict):
    """One recommended action read off the twin (the situation->decision layer; the
    app's policy fills it — see apps/wc3/policy.decide). Generic structure so the
    core seam stays app-agnostic; `target` is a NORMALIZED click coord or None."""
    action: str                        # e.g. "cast" | "select_hero" | "alert" | "wait" | "idle"
    ability: str | None                # the ability name when action=="cast"
    reason: str                        # human-legible why (shown at GET /decide)
    target: tuple[float, float] | None  # NORMALIZED activate coord for a cast, else None
