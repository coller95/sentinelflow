#!/usr/bin/env python3
"""routine tests — the PURE rule engine + the deviceless orchestrator loop.

select_rule is PURE: hand-built GameState literals (incl. the new gold/stop_idle
fields) + Rule lists drive it, no device / app / live frame. Covers priority order
(first fireable wins), a once_key rule spent after memory[once_key], condition
gating (a False `when` is skipped), and None when nothing fires.

run_routine is exercised with FAKE injected callables (a scripted read_twin, a
recording run_flow + enact_react, a no-op settle): the dispatch sequence, a flow
rule marking its once_key done, and a stop_tag ending the loop.

Driven entirely through PUBLIC APIs (select_rule / run_routine / Rule / GameState
literals) — no module-private names, mirroring tests/test_twin.py.

    .venv/bin/python -m unittest discover -s lib/service/tests
"""
from __future__ import annotations

import asyncio
import os
import sys
import unittest
from collections.abc import Coroutine
from typing import Any

# package root = lib/service (so `core.*` resolves).
_SVC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SVC not in sys.path:
    sys.path.insert(0, _SVC)

from core.engine.model import GameState, Selection  # noqa: E402
from core.engine.routine import (  # noqa: E402
    RoutineMemory,
    Rule,
    RuleSpec,
    apply_toggles,
    compile_ruleset,
    run_routine,
    select_rule,
)


def _sel(present: bool = False, is_hero: bool | None = None) -> Selection:
    return {"present": present, "is_hero": is_hero, "name": None,
            "hp_frac": None, "mana_frac": None}


def _twin(tag: str = "in_game", *, present: bool = True, is_hero: bool | None = True,
          gold: int | None = None, stop_idle: bool | None = None,
          skill_point: bool | None = None,
          hero_present: bool | None = None,
          gold_zero: bool | None = None) -> GameState:
    """A minimal GameState literal for routine predicates (the card/minimap aren't
    read by these rules, so empty/None is fine). Includes gold/stop_idle/skill_point/
    hero_present/gold_zero."""
    return {"tag": tag, "selection": _sel(present, is_hero), "card": [],
            "lobby": None, "minimap": None, "gold": gold, "stop_idle": stop_idle,
            "skill_point": skill_point, "hero_present": hero_present,
            "gold_zero": gold_zero}


# ---- a few app-style `when` closures (the app supplies these in real use) ----
def _in_game(twin: GameState, _m: RoutineMemory) -> bool:
    return twin["tag"] == "in_game"


def _no_hero(twin: GameState, _m: RoutineMemory) -> bool:
    return not twin["selection"]["present"]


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


class TestSelectRule(unittest.TestCase):
    def test_priority_first_fireable_wins(self) -> None:
        # both fire; the EARLIER rule in the list is chosen.
        r1 = Rule("pick", "flow", _no_hero, flow=("pick", "in_game"))
        r2 = Rule("react", "react", _in_game)
        # no hero selected -> both _no_hero and _in_game are True; r1 (earlier) wins.
        chosen = select_rule(_twin(present=False), [r1, r2], {})
        self.assertIsNotNone(chosen)
        assert chosen is not None
        self.assertEqual(chosen.name, "pick")

    def test_condition_gating_skips_false_when(self) -> None:
        # r1's when() is False this frame -> skipped; r2 fires.
        r1 = Rule("pick", "flow", _no_hero, flow=("pick", "in_game"))
        r2 = Rule("react", "react", _in_game)
        chosen = select_rule(_twin(present=True), [r1, r2], {})  # hero present
        self.assertIsNotNone(chosen)
        assert chosen is not None
        self.assertEqual(chosen.name, "react")

    def test_once_key_skipped_after_done(self) -> None:
        r1 = Rule("pick", "flow", _always, flow=("pick", "in_game"), once_key="picked")
        r2 = Rule("react", "react", _always)
        # not yet done -> r1 wins.
        self.assertEqual(select_rule(_twin(), [r1, r2], {}).name, "pick")  # type: ignore[union-attr]
        # memory marks it done -> r1 is spent, r2 wins.
        mem: RoutineMemory = {"picked": True}
        chosen = select_rule(_twin(), [r1, r2], mem)
        self.assertIsNotNone(chosen)
        assert chosen is not None
        self.assertEqual(chosen.name, "react")

    def test_none_when_nothing_fires(self) -> None:
        r1 = Rule("a", "react", _never)
        r2 = Rule("b", "react", _never)
        self.assertIsNone(select_rule(_twin(), [r1, r2], {}))

    def test_gold_and_stop_idle_fields_drive_a_predicate(self) -> None:
        # a predicate over the NEW fields: fire only when idle AND gold known & high.
        def _rich_idle(t: GameState, _m: RoutineMemory) -> bool:
            g = t["gold"]
            return t["stop_idle"] is True and g is not None and g >= 500

        r = Rule("spend", "flow", _rich_idle, flow=("spend", "in_game"))
        self.assertIsNone(select_rule(_twin(gold=None, stop_idle=True), [r], {}))
        self.assertIsNone(select_rule(_twin(gold=600, stop_idle=False), [r], {}))
        chosen = select_rule(_twin(gold=600, stop_idle=True), [r], {})
        self.assertIsNotNone(chosen)
        assert chosen is not None
        self.assertEqual(chosen.name, "spend")


class _Clock:
    """A fake monotonic clock: now() returns the current value; advance() bumps it.
    Lets cooldown tests drive wall time deterministically — no real sleeping."""
    def __init__(self, t: float = 0.0) -> None:
        self.t = t

    def now(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


class TestCooldown(unittest.TestCase):
    """The PERIODIC cooldown primitive: a cooldown_secs rule fires, then is skipped
    until cooldown_secs elapses (per the injected clock), then fires again. PURE in
    select_rule (gating) + stamped in run_routine (after a successful flow)."""

    def test_select_first_fire_eligible_then_gated_then_reeligible(self) -> None:
        clk = _Clock(100.0)
        r = Rule("drain", "flow", _always, flow=("drain", "in_game"), cooldown_secs=5.0)
        mem: RoutineMemory = {}
        # first fire: no stamp yet -> eligible immediately.
        self.assertEqual(select_rule(_twin(), [r], mem, now=clk.now).name, "drain")  # type: ignore[union-attr]
        # stamp the fire by hand (what run_routine does) at t=100.
        mem["__cooldown__:drain"] = clk.now()
        # 3s later: still within the 5s window -> gated (None).
        clk.advance(3.0)
        self.assertIsNone(select_rule(_twin(), [r], mem, now=clk.now))
        # 5s total elapsed: window passed -> eligible again.
        clk.advance(2.0)
        self.assertEqual(select_rule(_twin(), [r], mem, now=clk.now).name, "drain")  # type: ignore[union-attr]

    def test_cooldown_zero_always_elapsed(self) -> None:
        clk = _Clock(0.0)
        r = Rule("d", "flow", _always, flow=("d", "in_game"), cooldown_secs=0.0)
        # a fresh stamp at t=0 must NOT gate (cooldown <= 0 -> always elapsed).
        mem: RoutineMemory = {"__cooldown__:d": 0.0}
        self.assertEqual(select_rule(_twin(), [r], mem, now=clk.now).name, "d")  # type: ignore[union-attr]

    def test_run_routine_stamps_cooldown_after_success(self) -> None:
        # the loop stamps now() under the cooldown key after a SUCCESSFUL flow, so
        # the same rule is gated on the next cycle (within the window) -> idle settle.
        clk = _Clock(50.0)
        rec = _Recorder(flow_ok=True)
        mem: RoutineMemory = {}
        rules = [Rule("drain", "flow", _always, flow=("drain", "in_game"),
                      cooldown_secs=30.0)]
        script = _Script([_twin(), _twin(), _twin(tag="main_menu")])
        out = run(run_routine(
            script.read, rec.run_flow, rec.enact_react, rules, mem,
            settle=rec.settle, idle_settle=9.0, max_cycles=10, now=clk.now))
        self.assertEqual(out.ended_reason, "stopped")
        # cycle1 fired drain (stamped at t=50); cycle2 still cooling -> idle settle.
        self.assertEqual(out.fired, ["drain"])
        self.assertEqual(rec.flows, [("drain", "in_game")])
        self.assertEqual(mem["__cooldown__:drain"], 50.0)
        self.assertIn(9.0, rec.settles)            # cycle2 idled (rule cooling down)

    def test_run_routine_failed_flow_does_not_stamp_cooldown(self) -> None:
        # a FAILED flow must not stamp the cooldown -> the rule re-fires next cycle.
        clk = _Clock(0.0)
        rec = _Recorder(flow_ok=False)
        mem: RoutineMemory = {}
        rules = [Rule("drain", "flow", _always, flow=("drain", "in_game"),
                      cooldown_secs=30.0)]
        script = _Script([_twin(), _twin(), _twin(tag="main_menu")])
        out = run(run_routine(
            script.read, rec.run_flow, rec.enact_react, rules, mem,
            settle=rec.settle, max_cycles=10, now=clk.now))
        self.assertEqual(out.ended_reason, "stopped")
        self.assertEqual(out.fired, ["drain", "drain"])   # re-fired (never stamped)
        self.assertNotIn("__cooldown__:drain", mem)

    def test_cooldown_re_fires_across_cycles_when_clock_advances(self) -> None:
        # drive the loop's clock so the cooldown elapses between cycles -> re-fires.
        clk = _Clock(0.0)
        rec = _Recorder(flow_ok=True)
        mem: RoutineMemory = {}
        rules = [Rule("drain", "flow", _always, flow=("drain", "in_game"),
                      cooldown_secs=5.0)]

        # a read_twin that advances the clock past the cooldown each call.
        class _Ticking:
            def __init__(self) -> None:
                self._n = 0

            async def read(self) -> GameState:
                self._n += 1
                if self._n >= 4:
                    return _twin(tag="main_menu")
                clk.advance(10.0)     # > cooldown -> re-eligible each cycle
                return _twin()

        out = run(run_routine(
            _Ticking().read, rec.run_flow, rec.enact_react, rules, mem,
            settle=rec.settle, max_cycles=10, now=clk.now))
        self.assertEqual(out.ended_reason, "stopped")
        self.assertEqual(out.fired, ["drain", "drain", "drain"])  # fired each cycle


class _Recorder:
    """Fake injected callables: records run_flow / enact_react / settle calls."""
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


class _Script:
    """A scripted read_twin: yields the given twins in order, holding the last."""
    def __init__(self, twins: list[GameState]) -> None:
        self._twins = twins
        self._i = 0

    async def read(self) -> GameState:
        idx = min(self._i, len(self._twins) - 1)
        self._i += 1
        return self._twins[idx]


class TestRunRoutine(unittest.TestCase):
    def test_dispatch_sequence_and_once_done_then_stop(self) -> None:
        # cycle 1: no hero -> the once pick flow fires (success -> marks done).
        # cycle 2: hero up -> the react rule fires (pick is now spent).
        # cycle 3: main_menu (a stop_tag) -> the loop ends.
        rec = _Recorder(flow_ok=True)
        mem: RoutineMemory = {}
        rules = [
            Rule("pick", "flow", _no_hero, flow=("pick", "in_game"), once_key="picked"),
            Rule("react", "react", _in_game),
        ]
        script = _Script([
            _twin(present=False),          # -> pick (flow)
            _twin(present=True),           # -> react
            _twin(tag="main_menu"),        # -> stop
        ])
        out = run(run_routine(
            script.read, rec.run_flow, rec.enact_react, rules, mem,
            settle=rec.settle, max_cycles=10))
        self.assertEqual(out.ended_reason, "stopped")
        self.assertEqual(out.tag, "main_menu")
        self.assertEqual(out.fired, ["pick", "react"])
        self.assertEqual(rec.flows, [("pick", "in_game")])
        self.assertEqual(rec.reacts, ["in_game"])
        self.assertTrue(mem["picked"])     # the flow's once_key was marked done

    def test_failed_flow_does_not_mark_once_done(self) -> None:
        # a flow that FAILS must NOT spend its once_key -> it re-fires next cycle.
        rec = _Recorder(flow_ok=False)
        mem: RoutineMemory = {}
        rules = [Rule("pick", "flow", _always, flow=("pick", "in_game"), once_key="picked")]
        script = _Script([_twin(), _twin(), _twin(tag="defeat")])
        out = run(run_routine(
            script.read, rec.run_flow, rec.enact_react, rules, mem,
            settle=rec.settle, max_cycles=10))
        self.assertEqual(out.ended_reason, "stopped")
        self.assertEqual(rec.flows, [("pick", "in_game"), ("pick", "in_game")])
        self.assertNotIn("picked", mem)    # never marked done (each run failed)

    def test_wait_tag_settles_without_dispatch(self) -> None:
        rec = _Recorder()
        rules = [Rule("react", "react", _always)]
        script = _Script([_twin(tag="loading"), _twin(tag="unknown"),
                          _twin(tag="main_menu")])
        out = run(run_routine(
            script.read, rec.run_flow, rec.enact_react, rules, {},
            settle=rec.settle, wait_settle=0.5, max_cycles=10))
        self.assertEqual(out.ended_reason, "stopped")
        self.assertEqual(rec.reacts, [])           # never dispatched on a wait tag
        self.assertEqual(rec.flows, [])
        self.assertEqual(rec.settles, [0.5, 0.5])   # settled on each wait tag

    def test_idle_settles_when_nothing_fires(self) -> None:
        rec = _Recorder()
        rules = [Rule("never", "react", _never)]
        script = _Script([_twin(), _twin(tag="main_menu")])
        out = run(run_routine(
            script.read, rec.run_flow, rec.enact_react, rules, {},
            settle=rec.settle, idle_settle=3.0, max_cycles=10))
        self.assertEqual(out.ended_reason, "stopped")
        self.assertEqual(out.fired, [])
        self.assertEqual(rec.settles, [3.0])        # one idle settle, then stop

    def test_max_cycles_caps_the_loop(self) -> None:
        rec = _Recorder()
        rules = [Rule("react", "react", _always)]
        # a twin that never leaves in_game -> react every cycle until the cap.
        script = _Script([_twin()])
        out = run(run_routine(
            script.read, rec.run_flow, rec.enact_react, rules, {},
            settle=rec.settle, max_cycles=3))
        self.assertEqual(out.ended_reason, "max_cycles")
        self.assertEqual(out.cycles, 3)
        self.assertEqual(len(rec.reacts), 3)


class TestApplyToggles(unittest.TestCase):
    """apply_toggles is GENERIC: it overrides `enabled` per name (enable WINS over
    disable/default), preserving order + membership — so an operator flips a rule
    with NO per-rule code or test."""
    def setUp(self) -> None:
        self.policy: list[RuleSpec] = [
            {"name": "a", "enabled": True},
            {"name": "b", "enabled": True},
            {"name": "c", "enabled": False},
        ]

    def test_no_toggles_is_identity(self) -> None:
        self.assertEqual(apply_toggles(self.policy), self.policy)

    def test_disable_turns_a_default_on_rule_off(self) -> None:
        out = apply_toggles(self.policy, disable={"b"})
        self.assertEqual([s["enabled"] for s in out], [True, False, False])

    def test_enable_turns_a_default_off_rule_on(self) -> None:
        out = apply_toggles(self.policy, enable={"c"})
        self.assertEqual([s["enabled"] for s in out], [True, True, True])

    def test_enable_wins_over_disable(self) -> None:
        out = apply_toggles(self.policy, enable={"a"}, disable={"a"})
        self.assertTrue(out[0]["enabled"])     # enable wins on the same name

    def test_order_and_names_preserved(self) -> None:
        out = apply_toggles(self.policy, enable={"c"}, disable={"a"})
        self.assertEqual([s["name"] for s in out], ["a", "b", "c"])


class TestCompileRuleset(unittest.TestCase):
    """compile_ruleset is GENERIC: it builds only the ENABLED specs IN ORDER, skips a
    disabled spec, and skips an unknown name — purely from the policy data + the
    builder registry. Tiny fake builders return sentinel Rules."""
    @staticmethod
    def _builders() -> dict[str, Any]:
        def mk(name: str) -> Rule:
            return Rule(name, "react", _always)
        return {n: (lambda n=n: mk(n)) for n in ("a", "b", "c")}

    def test_builds_only_enabled_in_order(self) -> None:
        policy: list[RuleSpec] = [
            {"name": "b", "enabled": True},
            {"name": "a", "enabled": True},
        ]
        rules = compile_ruleset(policy, self._builders())
        self.assertEqual([r.name for r in rules], ["b", "a"])   # policy order, not registry

    def test_skips_disabled_spec(self) -> None:
        policy: list[RuleSpec] = [
            {"name": "a", "enabled": True},
            {"name": "b", "enabled": False},
            {"name": "c", "enabled": True},
        ]
        rules = compile_ruleset(policy, self._builders())
        self.assertEqual([r.name for r in rules], ["a", "c"])   # b skipped (disabled)

    def test_skips_unknown_name(self) -> None:
        policy: list[RuleSpec] = [
            {"name": "a", "enabled": True},
            {"name": "ghost", "enabled": True},    # not in the registry
        ]
        rules = compile_ruleset(policy, self._builders())
        self.assertEqual([r.name for r in rules], ["a"])        # ghost skipped (unknown)


if __name__ == "__main__":
    unittest.main()
