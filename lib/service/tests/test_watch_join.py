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


class TestWatchJoinPersistentRearm(unittest.TestCase):
    """The persistent watchdog: after JOINING it SUPERVISES the lobby, and a kick
    (back to lan/main_menu) RE-ARMS it to poll + rejoin — terminating only when the
    host actually Starts the game (in_game/loading)."""

    def _joined(self) -> flows.WatchJoinPlanner:
        """A planner already in the SUPERVISING (joined) state, reached by driving
        it through real next()/on_acted() calls exactly as the behaviour engine
        does (avail -> prejoin wait -> commit -> JoinGuard runs the select/join +
        race-set then exhausts -> the wrapper flips to supervising) — so NO private
        field is poked to set up the fixture (keeps pyright --strict clean).

        Detection is purely observable: the JoinGuard emits the one-off `set_race`
        step on the joiner lobby; the FIRST `next()` after that returns None from
        the guard, so the wrapper transitions to supervising and emits its lobby
        wait (settle==2.0). We drive (next -> on_acted) until that supervising wait
        appears."""
        p = _watch()
        avail = _sit("lan", lan_game=FLOOR + 20.0)
        s1 = p.next(avail)                   # one-time pre-join wait
        assert s1 is not None
        p.on_acted(s1)
        s2 = p.next(avail)                   # COMMIT: latch + delegate (select_row)
        assert s2 is not None
        p.on_acted(s2)
        # latched now: feed joiner-lobby frames; JoinGuard runs select/join + the
        # one-off race-set then exhausts -> the wrapper flips to supervising and
        # emits its keep-watching lobby wait (settle 2.0, no intent) == JOINED.
        lobby = _sit("lobby")
        seen_race = False
        for _ in range(40):
            st = p.next(lobby)
            assert st is not None, "planner ended before reaching the joined state"
            if st.intent == "set_race":
                seen_race = True
            p.on_acted(st)
            if seen_race and st.wait and st.settle == 2.0 and st.intent is None:
                return p
        self.fail("fixture failed to reach the supervising (joined) state")
        raise AssertionError  # unreachable; satisfies the type checker

    def test_supervising_lobby_waits(self) -> None:
        p = self._joined()
        step = p.next(_sit("lobby"))
        assert step is not None
        self.assertTrue(step.wait)           # sit in the lobby, keep watching

    def test_kick_rearms_and_resumes_poll(self) -> None:
        p = self._joined()
        # KICK: host kicks us back to lan -> re-arm (no terminal None).
        kicked = p.next(_sit("lan", lan_game=FLOOR - 10.0))
        # re-armed + fell through to POLL: below-floor lan -> the Escape refresh.
        assert kicked is not None
        self.assertEqual(kicked.force_key, "Escape")
        # and the next lan frame ABOVE the floor resumes the prejoin wait.
        p2 = self._joined()
        first = p2.next(_sit("lan", lan_game=FLOOR - 10.0))   # kick -> re-arm + Escape
        assert first is not None
        self.assertEqual(first.force_key, "Escape")
        second = p2.next(_sit("lan", lan_game=FLOOR - 10.0))  # the queued `l`
        assert second is not None
        self.assertEqual(second.force_key, "l")
        # queue drained; an available host now -> the one-time prejoin wait.
        waited = p2.next(_sit("lan", lan_game=FLOOR + 20.0))
        assert waited is not None
        self.assertTrue(waited.wait)
        self.assertEqual(waited.settle, p2.prejoin_wait)

    def test_terminal_on_start(self) -> None:
        for tag in ("in_game", "loading"):
            p = self._joined()
            self.assertIsNone(p.next(_sit(tag)))   # host Started -> STOP, no re-arm

    def test_no_rearm_on_flicker(self) -> None:
        p = self._joined()
        flick = p.next(_sit("unknown"))
        assert flick is not None
        self.assertTrue(flick.wait)          # transient -> wait, NOT a re-arm
        # still joined: a following lobby frame keeps SUPERVISING — assert the exact
        # supervising signature (wait, settle==2.0, no intent). A wrongly re-armed
        # planner would route lobby through POLL/inner (different settle/intent), so
        # this discriminates supervise-vs-rearmed (not just "some wait").
        again = p.next(_sit("lobby"))
        assert again is not None
        self.assertTrue(again.wait)
        self.assertEqual(again.settle, 2.0)
        self.assertIsNone(again.intent)

    def test_one_shot_terminates_on_kick(self) -> None:
        p = self._joined()
        p.persist = False
        self.assertIsNone(p.next(_sit("lan", lan_game=FLOOR + 20.0)))  # old behaviour


if __name__ == "__main__":
    unittest.main()
