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


# ---- the IntentBoard: per-instance, MUTABLE runtime toggle + status ----------
# The dashboard writes `enabled` (an intent on/off checkbox); the routine writes
# `status` + `meta` each cycle. It is the SEPARATE namespace from RoutineMemory:
# memory holds once_key flags + cooldown stamps (the rule engine's bookkeeping);
# the board holds the operator-facing on/off + the live status of each named rule.
# Mixing them would corrupt the once/cooldown namespaces, so they stay disjoint —
# the board is a pure runtime overlay keyed by rule NAME.
#
# Status values (per the spec):
#   disabled — board.enabled[name] is False (toggled off; the rule is filtered out
#              of the candidate list this cycle, so select_rule never sees it).
#   active   — the rule was DISPATCHED this cycle (it is the one fireable rule).
#   done     — a once_key rule whose once_key has latched True in memory (spent).
#   pending  — enabled, not done, not dispatched (when() not yet true / cooling down).
#   error    — its last flow run returned not-ok (a failed dispatch).
#
# Mutated ONLY on the asyncio event loop (single device worker; pure dict writes),
# so no lock is needed. Seeded from the compiled rule-name list at routine start.
IntentStatus = Literal["disabled", "pending", "active", "done", "error"]


class IntentMeta(TypedDict):
    """Per-intent run metadata the routine stamps: the monotonic time of the last
    fire (None before any), the cumulative fire count, and a free-form detail string
    (Stage 3 fills it — gold sent / hero name; "" for now)."""
    last_fired: float | None
    count: int
    detail: str


def _fresh_meta() -> IntentMeta:
    return {"last_fired": None, "count": 0, "detail": ""}


@dataclass
class IntentBoard:
    """The per-instance runtime toggle + status surface for a routine's rules.

    enabled — intent NAME -> on/off (the dashboard writes this; the routine reads
              it each cycle to gate dispatch).
    status  — intent NAME -> the live IntentStatus the routine writes each cycle.
    meta    — intent NAME -> IntentMeta; the routine stamps last_fired (monotonic)
              + bumps count on each fire.

    seed(names) builds all three dicts for a fresh rule-name list (every name
    enabled True, status pending, zeroed meta) — the only constructor the service
    uses. The board is otherwise mutated in place by the routine + the toggle API."""
    enabled: dict[str, bool] = field(default_factory=lambda: {})
    status: dict[str, str] = field(default_factory=lambda: {})
    meta: dict[str, IntentMeta] = field(default_factory=lambda: {})

    @classmethod
    def seed(cls, names: Sequence[str]) -> "IntentBoard":
        """A fresh board for the given rule names: all enabled True, status pending,
        meta zeroed. Names are the COMPILED rule names (data handed in by the app),
        so core/ never imports the app's ruleset."""
        return cls(
            enabled={n: True for n in names},
            status={n: "pending" for n in names},
            meta={n: _fresh_meta() for n in names},
        )

    def reset_status(self, names: Sequence[str]) -> None:
        """Reset STATUS + meta for `names` to a fresh baseline WHILE PRESERVING the
        existing enabled flags — the per-run reset _start_simple needs (vs the
        classmethod seed, which forces every enabled back to True and so would
        silently un-disable an operator's per-instance toggles on every fire).

        For each name: keep its current enabled flag (a name not yet tracked is
        added as enabled True), set status pending, and zero its meta (drop stale
        last_fired/count from a prior run). Pure dict ops — names absent from
        `names` are left untouched (the board is keyed share/pick/send_money and the
        rule set is stable, so this just refreshes the live keys)."""
        for n in names:
            self.enabled.setdefault(n, True)
            self.status[n] = "pending"
            self.meta[n] = _fresh_meta()

    def is_enabled(self, name: str) -> bool:
        """Whether `name` is toggled on (default True for an unseeded name, so a
        rule absent from the board still runs — the board only ever DISABLES)."""
        return self.enabled.get(name, True)

    def set_enabled(self, name: str, on: bool) -> None:
        """Flip one intent's enabled flag (the POST /intents write). Takes effect on
        the NEXT routine cycle (the loop re-reads the board each cycle)."""
        self.enabled[name] = on

    def mark_fired(self, name: str, now: float) -> None:
        """Record a DISPATCH of `name`: status active + last_fired/count meta. Called
        by run_routine the moment a rule is selected to dispatch — BEFORE the flow runs
        — so `count` is the number of DISPATCH ATTEMPTS, not of successful fires (a flow
        that returns not-ok still counted, then overwrites status to `error`). This is
        intentional: the dashboard's `count`/`last_fired` reflect "how often the engine
        tried this intent", and the `error` badge separately signals the last attempt
        failed. (Move the bump into the flow-ok branch if it should mean successes.)"""
        self.status[name] = "active"
        m = self.meta.setdefault(name, _fresh_meta())
        m["last_fired"] = now
        m["count"] += 1


def _rule_done(rule: Rule, memory: RoutineMemory) -> bool:
    """A once_key rule whose key has latched True in memory is DONE (spent). Reads
    memory — NOT a 'did we dispatch it this session' counter — so a mid-game resume
    (when_share/when_pick LATCH the once_key when hero_present reads True, without
    running the flow) correctly reports `done`. A rule with no once_key (send_money)
    is NEVER done — its status is active/pending only."""
    return rule.once_key is not None and memory.get(rule.once_key) is True


def _board_refresh(board: IntentBoard, rules: list[Rule], memory: RoutineMemory) -> list[Rule]:
    """Reconcile the board against the live rules + memory, and return the ENABLED,
    not-yet-done candidate list select_rule should see this cycle. PURE bookkeeping
    (no device): for every rule the board tracks it writes a baseline status —
    `disabled` (toggled off) / `done` (once_key latched) / `pending` (enabled, not
    done) — and the loop later overwrites the chosen rule to `active`. A disabled or
    done rule is FILTERED OUT of the candidate list so select_rule (kept pure) never
    sees it, and its cooldown/once memory is left untouched (re-enabling resumes it
    cleanly next cycle). Rules absent from the board default to enabled.

    STICKY ERROR: an existing `error` on an enabled, not-done rule is PRESERVED (not
    reset to `pending`) so a failed flow's status survives until the rule next
    DISPATCHES — `mark_fired` overwrites it to `active` on the next dispatch, and a
    re-run that succeeds leaves it `active` (the flow-ok path never re-writes error).
    Without this the badge flickered error->pending on the very next cycle, before any
    re-attempt, hiding the failure from the dashboard's ~2.5s poll."""
    candidates: list[Rule] = []
    for rule in rules:
        if not board.is_enabled(rule.name):
            board.status[rule.name] = "disabled"
            continue
        if _rule_done(rule, memory):
            board.status[rule.name] = "done"
            continue
        # enabled + not-done: keep a prior `error` sticky (it clears on the next
        # dispatch via mark_fired -> active); else baseline pending (the loop
        # overwrites the dispatched rule to active, or a failed flow to error).
        board.status[rule.name] = (
            "error" if board.status.get(rule.name) == "error" else "pending")
        candidates.append(rule)
    return candidates


async def run_routine(read_twin: ReadTwin, run_flow: RunFlow,
                      enact_react: EnactReact, rules: list[Rule], memory: RoutineMemory,
                      *, settle: Settle, idle_settle: float = 2.0,
                      wait_settle: float = 1.0, react_settle: float = 1.0,
                      max_cycles: int = MAX_CYCLES,
                      stop_tags: frozenset[str] = STOP_TAGS,
                      wait_tags: frozenset[str] = WAIT_TAGS,
                      board: IntentBoard | None = None,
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

    `board` (an optional IntentBoard) is the runtime toggle + status overlay: each
    cycle it gates dispatch (a board-disabled rule is filtered out of select_rule's
    candidate list — so a dashboard checkbox takes effect NEXT cycle without touching
    the once/cooldown memory) and records each rule's live status (disabled/pending/
    active/done/error) + meta (last_fired/count). board None (the default) leaves the
    loop byte-for-byte identical — select over the full rule list, no status writes —
    so the existing full routine + all current tests are unchanged.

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

        # The IntentBoard (when present) is the runtime toggle + status overlay: each
        # cycle it writes a baseline status for every tracked rule (disabled/done/
        # pending) and hands back ONLY the enabled, not-done candidates — so a toggled-
        # off rule is filtered out of select_rule (kept pure) without disturbing its
        # once/cooldown memory. board None -> unchanged: select over the full list, no
        # status writes (full back-compat for the existing routine + tests).
        candidates = _board_refresh(board, rules, memory) if board is not None else rules
        rule = select_rule(twin, candidates, memory, now=now)
        if rule is None:
            await settle(idle_settle)
            continue

        fired.append(rule.name)
        if board is not None:
            board.mark_fired(rule.name, now())   # status active + meta last_fired/count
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
            elif board is not None:
                board.status[rule.name] = "error"   # the flow run returned not-ok
        else:
            raise ValueError(f"flow rule {rule.name!r} has no flow payload")
    return RoutineOutcome("max_cycles", max_cycles, tag, fired)
