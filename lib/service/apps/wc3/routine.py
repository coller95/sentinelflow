#!/usr/bin/env python3
"""routine.py — the WC3 COMMON in-game routine as POLICY-AS-DATA (declarative).

core.engine.routine is the app-agnostic rule ENGINE + the POLICY LAYER (Rule /
select_rule / run_routine over the GameState twin, plus RuleSpec / apply_toggles /
compile_ruleset). THIS module supplies the WC3 PLAY, split cleanly into:

  * a rule LIBRARY (the `builders` registry): each rule NAME -> a zero-arg closure
    that builds its Rule (predicate + action, the IMPLEMENTATION, code). Every rule
    we know how to run lives here — share, pick, react, send_gold, AND go_lane.
  * the POLICY (`DEFAULT_RULESET`): an ORDERED list[RuleSpec] — the data that says
    WHICH rules run, in what ORDER (= priority), and whether each is ON/OFF. This is
    the one place a rule is toggled or reordered.

`make_common_rules(cfg)` = apply the env toggles to DEFAULT_RULESET, then
compile_ruleset(policy, builders) -> the live list[Rule]. So flipping a rule on/off
or reordering is a DATA edit (or an env toggle), NEVER code surgery on the engine
or a deleted rule. A rule is never DELETED to disable it — it stays DEFINED in the
registry and DEFINED in the policy with `enabled` False (go_lane is the example).

PRIORITY = list order in DEFAULT_RULESET (select_rule walks the compiled list;
first fireable wins). The default order:
  1. share     — FIRST every game: share units to allies (once, no hero needed).
  2. pick      — no hero yet -> pick one (once, gated on the PICKED key).
  3. react     — fires ONLY when policy.decide (for this hero) has a real act this
                 cycle (a retreat or a ready cast); yields when idle.
  4. send_gold — gold over the reserve -> send it to the host. DORMANT today (gold
                 stays None until the OCR reader lands; never fires on None).
  5. go_lane   — DEFINED but DEFAULT-OFF (enabled False): on stop_idle it
                 attack-moves the hero to cfg.lane, but LANE_MINIMAP/LANE_TARGET are
                 UNVERIFIED (it walked the hero out of base on bad coords). Re-enable
                 = flip DEFAULT_RULESET's go_lane to True OR `SF_ROUTINE_ENABLE=go_lane`,
                 once the lane is live-calibrated — NO code change.

TOGGLES (no code edit): `SF_ROUTINE_ENABLE=a,b` / `SF_ROUTINE_DISABLE=c d`
(comma/space-split) map onto apply_toggles (enable WINS over disable/default).

Pure predicates over (GameState, RoutineMemory) so the rule list is testable with
hand-built twin literals (no device). This module is app data + closures only;
core/ never imports it.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from core.engine.model import GameState
from core.engine.routine import (
    RoutineMemory,
    Rule,
    RuleBuilder,
    RuleSpec,
    apply_toggles,
    compile_ruleset,
)

from apps.wc3 import heroes, policy

# Decisions that mean react has REAL work this cycle (a threat to flee or an ability
# to cast) — so react fires. idle/wait/alert are NOT acts: react yields to the lower
# economy/positioning rules (send_gold/go_lane) instead of pre-empting them.
_ACT_ACTIONS = frozenset({"cast", "retreat", "select_hero"})


@dataclass(frozen=True)
class RoutineConfig:
    """The per-node config the common rules close over. Built from a hero name (+
    env/arg overrides) by `config_for`. All fields have sane defaults so a bare
    hero name yields a runnable routine.

      hero         — the hero to pick + react/cast as (a HEROES key; frog/clawed/...).
      host_row     — the F11 Alliances ally ROW to send gold to (1-based, top->bottom).
                     Default 3 = the Host teal row used by the verified send-gold flow
                     (the existing send_resource: gold row 3 == the Host ally).
      gold_reserve — keep at least this much gold before sending the rest (the
                     send_gold rule only fires when twin.gold exceeds it).
      gold_clicks  — the +100-per-click count send_resource queues before Accept.
      lane         — the lane id (1-4) go_lane pushes when the hero is idle.
    """
    hero: str
    host_row: int = 3
    gold_reserve: int = 50
    gold_clicks: int = 5
    lane: str = "1"


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name)
    return int(raw) if raw else default


def config_for(hero: str, *, host_row: int | None = None,
               gold_reserve: int | None = None, gold_clicks: int | None = None,
               lane: str | None = None) -> RoutineConfig:
    """Build a RoutineConfig from a hero name, with arg > env > default precedence
    for each knob (so a caller can override, the env can override, else the sane
    default). Envs: SF_ROUTINE_HOST_ROW, SF_ROUTINE_GOLD_RESERVE,
    SF_ROUTINE_GOLD_CLICKS, SF_ROUTINE_LANE."""
    return RoutineConfig(
        hero=hero,
        host_row=host_row if host_row is not None else _int_env("SF_ROUTINE_HOST_ROW", 3),
        gold_reserve=(gold_reserve if gold_reserve is not None
                      else _int_env("SF_ROUTINE_GOLD_RESERVE", 50)),
        gold_clicks=(gold_clicks if gold_clicks is not None
                     else _int_env("SF_ROUTINE_GOLD_CLICKS", 5)),
        lane=lane if lane is not None else os.environ.get("SF_ROUTINE_LANE", "1"))


# ---- the one-time memory keys -----------------------------------------------
PICKED = "picked"        # a hero has been picked (pick rule spent)
SHARED = "shared"        # units have been shared (share rule spent)
UPSKILLED = "upskilled"  # skills have been learned once (upskill rule spent)


# ---- the DEFAULT routine POLICY (data) --------------------------------------
# The declarative policy: WHICH rules run, in ORDER (= priority), each ON/OFF. This
# is the ONE place to toggle/reorder a rule — a DATA edit, never code surgery. Every
# name here MUST exist in the builders registry (make_common_rules) or it's skipped.
#
# go_lane is DEFINED but DEFAULT-OFF (enabled False): LANE_MINIMAP/LANE_TARGET are
# UNVERIFIED — it attack-moved the hero out of base on bad coords. Re-enable it by
# flipping this entry to True OR setting `SF_ROUTINE_ENABLE=go_lane`, once the lane
# is live-calibrated — NO code change (the rule stays defined in the registry).
DEFAULT_RULESET: list[RuleSpec] = [
    {"name": "share", "enabled": True},
    {"name": "pick", "enabled": True},
    {"name": "react", "enabled": True},
    {"name": "send_gold", "enabled": True},
    {"name": "go_lane", "enabled": False},
]


def _env_set(name: str) -> frozenset[str]:
    """Comma/space-split os.environ[name] -> a frozenset of rule names (unset/empty ->
    empty set). Feeds SF_ROUTINE_ENABLE / SF_ROUTINE_DISABLE into apply_toggles."""
    raw = os.environ.get(name, "")
    return frozenset(tok for tok in raw.replace(",", " ").split() if tok)


def _has_hero(twin: GameState) -> bool:
    """A hero is present in the twin: the selection reads is_hero True, OR (a hero
    spawned and was auto-selected so) something is present. Conservative — we treat
    a confirmed is_hero as the strong signal and `present` as the spawned-hero
    fallback (the pick flow auto-selects the spawned hero, so `present` flips True)."""
    sel = twin["selection"]
    return sel["is_hero"] is True or sel["present"]


def make_common_rules(cfg: RoutineConfig) -> list[Rule]:
    """The WC3 common routine, compiled from the POLICY (data) + the rule LIBRARY.

    POLICY-AS-DATA: the rule library (`builders`) holds every rule we know how to
    run — share, pick, react, send_gold, AND go_lane — each a NAME -> a zero-arg
    closure that builds its Rule (predicate + action). DEFAULT_RULESET is the policy:
    an ordered list[RuleSpec] saying which run, in what order, on/off. This function
    applies the env toggles to that policy then compiles it:

        policy = apply_toggles(DEFAULT_RULESET, enable=SF_ROUTINE_ENABLE,
                               disable=SF_ROUTINE_DISABLE)
        return compile_ruleset(policy, builders)

    So a rule is toggled/reordered by editing DEFAULT_RULESET or via the env — NEVER
    by deleting/adding a builder or touching the engine.

    The rules (priority = DEFAULT_RULESET order):
    1. share (once "shared"): the FIRST thing every game — share units to allies.
       Does NOT wait for a hero: Share-Units is a PERSISTENT alliance toggle, so
       setting it at game start also shares the hero picked next (and all future
       units). Fires on the first in_game frame.
    2. pick (once "picked"): pick a hero once, gated on the PICKED once_key (NOT a
       selection check — a starting unit's selection at game start false-positived
       the old `not _has_hero` and blocked pick; live bug). Retries until pick_hero
       succeeds, then the once_key stops it.
    3. react (kind "react", NO once_key): fires ONLY when policy.decide(twin, hero)
       returns a real act (cast/retreat/select_hero) this cycle — so it pre-empts the
       chore on a threat/cast but yields when idle. Delegates ONE policy cycle via
       enact_react. NOTE: ability SPAM relies on per-hero AbilitySpecs in
       heroes.ABILITIES, which TODAY holds only clawed/frog stack_buff — so react
       covers retreat for every hero but only casts for frog/clawed.
    4. send_gold (flow, NO once_key): twin.gold is not None AND gold > reserve.
       DORMANT today — twin.gold stays None until the digit-OCR gold reader lands.
    5. go_lane (flow, NO once_key): on stop_idle, attack-move the hero to cfg.lane.
       DEFINED here but DEFAULT-OFF in DEFAULT_RULESET (unverified lane coords). It
       is NOT deleted — flip the policy / SF_ROUTINE_ENABLE=go_lane to run it once
       the lane is calibrated."""
    hero = cfg.hero

    def when_pick(twin: GameState, m: RoutineMemory) -> bool:
        # Pick a hero once, in_game. Gate on the PICKED once_key (set when the
        # pick_hero flow succeeds), NOT on a live selection: at game start a starting
        # unit/building is selected (present=True, is_hero=False), and the old
        # `not _has_hero` (which counts ANY selection) FALSE-POSITIVED -> pick never
        # fired (live bug). Retries each frame until pick_hero succeeds, then the
        # once_key stops it.
        return twin["tag"] == "in_game" and not m.get(PICKED)

    def when_share(twin: GameState, m: RoutineMemory) -> bool:
        # FIRST every game: share units, BEFORE the hero is picked. Share-Units is a
        # persistent alliance toggle, so it also covers the hero (picked next) + all
        # future units. No hero requirement — fires on the first in_game frame.
        return twin["tag"] == "in_game" and not m.get(SHARED)

    def when_react(twin: GameState, _m: RoutineMemory) -> bool:
        # React fires ONLY when policy.decide (for THIS hero) has a real act this
        # cycle — a threat to retreat from or a ready ability to cast. When the hero
        # is idle (no threat, nothing ready), react yields so the lower rules
        # (send_gold/go_lane) can run — otherwise an always-on react would
        # structurally pre-empt them every cycle. Threads cfg.hero so non-frog heroes
        # react with THEIR own policy (not the frog default).
        if not (twin["tag"] == "in_game" and _has_hero(twin)):
            return False
        decisions = policy.decide(twin, hero)
        return bool(decisions) and decisions[0]["action"] in _ACT_ACTIONS

    def when_send_gold(twin: GameState, _m: RoutineMemory) -> bool:
        # gold over the reserve -> send the surplus. DORMANT: gold is None today
        # (no OCR reader yet); `is not None` keeps it from EVER firing on None.
        gold = twin["gold"]
        return gold is not None and gold > cfg.gold_reserve

    def when_go_lane(twin: GameState, _m: RoutineMemory) -> bool:
        # On stop_idle (the hero has no orders), push it to cfg.lane. DEFAULT-OFF in
        # the policy — LANE_MINIMAP/LANE_TARGET are unverified, so it attack-moved the
        # hero to a WRONG spot. Re-enable via the policy / SF_ROUTINE_ENABLE once the
        # lane is calibrated; the predicate + the go_lane flow stay DEFINED.
        return twin["tag"] == "in_game" and twin["stop_idle"] is True

    # The rule LIBRARY: every rule NAME -> a zero-arg builder closure (config-bound).
    # compile_ruleset walks the POLICY and calls only the enabled names' builders, in
    # policy order. go_lane is DEFINED here even though DEFAULT_RULESET has it OFF —
    # disabling a rule never deletes it.
    builders: dict[str, RuleBuilder] = {
        "share": lambda: Rule(name="share", kind="flow", when=when_share,
                              flow=("share", ""), once_key=SHARED),
        "pick": lambda: Rule(name="pick", kind="flow", when=when_pick,
                            flow=("pick_hero", hero), once_key=PICKED),
        "react": lambda: Rule(name="react", kind="react", when=when_react),
        "send_gold": lambda: Rule(
            name="send_gold", kind="flow", when=when_send_gold,
            flow=("send_resource", f"gold {cfg.host_row} {cfg.gold_clicks}")),
        "go_lane": lambda: Rule(name="go_lane", kind="flow", when=when_go_lane,
                               flow=("go_lane", cfg.lane)),
    }

    policy_specs = apply_toggles(DEFAULT_RULESET,
                                 enable=_env_set("SF_ROUTINE_ENABLE"),
                                 disable=_env_set("SF_ROUTINE_DISABLE"))
    return compile_ruleset(policy_specs, builders)


def routine_rules(spec: str) -> tuple[list[Rule], RoutineConfig]:
    """Resolve a routine `spec` -> (the common rule list, the config it closed over).
    `spec` = "<hero> [lane]" (hero a HEROES key; the rest of the knobs come from
    env/defaults via config_for). Fails loudly on an unknown hero so the routine
    entry never silently runs a no-pick loop."""
    parts = spec.split()
    if not parts:
        raise ValueError("routine spec = '<hero> [lane]' (e.g. 'frog' or 'frog 2')")
    hero = parts[0].lower()
    if heroes.HEROES.get(hero) is None:
        raise ValueError(f"unknown hero {hero!r} (known: {sorted(heroes.HEROES)})")
    lane = parts[1] if len(parts) > 1 else None
    cfg = config_for(hero, lane=lane)
    return make_common_rules(cfg), cfg
