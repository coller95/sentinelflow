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

_SVC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # lib/service
if _SVC not in sys.path:
    sys.path.insert(0, _SVC)

from core.fleet import FleetClient  # noqa: E402
from core.sfctl import JSON  # noqa: E402

# repo root holds the `sf` entrypoint (lib/service -> ../.. -> repo root).
ROOT = os.path.dirname(os.path.dirname(_SVC))
SF = os.path.join(ROOT, "sf")
# Orchestration is invoked DIRECTLY (control, not `sf` verbs): the single-instance
# autopilot, the cross-instance recon, and the autonomous offline self-play are
# named PLANS run through one generic runner — spawn the WC3 CLI entry
# (apps/wc3/run.py <plan> ...). Lifecycle (up/down) still shells `sf`.
PY = sys.executable
RUN = os.path.join(_SVC, "apps", "wc3", "run.py")


def _spawn(cmd: list[str]) -> None:
    """Fire-and-forget a long-running/slow command (boot, autopilot, recon) so the
    HTTP request returns immediately."""
    subprocess.Popen(cmd, start_new_session=True,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _run_sf(args: list[str]) -> None:
    """A quick lifecycle `sf` call (up/down), waited (bounded)."""
    subprocess.run([SF, *args], check=False,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)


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

    def recon(self, host: str, ho: str, join: str, jo: str) -> None:
        """A cross-instance host+join session — spawn run.py recon (detached)."""
        _spawn([PY, RUN, "recon", host, ho, join, jo])

    def offline(self, host: str, ho: str, join: str, jo: str) -> None:
        """Autonomous offline self-play — spawn run.py play (detached): the SAME
        2-instance roster as recon, then hand the host off to the in-game routine."""
        _spawn([PY, RUN, "play", host, ho, join, jo])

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

    def up(self, name: str, octet: str) -> None:
        """Lifecycle: `sf up N K` (slow boot), detached."""
        _spawn([SF, "up", name, octet])

    def down(self, name: str) -> None:
        """Lifecycle: `sf down N`, waited (bounded)."""
        _run_sf(["down", name])
