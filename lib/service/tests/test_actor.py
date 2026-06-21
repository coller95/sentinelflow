#!/usr/bin/env python3
"""Actor tests: core.engine.actor.run_actor CLOSES the decision loop — read the
twin, ask the policy, ENACT the top decision. Deviceless: a scripted FakeTwinSource
feeds GameStates, the real apps.wc3.policy.decide decides, the real
WC3Coupler.enact maps to device ops, and a FakeEffector records them. No live game.

Covers: a ready ability -> the cast chain (select + portrait-locate + icon + aim);
enemy_near_base
-> a single minimap recentre click (retreat); no hero -> the select hotkey; idle ->
no device act; starting/ending outside in_game -> a clean stop; unknown -> waits;
max_steps -> the maintain loop's normal end.

    .venv/bin/python -m unittest discover -s lib/service/tests
"""
from __future__ import annotations

import asyncio
import os
import sys
import unittest
from collections.abc import Coroutine
from typing import Any

# package root = lib/service (so `core.*` / `apps.*` resolve).
_SVC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SVC not in sys.path:
    sys.path.insert(0, _SVC)

from apps.wc3 import heroes, policy  # noqa: E402
from apps.wc3.coupler import WC3Coupler  # noqa: E402
from core.engine import actor, geometry  # noqa: E402
from core.engine.behaviour import Outcome  # noqa: E402
from core.engine.model import GameState, MinimapState, Selection, Slot  # noqa: E402

MINIMAP_REGION = (0.0125, 0.7875, 0.1875, 0.9604)   # apps/wc3/coupler._MINIMAP_REGION
_STACK_SPEC = heroes.find_ability("frog", "stack_buff")
assert _STACK_SPEC is not None
STACK_ACTIVATE = heroes.ability_activate(_STACK_SPEC)   # stack_buff icon (DERIVED from its cell)
STACK_AIM = (0.284, 0.900)                              # the hero PORTRAIT (camera-independent cast aim)
HERO_PORTRAIT = (0.284, 0.900)                          # apps/wc3/coupler._HERO_PORTRAIT (portrait-locate)


def _twin(tag: str = "in_game", *, present: bool = True, is_hero: bool | None = True,
          ready: bool = False, enemy_near_base: bool | None = None) -> GameState:
    card: list[Slot] = []
    for col in range(1, 5):
        for row in range(1, 4):
            lit = ready and (col, row) == (2, 3)   # the stack_buff slot
            nx, ny = heroes.card_cell(col, row)
            card.append({"col": col, "row": row, "nx": nx, "ny": ny,
                         "brightness": 50.0, "occupied": True, "ready": lit,
                         "hotkey": None, "tooltip": None, "identity": None})
    sel: Selection = {"present": present, "is_hero": is_hero, "name": None,
                      "hp_frac": 1.0, "mana_frac": 1.0}
    mm: MinimapState | None = None
    if enemy_near_base is not None:
        # camera far from policy.RETREAT_BASE so a True threat drifts enough to
        # actually emit a retreat (the policy's camera-drift gate).
        mm = {"enemy_strength": 0.2 if enemy_near_base else 0.0, "own_strength": 0.1,
              "camera": (0.1, 0.9), "enemy_near_base": enemy_near_base}
    return {"tag": tag, "selection": sel, "card": card, "lobby": None, "minimap": mm,
            "gold": None, "stop_idle": None, "skill_point": None,
            "hero_present": None, "gold_zero": None}


class FakeTwinSource:
    """Yields scripted GameStates in order, holding the last once exhausted."""
    def __init__(self, script: list[GameState]) -> None:
        self._script = script
        self._i = 0

    async def twin(self) -> GameState:
        idx = min(self._i, len(self._script) - 1)
        st = self._script[idx]
        if self._i < len(self._script) - 1:
            self._i += 1
        return st


class FakeEffector:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    async def click(self, nx: float, ny: float) -> None:
        self.calls.append(("click", (nx, ny)))

    async def rclick(self, nx: float, ny: float) -> None:
        self.calls.append(("rclick", (nx, ny)))

    async def key(self, k: str) -> None:
        self.calls.append(("key", k))

    async def wait(self, seconds: float) -> None:
        self.calls.append(("wait", seconds))

    def acts(self) -> list[tuple[str, object]]:
        return [c for c in self.calls if c[0] in ("click", "rclick", "key")]


def run(coro: Coroutine[Any, Any, Outcome]) -> Outcome:
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _run(script: list[GameState], **kw: Any) -> tuple[Outcome, FakeEffector]:
    eff = FakeEffector()
    cp = WC3Coupler()
    out = run(actor.run_actor(FakeTwinSource(script), eff, policy.decide, cp.enact, **kw))
    return out, eff


class TestActor(unittest.TestCase):
    def test_cast_then_game_ends(self) -> None:
        out, eff = _run([_twin(ready=True), _twin(tag="main_menu")])
        # cast chain: select (F1) -> portrait-locate -> arm icon -> aim (targeted).
        self.assertEqual(eff.acts(), [
            ("key", "F1"), ("click", HERO_PORTRAIT),
            ("click", STACK_ACTIVATE), ("click", STACK_AIM)])
        self.assertTrue(out["ok"])
        self.assertIn("left in_game", out["reason"])

    def test_retreat_moves_hero_to_base(self) -> None:
        out, eff = _run([_twin(ready=True, enemy_near_base=True), _twin(tag="main_menu")])
        # threat pre-empts the cast: select the hero, then RIGHT-click minimap base
        expect = geometry.recenter_click(MINIMAP_REGION, policy.RETREAT_BASE)
        self.assertEqual(eff.acts(), [("key", "F1"), ("rclick", expect)])
        self.assertTrue(out["ok"])

    def test_threat_and_ready_enacts_only_retreat(self) -> None:
        # both a ready cast AND a threat present: the actor enacts ONLY the top
        # decision (retreat) this cycle, never the whole list -> no cast clicks.
        _out, eff = _run([_twin(ready=True, enemy_near_base=True), _twin(tag="main_menu")])
        expect = geometry.recenter_click(MINIMAP_REGION, policy.RETREAT_BASE)
        self.assertEqual(eff.acts(), [("key", "F1"), ("rclick", expect)])
        self.assertNotIn(("click", STACK_ACTIVATE), eff.acts())

    def test_select_hero_presses_hotkey(self) -> None:
        _out, eff = _run([_twin(present=False, is_hero=None), _twin(tag="main_menu")])
        self.assertEqual(eff.acts(), [("key", "F1")])

    def test_idle_does_nothing(self) -> None:
        # cast-anytime: an in_game hero ALWAYS casts (no ready-gate), so "does
        # nothing" can't be tested with an in_game frame anymore. A non-in_game
        # tag yields `wait` -> the actor enacts nothing -> acts() stays empty.
        out, eff = _run([_twin(tag="main_menu"), _twin(tag="main_menu")])
        self.assertEqual(eff.acts(), [])
        self.assertTrue(out["ok"])

    def test_start_outside_in_game_is_clean_stop(self) -> None:
        out, eff = _run([_twin(tag="main_menu")])
        self.assertEqual(eff.acts(), [])
        self.assertTrue(out["ok"])
        self.assertIn("main_menu", out["reason"])

    def test_unknown_waits_then_stops(self) -> None:
        out, eff = _run([_twin(tag="unknown"), _twin(tag="unknown"), _twin(tag="main_menu")])
        self.assertEqual(eff.acts(), [])         # only settles, no device act
        self.assertTrue(out["ok"])

    def test_max_steps_caps_the_maintain_loop(self) -> None:
        # a twin that never leaves in_game + always ready -> casts every cycle until cap
        out, eff = _run([_twin(ready=True)], max_steps=3, settle=0.0)
        casts = [c for c in eff.acts() if c == ("click", STACK_ACTIVATE)]
        self.assertEqual(len(casts), 3)
        self.assertIn("ran 3 cycles", out["reason"])


if __name__ == "__main__":
    unittest.main()
