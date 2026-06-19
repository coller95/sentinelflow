#!/usr/bin/env python3
"""Phase-D round-trip tests for the NORMALIZED contract: prove the single denorm
seam and that perception stays normalized end to end.

Three deviceless proofs:

  1. TestDenormSeam — _denorm / _job_click / _job_move (core.service) are THE
     single seam where normalized [0,1] becomes live-screen pixels. With a fake
     screen size and a fake control.click capturing the pixels it receives, a
     normalized click at (0.5, 0.5) lands at ~ (W/2, H/2); the corners map to the
     screen extremes. xinput (the metal) only ever sees pixels.

  2. TestPerceptionNormalized — read_situation on a LITERAL normalized Found
     yields affordances whose nx/ny ARE the anchor's stored normalized centre
     (no scaling, no screen divide above the metal).

  3. TestFakeEffectorNormalized — the test double records exactly the normalized
     coords the engine hands it (mirrors the service Effector, which is the only
     thing that denorms).

    .venv/bin/python -m unittest discover -s lib/service/tests
"""
from __future__ import annotations

import os
import sys
import unittest
from collections.abc import Callable

# package root = lib/service (so `core.*` / `apps.*` resolve).
_SVC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SVC not in sys.path:
    sys.path.insert(0, _SVC)

from core import service  # noqa: E402
from core.engine.affordance import Found, by_intent  # noqa: E402
from core.engine.detect import Anchor  # noqa: E402
from test_behaviour import FakeEffector, read_situation  # noqa: E402

SCREEN = (640, 480)

# The denorm seam is intentionally module-private in core.service (only the
# service Effector denorms); bind it through getattr so the tests can exercise
# the seam directly without tripping pyright's reportPrivateUsage.
job_click: Callable[[float, float], object] = getattr(service, "_job_click")  # noqa: B009
job_move: Callable[[float, float], object] = getattr(service, "_job_move")  # noqa: B009
denorm: Callable[[float, float], tuple[int, int]] = getattr(service, "_denorm")  # noqa: B009


def anchor(score: float, nx: float, ny: float) -> Anchor:
    """A literal NORMALIZED anchor (centre already in [0,1])."""
    return {"score": score, "nx": nx, "ny": ny, "nw": 0.06, "nh": 0.04}


# ---- 1. the single denorm seam (core.service) -------------------------------
class TestDenormSeam(unittest.TestCase):
    """_denorm / _job_click / _job_move convert normalized -> pixels exactly
    once, using control.screen() as (W,H). We fake the device: control.screen
    returns a known size and control.click/move capture the pixels they get."""

    def setUp(self) -> None:
        self._clicks: list[tuple[int, int]] = []
        self._moves: list[tuple[int, int]] = []
        self._orig_screen = service.control.screen
        self._orig_click = service.control.click
        self._orig_move = service.control.move
        service.control.screen = lambda: (800, 600)            # type: ignore[assignment]
        service.control.click = lambda x, y: self._clicks.append((x, y))  # type: ignore[assignment]
        service.control.move = lambda x, y: self._moves.append((x, y))    # type: ignore[assignment]

    def tearDown(self) -> None:
        service.control.screen = self._orig_screen            # type: ignore[assignment]
        service.control.click = self._orig_click              # type: ignore[assignment]
        service.control.move = self._orig_move                # type: ignore[assignment]

    def test_centre_denormalizes_to_screen_centre(self) -> None:
        job_click(0.5, 0.5)
        self.assertEqual(self._clicks, [(400, 300)])          # (800/2, 600/2)

    def test_corners_denormalize_to_extremes(self) -> None:
        job_click(0.0, 0.0)
        job_click(1.0, 1.0)
        self.assertEqual(self._clicks, [(0, 0), (800, 600)])

    def test_move_uses_the_same_seam(self) -> None:
        job_move(0.25, 0.5)
        self.assertEqual(self._moves, [(200, 300)])           # (800*.25, 600*.5)

    def test_denorm_returns_pixels(self) -> None:
        self.assertEqual(denorm(0.5, 0.5), (400, 300))
        self.assertEqual(denorm(1.0, 1.0), (800, 600))

    def test_roundtrip_pixel_to_norm_to_pixel(self) -> None:
        # a 640x480-authored target (320,240) -> normalize -> denorm on an 800x600
        # screen recovers the SAME fractional position (res-portable).
        nx, ny = 320 / 640, 240 / 480
        job_click(nx, ny)
        self.assertEqual(self._clicks, [(400, 300)])          # the centre, rescaled


# ---- 2. perception stays normalized above the metal -------------------------
class TestPerceptionNormalized(unittest.TestCase):
    def test_read_situation_yields_anchor_normalized_centre(self) -> None:
        # a literal normalized Found: btn_local_area_network centred at (0.5,0.5).
        found: Found = {
            "btn_single_player": anchor(0.97, 0.5, 0.4167),
            "btn_local_area_network": anchor(0.95, 0.5, 0.5),
        }
        s = read_situation(found, SCREEN, "main_menu")
        sp = by_intent(s, "single_player")
        assert sp is not None
        # the affordance carries the anchor's stored normalized centre VERBATIM —
        # no scaling, no screen-divide above the metal.
        self.assertEqual((sp["nx"], sp["ny"]), (0.5, 0.4167))
        lan = by_intent(s, "lan")
        assert lan is not None
        self.assertEqual((lan["nx"], lan["ny"]), (0.5, 0.5))


# ---- 3. the FakeEffector records exactly the normalized coords --------------
class TestFakeEffectorNormalized(unittest.TestCase):
    def test_fake_effector_records_normalized(self) -> None:
        import asyncio

        eff = FakeEffector()
        asyncio.new_event_loop().run_until_complete(eff.click(0.5, 0.5))
        self.assertEqual(eff.acts(), [("click", (0.5, 0.5))])


if __name__ == "__main__":
    unittest.main()
