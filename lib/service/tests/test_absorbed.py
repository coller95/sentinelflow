#!/usr/bin/env python3
"""Tests for the ABSORBED sibling-bot game data re-expressed in OUR arch:
upskill key-sequences (flows.make_upskill), lane-push (flows.make_go_lane), and
the low-mana alert (policy.decide). All DEVICELESS — the planners are inspected
by their Steps directly (no FakeEffector needed for the key/blind assertions),
make_planner routing is checked structurally, and policy.decide is driven on
synthetic GameStates (mirrors test_policy.py's _state helper).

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

from apps.wc3 import flows, heroes, policy  # noqa: E402
from core.engine.behaviour import ScriptPlanner  # noqa: E402
from core.engine.model import GameState, MinimapState, Selection, Slot  # noqa: E402


def _state(tag: str = "in_game", *, present: bool = True,
           is_hero: bool | None = True, hp_frac: float | None = 1.0,
           mana_frac: float | None = 1.0) -> GameState:
    """A synthetic GameState twin (mirrors test_policy.py's helper) — every card
    cell occupied-but-not-ready, selection fields overridable. Adds a `mana_frac`
    kwarg (default 1.0) so the low-mana path can be exercised honestly (None =
    unknown, which must NOT alert)."""
    card: list[Slot] = []
    for col in range(1, 5):
        for row in range(1, 4):
            card.append({"col": col, "row": row, "brightness": 50.0,
                         "occupied": True, "ready": False})
    sel: Selection = {"present": present, "is_hero": is_hero, "name": None,
                      "hp_frac": hp_frac, "mana_frac": mana_frac}
    mm: MinimapState | None = None
    return {"tag": tag, "selection": sel, "card": card, "lobby": None,
            "minimap": mm}


class TestUpskill(unittest.TestCase):
    def test_upskill_frog_key_sequence(self) -> None:
        planner, goal = flows.make_upskill("frog")
        assert isinstance(planner, ScriptPlanner)
        self.assertEqual(goal, "")
        keys = [s.force_key for s in planner.steps]
        # select (F1), open menu (o), the 5 skill keys in heroes.SKILLS order, close.
        self.assertEqual(keys, ["F1", "o", "t", "e", "w", "q", "r", "Escape"])
        # the middle 5 == the absorbed learn order for frog.
        self.assertEqual(keys[2:7], heroes.SKILLS["frog"])

    def test_upskill_every_hero_sequence_matches_data(self) -> None:
        # data-driven: a typo in ANY hero's SKILLS entry is caught here, not live.
        for hero, order in heroes.SKILLS.items():
            planner, _ = flows.make_upskill(hero)
            assert isinstance(planner, ScriptPlanner)
            keys = [s.force_key for s in planner.steps]
            self.assertEqual(keys, ["F1", heroes.OPEN_SKILLS_KEY, *order, "Escape"],
                             f"upskill sequence wrong for {hero}")

    def test_upskill_frog_aliases_clawed(self) -> None:
        self.assertEqual(heroes.skill_order("frog"), heroes.skill_order("clawed"))

    def test_upskill_unknown_hero_raises(self) -> None:
        with self.assertRaises(ValueError):
            flows.make_upskill("nope")


class TestGoLane(unittest.TestCase):
    def test_go_lane_2_steps(self) -> None:
        planner, goal = flows.make_go_lane("2")
        assert isinstance(planner, ScriptPlanner)
        self.assertEqual(goal, "")
        steps = planner.steps
        self.assertEqual(len(steps), 5)
        # 1) blind move to lane-2 minimap point.
        self.assertEqual(steps[0].blind, heroes.LANE_MINIMAP[2])
        # 2) attack-move key.
        self.assertEqual(steps[1].force_key, heroes.ATTACK_MOVE_KEY)
        # 3) blind click the shared lane target.
        self.assertEqual(steps[2].blind, heroes.LANE_TARGET)
        # 4,5) recenter on the hero (F1 F1).
        self.assertEqual(steps[3].force_key, "F1")
        self.assertEqual(steps[4].force_key, "F1")

    def test_every_lane_uses_its_minimap_point(self) -> None:
        # data-driven over all 4 lanes: a wrong LANE_MINIMAP coord is caught here.
        for n, coord in heroes.LANE_MINIMAP.items():
            planner, _ = flows.make_go_lane(str(n))
            assert isinstance(planner, ScriptPlanner)
            self.assertEqual(planner.steps[0].blind, coord, f"lane {n} minimap point")
            self.assertEqual(planner.steps[2].blind, heroes.LANE_TARGET)

    def test_go_lane_out_of_range_raises(self) -> None:
        with self.assertRaises(ValueError):
            flows.make_go_lane("9")


class TestMakePlanner(unittest.TestCase):
    def test_upskill_routes_to_upskill_planner(self) -> None:
        p, _goal, guard = flows.make_planner("upskill", "frog")
        assert isinstance(p, ScriptPlanner)
        self.assertIs(guard, flows.guard_in_game)
        self.assertEqual([s.force_key for s in p.steps],
                         ["F1", "o", "t", "e", "w", "q", "r", "Escape"])

    def test_go_lane_and_lane_route_to_go_lane_planner(self) -> None:
        for name in ("go_lane", "lane"):
            p, _goal, guard = flows.make_planner(name, "2")
            assert isinstance(p, ScriptPlanner)
            self.assertIs(guard, flows.guard_in_game)
            self.assertEqual(p.steps[0].blind, heroes.LANE_MINIMAP[2])

    def test_unknown_behaviour_raises(self) -> None:
        with self.assertRaises(ValueError):
            flows.make_planner("upskill2", "frog")


class TestLowManaAlert(unittest.TestCase):
    def test_low_mana_surfaces_alert(self) -> None:
        out = policy.decide(_state(mana_frac=0.1))
        alerts = [d for d in out if d["action"] == "alert"]
        self.assertTrue(any("mana low" in d["reason"] for d in alerts))

    def test_mana_at_threshold_no_alert(self) -> None:
        # LOW_MANA is a strict <; exactly at the threshold does NOT alert.
        out = policy.decide(_state(mana_frac=policy.LOW_MANA))
        self.assertFalse(any("mana low" in d["reason"] for d in out))

    def test_mana_unknown_no_alert(self) -> None:
        # mana_frac None (honest unknown) -> never guess a low-mana alert.
        out = policy.decide(_state(mana_frac=None))
        self.assertFalse(any("mana low" in d["reason"] for d in out))


if __name__ == "__main__":
    unittest.main()
