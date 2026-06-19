#!/usr/bin/env python3
"""Policy tests: apps.wc3.policy.decide is the PURE situation->decision layer over
the GameState twin. No device, no frame — we build synthetic GameStates directly
(a helper sets the phase tag, selection, and per-cell readiness) and assert the
recommended actions.

Covers: not-in-game -> wait; selection-but-not-a-hero -> select_hero; hero with
the stack_buff slot (col2,row3) ready -> a cast of stack_buff at its activate
coord; hero with that slot NOT ready -> idle; hero + low hp -> an alert surfaces.
Plus WC3Coupler.decide passes through to policy.decide on a literal GameState.

    .venv/bin/python -m unittest discover -s lib/service/tests
"""
from __future__ import annotations

import os
import sys
import unittest

# package root = lib/service (so `core.*` / `apps.*` resolve).
_SVC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SVC not in sys.path:
    sys.path.insert(0, _SVC)

from apps.wc3 import policy  # noqa: E402
from apps.wc3.coupler import WC3Coupler  # noqa: E402
from core.engine.model import GameState, Selection, Slot  # noqa: E402

# The stack_buff slot (col2,row3) and its activate coord, per heroes.ABILITIES.
STACK_SLOT = (2, 3)
STACK_TARGET = (0.833, 0.948)


def _state(tag: str = "in_game", *, present: bool = True,
           is_hero: bool | None = True, hp_frac: float | None = 1.0,
           ready_slots: set[tuple[int, int]] | None = None) -> GameState:
    """A synthetic GameState twin: every card cell occupied, only `ready_slots`
    ready (the rest occupied-but-not-ready). selection fields are overridable."""
    ready_slots = ready_slots or set()
    card: list[Slot] = []
    for col in range(1, 5):
        for row in range(1, 4):
            ready = (col, row) in ready_slots
            card.append({"col": col, "row": row, "brightness": 50.0,
                         "occupied": True, "ready": ready})
    sel: Selection = {"present": present, "is_hero": is_hero, "name": None,
                      "hp_frac": hp_frac, "mana_frac": 1.0}
    return {"tag": tag, "selection": sel, "card": card, "lobby": None,
            "minimap": None}


class TestPolicyDecide(unittest.TestCase):
    def test_not_in_game_waits(self) -> None:
        out = policy.decide(_state(tag="lobby"))
        self.assertEqual([d["action"] for d in out], ["wait"])

    def test_present_not_hero_selects_hero(self) -> None:
        out = policy.decide(_state(present=True, is_hero=False))
        self.assertEqual([d["action"] for d in out], ["select_hero"])

    def test_no_selection_selects_hero(self) -> None:
        out = policy.decide(_state(present=False, is_hero=None))
        self.assertEqual([d["action"] for d in out], ["select_hero"])

    def test_hero_stack_buff_ready_casts(self) -> None:
        out = policy.decide(_state(ready_slots={STACK_SLOT}))
        casts = [d for d in out if d["action"] == "cast"]
        self.assertEqual(len(casts), 1)
        self.assertEqual(casts[0]["ability"], "stack_buff")
        self.assertEqual(casts[0]["target"], STACK_TARGET)

    def test_hero_slot_not_ready_idles(self) -> None:
        out = policy.decide(_state(ready_slots=set()))
        self.assertEqual([d["action"] for d in out], ["idle"])

    def test_low_hp_alerts(self) -> None:
        out = policy.decide(_state(hp_frac=0.1, ready_slots=set()))
        self.assertIn("alert", [d["action"] for d in out])

    def test_coupler_passes_through(self) -> None:
        st = _state(ready_slots={STACK_SLOT})
        self.assertEqual(WC3Coupler().decide(st), policy.decide(st))


if __name__ == "__main__":
    unittest.main()
