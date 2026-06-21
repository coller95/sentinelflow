#!/usr/bin/env python3
"""Tests for the in-game ABILITY MODEL (discover -> record -> infer).

Three deviceless proofs (no live game, no service):

  1. TestRegionMean — the generic brightness state SENSOR (core.detect.region_mean):
     a synthetic image with a known-brightness sub-region returns that mean for the
     NORMALIZED region covering it.

  2. TestAbilityRegistry — the RECORDED model (apps.wc3.heroes): the known ability
     resolves (incl. via the frog alias) and an unknown one is None.

  3. TestCastDecision — the INFERENCE loop's decision, now a SERVER-SIDE behaviour
     (apps.wc3.flows.CastPlanner driven by core.behaviour.run_behaviour): with the
     cooldown brightness injected into Situation["state"], it CASTS (activate +
     target click) when the reading is above ready_threshold and WAITS (no cast)
     when below. Deviceless — the engine's FakeSensor/FakeEffector, no /brightness
     HTTP call (the policy moved off the client into the coupler).

    .venv/bin/python -m unittest discover -s lib/service/tests
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

import cv2
import numpy as np

# package root = lib/service (so `core.*` / `apps.*` resolve).
_SVC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SVC not in sys.path:
    sys.path.insert(0, _SVC)

from apps.wc3.heroes import (  # noqa: E402
    ability_activate,
    ability_cooldown_region,
    ability_ready_threshold,
    card_cell,
    find_ability,
)
from core.engine import detect  # noqa: E402


# ---- 1. the generic brightness sensor --------------------------------------
class TestRegionMean(unittest.TestCase):
    def test_known_subregion_mean(self) -> None:
        # 100x100 black frame; paint the bottom-right quarter to value 200.
        img = np.zeros((100, 100, 3), dtype=np.uint8)
        img[50:100, 50:100] = 200
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as fh:
            path = fh.name
        cv2.imwrite(path, img)
        try:
            # the bright quarter -> ~200; the dark quarter -> 0.
            self.assertAlmostEqual(detect.region_mean(path, (0.5, 0.5, 1.0, 1.0)), 200.0, places=1)
            self.assertAlmostEqual(detect.region_mean(path, (0.0, 0.0, 0.5, 0.5)), 0.0, places=1)
        finally:
            os.unlink(path)

    def test_bad_frame_raises(self) -> None:
        with self.assertRaises(SystemExit):
            detect.region_mean("/nonexistent/frame.png", (0.0, 0.0, 1.0, 1.0))


# ---- 2. the recorded ability registry --------------------------------------
class TestAbilityRegistry(unittest.TestCase):
    def test_known_ability_and_alias(self) -> None:
        spec = find_ability("clawed", "stack_buff")
        self.assertIsNotNone(spec)
        assert spec is not None
        # the ONLY positional datum is the card cell; everything else derives.
        self.assertEqual(spec["cell"], (2, 3))
        self.assertTrue(spec["targeted"])
        self.assertEqual(spec["target"], (0.284, 0.900))   # the hero PORTRAIT (camera-independent aim)
        # the frog alias resolves to the same spec.
        self.assertEqual(find_ability("frog", "stack_buff"), spec)

    def test_unknown_ability(self) -> None:
        self.assertIsNone(find_ability("clawed", "nope"))
        self.assertIsNone(find_ability("nobody", "stack_buff"))


# ---- 2b. the CELL-DERIVE helpers (no hand-measured activate/region/threshold) -
class TestAbilityDerive(unittest.TestCase):
    def test_activate_is_card_cell(self) -> None:
        spec = find_ability("clawed", "stack_buff")
        assert spec is not None
        self.assertEqual(ability_activate(spec), card_cell(*spec["cell"]))

    def test_activate_absolute_coord_regression(self) -> None:
        # ABSOLUTE literal (not derived from the helper) so a card-grid / cell change
        # is caught: stack_buff cell (2,3) -> (0.833,0.942), reproducing the old
        # hand-measured activate (0.833,0.948) within ~rounding.
        spec = find_ability("clawed", "stack_buff")
        assert spec is not None
        self.assertEqual(spec["cell"], (2, 3))
        self.assertEqual(ability_activate(spec), (0.833, 0.942))

    def test_cooldown_region_box_around_cell(self) -> None:
        spec = find_ability("clawed", "stack_buff")
        assert spec is not None
        cx, cy = card_cell(*spec["cell"])
        box = ability_cooldown_region(spec)
        # a normalized 4-tuple box centred on the cell (half-extent 0.025/0.035).
        self.assertEqual(len(box), 4)
        self.assertAlmostEqual(box[0], cx - 0.025)
        self.assertAlmostEqual(box[1], cy - 0.035)
        self.assertAlmostEqual(box[2], cx + 0.025)
        self.assertAlmostEqual(box[3], cy + 0.035)
        self.assertTrue(all(0.0 <= v <= 1.0 for v in box))

    def test_ready_threshold_is_float(self) -> None:
        thr = ability_ready_threshold()
        self.assertIsInstance(thr, float)
        self.assertGreater(thr, 0.0)


# ---- 3. the cast-when-ready DECISION (drive the server-side behaviour) ------
import asyncio  # noqa: E402
from collections.abc import Coroutine  # noqa: E402
from typing import Any  # noqa: E402

from apps.wc3 import flows  # noqa: E402
from apps.wc3.intents import WAIT_TAGS  # noqa: E402
from core.engine import behaviour  # noqa: E402
from core.engine.affordance import Found, Situation  # noqa: E402
from core.engine.behaviour import Outcome, planner_regions  # noqa: E402

_SCREEN = (640, 480)
_HUD: Found = {"hud_menubar": {"score": 0.98, "nx": 0.5, "ny": 0.95, "nw": 0.5, "nh": 0.04}}


class _CooldownSensor:
    """FakeSensor that feeds a scripted cooldown brightness into Situation["state"]
    each frame (holding the last reading once exhausted) — modelling the service
    sampling the planner's declared region. tag stays in_game so the in-game guard
    never intervenes; affordances are empty (the cast policy is blind-coord)."""

    def __init__(self, readings: list[float]) -> None:
        self._readings = readings
        self._i = 0
        self.reads = 0

    async def situation(self) -> Situation:
        self.reads += 1
        idx = min(self._i, len(self._readings) - 1)
        val = self._readings[idx]
        if self._i < len(self._readings) - 1:
            self._i += 1
        return {"tag": "in_game", "score": 1.0, "affordances": [],
                "raw": _HUD, "state": {"cooldown": val}}


class _Effector:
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

    def clicks(self) -> list[tuple[float, float]]:
        return [cast_xy for kind, cast_xy in self.calls
                if kind == "click" and isinstance(cast_xy, tuple)]

    def keys(self) -> list[object]:
        return [k for kind, k in self.calls if kind == "key"]


def _run(coro: Coroutine[Any, Any, Outcome]) -> Outcome:
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


class TestCastDecision(unittest.TestCase):
    """Drive the SERVER-SIDE CastPlanner through the engine with the cooldown
    brightness injected; assert it casts (activate + target click) when above
    ready_threshold and waits (no click) when below."""

    def _drive(self, readings: list[float], spec: str) -> _Effector:
        planner, _ = flows.make_cast(spec)
        # the planner declares the region the service would sample (proves the seam) —
        # now DERIVED from the ability's card cell (matches the twin's cell.ready box).
        ab = find_ability("frog", "stack_buff")
        assert ab is not None
        self.assertEqual(planner_regions(planner), {"cooldown": ability_cooldown_region(ab)})
        eff = _Effector()
        _run(behaviour.run_behaviour(
            _CooldownSensor(readings), eff, planner, goal="",
            guard_fn=flows.guard_in_game, wait_tags=WAIT_TAGS))
        return eff

    def test_casts_when_above_threshold(self) -> None:
        # READY (55 > 30): one cast == a chained activate click + target click.
        eff = self._drive([55.0], "frog stack_buff 1")
        clicks = eff.clicks()
        ab = find_ability("frog", "stack_buff")
        assert ab is not None
        # activate = the DERIVED card-cell coord, then the aim target.
        self.assertEqual(clicks, [ability_activate(ab), (0.284, 0.900)])
        # the hero was selected with F1 twice (select + camera-centre) before casting.
        self.assertEqual(eff.keys()[:2], ["F1", "F1"])

    def test_waits_when_below_threshold(self) -> None:
        # ON COOLDOWN (9 <= 30): never casts (no click); the engine's MAX_STEPS bounds it.
        eff = self._drive([9.0], "frog stack_buff 1")
        self.assertEqual(eff.clicks(), [])

    def test_unknown_ability_exits(self) -> None:
        with self.assertRaises(ValueError):
            flows.make_cast("frog nope")

    def test_make_cast_builds_from_cell_schema(self) -> None:
        # make_cast builds a CastPlanner purely from the CELL-derived fields.
        planner, _ = flows.make_cast("frog stack_buff 1")
        ab = find_ability("frog", "stack_buff")
        assert ab is not None
        self.assertEqual(planner.activate, ability_activate(ab))
        self.assertEqual(planner.cooldown_region, ability_cooldown_region(ab))
        self.assertEqual(planner.ready_threshold, ability_ready_threshold())
        self.assertEqual(planner.select_key, ab["select_key"])


if __name__ == "__main__":
    unittest.main()
