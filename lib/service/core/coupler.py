#!/usr/bin/env python3
"""coupler.py — the Coupler seam (app-agnostic).

A Coupler is the ONE object that carries all app (game) knowledge into the
otherwise app-agnostic service. core/ holds the engines (detect/affordance/
behaviour) and the transport (service/worker/control/xinput/sway/sfctl); the
Coupler binds those engines to a specific app's data — its anchors, phase rules,
intent tables, and named-behaviour flows.

The service resolves a Coupler at startup via `load_coupler(SF_APP)` (default
"wc3") and drives everything game-specific through it: `coupler.load()` preloads
anchors on the worker thread, `coupler.perceive(frame, screen)` returns a
Situation, `coupler.phase(frame)` returns the (tag, score, Found) the /phase
payloads are rebuilt from, `coupler.flow(name, goal)` returns the (planner, goal,
guard) for a named behaviour, and `coupler.wait_tags` are the transient tags
run_behaviour waits out.

HARD BOUNDARY: core/ NEVER statically imports apps/. `load_coupler` imports the
app coupler LAZILY (inside the function body), so the static import graph of
core/ stays free of any apps/ dependency — the engines remain reusable by any
app, and a `grep -rn "apps" core/` shows only that one lazy import.
"""
from __future__ import annotations

from typing import Protocol

from core.device.sway import WindowMatch
from core.engine.affordance import Situation
from core.engine.behaviour import Effector, GuardFn, Planner
from core.engine.detect import Found
from core.engine.model import Decision, GameState
from core.engine.perceive import Observation
from core.engine.routine import Rule


class Coupler(Protocol):
    """The app seam the service drives. An implementation (e.g. WC3Coupler) holds
    the app's preloaded anchors + data tables and binds the core engines to them."""

    wait_tags: frozenset[str]
    window_match: WindowMatch   # app window identity for core.sway.Sway()

    def load(self) -> None:
        """Preload the app's anchor templates. Called ONCE at startup INSIDE the
        worker job (thread-affine cv2), before any perceive/phase call."""
        ...

    def perceive(self, frame: str, screen: tuple[int, int]) -> Situation:
        """One frame -> the affordance Situation (the decision move-set)."""
        ...

    def see(self, frame: str, screen: tuple[int, int],
            query: str | None) -> list[Observation]:
        """One frame -> DISCOVERED Observations (the SEE harness). The app owns
        which Perceiver backend runs (template/VLM/NN) — the engine never knows.
        `query` narrows to one label; None reports everything. {} of sprites ->
        []; an app with no Perceiver may return []."""
        ...

    def phase(self, frame: str) -> tuple[str, float, Found]:
        """One frame -> (phase tag, score, the underlying anchor dict). The
        service rebuilds the /phase json|anchor|actions payloads from this."""
        ...

    def read_state(self, frame: str, screen: tuple[int, int]) -> GameState:
        """One frame -> the GameState twin (a typed model of the visible game,
        updated from the frame). Cheap-CV fields are filled; what a single frame
        can't read stays None (honest UNKNOWN)."""
        ...

    def decide(self, state: GameState, hero: str) -> list[Decision]:
        """The twin -> the recommended actions (the situation->decision layer). The
        app owns the policy (apps/wc3/policy.decide); pure over the GameState. `hero`
        selects which hero's ability policy applies (the routine threads its hero).
        core/ has no notion of a default hero (that's app data) — every call site
        must resolve + pass one explicitly; an implementation may keep its own
        default (e.g. WC3Coupler.decide's "frog") and still satisfy this Protocol."""
        ...

    def flow(self, name: str, goal: str) -> tuple[Planner, str, GuardFn]:
        """A named behaviour -> its (planner, resolved goal, guard_fn)."""
        ...

    def routine_rules(self, spec: str) -> tuple[list[Rule], str]:
        """A routine `spec` -> (the app's prioritized core.engine.routine.Rule list,
        the resolved hero). The service drives run_routine over the rules the same way
        it asks for flow() — so core/ stays app-agnostic (the rule data + predicates
        live in the app coupler) — and threads the hero into the react path."""
        ...

    def simple_routine_rules(self, spec: str) -> tuple[list[Rule], str]:
        """A routine `spec` -> (the app's SIMPLE, runtime-toggleable Rule list, the
        resolved hero). The sibling of routine_rules for the dashboard `simple` mode:
        a smaller, reliability-first ruleset the service drives with an IntentBoard
        (seeded from these rule names) so each intent is on/off + status-tracked at
        runtime. core/ stays app-agnostic — the ruleset DATA lives in the coupler."""
        ...

    def pickable_heroes(self) -> list[str]:
        """The app's selectable hero roster (distinct pick-ready names) — the
        dashboard hero dropdown reads this so the daemon stays app-agnostic. The
        first entry is the default. Empty for an app with no hero concept."""
        ...

    async def enact(self, decision: Decision, effector: Effector) -> None:
        """Execute ONE Decision on the device — the actor's act seam (core.actor's
        loop injects this so the engine stays app-agnostic; the app owns the
        Decision->device-ops mapping). No-op for non-enactable actions."""
        ...

    def option_state_regions(self) -> dict[str, tuple[float, float, float, float]]:
        """The app's STATE-detector evidence regions (NORMALIZED [0,1]), sampled
        by perceive() into Situation["state"] so the unified Option model's
        state-gated can/cannot options have evidence even with no planner running.
        {} for an app with no state options. The engine never knows what a region
        means — only the app does."""
        ...


def load_coupler(name: str = "wc3") -> Coupler:
    """Resolve a Coupler by app name (default "wc3").

    The app coupler is imported LAZILY here (not at module top) so core/ keeps a
    static import graph free of any apps/ dependency — the engines stay reusable
    and the core->apps boundary holds (a grep of core/ finds 'apps' only on this
    line)."""
    if name == "wc3":
        from apps.wc3.coupler import WC3Coupler
        return WC3Coupler()
    raise ValueError(f"unknown app {name!r} (want wc3)")
