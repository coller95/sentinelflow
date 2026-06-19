#!/usr/bin/env python3
"""Unit tests for PickHeroPlanner's two-stage verify (apps/wc3/flows.py).

Pure planner logic, no device: we hand next()/on_acted synthetic Situations and
assert the step sequence + the failure modes:
  - PRE-click: the barracks_<type> name absent -> RAISE (wrong barracks).
  - POST-click: the hero spawn anchor absent -> RETRY the cell click up to
    max_retries, then RAISE; present -> done. This is the gap that cascaded in the
    live autopilot test (pick reported ok though no hero spawned).

    .venv/bin/python -m unittest discover -s lib/service/tests
"""
from __future__ import annotations

import os
import sys
import unittest

_SVC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SVC not in sys.path:
    sys.path.insert(0, _SVC)

from apps.wc3 import flows, heroes  # noqa: E402
from apps.wc3.flows import BASE_RESET, PickHeroPlanner  # noqa: E402
from core.engine.affordance import Affordance, Situation  # noqa: E402
from core.engine.behaviour import Step  # noqa: E402
from core.engine.detect import Anchor  # noqa: E402


def _aff(intent: str) -> Affordance:
    return {"intent": intent, "kind": "anchor", "nx": 0.7, "ny": 0.35,
            "key": None, "score": 0.99, "source": f"anchor:{intent}"}


def _sit(*, barracks: str | None = None, spawn: str | None = None) -> Situation:
    """A Situation with the barracks-verify affordance present (if `barracks`) and
    the spawn anchor in raw (if `spawn`)."""
    affs: list[Affordance] = [_aff(barracks)] if barracks else []
    raw: dict[str, Anchor] = {}
    if spawn:
        raw[spawn] = {"score": 0.99, "nx": 0.5, "ny": 0.55, "nw": 0.1, "nh": 0.03}
    return {"tag": "in_game", "score": 0.99, "affordances": affs,
            "raw": raw, "state": {}}


def _planner() -> PickHeroPlanner:
    return PickHeroPlanner((0.7, 0.35), (0.833, 0.865), "barracks_intelligence",
                           spawn="hero_clawed", max_retries=2)


def _step(p: PickHeroPlanner, s: Situation) -> Step:
    """next() asserted non-None (for chaining into on_acted)."""
    step = p.next(s)
    assert step is not None
    return step


def _act(p: PickHeroPlanner, s: Situation) -> None:
    p.on_acted(_step(p, s))


class PickHeroVerifyTest(unittest.TestCase):
    def test_happy_path_select_verify_click_then_done(self) -> None:
        p = _planner()
        s = _sit(barracks="barracks_intelligence")
        # 1. select the barracks (blind).
        step = p.next(s)
        assert step is not None
        self.assertEqual(step.intent, "select_barracks")
        p.on_acted(step)
        # 2. barracks verified present -> click the cell.
        step = p.next(s)
        assert step is not None
        self.assertEqual(step.intent, "pick_hero")
        self.assertEqual(step.blind, (0.833, 0.865))
        p.on_acted(step)
        # 3. spawn anchor now present -> done.
        self.assertIsNone(p.next(_sit(barracks="barracks_intelligence", spawn="hero_clawed")))

    def test_wrong_barracks_raises_preclick(self) -> None:
        p = _planner()
        s_no_barracks = _sit()                  # the barracks name not detected
        step = p.next(s_no_barracks)
        assert step is not None and step.intent == "select_barracks"
        p.on_acted(step)
        with self.assertRaises(RuntimeError):
            p.next(s_no_barracks)

    def _cycle(self, p: PickHeroPlanner, s: Situation) -> None:
        """One select_barracks -> pick cell cycle (asserting the two intents)."""
        sel = _step(p, s)
        self.assertEqual(sel.intent, "select_barracks")
        p.on_acted(sel)
        pick = _step(p, s)
        self.assertEqual(pick.intent, "pick_hero")
        p.on_acted(pick)

    def test_missed_click_retries_then_raises(self) -> None:
        p = _planner()
        s_ok = _sit(barracks="barracks_intelligence")          # spawn absent
        self._cycle(p, s_ok)                    # initial select+click (missed)
        # each retry RE-SELECTS then re-clicks; after max_retries, RAISE.
        self._cycle(p, s_ok)                    # retry 1
        self._cycle(p, s_ok)                    # retry 2
        with self.assertRaises(RuntimeError):
            p.next(s_ok)                        # retries exhausted -> raise

    def test_retry_then_spawn_succeeds(self) -> None:
        p = _planner()
        s_miss = _sit(barracks="barracks_intelligence")
        self._cycle(p, s_miss)                  # initial cycle (missed)
        self._cycle(p, s_miss)                  # retry cycle (re-select + click)
        # now the spawn took -> done (no raise).
        self.assertIsNone(p.next(_sit(barracks="barracks_intelligence", spawn="hero_clawed")))

    def test_no_spawn_anchor_skips_postverify(self) -> None:
        # spawn="" -> old behaviour: click once, done, no post-verify/retry.
        p = PickHeroPlanner((0.7, 0.35), (0.833, 0.865), "barracks_intelligence", spawn="")
        s = _sit(barracks="barracks_intelligence")
        _act(p, s)                   # select
        _act(p, s)                   # click
        self.assertIsNone(p.next(s))            # done even with no spawn anchor


class PickHeroResetTest(unittest.TestCase):
    """The camera reset step: a reset coord => move_minimap FIRST, then the normal
    select/pick; no reset coord => straight to select (raw-spec path)."""

    def test_reset_step_leads_then_select_then_pick(self) -> None:
        p = PickHeroPlanner((0.7, 0.35), (0.833, 0.865), "barracks_intelligence",
                            spawn="hero_clawed", reset=BASE_RESET)
        s = _sit(barracks="barracks_intelligence")
        # step 0: reset the camera via the base minimap point.
        step = p.next(s)
        assert step is not None
        self.assertEqual(step.intent, "move_minimap")
        self.assertEqual(step.blind, BASE_RESET)
        p.on_acted(step)
        # step 1: select the barracks.
        step = p.next(s)
        assert step is not None
        self.assertEqual(step.intent, "select_barracks")
        p.on_acted(step)
        # step 2: pick the cell.
        step = p.next(s)
        assert step is not None
        self.assertEqual(step.intent, "pick_hero")
        p.on_acted(step)
        # spawn present -> done.
        self.assertIsNone(p.next(_sit(barracks="barracks_intelligence", spawn="hero_clawed")))

    def test_no_reset_starts_at_select(self) -> None:
        p = PickHeroPlanner((0.7, 0.35), (0.833, 0.865), "barracks_intelligence")
        step = p.next(_sit(barracks="barracks_intelligence"))
        assert step is not None
        self.assertEqual(step.intent, "select_barracks")

    def test_retry_path_does_not_re_reset(self) -> None:
        p = PickHeroPlanner((0.7, 0.35), (0.833, 0.865), "barracks_intelligence",
                            spawn="hero_clawed", reset=BASE_RESET, max_retries=2)
        s = _sit(barracks="barracks_intelligence")          # spawn absent -> miss
        # reset, then select, then pick (the missed cell click).
        for expect in ("move_minimap", "select_barracks", "pick_hero"):
            step = p.next(s)
            assert step is not None
            self.assertEqual(step.intent, expect)
            p.on_acted(step)
        # verify failed (no spawn) -> retry RE-SELECTS, does NOT re-reset.
        step = p.next(s)
        assert step is not None
        self.assertEqual(step.intent, "select_barracks")

    def test_registry_pick_resets_raw_does_not(self) -> None:
        # registry pick -> move_minimap(BASE_RESET) step 0, then select_barracks,
        # then pick_hero.
        p, _ = flows.make_pick_hero("admiral")
        s = _sit(barracks="barracks_strength")
        step = p.next(s)
        assert step is not None
        self.assertEqual(step.intent, "move_minimap")
        self.assertEqual(step.blind, flows.BASE_RESET)
        p.on_acted(step)
        step = p.next(s)
        assert step is not None
        self.assertEqual(step.intent, "select_barracks")
        self.assertEqual(step.blind, heroes.BARRACKS["strength_bottom"]["blind"])
        p.on_acted(step)
        step = p.next(s)
        assert step is not None
        self.assertEqual(step.intent, "pick_hero")
        self.assertEqual(step.blind, heroes.card_cell(4, 1))
        # raw spec -> NO reset: starts at select_barracks.
        praw, _ = flows.make_pick_hero("0.7 0.35 2 2")
        step = praw.next(_sit())
        assert step is not None
        self.assertEqual(step.intent, "select_barracks")
        self.assertEqual(step.blind, (0.7, 0.35))


if __name__ == "__main__":
    unittest.main()
