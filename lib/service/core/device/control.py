#!/usr/bin/env python3
"""control.py — raw I/O for one headless WC3 instance: capture a frame and send
input that lands. Reads the instance's session env (STATE via sway.load_state)
and drives the backend for the active MODE (see CLAUDE.md):

  capture — gpu: grim (composited GPU frame, no X roundtrip).
  input   — XTEST to the instance's nested Xwayland (:N) via xinput.py. WC3 is an
            X11 client, so XTEST lands at a menu or in-game with no wlroots seat
            pointer / no calibration.
  desktop — attended: visual only (GNOME blocks headless capture/inject).

Coordinates are display pixels (the window fills it at 0,0). Re-derive dynamic
positions from the live frame — never hardcode a movable one.

This file is raw I/O only; flows live elsewhere (behaviour.py, orchestrate.py). In the
async service, every function here runs on the single device-worker thread (see
worker.py): grim/xinput/the file writes are all single-owner, so capture and
input never race.

CLI (via `sf <cmd> <name> ...`):
  shot [out.png] | move X Y | click X Y | key K | phase [flags] |
  actions [--watch] | res WxH | ls
"""
from __future__ import annotations

import os
import subprocess
import sys

LIB = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # lib/service (package root)
sys.path.insert(0, LIB)
from core.device import xinput  # noqa: E402
from core.device.sway import STATE_DIR, Sway  # noqa: E402


def _mode() -> str:
    return os.environ["MODE"]


def _name() -> str:
    return os.environ.get("SF_NAME", "sf")


# Scratch dir for transient capture frames — RAM-backed (tmpfs), NOT disk. Every
# capture writes a PNG then reads it straight back (grim -> file -> cv2.imread),
# and the hot loops (behaviour, dashboard /shot polling) do this many times a
# second, so it must not hit the nvme. /dev/shm is tmpfs (RAM); netns-agnostic
# (a filesystem path, like XDG_RUNTIME_DIR). Override with SF_SCRATCH.
SCRATCH = os.environ.get("SF_SCRATCH", "/dev/shm/sentinelflow")
os.makedirs(SCRATCH, exist_ok=True)


def scratch(name: str) -> str:
    """A RAM-backed scratch path (tmpfs) for a transient capture file."""
    return os.path.join(SCRATCH, name)


# ---- capture ----------------------------------------------------------------
def shot(out: str | None = None) -> str:
    out = out or scratch(f"{_name()}.png")
    m = _mode()
    if m == "gpu":
        subprocess.run(["grim", "-o", os.environ["OUTPUT"], out], check=True)
    elif m == "desktop":
        sys.exit("!! desktop is attended/visual-only — GNOME blocks headless "
                 "capture (use MODE=gpu)")
    else:
        sys.exit(f"!! unknown MODE={m}")
    return out


# ---- input (XTEST on the instance's X display; see xinput.py) ----------------
def _check_input_mode() -> None:
    if _mode() == "desktop":
        sys.exit("!! desktop is attended — use the real mouse/keyboard")


def move(x: int, y: int) -> None:
    _check_input_mode()
    xinput.get().move(x, y)


def click(x: int, y: int, button: int = 1) -> None:
    # Human-like: move, settle so a frame registers the hover, press, HOLD,
    # release (WC3 only fires a click on an already-hovered widget). Overridable.
    # button=1 left (default), 3 right (an in-game move/attack order).
    _check_input_mode()
    xinput.get().click(x, y,
                       settle=float(os.environ.get("CLICK_SETTLE", "0.2")),
                       hold=float(os.environ.get("CLICK_HOLD", "0.09")),
                       button=button)


def key(k: str) -> None:
    _check_input_mode()
    xinput.get().key(k)


def screen() -> tuple[int, int]:
    """Screen (W, H) — for normalizing/denormalizing macro coords."""
    return xinput.get().size()


# ---- size / misc ------------------------------------------------------------
def res(spec: str) -> None:
    if _mode() != "gpu":
        sys.exit(f"!! res needs gpu mode (got {_mode()})")
    w, h = spec.split("x")
    Sway().set_mode(int(w), int(h))


def ls() -> None:
    with open(os.path.join(STATE_DIR, f"{_name()}.env")) as f:
        print(f.read(), end="")
