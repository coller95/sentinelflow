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
import unittest

# package root = lib/service (so `core.*` / `apps.*` resolve).
_SVC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SVC not in sys.path:
    sys.path.insert(0, _SVC)

from apps.wc3 import flows  # noqa: E402
from core.engine.affordance import Situation  # noqa: E402
from core.engine.model import LobbySlot, LobbyState, resolve_lobby_race  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
