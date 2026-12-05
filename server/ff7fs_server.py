"""Local preservation HTTP/HTTPS/WebSocket server for FF7: The First Soldier (v1.0.25/1.0.28).

Implements:
  - 5-stage Auth flow (/gateway/dispatch, /token/create, /bridge/session, /session/update, /auth/certify)
  - Ninja binary transport codec (AES-128-CBC + scrambled 24B header + rotated 2-pass SHA-256 MAC)
  - WebSocket notification endpoint (/ws) with keepalive pings
  - Lobby session resume, full Lobby load, and core Lobby endpoints
"""

import argparse
import asyncio
import base64
import contextvars
import datetime
import json
import os
import random
import secrets
import ssl
import sys
import time

import aiohttp
import msgpack
from aiohttp import web

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import lobby
import mp_db
import mp_state
import ninja_codec
import player_db

PROJECT_ROOT = os.path.dirname(BASE_DIR)
LOG_DIR = os.environ.get("FF7FS_LOG_DIR") or os.path.join(PROJECT_ROOT, "userdata", "logs")
CERT_DIR = os.environ.get("FF7FS_CERT_DIR") or os.path.join(PROJECT_ROOT, "build", "certs")
os.makedirs(LOG_DIR, exist_ok=True)

REQUEST_LOG = os.path.join(LOG_DIR, "requests.jsonl")

# Default fallback session constants (used only for legacy clients before re-auth)
SHARED_SECURITY_KEY_B64 = base64.b64encode(b"FF7FS_LOCAL_PRESERVATION_KEY_32B").decode("ascii")
NATIVE_SESSION_ID = "local_native_session_100001"
SESSION_ID = "local_session_100001"
PLAYER_ID_INT = 100001
PLAYER_ID_STR = "100001"

DEFAULT_SHARED_TOKEN = ninja_codec.derive_shared_token(SHARED_SECURITY_KEY_B64, NATIVE_SESSION_ID)
_current_shared_token: contextvars.ContextVar[str] = contextvars.ContextVar(
    "ff7fs_shared_token", default=DEFAULT_SHARED_TOKEN
)
_current_session_id: contextvars.ContextVar[str] = contextvars.ContextVar(
    "ff7fs_session_id", default=SESSION_ID
)

# Per-player active WebSocket connections for presence & targeted push notifications
WS_BY_PLAYER: dict[int, set[web.WebSocketResponse]] = {}

STATE = {
    "shared_security_key": SHARED_SECURITY_KEY_B64,
    "native_session_id": NATIVE_SESSION_ID,
    "shared_token": DEFAULT_SHARED_TOKEN,
    "session_id": SESSION_ID,
    "ws_clients": set(),
    "selected_match_by_player": {},
    "selected_match": {
        "matching_region_id": 1,
        "battle_mode_id": 2,
        "battle_map_id": 3,
        "team_type": 1,
        "auto_matching": True,
    },
    "private_room": {
        "created": False,
        "is_open": False,
        "room_name": "SOLDIER Local Room",
        "room_matching_key": "123456",
        "battle_mode": 1,
        "battle_mode_id": 6,
        "battle_map_id": 1,
        "room_matching_map_id": 1,
        "team_type": 1,
        "max_member_count": 16,
        "max_onlooker_count": 0,
        "is_filled_bot": True,
    },
}

# Local standalone map routing by OutGameMode (battle_mode_id)
# Maps to (umap_path, battle_mode_id, battle_join_type, battle_map_id, season_id, battle_env, player_count_max, fill_bot)
# Verified live against DT_BattleMapLevelLotMaster & DT_BattleModeMaster:
#   BattleMapId: 1=MIDGAR (Slums S4), 2=SHINRA_BUILDING (Deathmatch), 3=MIDGAR_CITY (Upper Plate S4),
#                4=MidgarSlum_Variant1, 5=MidgarSlum_Variant2, 99=TRAINING
#   BattleEnvironment: 1=Day, 2=Night | EStBattleJoinType: 1=Solo, 3=Trio
MODE_TO_MAP = {
    1:  ("/Game/Map/MidgarSlumS4/Level/MidgarSlumS4", 1, 1, 1, 4, 1, 16, 1),          # RANK_MATCH -> Midgar Undercity S4 (Battle Royale + Bots)
    2:  ("/Game/Map/MidgarCityS4/Level/MidgarCityS4", 2, 1, 3, 4, 1, 16, 1),          # FREE_MATCH -> Midgar Upper Plate S4 (Battle Royale + Bots)
    3:  ("/Game/Map/Training/Level/Training", 3, 1, 99, 0, 1, 1, 0),                  # TRAINING -> Training Arena
    4:  ("/Game/Map/MidgarSlum_Tutorial/Level/MidgarSlum_Tutorial", 4, 1, 1, 4, 1, 16, 1),  # TUTORIAL_MATCH
    5:  ("/Game/Map/Tutorial/Level/Tutorial", 5, 1, 99, 0, 1, 1, 0),                  # TUTORIAL_BASIC
    6:  ("/Game/Map/MidgarSlumS4/Level/MidgarSlumS4", 6, 1, 1, 4, 1, 16, 1),          # PRIVATE_MATCH -> Midgar Undercity S4
    7:  ("/Game/Map/Deathmatch/Level/Deathmatch", 3, 1, 2, 0, 1, 1, 0),               # CONTROL_MATCH -> Shinra Building HQ (Free Explore via TrainingRule; no 5s solo auto-end)
    8:  ("/Game/Map/MidgarSlumS4/Level/MidgarSlumS4", 8, 1, 1, 4, 1, 16, 1),          # RANK_MATCH_SHORT -> Midgar Undercity S4
    9:  ("/Game/Map/MidgarCityS4/Level/MidgarCityS4", 9, 1, 3, 4, 1, 16, 1),          # FREE_MATCH_SHORT -> Midgar Upper Plate S4
    10: ("/Game/Map/MidgarSlumS4/Level/MidgarSlumS4", 10, 1, 1, 4, 1, 1, 0),          # SIGHTSEEING_SLUM -> Midgar Undercity S4 (Free Roam)
    11: ("/Game/Map/MidgarCityS4/Level/MidgarCityS4", 11, 1, 3, 4, 1, 1, 0),          # SIGHTSEEING_CITY -> Midgar Upper Plate S4 (Free Roam)
    12: ("/Game/Map/MidgarCityS4/Level/MidgarCityS4", 12, 1, 3, 4, 1, 16, 1),         # PRIVATE_MATCH_CITY -> Midgar Upper Plate S4
    13: ("/Game/Map/MidgarSlum_Variant1/Level/MidgarSlum_Variant1", 13, 3, 4, 0, 1, 6, 1),  # VARIANT_MATCH -> MidgarSlum_Variant1 (Trio)
    14: ("/Game/Map/MidgarSlum_Variant2/Level/MidgarSlum_Variant2", 14, 3, 5, 0, 1, 6, 1),  # PRIVATE_VARIANT_MATCH -> MidgarSlum_Variant2
}


async def _send_ws_set(targets: set, path: str, data: dict) -> int:
    payload = json.dumps({"path": path, "data": data}, ensure_ascii=False)
    dead = []
    sent = 0
    for ws in list(targets):
        if ws.closed:
            dead.append(ws)
            continue
        try:
            await ws.send_str(payload)
            sent += 1
        except Exception as exc:
            print(f"         !! WS push error ({path}): {exc}", flush=True)
            dead.append(ws)
    for ws in dead:
        STATE["ws_clients"].discard(ws)
        for s in WS_BY_PLAYER.values():
            s.discard(ws)
    return sent


async def push_ws_notification(path: str, data: dict):
    """Broadcast a JSON notification frame to all connected UStWebSocketClient instances."""
    sent = await _send_ws_set(STATE["ws_clients"], path, data)
    print(f"         -> WS_PUSH(all) path={path} clients={sent}", flush=True)


async def push_ws_to_player(player_id: int, path: str, data: dict):
    """Push a JSON notification frame only to a specific player's WebSocket(s)."""
    sockets = WS_BY_PLAYER.get(int(player_id))
    if not sockets:
        return
    sent = await _send_ws_set(sockets, path, data)
    print(f"         -> WS_PUSH(pid={player_id}) path={path} clients={sent}", flush=True)


async def push_ws_to_players(player_ids, path: str, data: dict):
    targets = set()
    for pid in set(int(p) for p in player_ids):
        targets.update(WS_BY_PLAYER.get(pid, ()))
    if not targets:
        return
    sent = await _send_ws_set(targets, path, data)
    print(f"         -> WS_PUSH(pids={sorted(set(int(p) for p in player_ids))}) path={path} clients={sent}", flush=True)


async def broadcast_status_to_friends(player_id: int, old_status: int, new_status: int):
    """Notify online friends whenever a player comes online, goes offline, or changes activity."""
    summary = mp_db.get_player_summary(player_id)
    if not summary:
        return
    friend_ids = mp_db.get_friend_ids(player_id)
    if not friend_ids:
        return
    was_on = (old_status != 0)
    now_on = (summary["online_status"] != 0)
    diff = (1 if (not was_on and now_on) else (-1 if (was_on and not now_on) else 0))
    payload = {
        "state_code": 0,
        "st_player_id": int(player_id),
        "player_status": summary["online_status"],
        "battle_mode_id": summary["battle_mode_id"],
        "party_member_count": mp_state.get_party_count(player_id),
        "party_member_max_count": 3,
        "last_logout_at": summary["last_logout_at"],
        "on_line_count_difference": diff,
    }
    await push_ws_to_players(friend_ids, "notification/status/load", payload)


async def _dispatch_notifs(notifs: list[dict]):
    """Deliver a list of {recipients, path, payload} WS notifications from mp_state."""
    for n in notifs:
        recips = n.get("recipients") or []
        if recips:
            await push_ws_to_players(recips, n["path"], n["payload"])


# =============================================================================
# MATCHMAKING QUEUE & CROSS-PLAY VIRTUAL LOBBY COORDINATOR (Phase 4)
# =============================================================================
# Key: (bm_id, map_id, join_type) -> {"players": [pid, ...], "region_id": int, "task": asyncio.Task | None}
MATCH_QUEUE: dict[tuple[int, int, int], dict] = {}
PLAYER_QUEUE_KEY: dict[int, tuple[int, int, int]] = {}
# Players currently traveling/playing inside a battle (do NOT dissolve party on Lobby WS close!)
IN_MATCH_PLAYERS: set[int] = set()
# Per-host asyncio.Event triggered by POST /mp/match/host_ready once ListenServer UDP 7777 is live
HOST_READY_EVENTS: dict[int, asyncio.Event] = {}
# Per-host queue of guest PIDs whose unique avatar/skin JSON must be armed on the host before they connect
MATCH_PENDING_GUESTS: dict[int, list[int]] = {}
GUEST_ARMED_EVENTS: dict[tuple[int, int], asyncio.Event] = {}
# Latest Team Chat message per party/room for Laya AI Companion order understanding
LAST_TEAM_CHAT: dict[str, dict] = {}
LAYA_BRAIN_URL = "http://127.0.0.1:18099/decide"
LAYA_STATE_URL = "http://127.0.0.1:18099/state"


async def _notify_laya_state(enabled: bool) -> None:
    """Tell local laya_brain.py to lazy-load (ON) or unload/standby (OFF) the neural model."""
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=1.5)) as cli:
            async with cli.post(LAYA_STATE_URL, json={"enabled": bool(enabled)}) as resp:
                await resp.read()
    except Exception:
        pass


def _cancel_queue_entry(pid: int) -> bool:
    """Remove a player from solo matchmaking queue if present."""
    pid = int(pid)
    qkey = PLAYER_QUEUE_KEY.pop(pid, None)
    if not qkey:
        return False
    bucket = MATCH_QUEUE.get(qkey)
    if bucket:
        if pid in bucket["players"]:
            bucket["players"].remove(pid)
        if not bucket["players"]:
            t = bucket.get("task")
            if t and not t.done():
                t.cancel()
            MATCH_QUEUE.pop(qkey, None)
    return True


def _resolve_match_map_and_opts(
    mode_id: int,
    sel_map_id: int,
    sel_team: int,
    is_multiplayer: bool,
    override_max_players: int | None = None,
    override_fill_bot: int | None = None,
) -> tuple[str, str, dict]:
    """Compute (target_map, url_opts, match_meta) using verified UE4 ListenServer options."""
    target_map, bm_id, join_type, map_id, season_id, env_id, max_players, fill_bot = MODE_TO_MAP.get(
        int(mode_id), ("/Game/Map/MidgarSlumS4/Level/MidgarSlumS4", 2, 1, 1, 4, 1, 16, 1)
    )
    if mode_id in (1, 2, 6, 8, 9, 12) and sel_team in (1, 3):
        join_type = int(sel_team)
    lobby_sid = lobby.season_id()
    if mode_id in (1, 2, 6, 8, 9, 12):
        if sel_map_id == 3:
            target_map, map_id = "/Game/Map/MidgarCityS4/Level/MidgarCityS4", 3
        elif sel_map_id == 1:
            target_map, map_id = "/Game/Map/MidgarSlumS4/Level/MidgarSlumS4", 1
        season_id = 5 if lobby_sid == 5 else 4
        env_id = 2 if random.randint(1, 100) <= 20 else 1
    elif mode_id in (10, 11):
        if sel_map_id == 3 or mode_id == 11:
            target_map, bm_id, map_id = "/Game/Map/MidgarCityS4/Level/MidgarCityS4", 11, 3
        else:
            target_map, bm_id, map_id = "/Game/Map/MidgarSlumS4/Level/MidgarSlumS4", 10, 1
        season_id = 5 if lobby_sid == 5 else 4
        env_id = 2 if random.randint(1, 100) <= 20 else 1

    if override_max_players is not None and int(override_max_players) > 0:
        max_players = int(override_max_players)
    if override_fill_bot is not None:
        fill_bot = 1 if override_fill_bot else 0

    cfg = mp_db.get_server_config()
    wait_sec = int(cfg.get("matching_wait_seconds", 30)) if is_multiplayer else 3

    if bm_id == 4:
        opts = (
            f"?battle_mode_id=4"
            f"?battle_environment={env_id}"
            f"?player_count_max={max_players}"
            f"?fill_bot={fill_bot}"
            f"?dummy="
        )
    else:
        opts = (
            f"?listen"
            f"?battle_mode_id={bm_id}"
            f"?battle_join_type={join_type}"
            f"?battle_map_id={map_id}"
            f"?battle_environment={env_id}"
            f"?season_id={season_id}"
            f"?player_count_max={max_players}"
            f"?fill_bot={fill_bot}"
            f"?gamelift=0"
            f"?backend_server=0"
            f"?enable_dc=0"
            f"?matching_wait_seconds={wait_sec}"
            f"?waiting_start_limit_seconds=43200"
            f"?dummy="
        )

    meta = {
        "battle_mode_id": bm_id,
        "team_type": join_type,
        "battle_map_id": map_id,
        "battle_environment": env_id,
        "season_id": lobby_sid,
        "total_player_count": max_players,
    }
    return target_map, opts, meta


async def _launch_battle_group(
    participant_ids: list[int],
    leader_id: int,
    mode_id: int,
    sel_map_id: int,
    sel_team: int,
    region_id: int,
    override_max_players: int | None = None,
    override_fill_bot: int | None = None,
    send_start_notif: bool = True,
):
    """Launch a solo or multi-player cross-play match with Pre-Battle Virtual Lobby."""
    pids = list(dict.fromkeys(int(p) for p in participant_ids))
    is_mp = len(pids) >= 2
    target_map, opts, meta = _resolve_match_map_and_opts(
        mode_id, sel_map_id, sel_team, is_multiplayer=is_mp,
        override_max_players=override_max_players, override_fill_bot=override_fill_bot,
    )

    # Record per-player active match meta & Recently Met Candidates
    for pid in pids:
        tok = player_db.set_current_player(pid)
        try:
            lobby.set_active_match_meta(dict(meta))
        finally:
            player_db.reset_current_player(tok)
    if is_mp:
        mp_db.record_recent_met(pids)

    if send_start_notif:
        await push_ws_to_players(pids, "notification/matching/start", {
            "state_code": 0,
            "matching_channel": "local_match",
        })

    host_pid, host_ip = mp_state.elect_listen_host(pids, leader_id)
    guests = [p for p in pids if p != host_pid]
    for p in pids:
        IN_MATCH_PLAYERS.add(p)
    ready_ev = asyncio.Event()
    HOST_READY_EVENTS[host_pid] = ready_ev
    if guests:
        MATCH_PENDING_GUESTS[host_pid] = list(guests)
        for gpid in guests:
            GUEST_ARMED_EVENTS[(host_pid, gpid)] = asyncio.Event()
    print(
        f"         [MATCH LAUNCH] pids={pids} host={host_pid}({host_ip}) guests={guests} "
        f"mode={meta['battle_mode_id']} team={meta['team_type']} map={target_map}{opts}",
        flush=True,
    )

    await asyncio.sleep(0.35)
    # 1. Host opens ListenServer map (starts Pre-Battle Virtual Lobby on UDP 7777)
    await push_ws_to_player(host_pid, "notification/matching/succeed", {
        "state_code": 0,
        "matching_channel": "local_match",
        "matching_region_id": int(region_id),
        "player_session_id": f"local_player_session_{host_pid}",
        "players": pids,
        "ip_address": f"{target_map}{opts}",
        "port": 1,
    })

    # 2. Wait until Host signals /mp/match/host_ready (map loaded & UDP 7777 ticking),
    #    then arm each guest's exact skin/avatar JSON on the host before letting that guest connect!
    if guests:
        cfg = mp_db.get_server_config()
        max_wait = max(2.0, float(cfg.get("host_boot_delay_sec", 25.0)))
        try:
            await asyncio.wait_for(ready_ev.wait(), timeout=max_wait)
            print(f"         [MATCH LAUNCH] host={host_pid} signaled host_ready -> arming & sending guests {guests} to {host_ip}:7777", flush=True)
        except asyncio.TimeoutError:
            print(f"         [MATCH LAUNCH] host={host_pid} ready wait timed out ({max_wait}s) -> sending guests {guests} to {host_ip}:7777", flush=True)
        HOST_READY_EVENTS.pop(host_pid, None)
        for idx, gpid in enumerate(guests):
            armed_ev = GUEST_ARMED_EVENTS.get((host_pid, gpid))
            if armed_ev is not None:
                try:
                    await asyncio.wait_for(armed_ev.wait(), timeout=2.5)
                    print(f"         [MATCH LAUNCH] guest={gpid} skin armed on host={host_pid} -> releasing connect", flush=True)
                except asyncio.TimeoutError:
                    print(f"         [MATCH LAUNCH] guest={gpid} skin arm wait timed out -> releasing connect anyway", flush=True)
                GUEST_ARMED_EVENTS.pop((host_pid, gpid), None)
            await push_ws_to_player(gpid, "notification/matching/succeed", {
                "state_code": 0,
                "matching_channel": "local_match",
                "matching_region_id": int(region_id),
                "player_session_id": f"local_player_session_{gpid}",
                "players": pids,
                "ip_address": host_ip,
                "port": 7777,
            })
            if idx + 1 < len(guests):
                await asyncio.sleep(1.5)
        MATCH_PENDING_GUESTS.pop(host_pid, None)
    else:
        HOST_READY_EVENTS.pop(host_pid, None)


def _build_local_player_data_json() -> str:
    """Legacy tutorial payload; normal matching uses the verified listen-server path."""
    avatar = lobby.current_avatar_fields()
    return json.dumps({
        "state_code": 0,
        "player_session_id": "local_player_session_100001",
        "st_player_id": PLAYER_ID_STR,
        "player_name": player_db.load()["name"],
        "player_data": dict(avatar, st_player_id=PLAYER_ID_INT, name=player_db.load()["name"]),
    })


def _build_battle_player_data_json(player_id: int | None = None) -> str:
    """Player data for StSystemLibrary.SetLocalInitialBattleJoinData (the tutorial's official path),
    sent in the lobby/entry/register response and stored by the Lua mod before the travel.

    libUE4.so 1.0.28: the join preparation 0x5e2d8d8 copies this string into join.player_data, which
    0x5f30960 reads as character.{avatar,facial,facial_parameter} (item lists at 0x5f32038/0x5f326ac,
    contour and linear RGB colors at 0x5f310c0). It used to read it only when standalone; the native
    patch "Battle join: use local initial join data on ListenServer" (tools/patch_libue4_midgar_stream.py)
    lets the verified listen-server matches use it too (the Training black screen came from dropping
    ?listen, which stays in every URL).
    """
    tok = player_db.set_current_player(int(player_id)) if player_id is not None else None
    try:
        a = player_db.current_avatar()
    finally:
        if tok is not None:
            player_db.reset_current_player(tok)

    def color(field, part):
        color_id = lobby._valid_color(a[field], part)
        row = next(c for c in lobby.CATALOG["facial_colors"] if c["id"] == color_id and c["part"] == part)
        return dict(zip(("red", "green", "blue"), row["rgb"]))

    # Apply the same legacy-save color/contour fallback as the customization screen.
    contours = next((p["contours"] for p in lobby.CATALOG["facial_presets"]
                     if p["parts"] == "Face" and p["item"] == a["face"] and p["contours"]), [])
    contour = a["contour"] if not contours or a["contour"] in contours else contours[0]
    payload = {
        "character": {
            "avatar": [a[key] for key in ("head", "hair", "body", "back_bling", "head_attachment", "facial_attachment")
                       if a[key] > 0],
            "facial": [a[key] for key in ("face", "eyebrow", "eye", "nose", "mouth") if a[key] > 0],
            "facial_parameter": {
                "contour_id": contour,
                "facial_color": {
                    "hair_color": color("hair_color", lobby.COLOR_HAIR),
                    "left_eye_color": color("left_eye_color", lobby.COLOR_EYES),
                    "right_eye_color": color("right_eye_color", lobby.COLOR_EYES),
                    "skin_color": color("skin_color", lobby.COLOR_SKIN),
                },
            },
        },
        "voice": {"preset_id": a["voice_preset"], "item_ids": []},
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def log_request(entry: dict):
    with open(REQUEST_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    ts = entry["ts"][11:19]
    extra = ""
    if entry.get("ninja_meta"):
        m = entry["ninja_meta"]
        extra = f" [NINJA {m['cipher_name']} magic={m['magic_ok']} ver={m['version_ok']} mac={m['mac_ok']}]"
    print(f"[{ts}] {entry['method']} {entry['host']}{entry['path']} (body={entry['body_len']}B){extra}", flush=True)
    if entry.get("decoded_msgpack") is not None:
        print(f"         msgpack: {str(entry['decoded_msgpack'])[:300]}", flush=True)
    elif entry.get("body_preview") and not entry.get("ninja_meta"):
        print(f"         body: {entry['body_preview'][:200]}", flush=True)


def _now_ms() -> int:
    return int(datetime.datetime.now(datetime.timezone.utc).timestamp() * 1000)


def _now_sec() -> int:
    return int(datetime.datetime.now(datetime.timezone.utc).timestamp())


def _resp_b64_msgpack(payload: dict, extra_headers: dict = None) -> web.Response:
    packed = msgpack.packb(payload, use_bin_type=True)
    body = base64.b64encode(packed)
    hdrs = {"x-timestamp": str(_now_ms())}
    if extra_headers:
        hdrs.update(extra_headers)
    print(f"         -> b64_msgpack path={payload.get('path')} state_code={payload.get('state_code')} ({len(body)}B)", flush=True)
    return web.Response(body=body, status=200, content_type="application/octet-stream", headers=hdrs)




def _resp_ninja_msgpack(payload: dict, extra_headers: dict = None, shared_token: str = None) -> web.Response:
    packed = msgpack.packb(payload, use_bin_type=True)
    tok = shared_token or _current_shared_token.get()
    frame = ninja_codec.ninja_encrypt(packed, tok)
    hdrs = {"x-timestamp": str(_now_ms())}
    if extra_headers:
        hdrs.update(extra_headers)
    print(f"         -> ninja_msgpack pid={player_db.current_player_id()} path={payload.get('path')} state_code={payload.get('state_code')} (plain={len(packed)}B frame={len(frame)}B)", flush=True)
    return web.Response(body=frame, status=200, content_type="application/octet-stream", headers=hdrs)


def _selected_match_for(pid: int) -> dict:
    sel = STATE["selected_match_by_player"].get(int(pid))
    if sel is None:
        sel = dict(STATE["selected_match"])
        STATE["selected_match_by_player"][int(pid)] = sel
    return sel


def _build_lobby_load_data() -> dict:
    """Build complete PK_LOBBY_LOBBY_LOAD data matching all 14 Lua model consumers."""
    data = _legacy_lobby_load_data()
    data.update(lobby.lobby_load_overrides())
    data.update(mp_state.build_lobby_party_overrides(player_db.current_player_id()))
    return data


def _legacy_lobby_load_data() -> dict:
    pid = player_db.current_player_id()
    pname = player_db.load()["name"]
    sel = _selected_match_for(pid)
    friends = mp_db.get_friends(pid)
    online_friends = sum(1 for f in friends if f["online_status"] != 0)
    req_count = mp_db.get_incoming_request_count(pid)
    future_sec = 86400 * 365  # remaining seconds (not Unix epoch!)

    return {
        # Basic player & settings
        "enabled_fps": True,
        "name": pname,
        "level": 1,
        "season_id": 4,
        "battle_pass_end_sec": future_sec,
        "is_battle_pass_purchased": True,
        "battle_pass_unconfirmed_reward": False,
        "current_battle_pass_exp": 0,

        # Battle rule (2 = FREE_MATCH; 1 = SOLO_MODE; map 3 = Upper Plate / 1 = Undercity)
        "battle_mode_id": sel["battle_mode_id"],
        "team_type": sel["team_type"],
        "auto_matching": sel["auto_matching"],
        "battle_map_id": sel["battle_map_id"],
        "demand": False,

        # Player avatar info (real starter Male preset from DT_AvatarPresetItemMaster[1] & DT_FacialItemMaster)
        "head_item_id": 72001001,
        "hair_item_id": 78001001,
        "face_item_id": 81001001,
        "body_item_id": 75201010,
        "back_bling_item_id": 0,
        "facial_attachment_item_id": 0,
        "head_attachment_item_id": 0,
        "eye_item_id": 83001001,
        "eyebrow_item_id": 82001001,
        "mouth_item_id": 85001001,
        "nose_item_id": 84001001,
        "contour_id": 1,
        "hair_color_id": 1,
        "left_eye_color_id": 1,
        "right_eye_color_id": 1,
        "skin_color_id": 1,
        "sex": 1,
        "voice_preset_id": 101,

        # Party avatar arrays (1-element matching st_player_ids)
        "leader_st_player_id": pid,
        "st_player_ids": [pid],
        "player_names": [pname],
        "honor_item_id": 0,
        "honor_item_ids": [0],
        "rating_ids": [1],
        "nameplate_id": 0,
        "nameplate_ids": [0],
        "last_logout_ats": [0],
        "player_statuses": [1],
        "registered_st_player_ids": [],

        "head_item_ids": [72001001],
        "hair_item_ids": [78001001],
        "face_item_ids": [81001001],
        "body_item_ids": [75201010],
        "back_bling_item_ids": [0],
        "facial_attachment_item_ids": [0],
        "head_attachment_item_ids": [0],
        "eye_item_ids": [83001001],
        "eyebrow_item_ids": [82001001],
        "mouth_item_ids": [85001001],
        "nose_item_ids": [84001001],
        "contour_ids": [1],
        "hair_color_ids": [1],
        "left_eye_color_ids": [1],
        "right_eye_color_ids": [1],
        "skin_color_ids": [1],
        "sexes": [1],
        "voice_preset_ids": [101],

        # Chocobo info (valid base color=1, appearance=1 from DT_ChocoboColorMaster & DT_ChocoboAppearanceMaster)
        "color_of_chocobo": 1,
        "appearance_of_chocobo": 1,
        "harness_item_id": 0,
        "saddle_item_id": 0,
        "barding_item_id": 0,
        "initial_chocobo_appearance": 1,
        "initial_chocobo_color": 1,
        "colors_of_chocobo": [1],
        "appearances_of_chocobo": [1],
        "harness_item_ids": [0],
        "saddle_item_ids": [0],
        "barding_item_ids": [0],

        # Battle event tickets (for Variant Match ticket display)
        "battle_event_battle_mode_ids": [13],
        "battle_event_item_ids": [1],
        "battle_event_item_types": [1],
        "battle_event_item_quantities": [10],

        # Friends & chat
        "friend_count_on_line": online_friends,
        "friend_request_count": req_count,
        "battle_result_exists": lobby.has_pending_battle_result(),
        "chat_host": "ff7fs.local",
        "chat_password": _current_session_id.get(),
        "party_chat_room_id": 0,
        "room_chat_room_id": 0,

        # Present box (empty)
        "present_ids": [],
        "types_of_present": [],
        "names_of_present": [],
        "present_message_texts_of_present": [],

        # Rating & ProfileModel (MUST include both Solo=1 and Trio=3 so ModeSelectPresenter:initializeView()
        # does NOT crash on RankIconUtility.createRankIconView(nil) and freeze WindowManager!)
        "team_types_of_rating": [1, 3],
        "rating_ids_of_rating": [1, 1],
        "ratings": [1000, 1000],
        "min_ratings": [0, 0],
        "max_ratings": [2000, 2000],
        "rankings": [1, 1],
        "border_ranking": 100,
        "rating_result_exists": False,
        "changed_team_types": [],
        "pre_rating_ids": [],
        "pre_main_ranks": [],
        "pre_sub_ranks": [],
        "post_rating_ids": [],
        "post_main_ranks": [],
        "post_sub_ranks": [],
        "rating_ids_of_rating_master": [1],
        "main_ranks": [1],
        "sub_ranks": [1],

        # Home background (/Game/Lobby/LobbyHome/LobbyHome_N/LobbyHome_N) & BGM
        "home_background_id": 1 if int(player_db.load().get("home_background_id", 1)) in lobby.EXCLUDED_HOME_BACKGROUNDS else int(player_db.load().get("home_background_id", 1)),
        "event_item_ids": [],
        "new_arrivals_of_event_item": [],
        "bgm_item_id": lobby.equipped_home_bgm_id(),

        # Misc flags
        "expired_piece_item_exists": False,
        "is_speech_transcription": False,
        "is_possessing_expired_item": False,
        "is_creatable_room": True,
        "room_status": 0,
        "is_room_open": False,
        "penalty_end_sec": 0,
        "discount_percent_for_lobby": 0,

        # Shop & Moogle shop
        "new_arrival_of_shop": False,
        "destination_of_shop_top_master": 0,
        "gacha_id_of_shop_top_master": 0,
        "moogle_shop_type": 0,

        # Friend scout (omit is_scout_new_arrival_info or keep false with empty tables)
        "total_gem_quantity_of_scout_challenge_reward_master": 0,

        # Tournament
        "is_opened_tournament": False,
        "is_opened_tournament_qualifier": False,
        "is_opened_tournament_entry": False,  # v1.0.28 (LobbyModel.updateTournamentButtonState)

        # Tutorial: driven by player.json ("tutorial_completed" / "next_tutorial_step")
        "next_tutorial_step": int(player_db.load().get("next_tutorial_step", 9999)),
        "tutorial_completed": bool(player_db.load().get("tutorial_completed", True)),

        # ChallengeModel (LobbyChallengePresenter requires at least 1 panel so updateChallengePanelDeco(1) never indexes nil!)
        "challenge_indexes": [1],
        "challenge_types": [1],
        "challenge_ids": [1],
        "challenge_group_ids": [1],
        "end_secs_of_challenge_master": [86400],
        "challenge_action_ids": [1],
        "measurement_values": [0],
        "achievement_counts": [1],
        "selection_counts": [0],
        "current_values": [0],
        "values": [1],
        "item_types_of_challenge_reward_master": [8],
        "item_ids_of_challenge_reward_master": [0],
        "quantities_of_challenge_reward_master": [100],
        "challenge_id_of_challenge_point_reward_master": 0,
        "current_point": 0,
        "next_reward_point": 0,
        "new_arrival_of_challenge": False,

        # ChocoboFarmModel
        "new_arrival_or_hatchable": False,

        # ControlEventRankingModel
        "battle_event_id": 0,
        "control_point": 0,
        "conrol_ranking": 0,

        # LockerEmoteModel
        "item_ids_of_emote_preset": [],
        "slots_of_emote_preset": [],

        # LoginBonusModel
        "login_bonus_ids": [],
        "counts": [],
        "ends_secs_of_login_bonus_master": [],
        "color_types": [],
        "is_received": [],
        "item_ids_of_login_bonus_reward_master": [],
        "item_types_of_login_bonus_reward_master": [],
        "quantities_of_login_bonus_reward_master": [],

        # ResourcesModel (8=GIL, 30=GEM / Shinra Credits, 13=RESOURCE Private Match Key)
        "item_types": [8, 30, 13],
        "item_ids": [0, 0, 90001001],
        "quantities": [99999, 9999, 99],

        # NoticeModel
        "new_arrivals_of_information_master": [],
        "problem_information_url": "",
        "movie_ids": [],
        "end_secs_of_movie_master": [],
        "banner_ids": [],
        "destinations_of_banner_master": [],
        "urls_of_banner_master": [],
        "texts_of_banner_master": [],
        "end_secs_of_banner_master": [],
        "gacha_ids_of_banner_master": [],
        "piece_ids_of_banner_master": [],
        "battle_event_ids_of_banner_master": [],

        # LobbyPartyRecruitmentModel
        "recruit_status": 0,
        "recruit_elapsed_sec": 0,
        "recruit_count": 0,
    }


async def handle_ws(request: web.Request):
    ws = web.WebSocketResponse(heartbeat=None)
    await ws.prepare(request)
    STATE["ws_clients"].add(ws)

    # Identify connected player from St-Player-Id / Unique-Net-Id headers (or session cookie)
    ws_pid = None
    sid_hdr = request.headers.get("Unique-Net-Id") or request.cookies.get("st_session") or ""
    if sid_hdr:
        sess = mp_db.get_session(sid_hdr)
        if sess:
            ws_pid = int(sess["player_id"])
    if ws_pid is None:
        raw_pid = request.headers.get("St-Player-Id") or ""
        if raw_pid.isdigit():
            ws_pid = int(raw_pid)
    if ws_pid is None:
        ws_pid = PLAYER_ID_INT

    first_socket = not bool(WS_BY_PLAYER.get(ws_pid))
    WS_BY_PLAYER.setdefault(ws_pid, set()).add(ws)
    mp_state.set_peer_info(ws_pid, remote_ip=request.remote or "")
    if first_socket and mp_db.has_account(ws_pid):
        old_st, new_st = mp_db.set_online_status(ws_pid, 1, 0)
        asyncio.create_task(broadcast_status_to_friends(ws_pid, old_st, new_st))
    print(f"         [WS_OPEN] pid={ws_pid} ip={request.remote} sid={sid_hdr[:24]} online_players={len(WS_BY_PLAYER)}", flush=True)

    log_request({
        "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "method": "WS_OPEN",
        "host": request.host,
        "path": request.path_qs,
        "player_id": ws_pid,
        "headers": dict(request.headers),
        "body_len": 0,
    })

    async def ping_loop():
        try:
            while not ws.closed:
                await asyncio.sleep(10)
                if not ws.closed:
                    await ws.ping(b"ping")
        except Exception:
            pass

    ping_task = asyncio.create_task(ping_loop())
    try:
        async for msg in ws:
            log_request({
                "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                "method": f"WS_{msg.type.name}",
                "host": request.host,
                "path": request.path_qs,
                "player_id": ws_pid,
                "headers": {},
                "body_len": len(msg.data) if isinstance(msg.data, (bytes, str)) else 0,
                "body_preview": repr(msg.data)[:400],
            })
    finally:
        ping_task.cancel()
        STATE["ws_clients"].discard(ws)
        pset = WS_BY_PLAYER.get(ws_pid)
        if pset is not None:
            pset.discard(ws)
            if not pset:
                WS_BY_PLAYER.pop(ws_pid, None)
                _cancel_queue_entry(ws_pid)
                if ws_pid not in IN_MATCH_PLAYERS:
                    dc_notifs = mp_state.on_player_disconnect(ws_pid)
                    if dc_notifs:
                        asyncio.create_task(_dispatch_notifs(dc_notifs))
                    if mp_db.has_account(ws_pid):
                        old_st, new_st = mp_db.set_online_status(ws_pid, 0, 0)
                        asyncio.create_task(broadcast_status_to_friends(ws_pid, old_st, new_st))
                else:
                    print(f"         [WS_CLOSE] pid={ws_pid} is in battle -> preserving party/room", flush=True)
        print(f"         [WS_CLOSE] pid={ws_pid} online_players={len(WS_BY_PLAYER)}", flush=True)
        log_request({
            "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "method": "WS_CLOSE",
            "host": request.host,
            "path": request.path_qs,
            "player_id": ws_pid,
            "headers": {},
            "body_len": 0,
        })
    return ws


def _resolve_session_and_decrypt(request: web.Request, raw: bytes):
    """Resolve per-client session & decrypt Ninja payload using that client's shared_token.

    Returns (session_dict_or_None, is_ninja, ninja_meta, decoded_mp).
    """
    sid = request.cookies.get("st_session") or request.headers.get("X-FF7FS-Session") or ""
    sess = mp_db.get_session(sid) if sid else None

    is_ninja = False
    ninja_meta = None
    decoded_mp = None

    if len(raw) >= 0x38:
        try:
            meta = ninja_codec.parse_header(raw)
            if meta["magic_ok"] and meta["version_ok"]:
                is_ninja = True
                # 1. Try session from cookie first
                candidates = []
                if sess:
                    candidates.append(sess)
                # 2. Fallback: try recent sessions (e.g. if cookie not yet sent or stale)
                for r in mp_db.list_recent_sessions(32):
                    if not sess or r["session_id"] != sess["session_id"]:
                        candidates.append(r)
                # A wrong token can still "decrypt" to garbage (or raise), so the trailer MAC decides
                # which session sent the frame. Every Ninja request logged from the game has a valid MAC.
                for cand in candidates:
                    try:
                        nm, plain = ninja_codec.ninja_verify_and_decrypt(raw, cand["shared_token"])
                    except ValueError:
                        continue
                    if plain is not None and nm.get("mac_ok"):
                        sess = cand
                        ninja_meta = nm
                        try:
                            decoded_mp = msgpack.unpackb(plain, raw=False)
                        except Exception:
                            pass
                        break
                # 3. Legacy single-player fallback token
                if decoded_mp is None:
                    nm, plain = ninja_codec.ninja_verify_and_decrypt(raw, STATE["shared_token"])
                    if plain is not None:
                        ninja_meta = nm
                        try:
                            decoded_mp = msgpack.unpackb(plain, raw=False)
                        except Exception:
                            pass
        except Exception:
            pass

    if sess:
        mp_db.touch_session(sess["session_id"], request.remote or "")
    return sess, is_ninja, ninja_meta, decoded_mp


async def handle_any(request: web.Request):
    if request.headers.get("Upgrade", "").lower() == "websocket":
        return await handle_ws(request)

    raw = await request.read()
    sess, is_ninja_request, ninja_meta, decoded_mp = _resolve_session_and_decrypt(request, raw)
    active_pid = int(sess["player_id"]) if sess else PLAYER_ID_INT
    active_tok = sess["shared_token"] if sess else STATE["shared_token"]
    active_sid = sess["session_id"] if sess else STATE["session_id"]

    pid_ctx = player_db.set_current_player(active_pid)
    tok_ctx = _current_shared_token.set(active_tok)
    sid_ctx = _current_session_id.set(active_sid)
    try:
        return await _handle_any_in_context(request, raw, sess, is_ninja_request, ninja_meta, decoded_mp)
    finally:
        player_db.reset_current_player(pid_ctx)
        _current_shared_token.reset(tok_ctx)
        _current_session_id.reset(sid_ctx)


async def _handle_any_in_context(request: web.Request, raw: bytes, sess, is_ninja_request: bool, ninja_meta, decoded_mp):
    decoded_json = None

    preview = ""
    if not is_ninja_request:
        try:
            preview = raw.decode("utf-8")
            if preview.startswith("{"):
                try:
                    decoded_json = json.loads(preview)
                except Exception:
                    pass
            if decoded_json is None:
                try:
                    decoded_mp = msgpack.unpackb(base64.b64decode(preview), raw=False)
                except Exception:
                    pass
        except UnicodeDecodeError:
            preview = raw[:256].hex()
            try:
                decoded_mp = msgpack.unpackb(raw, raw=False)
            except Exception:
                pass
    else:
        preview = raw[:64].hex()

    host = request.headers.get("X-Original-Host", request.host)
    entry = {
        "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "method": request.method,
        "host": host,
        "path": request.path_qs,
        "headers": dict(request.headers),
        "body_len": len(raw),
        "body_preview": preview[:2000],
        "decoded_msgpack": decoded_mp,
        "decoded_json": decoded_json,
        "ninja_meta": ninja_meta,
    }
    log_request(entry)

    if request.path in ("/health", "/mp/server/info"):
        cfg = mp_db.get_server_config()
        return web.json_response({
            "status": "ok",
            "server": "ff7fs-personal-multiplayer",
            "server_name": cfg.get("server_name", "FF7FS Personal Server"),
            "version": "1.0.25/1.0.28",
            "requires_password": bool((cfg.get("server_password") or "").strip()),
            "online_players": len(WS_BY_PLAYER),
            "max_players": int(cfg.get("max_players", 32)),
            "ws_clients": len(STATE["ws_clients"]),
            "accounts": len(mp_db.list_all_accounts()),
            "time": _now_ms(),
        })

    if request.path == "/mp/match/host_ready":
        jbody = decoded_json if isinstance(decoded_json, dict) else {}
        pid = int(jbody.get("player_id") or player_db.current_player_id() or 0)
        ev = HOST_READY_EVENTS.get(pid)
        next_gpid = 0
        next_guest_json = ""
        pending = MATCH_PENDING_GUESTS.get(pid)
        if pending:
            next_gpid = int(pending.pop(0))
            next_guest_json = _build_battle_player_data_json(next_gpid)
            print(
                f"         [MATCH HOST_READY] pid={pid} ready -> sending unique skin/avatar JSON "
                f"({len(next_guest_json)}B) for guest={next_gpid}",
                flush=True,
            )
        elif ev is not None:
            print(f"         [MATCH HOST_READY] pid={pid} signaled ListenServer ready!", flush=True)
        else:
            print(f"         [MATCH HOST_READY] pid={pid} (no pending guests waiting)", flush=True)
        if ev is not None:
            ev.set()
        return web.json_response({
            "ok": True,
            "player_id": pid,
            "signaled": ev is not None,
            "next_guest_id": next_gpid,
            "next_guest_player_data": next_guest_json,
        })

    if request.path == "/mp/match/guest_armed":
        jbody = decoded_json if isinstance(decoded_json, dict) else {}
        host_pid = int(jbody.get("host_id") or player_db.current_player_id() or 0)
        gpid = int(jbody.get("guest_id") or 0)
        armed_ev = GUEST_ARMED_EVENTS.get((host_pid, gpid))
        if armed_ev is not None:
            armed_ev.set()
            print(f"         [MATCH GUEST_ARMED] host={host_pid} armed unique skin for guest={gpid}!", flush=True)
        return web.json_response({"ok": True, "host_id": host_pid, "guest_id": gpid, "signaled": armed_ev is not None})

    if request.path == "/mp/ai/decide":
        jbody = decoded_json if isinstance(decoded_json, dict) else {}
        pid = int(jbody.get("player_id") or player_db.current_player_id() or 0)
        role = str(jbody.get("role") or "ally").lower()
        chat_text = str(jbody.get("chat") or "").strip()
        matched_room = None
        # Inject latest unconsumed Team Chat message from a teammate (within last 15s)
        if role == "ally" and not chat_text:
            party = mp_state.get_party(pid)
            room_key = str(party.chat_room_id) if party else ""
            if room_key and room_key in LAST_TEAM_CHAT:
                entry = LAST_TEAM_CHAT[room_key]
                age = time.time() - float(entry.get("ts_sec", 0.0))
                if age <= 15.0 and int(entry.get("sender_id", 0)) != pid and pid not in entry.get("consumed", set()):
                    chat_text = str(entry.get("message") or "")
                    entry.setdefault("consumed", set()).add(pid)
                    matched_room = room_key

        brain_req = dict(jbody)
        brain_req.update({
            "role": role,
            "hp": float(jbody.get("hp", 100.0)),
            "ally_hp": float(jbody.get("ally_hp", 100.0)),
            "ally_dist_m": float(jbody.get("ally_dist_m", 0.0)),
            "enemy_dist_m": float(jbody.get("enemy_dist_m", 999.0)),
            "chat": chat_text,
        })
        out = None
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=0.85)) as cli:
                async with cli.post(LAYA_BRAIN_URL, json=brain_req) as resp:
                    if resp.status == 200:
                        out = await resp.json()
        except Exception:
            out = None

        if not isinstance(out, dict) or not out.get("ok"):
            # Fast deterministic fallback if laya_brain.py is still loading or offline
            hp = brain_req["hp"]
            ed = brain_req["enemy_dist_m"]
            ad = brain_req["ally_dist_m"]
            if role == "enemy":
                tactic = "retreat" if hp < 28 else ("flank" if ed < 16 else ("attack" if ed < 38 else "hunt"))
            else:
                low_chat = chat_text.lower()
                if any(k in low_chat for k in ("para", "espera", "fica", "aguarda", "hold")):
                    tactic = "hold"
                elif any(k in low_chat for k in ("cura", "socorro", "ajuda", "heal")):
                    tactic = "heal_ally"
                elif any(k in low_chat for k in ("recua", "foge", "retreat")):
                    tactic = "retreat"
                elif any(k in low_chat for k in ("ataca", "foca", "mata", "attack")):
                    tactic = "attack"
                elif hp < 25:
                    tactic = "retreat"
                elif brain_req["ally_hp"] < 40 and ad < 45:
                    tactic = "heal_ally"
                elif ed < 24 and ad < 28:
                    tactic = "attack"
                else:
                    tactic = "follow"
            out = {"ok": True, "engine": "fallback", "role": role, "tactic": tactic, "confidence": 1.0, "reply_pt": ""}

        # If Laya answered a teammate chat command, echo a short Portuguese ack into Team Chat!
        if matched_room and out.get("reply_pt") and pid > 0:
            saved = mp_db.save_chat_message("groupchat", pid, matched_room, str(out["reply_pt"]))
            try:
                recips = mp_state.get_chat_room_recipients(int(matched_room))
            except ValueError:
                recips = []
            if pid not in recips:
                recips.append(pid)
            asyncio.create_task(push_ws_to_players(recips, "notification/mp/chat", {
                "state_code": 0,
                "msg_type": "groupchat",
                "room_id": matched_room,
                "sender_id": pid,
                "message": saved["body"],
                "timestamp": saved["ts"],
            }))
        return web.json_response(out)

    if request.path == "/mp/settings":
        ini_path = os.environ.get("FF7FS_SETTINGS_INI") or os.path.normpath(
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "settings.ini")
        )
        raw_ini = ""
        try:
            if os.path.isfile(ini_path):
                with open(ini_path, "r", encoding="utf-8", errors="replace") as sf:
                    raw_ini = sf.read()
        except Exception as exc:
            print(f"         [SETTINGS] read error ({ini_path}): {exc}", flush=True)
        return web.json_response({"ok": bool(raw_ini), "path": os.path.basename(ini_path), "raw": raw_ini})

    if request.path == "/mp/diag/log":
        jbody = decoded_json if isinstance(decoded_json, dict) else {}
        pid = int(jbody.get("player_id") or player_db.current_player_id() or 0)
        tag = str(jbody.get("tag") or "DIAG")
        msg = str(jbody.get("msg") or "")
        print(f"         [CLIENT_DIAG] pid={pid} [{tag}] {msg}", flush=True)
        if tag == "LAYA_MODE":
            up = msg.strip().upper()
            if up == "ON":
                asyncio.create_task(_notify_laya_state(True))
            elif up == "OFF":
                asyncio.create_task(_notify_laya_state(False))
        elif tag == "LAYA_TOGGLE_UI":
            low = msg.lower()
            if "on=true" in low:
                asyncio.create_task(_notify_laya_state(True))
            elif "on=false" in low:
                asyncio.create_task(_notify_laya_state(False))
        return web.json_response({"ok": True})

    if request.path == "/mp/telemetry":
        jbody = decoded_json if isinstance(decoded_json, dict) else {}
        pid = int(jbody.get("player_id") or player_db.current_player_id() or 0)
        now_ts = time.time()
        jbody["ts"] = round(now_ts, 3)
        jbody["ts_iso"] = time.strftime("%H:%M:%S", time.localtime(now_ts))
        jbody["player_id"] = pid
        try:
            tele_dir = os.path.join(LOG_DIR, "telemetry")
            os.makedirs(tele_dir, exist_ok=True)
            match_id = str(jbody.get("match_id") or "")
            kind = str(jbody.get("kind") or "frame")
            ev = str(jbody.get("event") or "")
            global _TELE_STATE
            if "_TELE_STATE" not in globals():
                _TELE_STATE = {"match_id": "", "path": "", "last_ts": 0.0}
            need_new = (
                not _TELE_STATE["path"]
                or (match_id and match_id != _TELE_STATE["match_id"])
                or ev == "MATCH_START"
                or (now_ts - _TELE_STATE["last_ts"] > 120.0)
            )
            if need_new:
                stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime(now_ts))
                _TELE_STATE["match_id"] = match_id or stamp
                _TELE_STATE["path"] = os.path.join(tele_dir, f"match_{stamp}_p{pid}.jsonl")
                latest_path = os.path.join(tele_dir, "latest.jsonl")
                with open(latest_path, "w", encoding="utf-8") as lf:
                    lf.write("")
                print(f"         [TELEMETRY] Recording match -> {os.path.basename(_TELE_STATE['path'])}", flush=True)
            _TELE_STATE["last_ts"] = now_ts
            line = json.dumps(jbody, ensure_ascii=False, separators=(",", ":")) + "\n"
            with open(_TELE_STATE["path"], "a", encoding="utf-8") as tf:
                tf.write(line)
            with open(os.path.join(tele_dir, "latest.jsonl"), "a", encoding="utf-8") as lf:
                lf.write(line)
            if kind == "event" and ev in (
                "MATCH_START", "HELI_JUMP", "LANDED", "UNDER_FIRE",
                "PARKOUR_CLIMB", "ANTI_STUCK", "OPEN_BOX", "OPEN_DEATHBOX",
                "LOOT_UPGRADE", "HEAL_START", "HEAL_RESULT", "LUA_ERR",
            ):
                detail = str(jbody.get("detail") or "")
                print(f"         [TELE:{ev}] pid={pid} {detail}", flush=True)
        except Exception as exc:
            print(f"         [TELEMETRY] write err: {exc}", flush=True)
        return web.json_response({"ok": True})

    # =========================================================================
    # MULTIPLAYER CHAT BRIDGE (/mp/chat/*) — replaces external XMPP TCP server
    # =========================================================================
    if request.path.startswith("/mp/chat/"):
        me_pid = player_db.current_player_id()
        jbody = decoded_json if isinstance(decoded_json, dict) else {}
        if request.path == "/mp/chat/send":
            msg_type = str(jbody.get("type") or "chat")
            body_text = str(jbody.get("message") or "").strip()
            if not body_text:
                return web.json_response({"ok": False, "error": "empty_message"}, status=400)
            if msg_type == "chat":
                peer_id = int(jbody.get("to_player_id") or 0)
                if peer_id <= 0 or not mp_db.has_account(peer_id) or mp_db.is_blocked(me_pid, peer_id):
                    return web.json_response({"ok": False, "error": "invalid_or_blocked"}, status=403)
                saved = mp_db.save_chat_message("chat", me_pid, str(peer_id), body_text)
                ws_payload = {
                    "state_code": 0,
                    "msg_type": "chat",
                    "sender_id": me_pid,
                    "peer_id": peer_id,
                    "message": saved["body"],
                    "timestamp": saved["ts"],
                }
                asyncio.create_task(push_ws_to_players([me_pid, peer_id], "notification/mp/chat", ws_payload))
                return web.json_response({"ok": True, "message": saved})
            else:
                room_id = str(jbody.get("room_id") or "").strip()
                if not room_id:
                    return web.json_response({"ok": False, "error": "missing_room_id"}, status=400)
                saved = mp_db.save_chat_message("groupchat", me_pid, room_id, body_text)
                LAST_TEAM_CHAT[room_id] = {
                    "sender_id": me_pid,
                    "message": body_text,
                    "ts_sec": time.time(),
                    "consumed": set(),
                }
                ws_payload = {
                    "state_code": 0,
                    "msg_type": "groupchat",
                    "room_id": room_id,
                    "sender_id": me_pid,
                    "message": saved["body"],
                    "timestamp": saved["ts"],
                }
                # Deliver to members of this party/room chat (fallback to online if global)
                try:
                    room_recips = mp_state.get_chat_room_recipients(int(room_id))
                except ValueError:
                    room_recips = []
                recipients = room_recips or ([me_pid] if room_id == "0" else list(WS_BY_PLAYER.keys()) or [me_pid])
                if me_pid not in recipients:
                    recipients.append(me_pid)
                asyncio.create_task(push_ws_to_players(recipients, "notification/mp/chat", ws_payload))
                return web.json_response({"ok": True, "message": saved})

        if request.path == "/mp/chat/log":
            msg_type = str(jbody.get("type") or "chat")
            target = str(jbody.get("peer_id") or jbody.get("room_id") or "")
            if not target:
                return web.json_response({"ok": True, "messages": []})
            msgs = mp_db.get_chat_log(msg_type, me_pid, target, limit=80)
            return web.json_response({"ok": True, "messages": msgs})

        if request.path == "/mp/chat/threads":
            threads = mp_db.get_dm_threads(me_pid)
            return web.json_response({"ok": True, "threads": threads})

        if request.path == "/mp/chat/read":
            msg_type = "chat" if jbody.get("is_private", True) else "groupchat"
            target = str(jbody.get("id") or "")
            if target:
                mp_db.mark_chat_read(me_pid, msg_type, target)
            return web.json_response({"ok": True})

        if request.path == "/mp/chat/unread":
            threads = mp_db.get_dm_threads(me_pid)
            is_friend_unread = any(t["is_unread"] for t in threads)
            party_room = str(jbody.get("party_room_id") or "")
            priv_room = str(jbody.get("private_room_id") or "")
            party_last = mp_db.get_muc_last_message(me_pid, party_room) if party_room else None
            room_last = mp_db.get_muc_last_message(me_pid, priv_room) if priv_room else None
            return web.json_response({
                "ok": True,
                "is_friend_unread": is_friend_unread,
                "is_party_unread": bool(party_last and party_last["is_unread"]),
                "is_room_unread": bool(room_last and room_last["is_unread"]),
                "party_last": party_last,
                "room_last": room_last,
            })

    # Hot-reloadable override file (supports b64_msgpack, ninja_msgpack, raw_msgpack, json)
    override_path = os.path.join(BASE_DIR, "responses.json")
    if os.path.exists(override_path):
        try:
            with open(override_path, "r", encoding="utf-8") as f:
                overrides = json.load(f)
            req_key = decoded_mp.get("path") if isinstance(decoded_mp, dict) else None
            rule = overrides.get(req_key) or overrides.get(request.path) or overrides.get("*")
            if rule is not None:
                mode = rule.get("encoding", "b64_msgpack")
                status = int(rule.get("http_status", 200))
                hdrs = {"x-timestamp": str(_now_ms())}
                hdrs.update(rule.get("headers", {}))
                body_obj = rule.get("body", {})
                if mode == "ninja_msgpack":
                    body_bytes = ninja_codec.ninja_encrypt(
                        msgpack.packb(body_obj, use_bin_type=True),
                        STATE["shared_token"],
                    )
                    ctype = "application/octet-stream"
                elif mode == "b64_msgpack":
                    body_bytes = base64.b64encode(msgpack.packb(body_obj, use_bin_type=True))
                    ctype = "application/octet-stream"
                elif mode == "raw_msgpack":
                    body_bytes = msgpack.packb(body_obj, use_bin_type=True)
                    ctype = "application/octet-stream"
                else:
                    body_bytes = json.dumps(body_obj).encode("utf-8")
                    ctype = "application/json"
                print(f"         -> override [{req_key or request.path}] mode={mode} status={status} ({len(body_bytes)}B)", flush=True)
                return web.Response(body=body_bytes, status=status, content_type=ctype, headers=hdrs)
        except Exception as exc:
            print(f"         !! override error: {exc}", flush=True)

    path = request.path
    req_mp_path = decoded_mp.get("path") if isinstance(decoded_mp, dict) else None

    # [FF7FS VR/Quest] Match the incoming scheme (http vs https) so non-root Android/Quest 3
    # clients can talk directly over LAN/adb-reverse HTTP + WS without system CA or iptables.
    scheme = "http" if request.scheme == "http" else "https"
    ws_url = f"ws://{host}/ws" if (scheme == "http" and ":" in host) else f"ws://{host}:8080/ws"

    # =========================================================================
    # STAGE 1: POST /gateway/dispatch (Base64 + MsgPack)
    # =========================================================================
    if path == "/gateway/dispatch" or req_mp_path == "auth/gateway/dispatch":
        return _resp_b64_msgpack({
            "path": "auth/gateway/dispatch",
            "state_code": 0,
            "data": {
                "dlc_hash": "1",
                "asset_url": f"{scheme}://{host}/dlc",
                "auth_url_base": f"{scheme}://{host}",
                "auth_url_param": "/token/create",
                "privacy_policy_id": 0,
                "term_id": 0,
            },
        })

    # =========================================================================
    # STAGE 2: POST /token/create (Base64 + MsgPack)
    # =========================================================================
    if path == "/token/create" or req_mp_path == "auth/token/create":
        return _resp_b64_msgpack({
            "path": "auth/token/create",
            "state_code": 0,
            "data": {
                "auth_url_param": "/session/update",
                "bridge_url": f"{scheme}://{host}/bridge/session",
                "native_token": "local_native_token_100001",
            },
        })

    # =========================================================================
    # STAGE 3: POST /bridge/session (Plain JSON — per-client multi-account auth)
    # =========================================================================
    if path == "/bridge/session":
        jbody = decoded_json if isinstance(decoded_json, dict) else {}
        client_uuid = str(jbody.get("UUID") or jbody.get("uuid") or "").strip()
        srv_pw = str(jbody.get("serverPassword") or request.headers.get("X-FF7FS-Server-Password") or "")
        acct_name = str(jbody.get("accountName") or request.headers.get("X-FF7FS-Account") or "").strip()
        acct_pw = str(jbody.get("accountPassword") or request.headers.get("X-FF7FS-Account-Password") or "")

        if not mp_db.check_server_password(srv_pw):
            print(f"         !! /bridge/session rejected: wrong server password from {request.remote}", flush=True)
            return web.json_response({"error": "invalid_server_password"}, status=403)

        # Ensure legacy player.json (100001) is migrated before binding first client
        player_db.load_player(PLAYER_ID_INT)
        try:
            pid, created = mp_db.get_or_create_account(
                client_uuid,
                player_db.make_new_account_state,
                account_name=acct_name,
                password=acct_pw,
            )
        except PermissionError:
            return web.json_response({"error": "invalid_account_password"}, status=403)

        native_sid = f"ns_{pid}_{secrets.token_hex(8)}"
        shared_tok = ninja_codec.derive_shared_token(SHARED_SECURITY_KEY_B64, native_sid)
        new_sess = mp_db.create_session(pid, native_sid, SHARED_SECURITY_KEY_B64, shared_tok, request.remote or "")
        resp_obj = {
            "sharedSecurityKey": SHARED_SECURITY_KEY_B64,
            "nativeSessionId": new_sess["native_session_id"],
        }
        print(
            f"         -> bridge JSON pid={pid} new={created} uuid={client_uuid[:16]} "
            f"nsid={native_sid} tok={shared_tok[:16]}...",
            flush=True,
        )
        return web.json_response(resp_obj, headers={"x-timestamp": str(_now_ms())})

    # =========================================================================
    # STAGE 4: POST /session/update (Base64 + MsgPack)
    # =========================================================================
    if path == "/session/update" or req_mp_path == "auth/session/update":
        req_d = decoded_mp.get("data", {}) if isinstance(decoded_mp, dict) else {}
        nsid = str(req_d.get("native_session_id") or "") if isinstance(req_d, dict) else ""
        upd_sess = mp_db.get_session_by_native_id(nsid) if nsid else None
        out_sid = upd_sess["session_id"] if upd_sess else STATE["session_id"]
        return _resp_b64_msgpack(
            {
                "path": "auth/session/update",
                "state_code": 0,
                "data": {
                    "auth_url_param": "/auth/certify",
                    "account_url_param": "/account/restore",
                    "session_id": out_sid,
                },
            },
            extra_headers={"Set-Cookie": f"st_session={out_sid}; Path=/"},
        )

    # =========================================================================
    # STAGE 5: POST /auth/certify (Ninja Binary Encrypted MsgPack)
    # =========================================================================
    if path == "/auth/certify" or req_mp_path == "auth/auth/certify":
        me_pid = player_db.current_player_id()
        out_sid = _current_session_id.get()
        cert_d = decoded_mp.get("data", {}) if isinstance(decoded_mp, dict) else {}
        dev_name = str(cert_d.get("device_name") or "") if isinstance(cert_d, dict) else ""
        mp_state.set_peer_info(me_pid, remote_ip=request.remote or "", device_name=dev_name)
        return _resp_ninja_msgpack(
            {
                "path": "auth/auth/certify",
                "state_code": 0,
                "data": {
                    "st_player_id": str(me_pid),
                    "name": player_db.load()["name"],
                    "lobby_url": f"{scheme}://{host}",
                    "notification_url": ws_url,
                    "session_id": out_sid,
                    "super_user_hash": "",
                    "attestation_nonce": "",
                    # v1.0.28 end-of-service flags (ConnectionManager.onAuthCertifySuccess):
                    # is_opened_refund must be a boolean; is_closed=False clears a stored closed state
                    "is_opened_refund": False,
                    "is_closed": False,
                },
            },
            extra_headers={"Set-Cookie": f"st_session={out_sid}; Path=/"},
        )

    if path == "/account/restore" or req_mp_path == "auth/account/restore":
        me_pid = player_db.current_player_id()
        out_sid = _current_session_id.get()
        return _resp_ninja_msgpack({
            "path": "auth/account/restore",
            "state_code": 0,
            "data": {
                "st_player_id": str(me_pid),
                "name": player_db.load()["name"],
                "session_id": out_sid,
            },
        })

    # =========================================================================
    # INFO ENDPOINTS (Base64 + MsgPack)
    # =========================================================================
    if path == "/term/load" or req_mp_path == "info/term/load":
        return _resp_b64_msgpack({
            "path": "info/term/load",
            "state_code": 0,
            "data": {"text": "Final Fantasy VII: The First Soldier — Local Preservation Server"},
        })

    # =========================================================================
    # LOBBY ENDPOINTS (Ninja Binary Encrypted MsgPack)
    # =========================================================================
    # Catalog/player-DB backed handlers (server/lobby.py) take precedence
    req_data = decoded_mp.get("data") if isinstance(decoded_mp, dict) else None
    try:
        lobby_data = lobby.handle(path, req_data if isinstance(req_data, dict) else {})
    except lobby.LobbyError as exc:
        return _resp_ninja_msgpack({"path": f"lobby{path}", "state_code": exc.state_code, "data": {}})
    if lobby_data is not None:
        return _resp_ninja_msgpack({"path": f"lobby{path}", "state_code": 0, "data": lobby_data})

    if path == "/emote/execute":
        me_pid = player_db.current_player_id()
        item_id = int((req_data or {}).get("item_id") or 0) if isinstance(req_data, dict) else 0
        teammates = [p for p in mp_state.get_party_members(me_pid) if p != me_pid]
        if teammates:
            asyncio.create_task(push_ws_to_players(teammates, "notification/emote/execute", {
                "state_code": 0,
                "st_player_id": me_pid,
                "item_id": item_id,
            }))
        return _resp_ninja_msgpack({
            "path": "lobby/emote/execute",
            "state_code": 0,
            "data": {},
        })

    if path == "/session/resume":
        me_pid = player_db.current_player_id()
        rec_fields = mp_state.build_lobby_party_overrides(me_pid)
        return _resp_ninja_msgpack({
            "path": "lobby/session/resume",
            "state_code": 0,
            "data": {
                "status": rec_fields.get("recruit_status", 0),
                "elapsed_sec": rec_fields.get("recruit_elapsed_sec", 0),
                "count": rec_fields.get("recruit_count", 0),
            },
        })

    if path == "/lobby/load":
        IN_MATCH_PLAYERS.discard(player_db.current_player_id())
        return _resp_ninja_msgpack({
            "path": "lobby/lobby/load",
            "state_code": 0,
            "data": _build_lobby_load_data(),
        })

    if path == "/region/load":
        return _resp_ninja_msgpack({
            "path": "lobby/region/load",
            "state_code": 0,
            "data": {
                "matching_region_id": [1],
                "latency_endpoint_url": [f"{scheme}://{host}/health"],
            },
        })

    if path == "/tutorial/load":
        # Tutorial.umap runs natively in Standalone (no ?listen) using UStTutorialBasicRule defaults.
        # Do NOT append BR server options like ?player_count_max=1 / ?matching_wait_seconds=0, which
        # start the match early and free AStSpectatorPawn before PlayerCharacter possession (0x5f1c9ec crash).
        tut_map = "/Game/Map/Tutorial/Level/Tutorial?battle_mode_id=5?battle_environment=1"
        st = player_db.load()
        is_completed = bool(st.get("tutorial_completed", True))
        cur_step = int(st.get("next_tutorial_step", 9999))
        print(f"         [TUTORIAL] /tutorial/load -> step={cur_step} completed={is_completed}", flush=True)
        return _resp_ninja_msgpack({
            "path": "lobby/tutorial/load",
            "state_code": 0,
            "data": {
                "next_step": cur_step,
                "tutorial_completed": is_completed,
                "tutorial_game_map_level": tut_map,
                "player_data": _build_battle_player_data_json(),
            },
        })

    if path == "/tutorial/progress":
        st = player_db.load()
        if st.get("tutorial_completed", True):
            nxt, done = 9999, True
        else:
            cur = int(st.get("next_tutorial_step", 100))
            if cur <= 100:
                nxt, done = 200, False       # CHARACTER_CREATE -> PLAYER_NAME
            elif cur <= 200:
                nxt, done = 300, False       # PLAYER_NAME -> BASIC (playable Tutorial.umap)
            elif cur <= 300:
                nxt, done = 350, False       # BASIC -> MOVIE (Opening cinematic)
            else:
                nxt, done = 9999, True       # MOVIE (350) -> TUTORIAL_COMPLETED
            st["next_tutorial_step"] = nxt
            st["tutorial_completed"] = done
            player_db.save()
        print(f"         [TUTORIAL] /tutorial/progress -> next_step={nxt} completed={done}", flush=True)
        return _resp_ninja_msgpack({
            "path": "lobby/tutorial/progress",
            "state_code": 0,
            "data": {
                "next_step": nxt,
                "tutorial_completed": done,
            },
        })

    if path == "/matching/load":
        return _resp_ninja_msgpack({
            "path": "lobby/matching/load",
            "state_code": 0,
            "data": {
                "season_id": 4,
                "end_sec": 86400 * 365,
                "room_matching_ticket_item_id": 90001001,
                "demandable_variant_ticket_quantity": 5,
                "max_variant_ticket_quantity": 10,
                # EXP bonus panels ONLY exist for Rank Solo/Trio, Free Solo/Trio, and Event Trio!
                # Putting Training(3) or Sightseeing(10) here causes ModeSelectView:setVisibleCampaign nil crash!
                "battle_mode_ids": [1, 1, 2, 2, 7],
                "team_types": [1, 3, 1, 3, 3],
                "bonus_exists": [False, False, False, False, False],
                # Battle mode categories (Define.BattleModeCategory):
                # 1=RANK_MATCH, 2=FREE_MATCH, 3=TRAINING, 7=CONTROL_MATCH (or 9=VARIANT_MATCH), 10=SIGHTSEEING
                "battle_mode_categories": [1, 2, 3, 7, 10],
                "available_battle_map_ids": [1, 3, 99, 2, 1],
                "available_battle_mode_ids": [1, 2, 3, 7, 10],
                "is_battle_mode_timers": [False, False, False, False, False],
                "remaining_secs": [0, 0, 0, 0, 0],
            },
        })

    if path == "/matching/select":
        me_pid = player_db.current_player_id()
        sel = _selected_match_for(me_pid)
        req_data = decoded_mp.get("data", {}) if isinstance(decoded_mp, dict) else {}
        if isinstance(req_data, dict):
            for k in ("matching_region_id", "battle_mode_id", "battle_map_id", "team_type", "auto_matching"):
                if k in req_data:
                    sel[k] = req_data[k]
        party_recips = mp_state.update_party_match_selection(me_pid, sel)

        async def _push_select():
            # Small delay ensures ModeSelectPage sets _isMatchingLoadSucceed = true before WS arrives
            await asyncio.sleep(0.06)
            await push_ws_to_players(party_recips, "notification/matching/select", {
                "state_code": 0,
                "st_player_id": me_pid,
                "battle_mode_id": sel["battle_mode_id"],
                "battle_map_id": sel["battle_map_id"],
                "team_type": sel["team_type"],
                "auto_matching": sel["auto_matching"],
                "demand": False,
            })

        asyncio.create_task(_push_select())
        return _resp_ninja_msgpack({
            "path": "lobby/matching/select",
            "state_code": 0,
            "data": {},
        })

    if path == "/entry/register":
        me_pid = player_db.current_player_id()
        sel = _selected_match_for(me_pid)
        req_data = decoded_mp.get("data", {}) if isinstance(decoded_mp, dict) else {}
        mode_id = req_data.get("battle_mode_id", sel["battle_mode_id"]) if isinstance(req_data, dict) else sel["battle_mode_id"]
        sel_map_id = req_data.get("battle_map_id", sel.get("battle_map_id", 1)) if isinstance(req_data, dict) else sel.get("battle_map_id", 1)
        sel_team = req_data.get("team_type", sel.get("team_type", 1)) if isinstance(req_data, dict) else sel.get("team_type", 1)
        region_id = req_data.get("matching_region_id", sel.get("matching_region_id", 1)) if isinstance(req_data, dict) else sel.get("matching_region_id", 1)
        auto_matching = bool(req_data.get("auto_matching", sel.get("auto_matching", True))) if isinstance(req_data, dict) else bool(sel.get("auto_matching", True))

        # --- CASE A: Private Match Room ---
        room = mp_state.get_player_room(me_pid)
        if room:
            with mp_state._lock:
                if me_pid in room.members:
                    room.members[me_pid].is_registered = True
                room_pids = list(room.members.keys())
                reg_ids = [m.player_id for m in room.members.values() if m.is_registered]
                is_host = (me_pid == room.host_id)
                r_mode = room.battle_mode_id
                r_map = room.battle_map_id
                r_team = room.team_type
                r_max = room.max_member_count
                r_bot = 1 if room.is_filled_bot else 0
                r_reg = room.matching_region_id

            async def _room_entry():
                await asyncio.sleep(0.1)
                await push_ws_to_players(room_pids, "notification/entry/register", {
                    "state_code": 0,
                    "registered_st_player_id": me_pid,
                    "registered_st_player_ids": reg_ids,
                })
                if is_host:
                    await asyncio.sleep(0.2)
                    await _launch_battle_group(
                        room_pids, me_pid, r_mode, r_map, r_team, r_reg,
                        override_max_players=r_max, override_fill_bot=r_bot,
                    )

            asyncio.create_task(_room_entry())
            return _resp_ninja_msgpack({
                "path": "lobby/entry/register",
                "state_code": 0,
                "data": {"player_data": _build_battle_player_data_json()},
            })

        # --- CASE B: Multi-player Lobby Party (2-3 players) ---
        party = mp_state.get_party(me_pid)
        if party and len(party.members) > 1:
            with mp_state._lock:
                party.registered_ids.add(me_pid)
                is_leader = (me_pid == party.leader_id)
                if is_leader:
                    party.registered_ids.update(party.members)
                    party.is_matching = True
                party_pids = list(party.members)
                reg_ids = list(party.registered_ids)
                p_mode = int(mode_id or party.battle_mode_id)
                p_map = int(sel_map_id or party.battle_map_id)
                p_team = 3 if int(sel_team or party.team_type) == 1 else int(sel_team or party.team_type)

            async def _party_entry():
                await asyncio.sleep(0.1)
                await push_ws_to_players(party_pids, "notification/entry/register", {
                    "state_code": 0,
                    "registered_st_player_id": me_pid,
                    "registered_st_player_ids": reg_ids,
                })
                if is_leader:
                    await asyncio.sleep(0.2)
                    await _launch_battle_group(party_pids, me_pid, p_mode, p_map, p_team, region_id)

            asyncio.create_task(_party_entry())
            return _resp_ninja_msgpack({
                "path": "lobby/entry/register",
                "state_code": 0,
                "data": {"player_data": _build_battle_player_data_json()},
            })

        # --- CASE C: Solo Player (instant solo OR live matchmaking queue if 2+ players online) ---
        if mode_id in (1, 2) and not player_db.load().get("tutorial_match_completed", True):
            print(f"         [TUTORIAL MATCH] First match -> routing mode_id={mode_id} to MidgarSlum_Tutorial (mode 4)", flush=True)
            mode_id = 4

        is_queueable = (
            int(mode_id) not in (3, 4, 10, 11)
            and auto_matching
            and len(WS_BY_PLAYER) >= 2
            and int(mp_db.get_server_config().get("queue_wait_seconds", 5)) > 0
        )

        if is_queueable:
            qkey = (int(mode_id), int(sel_map_id), int(sel_team))
            _cancel_queue_entry(me_pid)
            bucket = MATCH_QUEUE.get(qkey)
            if bucket is None:
                bucket = {"players": [], "region_id": int(region_id), "task": None}
                MATCH_QUEUE[qkey] = bucket
            if me_pid not in bucket["players"]:
                bucket["players"].append(me_pid)
            PLAYER_QUEUE_KEY[me_pid] = qkey

            async def _ack_and_queue():
                await asyncio.sleep(0.12)
                await push_ws_to_player(me_pid, "notification/entry/register", {
                    "state_code": 0,
                    "registered_st_player_id": me_pid,
                    "registered_st_player_ids": [me_pid],
                })
                await asyncio.sleep(0.18)
                await push_ws_to_player(me_pid, "notification/matching/start", {
                    "state_code": 0,
                    "matching_channel": "local_match",
                })

            async def _queue_timer(key_ref):
                cfg = mp_db.get_server_config()
                wait_q = max(1.0, float(cfg.get("queue_wait_seconds", 5)))
                elapsed = 0.0
                while elapsed < wait_q:
                    await asyncio.sleep(0.5)
                    elapsed += 0.5
                    b = MATCH_QUEUE.get(key_ref)
                    if not b or not b["players"]:
                        return
                    # Once 2+ players matched in same bucket, wait 1.5s grace then launch!
                    if len(b["players"]) >= 2 and elapsed >= 1.5:
                        break
                b = MATCH_QUEUE.pop(key_ref, None)
                if not b or not b["players"]:
                    return
                pids = list(b["players"])
                for p in pids:
                    PLAYER_QUEUE_KEY.pop(p, None)
                bm, mp_id, tm = key_ref
                await _launch_battle_group(
                    pids, pids[0], bm, mp_id, tm, b["region_id"], send_start_notif=False,
                )

            asyncio.create_task(_ack_and_queue())
            if bucket["task"] is None or bucket["task"].done():
                bucket["task"] = asyncio.create_task(_queue_timer(qkey))
        else:
            async def _launch_solo_battle():
                await asyncio.sleep(0.15)
                await push_ws_to_player(me_pid, "notification/entry/register", {
                    "state_code": 0,
                    "registered_st_player_id": me_pid,
                    "registered_st_player_ids": [me_pid],
                })
                await asyncio.sleep(0.2)
                await _launch_battle_group([me_pid], me_pid, mode_id, sel_map_id, sel_team, region_id)

            asyncio.create_task(_launch_solo_battle())

        return _resp_ninja_msgpack({
            "path": "lobby/entry/register",
            "state_code": 0,
            "data": {"player_data": _build_battle_player_data_json()},
        })

    if path == "/entry/unregister":
        me_pid = player_db.current_player_id()
        _cancel_queue_entry(me_pid)

        room = mp_state.get_player_room(me_pid)
        party = mp_state.get_party(me_pid)
        if room:
            with mp_state._lock:
                if me_pid in room.members:
                    room.members[me_pid].is_registered = False
                notify_pids = list(room.members.keys())
                reg_ids = [m.player_id for m in room.members.values() if m.is_registered]
        elif party and len(party.members) > 1:
            with mp_state._lock:
                party.registered_ids.discard(me_pid)
                party.is_matching = False
                notify_pids = list(party.members)
                reg_ids = list(party.registered_ids)
        else:
            notify_pids = [me_pid]
            reg_ids = []

        async def _cancel_battle():
            await asyncio.sleep(0.08)
            await push_ws_to_players(notify_pids, "notification/matching/cancel", {
                "state_code": 0,
                "matching_channel": "local_match",
            })
            await push_ws_to_players(notify_pids, "notification/entry/unregister", {
                "state_code": 0,
                "unregistered_st_player_id": me_pid,
                "registered_st_player_ids": reg_ids,
            })
        asyncio.create_task(_cancel_battle())
        return _resp_ninja_msgpack({
            "path": "lobby/entry/unregister",
            "state_code": 0,
            "data": {},
        })

    # =========================================================================
    # SOCIAL: FRIENDS, SEARCH, REQUESTS, RECENTLY MET, BLOCKING & OPTIONS
    # =========================================================================
    if path == "/friend/load":
        me_pid = player_db.current_player_id()
        friends = mp_db.get_friends(me_pid)
        recent = mp_db.get_recent_met(me_pid)
        return _resp_ninja_msgpack({
            "path": "lobby/friend/load",
            "state_code": 0,
            "data": {
                "friend_st_player_ids": [f["player_id"] for f in friends],
                "names": [f["name"] for f in friends],
                "player_statuses": [f["online_status"] for f in friends],
                "memos": [f["memo"] for f in friends],
                "battle_mode_ids": [f["battle_mode_id"] for f in friends],
                "party_member_counts": [mp_state.get_party_count(f["player_id"]) for f in friends],
                "party_member_max_counts": [3 for _ in friends],
                "last_logout_ats": [f["last_logout_at"] for f in friends],
                "honor_item_ids": [f["honor_item_id"] for f in friends],
                "rating_ids": [f["rating_id"] for f in friends],
                "matched_player_st_player_ids": [r["player_id"] for r in recent],
                "matched_player_names": [r["name"] for r in recent],
                "matched_player_player_statuses": [r["online_status"] for r in recent],
                "matched_player_last_logout_ats": [r["last_logout_at"] for r in recent],
                "matched_player_honor_item_ids": [r["honor_item_id"] for r in recent],
                "matched_player_rating_ids": [r["rating_id"] for r in recent],
                "matched_player_is_friends": [bool(r["is_friend"]) for r in recent],
                "matched_player_is_friend_requestings": [bool(r["is_friend_requesting"]) for r in recent],
            },
        })

    if path == "/friend/search":
        me_pid = player_db.current_player_id()
        q = str((req_data or {}).get("name") or "") if isinstance(req_data, dict) else ""
        found = mp_db.search_players(me_pid, q)
        return _resp_ninja_msgpack({
            "path": "lobby/friend/search",
            "state_code": 0,
            "data": {
                "searched_st_player_ids": [p["player_id"] for p in found],
                "names": [p["name"] for p in found],
                "player_statuses": [p["online_status"] for p in found],
                "is_friends": [bool(p["is_friend"]) for p in found],
                "is_friend_requestings": [bool(p["is_friend_requesting"]) for p in found],
                "last_logout_ats": [p["last_logout_at"] for p in found],
                "honor_item_ids": [p["honor_item_id"] for p in found],
                "rating_ids": [p["rating_id"] for p in found],
            },
        })

    if path == "/friend/request":
        me_pid = player_db.current_player_id()
        target_pid = int((req_data or {}).get("requested_st_player_id") or 0) if isinstance(req_data, dict) else 0
        outcome = mp_db.send_friend_request(me_pid, target_pid)
        target_sum = mp_db.get_player_summary(target_pid)
        me_sum = mp_db.get_player_summary(me_pid)
        if outcome == "sent" and me_sum:
            asyncio.create_task(push_ws_to_player(target_pid, "notification/friend/request", {
                "state_code": 0,
                "st_player_id": me_pid,
                "name": me_sum["name"],
                "player_status": me_sum["online_status"],
                "last_logout_at": me_sum["last_logout_at"],
                "honor_item_id": me_sum["honor_item_id"],
                "rating_id": me_sum["rating_id"],
            }))
        elif outcome == "accepted_mutual" and me_sum and target_sum:
            asyncio.create_task(push_ws_to_player(target_pid, "notification/friend/accept", {
                "state_code": 0,
                "st_player_id": me_pid,
                "name": me_sum["name"],
                "player_status": me_sum["online_status"],
                "battle_mode_id": me_sum["battle_mode_id"],
                "party_member_count": 1,
                "party_member_max_count": 3,
                "honor_item_id": me_sum["honor_item_id"],
                "rating_id": me_sum["rating_id"],
            }))
            asyncio.create_task(push_ws_to_player(me_pid, "notification/friend/accept", {
                "state_code": 0,
                "st_player_id": target_pid,
                "name": target_sum["name"],
                "player_status": target_sum["online_status"],
                "battle_mode_id": target_sum["battle_mode_id"],
                "party_member_count": 1,
                "party_member_max_count": 3,
                "honor_item_id": target_sum["honor_item_id"],
                "rating_id": target_sum["rating_id"],
            }))
        return _resp_ninja_msgpack({
            "path": "lobby/friend/request",
            "state_code": 0 if outcome in ("sent", "accepted_mutual", "already_friend", "already_sent") else 1,
            "data": {
                "requested_st_player_id": target_pid,
                "name": target_sum["name"] if target_sum else "",
            },
        })

    if path == "/friend/accept":
        me_pid = player_db.current_player_id()
        req_pid = int((req_data or {}).get("requester_st_player_id") or 0) if isinstance(req_data, dict) else 0
        ok = mp_db.accept_friend_request(me_pid, req_pid)
        if ok:
            me_sum = mp_db.get_player_summary(me_pid)
            req_sum = mp_db.get_player_summary(req_pid)
            if me_sum:
                asyncio.create_task(push_ws_to_player(req_pid, "notification/friend/accept", {
                    "state_code": 0,
                    "st_player_id": me_pid,
                    "name": me_sum["name"],
                    "player_status": me_sum["online_status"],
                    "battle_mode_id": me_sum["battle_mode_id"],
                    "party_member_count": 1,
                    "party_member_max_count": 3,
                    "honor_item_id": me_sum["honor_item_id"],
                    "rating_id": me_sum["rating_id"],
                }))
            if req_sum:
                asyncio.create_task(push_ws_to_player(me_pid, "notification/friend/accept", {
                    "state_code": 0,
                    "st_player_id": req_pid,
                    "name": req_sum["name"],
                    "player_status": req_sum["online_status"],
                    "battle_mode_id": req_sum["battle_mode_id"],
                    "party_member_count": 1,
                    "party_member_max_count": 3,
                    "honor_item_id": req_sum["honor_item_id"],
                    "rating_id": req_sum["rating_id"],
                }))
        return _resp_ninja_msgpack({
            "path": "lobby/friend/accept",
            "state_code": 0 if ok else 1,
            "data": {"requester_st_player_id": req_pid},
        })

    if path == "/friend/reject":
        me_pid = player_db.current_player_id()
        req_pid = int((req_data or {}).get("requester_st_player_id") or 0) if isinstance(req_data, dict) else 0
        mp_db.reject_friend_request(me_pid, req_pid)
        return _resp_ninja_msgpack({
            "path": "lobby/friend/reject",
            "state_code": 0,
            "data": {"requester_st_player_id": req_pid},
        })

    if path == "/friend/delete":
        me_pid = player_db.current_player_id()
        fid = int((req_data or {}).get("friend_st_player_id") or 0) if isinstance(req_data, dict) else 0
        me_sum = mp_db.get_player_summary(me_pid)
        mp_db.delete_friend(me_pid, fid)
        if fid > 0:
            # Note: LobbyFriendModel.lua line 701 literally reads `data.plater_status` (Square Enix typo)
            asyncio.create_task(push_ws_to_player(fid, "notification/friend/delete", {
                "state_code": 0,
                "st_player_id": me_pid,
                "plater_status": me_sum["online_status"] if me_sum else 0,
                "player_status": me_sum["online_status"] if me_sum else 0,
            }))
        return _resp_ninja_msgpack({
            "path": "lobby/friend/delete",
            "state_code": 0,
            "data": {"friend_st_player_id": fid},
        })

    if path == "/friend/write":
        me_pid = player_db.current_player_id()
        fid = int((req_data or {}).get("friend_st_player_id") or 0) if isinstance(req_data, dict) else 0
        memo = str((req_data or {}).get("memo") or "") if isinstance(req_data, dict) else ""
        mp_db.set_friend_memo(me_pid, fid, memo)
        return _resp_ninja_msgpack({
            "path": "lobby/friend/write",
            "state_code": 0,
            "data": {"friend_st_player_id": fid, "memo": memo},
        })

    if path == "/friend/close":
        mp_db.mark_requests_seen(player_db.current_player_id())
        return _resp_ninja_msgpack({
            "path": "lobby/friend/close",
            "state_code": 0,
            "data": {},
        })

    if path == "/blocking/register":
        me_pid = player_db.current_player_id()
        bid = int((req_data or {}).get("blocked_st_player_id") or 0) if isinstance(req_data, dict) else 0
        ok = mp_db.register_block(me_pid, bid)
        if ok:
            asyncio.create_task(push_ws_to_player(bid, "notification/blocking/register", {
                "state_code": 0,
                "st_player_id": me_pid,
            }))
        return _resp_ninja_msgpack({
            "path": "lobby/blocking/register",
            "state_code": 0 if ok else 1,
            "data": {"blocked_st_player_id": bid},
        })

    if path == "/blocking/erase":
        me_pid = player_db.current_player_id()
        bid = int((req_data or {}).get("blocked_st_player_id") or 0) if isinstance(req_data, dict) else 0
        mp_db.erase_block(me_pid, bid)
        return _resp_ninja_msgpack({
            "path": "lobby/blocking/erase",
            "state_code": 0,
            "data": {"blocked_st_player_id": bid},
        })

    if path == "/option/save":
        me_pid = player_db.current_player_id()
        if isinstance(req_data, dict) and "type" in req_data:
            mp_db.set_social_option(me_pid, int(req_data["type"]), bool(req_data.get("is_enabled", True)))
        return _resp_ninja_msgpack({
            "path": "lobby/option/save",
            "state_code": 0,
            "data": {},
        })

    if path == "/status/save":
        me_pid = player_db.current_player_id()
        if isinstance(req_data, dict) and "status" in req_data:
            new_pref = int(req_data["status"])
            mp_db.set_preferred_status(me_pid, new_pref)
            old_st, new_st = mp_db.set_online_status(me_pid, 1)
            asyncio.create_task(broadcast_status_to_friends(me_pid, old_st, new_st))
        return _resp_ninja_msgpack({
            "path": "lobby/status/save",
            "state_code": 0,
            "data": {},
        })

    if path == "/information/load":
        return _resp_ninja_msgpack({
            "path": "lobby/information/load",
            "state_code": 0,
            "data": {
                "information_ids": [],
                "titles": [],
                "bodies": [],
                "destinations": [],
                "battle_event_ids": [],
                "gacha_ids": [],
                "piece_ids": [],
                "urls": [],
                "start_secs": [],
                "end_secs": [],
                "is_reads": [],
            },
        })

    if path == "/chocobo/check":
        return _resp_ninja_msgpack({
            "path": "lobby/chocobo/check",
            "state_code": 0,
            "data": {
                "slots": [],
                "item_ids": [],
                "hatching_secs": [],
                "remaining_hatching_secs": [],
                "father_names": [],
                "mother_names": [],
                "new_arrivals": [],
            },
        })

    if path == "/rating/load":
        return _resp_ninja_msgpack({
            "path": "lobby/rating/load",
            "state_code": 0,
            "data": {
                "team_types": [1, 3],
                "main_ranks_by_rating": [1, 1],
                "rating_ids": [1, 1],
                "ratings": [1000, 1000],
                "rankings": [1, 1],
                "min_ratings": [0, 0],
                "max_ratings": [2000, 2000],
                "next_rating_ids": [2, 2],
                "border_ranking": 100,
                "main_ranks": [1, 2, 3, 4, 5],
                "min_ratings_by_main_rank": [0, 1000, 2000, 3000, 4000],
                "border_ratings": [5000, 5000],
            },
        })

    if path == "/rating/find":
        return _resp_ninja_msgpack({
            "path": "lobby/rating/find",
            "state_code": 0,
            "data": {
                "nameplate_id": 0,
                "item_types": [],
                "item_ids": [],
                "quantities": [],
                "effect_exists": [],
                "rating_by_cost": 0,
                "required_values_by_rank": [],
                "ratings_by_rank": [],
                "required_values_by_killed_and_assisted_count": [],
                "ratings_by_killed_and_assisted_count": [],
                "required_values_by_alive_round": [],
                "ratings_by_alive_round": [],
            },
        })

    if path == "/friend/check":
        me_pid = player_db.current_player_id()
        reqs = mp_db.get_incoming_requests(me_pid)
        recent = mp_db.get_recent_met(me_pid)
        return _resp_ninja_msgpack({
            "path": "lobby/friend/check",
            "state_code": 0,
            "data": {
                "requester_st_player_ids": [r["player_id"] for r in reqs],
                "names": [r["name"] for r in reqs],
                "player_statuses": [r["online_status"] for r in reqs],
                "last_logout_ats": [r["last_logout_at"] for r in reqs],
                "honor_item_ids": [r["honor_item_id"] for r in reqs],
                "rating_ids": [r["rating_id"] for r in reqs],
                "new_arrivals": [bool(r["is_new"]) for r in reqs],
                "matched_player_st_player_ids": [r["player_id"] for r in recent],
                "matched_player_names": [r["name"] for r in recent],
                "matched_player_player_statuses": [r["online_status"] for r in recent],
                "matched_player_last_logout_ats": [r["last_logout_at"] for r in recent],
                "matched_player_honor_item_ids": [r["honor_item_id"] for r in recent],
                "matched_player_rating_ids": [r["rating_id"] for r in recent],
                "matched_player_is_friends": [bool(r["is_friend"]) for r in recent],
                "matched_player_is_friend_requestings": [bool(r["is_friend_requesting"]) for r in recent],
            },
        })

    if path == "/blocking/load":
        me_pid = player_db.current_player_id()
        blocks = mp_db.get_blocks(me_pid)
        return _resp_ninja_msgpack({
            "path": "lobby/blocking/load",
            "state_code": 0,
            "data": {
                "blocked_st_player_ids": [b["player_id"] for b in blocks],
                "names": [b["name"] for b in blocks],
                "honor_item_ids": [b["honor_item_id"] for b in blocks],
                "rating_ids": [b["rating_id"] for b in blocks],
            },
        })

    if path == "/scout/load":
        return _resp_ninja_msgpack({
            "path": "lobby/scout/load",
            "state_code": 0,
            "data": {
                "scout_player_status": 0,
                "max_mentor_count": 3,
                "max_mentee_count": 3,
                "max_sent_scout_count": 10,
                "max_received_scout_count": 10,
                "mentor_st_player_ids": [],
                "mentor_names": [],
                "mentor_player_statuses": [],
                "mentor_last_logout_ats": [],
                "mentor_honor_item_ids": [],
                "mentor_rating_ids": [],
                "mentor_friend_statuses": [],
                "mentee_st_player_ids": [],
                "mentee_names": [],
                "mentee_player_statuses": [],
                "mentee_last_logout_ats": [],
                "mentee_honor_item_ids": [],
                "mentee_rating_ids": [],
                "mentee_friend_statuses": [],
                "request_player_st_player_ids": [],
                "request_player_names": [],
                "request_player_statuses": [],
                "request_player_last_logout_ats": [],
                "request_player_honor_item_ids": [],
                "request_player_rating_ids": [],
                "request_player_friend_statuses": [],
                "request_player_valid_remaining_times": [],
                "new_arrival_received_scouts": [],
                "url": "",
            },
        })

    if path == "/piece/load":
        return _resp_ninja_msgpack({
            "path": "lobby/piece/load",
            "state_code": 0,
            "data": {
                "piece_id": 0,
                "piece_ids": [],
                "types": [],
                "is_exchangeables": [],
                "end_sec": _now_sec() + 86400 * 365,
                "challenge_id_of_challenge_point_reward_master": 0,
                "sex": 1,
                "appearance_of_chocobo": 1,
                "color_of_chocobo": 1,
                "harness_item_id": 0,
                "saddle_item_id": 0,
                "barding_item_id": 0,
            },
        })

    if path == "/point/load":
        return _resp_ninja_msgpack({
            "path": "lobby/point/load",
            "state_code": 0,
            "data": {
                "challenge_id_of_challenge_point_reward_master": 0,
                "current_point": 0,
                "previous_reward_point": 0,
                "next_reward_point": 0,
                "new_arrival": False,
                "url": "",
                "remaining_sec_to_end": 86400 * 30,
                "piece_ids": [],
                "types_of_piece_master": [],
                "is_exchangeables_piece": [],
                "sex": 1,
                "appearance_of_chocobo": 1,
                "color_of_chocobo": 1,
                "harness_item_id": 0,
                "saddle_item_id": 0,
                "barding_item_id": 0,
            },
        })

    if path == "/ticket/load":
        return _resp_ninja_msgpack({
            "path": "lobby/ticket/load",
            "state_code": 0,
            "data": {
                "room_matching_ticket_item_id": 90001001,
                "room_matching_ticket_ids": [],
                "product_item_ids": [],
                "product_item_types": [],
                "product_quantities": [],
                "currency_item_ids": [],
                "currency_item_types": [],
                "currency_quantities": [],
                "discounted_currency_quantities": [],
                "product_max_quantities": [],
                "is_sales": [],
            },
        })

    # =========================================================================
    # LOBBY 3D PARTY / TEAM FORMATION (/party/*)
    # =========================================================================
    if path == "/party/invite":
        me_pid = player_db.current_player_id()
        rd = decoded_mp.get("data", {}) if isinstance(decoded_mp, dict) else {}
        invitee_id = int((rd or {}).get("invitee_st_player_id") or 0)
        bm_id = int((rd or {}).get("battle_mode_id") or _selected_match_for(me_pid)["battle_mode_id"])
        bmap_id = int((rd or {}).get("battle_map_id") or _selected_match_for(me_pid)["battle_map_id"])
        ttype = int((rd or {}).get("team_type") or 3)
        sc, notif_payload = mp_state.party_invite(me_pid, invitee_id, bm_id, bmap_id, ttype)
        if sc == 0:
            notif_payload["state_code"] = 0
            asyncio.create_task(push_ws_to_player(invitee_id, "notification/party/invite", notif_payload))
        return _resp_ninja_msgpack({
            "path": "lobby/party/invite",
            "state_code": sc,
            "data": {"invitee_st_player_id": invitee_id},
        })

    if path == "/party/accept":
        me_pid = player_db.current_player_id()
        rd = decoded_mp.get("data", {}) if isinstance(decoded_mp, dict) else {}
        inviter_id = int((rd or {}).get("inviter_st_player_id") or 0)
        sc, payload, recips, side_notifs = mp_state.party_accept(me_pid, inviter_id, _selected_match_for(inviter_id))
        if sc == 0:
            if side_notifs:
                asyncio.create_task(_dispatch_notifs(side_notifs))
            asyncio.create_task(push_ws_to_players(recips, "notification/party/accept", payload))
        return _resp_ninja_msgpack({
            "path": "lobby/party/accept",
            "state_code": sc,
            "data": {},
        })

    if path == "/party/reject":
        me_pid = player_db.current_player_id()
        rd = decoded_mp.get("data", {}) if isinstance(decoded_mp, dict) else {}
        inviter_id = int((rd or {}).get("inviter_st_player_id") or 0)
        payload = mp_state.party_reject(me_pid, inviter_id)
        if inviter_id > 0:
            asyncio.create_task(push_ws_to_player(inviter_id, "notification/party/reject", payload))
        return _resp_ninja_msgpack({
            "path": "lobby/party/reject",
            "state_code": 0,
            "data": {},
        })

    if path == "/party/join":
        me_pid = player_db.current_player_id()
        rd = decoded_mp.get("data", {}) if isinstance(decoded_mp, dict) else {}
        target_id = int((rd or {}).get("joined_st_player_id") or 0)
        sc, payload, recips, side_notifs = mp_state.party_join(me_pid, target_id, _selected_match_for(target_id))
        if sc == 0:
            if side_notifs:
                asyncio.create_task(_dispatch_notifs(side_notifs))
            asyncio.create_task(push_ws_to_players(recips, "notification/party/join", payload))
        return _resp_ninja_msgpack({
            "path": "lobby/party/join",
            "state_code": sc,
            "data": {},
        })

    if path == "/party/leave":
        me_pid = player_db.current_player_id()
        http_data, notifs = mp_state.party_leave(me_pid)
        if notifs:
            asyncio.create_task(_dispatch_notifs(notifs))
        return _resp_ninja_msgpack({
            "path": "lobby/party/leave",
            "state_code": 0,
            "data": http_data,
        })

    if path == "/party/kick":
        me_pid = player_db.current_player_id()
        rd = decoded_mp.get("data", {}) if isinstance(decoded_mp, dict) else {}
        kicked_id = int((rd or {}).get("kicked_st_player_id") or 0)
        sc, notifs = mp_state.party_kick(me_pid, kicked_id)
        if sc == 0 and notifs:
            asyncio.create_task(_dispatch_notifs(notifs))
        return _resp_ninja_msgpack({
            "path": "lobby/party/kick",
            "state_code": sc,
            "data": {},
        })

    if path == "/party/assign":
        me_pid = player_db.current_player_id()
        rd = decoded_mp.get("data", {}) if isinstance(decoded_mp, dict) else {}
        assignee_id = int((rd or {}).get("assignee_st_player_id") or 0)
        sc, notifs = mp_state.party_assign(me_pid, assignee_id)
        if sc == 0 and notifs:
            asyncio.create_task(_dispatch_notifs(notifs))
        return _resp_ninja_msgpack({
            "path": "lobby/party/assign",
            "state_code": sc,
            "data": {},
        })

    # =========================================================================
    # TEAM RECRUITMENT BOARD (/recruit/*) — "Teams" screen
    # =========================================================================
    if path == "/recruit/load":
        me_pid = player_db.current_player_id()
        return _resp_ninja_msgpack({
            "path": "lobby/recruit/load",
            "state_code": 0,
            "data": mp_state.recruit_load(me_pid),
        })

    if path == "/recruit/start":
        me_pid = player_db.current_player_id()
        rd = decoded_mp.get("data", {}) if isinstance(decoded_mp, dict) else {}
        sc, data = mp_state.recruit_start(
            me_pid,
            int((rd or {}).get("battle_mode") or 2),
            int((rd or {}).get("recruit_rating_group") or 1),
            int((rd or {}).get("voice_chat_language_id") or 1),
            int((rd or {}).get("recruit_message_id") or 1),
            int((rd or {}).get("voice_chat_type") or 1),
        )
        return _resp_ninja_msgpack({
            "path": "lobby/recruit/start",
            "state_code": sc,
            "data": data,
        })

    if path == "/recruit/find":
        rd = decoded_mp.get("data", {}) if isinstance(decoded_mp, dict) else {}
        rec_id = int((rd or {}).get("recruiter_st_player_id") or 0)
        sc, data = mp_state.recruit_find(rec_id)
        return _resp_ninja_msgpack({
            "path": "lobby/recruit/find",
            "state_code": sc,
            "data": data,
        })

    if path == "/recruit/join":
        me_pid = player_db.current_player_id()
        rd = decoded_mp.get("data", {}) if isinstance(decoded_mp, dict) else {}
        sc, payload, recips, side_notifs = mp_state.recruit_join(
            me_pid,
            int((rd or {}).get("recruiter_st_player_id") or 0),
            int((rd or {}).get("battle_mode") or 0),
            int((rd or {}).get("recruit_rating_group") or 0),
            int((rd or {}).get("voice_chat_language_id") or 0),
            int((rd or {}).get("recruit_message_id") or 0),
            int((rd or {}).get("voice_chat_type") or 0),
        )
        if sc == 0:
            if side_notifs:
                asyncio.create_task(_dispatch_notifs(side_notifs))
            asyncio.create_task(push_ws_to_players(recips, "notification/party/join", payload))
        return _resp_ninja_msgpack({
            "path": "lobby/recruit/join",
            "state_code": sc,
            "data": {},
        })

    if path == "/recruit/cancel":
        me_pid = player_db.current_player_id()
        data, notifs = mp_state.recruit_cancel(me_pid)
        if notifs:
            asyncio.create_task(_dispatch_notifs(notifs))
        return _resp_ninja_msgpack({
            "path": "lobby/recruit/cancel",
            "state_code": 0,
            "data": data,
        })

    # =========================================================================
    # PRIVATE MATCH ROOMS (/room/*) — multi-room with exact MD5 checksums
    # =========================================================================
    if path == "/room/check":
        me_pid = player_db.current_player_id()
        return _resp_ninja_msgpack({
            "path": "lobby/room/check",
            "state_code": 0,
            "data": mp_state.room_check(me_pid),
        })

    if path == "/room/create":
        me_pid = player_db.current_player_id()
        rd = decoded_mp.get("data", {}) if isinstance(decoded_mp, dict) else {}
        sc, _room, side_notifs = mp_state.room_create(me_pid, rd if isinstance(rd, dict) else {})
        if side_notifs:
            asyncio.create_task(_dispatch_notifs(side_notifs))
        return _resp_ninja_msgpack({
            "path": "lobby/room/create",
            "state_code": sc,
            "data": {},
        })

    if path in ("/room/load", "/room/reload"):
        me_pid = player_db.current_player_id()
        sc, data = mp_state.room_load(me_pid)
        return _resp_ninja_msgpack({
            "path": f"lobby{path}",
            "state_code": sc,
            "data": data,
        })

    if path == "/room/open":
        me_pid = player_db.current_player_id()
        sc, data = mp_state.room_open(me_pid)
        return _resp_ninja_msgpack({"path": "lobby/room/open", "state_code": sc, "data": data})

    if path == "/room/close":
        me_pid = player_db.current_player_id()
        sc, data, notifs = mp_state.room_close(me_pid)
        if notifs:
            asyncio.create_task(_dispatch_notifs(notifs))
        return _resp_ninja_msgpack({
            "path": "lobby/room/close",
            "state_code": sc,
            "data": data,
        })

    if path == "/room/leave":
        me_pid = player_db.current_player_id()
        notifs = mp_state.room_leave(me_pid)
        if notifs:
            asyncio.create_task(_dispatch_notifs(notifs))
        return _resp_ninja_msgpack({"path": "lobby/room/leave", "state_code": 0, "data": {}})

    if path == "/room/join":
        me_pid = player_db.current_player_id()
        rd = decoded_mp.get("data", {}) if isinstance(decoded_mp, dict) else {}
        key = str((rd or {}).get("room_matching_key") or "")
        sc, notifs = mp_state.room_join(me_pid, key)
        if sc == 0 and notifs:
            asyncio.create_task(_dispatch_notifs(notifs))
        return _resp_ninja_msgpack({"path": "lobby/room/join", "state_code": sc, "data": {}})

    if path == "/room/invite":
        me_pid = player_db.current_player_id()
        rd = decoded_mp.get("data", {}) if isinstance(decoded_mp, dict) else {}
        invitee_id = int((rd or {}).get("invitee_st_player_id") or 0)
        sc, payload = mp_state.room_invite(me_pid, invitee_id)
        if sc == 0:
            asyncio.create_task(push_ws_to_player(invitee_id, "notification/room/invite", payload))
        return _resp_ninja_msgpack({
            "path": "lobby/room/invite",
            "state_code": sc,
            "data": {"invitee_st_player_id": invitee_id},
        })

    if path == "/room/accept":
        me_pid = player_db.current_player_id()
        rd = decoded_mp.get("data", {}) if isinstance(decoded_mp, dict) else {}
        inviter_id = int((rd or {}).get("inviter_st_player_id") or 0)
        sc, notifs = mp_state.room_accept(me_pid, inviter_id)
        if sc == 0 and notifs:
            asyncio.create_task(_dispatch_notifs(notifs))
        return _resp_ninja_msgpack({"path": "lobby/room/accept", "state_code": sc, "data": {}})

    if path == "/room/reject":
        me_pid = player_db.current_player_id()
        rd = decoded_mp.get("data", {}) if isinstance(decoded_mp, dict) else {}
        inviter_id = int((rd or {}).get("inviter_st_player_id") or 0)
        payload = mp_state.room_reject(me_pid, inviter_id)
        if inviter_id > 0:
            asyncio.create_task(push_ws_to_player(inviter_id, "notification/room/reject", payload))
        return _resp_ninja_msgpack({"path": "lobby/room/reject", "state_code": 0, "data": {}})

    if path == "/room/list":
        me_pid = player_db.current_player_id()
        friends = mp_db.get_friends(me_pid)
        return _resp_ninja_msgpack({
            "path": "lobby/room/list",
            "state_code": 0,
            "data": {
                "friend_st_player_ids": [f["player_id"] for f in friends],
                "names": [f["name"] for f in friends],
                "player_statuses": [f["online_status"] for f in friends],
                "battle_mode_ids": [f["battle_mode_id"] for f in friends],
                "party_member_counts": [mp_state.get_party_count(f["player_id"]) for f in friends],
                "memos": [f["memo"] for f in friends],
                "party_member_max_counts": [3 for _ in friends],
                "last_logout_ats": [f["last_logout_at"] for f in friends],
                "honor_item_ids": [f["honor_item_id"] for f in friends],
                "rating_ids": [f["rating_id"] for f in friends],
            },
        })

    if path == "/room/chat":
        me_pid = player_db.current_player_id()
        sc, data = mp_state.room_chat(me_pid)
        return _resp_ninja_msgpack({"path": "lobby/room/chat", "state_code": sc, "data": data})

    if path == "/room/move":
        me_pid = player_db.current_player_id()
        rd = decoded_mp.get("data", {}) if isinstance(decoded_mp, dict) else {}
        sc, notifs = mp_state.room_move(
            me_pid,
            int((rd or {}).get("moved_st_player_id") or me_pid),
            int((rd or {}).get("player_type") or 1),
            int((rd or {}).get("team_number") or 1),
        )
        if sc == 0 and notifs:
            asyncio.create_task(_dispatch_notifs(notifs))
        return _resp_ninja_msgpack({"path": "lobby/room/move", "state_code": sc, "data": {}})

    if path == "/room/distribute":
        me_pid = player_db.current_player_id()
        sc, notifs = mp_state.room_distribute(me_pid)
        if sc == 0 and notifs:
            asyncio.create_task(_dispatch_notifs(notifs))
        return _resp_ninja_msgpack({"path": "lobby/room/distribute", "state_code": sc, "data": {}})

    if path == "/room/rename":
        me_pid = player_db.current_player_id()
        rd = decoded_mp.get("data", {}) if isinstance(decoded_mp, dict) else {}
        sc, notifs = mp_state.room_rename(
            me_pid,
            int((rd or {}).get("team_number") or 1),
            str((rd or {}).get("team_name") or ""),
        )
        if sc == 0 and notifs:
            asyncio.create_task(_dispatch_notifs(notifs))
        return _resp_ninja_msgpack({"path": "lobby/room/rename", "state_code": sc, "data": {}})

    if path == "/room/kick":
        me_pid = player_db.current_player_id()
        rd = decoded_mp.get("data", {}) if isinstance(decoded_mp, dict) else {}
        kicked_id = int((rd or {}).get("kicked_st_player_id") or 0)
        sc, notifs = mp_state.room_kick(me_pid, kicked_id)
        if sc == 0 and notifs:
            asyncio.create_task(_dispatch_notifs(notifs))
        return _resp_ninja_msgpack({"path": "lobby/room/kick", "state_code": sc, "data": {}})

    if path == "/room/review":
        return _resp_ninja_msgpack({
            "path": "lobby/room/review",
            "state_code": 302120,  # LOBBY_ROOM_REVIEW_ROOM_BATTLE_RESULT_GAME_SESSION_ERROR (no prior result yet)
            "data": {},
        })

    if path == "/control/load":
        return _resp_ninja_msgpack({
            "path": "lobby/control/load",
            "state_code": 0,
            "data": {
                "battle_event_id": 0,
                "disclosure_sec": 0,
                "end_sec": _now_sec() + 86400 * 30,
                "is_hidden": False,
                "name": player_db.load()["name"],
                "point": 0,
                "ranking": 1,
                "ranking_index": 0,
                "rankings": [],
                "names": [],
                "points": [],
                "highest_rankings": [],
                "lowest_rankings": [],
                "item_types": [],
                "item_ids": [],
                "quantities": [],
                "url": "",
            },
        })

    if path == "/log/save":
        if isinstance(decoded_mp, dict):
            print(f"         [CLIENT LOG/SAVE] {str(decoded_mp.get('data', decoded_mp))[:600]}", flush=True)
        return _resp_ninja_msgpack({
            "path": "lobby/log/save",
            "state_code": 0,
            "data": {},
        })

    if path == "/option/load":
        me_pid = player_db.current_player_id()
        soc = mp_db.get_social_options(me_pid)
        opt_map = soc["options"]
        opt_types = sorted(int(k) for k in opt_map.keys()) if opt_map else [1, 2, 3, 4]
        opt_vals = [bool(opt_map.get(str(t), True)) for t in opt_types]
        return _resp_ninja_msgpack({
            "path": "lobby/option/load",
            "state_code": 0,
            "data": {
                "option_types": opt_types,
                "enableds": opt_vals,
                "online_status_types": [1],
                "statuses": [soc["preferred_status"]],
            },
        })

    if path == "/banner/load":
        return _resp_ninja_msgpack({
            "path": "lobby/banner/load",
            "state_code": 0,
            "data": {
                "request_banner_id": 0,
                "banner_ids": [],
                "destinations": [],
                "urls": [],
                "texts": [],
                "end_secs": [],
                "gacha_ids": [],
                "piece_ids": [],
                "battle_event_ids": [],
            },
        })

    # Fallback: preserve Ninja vs Base64 framing matching the incoming request
    guessed_path = req_mp_path or f"lobby{path}"
    fallback_payload = {
        "path": guessed_path,
        "state_code": 0,
        "data": {},
    }
    if is_ninja_request:
        return _resp_ninja_msgpack(fallback_payload)
    return _resp_b64_msgpack(fallback_payload)


async def start_servers(host: str, http_port: int, https_port: int):
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", handle_any)

    runner = web.AppRunner(app)
    await runner.setup()

    http_site = web.TCPSite(runner, host, http_port)
    await http_site.start()
    print(f"[FF7FS Server] HTTP  listening on http://{host}:{http_port}", flush=True)

    crt = os.path.join(CERT_DIR, "server.crt")
    key = os.path.join(CERT_DIR, "server.key")
    if https_port > 0 and os.path.exists(crt) and os.path.exists(key):
        ssl_ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        ssl_ctx.load_cert_chain(crt, key)
        https_site = web.TCPSite(runner, host, https_port, ssl_context=ssl_ctx)
        await https_site.start()
        print(f"[FF7FS Server] HTTPS listening on https://{host}:{https_port}", flush=True)
    else:
        print("[FF7FS Server] HTTPS disabled (certs missing or port=0)", flush=True)

    print(f"[FF7FS Server] Logging all traffic to {REQUEST_LOG}", flush=True)
    while True:
        await asyncio.sleep(3600)


def main():
    parser = argparse.ArgumentParser(description="FF7FS Local Preservation Server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--http-port", type=int, default=8080)
    parser.add_argument("--https-port", type=int, default=8443)
    args = parser.parse_args()
    asyncio.run(start_servers(args.host, args.http_port, args.https_port))


if __name__ == "__main__":
    main()
