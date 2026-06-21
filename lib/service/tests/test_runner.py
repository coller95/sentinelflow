#!/usr/bin/env python3
"""Unit tests for the generic Plan + Runner (core/runner.py) + the WC3 plan data
(apps/wc3/plans.py). No live game: the runner is a plain synchronous CLIENT of the
per-instance services. We inject FakeClients (via runner.make_client) and zero the
poll, then assert: steps run in order and gate on phase; a required behaviour
failure aborts; RECON_PLAN sequences host-start AFTER the joiner's join + !lan gate;
a down instance is tolerated where the step is optional; and the plan-data invariants
(unknown raises, GAME ends by handing off to the routine, RECON preserves order).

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

from apps.wc3.plans import GAME_PLAN, PLAY_PLAN, RECON_PLAN, get_plan  # noqa: E402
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
        # GAME_PLAN: drive (gate lan) -> join (gate in_game) -> routine. The routine
        # now OWNS the opening (share/pick/upskill/react as in-game rules), so the
        # plan's terminal step is a single `routine` behaviour, not the old
        # share/pick/learn/cast Step chain.
        self._clients["sf1"] = FakeClient("sf1", ["main_menu", "lan", "in_game"])
        rc = runner.run_plan(GAME_PLAN, {"self": ("sf1", 0)})
        self.assertEqual(rc, 0)
        beh = [e.split(":", 2)[2] for e in EVENTS if ":behaviour:" in e]
        self.assertEqual(beh, ["drive", "join", "routine"])
        # the join behaviour only fires after a phase read confirmed lan (the gate).
        i_join = next(i for i, e in enumerate(EVENTS) if e.endswith(":behaviour:join"))
        self.assertTrue(any(e.startswith("sf1:phase->") for e in EVENTS[:i_join]))

    def test_required_behaviour_failure_aborts(self) -> None:
        # join fails -> abort; the terminal routine step never runs.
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

    def test_play_boots_both_reaches_in_game_then_routine(self) -> None:
        # PLAY_PLAN = the autonomous offline self-host: RECON_PLAN's boot/host/join/
        # start (both -> in_game) PLUS a terminal `routine` on the HOST. It must boot
        # both, reach in_game on both, then hand the host off to the routine. The
        # joiner is the filler opponent (no joiner routine in the plan).
        # host: main_menu -> lobby -> lobby -> in_game (load) -> in_game (routine gate-free).
        self._clients["sf1"] = FakeClient(
            "sf1", ["main_menu", "lobby", "lobby", "in_game", "in_game"])
        self._clients["sf2"] = FakeClient("sf2", ["main_menu", "lan", "in_game", "in_game"])
        rc = runner.run_plan(PLAY_PLAN, {"host": ("sf1", 11), "join": ("sf2", 12)})
        self.assertEqual(rc, 0)
        self.assertEqual(self._up_calls, [("sf1", 11), ("sf2", 12)])  # both booted
        beh = [e for e in EVENTS if ":behaviour:" in e]
        self.assertEqual(beh, [
            "sf1:behaviour:host",
            "sf2:behaviour:drive",
            "sf2:behaviour:join",
            "sf1:behaviour:start",
            "sf1:behaviour:routine",   # terminal play, on the HOST only
        ])
        # the routine fires only after the host reached in_game (the 'host loads' gate).
        i_routine = EVENTS.index("sf1:behaviour:routine")
        self.assertTrue(any(e == "sf1:phase->in_game" for e in EVENTS[:i_routine]),
                        "host routine must run after the host loads in_game")
        # the joiner is a FILLER OPPONENT — no routine on it inside the plan.
        self.assertNotIn("sf2:behaviour:routine", beh)

    def test_join_failure_skips_start(self) -> None:
        # joiner never leaves lan -> the !lan gate times out -> abort -> host
        # never starts. The join step's own timeout drives the !lan poll; the plan
        # now sets it to 120s (bounce-until-host), so for the test we replace the
        # join step with a zero-timeout copy — the bounded loop bails immediately.
        self._clients["sf1"] = FakeClient("sf1", ["main_menu", "lobby", "lobby"])
        self._clients["sf2"] = FakeClient("sf2", ["main_menu", "lan", "lan", "lan"])
        from dataclasses import replace
        plan = [replace(s, timeout=0.0) if s.behaviour == "join" else s
                for s in RECON_PLAN]
        rc = runner.run_plan(plan, {"host": ("sf1", 11), "join": ("sf2", 12)})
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

    def test_run_behaviour_poll_timeout_is_graceful(self) -> None:
        # P6: a never-returning in-service behaviour (the effectively-infinite join)
        # makes the long-poll GET time out at the socket level. urllib raises
        # TimeoutError (== socket.timeout) — run_behaviour MUST NOT propagate it; it
        # keeps polling within the deadline and, when the deadline passes, returns a
        # graceful Outcome (ok:False, "timed out"), not a crash.
        calls: list[str] = []

        class TimingOutClient:
            name = "sfT"

            def post(self, path: str, body: JSON, timeout: float = 90) -> JSON:
                return {"job": "j1"}

            def get_json(self, path: str, timeout: float = 90) -> JSON:
                calls.append("get")
                raise TimeoutError("read timed out")  # what urllib raises on a socket timeout

        runner.POLL = 0.0
        # a tiny overall timeout so the deadline passes after a couple of polls.
        out = runner.run_behaviour(TimingOutClient(), "join", timeout=0.01)
        self.assertFalse(out["ok"])
        self.assertIn("timed out", str(out.get("reason", "")))
        self.assertTrue(calls, "must have polled at least once before the deadline")

    def test_run_behaviour_post_timeout_is_graceful(self) -> None:
        # the POST only KICKS the saga (fast 202); a POST socket timeout is a real
        # start failure -> graceful ok:False, never a propagated TimeoutError.
        class PostTimeoutClient:
            name = "sfP"

            def post(self, path: str, body: JSON, timeout: float = 90) -> JSON:
                raise TimeoutError("connect timed out")

            def get_json(self, path: str, timeout: float = 90) -> JSON:
                raise AssertionError("get must not run after a POST timeout")

        out = runner.run_behaviour(PostTimeoutClient(), "join", timeout=5)
        self.assertFalse(out["ok"])
        self.assertIn("POST timed out", str(out.get("reason", "")))

    def test_run_behaviour_non_timeout_error_propagates(self) -> None:
        # a NON-timeout error (e.g. a programming bug) must still propagate — the
        # resilience is scoped to timeout/connection errors only.
        class BoomClient:
            name = "sfB"

            def post(self, path: str, body: JSON, timeout: float = 90) -> JSON:
                return {"job": "j1"}

            def get_json(self, path: str, timeout: float = 90) -> JSON:
                raise ValueError("boom")

        runner.POLL = 0.0
        with self.assertRaises(ValueError):
            runner.run_behaviour(BoomClient(), "join", timeout=5)

    def test_run_plan_does_not_crash_on_poll_timeout(self) -> None:
        # the end-to-end P6 contract: a behaviour whose long-poll GET times out at the
        # socket level (the now-infinite join) must NOT propagate a TimeoutError up
        # through run_plan and crash the orchestrator. run_behaviour returns a graceful
        # ok:False ("timed out") and run_plan returns a normal int exit code (1, the
        # required-step abort) — a clean, gated exit, never an uncaught exception.
        timeouts = {"n": 0}

        class GraceClient:
            name = "sf1"

            def post(self, path: str, body: JSON, timeout: float = 90) -> JSON:
                return {"job": "j1"}

            def get_json(self, path: str, timeout: float = 90) -> JSON:
                if path.startswith("/behaviour"):
                    timeouts["n"] += 1
                    raise TimeoutError("read timed out")  # the long-poll socket timeout
                assert path == "/phase"
                return {"phase": "lan", "score": 0.99}

        self._clients["sf1"] = GraceClient()  # type: ignore[assignment]
        runner.POLL = 0.0
        plan = [Step("join", behaviour="join", until="in_game", timeout=0.01)]
        rc = runner.run_plan(plan, {"self": ("sf1", 0)})  # MUST NOT raise
        self.assertEqual(rc, 1)  # graceful required-step abort, not a crash
        self.assertTrue(timeouts["n"], "the behaviour poll must have timed out")


class PlanDataTest(unittest.TestCase):
    def test_get_plan_default_is_game(self) -> None:
        self.assertEqual(get_plan(), GAME_PLAN)
        self.assertEqual(get_plan("game"), GAME_PLAN)
        self.assertEqual(get_plan("recon"), RECON_PLAN)
        self.assertEqual(get_plan("play"), PLAY_PLAN)

    def test_play_plan_is_recon_plus_terminal_routine(self) -> None:
        # PLAY_PLAN is RECON_PLAN verbatim (preserving its no-race ordering) with one
        # terminal `routine` step appended on the HOST. It boots both, reaches in_game
        # on both (recon's tail), and ends in the in-game routine.
        self.assertEqual(PLAY_PLAN[:len(RECON_PLAN)], RECON_PLAN)  # recon, verbatim
        boots = [s.target for s in PLAY_PLAN if s.boot]
        self.assertEqual(boots, ["host", "join"])                 # boots BOTH
        gates = [s.until for s in PLAY_PLAN if s.until == "in_game"]
        self.assertGreaterEqual(len(gates), 2)                    # both load in_game
        last = PLAY_PLAN[-1]                                       # ends in the routine
        self.assertEqual(last.behaviour, "routine")
        self.assertEqual(last.goal, "frog")
        self.assertEqual(last.target, "host")                     # host plays; join is filler
        self.assertEqual(last.timeout, 86_400)                    # a whole game

    def test_unknown_plan_rejected(self) -> None:
        with self.assertRaises(ValueError):
            get_plan("nope")

    def test_game_plan_ends_in_routine(self) -> None:
        # GAME_PLAN now ends by handing off to the in-game ROUTINE (which owns
        # share/pick/upskill/react), not the old forever-cast Step.
        beh = [s.behaviour for s in GAME_PLAN]
        self.assertEqual(beh[0], "drive")
        self.assertIn("join", beh)
        self.assertEqual(beh[-1], "routine")
        self.assertEqual(GAME_PLAN[-1].goal, "frog")     # the hero the routine plays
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
