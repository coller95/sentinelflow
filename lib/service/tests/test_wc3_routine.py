#!/usr/bin/env python3
"""WC3 routine tests — the COMMON rule list is DATA + pure predicates.

apps/wc3/routine.make_common_rules(cfg) returns a prioritized list[Rule] whose
`when` closures are pure over (GameState, RoutineMemory). These tests hand-build
GameState literals + a RoutineConfig and assert that select_rule (the engine's
pure picker) chooses the RIGHT rule per twin + memory — i.e. that the PRIORITY +
gating produce the right behaviour:

  * NO hero present (hero_present)  -> pick selected.
  * hero ALREADY on field (hero_present True) -> pick SKIPS + LATCHES PICKED (P9: no
                                       re-pick; gate on the owned-hero icon, NOT
                                       selection — which false-positives on a unit).
  * hero present + not shared       -> share.
  * hero present + shared           -> react (pick spent by hero_present, share by mem).
  * upskill                         -> GATED on twin.skill_point: fires only when a
                                       point waits (True), SKIPS on no-point (False) /
                                       unknown (None); the engine cooldown then paces
                                       re-fires while it keeps reading True.
  * send_gold                       -> COOLDOWN-fired (no once_key, no gold-read gate):
                                       fire -> suppressed within the window -> re-fire
                                       past it (driven by an injected fake clock).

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
    SIMPLE_RULESET,
    config_for,
    make_common_rules,
    routine_rules,
    simple_routine_rules,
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
          stop_idle: bool | None = None, skill_point: bool | None = None,
          hero_present: bool | None = None, threat: bool = False,
          gold_zero: bool | None = False) -> GameState:
    """A minimal in-game-ish GameState literal. The routine presence gate (_has_hero,
    when_pick) reads ONLY twin.hero_present (the persistent owned-hero icon) — NOT
    selection — so a "hero up" twin MUST pass hero_present=True; selection present/
    is_hero are kept for policy.decide (select_hero/cast) but no longer gate presence.
    `threat=True` adds an enemy-near-base minimap so policy.decide yields an ACT
    (retreat) and the react rule fires (else react yields to the lower economy/
    positioning rules — the corrected priority)."""
    return {"tag": tag, "selection": _sel(present, is_hero), "card": [],
            "lobby": None, "minimap": _threat_minimap() if threat else None,
            "gold": gold, "stop_idle": stop_idle, "skill_point": skill_point,
            "hero_present": hero_present, "gold_zero": gold_zero}


def _cd(name: str) -> str:
    """The engine's cooldown-stamp memory key for rule `name` (mirrors
    core.engine.routine._cooldown_key, which is module-private). Seeding this lets a
    test 'spend' a cooldown-fired rule (upskill/send_gold) just like the once_key
    flags spend the once-rules — so it doesn't pre-empt the lower rules under test."""
    return f"__cooldown__:{name}"


def _pick(twin: GameState, rules: list[Rule], mem: RoutineMemory,
          *, now: float = 0.0) -> str | None:
    chosen = select_rule(twin, rules, mem, now=lambda: now)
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

    def test_share_skips_on_hero_present_resume(self) -> None:
        # RESUME (a hero already OWNED, hero_present True) -> share SKIPS + latches
        # SHARED (units were already shared; no needless mid-game F11). pick also skips
        # (same signal) -> nothing fires. At a FRESH start (no hero) share fires first
        # instead — see test_share_first_before_pick.
        twin = _twin(present=True, is_hero=True, hero_present=True)
        lean = [r for r in self.rules if r.name in ("share", "pick")]
        mem: RoutineMemory = {}
        self.assertIsNone(_pick(twin, lean, mem))   # share + pick both skip (hero owned)
        self.assertTrue(mem.get(SHARED))            # ...and share latched

    def test_hero_present_shared_upskilled_reacts_on_threat(self) -> None:
        # hero up + shared + upskill & send_gold cooling down + a THREAT (enemy near
        # base -> policy.decide=retreat) -> pick/share spent, the two chores cooling
        # (just fired at t=0), react has a real act -> react is chosen. send_gold now
        # sits ABOVE react, so it must be stamped too or it would pre-empt.
        twin = _twin(present=True, is_hero=True, hero_present=True, threat=True)
        mem: RoutineMemory = {SHARED: True, PICKED: True,
                              _cd("upskill"): 0.0, _cd("send_gold"): 0.0}
        self.assertEqual(_pick(twin, self.rules, mem), "react")

    def test_hero_present_shared_reacts_casts_even_when_idle(self) -> None:
        # hero up + shared + upskill & send_gold cooling down, no threat -> with
        # CAST-ANYTIME the policy ALWAYS has a cast act, so react fires every cycle
        # (it no longer yields when "idle"). The game enforces the real cast cooldown.
        twin = _twin(present=True, is_hero=True, hero_present=True)  # no threat, gold/stop None
        mem: RoutineMemory = {SHARED: True, PICKED: True,
                              _cd("upskill"): 0.0, _cd("send_gold"): 0.0}
        self.assertEqual(_pick(twin, self.rules, mem), "react")

    def test_pick_stops_on_hero_present_and_latches(self) -> None:
        # a hero already OWNED (twin.hero_present True — the reliable HP+mana bar-pair)
        # STOPS pick even with FRESH memory (PICKED unset) — e.g. after an sf reload
        # mid-game. And it LATCHES PICKED so the stop is durable if the green HP bar
        # later shifts colour in combat (bar-pair reads False). share spent so pick is
        # the rule under test.
        twin = _twin(present=True, is_hero=True, hero_present=True)
        lean = [r for r in self.rules if r.name in ("share", "pick")]
        mem: RoutineMemory = {SHARED: True}
        self.assertIsNone(_pick(twin, lean, mem))   # pick skipped (hero owned)
        self.assertTrue(mem.get(PICKED))            # ...and latched

    def test_pick_fires_when_no_hero_present(self) -> None:
        # before any pick there is no hero -> no bars -> hero_present False/None (and
        # PICKED unset) -> pick FIRES. The bar-pair never false-stops pick at start.
        for hp in (False, None):
            twin = _twin(present=True, is_hero=True, hero_present=hp)
            self.assertEqual(_pick(twin, self.rules, {SHARED: True}), "pick")

    def test_go_lane_defined_but_default_off(self) -> None:
        # go_lane is DEFINED in the registry but DEFAULT-OFF in the policy (unverified
        # lane coords). With the default policy it is NOT compiled into the rule list,
        # and stop_idle True drives nothing — but it is NOT deleted (it's enableable
        # via the policy / SF_ROUTINE_ENABLE, see test_env_enable_adds_go_lane).
        self.assertNotIn("go_lane", [r.name for r in self.rules])
        mem: RoutineMemory = {SHARED: True, PICKED: True,
                              _cd("upskill"): 0.0, _cd("send_gold"): 0.0}
        idle = _twin(present=True, is_hero=True, hero_present=True, stop_idle=True)  # idle
        # go_lane is OFF, so it never fires; react (above it) casts every cycle now
        # (cast-anytime), so the chosen rule is react — go_lane stays unreached.
        self.assertEqual(_pick(idle, self.rules, mem), "react")

    def test_default_rule_names_and_order(self) -> None:
        # the DEFAULT policy compiles share, pick, upskill, send_gold, react IN ORDER
        # (go_lane omitted, default-off). upskill sits AFTER pick, BEFORE react so the
        # hero's skills are learned before react ever tries to cast. send_gold sits
        # ABOVE react so its 60s cooldown pre-empts a cast once/min to drain gold, never
        # starved by an always-firing react.
        self.assertEqual([r.name for r in self.rules],
                         ["share", "pick", "upskill", "send_gold", "react"])

    def test_upskill_gated_on_skill_point_then_cooldown_paces(self) -> None:
        # upskill is GATED on twin.skill_point: with a point waiting (True) it is
        # selected on the FIRST in_game+hero cycle (no stamp -> eligible), SUPPRESSED
        # within cfg.upskill_cooldown (the engine cooldown paces re-fires while a point
        # keeps reading True), fires AGAIN once the clock advances past the window. Drop
        # send_gold (the other cooldown chore, lower priority) so a suppressed upskill
        # leaves NOTHING — proving the suppression, not a fall-through.
        rules = [r for r in self.rules if r.name not in ("react", "send_gold")]
        twin = _twin(present=True, is_hero=True, hero_present=True, skill_point=True)
        mem: RoutineMemory = {SHARED: True, PICKED: True}
        # first cycle (no cooldown stamp) -> upskill fires (a point waits).
        self.assertEqual(_pick(twin, rules, mem, now=0.0), "upskill")
        # simulate a successful fire stamping the window at t=0.
        mem[_cd("upskill")] = 0.0
        # within the window -> suppressed -> nothing eligible.
        self.assertIsNone(_pick(twin, rules, mem, now=self.cfg.upskill_cooldown - 1))
        # past the window (point still reading True) -> fires again.
        self.assertEqual(_pick(twin, rules, mem, now=self.cfg.upskill_cooldown + 1),
                         "upskill")
        # the upskill rule trains the configured hero (frog) via the upskill flow,
        # cooldown-fired (no once_key).
        up = next(r for r in self.rules if r.name == "upskill")
        self.assertEqual(up.flow, ("upskill", "frog"))
        self.assertIsNone(up.once_key)
        self.assertEqual(up.cooldown_secs, self.cfg.upskill_cooldown)

    def test_upskill_fires_when_skill_point_true(self) -> None:
        # a point waiting (twin.skill_point True) -> upskill fires (even with no cooldown
        # stamp, the first window is eligible). Drop the other cooldown chore (send_gold)
        # + react so upskill is unambiguously the chosen rule.
        rules = [r for r in self.rules if r.name not in ("react", "send_gold")]
        twin = _twin(present=True, is_hero=True, hero_present=True, skill_point=True)
        mem: RoutineMemory = {SHARED: True, PICKED: True}
        self.assertEqual(_pick(twin, rules, mem, now=0.0), "upskill")

    def test_upskill_skips_when_no_skill_point(self) -> None:
        # twin.skill_point is now the GATE (the GOLD point-count BADGE read), NOT
        # advisory. NO point (False) -> upskill SKIPS (no learn-page open) — this kills
        # the spurious learn-o the user saw firing every cooldown with nothing to spend.
        # Drop send_gold + react so a fired upskill would be unambiguous; nothing fires.
        rules = [r for r in self.rules if r.name not in ("react", "send_gold")]
        twin = _twin(present=True, is_hero=True, hero_present=True, skill_point=False)
        mem: RoutineMemory = {SHARED: True, PICKED: True}
        self.assertIsNone(_pick(twin, rules, mem, now=0.0))   # False -> no fire

    def test_upskill_skips_when_skill_point_unknown(self) -> None:
        # an UNKNOWN read (twin.skill_point None — off in_game / ambiguous) is falsy at
        # the gate -> upskill SKIPS (no page-open). A wrong/ambiguous read errs toward
        # NO learn-o (the user's stated priority), never a spurious panel.
        rules = [r for r in self.rules if r.name not in ("react", "send_gold")]
        twin = _twin(present=True, is_hero=True, hero_present=True, skill_point=None)
        mem: RoutineMemory = {SHARED: True, PICKED: True}
        self.assertIsNone(_pick(twin, rules, mem, now=0.0))   # None -> no fire

    def test_upskill_needs_a_hero(self) -> None:
        # no hero present -> upskill does NOT fire even with a point waiting and the
        # cooldown elapsed (the upskill flow selects + trains a hero, so one must exist
        # first — the predicate gates on _has_hero too).
        no_hero = _twin(present=False, is_hero=None, skill_point=True)
        self.assertIsNone(_pick(no_hero, self.rules, {SHARED: True, PICKED: True}))

    def test_env_enable_adds_go_lane(self) -> None:
        # SF_ROUTINE_ENABLE=go_lane (env, NO code change) flips the default-off rule
        # ON -> it appears in the compiled list (in its policy position, last).
        with mock.patch.dict(os.environ, {"SF_ROUTINE_ENABLE": "go_lane"}):
            rules = make_common_rules(config_for("frog"))
        names = [r.name for r in rules]
        self.assertIn("go_lane", names)
        self.assertEqual(names,
                         ["share", "pick", "upskill", "send_gold", "react", "go_lane"])
        # and now stop_idle True actually drives go_lane.
        go = next(r for r in rules if r.name == "go_lane")
        self.assertEqual(go.flow, ("go_lane", "1"))

    def test_env_disable_drops_react(self) -> None:
        # SF_ROUTINE_DISABLE=react (env) drops react from the compiled list (others
        # untouched, order preserved).
        with mock.patch.dict(os.environ, {"SF_ROUTINE_DISABLE": "react"}):
            rules = make_common_rules(config_for("frog"))
        self.assertEqual([r.name for r in rules], ["share", "pick", "upskill", "send_gold"])

    def test_env_disable_multi_value(self) -> None:
        # the advertised comma/space split: SF_ROUTINE_DISABLE="react,send_gold" drops
        # BOTH (proves _env_set's multi-token parse end to end).
        with mock.patch.dict(os.environ, {"SF_ROUTINE_DISABLE": "react,send_gold"}):
            rules = make_common_rules(config_for("frog"))
        self.assertEqual([r.name for r in rules], ["share", "pick", "upskill"])

    def test_env_enable_wins_over_disable(self) -> None:
        # both envs naming react -> enable wins (react stays), end to end through
        # _env_set -> apply_toggles.
        with mock.patch.dict(os.environ, {"SF_ROUTINE_ENABLE": "react",
                                          "SF_ROUTINE_DISABLE": "react"}):
            rules = make_common_rules(config_for("frog"))
        self.assertIn("react", [r.name for r in rules])

    def test_react_fires_on_threat_and_casts_when_idle(self) -> None:
        # react fires on a real act — a THREAT -> retreat; and with CAST-ANYTIME the
        # policy ALWAYS has a cast even with no threat, so react fires then too (it no
        # longer yields when idle). upskill + send_gold cooling down (stamped at t=0).
        mem: RoutineMemory = {SHARED: True, PICKED: True,
                              _cd("upskill"): 0.0, _cd("send_gold"): 0.0}
        threatened = _twin(present=True, is_hero=True, hero_present=True, threat=True)
        self.assertEqual(_pick(threatened, self.rules, mem), "react")
        idle_safe = _twin(present=True, is_hero=True, hero_present=True)   # no threat -> still casts
        self.assertEqual(_pick(idle_safe, self.rules, mem), "react")

    def test_send_gold_fires_on_cooldown_no_gold_read(self) -> None:
        # send_gold is COOLDOWN-fired with NO gold-read gate (gold stays None forever;
        # the WC3 trade box auto-caps at owned gold, so a blind over-send is safe).
        # Drop react+upskill so send_gold is the top eligible. Fires on the FIRST
        # in_game+hero cycle (no stamp), suppressed within cfg.gold_cooldown, fires
        # again past the window — all with gold None throughout.
        lean = [r for r in self.rules if r.name not in ("react", "upskill")]
        mem: RoutineMemory = {SHARED: True, PICKED: True}
        twin = _twin(present=True, is_hero=True, hero_present=True, gold=None)  # gold None forever
        self.assertEqual(_pick(twin, lean, mem, now=0.0), "send_gold")
        mem[_cd("send_gold")] = 0.0                            # a successful fire stamps t=0
        self.assertIsNone(_pick(twin, lean, mem, now=self.cfg.gold_cooldown - 1))
        self.assertEqual(_pick(twin, lean, mem, now=self.cfg.gold_cooldown + 1),
                         "send_gold")

    def test_send_gold_needs_in_game_and_hero(self) -> None:
        # the (now pure, gold-free) send_gold predicate still gates on in_game + a
        # present hero — no hero -> not selected even with the cooldown elapsed.
        lean = [r for r in self.rules if r.name not in ("react", "upskill")]
        mem: RoutineMemory = {SHARED: True, PICKED: True}
        no_hero = _twin(present=False, is_hero=None, gold=None)
        self.assertIsNone(_pick(no_hero, lean, mem))

    def test_send_gold_gated_on_gold_zero(self) -> None:
        # send_gold now gates on the PERCEIVED gold_zero CV-compare (a gold!=0 check),
        # NOT a brightness read: gold_zero False (gold != 0) -> FIRE; gold_zero True
        # (gold is 0) -> SKIP (no wasteful F11 on an empty treasury); None (unknown) ->
        # SKIP (safe). Drop react+upskill so send_gold is the top eligible.
        lean = [r for r in self.rules if r.name not in ("react", "upskill")]
        mem: RoutineMemory = {SHARED: True, PICKED: True}
        nonzero = _twin(present=True, is_hero=True, hero_present=True, gold_zero=False)
        self.assertEqual(_pick(nonzero, lean, mem, now=0.0), "send_gold")
        empty = _twin(present=True, is_hero=True, hero_present=True, gold_zero=True)
        self.assertIsNone(_pick(empty, lean, mem, now=0.0))     # gold is 0 -> skip
        unknown = _twin(present=True, is_hero=True, hero_present=True, gold_zero=None)
        self.assertIsNone(_pick(unknown, lean, mem, now=0.0))   # can't tell -> skip

    def test_not_in_game_nothing_fires(self) -> None:
        # off in_game (e.g. lobby) -> no rule fires (every predicate gates on in_game).
        twin = _twin(tag="lobby", present=False, is_hero=None)
        self.assertIsNone(_pick(twin, self.rules, {}))


class TestRoutineConfigAndResolve(unittest.TestCase):
    def test_config_defaults(self) -> None:
        cfg = config_for("frog")
        self.assertEqual(cfg.hero, "frog")
        self.assertEqual(cfg.host_row, 3)        # the Host teal row (send-gold)
        self.assertEqual(cfg.gold_clicks, 12)    # blind drain, box auto-caps (sped-up action)
        self.assertEqual(cfg.gold_cooldown, 20.0)   # 60->20: send_money drains ~3x more often
        self.assertEqual(cfg.upskill_cooldown, 120.0)   # the sp-unknown fallback window
        self.assertEqual(cfg.lane, "1")

    def test_config_arg_overrides(self) -> None:
        cfg = config_for("admiral", host_row=2, gold_clicks=10,
                         gold_cooldown=15.0, upskill_cooldown=8.0, lane="3")
        self.assertEqual(cfg.host_row, 2)
        self.assertEqual(cfg.gold_clicks, 10)
        self.assertEqual(cfg.gold_cooldown, 15.0)
        self.assertEqual(cfg.upskill_cooldown, 8.0)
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
        self.assertIsNone(send.once_key)              # repeats (no once_key)
        self.assertEqual(send.cooldown_secs, cfg.gold_cooldown)  # cooldown-fired drain


class TestSimpleRuleset(unittest.TestCase):
    """The Stage-1 SIMPLE ruleset: the three reliable in-game intents only
    (share -> pick -> send_money), with send_money an ALIAS of the send_gold builder
    (same when/flow/cooldown, public name "send_money")."""

    def test_simple_ruleset_names_and_order(self) -> None:
        self.assertEqual([s["name"] for s in SIMPLE_RULESET],
                         ["share", "pick", "send_money"])
        self.assertTrue(all(s["enabled"] for s in SIMPLE_RULESET))   # all on

    def test_simple_rules_compile_in_order(self) -> None:
        rules = make_common_rules(config_for("frog"), SIMPLE_RULESET)
        self.assertEqual([r.name for r in rules], ["share", "pick", "send_money"])
        # no upskill/react/go_lane in the simple set.
        self.assertNotIn("upskill", [r.name for r in rules])
        self.assertNotIn("react", [r.name for r in rules])

    def test_send_money_aliases_send_gold(self) -> None:
        # send_money reuses the send_gold builder: same flow (host row + clicks) and
        # cooldown, no once_key; ONLY the name differs (so the cooldown/status/board
        # all key off "send_money").
        cfg = config_for("frog", host_row=3, gold_clicks=20)
        rules = make_common_rules(cfg, SIMPLE_RULESET)
        sm = next(r for r in rules if r.name == "send_money")
        self.assertEqual(sm.name, "send_money")
        self.assertEqual(sm.flow, ("send_resource", "gold 3 20"))
        self.assertIsNone(sm.once_key)                # recurring (never 'done')
        self.assertEqual(sm.cooldown_secs, cfg.gold_cooldown)

    def test_send_money_gates_like_send_gold(self) -> None:
        # the send_money predicate is when_send_gold: fires on gold_zero False, skips on
        # True/None. Drop nothing (the simple set has no react above it).
        rules = make_common_rules(config_for("frog"), SIMPLE_RULESET)
        mem: RoutineMemory = {SHARED: True, PICKED: True}
        nonzero = _twin(present=True, is_hero=True, hero_present=True, gold_zero=False)
        self.assertEqual(_pick(nonzero, rules, mem, now=0.0), "send_money")
        empty = _twin(present=True, is_hero=True, hero_present=True, gold_zero=True)
        self.assertIsNone(_pick(empty, rules, mem, now=0.0))   # gold 0 -> skip

    def test_default_ruleset_still_uses_send_gold_not_send_money(self) -> None:
        # the FULL routine is unchanged: send_gold (not send_money) under the default.
        names = [r.name for r in make_common_rules(config_for("frog"))]
        self.assertIn("send_gold", names)
        self.assertNotIn("send_money", names)

    def test_simple_routine_rules_resolves_hero(self) -> None:
        rules, cfg = simple_routine_rules("frog 2")
        self.assertEqual(cfg.hero, "frog")
        self.assertEqual(cfg.lane, "2")
        self.assertEqual([r.name for r in rules], ["share", "pick", "send_money"])
        pick = next(r for r in rules if r.name == "pick")
        self.assertEqual(pick.flow, ("pick_hero", "frog"))

    def test_simple_routine_rules_unknown_hero_raises(self) -> None:
        with self.assertRaises(ValueError):
            simple_routine_rules("notahero")

    def test_simple_routine_rules_empty_spec_raises(self) -> None:
        with self.assertRaises(ValueError):
            simple_routine_rules("")


if __name__ == "__main__":
    unittest.main()
