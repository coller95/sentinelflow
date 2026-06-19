#!/usr/bin/env python3
"""GameState-twin tests: WC3Coupler.read_state reads the command-card cells off a
synthetic frame with cheap CV — a BRIGHT patch at a cell centre reads occupied +
ready, a dark cell reads empty, and selection.present tracks "any cell occupied".

Pure over synthetic frames built with numpy/cv2 (like test_perceive) — no device,
no live game. We paint bright squares at the normalized card-cell centres
(heroes.card_cell) so detect.region_mean over the coupler's cell boxes lights up.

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

from apps.wc3 import heroes  # noqa: E402
from apps.wc3.coupler import EMPTY_FLOOR, READY_FLOOR, WC3Coupler  # noqa: E402
from core.engine import detect  # noqa: E402

W, H = 640, 480
SCREEN = (W, H)


def _frame_with_bright_cells(cells: list[tuple[int, int]]) -> str:
    """A dark (below EMPTY_FLOOR) frame with a bright (above READY_FLOOR) square
    painted at each (col,row) command-card cell centre. Returns the temp PNG path."""
    frame = np.zeros((H, W, 3), dtype=np.uint8)        # all-dark background (mean 0)
    for col, row in cells:
        nx, ny = heroes.card_cell(col, row)
        cx, cy = round(nx * W), round(ny * H)
        # paint generously past the coupler's cell box (~+-16px x, +-17px y) so the
        # region mean is solidly above READY_FLOOR, not diluted by a small patch.
        frame[cy - 20:cy + 20, cx - 18:cx + 18] = (255, 255, 255)   # bright icon patch
    fd, path = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    cv2.imwrite(path, frame)
    return path


class TestReadState(unittest.TestCase):
    def setUp(self) -> None:
        self.cpl = WC3Coupler()
        self.cpl.load()                                # preload anchors (worker job)

    def test_floors_ordered(self) -> None:
        # the placeholder floors must be ordered for ready => occupied to hold.
        self.assertLess(EMPTY_FLOOR, READY_FLOOR)

    def test_bright_cells_occupied_and_ready(self) -> None:
        lit = [(1, 1), (2, 2), (4, 3)]
        path = _frame_with_bright_cells(lit)
        self.addCleanup(os.remove, path)
        st = self.cpl.read_state(path, SCREEN)
        self.assertEqual(len(st["card"]), 12)          # 3 rows x 4 cols
        by_cell = {(s["col"], s["row"]): s for s in st["card"]}
        for cell in lit:
            s = by_cell[cell]
            self.assertTrue(s["occupied"], cell)
            self.assertTrue(s["ready"], cell)
            self.assertGreater(s["brightness"], READY_FLOOR)
        # every other cell is dark -> empty.
        for cell, s in by_cell.items():
            if cell not in lit:
                self.assertFalse(s["occupied"], cell)
                self.assertFalse(s["ready"], cell)

    def test_selection_present_when_any_cell_lit(self) -> None:
        path = _frame_with_bright_cells([(3, 1)])
        self.addCleanup(os.remove, path)
        st = self.cpl.read_state(path, SCREEN)
        self.assertTrue(st["selection"]["present"])
        # no hero_selected anchor on a synthetic frame -> not a hero, and the
        # hero-gated HP/mana reads stay honestly UNKNOWN (None). name needs OCR.
        self.assertFalse(st["selection"]["is_hero"])
        self.assertIsNone(st["selection"]["name"])
        self.assertIsNone(st["selection"]["hp_frac"])
        self.assertIsNone(st["selection"]["mana_frac"])

    def test_all_dark_no_selection(self) -> None:
        path = _frame_with_bright_cells([])             # nothing painted
        self.addCleanup(os.remove, path)
        st = self.cpl.read_state(path, SCREEN)
        self.assertFalse(st["selection"]["present"])
        self.assertTrue(all(not s["occupied"] for s in st["card"]))


class TestColorRatio(unittest.TestCase):
    """detect.region_color_ratio: the bar/glyph-density reader. A region half-filled
    with the target colour reads ~0.5 of the full-fill baseline; off-colour reads 0."""

    def _frame(self, fill_fraction: float, color_bgr: tuple[int, int, int]) -> str:
        # A 100px-wide band; paint the left `fill_fraction` of columns the colour.
        frame = np.zeros((H, W, 3), dtype=np.uint8)
        x0, x1, y0, y1 = 100, 200, 100, 140
        cut = x0 + round((x1 - x0) * fill_fraction)
        frame[y0:y1, x0:cut] = color_bgr
        fd, path = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        cv2.imwrite(path, frame)
        return path

    def test_half_filled_reads_half(self) -> None:
        region = (100 / W, 100 / H, 200 / W, 140 / H)
        color = (0, 162, 0)
        # baseline 1.0: a fully-painted region reads 1.0; half-painted reads ~0.5.
        full = self._frame(1.0, color)
        self.addCleanup(os.remove, full)
        self.assertAlmostEqual(
            detect.region_color_ratio(full, region, color, full_baseline=1.0),
            1.0, places=2)
        half = self._frame(0.5, color)
        self.addCleanup(os.remove, half)
        self.assertAlmostEqual(
            detect.region_color_ratio(half, region, color, full_baseline=1.0),
            0.5, places=2)

    def test_baseline_rescales_to_one_at_full(self) -> None:
        # text-glyph case: full value only fills `baseline` density; passing that
        # baseline rescales the full reading back to ~1.0 (clamped).
        region = (100 / W, 100 / H, 200 / W, 140 / H)
        color = (0, 162, 0)
        f = self._frame(0.135, color)                   # 13.5% glyph density at full
        self.addCleanup(os.remove, f)
        self.assertAlmostEqual(
            detect.region_color_ratio(f, region, color, full_baseline=0.135),
            1.0, places=2)

    def test_off_colour_reads_zero(self) -> None:
        region = (100 / W, 100 / H, 200 / W, 140 / H)
        f = self._frame(1.0, (0, 0, 255))               # red fill
        self.addCleanup(os.remove, f)
        # looking for green within tol -> nothing matches.
        self.assertEqual(
            detect.region_color_ratio(f, region, (0, 162, 0), tol=40,
                                      full_baseline=1.0),
            0.0)


if __name__ == "__main__":
    unittest.main()
