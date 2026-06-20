#!/usr/bin/env python3
"""12-cell command-card model tests — the card is the PRIMARY in-game control
surface (a FIXED HUD position). Covers the two-tier Slot schema, that read_state
fills the cheap coords+status per frame (rich fields None), and the PURE
act-on-cell resolution (resolve_cell: click-vs-key).

All DEVICELESS: the Slot/resolve_cell tests are pure types/logic; read_state runs
over a synthetic frame (reusing test_state's bright-cell harness style) with
find_anchors patched to force in_game.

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
from apps.wc3.coupler import WC3Coupler  # noqa: E402
from apps.wc3.heroes import card_cell  # noqa: E402
from core.engine import detect  # noqa: E402
from core.engine.model import GameState, Selection, Slot, resolve_cell  # noqa: E402

W, H = 640, 480
SCREEN = (W, H)


def _slot(col: int, row: int, *, hotkey: str | None = None) -> Slot:
    """One full-schema Slot literal carrying the fixed HUD coord + rich fields."""
    nx, ny = card_cell(col, row)
    return {"col": col, "row": row, "nx": nx, "ny": ny, "brightness": 50.0,
            "occupied": True, "ready": True, "hotkey": hotkey,
            "tooltip": None, "identity": None}


class TestSlotSchema(unittest.TestCase):
    """(a) the full Slot schema: nx,ny filled + hotkey/tooltip/identity present
    (None by default), and a GameState.card of 12 such cells."""

    def test_slot_has_coord_and_rich_none(self) -> None:
        s = _slot(2, 3)
        self.assertEqual((s["nx"], s["ny"]), card_cell(2, 3))
        self.assertIsNone(s["hotkey"])
        self.assertIsNone(s["tooltip"])
        self.assertIsNone(s["identity"])

    def test_gamestate_card_holds_12(self) -> None:
        card: list[Slot] = [_slot(c, r) for c in range(1, 5) for r in range(1, 4)]
        sel: Selection = {"present": True, "is_hero": None, "name": None,
                          "hp_frac": None, "mana_frac": None}
        st: GameState = {"tag": "in_game", "selection": sel, "card": card,
                         "lobby": None, "minimap": None,
                         "gold": None, "stop_idle": None, "skill_point": None,
                         "hero_present": None}
        self.assertEqual(len(st["card"]), 12)


class TestReadStateFillsCoords(unittest.TestCase):
    """(b) coupler.read_state fills each of the 12 Slots' nx,ny == card_cell(col,row)
    and leaves the rich fields None (the cheap per-frame pass)."""

    def setUp(self) -> None:
        self.cpl = WC3Coupler()
        self.cpl.load()
        self._orig = detect.find_anchors

        def _fake(frame: str, anchors: object, *, threshold: float = 0.0,
                  canon: tuple[int, int] = (0, 0)) -> dict[str, object]:
            return {"hud_menubar": {"score": 0.99, "nx": 0.5, "ny": 0.5,
                                    "nw": 0.05, "nh": 0.05}}
        detect.find_anchors = _fake  # type: ignore[assignment]

    def tearDown(self) -> None:
        detect.find_anchors = self._orig

    def _dark_frame(self) -> str:
        frame = np.zeros((H, W, 3), dtype=np.uint8)
        fd, path = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        cv2.imwrite(path, frame)
        self.addCleanup(os.remove, path)
        return path

    def _bright_frame(self) -> str:
        frame = np.full((H, W, 3), 255, dtype=np.uint8)
        fd, path = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        cv2.imwrite(path, frame)
        self.addCleanup(os.remove, path)
        return path

    def test_each_cell_coord_and_rich_none(self) -> None:
        st = self.cpl.read_state(self._dark_frame(), SCREEN)
        self.assertEqual(len(st["card"]), 12)
        for s in st["card"]:
            self.assertEqual((s["nx"], s["ny"]),
                             card_cell(s["col"], s["row"]),
                             (s["col"], s["row"]))
            self.assertIsNone(s["hotkey"])
            self.assertIsNone(s["tooltip"])
            self.assertIsNone(s["identity"])

    def test_dark_cells_not_occupied(self) -> None:
        st = self.cpl.read_state(self._dark_frame(), SCREEN)
        self.assertTrue(all(not s["occupied"] for s in st["card"]))

    def test_bright_cells_occupied_and_ready(self) -> None:
        # a fully-bright card region reads occupied AND ready (the occupied path);
        # coords still land on card_cell.
        st = self.cpl.read_state(self._bright_frame(), SCREEN)
        self.assertTrue(all(s["occupied"] and s["ready"] for s in st["card"]))


class TestResolveCell(unittest.TestCase):
    """(c) the PURE /cell selection logic (resolve_cell): click uses the slot's
    nx,ny; via=key uses the hotkey when present, else falls back to click; a
    missing cell -> None (the service turns that into a 400)."""

    def _card(self) -> list[Slot]:
        # cell (2,3) has a known hotkey; the rest have None (undiscovered).
        out: list[Slot] = []
        for c in range(1, 5):
            for r in range(1, 4):
                hk = "q" if (c, r) == (2, 3) else None
                out.append(_slot(c, r, hotkey=hk))
        return out

    def test_click_uses_slot_coord(self) -> None:
        act = resolve_cell(self._card(), 1, 1, "click")
        assert act is not None
        self.assertEqual(act["kind"], "click")
        self.assertEqual((act["nx"], act["ny"]), card_cell(1, 1))
        self.assertIsNone(act["key"])

    def test_key_uses_hotkey_when_present(self) -> None:
        act = resolve_cell(self._card(), 2, 3, "key")
        assert act is not None
        self.assertEqual(act["kind"], "key")
        self.assertEqual(act["key"], "q")

    def test_key_falls_back_to_click_when_no_hotkey(self) -> None:
        # cell (1,1) has hotkey None -> via=key degrades to a click of its coord.
        act = resolve_cell(self._card(), 1, 1, "key")
        assert act is not None
        self.assertEqual(act["kind"], "click")
        self.assertEqual((act["nx"], act["ny"]), card_cell(1, 1))

    def test_click_ignores_hotkey_when_present(self) -> None:
        # via=click on a cell that HAS a hotkey still clicks (never presses the key).
        act = resolve_cell(self._card(), 2, 3, "click")
        assert act is not None
        self.assertEqual(act["kind"], "click")
        self.assertEqual((act["nx"], act["ny"]), card_cell(2, 3))

    def test_missing_cell_returns_none(self) -> None:
        self.assertIsNone(resolve_cell(self._card(), 9, 9, "click"))
        self.assertIsNone(resolve_cell([], 1, 1, "click"))

    def test_helper_coords_agree_with_heroes(self) -> None:
        # the Slot coord wiring agrees with the heroes card-cell helper.
        for c in range(1, 5):
            for r in range(1, 4):
                self.assertEqual((card_cell(c, r)),
                                 heroes.card_cell(c, r))


class TestStopIdle(unittest.TestCase):
    """(d) read_state derives stop_idle from the Stop command-card cell being LIT.
    A fully-bright card -> the Stop cell reads ready -> stop_idle True; a dark card
    -> not ready -> False; off in_game -> None. (The exact Stop cell is provisional /
    NEEDS-LIVE-VERIFY, but the DERIVATION wiring is what this locks.)"""

    def setUp(self) -> None:
        self.cpl = WC3Coupler()
        self.cpl.load()
        self._orig = detect.find_anchors
        self._in_game = True

        def _fake(frame: str, anchors: object, *, threshold: float = 0.0,
                  canon: tuple[int, int] = (0, 0)) -> dict[str, object]:
            # hud_menubar present -> tag in_game; absent -> off in_game (stop_idle None).
            return ({"hud_menubar": {"score": 0.99, "nx": 0.5, "ny": 0.5,
                                     "nw": 0.05, "nh": 0.05}} if self._in_game else {})
        detect.find_anchors = _fake  # type: ignore[assignment]

    def tearDown(self) -> None:
        detect.find_anchors = self._orig

    def _frame(self, value: int) -> str:
        frame = np.full((H, W, 3), value, dtype=np.uint8)
        fd, path = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        cv2.imwrite(path, frame)
        self.addCleanup(os.remove, path)
        return path

    def test_lit_stop_cell_is_idle(self) -> None:
        st = self.cpl.read_state(self._frame(255), SCREEN)   # all cells lit
        self.assertIs(st["stop_idle"], True)

    def test_dark_stop_cell_not_idle(self) -> None:
        st = self.cpl.read_state(self._frame(0), SCREEN)     # no cell lit
        self.assertIs(st["stop_idle"], False)

    def test_off_in_game_stop_idle_none(self) -> None:
        self._in_game = False
        st = self.cpl.read_state(self._frame(255), SCREEN)
        self.assertIsNone(st["stop_idle"])


class TestSkillPoint(unittest.TestCase):
    """(e) read_state derives skill_point from the learn ("+") cell (4,2) GLOW.
    A fully-bright card -> the learn cell reads above the hi floor -> skill_point
    True; a dark card -> below the lo floor -> False; off in_game -> None. The
    glow band (_LEARN_GLOW_HI/_LO) is NEEDS-LIVE-VERIFY, but the DERIVATION wiring
    + the honest hi/lo/AMBIGUOUS->None classification is what this locks."""

    def setUp(self) -> None:
        self.cpl = WC3Coupler()
        self.cpl.load()
        self._orig = detect.find_anchors
        self._in_game = True

        def _fake(frame: str, anchors: object, *, threshold: float = 0.0,
                  canon: tuple[int, int] = (0, 0)) -> dict[str, object]:
            return ({"hud_menubar": {"score": 0.99, "nx": 0.5, "ny": 0.5,
                                     "nw": 0.05, "nh": 0.05}} if self._in_game else {})
        detect.find_anchors = _fake  # type: ignore[assignment]

    def tearDown(self) -> None:
        detect.find_anchors = self._orig

    def _frame(self, value: int) -> str:
        frame = np.full((H, W, 3), value, dtype=np.uint8)
        fd, path = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        cv2.imwrite(path, frame)
        self.addCleanup(os.remove, path)
        return path

    def test_bright_learn_cell_has_point(self) -> None:
        st = self.cpl.read_state(self._frame(255), SCREEN)   # learn cell glowing
        self.assertIs(st["skill_point"], True)

    def test_dark_learn_cell_no_point(self) -> None:
        st = self.cpl.read_state(self._frame(0), SCREEN)     # learn cell inert
        self.assertIs(st["skill_point"], False)

    def test_off_in_game_skill_point_none(self) -> None:
        self._in_game = False
        st = self.cpl.read_state(self._frame(255), SCREEN)
        self.assertIsNone(st["skill_point"])

    def test_helper_ambiguous_band_is_none(self) -> None:
        # A brightness landing BETWEEN _LEARN_GLOW_LO and _LEARN_GLOW_HI is honest
        # UNKNOWN (None), not a forced bool — this feeds the gate's safety fallback.
        from apps.wc3 import coupler as _c
        mid = (_c._LEARN_GLOW_LO + _c._LEARN_GLOW_HI) / 2.0  # type: ignore[attr-defined]
        col, row = _c._LEARN_CELL  # type: ignore[attr-defined]
        card: list[Slot] = [{"col": col, "row": row, "nx": 0.0, "ny": 0.0,
                             "brightness": mid, "occupied": True, "ready": True,
                             "hotkey": None, "tooltip": None, "identity": None}]
        self.assertIsNone(_c._skill_point(card))  # type: ignore[attr-defined]


class TestHeroPresent(unittest.TestCase):
    """(f) read_state derives hero_present from the PERSISTENT left-edge hero-list
    ICON brightness (a portrait WC3 shows for every owned hero, ALWAYS — camera/
    selection-independent). A bright icon box -> a portrait is there -> True; a dark
    box -> no hero -> False; off in_game -> None. This is DISTINCT from
    selection.is_hero (the pick rule gates on THIS to avoid re-picking; is_hero
    false-positives on a starting unit). The exact icon coord/floor is
    MEASURED-LIVE/NEEDS-LIVE-VERIFY; this locks the DERIVATION wiring."""

    def setUp(self) -> None:
        self.cpl = WC3Coupler()
        self.cpl.load()
        self._orig = detect.find_anchors
        self._in_game = True

        def _fake(frame: str, anchors: object, *, threshold: float = 0.0,
                  canon: tuple[int, int] = (0, 0)) -> dict[str, object]:
            return ({"hud_menubar": {"score": 0.99, "nx": 0.5, "ny": 0.5,
                                     "nw": 0.05, "nh": 0.05}} if self._in_game else {})
        detect.find_anchors = _fake  # type: ignore[assignment]

    def tearDown(self) -> None:
        detect.find_anchors = self._orig

    def _frame(self, value: int) -> str:
        frame = np.full((H, W, 3), value, dtype=np.uint8)
        fd, path = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        cv2.imwrite(path, frame)
        self.addCleanup(os.remove, path)
        return path

    def test_bright_icon_has_hero(self) -> None:
        st = self.cpl.read_state(self._frame(255), SCREEN)   # icon portrait lit
        self.assertIs(st["hero_present"], True)

    def test_dark_icon_no_hero(self) -> None:
        st = self.cpl.read_state(self._frame(0), SCREEN)     # empty left edge
        self.assertIs(st["hero_present"], False)

    def test_off_in_game_hero_present_none(self) -> None:
        self._in_game = False
        st = self.cpl.read_state(self._frame(255), SCREEN)
        self.assertIsNone(st["hero_present"])

    def test_helper_absent_cell_is_none(self) -> None:
        from apps.wc3 import coupler as _c
        self.assertIsNone(_c._skill_point([]))  # type: ignore[attr-defined]


if __name__ == "__main__":
    unittest.main()
