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
from collections.abc import Callable

import cv2
import numpy as np
from cv2.typing import MatLike

# package root = lib/service (so `core.*` / `apps.*` resolve).
_SVC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SVC not in sys.path:
    sys.path.insert(0, _SVC)

from apps.wc3 import coupler as wc3_coupler  # noqa: E402
from apps.wc3 import heroes  # noqa: E402
from apps.wc3 import rules as wc3_rules  # noqa: E402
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
        # read_state is now PHASE-AWARE: the in-game card extractor runs only when
        # tag == in_game. These synthetic frames carry no anchors -> tag would be
        # unknown -> empty card. Force in_game (hud_menubar present) so the
        # brightness reads run; the frame pixels still drive occupied/ready.
        self._orig_fa = detect.find_anchors

        def _fake(frame: str, anchors: object, *, threshold: float = 0.0,
                  canon: tuple[int, int] = (0, 0)) -> dict[str, object]:
            return {"hud_menubar": {"score": 0.99, "nx": 0.5, "ny": 0.5,
                                    "nw": 0.05, "nh": 0.05}}
        detect.find_anchors = _fake  # type: ignore[assignment]

    def tearDown(self) -> None:
        detect.find_anchors = self._orig_fa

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


class TestPhaseBranch(unittest.TestCase):
    """read_state is PHASE-AWARE: the in-game card/selection extractors run ONLY
    on an in_game frame; a lobby frame fills the lobby sub-model (card empty,
    selection all-empty); any other screen is all-empty. We patch find_anchors so
    the derived tag is controlled (derive_phase is pure over PHASE_RULES) — the
    frame's pixels then only matter for the in_game brightness reads."""

    def setUp(self) -> None:
        self.cpl = WC3Coupler()
        self.cpl.load()
        self._orig = detect.find_anchors

    def tearDown(self) -> None:
        detect.find_anchors = self._orig

    def _force_phase(self, found: dict[str, object]) -> None:
        def fake(frame: str, anchors: object, *, threshold: float = 0.0,
                 canon: tuple[int, int] = (0, 0)) -> dict[str, object]:
            return found
        detect.find_anchors = fake  # type: ignore[assignment]

    def _anchor(self) -> dict[str, float]:
        return {"score": 0.99, "nx": 0.5, "ny": 0.5, "nw": 0.05, "nh": 0.05}

    def test_in_game_fills_card_lobby_none(self) -> None:
        # hud_menubar present -> in_game; a lit cell makes the card non-empty.
        path = _frame_with_bright_cells([(1, 1)])
        self.addCleanup(os.remove, path)
        self._force_phase({"hud_menubar": self._anchor()})
        st = self.cpl.read_state(path, SCREEN)
        self.assertEqual(st["tag"], "in_game")
        self.assertEqual(len(st["card"]), 12)
        self.assertIsNone(st["lobby"])
        self.assertTrue(st["selection"]["present"])

    def test_lobby_fills_lobby_card_empty(self) -> None:
        # btn_start_game present -> lobby (host); card empty, selection all-empty.
        path = _frame_with_bright_cells([])
        self.addCleanup(os.remove, path)
        self._force_phase({"btn_start_game": self._anchor()})
        st = self.cpl.read_state(path, SCREEN)
        self.assertEqual(st["tag"], "lobby")
        self.assertEqual(st["card"], [])
        self.assertFalse(st["selection"]["present"])
        self.assertIsNone(st["selection"]["is_hero"])
        self.assertIsNotNone(st["lobby"])
        lob = st["lobby"]
        assert lob is not None
        self.assertTrue(len(lob["slots"]) >= 1)
        for sl in lob["slots"]:
            self.assertIn("row", sl)
            self.assertIn(sl["kind"], ("open", "computer", "player", "empty"))

    def test_menu_all_empty(self) -> None:
        path = _frame_with_bright_cells([(1, 1)])   # bright cells must be IGNORED
        self.addCleanup(os.remove, path)
        self._force_phase({"btn_single_player": self._anchor()})
        st = self.cpl.read_state(path, SCREEN)
        self.assertEqual(st["tag"], "main_menu")
        self.assertEqual(st["card"], [])
        self.assertIsNone(st["lobby"])
        self.assertFalse(st["selection"]["present"])


class TestPhaseRulesOrdering(unittest.TestCase):
    """derive_phase is pure over the ORDERED PHASE_RULES (apps/wc3/rules.py): the
    FIRST rule whose anchors are all present wins, so order encodes specificity.

    The Create-Game-Settings screen's "Forces of Light" header crop (LOBBY_ANCHOR)
    weak-matches above THRESHOLD (~0.75), but title_create_settings matches that
    screen strongly — so the map_select rule MUST be ordered before the loose
    lobby-header rule, or the settings screen false-reads as `lobby` (P5: host
    GoalPlanner thinks it reached the lobby and never clicks Create Game)."""

    def _found(self, *names: str) -> dict[str, object]:
        return {n: {"score": 0.99, "nx": 0.5, "ny": 0.5, "nw": 0.05, "nh": 0.05}
                for n in names}

    def test_create_settings_with_weak_lobby_header_is_map_select(self) -> None:
        # both anchors present on the Create-Game-Settings screen -> map_select wins.
        found = self._found("title_create_settings", wc3_rules.LOBBY_ANCHOR)
        phase, _ = detect.derive_phase(found, wc3_rules.PHASE_RULES)  # type: ignore[arg-type]
        self.assertEqual(phase, "map_select")

    def test_host_lobby_start_plus_header_still_lobby(self) -> None:
        # the real host lobby (Start button + header) is NOT regressed -> lobby.
        found = self._found("btn_start_game", wc3_rules.LOBBY_ANCHOR)
        phase, _ = detect.derive_phase(found, wc3_rules.PHASE_RULES)  # type: ignore[arg-type]
        self.assertEqual(phase, "lobby")

    def test_joiner_lobby_header_only_still_lobby(self) -> None:
        # the joiner lobby (header only, no Start, no settings title) -> lobby.
        found = self._found(wc3_rules.LOBBY_ANCHOR)
        phase, _ = detect.derive_phase(found, wc3_rules.PHASE_RULES)  # type: ignore[arg-type]
        self.assertEqual(phase, "lobby")

    def test_map_select_before_loose_lobby_in_order(self) -> None:
        # structural guard: map_select rule precedes the loose lobby-header rule.
        order = [phase for phase, _need in wc3_rules.PHASE_RULES]
        loose_lobby = next(i for i, (p, need) in enumerate(wc3_rules.PHASE_RULES)
                           if p == "lobby" and need == [wc3_rules.LOBBY_ANCHOR])
        map_sel = order.index("map_select")
        self.assertLess(map_sel, loose_lobby)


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


class TestMinimap(unittest.TestCase):
    """The minimap sub-model (_read_minimap, cheap CV): enemy-colour pixels in the
    minimap region -> enemy_strength>0; a white rectangle -> camera not None; an
    all-dark minimap -> ~0 strengths and camera None. Synthetic frames painted into
    the coupler's (placeholder) minimap region; force in_game so read_state fills
    minimap, and verify it is None off in_game (lobby / menu)."""

    def setUp(self) -> None:
        self.cpl = WC3Coupler()
        self.cpl.load()
        self._orig = detect.find_anchors

    def tearDown(self) -> None:
        detect.find_anchors = self._orig

    def _force_phase(self, found: dict[str, object]) -> None:
        def fake(frame: str, anchors: object, *, threshold: float = 0.0,
                 canon: tuple[int, int] = (0, 0)) -> dict[str, object]:
            return found
        detect.find_anchors = fake  # type: ignore[assignment]

    def _region_px(self) -> tuple[int, int, int, int]:
        nx0, ny0, nx1, ny1 = wc3_coupler._MINIMAP_REGION  # type: ignore[attr-defined]
        return (round(nx0 * W), round(ny0 * H), round(nx1 * W), round(ny1 * H))

    def _frame(self, paint: Callable[[MatLike], None] | None = None) -> str:
        frame = np.zeros((H, W, 3), dtype=np.uint8)
        if paint is not None:
            paint(frame)
        fd, path = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        cv2.imwrite(path, frame)
        self.addCleanup(os.remove, path)
        return path

    def test_enemy_pixels_give_strength(self) -> None:
        x0, y0, _x1, _y1 = self._region_px()
        color = wc3_coupler._ENEMY_COLOR_BGR  # type: ignore[attr-defined]

        def paint(f: MatLike) -> None:
            f[y0 + 5:y0 + 25, x0 + 5:x0 + 25] = color
        path = self._frame(paint)
        self._force_phase({"hud_menubar": {"score": 0.99}})
        st = self.cpl.read_state(path, SCREEN)
        mm = st["minimap"]
        assert mm is not None
        self.assertGreater(mm["enemy_strength"], 0.0)

    def test_white_box_gives_camera(self) -> None:
        x0, y0, _x1, _y1 = self._region_px()

        def paint(f: MatLike) -> None:
            f[y0 + 10:y0 + 30, x0 + 10:x0 + 30] = (255, 255, 255)
        path = self._frame(paint)
        self._force_phase({"hud_menubar": {"score": 0.99}})
        st = self.cpl.read_state(path, SCREEN)
        mm = st["minimap"]
        assert mm is not None
        self.assertIsNotNone(mm["camera"])
        cam = mm["camera"]
        assert cam is not None
        self.assertTrue(0.0 <= cam[0] <= 1.0 and 0.0 <= cam[1] <= 1.0)

    def test_all_dark_zero_and_no_camera(self) -> None:
        path = self._frame()                                 # all-black
        self._force_phase({"hud_menubar": {"score": 0.99}})
        st = self.cpl.read_state(path, SCREEN)
        mm = st["minimap"]
        assert mm is not None
        self.assertEqual(mm["enemy_strength"], 0.0)
        self.assertEqual(mm["own_strength"], 0.0)
        self.assertIsNone(mm["camera"])
        self.assertIsNone(mm["enemy_near_base"])

    def test_minimap_only_in_game(self) -> None:
        path = self._frame()
        # lobby -> minimap None
        self._force_phase({"btn_start_game": {"score": 0.99, "nx": 0.5, "ny": 0.5,
                                              "nw": 0.05, "nh": 0.05}})
        self.assertIsNone(self.cpl.read_state(path, SCREEN)["minimap"])
        # menu -> minimap None
        self._force_phase({"btn_single_player": {"score": 0.99, "nx": 0.5, "ny": 0.5,
                                                 "nw": 0.05, "nh": 0.05}})
        self.assertIsNone(self.cpl.read_state(path, SCREEN)["minimap"])
        # in_game -> minimap present
        self._force_phase({"hud_menubar": {"score": 0.99}})
        self.assertIsNotNone(self.cpl.read_state(path, SCREEN)["minimap"])


if __name__ == "__main__":
    unittest.main()
