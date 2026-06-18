#!/usr/bin/env python3
"""affordance.py — pure perception: one capture's anchor dict -> a Situation.

A Situation is "what decisions can I take now", read off the live frame like a
human reading a screen — never "this is the lan page, so these coords". Each
Affordance is one DECISION (an intent from a closed vocabulary) with a live
target: an anchored button (coords off the frame) or a keyboard hotkey.

This module is PURE and DEVICELESS (binding-resolution #10): it imports NO
device module (no control/xinput/sway) — the `screen` size is passed IN, the
`found` anchor dict and the advisory `tag` are passed IN. So it is unit-testable
by handing `read_situation` a literal `Found` dict; that testability is the whole
point. It must STAY deviceless — never call control.screen() or open Xlib here.

Decoupling from page names (resolution #1/#3): `read_situation` emits every
intent whose affordance is actually present this frame; a behaviour asks
`by_intent(s, intent)` and whichever screen exposes it satisfies the request.
There is NO {page: {intent: coord}} table anywhere — only the data tables
ANCHOR_INTENT (anchor name -> decision) and INTENT_HOTKEY (decision -> hotkey).

BLIND targets (undetected UI — the share checkboxes, Accept, the LAN game row)
do NOT appear here (resolution #2). `read_situation` emits only anchored + key
affordances — honest perception. Blind coords are supplied by behaviours as
explicit params (see behaviour.py's config + the SHARE_BOXES/ACCEPT/JOIN_ROW env
overrides), labelled debt — never masquerading as perception.
"""
from __future__ import annotations

from typing import Literal, Optional, TypedDict

from core import detect
from core.detect import Found


# Closed DECISION vocabulary (resolution #3/#8): intents are decisions, not
# screen names. The wait sentinel is NOT an intent (it is behaviour.Step.wait).
# Menu-transition intents (single_player/lan/create_game/start_game/...) are an
# accepted menu-domain leaf — documented as such; they MUST NOT define in-game
# action selection. open_allies is the F11 KEY affordance gated on the
# hud_menubar anchor being PERCEIVED present (in-game evidence), not on
# tag == "in_game".
IntentId = Literal[
    "single_player",
    "lan",
    "create_game",
    "start_game",
    "join_game",
    "select_row",
    "back",
    "quit",
    "confirm",          # btn_ok / dialog clear (a.k.a. dismiss)
    "commit",           # the Accept click that commits the Alliances panel
    "open_allies",      # F11 — gated on hud_menubar being present
    "share_units_row1",  # distinct intents (resolution #6) so by_intent stays
    "share_units_row2",  # a pure first-match — the two ally rows disambiguated
    "accept",           # alias decision for the share Accept (see commit)
]


class Affordance(TypedDict):
    """One decision option with how to act on it, decoupled from any page name.

    BLIND targets never appear as an Affordance (resolution #2) — only anchored
    (`kind="anchor"`, coords off the frame) and key (`kind="key"`, a hotkey)
    affordances are real perception.
    """
    intent: IntentId
    kind: Literal["anchor", "key"]
    cx: int               # click target, native px (anchor only; 0 for key)
    cy: int
    key: Optional[str]    # the hotkey when one exists ("l","F11","Escape"); else None
    score: float          # detection confidence; 1.0 for a key affordance
    source: str           # provenance: "anchor:<name>" | "key:<k>"


class Situation(TypedDict):
    tag: str                       # derive_phase() label — ADVISORY (guards/termination)
    score: float
    affordances: list[Affordance]  # the move-set: anchored (score desc) then key
    raw: Found                     # underlying anchor dict — debug / escape hatch


# anchor name -> the decision it offers. Adding a btn_* anchor is one line.
# An UNMAPPED anchor is simply NOT promoted to an affordance (IntentId is a
# closed Literal — resolution #8: no raw-anchor-name fallback into the intent
# type). hud_menubar is in-game EVIDENCE only (gates open_allies); it is not a
# decision target itself, so it has no entry here.
ANCHOR_INTENT: dict[str, IntentId] = {
    "btn_single_player":        "single_player",
    "btn_local_area_network":   "lan",
    "btn_create_game":          "create_game",
    "btn_create_game_confirm":  "create_game",  # same intent, map_select variant
    "btn_start_game":           "start_game",
    "btn_join_game":            "join_game",
    "btn_ok":                   "confirm",
    "btn_cancel":               "back",
    "btn_quit":                 "quit",
}

# decision -> hotkey (CLAUDE.md: `l` opens LAN, F11 alliances, Escape back/dismiss).
# Used to attach a hotkey to an ANCHORED affordance (prefer the hotkey where one
# exists) AND to emit pure key affordances (see KEY_AFFORDANCES below).
INTENT_HOTKEY: dict[IntentId, str] = {
    "lan": "l",
    "back": "Escape",
    "confirm": "Escape",
    "open_allies": "F11",
}


class _KeySpec(TypedDict):
    intent: IntentId
    key: str
    gate_anchor: Optional[str]   # emit only when this anchor is PRESENT (perceived evidence)
    gate_tags: tuple[str, ...]   # ...or when tag is one of these (menu-domain debt)


# Key affordances that exist independent of a detected button, emitted only on
# PERCEIVED evidence:
#   - open_allies/F11: gated on the hud_menubar anchor being PRESENT (in-game
#     evidence), NOT on tag == "in_game" (resolution #3).
#   - back/Escape and lan/'l': menu hotkeys with no anchor — gated on the
#     advisory `tag`. This is documented MENU-DOMAIN DEBT (resolution #3): until
#     a real anchor exists, the menu tag is the only available evidence. They
#     never drive in-game selection.
KEY_AFFORDANCES: list[_KeySpec] = [
    {"intent": "open_allies", "key": "F11", "gate_anchor": "hud_menubar", "gate_tags": ()},
    {"intent": "lan", "key": "l", "gate_anchor": None, "gate_tags": ("main_menu",)},
    {"intent": "back", "key": "Escape", "gate_anchor": None,
     "gate_tags": ("lan", "map_select", "lobby")},
]


def read_situation(found: Found, screen: tuple[int, int], tag: str) -> Situation:
    """Map one capture's anchor dict + advisory tag -> the Situation move-set.

    Pure (resolution #10): `found` = detect.find_anchors(...), `tag` =
    detect.derive_phase(found)[0], `screen` = control.screen() — all passed IN.

    Construction (no page table):
      1. Anchored — promote service.py's `_job_phase` "actions" logic: every
         `found` entry not starting with `title_` with score >= ACTION_THRESHOLD
         becomes kind="anchor", intent = ANCHOR_INTENT[name] (anchors with no
         mapping are skipped — IntentId is closed), key = INTENT_HOTKEY.get(intent).
      2. Key — KEY_AFFORDANCES gated on perceived evidence (anchor present, or
         menu tag as documented debt). kind="key", score=1.0, cx=cy=0.
    Order: anchored (score desc) then key. `title_*` excluded (phase evidence,
    not decisions); `hud_menubar` excluded as a target (it is in-game evidence —
    it gates open_allies instead). `screen` is accepted for signature symmetry
    with the design (denormalizing blind coords lives in behaviours, not here).
    """
    _ = screen  # accepted but unused here: blind denormalization lives in behaviour.py
    anchored: list[Affordance] = []
    for name, a in found.items():
        if name.startswith("title_"):
            continue
        if a["score"] < detect.ACTION_THRESHOLD:
            continue
        intent = ANCHOR_INTENT.get(name)
        if intent is None:                 # unmapped anchor (e.g. hud_menubar) — not a target
            continue
        anchored.append({
            "intent": intent,
            "kind": "anchor",
            "cx": a["cx"],
            "cy": a["cy"],
            "key": INTENT_HOTKEY.get(intent),
            "score": a["score"],
            "source": f"anchor:{name}",
        })
    anchored.sort(key=lambda af: -af["score"])

    keys: list[Affordance] = []
    for spec in KEY_AFFORDANCES:
        present = spec["gate_anchor"] is not None and spec["gate_anchor"] in found
        tagged = tag in spec["gate_tags"]
        if not (present or tagged):
            continue
        keys.append({
            "intent": spec["intent"],
            "kind": "key",
            "cx": 0,
            "cy": 0,
            "key": spec["key"],
            "score": 1.0,
            "source": f"key:{spec['key']}",
        })

    # the advisory phase score (derive_phase's confidence in `tag`); 0.0 when
    # nothing derives (the caller already passed the derived tag in).
    _, score = detect.derive_phase(found) if found else ("unknown", 0.0)
    return {"tag": tag, "score": round(score, 4),
            "affordances": anchored + keys, "raw": found}


def by_intent(s: Situation, intent: IntentId) -> Optional[Affordance]:
    """First affordance matching `intent`, else None. Pure first-match — because
    `affordances` is ordered anchored(score desc) then key, this returns the
    highest-confidence way to satisfy the intent (the two share rows are DISTINCT
    intents, so first-match stays unambiguous — resolution #6)."""
    for a in s["affordances"]:
        if a["intent"] == intent:
            return a
    return None
