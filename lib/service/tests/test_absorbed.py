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
            nx, ny = heroes.card_cell(col, row)
            card.append({"col": col, "row": row, "nx": nx, "ny": ny,
                         "brightness": 50.0, "occupied": True, "ready": False,
                         "hotkey": None, "tooltip": None, "identity": None})
    sel: Selection = {"present": present, "is_hero": is_hero, "name": None,
                      "hp_frac": hp_frac, "mana_frac": mana_frac}
    mm: MinimapState | None = None
    return {"tag": tag, "selection": sel, "card": card, "lobby": None,
            "minimap": mm}


# The expected learn orders, folded from the old SKILLS dict into HEROES["skills"].
_KEY_HEROES: dict[str, list[str]] = {
    "clawed":   ["t", "e", "w", "q", "r"],
    "frog":     ["t", "e", "w", "q", "r"],
    "admiral":  ["t", "e", "r", "w", "q"],
    "thief":    ["r", "q", "e", "t", "w"],
    "lord":     ["t", "w", "r", "e", "q"],
    "assassin": ["t", "r", "e", "w", "q"],
}
# Heroes with NO skill order (key-less / strength) -> skill_order is None.
_NO_SKILLS = ("child", "muradin", "halahk")


class TestHeroModel(unittest.TestCase):
    """The unified HERO model: one record per hero (barracks + skills + optional cell)."""

    def test_every_hero_has_skills_and_valid_barracks_when_present(self) -> None:
        for hero, spec in heroes.HEROES.items():
            self.assertIn("skills", spec, f"{hero} has a skills field")
            if "barracks" in spec:
                self.assertIn(spec["barracks"], heroes.BARRACKS, f"{hero} barracks")

    def test_six_barracks_have_name_type_blind(self) -> None:
        # 6 barracks, 3-col x 2-row; each carries a HUD name, a verify type, a coord.
        self.assertEqual(len(heroes.BARRACKS), 6)
        for key, b in heroes.BARRACKS.items():
            self.assertIn("name", b, f"{key} name")
            self.assertIn(b["type"], ("strength", "agility", "intelligence"), f"{key} type")
            self.assertEqual(len(b["blind"]), 2, f"{key} blind coord")

    def test_unknown_barracks_heroes_omit_the_field(self) -> None:
        # thief/lord/assassin/child have UNKNOWN barracks -> the field is omitted.
        for hero in ("thief", "lord", "assassin", "child"):
            self.assertNotIn("barracks", heroes.HEROES[hero], f"{hero} barracks omitted")

    def test_skill_order_matches_table_for_key_heroes(self) -> None:
        for hero, order in _KEY_HEROES.items():
            self.assertEqual(heroes.skill_order(hero), order, f"{hero} skill order")

    def test_skill_order_none_for_keyless_heroes(self) -> None:
        # child (card-clicks) + the two strength heroes have no skill order.
        for hero in _NO_SKILLS:
            self.assertIsNone(heroes.skill_order(hero), f"{hero} skill_order should be None")

    def test_skill_order_unknown_hero_is_none(self) -> None:
        self.assertIsNone(heroes.skill_order("nope"))

    def test_has_pick_cell_only_for_measured_heroes(self) -> None:
        # measured cells: admiral + frog/clawed + muradin/halahk. thief/lord/
        # assassin/child have UNMEASURED cells.
        for hero in ("admiral", "frog", "clawed", "muradin", "halahk"):
            self.assertTrue(heroes.has_pick_cell(hero), f"{hero} should have a cell")
        for hero in ("thief", "lord", "assassin", "child"):
            self.assertFalse(heroes.has_pick_cell(hero), f"{hero} cell is unmeasured")

    def test_is_pick_ready_needs_barracks_and_cell(self) -> None:
        # admiral now resolves barracks + cell -> pick-ready. The 4 barracks-less
        # heroes are NOT pick-ready (no barracks, no cell).
        for hero in ("admiral", "frog", "clawed", "muradin", "halahk"):
            self.assertTrue(heroes.is_pick_ready(hero), f"{hero} should be pick-ready")
        for hero in ("thief", "lord", "assassin", "child"):
            self.assertFalse(heroes.is_pick_ready(hero), f"{hero} not pick-ready")


class TestUpskill(unittest.TestCase):
    def test_upskill_frog_key_sequence(self) -> None:
        planner, goal = flows.make_upskill("frog")
        assert isinstance(planner, ScriptPlanner)
        self.assertEqual(goal, "")
        keys = [s.force_key for s in planner.steps]
        # select (F1), open menu (o), the 5 skill keys in the hero's order, close.
        self.assertEqual(keys, ["F1", "o", "t", "e", "w", "q", "r", "Escape"])
        # the middle 5 == the learn order for frog (now in HEROES["skills"]).
        self.assertEqual(keys[2:7], heroes.skill_order("frog"))

    def test_upskill_every_key_hero_sequence_matches_data(self) -> None:
        # data-driven: a typo in ANY hero's skill order is caught here, not live.
        for hero, order in _KEY_HEROES.items():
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

    def test_upskill_keyless_hero_raises(self) -> None:
        # child (no keys) + the strength heroes have no skill order -> upskill refuses.
        for hero in _NO_SKILLS:
            with self.assertRaises(ValueError, msg=f"{hero} upskill should raise"):
                flows.make_upskill(hero)


class TestPickHeroCellGate(unittest.TestCase):
    def test_pick_hero_frog_builds(self) -> None:
        # frog has a measured cell -> still builds exactly as before.
        p, goal = flows.make_pick_hero("frog")
        self.assertEqual(goal, "")
        self.assertEqual(p.cell, heroes.card_cell(2, 2))
        self.assertEqual(p.barracks, heroes.BARRACKS["intelligence_bottom"]["blind"])
        self.assertEqual(p.verify, "barracks_intelligence")

    def test_pick_hero_admiral_now_pick_ready(self) -> None:
        # admiral is LIVE-given pick-ready: strength_bottom, col4row1.
        p, goal = flows.make_pick_hero("admiral")
        self.assertEqual(goal, "")
        self.assertEqual(p.barracks, heroes.BARRACKS["strength_bottom"]["blind"])
        self.assertEqual(p.cell, heroes.card_cell(4, 1))
        self.assertEqual(p.verify, "barracks_strength")

    def test_pick_hero_measured_heroes_build(self) -> None:
        for hero in ("admiral", "frog", "clawed", "muradin", "halahk"):
            p, goal = flows.make_pick_hero(hero)
            self.assertEqual(goal, "")
            b = heroes.barracks_of(hero)
            assert b is not None
            self.assertEqual(p.barracks, b["blind"])
            self.assertEqual(p.verify, f"barracks_{b['type']}")

    def test_pick_hero_unmeasured_heroes_raise_live_verify(self) -> None:
        # thief/lord/assassin/child have no barracks/cell -> pick_hero refuses,
        # naming the hero + that it must be measured live (no silent mis-click).
        for hero in ("thief", "lord", "assassin", "child"):
            with self.assertRaises(ValueError) as cm:
                flows.make_pick_hero(hero)
            msg = str(cm.exception)
            self.assertIn(hero, msg)
            self.assertIn("measured", msg.lower())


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
