#!/usr/bin/env python3
"""Lobby twin tests — the PHASE-AWARE read_state lobby branch.

Two layers, no live game:
  * the phase-aware SHAPE: with the lobby anchor present (tag==lobby), read_state
    returns an EMPTY card + all-empty selection (no in-game extraction) and a
    populated LobbyState (one slot per captured row) — never a garbage card.
  * the region-scoped SENSOR (detect.match_in_region): a template painted into one
    band scores high inside that band and ~0 in a different band, so the same small
    label in many lobby rows is disambiguated by WHERE it matches.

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

from apps.wc3.coupler import WC3Coupler  # noqa: E402
from apps.wc3.rules import LOBBY_ANCHOR  # noqa: E402
from core.engine import detect  # noqa: E402

W, H = 640, 480
SCREEN = (W, H)


class TestLobbyShape(unittest.TestCase):
    """tag==lobby -> empty card + empty selection + populated lobby (phase-aware)."""

    def setUp(self) -> None:
        self.cpl = WC3Coupler()
        self.cpl.load()
        self._orig = detect.find_anchors

        def _fake(frame: str, anchors: object, *, threshold: float = 0.0,
                  canon: tuple[int, int] = (0, 0)) -> dict[str, object]:
            # only the lobby anchor present -> derive_phase picks "lobby".
            return {LOBBY_ANCHOR: {"score": 1.0, "nx": 0.05, "ny": 0.06,
                                   "nw": 0.1, "nh": 0.02}}
        detect.find_anchors = _fake  # type: ignore[assignment]

    def tearDown(self) -> None:
        detect.find_anchors = self._orig

    def _blank(self) -> str:
        frame = np.zeros((H, W, 3), dtype=np.uint8)
        fd, path = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        cv2.imwrite(path, frame)
        self.addCleanup(os.remove, path)
        return path

    def test_lobby_tag_empty_card_and_selection(self) -> None:
        st = self.cpl.read_state(self._blank(), SCREEN)
        self.assertEqual(st["tag"], "lobby")
        self.assertEqual(st["card"], [])                 # no in-game extraction
        self.assertFalse(st["selection"]["present"])
        self.assertIsNone(st["selection"]["is_hero"])
        self.assertIsNone(st["selection"]["hp_frac"])

    def test_lobby_sub_model_populated(self) -> None:
        st = self.cpl.read_state(self._blank(), SCREEN)
        lobby = st["lobby"]
        self.assertIsNotNone(lobby)
        assert lobby is not None
        # the captured geometry has 9 Forces-of-Light rows + 1 visible Dark row.
        self.assertEqual(len(lobby["slots"]), 10)
        # rows are 1-based and each slot has the contract fields.
        for i, s in enumerate(lobby["slots"]):
            self.assertEqual(s["row"], i + 1)
            self.assertIn(s["kind"], {"open", "computer", "player", "empty"})
        # a blank (dark) frame matches no row label -> every row reads "empty".
        self.assertTrue(all(s["kind"] == "empty" for s in lobby["slots"]))


class TestMatchInRegion(unittest.TestCase):
    """detect.match_in_region: a template is found in its own band, not another."""

    def test_template_localised_to_its_band(self) -> None:
        frame = np.zeros((H, W, 3), dtype=np.uint8)
        # a distinctive 30x10 patch near the top-left name column.
        patch = np.zeros((10, 30, 3), dtype=np.uint8)
        patch[:, ::3] = (255, 255, 255)                  # vertical stripes
        frame[40:50, 10:40] = patch
        fd, path = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        cv2.imwrite(path, frame)
        self.addCleanup(os.remove, path)

        tmpl = cv2.cvtColor(patch, cv2.COLOR_BGR2BGRA)[:, :, :3]
        # band that contains the patch (y 40-50 -> ny ~0.083-0.104, x 10-40).
        here = detect.match_in_region(path, tmpl, (0.0, 0.07, 0.10, 0.12),
                                      canon=(W, H))
        # a different, empty band.
        elsewhere = detect.match_in_region(path, tmpl, (0.5, 0.5, 0.7, 0.6),
                                           canon=(W, H))
        self.assertGreater(here, 0.9)
        self.assertLess(elsewhere, here)


if __name__ == "__main__":
    unittest.main()
