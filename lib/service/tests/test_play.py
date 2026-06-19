#!/usr/bin/env python3
"""Unit tests for the single-instance autopilot RUNNER (apps/wc3/play.py) + the
plan data (apps/wc3/plans.py). No live game: play is a plain synchronous CLIENT of
one service. We inject a FakeClient (via play.make_client) and zero the poll, then
assert the runner sequences each PlayStep's behaviour and gates on its `until`
phase — and that a failed REQUIRED step aborts the plan.

    .venv/bin/python -m unittest discover -s lib/service/tests
"""
from __future__ import annotations

import os
import sys
import unittest

_SVC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SVC not in sys.path:
    sys.path.insert(0, _SVC)

from apps.wc3 import orchestrate, play  # noqa: E402
from apps.wc3.plans import GAME_PLAN, PlayStep, get_plan  # noqa: E402
from core.sfctl import JSON  # noqa: E402

EVENTS: list[str] = []


class FakeClient:
    """Structurally satisfies play's Client: name + get_json/post. Serves a scripted
    phase sequence (last held) and records behaviour POSTs + phase reads. A behaviour
    whose name is in `fail` returns ok:False (to drive the abort path)."""

    def __init__(self, name: str, phases: list[str], fail: frozenset[str] = frozenset()) -> None:
        self.name = name
        self._phases = phases
        self._fail = fail
        self._i = 0

    def get_json(self, path: str, timeout: float = 90) -> JSON:
        if path == "/phase":
            p = self._phases[min(self._i, len(self._phases) - 1)]
            self._i += 1
            EVENTS.append(f"{self.name}:phase->{p}")
            return {"phase": p, "score": 0.99}
        raise AssertionError(f"unexpected GET {path}")

    def post(self, path: str, body: JSON, timeout: float = 90) -> JSON:
        assert path == "/behaviour", f"unexpected POST {path}"
        name = str(body["name"])
        EVENTS.append(f"{self.name}:behaviour:{name}")
        return {"ok": name not in self._fail, "goal": body.get("goal", ""), "reason": "test"}


class PlayRunnerTest(unittest.TestCase):
    def setUp(self) -> None:
        EVENTS.clear()
        self._orig_make = play.make_client
        self._orig_poll = orchestrate.POLL
        orchestrate.POLL = 0.0

    def tearDown(self) -> None:
        play.make_client = self._orig_make
        orchestrate.POLL = self._orig_poll

    def _use(self, client: FakeClient) -> None:
        def fake_make_client(name: str) -> orchestrate.Client:
            return client
        play.make_client = fake_make_client

    def test_full_plan_runs_flows_in_order(self) -> None:
        # phases satisfy the two gated steps: drive->lan, join->in_game.
        self._use(FakeClient("sf1", ["lan", "in_game"]))
        rc = play.play("sf1", "game")
        self.assertEqual(rc, 0)
        beh = [e.split(":", 2)[2] for e in EVENTS if ":behaviour:" in e]
        self.assertEqual(beh, ["drive", "join", "share", "pick_hero", "learn", "cast"])

    def test_gated_step_waits_for_phase(self) -> None:
        # drive's until="lan": the runner must poll /phase until it reads lan.
        self._use(FakeClient("sf1", ["main_menu", "main_menu", "lan", "in_game"]))
        rc = play.play("sf1", "game")
        self.assertEqual(rc, 0)
        # at least one phase read happened before the join behaviour (the lan gate).
        i_join = next(i for i, e in enumerate(EVENTS) if e.endswith(":behaviour:join"))
        self.assertTrue(any(e.startswith("sf1:phase->") for e in EVENTS[:i_join]))

    def test_required_failure_aborts_plan(self) -> None:
        # join fails -> the plan aborts; share/pick/learn/cast never run.
        self._use(FakeClient("sf1", ["lan", "in_game"], fail=frozenset({"join"})))
        rc = play.play("sf1", "game")
        self.assertEqual(rc, 1)
        beh = [e for e in EVENTS if ":behaviour:" in e]
        self.assertIn("sf1:behaviour:drive", beh)
        self.assertIn("sf1:behaviour:join", beh)
        self.assertNotIn("sf1:behaviour:share", beh)

    def test_unmet_gate_aborts(self) -> None:
        # a required gate that never resolves (timeout 0 -> immediate bail) aborts.
        c = FakeClient("sf1", ["lan", "lan"])
        tiny = [PlayStep("to LAN", flow="drive", until="lan", timeout=0.0),
                PlayStep("await start", until="in_game", timeout=0.0)]
        rc = play.run_plan(c, tiny)
        self.assertEqual(rc, 1)
        # an unmet required gate aborts -> no later behaviour runs.
        self.assertNotIn("sf1:behaviour:share", [e for e in EVENTS if ":behaviour:" in e])

    def test_pure_wait_step_has_no_behaviour(self) -> None:
        c = FakeClient("sf1", ["in_game"])
        ok = play.run_step(c, PlayStep("await start", until="in_game", timeout=1.0))
        self.assertTrue(ok)
        self.assertFalse([e for e in EVENTS if ":behaviour:" in e])


class PlanDataTest(unittest.TestCase):
    def test_get_plan_default_is_game(self) -> None:
        self.assertEqual(get_plan(), GAME_PLAN)
        self.assertEqual(get_plan("game"), GAME_PLAN)

    def test_unknown_plan_rejected(self) -> None:
        with self.assertRaises(ValueError):
            get_plan("nope")

    def test_game_plan_shape(self) -> None:
        flows = [s.flow for s in GAME_PLAN]
        # the intention: join, then share/pick/learn, ending in the forever cast.
        self.assertEqual(flows[0], "drive")
        self.assertIn("join", flows)
        self.assertEqual(flows[-1], "cast")
        self.assertIn("forever", str(GAME_PLAN[-1].goal))
        # the join step gates on reaching in_game (the human's Start).
        join_step = next(s for s in GAME_PLAN if s.flow == "join")
        self.assertEqual(join_step.until, "in_game")


if __name__ == "__main__":
    unittest.main()
