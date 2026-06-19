#!/usr/bin/env python3
"""Unit tests for the generic Plan + Runner (core/runner.py) + the WC3 plan data
(apps/wc3/plans.py). No live game: the runner is a plain synchronous CLIENT of the
per-instance services. We inject FakeClients (via runner.make_client) and zero the
poll, then assert: steps run in order and gate on phase; a required behaviour
failure aborts; RECON_PLAN sequences host-start AFTER the joiner's join + !lan gate;
a down instance is tolerated where the step is optional; and the plan-data invariants
(unknown raises, GAME ends in the forever cast, RECON preserves order).

    .venv/bin/python -m unittest discover -s lib/service/tests
"""
from __future__ import annotations

import os
import sys
import unittest
from collections.abc import Callable

_SVC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SVC not in sys.path:
    sys.path.insert(0, _SVC)

from apps.wc3.plans import GAME_PLAN, RECON_PLAN, get_plan  # noqa: E402
from core import runner  # noqa: E402
from core.runner import Step  # noqa: E402
from core.sfctl import JSON  # noqa: E402

# A global, time-ordered transcript of every event, so a single list captures the
# interleaving of multiple instances (the thing under test).
EVENTS: list[str] = []


class FakeClient:
    """Stand-in for sfctl.InstanceClient: structurally satisfies runner's Client
    protocol (name + get_json/post). Serves a SCRIPTED phase sequence per instance
    (last held once exhausted, so wait_tag loops terminate) and records every
    behaviour POST + phase read into EVENTS. A behaviour whose name is in `fail`
    returns ok:False (to drive the abort path). If `down` is set, every call raises
    (an unreachable instance)."""

    def __init__(self, name: str, phases: list[str],
                 fail: frozenset[str] = frozenset(), down: bool = False) -> None:
        self.name = name
        self._phases = phases
        self._fail = fail
        self._down = down
        self._i = 0

    def get_json(self, path: str, timeout: float = 90) -> JSON:
        if self._down:
            raise OSError(f"{self.name} unreachable")
        if path == "/phase":
            p = self._phases[min(self._i, len(self._phases) - 1)]
            self._i += 1
            EVENTS.append(f"{self.name}:phase->{p}")
            return {"phase": p, "score": 0.99}
        raise AssertionError(f"unexpected GET {path}")

    def post(self, path: str, body: JSON, timeout: float = 90) -> JSON:
        if self._down:
            raise OSError(f"{self.name} unreachable")
        assert path == "/behaviour", f"unexpected POST {path}"
        name = str(body["name"])
        EVENTS.append(f"{self.name}:behaviour:{name}")
        return {"ok": name not in self._fail, "goal": body.get("goal", ""), "reason": "test"}


class RunnerHarness(unittest.TestCase):
    """Shared monkeypatch scaffolding: inject FakeClients via runner.make_client,
    stub sh_up to record boots, and zero POLL so wait_tag never really sleeps."""

    def setUp(self) -> None:
        EVENTS.clear()
        self._clients: dict[str, FakeClient] = {}
        self._up_calls: list[tuple[str, int]] = []

        def fake_make_client(name: str) -> runner.Client:
            return self._clients[name]

        def fake_sh_up(name: str, octet: int) -> None:
            self._up_calls.append((name, octet))
            EVENTS.append(f"{name}:up")

        self._orig_make: Callable[[str], runner.Client] = runner.make_client
        self._orig_up: Callable[[str, int], None] = runner.sh_up
        self._orig_poll: float = runner.POLL
        runner.make_client = fake_make_client
        runner.sh_up = fake_sh_up
        runner.POLL = 0.0

    def tearDown(self) -> None:
        runner.make_client = self._orig_make
        runner.sh_up = self._orig_up
        runner.POLL = self._orig_poll


class RunPlanTest(RunnerHarness):
    def test_steps_run_in_order_and_gate_on_phase(self) -> None:
        # GAME_PLAN: drive (gate lan) -> join (gate in_game) -> share/pick/learn/cast.
        self._clients["sf1"] = FakeClient("sf1", ["main_menu", "lan", "in_game"])
        rc = runner.run_plan(GAME_PLAN, {"self": ("sf1", 0)})
        self.assertEqual(rc, 0)
        beh = [e.split(":", 2)[2] for e in EVENTS if ":behaviour:" in e]
        self.assertEqual(beh, ["drive", "join", "share", "pick_hero", "learn", "cast"])
        # the join behaviour only fires after a phase read confirmed lan (the gate).
        i_join = next(i for i, e in enumerate(EVENTS) if e.endswith(":behaviour:join"))
        self.assertTrue(any(e.startswith("sf1:phase->") for e in EVENTS[:i_join]))

    def test_required_behaviour_failure_aborts(self) -> None:
        # join fails -> abort; share/pick/learn/cast never run.
        self._clients["sf1"] = FakeClient("sf1", ["lan", "in_game"], fail=frozenset({"join"}))
        rc = runner.run_plan(GAME_PLAN, {"self": ("sf1", 0)})
        self.assertEqual(rc, 1)
        beh = [e for e in EVENTS if ":behaviour:" in e]
        self.assertIn("sf1:behaviour:drive", beh)
        self.assertIn("sf1:behaviour:join", beh)
        self.assertNotIn("sf1:behaviour:share", beh)

    def test_unmet_required_gate_aborts(self) -> None:
        # a required gate that never resolves (timeout 0 -> immediate bail) aborts.
        self._clients["sf1"] = FakeClient("sf1", ["lan", "lan"])
        tiny = [Step("to LAN", behaviour="drive", until="lan", timeout=0.0),
                Step("await start", until="in_game", timeout=0.0),
                Step("after", behaviour="share")]
        rc = runner.run_plan(tiny, {"self": ("sf1", 0)})
        self.assertEqual(rc, 1)
        self.assertNotIn("sf1:behaviour:share", [e for e in EVENTS if ":behaviour:" in e])

    def test_optional_failure_continues(self) -> None:
        # an optional behaviour failure logs + continues to the next step.
        self._clients["sf1"] = FakeClient("sf1", ["in_game"], fail=frozenset({"share"}))
        plan = [Step("share", behaviour="share", required=False),
                Step("cast", behaviour="cast", goal="forever")]
        rc = runner.run_plan(plan, {"self": ("sf1", 0)})
        self.assertEqual(rc, 0)
        beh = [e for e in EVENTS if ":behaviour:" in e]
        self.assertIn("sf1:behaviour:share", beh)
        self.assertIn("sf1:behaviour:cast", beh)

    def test_pure_boot_step(self) -> None:
        # a boot step shells sh_up and (here) gates on main_menu.
        self._clients["sf1"] = FakeClient("sf1", ["main_menu"])
        rc = runner.run_plan([Step("boot", boot=True, until="main_menu")],
                             {"self": ("sf1", 7)})
        self.assertEqual(rc, 0)
        self.assertEqual(self._up_calls, [("sf1", 7)])

    def test_down_instance_tolerated_when_optional(self) -> None:
        # an unreachable instance on an OPTIONAL step is tolerated (tag_of swallows
        # the error -> the gate just times out -> optional -> continue).
        self._clients["sf1"] = FakeClient("sf1", [], down=True)
        plan = [Step("flaky", until="in_game", timeout=0.0, required=False),
                Step("done", until="main_menu", timeout=0.0, required=False)]
        rc = runner.run_plan(plan, {"self": ("sf1", 0)})
        self.assertEqual(rc, 0)


class ReconSequencingTest(RunnerHarness):
    def _wire(self, join_phases: list[str]) -> None:
        # host: main_menu (boot) -> lobby (after host behaviour, +gate) -> in_game.
        self._clients["sf1"] = FakeClient("sf1", ["main_menu", "lobby", "lobby", "in_game"])
        self._clients["sf2"] = FakeClient("sf2", join_phases)

    def test_recon_succeeds_and_sequences_correctly(self) -> None:
        # join: main_menu (boot) -> lan (drive gate) -> in_game (!lan + load).
        self._wire(["main_menu", "lan", "in_game", "in_game"])
        rc = runner.run_plan(RECON_PLAN, {"host": ("sf1", 11), "join": ("sf2", 12)})
        self.assertEqual(rc, 0)
        self.assertEqual(self._up_calls, [("sf1", 11), ("sf2", 12)])
        beh = [e for e in EVENTS if ":behaviour:" in e]
        self.assertEqual(beh, [
            "sf1:behaviour:host",
            "sf2:behaviour:drive",
            "sf2:behaviour:join",
            "sf1:behaviour:start",
        ])

    def test_host_start_waits_for_joiner(self) -> None:
        self._wire(["main_menu", "lan", "in_game", "in_game"])
        runner.run_plan(RECON_PLAN, {"host": ("sf1", 11), "join": ("sf2", 12)})

        i_up_host = EVENTS.index("sf1:up")
        i_up_join = EVENTS.index("sf2:up")
        i_host = EVENTS.index("sf1:behaviour:host")
        i_join = EVENTS.index("sf2:behaviour:join")
        i_start = EVENTS.index("sf1:behaviour:start")

        self.assertLess(i_up_host, i_host)
        self.assertLess(i_up_join, i_join)
        self.assertLess(i_host, i_join)
        self.assertLess(i_join, i_start)   # the no-race ordering

        # the joiner is CONFIRMED off the lan screen (a phase read on sf2) between
        # its join behaviour and the host's start (the !lan gate).
        join_phase_after = [
            k for k, e in enumerate(EVENTS)
            if e.startswith("sf2:phase->") and i_join < k < i_start
        ]
        self.assertTrue(join_phase_after,
                        "joiner phase must be polled after join, before host start")

    def test_join_failure_skips_start(self) -> None:
        # joiner never leaves lan -> the !lan gate times out -> abort -> host
        # never starts.
        self._clients["sf1"] = FakeClient("sf1", ["main_menu", "lobby", "lobby"])
        self._clients["sf2"] = FakeClient("sf2", ["main_menu", "lan", "lan", "lan"])
        orig_jt = runner.JOIN_TIMEOUT
        runner.JOIN_TIMEOUT = 0.0
        self.addCleanup(setattr, runner, "JOIN_TIMEOUT", orig_jt)
        # the join step's own timeout (20s) drives the !lan poll; zero it via the
        # step's timeout by running with POLL=0 + a lan-only script (it bails when
        # the bounded loop's deadline passes immediately).
        rc = runner.run_plan(RECON_PLAN, {"host": ("sf1", 11), "join": ("sf2", 12)})
        self.assertEqual(rc, 1)
        beh = [e for e in EVENTS if ":behaviour:" in e]
        self.assertIn("sf1:behaviour:host", beh)
        self.assertIn("sf2:behaviour:join", beh)
        self.assertNotIn("sf1:behaviour:start", beh)


class RunBehaviourPollingTest(RunnerHarness):
    def test_run_behaviour_polls_async_job(self) -> None:
        # a track-1 route that returns 202 {job} then a terminal job state.
        events: list[str] = []

        class AsyncClient:
            name = "sfA"

            def post(self, path: str, body: JSON, timeout: float = 90) -> JSON:
                events.append("post")
                return {"job": "j1"}

            def get_json(self, path: str, timeout: float = 90) -> JSON:
                events.append("get")
                return {"state": "done", "outcome": {"ok": True, "reason": "ok"}}

        out = runner.run_behaviour(AsyncClient(), "drive", goal="in_game")
        self.assertTrue(out["ok"])
        self.assertEqual(events, ["post", "get"])


class PlanDataTest(unittest.TestCase):
    def test_get_plan_default_is_game(self) -> None:
        self.assertEqual(get_plan(), GAME_PLAN)
        self.assertEqual(get_plan("game"), GAME_PLAN)
        self.assertEqual(get_plan("recon"), RECON_PLAN)

    def test_unknown_plan_rejected(self) -> None:
        with self.assertRaises(ValueError):
            get_plan("nope")

    def test_game_plan_ends_in_forever_cast(self) -> None:
        beh = [s.behaviour for s in GAME_PLAN]
        self.assertEqual(beh[0], "drive")
        self.assertIn("join", beh)
        self.assertEqual(beh[-1], "cast")
        self.assertIn("forever", str(GAME_PLAN[-1].goal))
        join_step = next(s for s in GAME_PLAN if s.behaviour == "join")
        self.assertEqual(join_step.until, "in_game")

    def test_recon_plan_preserves_order(self) -> None:
        # the load-bearing invariant: the host 'start' step comes AFTER the joiner's
        # 'join' step (and after its !lan gate, which is the join step's own until).
        labels = [s.behaviour for s in RECON_PLAN]
        i_host = labels.index("host")
        i_join = labels.index("join")
        i_start = labels.index("start")
        self.assertLess(i_host, i_join)
        self.assertLess(i_join, i_start)
        join_step = RECON_PLAN[i_join]
        self.assertEqual(join_step.until, "!lan")


if __name__ == "__main__":
    unittest.main()
