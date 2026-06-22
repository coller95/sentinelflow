#!/usr/bin/env python3
"""runner.py — the ONE generic Plan + Runner (app-agnostic, NO apps import).

There is one idea behind both the single-instance autopilot and the cross-instance
recon: execute an ordered list of steps over 1+ per-instance services, where each
step optionally boots an instance, kicks a named behaviour over HTTP, and gates on
a phase tag. The Plan is the INTENTION as DATA; this Runner is the (app-agnostic)
executor. The two former runners (play.py + orchestrate.py) collapse into this.

The Runner is a CLIENT of N per-instance services (owns no devices). It is plain
synchronous: it owns no event loop and no devices, it just sequences blocking HTTP
to the per-instance services via `sfctl.InstanceClient` (the shared HTTP half).

A Plan is a `list[Step]`; a roster maps an instance REF (e.g. "self", "host",
"join") to a concrete `(name, octet)`. `run_plan(plan, roster)` walks the steps in
order against the resolved clients — preserving any cross-instance ordering the
plan encodes (e.g. recon's joiner-in-before-host-start, which holds by step order).

The HTTP client helpers (Client protocol, make_client, sh_up, tag_of, wait_tag,
run_behaviour, Outcome, the timeout tunables + NOT_JOINED) moved here from
orchestrate.py — this is now their single home.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Protocol, cast
from urllib.error import URLError

# What a SOCKET TIMEOUT on the per-instance HTTP looks like, end to end: the
# InstanceClient uses urllib, which on a read/connect timeout raises either the
# builtin TimeoutError (== socket.timeout, an OSError subclass) directly, or wraps
# it in urllib.error.URLError (whose .reason is the socket.timeout). Catching
# (TimeoutError, URLError, OSError) covers all three: socket timeouts (TimeoutError
# / OSError) AND the urllib wrapper (URLError, which is NOT an OSError subclass).
# These are the ONLY errors run_behaviour treats as "keep polling / graceful" — any
# OTHER exception still propagates so a real failure is never silently swallowed.
_TIMEOUT_ERRORS: tuple[type[BaseException], ...] = (TimeoutError, URLError, OSError)

# add lib/service (the package root) so `from core.sfctl import ...` resolves
# whether we are run as a script or imported in a test.
_SVC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # lib/service
if _SVC not in sys.path:
    sys.path.insert(0, _SVC)

from core.sfctl import JSON, InstanceClient  # noqa: E402

# repo root holds the `sf` entrypoint (lib/service -> ../.. -> repo root).
ROOT = os.path.dirname(os.path.dirname(_SVC))
SF = os.path.join(ROOT, "sf")

# Tunables (env-overridable, mirroring recon.sh's BOOT/JOIN/LOAD timeouts + POLL).
POLL = float(os.environ.get("POLL", "3"))               # seconds between phase polls
BOOT_TIMEOUT = float(os.environ.get("BOOT_TIMEOUT", "45"))   # `sf up` detached; WC3 boots ~18s
JOIN_TIMEOUT = float(os.environ.get("JOIN_TIMEOUT", "20"))   # joiner leaves `lan` within this
LOAD_TIMEOUT = float(os.environ.get("LOAD_TIMEOUT", "60"))   # map load -> in_game after Start

# tags that mean "still on the LAN screen / not joined" (recon.sh's `!lan` skips
# both lan and a transient dialog before counting the joiner as in).
NOT_JOINED = ("lan", "dialog")

# The behaviour Outcome shape (a loose alias — we only consume `ok`; the rest are
# advisory and may be absent on a fake/early track-1 route, so not the strict
# TypedDict). The runner only ever sees the JSON over HTTP, never behaviour.py.
Outcome = JSON


class Client(Protocol):
    """The slice of InstanceClient the runner drives — so a test can inject a fake
    without a live service. InstanceClient satisfies this structurally."""
    name: str

    def get_json(self, path: str, timeout: float = ...) -> JSON: ...
    def post(self, path: str, body: JSON, timeout: float = ...) -> JSON: ...


# the client factory is a module attribute so tests can monkeypatch it (replace
# InstanceClient construction with a fake) without a live URL file on disk.
def make_client(name: str) -> Client:
    return InstanceClient(name)


def _log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def sh_up(name: str, octet: int) -> None:
    """Provision + launch one instance — stays SHELL (instance.sh), it is infra.
    `sf up` is idempotent-ish and detached; the boot gate waits for main_menu.
    Module-level (not private) so a test can stub it without reportPrivateUsage.

    SF_NO_LIFECYCLE=1 skips the shell-out entirely: under Docker the lifecycle is
    owned by the container runtime (compose), not the daemon — instances are
    already up, so `sf up` (netns/prefix) would both fail and be wrong. The boot
    step's `until main_menu` gate still confirms the instance is actually live."""
    if os.environ.get("SF_NO_LIFECYCLE") == "1":
        _log(f">> [{name}] SF_NO_LIFECYCLE=1 — skip `sf up` (docker owns lifecycle)")
        return
    subprocess.run([SF, "up", name, str(octet)], check=True)


def tag_of(c: Client) -> str:
    """The instance's current phase label (the advisory `tag`). '' on error so a
    transient service hiccup reads as 'not yet there' rather than crashing."""
    try:
        return str(c.get_json("/phase").get("phase", ""))
    except Exception:
        return ""


def wait_tag(c: Client, want: str, timeout: float) -> bool:
    """Poll until `c`'s tag == want (or, if want is '!lan', until it is anything
    other than lan/dialog). True on match, False on timeout. Mirrors recon.sh's
    wait_phase, including the `!lan` 'left the screen' semantics."""
    end = time.time() + timeout
    while time.time() < end:
        p = tag_of(c)
        if want == "!lan":
            if p and p not in NOT_JOINED:
                return True
        elif p == want:
            return True
        time.sleep(POLL)
    return False


def run_behaviour(c: Client, name: str, goal: str | None = None,
                  timeout: float = 300) -> Outcome:
    """Kick an in-service behaviour and block until it terminates.

    POST /behaviour {name, goal?} starts the saga and returns 202 {job, name,
    state:"running"} (one behaviour per instance). We then poll the current
    status via GET /behaviour?wait=1 (long-polls server-side, capped) until our
    job leaves 'running'. Returns the Outcome dict (at least {ok: bool})."""
    body: JSON = {"name": name}
    if goal is not None:
        body["goal"] = goal
    # A long-running in-service behaviour (e.g. the now-effectively-infinite join,
    # which bounces until the host appears) can outlive a socket timeout. The POST
    # only KICKS the saga (returns 202 fast), so a POST timeout is a real start
    # failure -> graceful ok:False. The polling GET long-polls server-side, so its
    # socket timeout means "still running" -> keep polling within the deadline. Only
    # timeout/connection errors are caught (_TIMEOUT_ERRORS); anything else
    # propagates so a genuine failure is never hidden.
    try:
        resp = c.post("/behaviour", body, timeout=timeout)
    except _TIMEOUT_ERRORS as e:
        return {"ok": False, "reason": f"behaviour {name} POST timed out ({e})"}
    # synchronous-completion shape (a direct Outcome) — accept it if ever returned.
    if "ok" in resp:
        return resp
    job = resp.get("job") or resp.get("id")
    if job is None:
        # unknown shape — treat as failure rather than silently succeeding.
        return {"ok": False, "reason": f"unrecognized /behaviour response: {resp}"}
    # Poll the current/last behaviour status (no per-id route: one per instance).
    end = time.time() + timeout
    while time.time() < end:
        try:
            st = c.get_json("/behaviour?wait=1", timeout=timeout)
        except _TIMEOUT_ERRORS:
            # The long-poll hit its socket timeout while the behaviour is still
            # running server-side. Still within the overall deadline -> treat as
            # "running", brief backoff, and keep polling (do NOT crash the plan).
            time.sleep(POLL)
            continue
        if st.get("id") not in (job, None):
            return {"ok": False, "reason": f"behaviour {name} preempted by {st.get('id')}"}
        state = st.get("state")
        if state in ("done", "failed", None):
            outcome = st.get("outcome")
            if isinstance(outcome, dict):
                return cast("Outcome", outcome)
            return {"ok": state == "done", "reason": str(st.get("reason", state))}
        time.sleep(POLL)
    return {"ok": False, "reason": f"behaviour {name} timed out"}


@dataclass(frozen=True)
class Step:
    """One step of a Plan, against one instance REF (`target`, resolved via the
    roster). A step may BOOT the instance (`boot` -> sh_up), run a named BEHAVIOUR
    (`behaviour` set -> POST /behaviour {name, goal?}), and/or GATE on a phase tag
    (`until` -> poll /phase; supports the special "!lan" = "left lan/dialog").
    `timeout` bounds both the behaviour and the `until` poll. `required` = abort the
    whole plan if this step fails (False = log + continue)."""
    label: str
    target: str = "self"
    boot: bool = False
    behaviour: str | None = None
    goal: str | None = None
    until: str | None = None
    timeout: float = 120.0
    required: bool = True


def _run_step(step: Step, roster: dict[str, tuple[str, int]]) -> bool:
    """Run one Step against its resolved client. True == satisfied."""
    name, octet = roster[step.target]
    c = make_client(name)
    if step.boot:
        _log(f">> [{name}] {step.label}: boot (sf up {name} {octet})")
        sh_up(name, octet)
    if step.behaviour is not None:
        _log(f">> [{name}] {step.label}: behaviour {step.behaviour}"
             + (f" {step.goal}" if step.goal else ""))
        out = run_behaviour(c, step.behaviour, step.goal, timeout=step.timeout)
        if not out.get("ok"):
            _log(f"!! [{name}] {step.label}: behaviour {step.behaviour} failed "
                 f"({out.get('reason', 'no reason')})")
            return False
    if step.until is not None:
        _log(f">> [{name}] {step.label}: waiting for phase '{step.until}' "
             f"(up to {step.timeout:.0f}s)")
        if not wait_tag(c, step.until, step.timeout):
            _log(f"!! [{name}] {step.label}: never reached '{step.until}' "
                 f"(tag={tag_of(c)})")
            return False
    return True


def run_plan(plan: list[Step], roster: dict[str, tuple[str, int]]) -> int:
    """Run `plan` step by step over the instances named in `roster` (REF ->
    (name, octet)). A failed REQUIRED step aborts (exit 1); a failed optional step
    logs and continues. Cross-instance ordering is exactly the step order, so a
    plan that encodes "joiner in before host starts" preserves it. Returns a
    process exit code (0 ok, 1 aborted)."""
    for step in plan:
        if not _run_step(step, roster):
            if step.required:
                _log(f"!! plan aborted at '{step.label}'")
                return 1
            _log(f"   '{step.label}' optional — continuing")
    _log(">> plan complete")
    return 0
