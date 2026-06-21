#!/usr/bin/env python3
"""Unit tests for the daemon brain's orchestration spawns (core/controller.py).

The Controller is the daemon's action layer: its play/recon/offline methods each
fire-and-forget a detached `run.py <plan>` via the module-level `_spawn`. No live
game and no real subprocess — we monkeypatch `controller._spawn` to capture the
argv, then assert each method spawns the CORRECT plan name with the roster args in
the right positional order (host ho join jo). offline must spawn `play` (NOT recon),
recon must spawn `recon`, and the single-instance autopilot must spawn `game <name>`
— these are distinct entrypoints and must not collide.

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

from core import controller as ctl_mod  # noqa: E402
from core.controller import PY, RUN, Controller  # noqa: E402


class SpawnCaptureTest(unittest.TestCase):
    """Each orchestration method spawns the right detached `run.py <plan> ...`."""

    def setUp(self) -> None:
        self._calls: list[list[str]] = []
        # patch the module-level _spawn by NAME (string) so the private fire-and-
        # forget never launches a real subprocess — capture the argv it was given.
        patcher = mock.patch.object(ctl_mod, "_spawn",
                                    side_effect=self._calls.append)
        patcher.start()
        self.addCleanup(patcher.stop)
        # no FleetClient I/O is exercised by these methods.
        self.ctl = Controller(fleet=None)

    def test_offline_spawns_play_plan(self) -> None:
        self.ctl.offline("sf1", "11", "sf2", "12")
        self.assertEqual(self._calls,
                         [[PY, RUN, "play", "sf1", "11", "sf2", "12"]])

    def test_recon_spawns_recon_plan(self) -> None:
        self.ctl.recon("sf1", "11", "sf2", "12")
        self.assertEqual(self._calls,
                         [[PY, RUN, "recon", "sf1", "11", "sf2", "12"]])

    def test_play_spawns_single_instance_game(self) -> None:
        self.ctl.play("sf3")
        self.assertEqual(self._calls, [[PY, RUN, "game", "sf3"]])

    def test_offline_and_recon_are_distinct_plans(self) -> None:
        # offline (self-host autonomous) must NOT collide with recon (host+join).
        self.ctl.offline("a", "1", "b", "2")
        self.ctl.recon("a", "1", "b", "2")
        plans = [c[2] for c in self._calls]
        self.assertEqual(plans, ["play", "recon"])


if __name__ == "__main__":
    unittest.main()
