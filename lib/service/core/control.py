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
import sys
import time
import subprocess

LIB = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # lib/service (package root)
sys.path.insert(0, LIB)
from core.sway import Sway, load_state, STATE_DIR  # noqa: E402
from core import detect  # noqa: E402
from core import xinput  # noqa: E402


def _mode() -> str:
    return os.environ["MODE"]


def _name() -> str:
    return os.environ.get("SF_NAME", "sf")


# ---- capture ----------------------------------------------------------------
def shot(out: str | None = None) -> str:
    out = out or f"/tmp/{_name()}.png"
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


def click(x: int, y: int) -> None:
    # Human-like: move, settle so a frame registers the hover, press, HOLD,
    # release (WC3 only fires a click on an already-hovered widget). Overridable.
    _check_input_mode()
    xinput.get().click(x, y,
                       settle=float(os.environ.get("CLICK_SETTLE", "0.2")),
                       hold=float(os.environ.get("CLICK_HOLD", "0.09")))


def key(k: str) -> None:
    _check_input_mode()
    xinput.get().key(k)


def screen() -> tuple[int, int]:
    """Screen (W, H) — for normalizing/denormalizing macro coords."""
    return xinput.get().size()


# ---- detection --------------------------------------------------------------
def phase(*flags: str) -> None:
    # Capture a temp frame, then hand off to detect.py's CLI (so --json/--anchor/
    # --actions and the exit-2 "anchor absent" contract stay in one place).
    f = f"/tmp/{_name()}-phase.png"
    shot(f)
    detect.main(["detect.py", f, *flags])


def actions(watch: bool = False) -> None:
    if not watch:
        phase("--actions")
        return
    while True:
        print("\033[H\033[2J", end="")
        print(f"[{_name()}] {time.strftime('%T')}")
        try:
            phase("--actions")
        except SystemExit:
            pass
        time.sleep(float(os.environ.get("ACTIONS_INTERVAL", "2")))


# ---- size / misc ------------------------------------------------------------
def res(spec: str) -> None:
    if _mode() != "gpu":
        sys.exit(f"!! res needs gpu mode (got {_mode()})")
    w, h = spec.split("x")
    Sway().set_mode(int(w), int(h))


def ls() -> None:
    print(open(os.path.join(STATE_DIR, f"{_name()}.env")).read(), end="")


def main(argv: list[str]) -> None:
    if len(argv) < 2:
        sys.exit("usage: control.py {shot|move|click|key|phase|actions|res|ls} ...")
    load_state()
    cmd, rest = argv[1], argv[2:]
    if cmd == "shot":
        print(shot(rest[0] if rest else None))
    elif cmd == "move":
        move(int(rest[0]), int(rest[1]))
    elif cmd == "click":
        click(int(rest[0]), int(rest[1]))
    elif cmd == "key":
        key(rest[0])
    elif cmd == "phase":
        phase(*rest)
    elif cmd == "actions":
        actions(bool(rest) and rest[0] == "--watch")
    elif cmd == "res":
        res(rest[0])
    elif cmd == "ls":
        ls()
    else:
        sys.exit(f"!! unknown command {cmd}")


if __name__ == "__main__":
    main(sys.argv)
