#!/usr/bin/env python3
"""IntentBoard tests — the runtime toggle + status overlay on run_routine (Stage 1).

The board is the dashboard-facing surface: `enabled` (the checkboxes, written by the
toggle API) gates dispatch each cycle, and `status`/`meta` (written by the routine)
report each intent live. These tests drive the PURE engine (IntentBoard + run_routine
with a board) with hand-built GameState literals + FAKE injected callables — no
device, no app, no live frame — mirroring tests/test_routine.py.

Covered:
  * seed() shape: every name enabled True, status pending, zeroed meta.
  * the enabled GATE: a board-disabled rule is SKIPPED (status -> 'disabled') and a
    lower rule fires instead; its once/cooldown memory is untouched; re-enabling it
    next cycle resumes it cleanly.
  * status transitions: pending -> active (on dispatch) -> done (once_key latched).
  * a flow that FAILS -> status 'error', once_key NOT marked (re-fires next cycle).
  * a no-once_key recurring rule (send_money-like) is NEVER 'done' — active when it
    fires, pending when its when() is false.
  * meta last_fired/count stamped on each fire.
  * back-compat: run_routine with board=None behaves identically (no status writes,
    full rule list selected).

    .venv/bin/python -m unittest discover -s lib/service/tests
"""
from __future__ import annotations

import asyncio
import os
import sys
import unittest
from collections.abc import Coroutine
from typing import Any

_SVC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SVC not in sys.path:
    sys.path.insert(0, _SVC)

from core.engine.model import GameState, Selection  # noqa: E402
from core.engine.routine import (  # noqa: E402
    IntentBoard,
    RoutineMemory,
    Rule,
    run_routine,
)


def _sel(present: bool = False, is_hero: bool | None = None) -> Selection:
    return {"present": present, "is_hero": is_hero, "name": None,
            "hp_frac": None, "mana_frac": None}


def _twin(tag: str = "in_game", *, present: bool = True) -> GameState:
    return {"tag": tag, "selection": _sel(present), "card": [],
            "lobby": None, "minimap": None, "gold": None, "stop_idle": None,
            "skill_point": None, "hero_present": None, "gold_zero": None}


def _always(_t: GameState, _m: RoutineMemory) -> bool:
    return True


def _never(_t: GameState, _m: RoutineMemory) -> bool:
    return False


def run(coro: Coroutine[Any, Any, Any]) -> Any:
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


class _Recorder:
    """Fake injected callables: records run_flow / enact_react / settle calls. flow_ok
    controls whether run_flow reports success (drives the once_key / error paths)."""
    def __init__(self, flow_ok: bool = True) -> None:
        self.flows: list[tuple[str, str]] = []
        self.reacts: list[str] = []
        self.settles: list[float] = []
        self._flow_ok = flow_ok

    async def run_flow(self, name: str, goal: str) -> bool:
        self.flows.append((name, goal))
        return self._flow_ok

    async def enact_react(self, twin: GameState) -> None:
        self.reacts.append(twin["tag"])

    async def settle(self, seconds: float) -> None:
        self.settles.append(seconds)


class _ToggleRecorder(_Recorder):
    """A _Recorder whose run_flow returns a SCRIPTED ok per call (the next element of
    `oks`, holding the last) — so a test can fail the first flow then succeed a later
    one (drives the sticky-error -> clear-on-success path)."""
    def __init__(self, oks: list[bool]) -> None:
        super().__init__()
        self._oks = oks
        self._n = 0

    async def run_flow(self, name: str, goal: str) -> bool:
        self.flows.append((name, goal))
        ok = self._oks[min(self._n, len(self._oks) - 1)]
        self._n += 1
        return ok


class _Script:
    """A scripted read_twin: yields the given twins in order, holding the last."""
    def __init__(self, twins: list[GameState]) -> None:
        self._twins = twins
        self._i = 0

    async def read(self) -> GameState:
        idx = min(self._i, len(self._twins) - 1)
        self._i += 1
        return self._twins[idx]


class _Clock:
    def __init__(self, t: float = 0.0) -> None:
        self.t = t

    def now(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


class TestSeed(unittest.TestCase):
    def test_seed_shape(self) -> None:
        b = IntentBoard.seed(["share", "pick", "send_money"])
        self.assertEqual(b.enabled, {"share": True, "pick": True, "send_money": True})
        self.assertEqual(b.status,
                         {"share": "pending", "pick": "pending", "send_money": "pending"})
        for name in ("share", "pick", "send_money"):
            self.assertEqual(b.meta[name], {"last_fired": None, "count": 0, "detail": ""})

    def test_is_enabled_defaults_true_for_unseeded(self) -> None:
        b = IntentBoard.seed(["share"])
        self.assertTrue(b.is_enabled("share"))
        self.assertTrue(b.is_enabled("ghost"))    # unseeded -> default on (only DISABLES)

    def test_set_enabled_flips(self) -> None:
        b = IntentBoard.seed(["share"])
        b.set_enabled("share", False)
        self.assertFalse(b.is_enabled("share"))


class TestEnabledGate(unittest.TestCase):
    def test_disabled_rule_skipped_status_disabled_lower_fires(self) -> None:
        # share disabled -> skipped (status disabled); pick (lower) fires instead.
        board = IntentBoard.seed(["share", "pick"])
        board.set_enabled("share", False)
        rec = _Recorder(flow_ok=True)
        rules = [
            Rule("share", "flow", _always, flow=("share", ""), once_key="shared"),
            Rule("pick", "flow", _always, flow=("pick_hero", "frog"), once_key="picked"),
        ]
        script = _Script([_twin(), _twin(tag="main_menu")])
        out = run(run_routine(script.read, rec.run_flow, rec.enact_react, rules, {},
                              settle=rec.settle, board=board, max_cycles=10))
        self.assertEqual(out.fired, ["pick"])           # share never dispatched
        self.assertEqual(board.status["share"], "disabled")
        self.assertEqual(board.status["pick"], "active")
        self.assertEqual(rec.flows, [("pick_hero", "frog")])

    def test_disabled_rule_memory_untouched_then_resumes(self) -> None:
        # a disabled rule's once/cooldown memory must NOT advance — re-enabling next
        # cycle resumes it cleanly (it fires then).
        board = IntentBoard.seed(["share"])
        board.set_enabled("share", False)
        rec = _Recorder(flow_ok=True)
        mem: RoutineMemory = {}
        rules = [Rule("share", "flow", _always, flow=("share", ""), once_key="shared")]

        # cycle1 disabled (skip), cycle2 we re-enable mid-run via a read hook, stop cycle3.
        class _Reenable:
            def __init__(self) -> None:
                self._n = 0

            async def read(self) -> GameState:
                self._n += 1
                if self._n == 2:
                    board.set_enabled("share", True)    # operator flips it on
                if self._n >= 3:
                    return _twin(tag="main_menu")
                return _twin()

        out = run(run_routine(_Reenable().read, rec.run_flow, rec.enact_react, rules, mem,
                              settle=rec.settle, board=board, max_cycles=10))
        self.assertEqual(out.fired, ["share"])          # only after re-enable
        self.assertEqual(rec.flows, [("share", "")])
        self.assertTrue(mem["shared"])                  # marked done only on the real fire


class TestStatusTransitions(unittest.TestCase):
    def test_pending_active_done(self) -> None:
        # cycle1 share fires (active, then its once_key latches) -> cycle2 share is
        # done (skipped), pick fires.
        board = IntentBoard.seed(["share", "pick"])
        rec = _Recorder(flow_ok=True)
        mem: RoutineMemory = {}
        rules = [
            Rule("share", "flow", _always, flow=("share", ""), once_key="shared"),
            Rule("pick", "flow", _always, flow=("pick_hero", "frog"), once_key="picked"),
        ]
        script = _Script([_twin(), _twin(), _twin(tag="main_menu")])
        out = run(run_routine(script.read, rec.run_flow, rec.enact_react, rules, mem,
                              settle=rec.settle, board=board, max_cycles=10))
        self.assertEqual(out.fired, ["share", "pick"])
        # final board: share done (latched), pick active (just fired this last cycle).
        self.assertEqual(board.status["share"], "done")
        self.assertEqual(board.status["pick"], "active")
        self.assertTrue(mem["shared"])
        self.assertTrue(mem["picked"])

    def test_done_from_latched_memory_without_dispatch(self) -> None:
        # RESUME case: once_key pre-latched in memory (e.g. an sf-reload mid-game) ->
        # the rule reads 'done' though it never dispatched this run.
        board = IntentBoard.seed(["share", "pick"])
        rec = _Recorder(flow_ok=True)
        mem: RoutineMemory = {"shared": True}           # already shared (latched)
        rules = [
            Rule("share", "flow", _always, flow=("share", ""), once_key="shared"),
            Rule("pick", "flow", _always, flow=("pick_hero", "frog"), once_key="picked"),
        ]
        script = _Script([_twin(), _twin(tag="main_menu")])
        out = run(run_routine(script.read, rec.run_flow, rec.enact_react, rules, mem,
                              settle=rec.settle, board=board, max_cycles=10))
        self.assertEqual(out.fired, ["pick"])           # share never fired
        self.assertEqual(board.status["share"], "done")  # but reads done (memory)
        self.assertEqual(rec.flows, [("pick_hero", "frog")])

    def test_failed_flow_status_error_not_done(self) -> None:
        # a flow run that returns not-ok -> status 'error', once_key NOT marked,
        # re-fires next cycle.
        board = IntentBoard.seed(["share"])
        rec = _Recorder(flow_ok=False)
        mem: RoutineMemory = {}
        rules = [Rule("share", "flow", _always, flow=("share", ""), once_key="shared")]
        script = _Script([_twin(), _twin(), _twin(tag="main_menu")])
        out = run(run_routine(script.read, rec.run_flow, rec.enact_react, rules, mem,
                              settle=rec.settle, board=board, max_cycles=10))
        self.assertEqual(out.fired, ["share", "share"])  # re-fired (never marked done)
        self.assertEqual(board.status["share"], "error")
        self.assertNotIn("shared", mem)

    def test_pending_when_when_false(self) -> None:
        # an enabled rule whose when() is False stays 'pending' (never active/done).
        board = IntentBoard.seed(["share"])
        rec = _Recorder()
        rules = [Rule("share", "flow", _never, flow=("share", ""), once_key="shared")]
        script = _Script([_twin(), _twin(tag="main_menu")])
        out = run(run_routine(script.read, rec.run_flow, rec.enact_react, rules, {},
                              settle=rec.settle, board=board, max_cycles=10))
        self.assertEqual(out.fired, [])
        self.assertEqual(board.status["share"], "pending")

    def test_error_is_sticky_until_next_dispatch(self) -> None:
        # a flow fails (status error) on cycle1; on cycle2 the rule's when() is now
        # False (gold drained / hero appeared) so it does NOT dispatch — the 'error'
        # must SURVIVE (not flicker to 'pending' before any re-attempt). Then on a
        # SUCCESSFUL dispatch the status clears to active.
        calls: list[int] = []

        def gate(_t: GameState, _m: RoutineMemory) -> bool:
            calls.append(1)
            return len(calls) != 2          # fire cycle1 + cycle3, NOT cycle2

        board = IntentBoard.seed(["send_money"])
        # flips ok after the first (failed) fire so cycle3 succeeds.
        rec = _ToggleRecorder([False, True])
        rules = [Rule("send_money", "flow", gate, flow=("send_resource", "gold"))]
        script = _Script([_twin(), _twin(), _twin(), _twin(tag="main_menu")])
        out = run(run_routine(script.read, rec.run_flow, rec.enact_react, rules, {},
                              settle=rec.settle, board=board, max_cycles=10))
        self.assertEqual(out.fired, ["send_money", "send_money"])  # cycle1 + cycle3
        # cycle2 did NOT dispatch but the prior error stayed sticky; cycle3 succeeded
        # -> mark_fired overwrote it to active (flow-ok never re-writes error).
        self.assertEqual(board.status["send_money"], "active")


class TestRecurringIntent(unittest.TestCase):
    """send_money is a no-once_key COOLDOWN rule — NEVER 'done', only active/pending."""
    def test_recurring_active_then_pending_never_done(self) -> None:
        clk = _Clock(100.0)
        board = IntentBoard.seed(["send_money"])
        rec = _Recorder(flow_ok=True)
        mem: RoutineMemory = {}
        rules = [Rule("send_money", "flow", _always,
                      flow=("send_resource", "gold 3 20"), cooldown_secs=60.0)]
        # cycle1 fires (active, stamps cooldown@100); cycle2 still cooling -> pending.
        script = _Script([_twin(), _twin(), _twin(tag="main_menu")])
        out = run(run_routine(script.read, rec.run_flow, rec.enact_react, rules, mem,
                              settle=rec.settle, board=board, max_cycles=10, now=clk.now))
        self.assertEqual(out.fired, ["send_money"])
        # cooling down on cycle2 -> select skips it -> _board_refresh wrote pending.
        self.assertEqual(board.status["send_money"], "pending")
        self.assertNotEqual(board.status["send_money"], "done")  # no once_key -> never done
        self.assertEqual(board.meta["send_money"]["count"], 1)
        self.assertEqual(board.meta["send_money"]["last_fired"], 100.0)


class TestMeta(unittest.TestCase):
    def test_last_fired_and_count_stamped(self) -> None:
        clk = _Clock(7.0)
        board = IntentBoard.seed(["share"])
        rec = _Recorder(flow_ok=True)
        # a recurring rule (no once_key) so it fires every cycle -> count climbs.
        rules = [Rule("share", "flow", _always, flow=("share", ""))]
        script = _Script([_twin(), _twin(), _twin(tag="main_menu")])
        run(run_routine(script.read, rec.run_flow, rec.enact_react, rules, {},
                        settle=rec.settle, board=board, max_cycles=10, now=clk.now))
        self.assertEqual(board.meta["share"]["count"], 2)        # fired twice
        self.assertEqual(board.meta["share"]["last_fired"], 7.0)


class TestBackCompatBoardNone(unittest.TestCase):
    """board=None (the default) leaves the loop identical to the pre-board behaviour:
    no status writes, the full rule list selected."""
    def test_no_board_selects_full_list_and_fires(self) -> None:
        rec = _Recorder(flow_ok=True)
        mem: RoutineMemory = {}
        rules = [
            Rule("share", "flow", _always, flow=("share", ""), once_key="shared"),
            Rule("pick", "flow", _always, flow=("pick_hero", "frog"), once_key="picked"),
        ]
        script = _Script([_twin(), _twin(), _twin(tag="main_menu")])
        out = run(run_routine(script.read, rec.run_flow, rec.enact_react, rules, mem,
                              settle=rec.settle, max_cycles=10))    # no board
        self.assertEqual(out.fired, ["share", "pick"])
        self.assertTrue(mem["shared"])
        self.assertTrue(mem["picked"])


if __name__ == "__main__":
    unittest.main()
