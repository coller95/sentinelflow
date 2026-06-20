#!/usr/bin/env python3
"""diff_events tests — the PURE cross-frame delta of the stateful twin.

Over synthetic GameState pairs (no device, no async, no app): each rule fires on
the matching change and stays quiet under its floor. Mirrors test_state's
no-device style.

    .venv/bin/python -m unittest discover -s lib/service/tests
"""
from __future__ import annotations

import os
import sys
import unittest

# package root = lib/service (so `core.*` resolves).
_SVC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SVC not in sys.path:
    sys.path.insert(0, _SVC)

from apps.wc3.heroes import card_cell  # noqa: E402
from core.engine.model import (  # noqa: E402
    HP_DROP,
    Event,
    GameState,
    Selection,
    Slot,
    diff_events,
)


def _sel(present: bool = False, is_hero: bool | None = None, name: str | None = None,
         hp: float | None = None, mana: float | None = None) -> Selection:
    return {"present": present, "is_hero": is_hero, "name": name,
            "hp_frac": hp, "mana_frac": mana}


def _card(ready: dict[tuple[int, int], bool] | None = None) -> list[Slot]:
    """The 12 card cells; `ready` maps (col,row)->ready (occupied tracks ready)."""
    ready = ready or {}
    out: list[Slot] = []
    for row in range(1, 4):
        for col in range(1, 5):
            r = ready.get((col, row), False)
            nx, ny = card_cell(col, row)
            out.append({"col": col, "row": row, "nx": nx, "ny": ny,
                        "brightness": 100.0 if r else 0.0,
                        "occupied": r, "ready": r,
                        "hotkey": None, "tooltip": None, "identity": None})
    return out


def _state(tag: str = "in_game", sel: Selection | None = None,
           card: list[Slot] | None = None) -> GameState:
    return {"tag": tag, "selection": sel or _sel(),
            "card": card if card is not None else _card(), "lobby": None,
            "minimap": None, "gold": None, "stop_idle": None, "skill_point": None,
            "hero_present": None, "gold_zero": None}


def _kinds(events: list[Event]) -> list[str]:
    return [e["kind"] for e in events]


class TestDiffEvents(unittest.TestCase):
    def test_prev_none_is_single_phase_change(self) -> None:
        ev = diff_events(None, _state(tag="lobby"))
        self.assertEqual(_kinds(ev), ["phase_change"])
        self.assertIn("lobby", ev[0]["detail"])

    def test_no_change_is_empty(self) -> None:
        s = _state()
        self.assertEqual(diff_events(s, _state()), [])

    def test_phase_change(self) -> None:
        ev = diff_events(_state(tag="lobby"), _state(tag="in_game"))
        self.assertEqual(_kinds(ev), ["phase_change"])
        self.assertEqual(ev[0]["detail"], "lobby -> in_game")

    def test_defeat_emits_phase_change_and_defeat(self) -> None:
        ev = diff_events(_state(tag="in_game"), _state(tag="defeat"))
        self.assertEqual(_kinds(ev), ["phase_change", "defeat"])

    def test_selection_changed_on_present(self) -> None:
        ev = diff_events(_state(sel=_sel(present=False)), _state(sel=_sel(present=True)))
        self.assertEqual(_kinds(ev), ["selection_changed"])

    def test_selection_changed_on_hero_or_name(self) -> None:
        a = _state(sel=_sel(present=True, is_hero=False, name="grunt"))
        b = _state(sel=_sel(present=True, is_hero=True, name="frog"))
        self.assertEqual(_kinds(diff_events(a, b)), ["selection_changed"])

    def test_hp_dropped(self) -> None:
        a = _state(sel=_sel(present=True, hp=0.9))
        b = _state(sel=_sel(present=True, hp=0.5))
        self.assertEqual(_kinds(diff_events(a, b)), ["hp_dropped"])

    def test_hp_recovered(self) -> None:
        a = _state(sel=_sel(present=True, hp=0.4))
        b = _state(sel=_sel(present=True, hp=0.8))
        self.assertEqual(_kinds(diff_events(a, b)), ["hp_recovered"])

    def test_hp_change_under_floor_is_quiet(self) -> None:
        a = _state(sel=_sel(present=True, hp=0.50))
        b = _state(sel=_sel(present=True, hp=0.50 - HP_DROP / 2))
        self.assertEqual(diff_events(a, b), [])

    def test_hp_none_either_side_is_quiet(self) -> None:
        a = _state(sel=_sel(present=True, hp=None))
        b = _state(sel=_sel(present=True, hp=0.2))
        self.assertEqual(diff_events(a, b), [])

    def test_mana_spent(self) -> None:
        a = _state(sel=_sel(present=True, mana=0.9))
        b = _state(sel=_sel(present=True, mana=0.6))
        self.assertEqual(_kinds(diff_events(a, b)), ["mana_spent"])

    def test_mana_under_floor_is_quiet(self) -> None:
        a = _state(sel=_sel(present=True, mana=0.90))
        b = _state(sel=_sel(present=True, mana=0.88))
        self.assertEqual(diff_events(a, b), [])

    def test_ability_used_per_slot(self) -> None:
        a = _state(card=_card({(1, 1): True}))
        b = _state(card=_card({(1, 1): False}))
        ev = diff_events(a, b)
        self.assertEqual(_kinds(ev), ["ability_used"])
        self.assertIn("1,1", ev[0]["detail"])

    def test_ability_ready_per_slot(self) -> None:
        a = _state(card=_card({(2, 3): False}))
        b = _state(card=_card({(2, 3): True}))
        ev = diff_events(a, b)
        self.assertEqual(_kinds(ev), ["ability_ready"])
        self.assertIn("2,3", ev[0]["detail"])

    def test_lobby_pair_no_ability_or_selection_events(self) -> None:
        # PHASE-AWARE: lobby frames carry an EMPTY card -> no in-game deltas. Even
        # with selection/card differences present, only quiet (no spurious events).
        a = _state(tag="lobby", sel=_sel(present=False), card=[])
        b = _state(tag="lobby", sel=_sel(present=True, is_hero=True), card=[])
        self.assertEqual(diff_events(a, b), [])

    def test_lobby_to_lobby_phase_quiet_otherwise(self) -> None:
        # same tag, empty cards -> nothing at all.
        s = _state(tag="lobby", card=[])
        self.assertEqual(diff_events(s, _state(tag="lobby", card=[])), [])

    def test_in_game_pair_still_emits_ability(self) -> None:
        # the gate must NOT suppress real in-game deltas (both cards non-empty).
        a = _state(card=_card({(1, 1): True}))
        b = _state(card=_card({(1, 1): False}))
        self.assertEqual(_kinds(diff_events(a, b)), ["ability_used"])

    def test_phase_change_fires_even_into_lobby(self) -> None:
        # phase_change is NOT gated on the card — a transition to lobby still fires.
        ev = diff_events(_state(tag="in_game"), _state(tag="lobby", card=[]))
        self.assertEqual(_kinds(ev), ["phase_change"])

    def test_combined_changes(self) -> None:
        a = _state(tag="lobby", sel=_sel(present=False), card=_card({(1, 1): True}))
        b = _state(tag="in_game", sel=_sel(present=True, hp=0.5), card=_card({(1, 1): False}))
        a["selection"]["hp_frac"] = 0.9       # so hp diff fires
        kinds = _kinds(diff_events(a, b))
        self.assertIn("phase_change", kinds)
        self.assertIn("selection_changed", kinds)
        self.assertIn("hp_dropped", kinds)
        self.assertIn("ability_used", kinds)


if __name__ == "__main__":
    unittest.main()
