#!/usr/bin/env python3
"""fleet.py — FleetClient: the multi-instance fan-out client (app-agnostic).

The control tier already has per-flow clients (orchestrate.py for recon, play.py
for the single-instance autopilot). A fleet dashboard needs the same thing one
level wider: read + drive N per-instance services AT ONCE. FleetClient is that
primitive — it discovers the live instances (the URL files each service writes),
holds one InstanceClient each, and fans out reads CONCURRENTLY (a slow/own service
must not stall the others) so a dashboard can render the whole fleet in one tick.

App-agnostic: it speaks only the generic service endpoints (/health, /phase,
/behaviour, /shot) — no WC3 knowledge. Control actions that ARE app-specific
(e.g. `sf play`) are invoked by the dashboard via the `sf` entrypoint, not here.
"""
from __future__ import annotations

import glob
import os
from concurrent.futures import ThreadPoolExecutor

from core.sfctl import JSON, URL_DIR, InstanceClient


def discover() -> list[str]:
    """The names of UP instances — those whose service wrote a URL file to
    $XDG_RUNTIME_DIR/sf-<name>.url. Sorted. (Down/provisioned-but-not-running
    instances have no URL file; the dashboard can merge `sf list` if it wants
    those, but the live fleet is exactly the ones answering.)"""
    out: list[str] = []
    prefix, suffix = "sf-", ".url"
    for f in sorted(glob.glob(os.path.join(URL_DIR, f"{prefix}*{suffix}"))):
        b = os.path.basename(f)
        out.append(b[len(prefix):-len(suffix)])
    return out


class FleetClient:
    """N InstanceClients with concurrent fan-out. `names` pins a fixed set; None
    re-discovers the live instances on every call (so newly-booted ones appear and
    torn-down ones drop without restarting the dashboard)."""

    def __init__(self, names: list[str] | None = None) -> None:
        self._names = names
        self._clients: dict[str, InstanceClient] = {}

    def names(self) -> list[str]:
        return list(self._names) if self._names is not None else discover()

    def client(self, name: str) -> InstanceClient:
        c = self._clients.get(name)
        if c is None:
            c = InstanceClient(name)
            self._clients[name] = c
        return c

    def status(self, timeout: float = 5.0) -> list[JSON]:
        """One status row per live instance, gathered CONCURRENTLY: phase + current
        behaviour. An unreachable instance yields {up: False, error}. Ordered by
        name (stable display)."""
        names = self.names()
        if not names:
            return []

        def one(n: str) -> JSON:
            return self._one_status(n, timeout)

        with ThreadPoolExecutor(max_workers=len(names)) as ex:
            return list(ex.map(one, names))

    def _one_status(self, name: str, timeout: float) -> JSON:
        c = self.client(name)
        try:
            ph = c.get_json("/phase", timeout=timeout)
        except Exception as e:                       # service down / not yet up
            return {"name": name, "up": False, "error": str(e)}
        beh_name: object = None
        beh_state: object = None
        try:
            beh = c.get_json("/behaviour", timeout=timeout)
            beh_name, beh_state = beh.get("name"), beh.get("state")
        except Exception:
            pass                                     # no behaviour yet — fine
        return {"name": name, "up": True,
                "phase": ph.get("phase"), "score": ph.get("score"),
                "behaviour": beh_name, "behaviour_state": beh_state}

    def shot(self, name: str, timeout: float = 10.0) -> bytes:
        """Proxy one instance's current frame (PNG bytes)."""
        return self.client(name).req("GET", "/shot", timeout=timeout).read()
