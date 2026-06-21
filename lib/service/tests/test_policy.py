#!/usr/bin/env python3
"""Policy tests: apps.wc3.policy.decide is the PURE situation->decision layer over
the GameState twin. No device, no frame — we build synthetic GameStates directly
(a helper sets the phase tag, selection, and per-cell readiness) and assert the
recommended actions.

Covers: not-in-game -> wait; nothing-selected -> select_hero (gated on
selection.present ALONE — is_hero is perpetually None until phase-2, so it must
NOT gate the select_hero return, else the policy traps there and never casts); hero with
the stack_buff slot (col2,row3) ready -> a cast of stack_buff at its activate
coord; hero with that slot NOT ready -> idle; hero + low hp -> an alert surfaces.
Plus WC3Coupler.decide passes through to policy.decide on a literal GameState.

    .venv/bin/python -m unittest discover -s lib/service/tests
"""
from __future__ import annotations

import os
import sys
import unittest
from typing import cast

# package root = lib/service (so `core.*` / `apps.*` resolve).
_SVC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SVC not in sys.path:
    sys.path.insert(0, _SVC)

from apps.wc3 import heroes, policy  # noqa: E402
from apps.wc3.coupler import WC3Coupler  # noqa: E402
from core.engine.model import GameState, MinimapState, Selection, Slot  # noqa: E402

# The stack_buff slot + its activate coord. STACK_TARGET is an ABSOLUTE literal (NOT
# derived from ability_activate — the function under test — or the assertion would be
# tautological and miss a cell/grid regression). (0.833,0.942) = card_cell(2,3),
# reproducing the OLD hand-measured activate (0.833,0.948) within ~rounding.
_STACK_SPEC = heroes.find_ability("frog", "stack_buff")
assert _STACK_SPEC is not None
STACK_SLOT = _STACK_SPEC["cell"]
STACK_TARGET: tuple[float, float] = (0.833, 0.942)


_NO_MINIMAP = object()   # sentinel: no minimap attached (vs a present flag of None)


def _state(tag: str = "in_game", *, present: bool = True,
           is_hero: bool | None = True, hp_frac: float | None = 1.0,
           ready_slots: set[tuple[int, int]] | None = None,
           enemy_near_base: object = _NO_MINIMAP,
           camera: tuple[float, float] | None = (0.1, 0.9)) -> GameState:
    """A synthetic GameState twin: every card cell occupied, only `ready_slots`
    ready (the rest occupied-but-not-ready). selection fields are overridable.
    `enemy_near_base` given (incl. an explicit None=unknown) -> attach a minimap
    sub-model carrying that flag; the _NO_MINIMAP sentinel leaves minimap None (as
    off a non-in_game frame). `camera` defaults to (0.1,0.9) — far from the default
    RETREAT_BASE (0.5,0.5), so a True threat drifts enough to actually retreat."""
    ready_slots = ready_slots or set()
    card: list[Slot] = []
    for col in range(1, 5):
        for row in range(1, 4):
            ready = (col, row) in ready_slots
            nx, ny = heroes.card_cell(col, row)
            card.append({"col": col, "row": row, "nx": nx, "ny": ny,
                         "brightness": 50.0, "occupied": True, "ready": ready,
                         "hotkey": None, "tooltip": None, "identity": None})
    sel: Selection = {"present": present, "is_hero": is_hero, "name": None,
                      "hp_frac": hp_frac, "mana_frac": 1.0}
    mm: MinimapState | None = None
    if enemy_near_base is not _NO_MINIMAP:
        flag = cast("bool | None", enemy_near_base)
        mm = {"enemy_strength": 0.2 if flag else 0.0, "own_strength": 0.1,
              "camera": camera, "enemy_near_base": flag}
    return {"tag": tag, "selection": sel, "card": card, "lobby": None,
            "minimap": mm, "gold": None, "stop_idle": None, "skill_point": None,
            "hero_present": None, "gold_zero": None}


class TestPolicyDecide(unittest.TestCase):
    def test_not_in_game_waits(self) -> None:
        out = policy.decide(_state(tag="lobby"))
        self.assertEqual([d["action"] for d in out], ["wait"])

    def test_no_selection_selects_hero(self) -> None:
        out = policy.decide(_state(present=False, is_hero=None))
        self.assertEqual([d["action"] for d in out], ["select_hero"])

    def test_present_is_hero_none_does_not_trap_select_hero(self) -> None:
        # THE BUG FIX: is_hero is perpetually None (phase-2, never read). The
        # select_hero return must gate on present ALONE, else `not None` is always
        # True and the policy traps here forever, never reaching cast/idle/retreat.
        # present=True + is_hero=None -> we PROCEED (idle here; a ready slot casts).
        out = policy.decide(_state(present=True, is_hero=None, ready_slots=set()))
        actions = [d["action"] for d in out]
        self.assertNotIn("select_hero", actions)
        self.assertEqual(actions, ["cast"])   # proceeds + casts (cast-anytime)

    def test_present_is_hero_none_casts_when_ready(self) -> None:
        # same present=True/is_hero=None twin, but a ready slot -> the cast branch
        # is now REACHABLE (was dead before the fix).
        out = policy.decide(_state(present=True, is_hero=None, ready_slots={STACK_SLOT}))
        casts = [d for d in out if d["action"] == "cast"]
        self.assertEqual(len(casts), 1)
        self.assertEqual(casts[0]["ability"], "stack_buff")
        self.assertNotIn("select_hero", [d["action"] for d in out])

    def test_hero_stack_buff_ready_casts(self) -> None:
        out = policy.decide(_state(ready_slots={STACK_SLOT}))
        casts = [d for d in out if d["action"] == "cast"]
        self.assertEqual(len(casts), 1)
        self.assertEqual(casts[0]["ability"], "stack_buff")
        self.assertEqual(casts[0]["target"], STACK_TARGET)
        # the cast carries a DISTINCT aim_target (where it lands) vs target (icon)
        self.assertEqual(casts[0].get("aim_target"), (0.284, 0.900))
        self.assertNotEqual(casts[0].get("aim_target"), casts[0]["target"])

    def test_enemy_near_base_retreats_first(self) -> None:
        # threat pre-empts a ready cast: retreat leads, cast follows
        out = policy.decide(_state(ready_slots={STACK_SLOT}, enemy_near_base=True))
        actions = [d["action"] for d in out]
        self.assertEqual(actions[0], "retreat")
        self.assertIn("cast", actions)
        self.assertLess(actions.index("retreat"), actions.index("cast"))

    def test_no_enemy_no_retreat(self) -> None:
        out = policy.decide(_state(ready_slots={STACK_SLOT}, enemy_near_base=False))
        self.assertNotIn("retreat", [d["action"] for d in out])

    def test_retreat_and_low_hp_order(self) -> None:
        out = policy.decide(_state(hp_frac=0.1, ready_slots=set(), enemy_near_base=True))
        # retreat first, then the low-hp alert, then the cast (cast-anytime appends it).
        self.assertEqual([d["action"] for d in out], ["retreat", "alert", "cast"])

    def test_camera_already_on_base_suppresses_retreat(self) -> None:
        # camera AT base (within RETREAT_DRIFT) -> no redundant recentre, just idle
        out = policy.decide(_state(ready_slots=set(), enemy_near_base=True,
                                   camera=policy.RETREAT_BASE))
        self.assertNotIn("retreat", [d["action"] for d in out])

    def test_camera_unknown_still_retreats(self) -> None:
        out = policy.decide(_state(ready_slots=set(), enemy_near_base=True, camera=None))
        self.assertEqual(out[0]["action"], "retreat")

    def test_threat_unknown_does_not_retreat(self) -> None:
        # minimap present but the threat flag is None (unknown) -> never guess retreat
        out = policy.decide(_state(ready_slots=set(), enemy_near_base=None))
        self.assertNotIn("retreat", [d["action"] for d in out])

    def test_hero_slot_not_ready_idles(self) -> None:
        # CAST-ANYTIME: a registered ability emits a cast EVERY cycle, NOT gated on the
        # ready read (the game enforces the real cooldown). A not-ready slot still casts.
        out = policy.decide(_state(ready_slots=set()))
        self.assertEqual([d["action"] for d in out], ["cast"])

    def test_low_hp_alerts(self) -> None:
        out = policy.decide(_state(hp_frac=0.1, ready_slots=set()))
        self.assertIn("alert", [d["action"] for d in out])

    def test_coupler_passes_through(self) -> None:
        st = _state(ready_slots={STACK_SLOT})
        self.assertEqual(WC3Coupler().decide(st), policy.decide(st))


if __name__ == "__main__":
    unittest.main()
