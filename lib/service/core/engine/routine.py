#!/usr/bin/env python3
"""routine.py — the in-game ROUTINE orchestrator (app-agnostic rule engine).

A behaviour (core.engine.behaviour) walks ONE named flow to completion; the actor
(core.engine.actor) re-decides reactively every cycle. The ROUTINE sits ABOVE both:
it is the in-game PLAY itself, expressed as a PRIORITIZED LIST OF RULES over the
digital twin (core.engine.model.GameState). Each rule reads "when CONDITION (over
the twin), do ACTION, optionally ONCE". Priority IS list order: each cycle the
orchestrator reads a FRESH twin and dispatches the FIRST fireable rule.

Two action KINDS unify the layers below:
  - "flow"  — run a multi-step named behaviour to completion (pick a hero, share
              units, walk to a lane). Dispatched via the injected `run_flow`
              (typically wrapping run_behaviour). A flow rule may carry a
              `once_key`: marked done after a SUCCESSFUL run so it never re-fires.
  - "react" — delegate ONE cycle to the reactive policy (policy.decide + enact —
              retreat, cast). Dispatched via the injected `enact_react`; it owns
              its own re-decision, so a react rule is never "once".

One-time / repeat / trigger are NOT separate concepts — they are just different
`when` predicates (+ the once-flag memory): a one-time rule guards on
`not memory.get(key)`, a trigger gates on a live twin condition, a repeat rule
simply has no once_key.

DEVICELESS: the orchestrator owns no device, no app knowledge, no I/O. Everything
that touches the world is injected as a callable (read_twin / run_flow /
enact_react). select_rule is PURE (twin + rules + memory -> the chosen rule),
trivially testable with hand-built GameState literals. core/ never imports apps/.
"""
from __future__ import annotations

import time
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, TypedDict

from core.engine.model import GameState

# A rule's `when` predicate: PURE over the live twin + the routine memory. The app
# supplies the closure (it owns what a twin field means); the engine only calls it.
# Returns True == this rule wants to fire THIS cycle.
#
# The memory holds TWO disjoint kinds of stamp, distinguished by KEY (never by
# value): once_key flags (a plain name -> bool True, "this once-rule is spent") and
# cooldown stamps (the namespaced `__cooldown__:<name>` -> float, the monotonic
# seconds of a rule's last successful fire). The `__cooldown__:` prefix keeps the
# two namespaces apart so no read site ever has to disambiguate bool-vs-float by
# value — it knows which it read by which key it read.
RoutineMemory = dict[str, bool | float]
When = Callable[[GameState, RoutineMemory], bool]

RuleKind = Literal["flow", "react"]


@dataclass
class Rule:
    """One routine rule: "when CONDITION, do ACTION, optionally ONCE".

    name      — a legible id (for logs / the dispatch trace).
    kind      — "flow" (run a named behaviour to completion) or "react" (delegate
                one cycle to the reactive policy).
    when      — the PURE predicate over (twin, memory); True == fire this cycle.
                The app owns the closure (twin-field semantics live in the coupler).
    flow      — the (behaviour_name, goal) pair to run when kind == "flow"; None for
                a react rule (the policy picks the act, not a named flow).
    once_key  — when set, this rule is SPENT once memory[once_key] is True (select
                skips it), and is MARKED done (memory[once_key]=True) after a
                SUCCESSFUL flow run. None == repeatable every cycle it fires.
    cooldown_secs — when set (> 0), this rule fires at most once per `cooldown_secs`
                wall-clock window: select skips it while less than that long has
                elapsed since its last SUCCESSFUL fire (the monotonic timestamp is
                stamped under `_cooldown_key(rule)`). The first fire (no stamp yet)
                is eligible immediately. None == no cooldown; <= 0 == always elapsed
                (every-cycle, like no cooldown). PERIODIC where once_key is one-shot;
                the two are INDEPENDENT and composable.
    """
    name: str
    kind: RuleKind
    when: When
    flow: tuple[str, str] | None = None
    once_key: str | None = None
    cooldown_secs: float | None = None


def _cooldown_key(rule: Rule) -> str:
    """The memory key holding a rule's last-successful-fire monotonic timestamp. The
    `__cooldown__:` prefix namespaces these float stamps DISJOINT from once_key flags
    (plain names -> bool), so select_rule and run_routine agree on ONE scheme and no
    read site disambiguates bool-vs-float by value."""
    return f"__cooldown__:{rule.name}"


def select_rule(twin: GameState, rules: list[Rule], memory: RoutineMemory,
                *, now: Callable[[], float] = time.monotonic) -> Rule | None:
    """PURE: the FIRST fireable rule given the live twin + the memory, else None.

    Walk `rules` in priority order (list order = priority). A rule is fireable when:
      * it is NOT already spent — a once_key rule with memory[once_key] True is
        skipped, and
      * it is NOT cooling down — a cooldown_secs (> 0) rule whose last fire was less
        than `cooldown_secs` ago (per `now()`) is skipped (no stamp yet -> eligible),
        and
      * its when(twin, memory) predicate returns True.
    PURE given the injected clock (tests pass a fake `now`; production uses a
    monotonic clock, immune to wall-clock jumps — we only diff two stamps). No
    device, no app, no I/O — the orchestrator (or a test) decides what to DO with
    the chosen rule."""
    for rule in rules:
        if rule.once_key is not None and memory.get(rule.once_key):
            continue
        if rule.cooldown_secs is not None and rule.cooldown_secs > 0:
            last = memory.get(_cooldown_key(rule))
            if (isinstance(last, (int, float)) and not isinstance(last, bool)
                    and (now() - last) < rule.cooldown_secs):
                continue
        if rule.when(twin, memory):
            return rule
    return None


# ---- the routine POLICY: which rules run, as DATA (not hardcoded control flow) ----
# A Rule is the IMPLEMENTATION (a predicate + an action, code). WHICH rules run, in
# what order, on/off — that is a declarative POLICY (data), so toggling/reordering a
# rule is a DATA edit, never surgery on the engine. This mirrors the project's
# "intention as DATA" Plans, applied to the in-game routine.
class RuleSpec(TypedDict):
    """One entry in a routine policy: a rule NAME + whether it is enabled. The policy
    is an ORDERED list of these (order = priority). The app owns a `name -> builder`
    registry (the rule library); compile_ruleset turns policy + registry into the
    live Rule list. Toggle a rule = flip `enabled` (or use apply_toggles) — no code."""
    name: str
    enabled: bool


# A rule builder: zero-arg (the app pre-binds its config/closures) -> a built Rule.
RuleBuilder = Callable[[], Rule]


def apply_toggles(policy: Sequence[RuleSpec], *,
                  enable: Collection[str] = (),
                  disable: Collection[str] = ()) -> list[RuleSpec]:
    """The policy with per-rule overrides applied (enable WINS over disable/default).
    The env/CLI layer maps e.g. SF_ROUTINE_ENABLE=go_lane / SF_ROUTINE_DISABLE=react
    into these sets, so an operator flips a rule WITHOUT touching code or the default
    policy. Order + membership are preserved; only `enabled` changes.

    SCOPE: this only flips the `enabled` of rules ALREADY in the policy — `enable`
    re-enables a default-OFF policy entry, it does NOT introduce a registry rule that
    the policy never listed (an unknown name no-ops). To make a registry rule
    reachable, add it to the policy (DEFAULT_RULESET) first."""
    en, dis = frozenset(enable), frozenset(disable)
    return [{"name": s["name"],
             "enabled": (s["name"] in en) or (s["enabled"] and s["name"] not in dis)}
            for s in policy]


def compile_ruleset(policy: Sequence[RuleSpec],
                    builders: Mapping[str, RuleBuilder]) -> list[Rule]:
    """POLICY (data) + the builder REGISTRY (code) -> the ordered, enabled Rule list.
    Walk the policy IN ORDER; for each ENABLED spec whose name is in the registry,
    build its Rule. Disabled specs are skipped; an unknown name is skipped (the rule
    library simply doesn't provide it). The ONLY thing that decides what runs is the
    policy data — the engine, the registry, and select_rule are untouched by a
    toggle."""
    rules: list[Rule] = []
    for spec in policy:
        if not spec["enabled"]:
            continue
        build = builders.get(spec["name"])
        if build is not None:
            rules.append(build())
    return rules


# ---- the injected I/O ports (deviceless core) -------------------------------
# read_twin    — capture+read_state -> a FRESH GameState (one short device job at
#                the service layer; a scripted value in tests).
# run_flow     — run a named sub-behaviour (name, goal) to COMPLETION; returns
#                success (typically wraps run_behaviour + an Outcome["ok"] read).
# enact_react  — delegate ONE policy cycle (policy.decide + the app's enact) for the
#                given twin; no return (the policy owns its own re-decision).
ReadTwin = Callable[[], Awaitable[GameState]]
RunFlow = Callable[[str, str], Awaitable[bool]]
EnactReact = Callable[[GameState], Awaitable[None]]
Settle = Callable[[float], Awaitable[None]]

# Tags that END the routine (game over / left the game): the loop returns. The app
# passes its own. `lobby` is included: the routine runs in_game, so a drop back to
# the lobby (a Dark-map wipe, a kick) means we left the game -> end promptly.
# `defeat` is now a REAL detected phase (assets/anchors/defeat.png — the lost-game
# "Quit Campaign" popup), so a wiped side ends the routine PROMPTLY here instead of
# spinning on `unknown` (which it did before the anchor existed: defeat read unknown,
# a WAIT_TAG, so the loop never stopped). main_menu/lan/lobby also catch every exit.
STOP_TAGS = frozenset({"defeat", "main_menu", "lan", "lobby"})
# Transient tags: settle + re-read, never dispatch a rule on them.
WAIT_TAGS = frozenset({"loading", "unknown"})
MAX_CYCLES = 1000          # default loop cap (a maintain-the-play loop)


@dataclass
class RoutineOutcome:
    """The structured result of a run_routine loop: WHY it ended + how many cycles
    it ran. `ended_reason` is one of "stopped" (hit a stop_tag), "max_cycles"
    (hit the cap), plus the tag that stopped it (or the last seen)."""
    ended_reason: str
    cycles: int
    tag: str
    fired: list[str] = field(default_factory=lambda: [])   # the dispatched rule names, in order


async def run_routine(read_twin: ReadTwin, run_flow: RunFlow,
                      enact_react: EnactReact, rules: list[Rule], memory: RoutineMemory,
                      *, settle: Settle, idle_settle: float = 2.0,
                      wait_settle: float = 1.0, react_settle: float = 1.0,
                      max_cycles: int = MAX_CYCLES,
                      stop_tags: frozenset[str] = STOP_TAGS,
                      wait_tags: frozenset[str] = WAIT_TAGS,
                      now: Callable[[], float] = time.monotonic) -> RoutineOutcome:
    """Drive the routine: each cycle read a FRESH twin, dispatch the top fireable
    rule, update the one-time memory; until a stop_tag ends it or the cap is hit.

    Per cycle:
      twin = await read_twin()
      * twin.tag in stop_tags -> the game ended / we left it -> RETURN ("stopped").
      * twin.tag in wait_tags -> transient (loading/unknown) -> settle + re-read,
        no dispatch.
      * select_rule(twin, rules, memory):
          - None             -> nothing fires -> idle settle + re-read.
          - kind == "flow"   -> ok = await run_flow(*rule.flow); if ok: rule.once_key
                                -> memory[once_key] = True (spent), AND
                                rule.cooldown_secs -> memory[_cooldown_key] = now()
                                (the cooldown window re-arms from this fire).
          - kind == "react"  -> await enact_react(twin) (one policy cycle).

    The clock `now` (default monotonic) is forwarded into select_rule and used to
    stamp cooldown fires, so a test drives both gating + stamping from ONE injected
    clock (no real sleeping). Cooldown is scoped to FLOW rules: react has no ok
    signal, so a react rule's cooldown_secs is left unstamped (gating still applies
    on any pre-seeded stamp, but the loop never re-arms it).

    Bounded by max_cycles (hitting it returns "max_cycles" — the normal end of a
    maintain loop, not a failure). Only the injected callables touch the world; the
    loop itself is pure control flow."""
    fired: list[str] = []
    tag = ""
    for cycle in range(1, max_cycles + 1):
        twin = await read_twin()
        tag = twin["tag"]
        if tag in stop_tags:
            return RoutineOutcome("stopped", cycle, tag, fired)
        if tag in wait_tags:
            await settle(wait_settle)
            continue

        rule = select_rule(twin, rules, memory, now=now)
        if rule is None:
            await settle(idle_settle)
            continue

        fired.append(rule.name)
        # Explicit dispatch on KIND (never infer from flow presence): a misconfigured
        # flow rule with no payload raises loudly rather than silently reacting.
        if rule.kind == "react":
            await enact_react(twin)
            # Pace the loop: a react cycle can be a no-op (policy idle -> enact does
            # nothing) — settle so an idle react doesn't busy-spin fresh captures.
            await settle(react_settle)
        elif rule.flow is not None:
            ok = await run_flow(rule.flow[0], rule.flow[1])
            if ok:
                if rule.once_key is not None:
                    memory[rule.once_key] = True
                if rule.cooldown_secs is not None:
                    memory[_cooldown_key(rule)] = now()
        else:
            raise ValueError(f"flow rule {rule.name!r} has no flow payload")
    return RoutineOutcome("max_cycles", max_cycles, tag, fired)
