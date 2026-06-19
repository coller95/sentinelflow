#!/usr/bin/env python3
"""rules.py — WC3 phase rules + canonical render resolution (app data).

These are the WC3-specific knobs the detect ENGINE (core.detect) is parametrized
with: the canonical match resolution the anchors were captured at, and the
ordered phase-derivation rules. They live in the app layer (apps/wc3) — core/
holds zero game knowledge.
"""
from __future__ import annotations

from core.device.sway import WindowMatch

# WC3 renders at 640x480 and all anchors are captured at that res (the canonical
# match space — res-independent matching scales the frame to this before search).
CANON: tuple[int, int] = (640, 480)

# How the WC3 (war3.exe) window identifies itself in the sway tree — app data,
# passed to the app-agnostic core.sway.Sway via the coupler. Match by X11 class
# (stable) or title.
WINDOW: WindowMatch = WindowMatch(window_class="war3.exe", window_name="Warcraft III")

# First phase whose listed anchors are ALL present wins. Order matters: put the
# more specific screen first when anchors overlap (map_select shares buttons
# with lan, so its unique title is checked first).
PHASE_RULES: list[tuple[str, list[str]]] = [
    ("dialog",     ["btn_ok"]),          # error/confirm popup over any screen — dismiss first
    ("in_game",    ["hud_menubar"]),     # Quests/Menu/Allies/Chat strip — map-independent
    ("lobby",      ["btn_start_game"]),
    ("map_select", ["title_create_settings"]),
    ("lan",        ["title_lan"]),
    ("main_menu",  ["btn_single_player"]),
]
