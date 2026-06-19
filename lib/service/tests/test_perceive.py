#!/usr/bin/env python3
"""SEE-harness tests: core.perceive.TemplatePerceiver finds a known sprite anywhere
in a frame (camera-independent locate), reports NORMALIZED coords, honours `query`,
and degrades cleanly (no sprites -> [], a miss -> dropped below threshold).

Pure over synthetic frames built with numpy/cv2 — no device, no live game. The
sprite is a distinctive solid patch pasted onto a noise background at a known
location/scale; we assert the Observation centre lands on it.

    .venv/bin/python -m unittest discover -s lib/service/tests
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

import cv2
import numpy as np

# package root = lib/service (so `core.*` resolves).
_SVC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SVC not in sys.path:
    sys.path.insert(0, _SVC)

from core.engine.perceive import TemplatePerceiver  # noqa: E402
from cv2.typing import MatLike  # noqa: E402

SCREEN = (640, 480)


def _sprite(w: int, h: int) -> MatLike:
    """A distinctive, non-uniform sprite (a coloured patch with an inner block) so
    TM_CCOEFF_NORMED has structure to lock onto — a flat patch correlates badly."""
    img = np.zeros((h, w, 3), dtype=np.uint8)
    img[:, :] = (40, 80, 200)            # solid orange-ish
    img[h // 4:3 * h // 4, w // 4:3 * w // 4] = (220, 220, 40)  # inner cyan block
    return img


def _frame_with(sprite: MatLike, x: int, y: int,
                size: tuple[int, int] = SCREEN) -> str:
    """A noise frame (size = (W,H)) with `sprite` pasted at top-left (x,y). Returns
    the temp PNG path. Deterministic noise (seeded) so matching is stable."""
    w, h = size
    rng = np.random.default_rng(7)
    frame = rng.integers(0, 60, (h, w, 3), dtype=np.uint8)  # dim noise bg
    sh, sw = sprite.shape[0], sprite.shape[1]
    frame[y:y + sh, x:x + sw] = sprite
    fd, path = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    cv2.imwrite(path, frame)
    return path


class TestTemplatePerceiver(unittest.TestCase):
    def test_locates_sprite_centre_normalized(self) -> None:
        spr = _sprite(48, 32)
        path = _frame_with(spr, x=300, y=200)
        self.addCleanup(os.remove, path)
        p = TemplatePerceiver({"barracks": spr})
        obs = p.look(path, SCREEN, query="barracks")
        self.assertEqual(len(obs), 1)
        o = obs[0]
        self.assertEqual(o["label"], "barracks")
        self.assertEqual(o["source"], "template:barracks")
        self.assertGreater(o["score"], 0.95)
        # centre = (300 + 24, 200 + 16) = (324, 216), normalized by 640x480.
        self.assertAlmostEqual(o["nx"], 324 / 640, places=2)
        self.assertAlmostEqual(o["ny"], 216 / 480, places=2)

    def test_finds_scaled_sprite(self) -> None:
        # paste the sprite at 1.25x; multi-scale match must still find it.
        spr = _sprite(48, 32)
        big = cv2.resize(spr, (60, 40))
        path = _frame_with(big, x=100, y=100)
        self.addCleanup(os.remove, path)
        p = TemplatePerceiver({"barracks": spr})
        obs = p.look(path, SCREEN, query="barracks")
        self.assertEqual(len(obs), 1)
        o = obs[0]
        self.assertGreater(o["score"], 0.9)
        # centre of the 60x40 paste = (130, 120).
        self.assertAlmostEqual(o["nx"], 130 / 640, places=2)
        self.assertAlmostEqual(o["ny"], 120 / 480, places=2)
        # reported size reflects the matched (scaled) template, ~60x40.
        self.assertAlmostEqual(o["nw"], 60 / 640, places=1)

    def test_query_narrows_to_one_label(self) -> None:
        a = _sprite(40, 40)
        b = _sprite(30, 30)
        path = _frame_with(a, x=50, y=50)
        self.addCleanup(os.remove, path)
        p = TemplatePerceiver({"alpha": a, "beta": b})
        # query=alpha returns only alpha even though both are loaded.
        obs = p.look(path, SCREEN, query="alpha")
        self.assertEqual([o["label"] for o in obs], ["alpha"])

    def test_query_all_reports_every_sprite_found(self) -> None:
        a = _sprite(40, 40)
        path = _frame_with(a, x=200, y=150)
        self.addCleanup(os.remove, path)
        # 'beta' is a distinct structured sprite NOT present in the frame -> dropped;
        # 'alpha' found. (A high threshold ensures the absent sprite is not placed.)
        beta = np.zeros((36, 36, 3), dtype=np.uint8)
        beta[:, :] = (10, 200, 10)                 # green field
        beta[6:30, 6:18] = (200, 10, 200)          # off-centre magenta bar
        p = TemplatePerceiver({"alpha": a, "beta": beta}, threshold=0.9)
        labels = [o["label"] for o in p.look(path, SCREEN, query=None)]
        self.assertIn("alpha", labels)
        self.assertNotIn("beta", labels)

    def test_unknown_query_returns_empty(self) -> None:
        a = _sprite(40, 40)
        path = _frame_with(a, x=10, y=10)
        self.addCleanup(os.remove, path)
        p = TemplatePerceiver({"alpha": a})
        self.assertEqual(p.look(path, SCREEN, query="ghost"), [])

    def test_no_sprites_returns_empty(self) -> None:
        a = _sprite(40, 40)
        path = _frame_with(a, x=10, y=10)
        self.addCleanup(os.remove, path)
        self.assertEqual(TemplatePerceiver({}).look(path, SCREEN, query=None), [])

    def test_absent_sprite_below_threshold_dropped(self) -> None:
        # a frame that does NOT contain the sprite -> no false placement.
        spr = _sprite(48, 32)
        rng = np.random.default_rng(1)
        frame = rng.integers(0, 50, (480, 640, 3), dtype=np.uint8)
        fd, path = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        cv2.imwrite(path, frame)
        self.addCleanup(os.remove, path)
        p = TemplatePerceiver({"barracks": spr}, threshold=0.9)
        self.assertEqual(p.look(path, SCREEN, query="barracks"), [])


if __name__ == "__main__":
    unittest.main()
