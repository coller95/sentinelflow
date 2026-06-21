#!/usr/bin/env python3
"""Unit test for the offline self-play LOOP (apps/wc3/run.py `_play_loop`).

The loop is the autonomous-offline driver: run the play plan (self-host -> both
in_game -> routine on the host), and when the routine RETURNS — the side was wiped,
the routine hit the `defeat` stop_tag — DOWN both instances and re-host a fresh game.
Deviceless: we patch run_plan (the per-game executor) and _down (the lifecycle
reset) to capture calls, and cap the loop with SF_PLAY_MAX_GAMES so it terminates.

Asserts: N games run N plan passes; instances are reset BETWEEN games (N-1 times,
NOT after the last); the reset downs every roster instance.

    .venv/bin/python -m unittest discover -s lib/service/tests
"""
from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

_SVC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SVC not in sys.path:
    sys.path.insert(0, _SVC)

from apps.wc3 import run as run_mod  # noqa: E402

ROSTER = {"host": ("sf1", 11), "join": ("sf2", 12)}


class PlayLoopTest(unittest.TestCase):
    def _run(self, max_games: int) -> tuple[list[object], list[str]]:
        plan_calls: list[object] = []
        downed: list[str] = []

        def fake_run_plan(plan: object, roster: object) -> int:
            plan_calls.append(plan)
            return 0

        def fake_down(name: str) -> None:
            downed.append(name)

        loop = getattr(run_mod, "_play_loop")   # private — accessed by name for the test
        with mock.patch.object(run_mod, "_PLAY_MAX_GAMES", max_games), \
                mock.patch.object(run_mod, "run_plan", side_effect=fake_run_plan), \
                mock.patch.object(run_mod, "_down", side_effect=fake_down):
            rc = loop(ROSTER)
        self.assertEqual(rc, 0)
        return plan_calls, downed

    def test_runs_n_games_and_resets_between(self) -> None:
        plan_calls, downed = self._run(max_games=3)
        # 3 games -> 3 plan passes; reset BETWEEN games only (after games 1 and 2,
        # not after game 3) -> 2 resets x 2 instances = 4 downs.
        self.assertEqual(len(plan_calls), 3)
        self.assertEqual(sorted(downed), ["sf1", "sf1", "sf2", "sf2"])

    def test_single_game_no_reset(self) -> None:
        plan_calls, downed = self._run(max_games=1)
        # one game, then stop — never reset (no next game to clean up for).
        self.assertEqual(len(plan_calls), 1)
        self.assertEqual(downed, [])


if __name__ == "__main__":
    unittest.main()
