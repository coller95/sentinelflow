#!/usr/bin/env python3
"""controller.py — the daemon brain: fleet + control actions (no HTTP).

The Controller holds a FleetClient and exposes the control actions the daemon
surfaces over HTTP: status/shot reads (fan-out via the fleet), per-instance
behaviour proxying, and the long-running spawns (play/recon autopilots) plus
lifecycle (up/down). It is app-agnostic — orchestration is run by spawning the
WC3 CLI entry (apps/wc3/run.py) BY PATH and lifecycle shells the `sf`
entrypoint; it never imports apps/.

This is the brain; daemon.py is the thin HTTP/UI shell that delegates here.
"""
from __future__ import annotations

import os
import subprocess
import sys
import urllib.error
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

_SVC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # lib/service
if _SVC not in sys.path:
    sys.path.insert(0, _SVC)

from core.fleet import FleetClient  # noqa: E402
from core.sfctl import JSON  # noqa: E402

# repo root holds the `sf` entrypoint (lib/service -> ../.. -> repo root).
ROOT = os.path.dirname(os.path.dirname(_SVC))
SF = os.path.join(ROOT, "sf")
# The split is deliberate, not a shortcut: lifecycle (up/down) needs root/netns/
# shell plumbing (bootstrap, bridges, prefixes) that only the `sf` CLI owns, so it
# delegates there. Orchestration (the single-instance autopilot, cross-instance
# recon, autonomous offline self-play) is pure python with no privileged setup, so
# it spawns the app's CLI entry directly — one generic runner driving named PLANS
# (apps/<SF_APP>/run.py <plan> ...). SF_APP picks the app the same way service.py
# does (default wc3); no core -> apps import, just a resolved subprocess path.
PY = sys.executable
RUN = os.path.join(_SVC, "apps", os.environ.get("SF_APP", "wc3"), "run.py")


def _spawn(cmd: list[str]) -> None:
    """Fire-and-forget a long-running/slow command (boot, autopilot, recon) so the
    HTTP request returns immediately."""
    subprocess.Popen(cmd, start_new_session=True,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _run_sf(args: list[str]) -> None:
    """A quick lifecycle `sf` call (up/down), waited (bounded)."""
    subprocess.run([SF, *args], check=False,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)


def _fanout(names: list[str], fn: Callable[[str], None]) -> None:
    """Run `fn(name)` for every name CONCURRENTLY (one worker per name), the same
    discipline FleetClient.status() uses. For the fire-and-forget fleet toggles
    (toggle_all / simple_all): a single hung/slow instance must not serialize behind
    the others and stall the whole dashboard click. `fn` MUST swallow its own per-
    instance errors (these are best-effort fleet writes); _fanout only parallelizes."""
    if not names:
        return
    with ThreadPoolExecutor(max_workers=len(names)) as ex:
        list(ex.map(fn, names))


class Controller:
    """The daemon brain: a FleetClient plus the control actions the daemon exposes."""

    def __init__(self, fleet: FleetClient | None = None) -> None:
        self._fleet = fleet if fleet is not None else FleetClient()

    def status(self) -> list[JSON]:
        """The fleet status list (concurrent fan-out)."""
        return self._fleet.status()

    def shot(self, name: str) -> bytes:
        """That instance's current frame as PNG bytes."""
        return self._fleet.shot(name)

    def state(self, name: str) -> JSON:
        """That instance's GameState twin (proxy its /state via the fleet)."""
        return self._fleet.client(name).get_json("/state", timeout=10)

    def decide(self, name: str) -> JSON:
        """That instance's recommended actions — the twin->decision layer (proxy
        its /decide via the fleet). Returns {state, decisions}."""
        return self._fleet.client(name).get_json("/decide", timeout=10)

    def play(self, name: str) -> None:
        """The single-instance autopilot — spawn run.py game (detached)."""
        _spawn([PY, RUN, "game", name])

    def recon(self, roster: list[str]) -> None:
        """A cross-instance host+join session — spawn run.py recon (detached).
        `roster` is a CONTIGUOUS positional prefix of [host, ho, join, jo] (0-4
        elements); anything omitted is left for run.py's own argv defaults (sf1 11
        sf2 12) to fill in — the daemon does not duplicate them."""
        _spawn([PY, RUN, "recon", *roster])

    def offline(self, roster: list[str]) -> None:
        """Autonomous offline self-play — spawn run.py play (detached): the SAME
        2-instance roster shape as recon, then hand the host off to the in-game
        routine. `roster` is the same contiguous [host, ho, join, jo] prefix as
        recon()."""
        _spawn([PY, RUN, "play", *roster])

    def behaviour(self, name: str, b: str, goal: str | None = None) -> None:
        """Proxy a behaviour trigger to the instance's REST service via the fleet."""
        body: JSON = {"name": b}
        if goal:
            body["goal"] = goal
        self._fleet.client(name).post("/behaviour", body, timeout=10)

    def act(self, name: str, max_steps: int | None = None,
            settle: float | None = None) -> JSON:
        """Start the twin actor loop (decide->enact) on that instance — proxy
        POST /act via the fleet. Returns the 202 job (status polls /behaviour)."""
        body: JSON = {}
        if max_steps is not None:
            body["max_steps"] = max_steps
        if settle is not None:
            body["settle"] = settle
        return self._fleet.client(name).post("/act", body, timeout=10)

    # ---- the SIMPLE routine + IntentBoard (Stage-1 runtime-toggleable intents) ----
    def intents(self, name: str) -> JSON:
        """One instance's IntentBoard view (proxy its GET /intents via the fleet):
        {intents:[{name,enabled,status,last_fired,count,detail}], running}."""
        return self._fleet.client(name).get_json("/intents", timeout=10)

    def toggle(self, name: str, intent: str, enabled: bool) -> None:
        """Flip one intent on/off on one instance (proxy POST /intents {name,enabled};
        takes effect next routine cycle)."""
        self._fleet.client(name).post("/intents", {"name": intent, "enabled": enabled},
                                      timeout=10)

    def set_hero(self, name: str, hero: str) -> None:
        """Set the per-instance SIMPLE hero on one instance (proxy POST /hero {hero};
        validated server-side against the pickable roster). Takes effect on the next
        'start simple'; the pickable list + the current selection come back on GET
        /intents (hero/heroes)."""
        self._fleet.client(name).post("/hero", {"hero": hero}, timeout=10)

    def toggle_all(self, intent: str, enabled: bool) -> None:
        """Fan a single-intent toggle out to EVERY live instance, CONCURRENTLY. Per-
        instance errors are SWALLOWED (a down/unreachable instance must not 500 the
        fleet-wide call) — the same robustness FleetClient.status() relies on. Fanned
        out via _fanout (a worker per instance) so one hung instance's 10s timeout
        can't serialize behind the others and stall the dashboard's fleet-bar click."""
        def flip(n: str) -> None:
            try:
                self.toggle(n, intent, enabled)
            except Exception:                        # down / unreachable / no board
                pass
        _fanout(self._fleet.names(), flip)

    def simple(self, name: str) -> None:
        """Fire the SIMPLE routine on one instance (proxy POST /behaviour
        {name:"simple"}). ONLY a 409 (a routine already running) is tolerated — it
        means simple is already live, not an error. Any OTHER failure (a down instance,
        a 5xx, a genuine 4xx) PROPAGATES so the single-instance /api/simple?name=N
        surfaces it (the daemon turns the raise into a 502). simple_all() — the
        fleet-wide fire — swallows everything instead (one down instance must not fail
        the whole click); this narrow path keeps the single-instance call honest."""
        try:
            self._fleet.client(name).post("/behaviour", {"name": "simple"}, timeout=10)
        except urllib.error.HTTPError as e:
            if e.code != 409:                        # only already-running is benign
                raise

    def simple_all(self) -> None:
        """Fire the SIMPLE routine on EVERY live instance ("start simple (all)").
        ALL per-instance errors are swallowed here (one down instance must not fail the
        fleet click); a 409 just means that instance is already running simple. (simple()
        itself only swallows 409 so the single-instance call stays honest — so we wrap
        each call to swallow the rest at the fleet level.) Fanned out CONCURRENTLY so a
        hung instance can't stall the click — see _fanout."""
        def fire(n: str) -> None:
            try:
                self.simple(n)
            except Exception:                        # down / 5xx / genuine 4xx
                pass
        _fanout(self._fleet.names(), fire)

    def up(self, name: str, octet: str) -> None:
        """Lifecycle: `sf up N K` (slow boot), detached."""
        _spawn([SF, "up", name, octet])

    def down(self, name: str) -> None:
        """Lifecycle: `sf down N`, waited (bounded)."""
        _run_sf(["down", name])
