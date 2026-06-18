#!/usr/bin/env python3
"""Tests for the in-game ABILITY MODEL (discover -> record -> infer).

Three deviceless proofs (no live game, no service):

  1. TestRegionMean — the generic brightness state SENSOR (core.detect.region_mean):
     a synthetic image with a known-brightness sub-region returns that mean for the
     NORMALIZED region covering it.

  2. TestAbilityRegistry — the RECORDED model (apps.wc3.heroes): the known ability
     resolves (incl. via the frog alias) and an unknown one is None.

  3. TestCastDecision — the INFERENCE loop's decision: with brightness injected, it
     CASTS when the reading is above ready_threshold and WAITS (no cast) when below.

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

from apps.wc3.heroes import find_ability  # noqa: E402
from core import detect  # noqa: E402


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
        self.assertEqual(spec["activate"], (0.833, 0.948))
        self.assertEqual(spec["ready_threshold"], 30.0)
        # the frog alias resolves to the same spec.
        self.assertEqual(find_ability("frog", "stack_buff"), spec)

    def test_unknown_ability(self) -> None:
        self.assertIsNone(find_ability("clawed", "nope"))
        self.assertIsNone(find_ability("nobody", "stack_buff"))


# ---- 3. the cast-when-ready DECISION (drive the real loop) -----------------
from typing import Any  # noqa: E402

from core import sfctl  # noqa: E402


class _StubService:
    """Inject a fake brightness reader + capture posts, so the real cmd_cast loop
    runs deviceless. Each /brightness GET pops the next reading from a script;
    once exhausted it returns the last (so a cap-bound loop terminates)."""

    def __init__(self, readings: list[float]) -> None:
        self._readings = readings
        self.posts: list[tuple[str, dict[str, Any]]] = []

    def get_json(self, path: str, timeout: float = 90) -> dict[str, Any]:
        assert path.startswith("/brightness")
        val = self._readings.pop(0) if len(self._readings) > 1 else self._readings[0]
        return {"mean": val}

    def post(self, path: str, body: dict[str, Any], timeout: float = 90) -> dict[str, Any]:
        self.posts.append((path, body))
        return {}


class TestCastDecision(unittest.TestCase):
    """Inject a fake brightness reader into the real cmd_cast loop and assert it
    casts (click activate + target) when the reading is above ready_threshold,
    and waits (no click) when below."""

    def _run(self, stub: _StubService, args: list[str]) -> None:
        orig = (sfctl.get_json, sfctl.post, sfctl.time.sleep)
        sfctl.get_json = stub.get_json          # type: ignore[assignment]
        sfctl.post = stub.post                  # type: ignore[assignment]
        sfctl.time.sleep = lambda _s: None      # type: ignore[assignment]
        try:
            sfctl.cmd_cast(args)
        finally:
            sfctl.get_json, sfctl.post, sfctl.time.sleep = orig  # type: ignore[assignment]

    def _clicks(self, stub: _StubService) -> list[tuple[str, dict[str, Any]]]:
        return [p for p in stub.posts if p[0] == "/click"]

    def test_casts_when_above_threshold(self) -> None:
        # READY (55 > 30): one cast == activate click + target click.
        stub = _StubService([55.0])
        self._run(stub, ["frog", "stack_buff", "1"])
        clicks = self._clicks(stub)
        self.assertEqual(len(clicks), 2)
        self.assertEqual(clicks[0][1], {"nx": 0.833, "ny": 0.948})   # activate
        self.assertEqual(clicks[1][1], {"nx": 0.5, "ny": 0.45})      # target
        # the hero was selected (F1) before the loop.
        self.assertTrue(all(p[0] == "/key" for p in stub.posts[:2]))

    def test_waits_when_below_threshold(self) -> None:
        # ON COOLDOWN (9 <= 30): never casts; the poll cap bounds the loop.
        stub = _StubService([9.0])
        self._run(stub, ["frog", "stack_buff", "1"])
        self.assertEqual(self._clicks(stub), [])

    def test_unknown_ability_exits(self) -> None:
        with self.assertRaises(SystemExit):
            self._run(_StubService([55.0]), ["frog", "nope"])


if __name__ == "__main__":
    unittest.main()
