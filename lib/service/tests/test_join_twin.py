#!/usr/bin/env python3
"""Twin-driven lobby JOIN tests — the engine is PURE/deviceless, so every fixture
is a hand-built Situation / LobbyState literal (no live frame, no capture):

  * resolve_lobby_race (core, pure): self slot -> (dropdown, Human) coords with a
    given offset; no self slot -> None; lobby None -> None.
  * JoinGuard main->lan NAV: a Situation tagged main_menu (inner not yet joined)
    -> next() returns a force_key "l" Step.
  * JoinGuard race-set is TWIN-DRIVEN: when the Situation carries a lobby with a
    self slot, the set_race Step's blind coord is the self slot's dropdown coord
    (not the blind row-3 default).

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

from apps.wc3 import flows  # noqa: E402
from apps.wc3.coupler import WC3Coupler  # noqa: E402
from apps.wc3.rules import LOBBY_ANCHOR  # noqa: E402
from core.engine import detect  # noqa: E402
from core.engine.affordance import Situation  # noqa: E402
from core.engine.model import LobbySlot, LobbyState, resolve_lobby_race  # noqa: E402

# the editable-dropdown anchor name (apps/wc3/coupler.py _A_SELF) as a literal, so
# the test asserts via the PUBLIC read_state (no private access).
_DROPDOWN_ANCHOR = "lobby_race_dropdown"


def _slot(row: int, *, is_self: bool, nx: float, ny: float,
          kind: str = "player", race: str | None = None) -> LobbySlot:
    return {"row": row, "kind": kind, "race": race, "is_self": is_self,
            "nx": nx, "ny": ny}


def _lobby(slots: list[LobbySlot]) -> LobbyState:
    return {"slots": slots, "map": None}


def _sit(tag: str, *, lobby: LobbyState | None = None) -> Situation:
    """A bare Situation literal (no affordances) carrying just a tag + optional
    lobby twin — enough for the pure JoinGuard branches under test."""
    s: Situation = {"tag": tag, "score": 1.0, "affordances": [],
                    "raw": {}, "state": {}}
    if lobby is not None:
        s["lobby"] = lobby
    return s


class TestResolveLobbyRace(unittest.TestCase):
    def test_self_slot_present(self) -> None:
        lobby = _lobby([
            _slot(1, is_self=False, nx=0.34, ny=0.09, race="random"),
            _slot(2, is_self=True, nx=0.34, ny=0.135),
            _slot(3, is_self=False, nx=0.34, ny=0.175, race="random"),
        ])
        out = resolve_lobby_race(lobby, (-0.01, 0.06))
        self.assertIsNotNone(out)
        assert out is not None
        drop, human = out
        self.assertEqual(drop, (0.34, 0.135))                 # the self slot dropdown
        self.assertAlmostEqual(human[0], 0.33)                # nx + offset dx
        self.assertAlmostEqual(human[1], 0.195)               # ny + offset dy

    def test_no_self_slot_returns_none(self) -> None:
        lobby = _lobby([
            _slot(1, is_self=False, nx=0.34, ny=0.09, race="random"),
            _slot(2, is_self=False, nx=0.34, ny=0.135, race="random"),
        ])
        self.assertIsNone(resolve_lobby_race(lobby, (-0.01, 0.06)))

    def test_lobby_none_returns_none(self) -> None:
        self.assertIsNone(resolve_lobby_race(None, (-0.01, 0.06)))


class TestJoinGuardNav(unittest.TestCase):
    def test_main_menu_emits_l_key(self) -> None:
        planner, _ = flows.make_join()
        guard = flows.JoinGuard(planner)
        step = guard.next(_sit("main_menu"))
        self.assertIsNotNone(step)
        assert step is not None
        self.assertEqual(step.force_key, "l")


class TestJoinGuardTwinRaceSet(unittest.TestCase):
    """When the joined lobby Situation carries a self slot, the set_race Step's
    blind coord == the self slot's dropdown coord (NOT the blind row-3 default)."""

    def test_set_race_uses_twin_dropdown_coord(self) -> None:
        planner, _ = flows.make_join()
        blind_default = (0.99, 0.99)            # a sentinel != any twin coord
        guard = flows.JoinGuard(planner, race=(blind_default, blind_default))
        self_drop = (0.34, 0.135)
        lobby = _lobby([
            _slot(1, is_self=False, nx=0.34, ny=0.09, race="random"),
            _slot(2, is_self=True, nx=self_drop[0], ny=self_drop[1]),
        ])
        joined = _sit("unknown", lobby=lobby)   # left lan -> joined (joiner reads unknown)

        # drive the inner select_row+join_game cycle to exhaustion, then the
        # one-beat settle, until the set_race Step appears.
        set_race_step = None
        for _ in range(12):
            step = guard.next(joined)
            if step is None:
                break
            if step.intent == "set_race":
                set_race_step = step
                break
            guard.on_acted(step)
        self.assertIsNotNone(set_race_step)
        assert set_race_step is not None
        self.assertEqual(set_race_step.blind, self_drop)
        # the chained Human pick is the dropdown + the human offset (not the blind).
        assert set_race_step.chain is not None
        self.assertEqual(set_race_step.chain[0], self_drop)
        self.assertNotEqual(set_race_step.chain[1], blind_default)


class TestReadLobbySelfDetection(unittest.TestCase):
    """The PRODUCER side via the PUBLIC read_state: the race-INDEPENDENT self
    detection + per-row act coords. find_anchors is faked (like test_lobby) to inject
    the lobby anchor (so _on_lobby fires + tag=lobby) plus the editable-dropdown
    anchor at a chosen ny, so priority (i) runs on a blank frame — no live game."""

    def setUp(self) -> None:
        self.cpl = WC3Coupler()
        self.cpl.load()
        self._orig = detect.find_anchors
        self._extra: dict[str, dict[str, float]] = {}

        def _fake(frame: str, anchors: object, *, threshold: float = 0.0,
                  canon: tuple[int, int] = (0, 0)) -> dict[str, dict[str, float]]:
            found: dict[str, dict[str, float]] = {
                LOBBY_ANCHOR: {"score": 1.0, "nx": 0.05, "ny": 0.06,
                               "nw": 0.1, "nh": 0.02}}
            found.update(self._extra)
            return found
        detect.find_anchors = _fake  # type: ignore[assignment]

    def tearDown(self) -> None:
        detect.find_anchors = self._orig

    def _blank(self) -> str:
        frame = np.zeros((480, 640, 3), dtype=np.uint8)
        fd, path = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        cv2.imwrite(path, frame)
        self.addCleanup(os.remove, path)
        return path

    def test_self_is_nearest_row_to_dropdown_anchor(self) -> None:
        # ny=0.0 -> the nearest row is the topmost (smallest Y) = row 1, with no need
        # to reference the private row-Y table.
        self._extra = {_DROPDOWN_ANCHOR: {"score": 1.0, "nx": 0.3, "ny": 0.0,
                                          "nw": 0.05, "nh": 0.02}}
        lobby = self.cpl.read_state(self._blank(), (640, 480))["lobby"]
        self.assertIsNotNone(lobby)
        assert lobby is not None
        selves = [s for s in lobby["slots"] if s["is_self"]]
        self.assertEqual(len(selves), 1)             # exactly ONE self row
        self.assertEqual(selves[0]["row"], 1)        # nearest to ny=0.0
        # the self row carries a race-dropdown act coord inside the race column band.
        self.assertGreater(selves[0]["nx"], 0.25)
        self.assertLess(selves[0]["nx"], 0.45)
        # every row shares the same dropdown column mid (uniform nx).
        self.assertTrue(all(s["nx"] == selves[0]["nx"] for s in lobby["slots"]))

    def test_no_anchor_no_human_no_self(self) -> None:
        # no dropdown anchor + a blank frame (no human race band) -> no self row.
        self._extra = {}
        lobby = self.cpl.read_state(self._blank(), (640, 480))["lobby"]
        self.assertIsNotNone(lobby)
        assert lobby is not None
        self.assertTrue(all(not s["is_self"] for s in lobby["slots"]))


class TestBlueDomSelfDetection(unittest.TestCase):
    """The PRODUCER side via the PUBLIC read_state: SELF is the row whose race-column
    band is strongly BLUE (the bot's own editable dropdown) — race-independent and
    the robust primary signal. Paint a blue patch into ONE row's race-column band,
    fake find_anchors to inject only the lobby anchor (so _on_lobby fires + tag
    lobby), and assert that exactly that row is is_self — no private tables."""

    # race-column X band (apps/wc3/coupler.py _LOBBY_RACE_X) as literals.
    _RACE_X0, _RACE_X1 = 0.258, 0.422

    def setUp(self) -> None:
        self.cpl = WC3Coupler()
        self.cpl.load()
        self._orig = detect.find_anchors

        def _fake(frame: str, anchors: object, *, threshold: float = 0.0,
                  canon: tuple[int, int] = (0, 0)) -> dict[str, dict[str, float]]:
            # ONLY the lobby anchor -> derive_phase picks "lobby" + _on_lobby fires;
            # NO dropdown anchor, so the nearest-anchor last-resort path is inert.
            return {LOBBY_ANCHOR: {"score": 1.0, "nx": 0.05, "ny": 0.06,
                                   "nw": 0.1, "nh": 0.02}}
        detect.find_anchors = _fake  # type: ignore[assignment]

    def tearDown(self) -> None:
        detect.find_anchors = self._orig

    def _frame_with_blue_row(self, ny_centre: float) -> str:
        """A dark frame with a BLUE patch (BGR high B, low G/R) painted across the
        race-column band of the row centred at `ny_centre`."""
        W, H = 640, 480
        frame = np.zeros((H, W, 3), dtype=np.uint8)
        x0 = round(self._RACE_X0 * W)
        x1 = round(self._RACE_X1 * W)
        # a band ~half the row pitch tall, centred on ny_centre.
        half = round(0.016 * H)
        y0 = max(0, round(ny_centre * H) - half)
        y1 = min(H, round(ny_centre * H) + half)
        frame[y0:y1, x0:x1] = (230, 10, 10)        # BGR: strong blue
        fd, path = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        cv2.imwrite(path, frame)
        self.addCleanup(os.remove, path)
        return path

    def test_blue_row_is_self(self) -> None:
        # paint the topmost row band (ny ~0.094, the first captured row centre).
        path = self._frame_with_blue_row(0.094)
        lobby = self.cpl.read_state(path, (640, 480))["lobby"]
        self.assertIsNotNone(lobby)
        assert lobby is not None
        selves = [s for s in lobby["slots"] if s["is_self"]]
        self.assertEqual(len(selves), 1)            # exactly ONE self row
        self.assertEqual(selves[0]["row"], 1)       # the painted (topmost) row

    def test_blue_row_lower_is_self(self) -> None:
        # paint a LOWER row (ny ~0.219, the 4th captured row centre) -> that row,
        # not the topmost, is self (proves it's the blue row, not a fixed index).
        path = self._frame_with_blue_row(0.219)
        lobby = self.cpl.read_state(path, (640, 480))["lobby"]
        assert lobby is not None
        selves = [s for s in lobby["slots"] if s["is_self"]]
        self.assertEqual(len(selves), 1)
        self.assertEqual(selves[0]["row"], 4)


if __name__ == "__main__":
    unittest.main()
