#!/usr/bin/env python3
"""WC3 routine tests — the COMMON rule list is DATA + pure predicates.

apps/wc3/routine.make_common_rules(cfg) returns a prioritized list[Rule] whose
`when` closures are pure over (GameState, RoutineMemory). These tests hand-build
GameState literals + a RoutineConfig and assert that select_rule (the engine's
pure picker) chooses the RIGHT rule per twin + memory — i.e. that the PRIORITY +
gating produce the right behaviour:

  * NO hero present                 -> pick selected.
  * hero present + not shared       -> share.
  * hero present + shared           -> react (pick spent by `present`, share by mem).
  * gold None                       -> send_gold NEVER selected (the dormant rule).

The rule list is POLICY-AS-DATA: make_common_rules compiles DEFAULT_RULESET +
SF_ROUTINE_ENABLE/DISABLE (env, patched here via mock.patch.dict). go_lane is DEFINED
but DEFAULT-OFF -> absent under the default policy, present under SF_ROUTINE_ENABLE.

Driven entirely through PUBLIC APIs (make_common_rules / config_for / routine_rules
+ select_rule + GameState literals) — no module-private names (pyright --strict
flags reportPrivateUsage), mirroring tests/test_lobby.py / test_join_twin.py.

    .venv/bin/python -m unittest discover -s lib/service/tests
"""
from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

# package root = lib/service (so `core.*` / `apps.*` resolve).
_SVC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SVC not in sys.path:
    sys.path.insert(0, _SVC)

from apps.wc3.routine import (  # noqa: E402
    PICKED,
    SHARED,
    config_for,
    make_common_rules,
    routine_rules,
)
from core.engine.model import GameState, MinimapState, Selection  # noqa: E402
from core.engine.routine import RoutineMemory, Rule, select_rule  # noqa: E402


def _sel(present: bool, is_hero: bool | None) -> Selection:
    return {"present": present, "is_hero": is_hero, "name": None,
            "hp_frac": None, "mana_frac": None}


def _threat_minimap() -> MinimapState:
    """A minimap with an enemy AT the base + unknown camera -> policy.decide returns
    `retreat` (an ACT), so the react rule's `when` (which gates on policy having a
    real act this cycle) fires. camera None -> the retreat drift-gate recentres."""
    return {"enemy_strength": 0.2, "own_strength": 0.1, "camera": None,
            "enemy_near_base": True}


def _twin(tag: str = "in_game", *, present: bool = True,
          is_hero: bool | None = True, gold: int | None = None,
          stop_idle: bool | None = None, threat: bool = False) -> GameState:
    """A minimal in-game-ish GameState literal. The routine predicates read tag /
    selection / gold / stop_idle; `threat=True` adds an enemy-near-base minimap so
    policy.decide yields an ACT (retreat) and the react rule fires (else react yields
    to the lower economy/positioning rules — the corrected priority)."""
    return {"tag": tag, "selection": _sel(present, is_hero), "card": [],
            "lobby": None, "minimap": _threat_minimap() if threat else None,
            "gold": gold, "stop_idle": stop_idle}


def _pick(twin: GameState, rules: list[Rule], mem: RoutineMemory) -> str | None:
    chosen = select_rule(twin, rules, mem)
    return chosen.name if chosen is not None else None


class TestCommonRules(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = config_for("frog")
        self.rules = make_common_rules(self.cfg)

    def test_share_first_before_pick(self) -> None:
        # FIRST every game: share fires BEFORE pick, even with NO hero (Share-Units
        # is a persistent toggle covering the hero picked next).
        twin = _twin(present=False, is_hero=None)
        self.assertEqual(_pick(twin, self.rules, {}), "share")

    def test_shared_then_no_hero_picks(self) -> None:
        # once shared, NO hero -> pick is chosen (share spent by memory).
        twin = _twin(present=False, is_hero=None)
        self.assertEqual(_pick(twin, self.rules, {SHARED: True}), "pick")

    def test_hero_present_not_shared_still_shares(self) -> None:
        # hero up but not yet shared -> share (it never required a hero).
        twin = _twin(present=True, is_hero=True)
        self.assertEqual(_pick(twin, self.rules, {}), "share")

    def test_hero_present_shared_reacts_on_threat(self) -> None:
        # hero up + shared + a THREAT (enemy near base -> policy.decide=retreat) ->
        # pick False, share spent, react has a real act -> react is chosen.
        twin = _twin(present=True, is_hero=True, threat=True)
        mem: RoutineMemory = {SHARED: True, PICKED: True}
        self.assertEqual(_pick(twin, self.rules, mem), "react")

    def test_hero_present_shared_idle_no_react(self) -> None:
        # hero up + shared but IDLE (no threat, no ready ability) -> react YIELDS
        # (policy.decide has no act) -> with nothing else eligible, None fires.
        twin = _twin(present=True, is_hero=True)        # no threat, gold None, stop None
        mem: RoutineMemory = {SHARED: True, PICKED: True}
        self.assertIsNone(_pick(twin, self.rules, mem))

    def test_present_via_spawned_hero_only(self) -> None:
        # `present` True but is_hero unknown (the spawned-hero fallback) still counts
        # as a hero -> pick stops, share fires.
        twin = _twin(present=True, is_hero=None)
        self.assertEqual(_pick(twin, self.rules, {}), "share")

    def test_go_lane_defined_but_default_off(self) -> None:
        # go_lane is DEFINED in the registry but DEFAULT-OFF in the policy (unverified
        # lane coords). With the default policy it is NOT compiled into the rule list,
        # and stop_idle True drives nothing — but it is NOT deleted (it's enableable
        # via the policy / SF_ROUTINE_ENABLE, see test_env_enable_adds_go_lane).
        self.assertNotIn("go_lane", [r.name for r in self.rules])
        mem: RoutineMemory = {SHARED: True, PICKED: True}
        idle = _twin(present=True, is_hero=True, stop_idle=True)   # idle, no threat
        self.assertIsNone(_pick(idle, self.rules, mem))            # nothing fires (off)

    def test_default_rule_names_and_order(self) -> None:
        # the DEFAULT policy compiles share, pick, react, send_gold IN ORDER (go_lane
        # omitted, default-off).
        self.assertEqual([r.name for r in self.rules],
                         ["share", "pick", "react", "send_gold"])

    def test_env_enable_adds_go_lane(self) -> None:
        # SF_ROUTINE_ENABLE=go_lane (env, NO code change) flips the default-off rule
        # ON -> it appears in the compiled list (in its policy position, last).
        with mock.patch.dict(os.environ, {"SF_ROUTINE_ENABLE": "go_lane"}):
            rules = make_common_rules(config_for("frog"))
        names = [r.name for r in rules]
        self.assertIn("go_lane", names)
        self.assertEqual(names, ["share", "pick", "react", "send_gold", "go_lane"])
        # and now stop_idle True actually drives go_lane.
        go = next(r for r in rules if r.name == "go_lane")
        self.assertEqual(go.flow, ("go_lane", "1"))

    def test_env_disable_drops_react(self) -> None:
        # SF_ROUTINE_DISABLE=react (env) drops react from the compiled list (others
        # untouched, order preserved).
        with mock.patch.dict(os.environ, {"SF_ROUTINE_DISABLE": "react"}):
            rules = make_common_rules(config_for("frog"))
        self.assertEqual([r.name for r in rules], ["share", "pick", "send_gold"])

    def test_env_disable_multi_value(self) -> None:
        # the advertised comma/space split: SF_ROUTINE_DISABLE="react,send_gold" drops
        # BOTH (proves _env_set's multi-token parse end to end).
        with mock.patch.dict(os.environ, {"SF_ROUTINE_DISABLE": "react,send_gold"}):
            rules = make_common_rules(config_for("frog"))
        self.assertEqual([r.name for r in rules], ["share", "pick"])

    def test_env_enable_wins_over_disable(self) -> None:
        # both envs naming react -> enable wins (react stays), end to end through
        # _env_set -> apply_toggles.
        with mock.patch.dict(os.environ, {"SF_ROUTINE_ENABLE": "react",
                                          "SF_ROUTINE_DISABLE": "react"}):
            rules = make_common_rules(config_for("frog"))
        self.assertIn("react", [r.name for r in rules])

    def test_react_fires_on_threat_yields_when_idle(self) -> None:
        # react fires on a real act (a THREAT -> retreat); when idle (no threat, no
        # ready cast, gold None) it YIELDS and nothing else is eligible -> None.
        mem: RoutineMemory = {SHARED: True, PICKED: True}
        threatened = _twin(present=True, is_hero=True, threat=True)
        self.assertEqual(_pick(threatened, self.rules, mem), "react")
        idle_safe = _twin(present=True, is_hero=True)             # no threat
        self.assertIsNone(_pick(idle_safe, self.rules, mem))

    def test_gold_none_never_sends(self) -> None:
        # gold None (the dormant send_gold rule): send_gold must NEVER be selected.
        # Drop react so send_gold would be the next eligible IF its predicate fired;
        # it still must not, because gold is None.
        no_react = [r for r in self.rules if r.name != "react"]
        mem: RoutineMemory = {SHARED: True, PICKED: True}
        twin = _twin(present=True, is_hero=True, gold=None, stop_idle=False)
        self.assertIsNone(_pick(twin, no_react, mem))

    def test_gold_over_reserve_would_send(self) -> None:
        # When gold IS known and over the reserve, send_gold becomes selectable
        # (proving the rule activates once the OCR reader fills twin.gold). react
        # dropped so send_gold is the top eligible.
        no_react = [r for r in self.rules if r.name != "react"]
        mem: RoutineMemory = {SHARED: True, PICKED: True}
        over = _twin(present=True, is_hero=True,
                     gold=self.cfg.gold_reserve + 100, stop_idle=False)
        self.assertEqual(_pick(over, no_react, mem), "send_gold")
        # exactly at the reserve -> NOT over -> not selected.
        at = _twin(present=True, is_hero=True,
                   gold=self.cfg.gold_reserve, stop_idle=False)
        self.assertIsNone(_pick(at, no_react, mem))

    def test_not_in_game_nothing_fires(self) -> None:
        # off in_game (e.g. lobby) -> no rule fires (every predicate gates on in_game).
        twin = _twin(tag="lobby", present=False, is_hero=None)
        self.assertIsNone(_pick(twin, self.rules, {}))


class TestRoutineConfigAndResolve(unittest.TestCase):
    def test_config_defaults(self) -> None:
        cfg = config_for("frog")
        self.assertEqual(cfg.hero, "frog")
        self.assertEqual(cfg.host_row, 3)        # the Host teal row (send-gold)
        self.assertEqual(cfg.gold_reserve, 50)
        self.assertEqual(cfg.lane, "1")

    def test_config_arg_overrides(self) -> None:
        cfg = config_for("admiral", host_row=2, gold_reserve=200,
                         gold_clicks=10, lane="3")
        self.assertEqual(cfg.host_row, 2)
        self.assertEqual(cfg.gold_reserve, 200)
        self.assertEqual(cfg.gold_clicks, 10)
        self.assertEqual(cfg.lane, "3")

    def test_routine_rules_resolves_hero_and_lane(self) -> None:
        rules, cfg = routine_rules("frog 2")
        self.assertEqual(cfg.hero, "frog")
        self.assertEqual(cfg.lane, "2")
        # the pick rule carries the resolved hero as its flow goal.
        pick = next(r for r in rules if r.name == "pick")
        self.assertEqual(pick.flow, ("pick_hero", "frog"))
        # cfg carries the lane (for go_lane when re-enabled) even though no rule uses
        # it now (go_lane is disabled).
        self.assertEqual(cfg.lane, "2")

    def test_routine_rules_unknown_hero_raises(self) -> None:
        with self.assertRaises(ValueError):
            routine_rules("notahero")

    def test_routine_rules_empty_spec_raises(self) -> None:
        with self.assertRaises(ValueError):
            routine_rules("")

    def test_send_gold_flow_goal_uses_host_row_and_clicks(self) -> None:
        cfg = config_for("frog", host_row=3, gold_clicks=7)
        rules = make_common_rules(cfg)
        send = next(r for r in rules if r.name == "send_gold")
        self.assertEqual(send.flow, ("send_resource", "gold 3 7"))
        self.assertIsNone(send.once_key)         # repeats (no once_key)


if __name__ == "__main__":
    unittest.main()
