#!/usr/bin/env python3
"""WatchJoinPlanner tests — the watch-and-join poll loop is PURE (no device, no
capture), so every fixture is a hand-built Situation literal carrying a "state"
dict with the lan_game brightness:

  * tag main_menu                       -> a force_key "l" Step (enter LAN).
  * tag lan, lan_game BELOW the floor    -> the Escape refresh-bounce Step.
  * tag lan, lan_game ABOVE the floor    -> FIRST a wait Step (settle==prejoin_wait),
                                            THEN a delegated join Step (select_row).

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

FLOOR = 30.0


def _sit(tag: str, *, lan_game: float | None = None) -> Situation:
    """A bare Situation literal carrying a tag + optional lan_game state — enough
    for the pure WatchJoinPlanner branches under test."""
    state: dict[str, float] = {}
    if lan_game is not None:
        state["lan_game"] = lan_game
    return {"tag": tag, "score": 1.0, "affordances": [],
            "raw": {}, "state": state}


def _watch() -> flows.WatchJoinPlanner:
    p, _ = flows.make_watch_join()
    p.floor = FLOOR
    p.prejoin_wait = 5.0
    return p


class TestWatchJoinNav(unittest.TestCase):
    def test_main_menu_emits_l_key(self) -> None:
        p = _watch()
        step = p.next(_sit("main_menu"))
        self.assertIsNotNone(step)
        assert step is not None
        self.assertEqual(step.force_key, "l")


class TestWatchJoinRefresh(unittest.TestCase):
    def test_lan_below_floor_emits_escape_refresh(self) -> None:
        p = _watch()
        step = p.next(_sit("lan", lan_game=FLOOR - 10.0))
        self.assertIsNotNone(step)
        assert step is not None
        # the refresh-bounce starts with Escape (-> main), then `l` (-> back to lan).
        self.assertEqual(step.force_key, "Escape")
        # the next emit (queued) is the `l` to re-enter LAN.
        nxt = p.next(_sit("lan", lan_game=FLOOR - 10.0))
        assert nxt is not None
        self.assertEqual(nxt.force_key, "l")


class TestWatchJoinAvailableJoins(unittest.TestCase):
    def test_available_waits_then_delegates_join(self) -> None:
        p = _watch()
        avail = _sit("lan", lan_game=FLOOR + 20.0)
        # FIRST: the one-time pre-join wait (settle == prejoin_wait).
        first = p.next(avail)
        self.assertIsNotNone(first)
        assert first is not None
        self.assertTrue(first.wait)
        self.assertEqual(first.settle, p.prejoin_wait)
        # THEN: a subsequent next() delegates the actual join (select_row first).
        second = p.next(avail)
        self.assertIsNotNone(second)
        assert second is not None
        self.assertEqual(second.intent, "select_row")


class TestWatchJoinLatch(unittest.TestCase):
    """Once a join is COMMITTED, the wrapper hands full control to the inner
    JoinGuard — a transient availability dip (the lan_game region overlaps the
    highlighted select row) must NOT queue a refresh bounce that discards the
    in-progress join."""

    def test_latched_join_ignores_availability_dip(self) -> None:
        p = _watch()
        avail = _sit("lan", lan_game=FLOOR + 20.0)
        p.next(avail)                      # the one-time pre-join wait
        committed = p.next(avail)          # COMMIT: latch + delegate (select_row)
        assert committed is not None
        self.assertEqual(committed.intent, "select_row")
        # now latched: a brightness dip below the floor must NOT bounce/refresh.
        dip = _sit("lan", lan_game=FLOOR - 15.0)
        step = p.next(dip)
        assert step is not None
        self.assertNotEqual(step.force_key, "Escape")   # no refresh-bounce
        self.assertIn(step.intent, ("select_row", "join_game"))   # still delegating


if __name__ == "__main__":
    unittest.main()
