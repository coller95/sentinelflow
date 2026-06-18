#!/usr/bin/env python3
"""Unit tests for the cross-instance recon orchestrator (Phase B).

Runs with NO live game: orchestrate.recon is plain synchronous and owns no
devices — it only sequences HTTP to two per-instance services. We inject a
FakeClient (via the module's make_client factory) and stub `sf up` so the whole
flow runs offline, then assert the call ORDER:

  up both -> host->lobby behaviour -> joiner->join behaviour ->
  (joiner confirmed left lan) -> host start behaviour -> poll both in_game.

The load-bearing assertion is that the host's `start` behaviour is sequenced
AFTER the joiner has joined (the no-race ordering recon.sh guarantees).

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

from apps.wc3 import orchestrate  # noqa: E402
from core.sfctl import JSON  # noqa: E402

# A global, time-ordered transcript of every cross-instance event, so a single
# list captures the interleaving of the two instances (the thing under test).
EVENTS: list[str] = []


class FakeClient:
    """Stand-in for sfctl.InstanceClient: structurally satisfies orchestrate's
    Client protocol (name + get_json/post). It serves a SCRIPTED phase sequence
    per instance and records every behaviour POST + phase read into EVENTS.

    `phases` is the list of phase labels returned by successive /phase reads
    (the last is held once exhausted), so wait_tag loops terminate."""

    def __init__(self, name: str, phases: list[str]) -> None:
        self.name = name
        self._phases = phases
        self._i = 0

    def _next_phase(self) -> str:
        p = self._phases[min(self._i, len(self._phases) - 1)]
        self._i += 1
        return p

    def get_json(self, path: str, timeout: float = 90) -> JSON:
        if path == "/phase":
            p = self._next_phase()
            EVENTS.append(f"{self.name}:phase->{p}")
            return {"phase": p, "score": 0.99}
        raise AssertionError(f"unexpected GET {path}")

    def post(self, path: str, body: JSON, timeout: float = 90) -> JSON:
        assert path == "/behaviour", f"unexpected POST {path}"
        name = body["name"]
        EVENTS.append(f"{self.name}:behaviour:{name}")
        # synchronous-completion contract: the Outcome is the body.
        return {"ok": True, "goal": body.get("goal", ""), "reason": "test"}


class ReconSequencingTest(unittest.TestCase):
    def setUp(self) -> None:
        EVENTS.clear()
        self._up_calls: list[tuple[str, int]] = []

        # phase scripts chosen so each wait_tag in recon resolves on the FIRST
        # poll (no real sleeping needed beyond POLL, which we zero out below):
        #   host: main_menu (boot) -> lobby (after host behaviour) -> in_game
        #   join: main_menu (boot) -> in_game (left lan -> in_game) ...
        host = FakeClient("sf1", ["main_menu", "lobby", "lobby", "in_game"])
        join = FakeClient("sf2", ["main_menu", "in_game", "in_game"])
        self._clients = {"sf1": host, "sf2": join}

        def fake_make_client(name: str) -> orchestrate.Client:
            return self._clients[name]

        def fake_sh_up(name: str, octet: int) -> None:
            self._up_calls.append((name, octet))
            EVENTS.append(f"{name}:up")

        self._orig_make: Callable[[str], orchestrate.Client] = orchestrate.make_client
        self._orig_up: Callable[[str, int], None] = orchestrate.sh_up
        self._orig_poll: float = orchestrate.POLL
        orchestrate.make_client = fake_make_client
        orchestrate.sh_up = fake_sh_up
        orchestrate.POLL = 0.0                      # don't actually sleep between polls

    def tearDown(self) -> None:
        orchestrate.make_client = self._orig_make
        orchestrate.sh_up = self._orig_up
        orchestrate.POLL = self._orig_poll

    def test_recon_succeeds_and_sequences_correctly(self) -> None:
        rc = orchestrate.recon("sf1", 11, "sf2", 12)
        self.assertEqual(rc, 0)

        # both instances were brought up (infra), in order.
        self.assertEqual(self._up_calls, [("sf1", 11), ("sf2", 12)])

        beh = [e for e in EVENTS if ":behaviour:" in e]
        # the recon order: host->lobby, then the joiner is driven to the LAN
        # screen before the join behaviour, then the host starts (no-race).
        self.assertEqual(beh, [
            "sf1:behaviour:host",
            "sf2:behaviour:drive",
            "sf2:behaviour:join",
            "sf1:behaviour:start",
        ])

    def test_host_start_waits_for_joiner(self) -> None:
        orchestrate.recon("sf1", 11, "sf2", 12)

        i_up_host = EVENTS.index("sf1:up")
        i_up_join = EVENTS.index("sf2:up")
        i_host = EVENTS.index("sf1:behaviour:host")
        i_join = EVENTS.index("sf2:behaviour:join")
        i_start = EVENTS.index("sf1:behaviour:start")

        # up precedes everything; host drives to lobby before joiner joins;
        # the joiner's join precedes the host's start (the no-race ordering).
        self.assertLess(i_up_host, i_host)
        self.assertLess(i_up_join, i_join)
        self.assertLess(i_host, i_join)
        self.assertLess(i_join, i_start)

        # and the joiner is CONFIRMED off the lan screen (a phase read on sf2)
        # between its join behaviour and the host's start.
        join_phase_after = [
            k for k, e in enumerate(EVENTS)
            if e.startswith("sf2:phase->") and i_join < k < i_start
        ]
        self.assertTrue(join_phase_after,
                        "joiner phase must be polled after join, before host start")

    def test_join_failure_skips_start_and_fails(self) -> None:
        # joiner that never leaves lan -> recon must NOT start the host, returns 1.
        self._clients["sf2"] = FakeClient("sf2", ["main_menu", "lan", "lan"])
        # POLL=0 makes wait_tag a tight loop; cap JOIN_TIMEOUT so it bails fast.
        orig_jt = orchestrate.JOIN_TIMEOUT
        orchestrate.JOIN_TIMEOUT = 0.0
        self.addCleanup(setattr, orchestrate, "JOIN_TIMEOUT", orig_jt)

        rc = orchestrate.recon("sf1", 11, "sf2", 12)
        self.assertEqual(rc, 1)

        beh = [e for e in EVENTS if ":behaviour:" in e]
        self.assertIn("sf1:behaviour:host", beh)
        self.assertIn("sf2:behaviour:join", beh)
        self.assertNotIn("sf1:behaviour:start", beh)

    def test_run_behaviour_polls_async_job(self) -> None:
        # a track-1 route that returns 202 {job} then a terminal job state:
        events: list[str] = []

        class AsyncClient:
            name = "sfA"

            def post(self, path: str, body: JSON, timeout: float = 90) -> JSON:
                events.append("post")
                return {"job": "j1"}

            def get_json(self, path: str, timeout: float = 90) -> JSON:
                events.append("get")
                return {"state": "done", "outcome": {"ok": True, "reason": "ok"}}

        orchestrate.POLL = 0.0
        out = orchestrate.run_behaviour(AsyncClient(), "drive", goal="in_game")
        self.assertTrue(out["ok"])
        self.assertEqual(events, ["post", "get"])


if __name__ == "__main__":
    unittest.main()
