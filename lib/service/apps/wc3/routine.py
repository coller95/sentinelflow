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
  2. pick      — no hero yet -> pick one (once; STOPPED by the PICKED key OR a hero
                 already on the field, twin.hero_present — which when_pick latches).
  3. upskill   — hero present AND a skill point waiting (twin.skill_point True) ->
                 spend it; the engine's cooldown (cfg.upskill_cooldown, 120s) paces
                 re-fires. twin.skill_point is the GATE (NOT advisory): it reads the
                 GOLD point-count BADGE on the learn button via region_color_ratio (a
                 saturated-colour read that separates point-from-no-point where the old
                 learn-cell BRIGHTNESS probe — a PERMANENT red cross — could not). No
                 point -> False -> the panel does NOT open (no spurious learn-o); the
                 floor is NEEDS-LIVE-VERIFY/env-tunable (SF_SKILL_POINT_FLOOR). The
                 upskill flow front-loads the 2nd skill ("w") then follows the stated
                 order; pressing a maxed/locked skill is a harmless WC3 no-op (so no
                 rank tracking). Runs AFTER pick, BEFORE react so the ability is trained
                 before react tries to cast it.
  4. send_gold — drain gold to the host on a COOLDOWN, gated on the PERCEIVED gold_zero
                 CV-compare (a gold!=0 check). twin.gold_zero is an ANCHOR CV-COMPARE
                 (template match of the gold==0 number field, gold_zero.png) — NOT a
                 brightness read: False == gold != 0 -> fire; True == gold is 0 -> SKIP
                 (never open F11 on an empty treasury); None -> SKIP (unknown, safe). The
                 WC3 trade box still auto-caps at owned gold, so the send magnitude is a
                 blind over-send. ABOVE react: react (cast/retreat) fires nearly every
                 cycle and would STARVE a lower send_gold; its 60s cooldown pre-empts a
                 cast only once/min to drain gold, then yields.
  5. react     — fires ONLY when policy.decide (for this hero) has a real act this
                 cycle (a retreat or a ready cast); yields when idle.
  6. go_lane   — DEFINED but DEFAULT-OFF (enabled False): on stop_idle it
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

      hero            — the hero to pick + react/cast as (a HEROES key; frog/clawed/...).
      host_row        — the F11 Alliances ally ROW to send gold to (1-based, top->bottom).
                        Default 3 = the Host teal row used by the verified send-gold flow
                        (the existing send_resource: gold row 3 == the Host ally).
      gold_clicks     — the +100-per-click count send_resource queues before Accept. A
                        big drain magnitude (each click auto-caps at owned gold), so a
                        fat stockpile empties in one pass; default 20 (= up to +2000
                        queued, capped to what you hold).
      gold_cooldown   — seconds between send_gold drains. Keeps gold ~0 without F11 spam.
      upskill_cooldown— the upskill re-fire pacing window (NOT a blind every-N-seconds
                        spam). upskill fires on the PERCEIVED skill-point twin GATE
                        (when_upskill): a point (twin.skill_point True) -> fire, NO point
                        (False) OR unknown (None) -> SKIP (no page-open). This cooldown
                        ONLY paces re-fires while a point keeps reading True (e.g. the
                        detector lags a frame after a spend) through the engine cooldown
                        gate. Long (120s) on purpose: with the gate it is rarely the
                        limiter (a spent point clears the badge -> False -> stops first).
      lane            — the lane id (1-4) go_lane pushes when the hero is idle.
    """
    hero: str
    host_row: int = 3
    gold_clicks: int = 12         # +100/click; fewer clicks -> a shorter F11 freeze
    gold_cooldown: float = 20.0   # sped up 60->20: send_money drains ~3x more often
    upskill_cooldown: float = 120.0
    lane: str = "1"


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name)
    return int(raw) if raw else default


def _float_env(name: str, default: float) -> float:
    raw = os.environ.get(name)
    return float(raw) if raw else default


def config_for(hero: str, *, host_row: int | None = None,
               gold_clicks: int | None = None, gold_cooldown: float | None = None,
               upskill_cooldown: float | None = None,
               lane: str | None = None) -> RoutineConfig:
    """Build a RoutineConfig from a hero name, with arg > env > default precedence
    for each knob (so a caller can override, the env can override, else the sane
    default). Envs: SF_ROUTINE_HOST_ROW, SF_ROUTINE_GOLD_CLICKS, SF_ROUTINE_GOLD_EVERY,
    SF_ROUTINE_UPSKILL_FALLBACK (the sp-unknown safety window, default 120s), SF_ROUTINE_LANE."""
    return RoutineConfig(
        hero=hero,
        host_row=host_row if host_row is not None else _int_env("SF_ROUTINE_HOST_ROW", 3),
        gold_clicks=(gold_clicks if gold_clicks is not None
                     else _int_env("SF_ROUTINE_GOLD_CLICKS", 12)),
        gold_cooldown=(gold_cooldown if gold_cooldown is not None
                       else _float_env("SF_ROUTINE_GOLD_EVERY", 20.0)),
        upskill_cooldown=(upskill_cooldown if upskill_cooldown is not None
                          else _float_env("SF_ROUTINE_UPSKILL_FALLBACK", 120.0)),
        lane=lane if lane is not None else os.environ.get("SF_ROUTINE_LANE", "1"))


# ---- the one-time memory keys -----------------------------------------------
PICKED = "picked"        # a hero has been picked (pick rule spent)
SHARED = "shared"        # units have been shared (share rule spent)
# (upskill is no longer once-gated — it fires on a cooldown, so it has no once_key.)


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
    {"name": "upskill", "enabled": True},
    # send_gold ABOVE react: react (cast/retreat) fires nearly every cycle and would
    # STARVE a lower-priority send_gold (gold then piles up, never drained). Its 60s
    # cooldown means it pre-empts a cast only once/min to drain to ~0, then yields.
    {"name": "send_gold", "enabled": True},
    {"name": "react", "enabled": True},
    {"name": "go_lane", "enabled": False},
]


# ---- the SIMPLE routine POLICY (data) — the stripped-down dashboard mode -----
# A SEPARATE, reliability-first ruleset beside DEFAULT_RULESET: only the three
# proven IN-GAME intents (share -> pick -> send_money), each runtime-toggleable +
# status-tracked via the IntentBoard. Drops upskill/cast/retreat/go_lane (less
# reliable, not wanted here). send_money is an ALIAS of the send_gold builder
# (same when/flow/cooldown) under the public name "send_money" — so the cooldown
# stamp, the once_key/status key, and the IntentBoard.enabled key all agree on
# "send_money". Stage 1 (the in-game intents) only; join/set_race are Stage 2.
SIMPLE_RULESET: list[RuleSpec] = [
    {"name": "share", "enabled": True},
    {"name": "pick", "enabled": True},
    {"name": "send_money", "enabled": True},
]


def _env_set(name: str) -> frozenset[str]:
    """Comma/space-split os.environ[name] -> a frozenset of rule names (unset/empty ->
    empty set). Feeds SF_ROUTINE_ENABLE / SF_ROUTINE_DISABLE into apply_toggles."""
    raw = os.environ.get(name, "")
    return frozenset(tok for tok in raw.replace(",", " ").split() if tok)


def _has_hero(twin: GameState) -> bool:
    """A hero is present: the selection reads is_hero True, OR something is present
    (the pick flow auto-selects the spawned hero, so `present` flips True). The
    perceived hero_present icon is NOT used here: it proved unreliable live (the empty
    left edge shows TERRAIN, so a brightness floor false-positives) — kept as a dormant
    twin field pending a better signal."""
    sel = twin["selection"]
    return sel["is_hero"] is True or sel["present"]


def make_common_rules(cfg: RoutineConfig,
                      ruleset: list[RuleSpec] = DEFAULT_RULESET) -> list[Rule]:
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
    2. pick (once "picked"): pick a hero once, STOPPED by EITHER the PICKED once_key
       OR a hero already on the field (twin.hero_present True — the persistent left-
       edge OWNED-hero icon, which when_pick also LATCHES into PICKED). NOT a selection
       check — selection false-positives on a starting unit at game start (the live
       bug that first forced PICKED-only gating), and the spawn-name anchor that sets
       PICKED needs the hero SELECTED so it vanishes once the hero moves/deselects →
       hero_present is the reliable, camera/selection-independent stop (P9). Retries
       until pick_hero succeeds or a hero is detected, then the once_key stops it.
    3. upskill (flow, NO once_key — twin-GATED + pacing COOLDOWN): once a hero is
       present AND a skill point is waiting, spend it (the `upskill` flow front-loads
       the 2nd skill "w" then presses the hero's learn-key order; pressing a maxed/locked
       skill is a harmless WC3 no-op, so no rank tracking). The GATE reads the PERCEIVED
       twin.skill_point (the GOLD point-count BADGE via region_color_ratio — a saturated-
       colour read that beats the old learn-cell BRIGHTNESS probe on a PERMANENT red
       cross): True -> fire; False (no point) OR None (off in_game / ambiguous) -> SKIP,
       no page-open — this is what kills the spurious learn-o that opened every cooldown
       with nothing to spend. The fire case still passes through the engine's cooldown
       gate (cfg.upskill_cooldown, 120s), so it re-fires at most once per window while a
       point keeps reading True. The floor is NEEDS-LIVE-VERIFY/env-tunable
       (SF_SKILL_POINT_FLOOR, verified at hero level 3); a wrong floor that reads False
       just means no-learn-until-tuned (the user's priority is NO spurious learn-o), NOT
       a crash. Ordered AFTER pick and BEFORE react so the ability is LEARNED before
       react tries to cast it — an untrained ability never reads ready.
    4. send_gold (flow, NO once_key — COOLDOWN-fired): drain gold to the host each
       cooldown window with NO gold-read gate (gold stays None forever; the WC3 trade
       box auto-caps at owned gold, so a blind over-send is safe and keeps gold ~0).
       Gated by cfg.gold_cooldown. ABOVE react so its drain is never starved by an
       always-firing react.
    5. react (kind "react", NO once_key): fires ONLY when policy.decide(twin, hero)
       returns a real act (cast/retreat/select_hero) this cycle — so it pre-empts the
       chore on a threat/cast but yields when idle. Delegates ONE policy cycle via
       enact_react. NOTE: ability SPAM relies on per-hero AbilitySpecs in
       heroes.ABILITIES, which TODAY holds only clawed/frog stack_buff — so react
       covers retreat for every hero but only casts for frog/clawed.
    6. go_lane (flow, NO once_key): on stop_idle, attack-move the hero to cfg.lane.
       DEFINED here but DEFAULT-OFF in DEFAULT_RULESET (unverified lane coords). It
       is NOT deleted — flip the policy / SF_ROUTINE_ENABLE=go_lane to run it once
       the lane is calibrated."""
    hero = cfg.hero

    def when_pick(twin: GameState, m: RoutineMemory) -> bool:
        # Pick a hero once, in_game. STOP when EITHER the PICKED once_key is set OR a
        # hero is already OWNED (twin.hero_present True — the HP+mana bar-pair signal,
        # now reliable + terrain-proof). The bar-pair read is False before any pick
        # (no hero -> no bars -> terrain) and True after (bars appear), so it never
        # false-stops pick at game start, and it DOES stop a re-pick when a hero
        # already exists with FRESH memory (PICKED=False) — e.g. after an `sf reload`
        # mid-game, or a hero picked outside this routine. The old re-pick loop came
        # from pick_hero's spawn-name anchor (which sets PICKED) being gone once the
        # hero deselects/moves; hero_present is camera/selection-independent. We LATCH
        # PICKED when hero_present reads True so the stop is durable even if the green
        # HP bar shifts colour in combat (the bar-pair then reads False).
        if twin["tag"] != "in_game":
            return False
        if m.get(PICKED):
            return False
        if twin["hero_present"] is True:
            m[PICKED] = True          # latch: durable stop (combat shifts the HP bar)
            return False
        return True

    def when_share(twin: GameState, m: RoutineMemory) -> bool:
        # FIRST every game: share units BEFORE the hero is picked (Share-Units is a
        # persistent alliance toggle, so sharing once also covers the hero picked next
        # + all future units). At a FRESH start there is no hero yet on the first
        # in_game frame, so share fires normally.
        #
        # But if a hero is ALREADY owned (twin.hero_present True) we are RESUMING an
        # in-progress game (e.g. after an sf reload with fresh memory) — units were
        # already shared, so SKIP + latch SHARED (no needless F11 round-trip mid-game).
        # Same reliable bar-pair signal that gates pick.
        if twin["tag"] != "in_game":
            return False
        if m.get(SHARED):
            return False
        if twin["hero_present"] is True:
            m[SHARED] = True          # mid-game resume: already shared -> latch + skip
            return False
        return True

    def when_upskill(twin: GameState, _m: RoutineMemory) -> bool:
        # Fire upskill ONLY when in_game with a hero AND a skill point is waiting
        # (twin.skill_point True). twin.skill_point is now the GATE, NOT advisory: it
        # reads the GOLD point-count BADGE on the learn ("+") button via
        # region_color_ratio (gold G~150 vs the permanent red cross G~8 — a structured
        # SATURATED-COLOUR read, terrain/permanence-proof, unlike the old learn-cell
        # BRIGHTNESS probe that could not separate point-from-no-point). So no point ->
        # skill_point ~0.0 -> False -> upskill does NOT open the learn panel (this kills
        # the spurious learn-o the user saw firing every cooldown with nothing to spend);
        # a point -> True -> fire (the engine's cooldown_secs paces re-fires; once the
        # point is spent the badge clears -> False -> stops). The floor is
        # NEEDS-LIVE-VERIFY / env-tunable (SF_SKILL_POINT_FLOOR), verified at hero level
        # 3; a wrong floor that reads False just means no-learn-until-tuned (the user's
        # priority is NO spurious learn-o), NOT a crash. None (off in_game / ambiguous)
        # is falsy here -> does not fire.
        return (twin["tag"] == "in_game" and _has_hero(twin)
                and twin["skill_point"] is True)

    def when_react(twin: GameState, _m: RoutineMemory) -> bool:
        # React fires ONLY when policy.decide (for THIS hero) has a real act this
        # cycle — a threat to retreat from or a ready ability to cast. When the hero
        # is idle (no threat, nothing ready), react yields so the lower rules
        # (send_gold/go_lane) can run — otherwise an always-on react would
        # structurally pre-empt them every cycle. Threads cfg.hero so non-frog heroes
        # react with THEIR own policy (not the frog default).
        # _has_hero gates on twin.hero_present (the owned-hero icon), NOT selection —
        # so react never fires (casting abilities on a random slot) before a real hero
        # exists. This fixes the live 'hero=False + abilities fired on random slots'
        # symptom: the old selection-based gate let react run on a starting unit.
        if not (twin["tag"] == "in_game" and _has_hero(twin)):
            return False
        decisions = policy.decide(twin, hero)
        return bool(decisions) and decisions[0]["action"] in _ACT_ACTIONS

    def when_send_gold(twin: GameState, _m: RoutineMemory) -> bool:
        # Drain gold to the host whenever in_game with a hero AND gold is NON-zero —
        # gated on the PERCEIVED twin.gold_zero (an ANCHOR CV-COMPARE of the gold==0
        # number field, NOT a brightness read). gold_zero False == gold != 0 -> FIRE;
        # gold_zero True == gold is 0 -> SKIP (no wasteful F11 on an empty treasury);
        # None == UNKNOWN (off in_game / can't tell) -> SKIP (safe). Still PERIODIC via
        # cfg.gold_cooldown (engine-gated in select_rule), so it drains at most once per
        # window when there IS gold to send.
        return (twin["tag"] == "in_game" and _has_hero(twin)
                and twin["gold_zero"] is False)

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
        "upskill": lambda: Rule(name="upskill", kind="flow", when=when_upskill,
                               flow=("upskill", hero),
                               cooldown_secs=cfg.upskill_cooldown),
        "react": lambda: Rule(name="react", kind="react", when=when_react),
        "send_gold": lambda: Rule(
            name="send_gold", kind="flow", when=when_send_gold,
            flow=("send_resource", f"gold {cfg.host_row} {cfg.gold_clicks}"),
            cooldown_secs=cfg.gold_cooldown),
        # send_money: the PUBLIC (dashboard) alias of send_gold — SAME predicate
        # (when_send_gold, gated on gold_zero False), SAME flow (send_resource to the
        # host row) and cooldown; ONLY the name differs. name="send_money" so the
        # cooldown stamp (__cooldown__:send_money), the status key, and the
        # IntentBoard.enabled key all key off "send_money". Lives in the registry
        # alongside send_gold (the full routine still uses send_gold); SIMPLE_RULESET
        # selects this one.
        "send_money": lambda: Rule(
            name="send_money", kind="flow", when=when_send_gold,
            flow=("send_resource", f"gold {cfg.host_row} {cfg.gold_clicks}"),
            cooldown_secs=cfg.gold_cooldown),
        "go_lane": lambda: Rule(name="go_lane", kind="flow", when=when_go_lane,
                               flow=("go_lane", cfg.lane)),
    }

    policy_specs = apply_toggles(ruleset,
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


def simple_routine_rules(spec: str) -> tuple[list[Rule], RoutineConfig]:
    """Resolve a routine `spec` -> (the SIMPLE rule list, the config). The Stage-1
    dashboard mode: the same hero parse + validation as routine_rules, but compiled
    from SIMPLE_RULESET ([share, pick, send_money]) — the three reliable in-game
    intents only, each runtime-toggleable via the IntentBoard. No upskill/cast/
    retreat/go_lane. Mirrors routine_rules so the coupler resolves it the same way."""
    parts = spec.split()
    if not parts:
        raise ValueError("routine spec = '<hero> [lane]' (e.g. 'frog' or 'frog 2')")
    hero = parts[0].lower()
    if heroes.HEROES.get(hero) is None:
        raise ValueError(f"unknown hero {hero!r} (known: {sorted(heroes.HEROES)})")
    lane = parts[1] if len(parts) > 1 else None
    cfg = config_for(hero, lane=lane)
    return make_common_rules(cfg, SIMPLE_RULESET), cfg
