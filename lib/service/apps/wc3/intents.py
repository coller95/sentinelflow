#!/usr/bin/env python3
"""intents.py — WC3 decision vocabulary + the perception data tables (app data).

The affordance ENGINE (core.affordance) is page-decoupled and app-agnostic: it
maps a Found anchor dict to a move-set given DATA TABLES supplied by the app. All
that WC3 data lives here:

  - IntentId: the closed DECISION vocabulary (a Literal — closed-vocab strictness
    belongs in the app layer; the engine uses plain str).
  - ANCHOR_INTENT: anchor name -> the decision it offers.
  - INTENT_HOTKEY: decision -> keyboard hotkey.
  - KEY_AFFORDANCES: key affordances that exist independent of a detected button,
    each gated on perceived evidence.
  - WAIT_TAGS: the transient tags the behaviour engine waits out.

There is NO {page: {intent: coord}} table anywhere — only these data tables; the
engine emits every intent whose affordance is actually present this frame.
"""
from __future__ import annotations

from typing import Literal

from core.engine.affordance import KeySpec, OptionSpec

from apps.wc3.heroes import ability_cooldown_regions, ability_option_specs

# Closed DECISION vocabulary: intents are decisions, not screen names. The wait
# sentinel is NOT an intent (it is behaviour.Step.wait). Menu-transition intents
# (single_player/lan/create_game/start_game/...) are an accepted menu-domain leaf;
# they MUST NOT define in-game action selection. open_allies is the F11 KEY
# affordance gated on the hud_menubar anchor being PERCEIVED present (in-game
# evidence), not on tag == "in_game".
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
    "send_resource",     # blind click on an ally row's Resource-Trading box (gold/lumber; +100/click, queues)
    "set_race",          # joiner lobby: open own race dropdown + pick Human (chained blind clicks)
    "select_barracks",   # in-game: select a typed barracks (its card holds that attr's heroes)
    "pick_hero",          # in-game: click a hero's command-card cell to spawn it
    "select_hero",        # in-game: hotkey-select the hero (cast flow; force_key)
    "open_learn",         # in-game: click the hero card's learn-skills (+) button
    "learn_skill",        # in-game: click a skill cell in the opened learn panel
    "cast_ability",       # in-game: activate an ability icon + click the cast target
    "barracks_strength",     # the selected-barracks HUD name (verify the right barracks)
    "barracks_agility",
    "barracks_intelligence",
    "accept",           # alias decision for the share Accept (see commit)
    "delete",           # single_player_profiles: delete a profile
    "select",           # single_player_profiles: select a profile
    "gameplay",         # options: Gameplay tab
    "video",            # options: Video tab
    "sound",            # options: Sound tab
    "cast_stack_buff",  # in-game STATE-gated ability option (available iff off cooldown)
    "open_skills",       # in-game: open the hero skill/learn menu (the 'O' hotkey)
    "learn_skill_key",   # in-game: press one skill hotkey to spend a point (upskill)
    "close_menu",        # in-game: close an open menu (Esc)
    "move_minimap",      # in-game: click a minimap point (lane push / camera)
    "attack_move",       # in-game: attack-move order (the 'A' hotkey)
    "lane_target",       # in-game: click the lane destination after attack-move
]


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
    "btn_delete":               "delete",
    "btn_select":               "select",
    "btn_gameplay":             "gameplay",
    "btn_video":                "video",
    "btn_sound":                "sound",
    # the bot's OWN race dropdown in the joiner lobby — the BLUE/editable "Random ▼"
    # (others are greyed; the Team dropdown says "Team N"). Detecting it makes the
    # join race-set row-agnostic (click where it actually is, not blind row 3).
    "lobby_race_dropdown":      "set_race",
    # selected-barracks HUD name text (verify pick-hero selected the right one;
    # discriminates cleanly — matching ~1.0, wrong ~0.44).
    "barracks_strength":        "barracks_strength",
    "barracks_agility":         "barracks_agility",
    "barracks_intelligence":    "barracks_intelligence",
}

# decision -> hotkey (CLAUDE.md: `l` opens LAN, F11 alliances, Escape back/dismiss).
# Used to attach a hotkey to an ANCHORED affordance (prefer the hotkey where one
# exists) AND to emit pure key affordances (see KEY_AFFORDANCES below).
INTENT_HOTKEY: dict[str, str] = {
    "lan": "l",
    "back": "Escape",
    "confirm": "Escape",
    "open_allies": "F11",
}


# Key affordances that exist independent of a detected button, emitted only on
# PERCEIVED evidence:
#   - open_allies/F11: gated on the hud_menubar anchor being PRESENT (in-game
#     evidence), NOT on tag == "in_game" (resolution #3).
#   - back/Escape and lan/'l': menu hotkeys with no anchor — gated on the
#     advisory `tag`. This is documented MENU-DOMAIN DEBT (resolution #3): until
#     a real anchor exists, the menu tag is the only available evidence. They
#     never drive in-game selection.
KEY_AFFORDANCES: list[KeySpec] = [
    {"intent": "open_allies", "key": "F11", "gate_anchor": "hud_menubar", "gate_tags": ()},
    {"intent": "lan", "key": "l", "gate_anchor": None, "gate_tags": ("main_menu",)},
    {"intent": "back", "key": "Escape", "gate_anchor": None,
     "gate_tags": ("lan", "map_select", "lobby")},
]


# OPTION_SPECS — the app-declared availability rules for the unified Option model
# (read by core.affordance.read_options). Currently just the in-game ability
# state-detector specs (derived from heroes.ABILITIES); ANCHOR/KEY decisions keep
# flowing via the existing tables (ANCHOR_INTENT / KEY_AFFORDANCES) and need NO
# spec — an OptionSpec exists only to surface a STATE-gated can/cannot (or an
# anchor NEGATIVE). Adding more is one entry in the data tables.
OPTION_SPECS: list[OptionSpec] = ability_option_specs()


def option_state_regions() -> dict[str, tuple[float, float, float, float]]:
    """The state regions /situation must sample so the STATE-detector options have
    their evidence even with NO planner running (a coupler-owned region set,
    independent of any planner's sensor_regions). Currently the ability cooldown
    regions (keyed cd_<hero>_<ability>)."""
    return ability_cooldown_regions()


# Transient tags the behaviour engine waits out (no progress, re-read).
WAIT_TAGS: frozenset[str] = frozenset({"loading", "unknown"})
