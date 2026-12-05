"""Persistent multi-player state for the FF7FS local & personal multiplayer server.

Uses `contextvars.ContextVar` so every async HTTP/WebSocket request in `ff7fs_server.py`
transparently operates on its own authenticated `st_player_id` without rewriting the
70+ existing handlers in `lobby.py`.

Storage:
  - All players (100001, 100002, ...) live in SQLite (`data/multiplayer.db`, via `mp_db.py`).
  - Legacy `data/player.json` is automatically imported as player 100001 on first load and
    kept mirrored whenever player 100001 saves, preserving 100% compatibility with single-player
    saves (`_dev-max.json`, `_new-game.json`) and existing tools.
"""
import contextvars
import copy
import json
import os
import threading
import time

import mp_db

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(BASE_DIR)
DATA_DIR = os.environ.get("FF7FS_USERDATA_DIR") or os.path.join(PROJECT_ROOT, "userdata")
PLAYER_PATH = os.path.join(DATA_DIR, "player.json")
NEW_GAME_TEMPLATE_PATH = os.path.join(DATA_DIR, "_new-game.json")

PLAYER_ID = 100001

MAX_PLAYER_LEVEL = 200
MAX_BANGLE_LEVEL = 30

# Starter male/female presets (DT_AvatarPresetItemMaster rows 1/2)
STARTER = {
    1: {"head": 72001001, "hair": 78001001, "body": 75201010, "face": 81001001, "eyebrow": 82001001,
        "eye": 83001001, "nose": 84001001, "mouth": 85001001, "voice": 101},
    2: {"head": 72002001, "hair": 78002001, "body": 75202010, "face": 81002001, "eyebrow": 82002001,
        "eye": 83002001, "nose": 84002001, "mouth": 85002001, "voice": 203},
}


def _avatar(sex: int) -> dict:
    s = STARTER[sex]
    return {
        "sex": sex, "head": s["head"], "hair": s["hair"], "body": s["body"],
        "back_bling": 0, "head_attachment": 0, "facial_attachment": 0,
        "face": s["face"], "eyebrow": s["eyebrow"], "eye": s["eye"], "nose": s["nose"], "mouth": s["mouth"],
        "contour": 1, "hair_color": 1,
        "left_eye_color": 14 if sex == 1 else 15, "right_eye_color": 14 if sex == 1 else 15,
        "skin_color": 28 if sex == 1 else 33,
        "voice_preset": s["voice"], "dive_effect": 0, "kill_effect": 0,
    }


DEFAULTS = {
    "version": 1,
    "unlock_all": False,        # Anti-gacha progression: Shop/Box items unlocked, Season Pass rewards earned by playing
    "owned_items": [],          # Season Pass track rewards earned by leveling up Seasons 1-5
    "name": "SOLDIER",
    "level": 1,
    "total_exp": 0,
    "current_avatar_id": 1,  # avatar_id == sex (1 male, 2 female)
    "avatars": {"1": _avatar(1), "2": _avatar(2)},
    "honor_item_id": 0,
    "pennant_item_id": 92200001,
    "home_background_id": 1,
    "bgm": {},                  # "bgm type" -> {"item_id", "random"}
    "emote_slots": {},          # "slot" -> emote item id
    "emote_types_defaulted": [],  # emote types that already received the default emotes (lobby._ensure_default_emotes)
    "voice_items": {},          # "preset:type" -> equipped voice line item id
    "weapon_skins": {},         # weapon item id -> equipped skin id
    "vehicle_skins": {},        # vehicle item id -> equipped skin id
    "summon_skins": {},         # summon type -> skin item id
    "chocobo": {"appearance": 1, "color": 1, "harness": 0, "saddle": 0, "barding": 0},
    "bangles": {},              # bangle id -> {"ability_id", "skill_id"}
    "selected_season_id": 1,
    "records": {
        "solo": {"played": 0, "wins": 0, "top10": 0, "kills": 0, "deaths": 0, "damage": 0, "max_damage": 0, "max_kills": 0},
        "trio": {"played": 0, "wins": 0, "top10": 0, "kills": 0, "deaths": 0, "damage": 0, "max_damage": 0, "max_kills": 0,
                 "assists": 0, "revivals": 0, "respawns": 0},
    },
    "ratings": {"1": 1000, "3": 1000},
    "battle_pass": {},          # str(season_id) -> {"level": int, "exp": int (0..9)}
    "bangle_mastery": {},       # str(bangle_id) -> {"level": int, "exp": int}
    "unlocked_honors": [],      # list of unlocked official honor item_ids
    "honor_timestamps": {},     # str(honor_id) -> unix timestamp
    "monster_pieces": {},       # str(item_id) -> quantity
    "skill_books": {},          # str(item_id) -> quantity
    "moogle_medals": 0,
    "career_stats": {
        "monsters_killed": 0,
        "chests_opened": 0,
        "summons": 0,
        "moved_distance": 0,
        "healed_hp": 0,
        "win_streak": 0,
        "best_win_streak": 0,
        "bangle_wins": {},
    },
    "match_history": [],
    "tutorial_completed": False,
    "next_tutorial_step": 100,
    "tutorial_match_completed": False,
    "gil": 0,
    "gems": 0,
}

_lock = threading.RLock()
_states: dict[int, dict] = {}
_legacy_file_sig = None  # (mtime_ns, size) of PLAYER_PATH for hot-swap detection of player 100001
_current_pid: contextvars.ContextVar[int] = contextvars.ContextVar("ff7fs_player_id", default=PLAYER_ID)

_PASSTHROUGH_DICTS = (
    "bgm", "emote_slots", "voice_items", "weapon_skins", "vehicle_skins",
    "summon_skins", "bangles", "battle_pass", "bangle_mastery",
    "honor_timestamps", "monster_pieces", "skill_books", "bangle_wins",
)


def _file_sig():
    try:
        st = os.stat(PLAYER_PATH)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _merge_defaults(state: dict, defaults: dict) -> dict:
    for key, value in defaults.items():
        if key not in state:
            state[key] = copy.deepcopy(value)
        elif isinstance(value, dict) and isinstance(state[key], dict) and key not in _PASSTHROUGH_DICTS:
            _merge_defaults(state[key], value)
    return state


def make_new_account_state(player_id: int) -> dict:
    """Build initial save state for a brand-new multiplayer account."""
    cfg = mp_db.get_server_config()
    if not cfg.get("new_account_unlock_all", True) and os.path.exists(NEW_GAME_TEMPLATE_PATH):
        try:
            with open(NEW_GAME_TEMPLATE_PATH, "r", encoding="utf-8") as f:
                tpl = json.load(f)
            return _merge_defaults(tpl, DEFAULTS)
        except Exception:
            pass
    st = copy.deepcopy(DEFAULTS)
    if player_id > PLAYER_ID:
        st["name"] = f"SOLDIER_{player_id - 100000}"
    return st


def _bootstrap_legacy_player() -> None:
    """Import data/player.json into player 100001 once (and detect external player.json swaps)."""
    global _legacy_file_sig
    sig = _file_sig()
    if not mp_db.has_account(PLAYER_ID):
        state = {}
        if os.path.exists(PLAYER_PATH):
            try:
                with open(PLAYER_PATH, "r", encoding="utf-8") as f:
                    state = json.load(f)
            except Exception:
                state = {}
        state = _merge_defaults(state, DEFAULTS)
        mp_db.ensure_account_with_state(PLAYER_ID, "legacy-100001", state, state.get("name", "SOLDIER"))
        _states[PLAYER_ID] = state
        _legacy_file_sig = sig
    elif sig is not None and sig != _legacy_file_sig and _legacy_file_sig is not None:
        # User manually swapped data/player.json (e.g. _new-game.json -> player.json) while server runs
        try:
            with open(PLAYER_PATH, "r", encoding="utf-8") as f:
                state = _merge_defaults(json.load(f), DEFAULTS)
            mp_db.save_account_state(PLAYER_ID, state)
            _states[PLAYER_ID] = state
            _legacy_file_sig = sig
        except Exception:
            pass
    elif _legacy_file_sig is None:
        _legacy_file_sig = sig


def current_player_id() -> int:
    return int(_current_pid.get())


def set_current_player(player_id: int) -> contextvars.Token:
    return _current_pid.set(int(player_id))


def reset_current_player(token: contextvars.Token) -> None:
    _current_pid.reset(token)


def load_player(player_id: int) -> dict:
    pid = int(player_id)
    with _lock:
        if pid == PLAYER_ID:
            _bootstrap_legacy_player()
        if pid in _states:
            return _states[pid]
        state = mp_db.load_account_state(pid)
        if state is None:
            state = make_new_account_state(pid)
            mp_db.ensure_account_with_state(pid, f"auto-{pid}", state, state.get("name", f"SOLDIER_{pid}"))
        else:
            state = _merge_defaults(state, DEFAULTS)
        _states[pid] = state
        return state


def save_player(player_id: int, state: dict | None = None) -> None:
    global _legacy_file_sig
    pid = int(player_id)
    with _lock:
        if state is not None:
            _states[pid] = state
        cur = _states.get(pid)
        if cur is None:
            return
        if not mp_db.has_account(pid):
            mp_db.ensure_account_with_state(pid, f"auto-{pid}", cur, cur.get("name", f"SOLDIER_{pid}"))
        else:
            mp_db.save_account_state(pid, cur)
        # Mirror player 100001 back to legacy data/player.json for backward compatibility
        if pid == PLAYER_ID:
            os.makedirs(DATA_DIR, exist_ok=True)
            tmp = PLAYER_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(cur, f, ensure_ascii=False, indent=1)
            os.replace(tmp, PLAYER_PATH)
            _legacy_file_sig = _file_sig()


def load() -> dict:
    return load_player(current_player_id())


def save() -> None:
    save_player(current_player_id())


def current_avatar(player_id: int | None = None) -> dict:
    state = load_player(current_player_id() if player_id is None else int(player_id))
    return state["avatars"][str(state["current_avatar_id"])]


def record_match(entry: dict, player_id: int | None = None) -> None:
    pid = current_player_id() if player_id is None else int(player_id)
    state = load_player(pid)
    entry = dict(entry, ts=int(time.time()))
    state["match_history"] = (state["match_history"] + [entry])[-200:]
    save_player(pid, state)
