"""Real-time multiplayer state manager for FF7: The First Soldier (v1.0.28).

Implements the original in-memory server-side coordinators faithful to the
Lua 1.0.28 client models:
  - Party / 3D Lobby Team formation (LobbyModel, LobbyFriendModel)
  - Team Recruitment board (LobbyPartyRecruitmentModel)
  - Private Match Rooms with exact MD5 checksums (PrivateMatchModel)
  - Matchmaking Queue & ListenServer Cross-Play coordination

All functions are thread-safe (protected by `_lock`) and return structured
dicts/payloads ready to be pushed by `ff7fs_server.py` over HTTP & WebSocket.
"""

from __future__ import annotations

import hashlib
import json
import random
import string
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import mp_db
import player_db

_lock = threading.RLock()

# Next unique chat room IDs (non-overlapping ranges)
_next_party_chat_id = 500001
_next_room_chat_id = 800001

# Official master filter IDs verified from TextMaster_EN.json (v1.0.28)
RECRUIT_BATTLE_MODES = [1, 2, 7, 8, 9]
RECRUIT_RATING_GROUPS = [1, 2, 3, 4, 5, 6, 7, 8]
RECRUIT_VOICE_LANGUAGES = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]
RECRUIT_MESSAGES = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]
RECRUIT_MAX_SEC = 300

# Define.StateCode constants from Define/StateCode.lua
ERR_PARTY_FULL = 300501
ERR_PARTY_OPTION = 300502
ERR_PARTY_BLOCKED = 300504
ERR_PARTY_MATCHING = 300505
ERR_PARTY_STATUS = 300509
ERR_PARTY_IN_ROOM = 300513
ERR_PARTY_TARGET_IN_ROOM = 300514
ERR_ROOM_JOIN = 302104
ERR_ROOM_VALIDATION = 302106
ERR_ROOM_MOVE_MEMBER = 302113
ERR_ROOM_MOVE_ONLOOKER = 302117
ERR_ROOM_LOAD = 302122
ERR_RECRUIT_NOT_FOUND = 302504
ERR_RECRUIT_FILTER_NO_MATCH = 302505

# Peer network metadata captured on HTTP/WS connect (player_id -> dict)
PEER_INFO: dict[int, dict[str, Any]] = {}


def set_peer_info(pid: int, remote_ip: str = "", device_name: str = ""):
    pid = int(pid)
    with _lock:
        info = PEER_INFO.setdefault(pid, {"remote_ip": "", "device_name": ""})
        if remote_ip:
            info["remote_ip"] = remote_ip
        if device_name:
            info["device_name"] = device_name


def get_peer_info(pid: int) -> dict[str, Any]:
    with _lock:
        return dict(PEER_INFO.get(int(pid), {"remote_ip": "", "device_name": ""}))


# =============================================================================
# Avatar / Player summary helpers (reads any player's saved state cleanly)
# =============================================================================

def _load_player_state(pid: int) -> dict:
    """Load saved state dict for any player_id without mutating caller's ContextVar."""
    tok = player_db.set_current_player(int(pid))
    try:
        return player_db.load()
    finally:
        player_db.reset_current_player(tok)


def _avatar_fields_for(state: dict) -> dict:
    """Same exact fields as lobby.current_avatar_fields(), for any player state."""
    av_id = str(state.get("current_avatar_id", 1))
    av = state.get("avatars", {}).get(av_id) or next(iter(state.get("avatars", {}).values()), {})
    sex = int(av.get("sex", 1))
    return {
        "sex": sex,
        "head_item_id": int(av.get("head", 72001001 if sex == 1 else 72002001)),
        "hair_item_id": int(av.get("hair", 78001001 if sex == 1 else 78002001)),
        "face_item_id": int(av.get("face", 81001001)),
        "eyebrow_item_id": int(av.get("eyebrow", 82001001)),
        "eye_item_id": int(av.get("eye", 83001001)),
        "nose_item_id": int(av.get("nose", 84001001)),
        "mouth_item_id": int(av.get("mouth", 85001001)),
        "voice_preset_id": int(av.get("voice_preset", 101 if sex == 1 else 203)),
        "hair_color_id": int(av.get("hair_color", 1)),
        "left_eye_color_id": int(av.get("left_eye_color", 14)),
        "right_eye_color_id": int(av.get("right_eye_color", 14)),
        "skin_color_id": int(av.get("skin_color", 28)),
        "contour_id": int(av.get("contour", 1)),
        "body_item_id": int(av.get("body", 75201010 if sex == 1 else 75202010)),
        "back_bling_item_id": int(av.get("back_bling", 0)),
        "head_attachment_item_id": int(av.get("head_attachment", 0)),
        "facial_attachment_item_id": int(av.get("facial_attachment", 0)),
    }


def _chocobo_fields_for(state: dict) -> dict:
    c = state.get("chocobo") or {}
    return {
        "appearance": int(c.get("appearance", 1)),
        "color": int(c.get("color", 1)),
        "harness": int(c.get("harness", 0)),
        "saddle": int(c.get("saddle", 0)),
        "barding": int(c.get("barding", 0)),
    }


# =============================================================================
# 1. LOBBY 3D PARTY / TEAM FORMATION
# =============================================================================

@dataclass
class Party:
    party_id: str
    leader_id: int
    members: list[int] = field(default_factory=list)  # ordered; max 3
    registered_ids: set[int] = field(default_factory=set)
    chat_room_id: int = 0
    battle_mode_id: int = 2
    battle_map_id: int = 3
    team_type: int = 3
    auto_matching: bool = True
    matching_region_id: int = 1
    is_matching: bool = False


PARTIES: dict[str, Party] = {}            # party_id -> Party
PLAYER_PARTY: dict[int, str] = {}         # player_id -> party_id
# Pending party invites: (inviter_id, invitee_id) -> {battle_mode_id, battle_map_id, team_type, ts}
PARTY_INVITES: dict[tuple[int, int], dict] = {}


def _alloc_party_chat_id() -> int:
    global _next_party_chat_id
    cid = _next_party_chat_id
    _next_party_chat_id += 1
    return cid


def _alloc_room_chat_id() -> int:
    global _next_room_chat_id
    cid = _next_room_chat_id
    _next_room_chat_id += 1
    return cid


def get_party(pid: int) -> Party | None:
    with _lock:
        party_id = PLAYER_PARTY.get(int(pid))
        return PARTIES.get(party_id) if party_id else None


def get_party_members(pid: int) -> list[int]:
    with _lock:
        p = get_party(pid)
        return list(p.members) if p else [int(pid)]


def get_party_count(pid: int) -> int:
    with _lock:
        p = get_party(pid)
        return len(p.members) if p else 1


def get_party_chat_room_id(pid: int) -> int:
    with _lock:
        p = get_party(pid)
        return p.chat_room_id if p and len(p.members) > 1 else 0


def get_chat_room_recipients(room_id: int) -> list[int]:
    """Return all player_ids currently belonging to a party or private-room chat."""
    rid = int(room_id)
    if rid <= 0:
        return []
    with _lock:
        for p in PARTIES.values():
            if p.chat_room_id == rid:
                return list(p.members)
        for r in ROOMS.values():
            if r.chat_room_id == rid:
                return list(r.members.keys())
    return []


def _ensure_party(leader_id: int, battle_mode_id: int = 2, battle_map_id: int = 3,
                  team_type: int = 3, auto_matching: bool = True, matching_region_id: int = 1) -> Party:
    leader_id = int(leader_id)
    existing = get_party(leader_id)
    if existing:
        return existing
    chat_id = _alloc_party_chat_id()
    party_id = f"party_{chat_id}"
    p = Party(
        party_id=party_id,
        leader_id=leader_id,
        members=[leader_id],
        chat_room_id=chat_id,
        battle_mode_id=int(battle_mode_id),
        battle_map_id=int(battle_map_id),
        team_type=3 if int(team_type) == 1 else int(team_type),
        auto_matching=bool(auto_matching),
        matching_region_id=int(matching_region_id),
    )
    PARTIES[party_id] = p
    PLAYER_PARTY[leader_id] = party_id
    mp_db.set_player_party(leader_id, party_id)
    return p


def _dissolve_if_singleton(party: Party):
    """When a party shrinks to <= 1 member, dissolve it cleanly."""
    if len(party.members) <= 1:
        for m in list(party.members):
            PLAYER_PARTY.pop(m, None)
            mp_db.set_player_party(m, "")
            # Revert JoinTeam(5) back to Online(1) if online
            s = mp_db.get_player_summary(m)
            if s and s["online_status"] == 5:
                mp_db.set_online_status(m, 1)
        PARTIES.pop(party.party_id, None)
        # Cancel any active recruitment for this leader
        RECRUITS.pop(party.leader_id, None)


def build_party_full_payload(member_ids: list[int], leader_id: int, chat_room_id: int = 0,
                             registered_ids: list[int] | None = None,
                             battle_mode_id: int | None = None, battle_map_id: int | None = None,
                             team_type: int | None = None, auto_matching: bool | None = None) -> dict:
    """Build the complete parallel-array payload read by LobbyModel:
    createAndSetPartyAvatarInfo, createAndSetPartyChocoboInfo, setPartyPlayerInfoList,
    setPartyPlayerState, createAndSetBattleEventTicketData.
    Used in lobby/load, notification/party/accept, notification/party/join.
    """
    st_player_ids: list[int] = []
    player_names: list[str] = []
    player_statuses: list[int] = []
    last_logout_ats: list[int] = []
    honor_item_ids: list[int] = []
    nameplate_ids: list[int] = []
    season_ranks: list[int] = []
    rating_ids: list[int] = []

    sexes: list[int] = []
    avatar_keys = (
        "head_item_id", "hair_item_id", "face_item_id", "eyebrow_item_id",
        "eye_item_id", "nose_item_id", "mouth_item_id", "voice_preset_id",
        "hair_color_id", "left_eye_color_id", "right_eye_color_id",
        "skin_color_id", "contour_id", "body_item_id", "back_bling_item_id",
        "head_attachment_item_id", "facial_attachment_item_id",
    )
    avatar_lists: dict[str, list[int]] = {k + "s": [] for k in avatar_keys}

    appearances_of_chocobo: list[int] = []
    colors_of_chocobo: list[int] = []
    harness_item_ids: list[int] = []
    saddle_item_ids: list[int] = []
    barding_item_ids: list[int] = []

    for pid in member_ids:
        pid = int(pid)
        st = _load_player_state(pid)
        summ = mp_db.get_player_summary(pid) or {}
        av = _avatar_fields_for(st)
        ch = _chocobo_fields_for(st)

        st_player_ids.append(pid)
        player_names.append(st.get("name", f"SOLDIER_{pid}"))
        player_statuses.append(int(summ.get("online_status", 1)))
        last_logout_ats.append(int(summ.get("last_logout_at", 0)))
        honor_item_ids.append(int(st.get("honor_item_id", 0) or 0))
        nameplate_ids.append(int(st.get("pennant_item_id", 92200001) or 92200001))
        season_ranks.append(1)
        rating_ids.append(int(summ.get("rating_id", 1)))

        sexes.append(av["sex"])
        for k in avatar_keys:
            avatar_lists[k + "s"].append(av[k])

        appearances_of_chocobo.append(ch["appearance"])
        colors_of_chocobo.append(ch["color"])
        harness_item_ids.append(ch["harness"])
        saddle_item_ids.append(ch["saddle"])
        barding_item_ids.append(ch["barding"])

    payload = {
        "leader_st_player_id": int(leader_id),
        "st_player_ids": st_player_ids,
        "player_names": player_names,
        "player_statuses": player_statuses,
        "last_logout_ats": last_logout_ats,
        "honor_item_ids": honor_item_ids,
        "nameplate_ids": nameplate_ids,
        "season_ranks": season_ranks,
        "rating_ids": rating_ids,
        "party_chat_room_id": int(chat_room_id),
        "party_member_count": len(st_player_ids),
        "registered_st_player_ids": list(registered_ids or []),
        "sexes": sexes,
        "appearances_of_chocobo": appearances_of_chocobo,
        "colors_of_chocobo": colors_of_chocobo,
        "harness_item_ids": harness_item_ids,
        "saddle_item_ids": saddle_item_ids,
        "barding_item_ids": barding_item_ids,
        "battle_event_battle_mode_ids": [0 for _ in st_player_ids],
        "battle_event_item_ids": [0 for _ in st_player_ids],
        "battle_event_item_types": [0 for _ in st_player_ids],
        "battle_event_item_quantities": [0 for _ in st_player_ids],
    }
    payload.update(avatar_lists)
    if battle_mode_id is not None:
        payload["battle_mode_id"] = int(battle_mode_id)
    if battle_map_id is not None:
        payload["battle_map_id"] = int(battle_map_id)
    if team_type is not None:
        payload["team_type"] = int(team_type)
    if auto_matching is not None:
        payload["auto_matching"] = bool(auto_matching)
    return payload


def build_party_compact_payload(member_ids: list[int], leader_id: int) -> dict:
    """Compact party info payload for notification/party/{leave,kick,assign}."""
    st_player_ids: list[int] = []
    player_names: list[str] = []
    honor_item_ids: list[int] = []
    nameplate_ids: list[int] = []
    season_ranks: list[int] = []
    rating_ids: list[int] = []
    for pid in member_ids:
        pid = int(pid)
        st = _load_player_state(pid)
        summ = mp_db.get_player_summary(pid) or {}
        st_player_ids.append(pid)
        player_names.append(st.get("name", f"SOLDIER_{pid}"))
        honor_item_ids.append(int(st.get("honor_item_id", 0) or 0))
        nameplate_ids.append(int(st.get("pennant_item_id", 92200001) or 92200001))
        season_ranks.append(1)
        rating_ids.append(int(summ.get("rating_id", 1)))
    return {
        "leader_st_player_id": int(leader_id),
        "st_player_ids": st_player_ids,
        "player_names": player_names,
        "honor_item_ids": honor_item_ids,
        "nameplate_ids": nameplate_ids,
        "season_ranks": season_ranks,
        "rating_ids": rating_ids,
        "party_member_count": len(st_player_ids),
        "battle_event_battle_mode_ids": [0 for _ in st_player_ids],
        "battle_event_item_ids": [0 for _ in st_player_ids],
        "battle_event_item_types": [0 for _ in st_player_ids],
        "battle_event_item_quantities": [0 for _ in st_player_ids],
    }


def build_lobby_party_overrides(pid: int) -> dict:
    """Overlay real multi-player party fields onto lobby/load."""
    pid = int(pid)
    with _lock:
        party = get_party(pid)
        if not party or len(party.members) <= 1:
            rec = RECRUITS.get(pid)
            room = get_player_room(pid)
            out = build_party_full_payload([pid], pid, chat_room_id=0, registered_ids=[])
            out.update(_recruit_lobby_fields(pid, rec))
            out.update(_room_lobby_fields(pid, room))
            return out
        rec = RECRUITS.get(party.leader_id)
        room = get_player_room(pid)
        out = build_party_full_payload(
            party.members,
            party.leader_id,
            chat_room_id=party.chat_room_id,
            registered_ids=list(party.registered_ids),
            battle_mode_id=party.battle_mode_id,
            battle_map_id=party.battle_map_id,
            team_type=party.team_type,
            auto_matching=party.auto_matching,
        )
        out.update(_recruit_lobby_fields(pid, rec))
        out.update(_room_lobby_fields(pid, room))
        return out


def party_invite(inviter_id: int, invitee_id: int, battle_mode_id: int,
                 battle_map_id: int, team_type: int) -> tuple[int, dict]:
    inviter_id, invitee_id = int(inviter_id), int(invitee_id)
    with _lock:
        if inviter_id == invitee_id:
            return ERR_PARTY_STATUS, {}
        if mp_db.is_blocked(inviter_id, invitee_id):
            return ERR_PARTY_BLOCKED, {}
        if get_player_room(inviter_id):
            return ERR_PARTY_IN_ROOM, {}
        if get_player_room(invitee_id):
            return ERR_PARTY_TARGET_IN_ROOM, {}
        p = get_party(inviter_id)
        if p and len(p.members) >= 3:
            return ERR_PARTY_FULL, {}
        if p and invitee_id in p.members:
            return ERR_PARTY_STATUS, {}
        # Check invitee's social options (option_type 2 = allow party invites when True)
        soc = mp_db.get_social_options(invitee_id)
        opts = soc.get("options") or {}
        if opts.get("2") is False:
            return ERR_PARTY_OPTION, {}
        inviter_st = _load_player_state(inviter_id)
        PARTY_INVITES[(inviter_id, invitee_id)] = {
            "battle_mode_id": int(battle_mode_id),
            "battle_map_id": int(battle_map_id),
            "team_type": 3 if int(team_type) == 1 else int(team_type),
            "ts": time.time(),
        }
        return 0, {
            "st_player_id": inviter_id,
            "battle_mode_id": int(battle_mode_id),
            "battle_map_id": int(battle_map_id),
            "team_type": 3 if int(team_type) == 1 else int(team_type),
            "player_name": inviter_st.get("name", f"SOLDIER_{inviter_id}"),
        }


def party_accept(invitee_id: int, inviter_id: int,
                 default_sel: dict | None = None) -> tuple[int, dict, list[int], list[dict]]:
    """Accept a party invite. Returns (state_code, notify_payload, recipients, side_notifs)."""
    invitee_id, inviter_id = int(invitee_id), int(inviter_id)
    side_notifs: list[dict] = []
    with _lock:
        if mp_db.is_blocked(inviter_id, invitee_id):
            return ERR_PARTY_BLOCKED, {}, [], []
        if get_player_room(invitee_id):
            return ERR_PARTY_IN_ROOM, {}, [], []
        if get_player_room(inviter_id):
            return ERR_PARTY_TARGET_IN_ROOM, {}, [], []

        inv = PARTY_INVITES.pop((inviter_id, invitee_id), None) or {}
        sel = default_sel or {}

        # Leave old party if invitee was already in another party
        old_party = get_party(invitee_id)
        if old_party and inviter_id not in old_party.members:
            leave_events = _remove_from_party_locked(invitee_id)
            side_notifs.extend(leave_events)

        party = _ensure_party(
            inviter_id,
            battle_mode_id=inv.get("battle_mode_id", sel.get("battle_mode_id", 2)),
            battle_map_id=inv.get("battle_map_id", sel.get("battle_map_id", 3)),
            team_type=inv.get("team_type", 3),
            auto_matching=sel.get("auto_matching", True),
            matching_region_id=sel.get("matching_region_id", 1),
        )
        if len(party.members) >= 3 and invitee_id not in party.members:
            return ERR_PARTY_FULL, {}, [], []

        if invitee_id not in party.members:
            party.members.append(invitee_id)
            PLAYER_PARTY[invitee_id] = party.party_id
            mp_db.set_player_party(invitee_id, party.party_id)
            party.registered_ids.clear()

        # Switch to Trio mode when party has > 1 member (official LobbyModel behavior)
        if len(party.members) > 1 and party.team_type == 1:
            party.team_type = 3

        # Auto-cancel recruitment if party is now full (3/3)
        if len(party.members) >= 3 and party.leader_id in RECRUITS:
            RECRUITS.pop(party.leader_id, None)
            side_notifs.append({
                "recipients": list(party.members),
                "path": "notification/recruit/cancel",
                "payload": {"state_code": 0, "status": 0, "count": len(RECRUITS)},
            })

        invitee_st = _load_player_state(invitee_id)
        payload = build_party_full_payload(
            party.members,
            party.leader_id,
            chat_room_id=party.chat_room_id,
            registered_ids=list(party.registered_ids),
            battle_mode_id=party.battle_mode_id,
            battle_map_id=party.battle_map_id,
            team_type=party.team_type,
            auto_matching=party.auto_matching,
        )
        payload["accepting_st_player_id"] = invitee_id
        payload["accepting_player_name"] = invitee_st.get("name", f"SOLDIER_{invitee_id}")
        payload["state_code"] = 0
        return 0, payload, list(party.members), side_notifs


def party_reject(invitee_id: int, inviter_id: int) -> dict:
    invitee_id, inviter_id = int(invitee_id), int(inviter_id)
    with _lock:
        PARTY_INVITES.pop((inviter_id, invitee_id), None)
        return {"state_code": 0, "st_player_id": invitee_id}


def party_join(joiner_id: int, target_pid: int,
               default_sel: dict | None = None) -> tuple[int, dict, list[int], list[dict]]:
    """Direct join a friend's/recruiter's party (notification/party/join)."""
    joiner_id, target_pid = int(joiner_id), int(target_pid)
    side_notifs: list[dict] = []
    with _lock:
        if joiner_id == target_pid:
            return ERR_PARTY_STATUS, {}, [], []
        if mp_db.is_blocked(joiner_id, target_pid):
            return ERR_PARTY_BLOCKED, {}, [], []
        if get_player_room(joiner_id):
            return ERR_PARTY_IN_ROOM, {}, [], []
        if get_player_room(target_pid):
            return ERR_PARTY_TARGET_IN_ROOM, {}, [], []

        old_party = get_party(joiner_id)
        if old_party and target_pid not in old_party.members:
            side_notifs.extend(_remove_from_party_locked(joiner_id))

        sel = default_sel or {}
        party = _ensure_party(
            target_pid,
            battle_mode_id=sel.get("battle_mode_id", 2),
            battle_map_id=sel.get("battle_map_id", 3),
            team_type=3,
            auto_matching=sel.get("auto_matching", True),
            matching_region_id=sel.get("matching_region_id", 1),
        )
        if len(party.members) >= 3 and joiner_id not in party.members:
            return ERR_PARTY_FULL, {}, [], []

        if joiner_id not in party.members:
            party.members.append(joiner_id)
            PLAYER_PARTY[joiner_id] = party.party_id
            mp_db.set_player_party(joiner_id, party.party_id)
            party.registered_ids.clear()

        if len(party.members) > 1 and party.team_type == 1:
            party.team_type = 3

        if len(party.members) >= 3 and party.leader_id in RECRUITS:
            RECRUITS.pop(party.leader_id, None)
            side_notifs.append({
                "recipients": list(party.members),
                "path": "notification/recruit/cancel",
                "payload": {"state_code": 0, "status": 0, "count": len(RECRUITS)},
            })

        joiner_st = _load_player_state(joiner_id)
        payload = build_party_full_payload(
            party.members,
            party.leader_id,
            chat_room_id=party.chat_room_id,
            registered_ids=list(party.registered_ids),
            battle_mode_id=party.battle_mode_id,
            battle_map_id=party.battle_map_id,
            team_type=party.team_type,
            auto_matching=party.auto_matching,
        )
        payload["joining_st_player_id"] = joiner_id
        payload["joining_player_name"] = joiner_st.get("name", f"SOLDIER_{joiner_id}")
        payload["state_code"] = 0
        return 0, payload, list(party.members), side_notifs


def _remove_from_party_locked(pid: int) -> list[dict]:
    """Internal helper (caller holds _lock). Returns list of WS notifications to send."""
    pid = int(pid)
    party = get_party(pid)
    if not party or pid not in party.members:
        return []
    notifs: list[dict] = []
    leaving_st = _load_player_state(pid)
    leaving_name = leaving_st.get("name", f"SOLDIER_{pid}")

    party.members.remove(pid)
    party.registered_ids.discard(pid)
    PLAYER_PARTY.pop(pid, None)
    mp_db.set_player_party(pid, "")

    if party.leader_id == pid:
        RECRUITS.pop(pid, None)
        if party.members:
            party.leader_id = party.members[0]

    remaining = list(party.members)
    if remaining:
        rem_payload = build_party_compact_payload(remaining, party.leader_id)
        rem_payload["leaving_st_player_id"] = pid
        rem_payload["leaving_player_name"] = leaving_name
        rem_payload["state_code"] = 0
        notifs.append({
            "recipients": remaining,
            "path": "notification/party/leave",
            "payload": rem_payload,
        })

    # Leaving player gets their own solo party info back
    self_payload = build_party_compact_payload([pid], pid)
    self_payload["leaving_st_player_id"] = pid
    self_payload["leaving_player_name"] = leaving_name
    self_payload["state_code"] = 0
    notifs.append({
        "recipients": [pid],
        "path": "notification/party/leave",
        "payload": self_payload,
    })

    _dissolve_if_singleton(party)
    return notifs


def party_leave(pid: int) -> tuple[dict, list[dict]]:
    """Leave current party. Returns (http_data, ws_notifications)."""
    pid = int(pid)
    with _lock:
        notifs = _remove_from_party_locked(pid)
        http_data = build_party_compact_payload([pid], pid)
        return http_data, notifs


def party_kick(leader_id: int, kicked_id: int) -> tuple[int, list[dict]]:
    leader_id, kicked_id = int(leader_id), int(kicked_id)
    with _lock:
        party = get_party(leader_id)
        if not party or party.leader_id != leader_id or kicked_id not in party.members or kicked_id == leader_id:
            return ERR_PARTY_STATUS, []
        kicked_st = _load_player_state(kicked_id)
        kicked_name = kicked_st.get("name", f"SOLDIER_{kicked_id}")

        party.members.remove(kicked_id)
        party.registered_ids.discard(kicked_id)
        PLAYER_PARTY.pop(kicked_id, None)
        mp_db.set_player_party(kicked_id, "")

        remaining = list(party.members)
        notifs: list[dict] = []
        if remaining:
            rem_payload = build_party_compact_payload(remaining, party.leader_id)
            rem_payload["kicked_st_player_id"] = kicked_id
            rem_payload["kicked_player_name"] = kicked_name
            rem_payload["state_code"] = 0
            notifs.append({
                "recipients": remaining,
                "path": "notification/party/kick",
                "payload": rem_payload,
            })

        kicked_payload = build_party_compact_payload([kicked_id], kicked_id)
        kicked_payload["kicked_st_player_id"] = kicked_id
        kicked_payload["kicked_player_name"] = kicked_name
        kicked_payload["state_code"] = 0
        notifs.append({
            "recipients": [kicked_id],
            "path": "notification/party/kick",
            "payload": kicked_payload,
        })

        _dissolve_if_singleton(party)
        return 0, notifs


def party_assign(leader_id: int, assignee_id: int) -> tuple[int, list[dict]]:
    leader_id, assignee_id = int(leader_id), int(assignee_id)
    with _lock:
        party = get_party(leader_id)
        if not party or party.leader_id != leader_id or assignee_id not in party.members:
            return ERR_PARTY_STATUS, []
        # Move old recruitment if any
        if leader_id in RECRUITS:
            rec = RECRUITS.pop(leader_id)
            rec.recruiter_id = assignee_id
            RECRUITS[assignee_id] = rec
        party.leader_id = assignee_id
        assignee_st = _load_player_state(assignee_id)
        payload = build_party_compact_payload(party.members, party.leader_id)
        payload["assigned_player_name"] = assignee_st.get("name", f"SOLDIER_{assignee_id}")
        payload["state_code"] = 0
        return 0, [{
            "recipients": list(party.members),
            "path": "notification/party/assign",
            "payload": payload,
        }]


def update_party_match_selection(pid: int, sel: dict) -> list[int]:
    """Sync battle_mode/map/team_type/auto_matching on player's party. Returns recipients to notify."""
    pid = int(pid)
    with _lock:
        party = get_party(pid)
        if not party:
            return [pid]
        if party.leader_id == pid:
            party.battle_mode_id = int(sel.get("battle_mode_id", party.battle_mode_id))
            party.battle_map_id = int(sel.get("battle_map_id", party.battle_map_id))
            party.team_type = int(sel.get("team_type", party.team_type))
            party.auto_matching = bool(sel.get("auto_matching", party.auto_matching))
            party.matching_region_id = int(sel.get("matching_region_id", party.matching_region_id))
        return list(party.members)


# =============================================================================
# 2. TEAM RECRUITMENT BOARD ("Teams" menu)
# =============================================================================

@dataclass
class Recruitment:
    recruiter_id: int
    battle_mode: int
    recruit_rating_group: int
    voice_chat_language_id: int
    recruit_message_id: int
    voice_chat_type: int
    started_at: float


RECRUITS: dict[int, Recruitment] = {}  # recruiter_id (party leader) -> Recruitment


def _prune_expired_recruits_locked():
    now = time.time()
    expired = [rid for rid, r in RECRUITS.items() if (now - r.started_at) >= RECRUIT_MAX_SEC or get_party_count(rid) >= 3]
    for rid in expired:
        RECRUITS.pop(rid, None)


def _recruit_lobby_fields(pid: int, rec: Recruitment | None) -> dict:
    _prune_expired_recruits_locked()
    if rec and rec.recruiter_id in RECRUITS:
        elapsed = max(0, int(time.time() - rec.started_at))
        return {
            "recruit_status": 1,
            "recruit_elapsed_sec": min(elapsed, RECRUIT_MAX_SEC),
            "recruit_count": len(RECRUITS),
        }
    return {
        "recruit_status": 0,
        "recruit_elapsed_sec": 0,
        "recruit_count": len(RECRUITS),
    }


def recruit_load(requester_id: int) -> dict:
    requester_id = int(requester_id)
    now = time.time()
    with _lock:
        _prune_expired_recruits_locked()
        recruiter_ids: list[int] = []
        honor_ids: list[int] = []
        names: list[str] = []
        counts: list[int] = []
        elapsed_secs: list[int] = []
        vc_types: list[int] = []
        modes: list[int] = []
        rating_ids: list[int] = []
        rating_groups: list[int] = []
        lang_ids: list[int] = []
        msg_ids: list[int] = []

        for rid, rec in sorted(RECRUITS.items(), key=lambda kv: kv[1].started_at, reverse=True):
            if mp_db.is_blocked(requester_id, rid):
                continue
            members = get_party_members(rid)
            if len(members) >= 3:
                continue
            st = _load_player_state(rid)
            summ = mp_db.get_player_summary(rid) or {}
            recruiter_ids.append(rid)
            honor_ids.append(int(st.get("honor_item_id", 0) or 0))
            names.append(st.get("name", f"SOLDIER_{rid}"))
            counts.append(len(members))
            elapsed_secs.append(max(0, int(now - rec.started_at)))
            vc_types.append(rec.voice_chat_type)
            modes.append(rec.battle_mode)
            rating_ids.append(int(summ.get("rating_id", 1)))
            rating_groups.append(rec.recruit_rating_group)
            lang_ids.append(rec.voice_chat_language_id)
            msg_ids.append(rec.recruit_message_id)

        return {
            "recruiter_st_player_ids": recruiter_ids,
            "honor_item_ids": honor_ids,
            "recruiter_names": names,
            "party_member_counts": counts,
            "elapsed_secs": elapsed_secs,
            "voice_chat_types": vc_types,
            "battle_modes": modes,
            "rating_ids": rating_ids,
            "recruit_rating_groups": rating_groups,
            "voice_chat_language_ids": lang_ids,
            "recruit_message_ids": msg_ids,
            # Filter dropdown options (verified from TextMaster_EN.json)
            "battle_modes_of_battle_mode_master": list(RECRUIT_BATTLE_MODES),
            "recruit_rating_groups_of_rating_master": list(RECRUIT_RATING_GROUPS),
            "recruit_rating_group": 8,
            "voice_chat_language_ids_of_voice_chat_language_master": list(RECRUIT_VOICE_LANGUAGES),
            "recruit_message_ids_of_recruit_message_master": list(RECRUIT_MESSAGES),
        }


def recruit_start(pid: int, battle_mode: int, rating_group: int,
                  lang_id: int, msg_id: int, vc_type: int) -> tuple[int, dict]:
    pid = int(pid)
    with _lock:
        if get_player_room(pid):
            return 302508, {}
        if get_party_count(pid) >= 3:
            return 302506, {}
        party = get_party(pid)
        if party and party.leader_id != pid:
            return 302501, {}
        RECRUITS[pid] = Recruitment(
            recruiter_id=pid,
            battle_mode=int(battle_mode or 2),
            recruit_rating_group=int(rating_group or 1),
            voice_chat_language_id=int(lang_id or 1),
            recruit_message_id=int(msg_id or 1),
            voice_chat_type=int(vc_type or 1),
            started_at=time.time(),
        )
        return 0, {"status": 1, "elapsed_sec": 0}


def recruit_cancel(pid: int) -> tuple[dict, list[dict]]:
    pid = int(pid)
    with _lock:
        RECRUITS.pop(pid, None)
        members = get_party_members(pid)
        payload = {"state_code": 0, "status": 0, "count": len(RECRUITS)}
        return {}, [{"recipients": members, "path": "notification/recruit/cancel", "payload": payload}]


def recruit_find(recruiter_id: int) -> tuple[int, dict]:
    recruiter_id = int(recruiter_id)
    with _lock:
        _prune_expired_recruits_locked()
        if recruiter_id not in RECRUITS:
            return ERR_RECRUIT_NOT_FOUND, {}
        members = get_party_members(recruiter_id)
        # Ensure leader is index 0 (LobbyPartyRecruitmentModel uses st_player_ids[1] as leader!)
        if recruiter_id in members:
            members = [recruiter_id] + [m for m in members if m != recruiter_id]
        st_ids: list[int] = []
        r_ids: list[int] = []
        h_ids: list[int] = []
        p_ids: list[int] = []
        names: list[str] = []
        for m in members:
            st = _load_player_state(m)
            summ = mp_db.get_player_summary(m) or {}
            st_ids.append(m)
            r_ids.append(int(summ.get("rating_id", 1)))
            h_ids.append(int(st.get("honor_item_id", 0) or 0))
            p_ids.append(int(st.get("pennant_item_id", 92200001) or 92200001))
            names.append(st.get("name", f"SOLDIER_{m}"))
        return 0, {
            "st_player_ids": st_ids,
            "rating_ids": r_ids,
            "honor_item_ids": h_ids,
            "pennant_item_ids": p_ids,
            "player_names": names,
        }


def recruit_join(joiner_id: int, recruiter_id: int, battle_mode: int = 0,
                 rating_group: int = 0, lang_id: int = 0, msg_id: int = 0,
                 vc_type: int = 0) -> tuple[int, dict, list[int], list[dict]]:
    joiner_id = int(joiner_id)
    recruiter_id = int(recruiter_id or 0)
    with _lock:
        _prune_expired_recruits_locked()
        target_rid = recruiter_id
        if target_rid == 0:
            # Quick Join: find best matching recruitment
            for rid, rec in RECRUITS.items():
                if rid == joiner_id or mp_db.is_blocked(joiner_id, rid):
                    continue
                if get_party_count(rid) >= 3:
                    continue
                if battle_mode and rec.battle_mode != battle_mode:
                    continue
                if lang_id and rec.voice_chat_language_id != lang_id:
                    continue
                if vc_type and rec.voice_chat_type != vc_type:
                    continue
                target_rid = rid
                break
            if target_rid == 0:
                return ERR_RECRUIT_FILTER_NO_MATCH, {}, [], []
        elif target_rid not in RECRUITS:
            return ERR_RECRUIT_NOT_FOUND, {}, [], []

        rec = RECRUITS[target_rid]
        default_sel = {"battle_mode_id": rec.battle_mode or 2, "battle_map_id": 3, "team_type": 3}
        return party_join(joiner_id, target_rid, default_sel=default_sel)


# =============================================================================
# 3. PRIVATE MATCH ROOMS (Multi-room, exact Lua MD5 checksums)
# =============================================================================

@dataclass
class RoomMember:
    player_id: int
    name: str
    player_type: int = 1      # 0=UNALLOCATED, 1=PLAYER, 2=ONLOOKER
    team_number: int = 1      # 1-based team slot
    rating_id: int = 1
    honor_item_id: int = 0
    is_host: bool = False
    is_registered: bool = False


@dataclass
class PrivateRoom:
    room_key: str
    host_id: int
    room_name: str = "SOLDIER Room"
    battle_mode: int = 1          # 1=BR, 2=Variant
    battle_mode_id: int = 6
    battle_map_id: int = 1
    room_matching_map_id: int = 1
    team_type: int = 1            # 1=Solo, 3=Trio
    max_member_count: int = 75
    max_onlooker_count: int = 10
    min_room_rating_group: int = 1
    max_room_rating_group: int = 1
    is_limit_room_rating_group: bool = False
    is_open: bool = True
    is_changeable_onlooker: bool = True
    is_filled_bot: bool = True
    matching_region_id: int = 1
    chat_room_id: int = 0
    members: dict[int, RoomMember] = field(default_factory=dict)  # insertion-ordered
    team_names: dict[int, str] = field(default_factory=dict)      # 1-based team_number -> name
    alliance_types: dict[int, int] = field(default_factory=dict)
    option_section_ids: list[int] = field(default_factory=list)
    option_values: list[int] = field(default_factory=list)
    is_matching: bool = False


ROOMS: dict[str, PrivateRoom] = {}          # room_key -> PrivateRoom
PLAYER_ROOM: dict[int, str] = {}            # player_id -> room_key
ROOM_INVITES: dict[tuple[int, int], str] = {}  # (host_id, invitee_id) -> room_key
PENDING_ROOM_KEYS: dict[int, str] = {}      # player_id -> pre-generated room_key from /room/check

# Map room_matching_map_id -> battle_map_id (1=Undercity, 3=Upper Plate, 4/5=Variant)
ROOM_MAP_TO_BATTLE_MAP = {1: 1, 2: 1, 3: 3, 4: 4, 5: 5}


def _gen_room_key() -> str:
    while True:
        key = "".join(random.choices(string.digits, k=6))
        if key not in ROOMS:
            return key


def get_player_room(pid: int) -> PrivateRoom | None:
    with _lock:
        key = PLAYER_ROOM.get(int(pid))
        return ROOMS.get(key) if key else None


def get_room_chat_room_id(pid: int) -> int:
    with _lock:
        r = get_player_room(pid)
        return r.chat_room_id if r else 0


def _room_lobby_fields(pid: int, room: PrivateRoom | None) -> dict:
    if not room:
        return {"room_status": 0, "is_room_open": False, "room_chat_room_id": 0}
    status = 1 if room.host_id == int(pid) else 2
    return {"room_status": status, "is_room_open": bool(room.is_open), "room_chat_room_id": room.chat_room_id}


def _md5_rxi_json(obj: Any) -> str:
    """Compute exact MD5 matching PrivateMatchModel.lua's rxiJson.encode + StLuaHelper.HashMD5.
    NOTE: rxiJson encodes empty Lua tables `{}` as `[]` when array? Wait: in rxiJson, empty table `{}`
    encodes as `[]` or `{}`? Wait: rxiJson encodes `{}` as `[]`? Let's check: in Lua rxi/json.lua,
    `next(val) == nil` -> `return "[]"`. Compact JSON with no spaces matches `separators=(',', ':')`.
    """
    raw = json.dumps(obj, separators=(",", ":")).encode("utf-8")
    return hashlib.md5(raw).hexdigest()


def _compute_room_hashes(room: PrivateRoom) -> list[str]:
    """Return [unallocated_hash, player_hash, onlooker_hash] (indices 1, 2, 3 in Lua)."""
    unallocated = [[m.player_id] for m in room.members.values() if m.player_type == 0]
    onlookers = [[m.player_id] for m in room.members.values() if m.player_type == 2]

    players_by_team: dict[int, list[int]] = {}
    for m in room.members.values():
        if m.player_type == 1:
            players_by_team.setdefault(m.team_number, []).append(m.player_id)

    if room.team_type == 1:
        # Solo: 1..max_member_count slots
        player_tbl = [players_by_team.get(i, []) for i in range(1, room.max_member_count + 1)]
    else:
        # Trio: 1..len(team_names) slots
        n_teams = max(len(room.team_names), max(1, room.max_member_count // 3))
        player_tbl = [players_by_team.get(i, []) for i in range(1, n_teams + 1)]

    return [
        _md5_rxi_json(unallocated),
        _md5_rxi_json(player_tbl),
        _md5_rxi_json(onlookers),
    ]


def _next_free_team_slot(room: PrivateRoom) -> tuple[int, int]:
    """Return (player_type, team_number) for a newly joining player."""
    cap_per_team = 1 if room.team_type == 1 else 3
    n_teams = room.max_member_count if room.team_type == 1 else max(1, (room.max_member_count + 2) // 3)
    counts: dict[int, int] = {}
    for m in room.members.values():
        if m.player_type == 1:
            counts[m.team_number] = counts.get(m.team_number, 0) + 1
    for t in range(1, n_teams + 1):
        if counts.get(t, 0) < cap_per_team:
            return 1, t
    return 0, 0  # UNALLOCATED


def _build_room_load_data(room: PrivateRoom) -> dict:
    members = list(room.members.values())
    team_nums = sorted(room.team_names.keys())
    return {
        "battle_mode_id": room.battle_mode_id,
        "battle_map_id": room.battle_map_id,
        "room_matching_map_id": room.room_matching_map_id,
        "team_type": room.team_type,
        "max_member_count": room.max_member_count,
        "max_onlooker_count": room.max_onlooker_count,
        "min_room_rating_group": room.min_room_rating_group,
        "max_room_rating_group": room.max_room_rating_group,
        "is_open": room.is_open,
        "is_changeable_onlooker": room.is_changeable_onlooker,
        "room_name": room.room_name,
        "st_player_ids": [m.player_id for m in members],
        "names": [m.name for m in members],
        "player_types": [m.player_type for m in members],
        "rating_ids": [m.rating_id for m in members],
        "team_numbers_of_room_matching_member": [m.team_number for m in members],
        "is_hosts": [m.is_host for m in members],
        "is_registered": [m.is_registered for m in members],
        "room_matching_key": room.room_key,
        "is_limit_room_rating_group": room.is_limit_room_rating_group,
        "is_filled_bot": room.is_filled_bot,
        "matching_region_id": room.matching_region_id,
        "battle_mode": room.battle_mode,
        "result_exists": False,
        "room_matching_ticket_item_id": 90001001,
        "room_chat_room_id": room.chat_room_id,
        "team_numbers_of_room_matching_team": team_nums,
        "team_names": [room.team_names[t] for t in team_nums],
        "alliance_types": [room.alliance_types.get(t, 0) for t in team_nums],
    }


def room_check(pid: int) -> dict:
    pid = int(pid)
    with _lock:
        key = PENDING_ROOM_KEYS.get(pid)
        if not key or key in ROOMS:
            key = _gen_room_key()
            PENDING_ROOM_KEYS[pid] = key
        st = _load_player_state(pid)
        default_name = f"{st.get('name', 'SOLDIER')}'s Room"
        return {
            "room_name": default_name,
            "room_matching_key": key,
            "room_matching_ticket_item_id": 90001001,
            "upper_max_onlooker_count": 10,
            "room_rating_groups": [1, 2, 3, 4, 5, 6, 7, 8],
            "battle_modes": [1, 1, 1, 1, 2, 2],
            "battle_mode_ids": [6, 6, 12, 12, 14, 14],
            "room_matching_map_ids": [1, 1, 3, 3, 4, 5],
            "team_types": [1, 3, 1, 3, 3, 3],
            "lower_max_member_counts": [1, 1, 1, 1, 1, 1],
            "upper_max_member_counts": [75, 75, 75, 75, 18, 18],
            "room_matching_option_ids": [],
            "room_matching_option_section_ids": [],
            "section_types": [],
            "values": [],
            "min_values": [],
            "max_values": [],
            "value_steps": [],
            "form_types": [],
            "is_helps": [],
            "is_titles": [],
            "is_main_modes": [],
            "is_variant_modes": [],
        }


def room_create(host_id: int, req: dict) -> tuple[int, PrivateRoom, list[dict]]:
    host_id = int(host_id)
    side_notifs: list[dict] = []
    with _lock:
        # Leave any existing party or room first
        if get_party(host_id):
            side_notifs.extend(_remove_from_party_locked(host_id))
        if get_player_room(host_id):
            side_notifs.extend(_leave_room_locked(host_id))

        key = PENDING_ROOM_KEYS.pop(host_id, None)
        if not key or key in ROOMS:
            key = _gen_room_key()

        bm_id = int(req.get("battle_mode_id", 6))
        rm_map_id = int(req.get("room_matching_map_id", 1))
        b_map_id = ROOM_MAP_TO_BATTLE_MAP.get(rm_map_id, 1)
        team_type = int(req.get("team_type", 1))
        max_members = int(req.get("max_member_count", 75 if bm_id != 14 else 18))
        battle_mode = 2 if bm_id == 14 else 1

        n_teams = max_members if team_type == 1 else max(1, (max_members + 2) // 3)
        team_names = {i: f"Team {i}" for i in range(1, n_teams + 1)}
        alliance_types = {i: (1 if i <= n_teams // 2 else 2) if battle_mode == 2 else 0 for i in range(1, n_teams + 1)}

        st = _load_player_state(host_id)
        summ = mp_db.get_player_summary(host_id) or {}
        room = PrivateRoom(
            room_key=key,
            host_id=host_id,
            room_name=str(req.get("room_name") or f"{st.get('name', 'SOLDIER')}'s Room"),
            battle_mode=battle_mode,
            battle_mode_id=bm_id,
            battle_map_id=b_map_id,
            room_matching_map_id=rm_map_id,
            team_type=team_type,
            max_member_count=max_members,
            max_onlooker_count=int(req.get("max_onlooker_count", 10)),
            min_room_rating_group=int(req.get("min_room_rating_group", 1)),
            max_room_rating_group=int(req.get("max_room_rating_group", 1)),
            is_limit_room_rating_group=bool(req.get("is_limit_room_rating_group", False)),
            is_open=bool(req.get("is_open", True)),
            is_changeable_onlooker=bool(req.get("is_changeable_onlooker", True)),
            is_filled_bot=bool(req.get("is_filled_bot", True)),
            matching_region_id=int(req.get("matching_region_id", 1)),
            chat_room_id=_alloc_room_chat_id(),
            team_names=team_names,
            alliance_types=alliance_types,
            option_section_ids=list(req.get("room_matching_option_section_ids") or []),
            option_values=list(req.get("values") or []),
        )
        room.members[host_id] = RoomMember(
            player_id=host_id,
            name=st.get("name", f"SOLDIER_{host_id}"),
            player_type=1,
            team_number=1,
            rating_id=int(summ.get("rating_id", 1)),
            honor_item_id=int(st.get("honor_item_id", 0) or 0),
            is_host=True,
            is_registered=False,
        )
        ROOMS[key] = room
        PLAYER_ROOM[host_id] = key
        return 0, room, side_notifs


def room_load(pid: int) -> tuple[int, dict]:
    with _lock:
        room = get_player_room(pid)
        if not room:
            return ERR_ROOM_LOAD, {}
        return 0, _build_room_load_data(room)


def room_chat(pid: int) -> tuple[int, dict]:
    with _lock:
        room = get_player_room(pid)
        if not room:
            return ERR_ROOM_LOAD, {}
        members = list(room.members.values())
        return 0, {
            "st_player_ids": [m.player_id for m in members],
            "names": [m.name for m in members],
            "rating_ids": [m.rating_id for m in members],
            "honor_item_ids": [m.honor_item_id for m in members],
        }


def room_invite(host_id: int, invitee_id: int) -> tuple[int, dict]:
    host_id, invitee_id = int(host_id), int(invitee_id)
    with _lock:
        room = get_player_room(host_id)
        if not room:
            return ERR_ROOM_LOAD, {}
        if mp_db.is_blocked(host_id, invitee_id):
            return ERR_PARTY_BLOCKED, {}
        st = _load_player_state(host_id)
        ROOM_INVITES[(host_id, invitee_id)] = room.room_key
        return 0, {
            "state_code": 0,
            "st_player_id": host_id,
            "battle_map_id": room.battle_map_id,
            "team_type": room.team_type,
            "player_name": st.get("name", f"SOLDIER_{host_id}"),
        }


def _join_room_by_key_locked(pid: int, room_key: str) -> tuple[int, list[dict]]:
    pid = int(pid)
    key = (room_key or "").strip()
    room = ROOMS.get(key)
    if not room:
        # Case-insensitive fallback
        for k, r in ROOMS.items():
            if k.lower() == key.lower():
                room = r
                break
    if not room:
        return ERR_ROOM_LOAD, []
    if not room.is_open and pid != room.host_id:
        return ERR_ROOM_JOIN, []
    if mp_db.is_blocked(room.host_id, pid):
        return ERR_ROOM_JOIN, []

    notifs: list[dict] = []
    if get_party(pid):
        notifs.extend(_remove_from_party_locked(pid))
    existing = get_player_room(pid)
    if existing and existing.room_key != room.room_key:
        notifs.extend(_leave_room_locked(pid))

    if pid not in room.members:
        ptype, tnum = _next_free_team_slot(room)
        st = _load_player_state(pid)
        summ = mp_db.get_player_summary(pid) or {}
        m = RoomMember(
            player_id=pid,
            name=st.get("name", f"SOLDIER_{pid}"),
            player_type=ptype,
            team_number=tnum,
            rating_id=int(summ.get("rating_id", 1)),
            honor_item_id=int(st.get("honor_item_id", 0) or 0),
            is_host=(pid == room.host_id),
            is_registered=False,
        )
        room.members[pid] = m
        PLAYER_ROOM[pid] = room.room_key

        hashes = _compute_room_hashes(room)
        others = [mid for mid in room.members if mid != pid]
        if others:
            notifs.append({
                "recipients": others,
                "path": "notification/room/join",
                "payload": {
                    "state_code": 0,
                    "st_player_id": m.player_id,
                    "name": m.name,
                    "player_type": m.player_type,
                    "team_number": m.team_number,
                    "rating_id": m.rating_id,
                    "honor_item_id": m.honor_item_id,
                    "is_host": m.is_host,
                    "hashes": hashes,
                },
            })
    return 0, notifs


def room_join(pid: int, room_key: str) -> tuple[int, list[dict]]:
    with _lock:
        return _join_room_by_key_locked(pid, room_key)


def room_accept(invitee_id: int, inviter_id: int) -> tuple[int, list[dict]]:
    invitee_id, inviter_id = int(invitee_id), int(inviter_id)
    with _lock:
        key = ROOM_INVITES.pop((inviter_id, invitee_id), None)
        if not key:
            # Fallback: look up inviter's current room
            r = get_player_room(inviter_id)
            key = r.room_key if r else ""
        if not key:
            return ERR_ROOM_LOAD, []
        return _join_room_by_key_locked(invitee_id, key)


def room_reject(invitee_id: int, inviter_id: int) -> dict:
    invitee_id, inviter_id = int(invitee_id), int(inviter_id)
    with _lock:
        ROOM_INVITES.pop((inviter_id, invitee_id), None)
        return {"state_code": 0, "st_player_id": invitee_id}


def room_move(actor_id: int, moved_id: int, player_type: int, team_number: int) -> tuple[int, list[dict]]:
    actor_id, moved_id = int(actor_id), int(moved_id)
    player_type, team_number = int(player_type), int(team_number)
    with _lock:
        room = get_player_room(actor_id)
        if not room or moved_id not in room.members:
            return ERR_ROOM_LOAD, []
        if actor_id != room.host_id and actor_id != moved_id:
            return ERR_ROOM_MOVE_MEMBER, []
        if player_type == 2 and not room.is_changeable_onlooker and actor_id != room.host_id:
            return ERR_ROOM_MOVE_ONLOOKER, []
        m = room.members[moved_id]
        m.player_type = player_type
        m.team_number = team_number
        hashes = _compute_room_hashes(room)
        return 0, [{
            "recipients": list(room.members.keys()),
            "path": "notification/room/move",
            "payload": {
                "state_code": 0,
                "st_player_id": moved_id,
                "player_type": player_type,
                "team_number": team_number,
                "hashes": hashes,
            },
        }]


def room_distribute(host_id: int) -> tuple[int, list[dict]]:
    host_id = int(host_id)
    with _lock:
        room = get_player_room(host_id)
        if not room or room.host_id != host_id:
            return ERR_ROOM_LOAD, []
        changed: list[RoomMember] = []
        for m in room.members.values():
            if m.player_type == 0:
                ptype, tnum = _next_free_team_slot(room)
                m.player_type = ptype
                m.team_number = tnum
                changed.append(m)
        hashes = _compute_room_hashes(room)
        return 0, [{
            "recipients": list(room.members.keys()),
            "path": "notification/room/distribute",
            "payload": {
                "state_code": 0,
                "st_player_ids": [m.player_id for m in changed],
                "player_types": [m.player_type for m in changed],
                "team_numbers": [m.team_number for m in changed],
                "hashes": hashes,
            },
        }]


def room_rename(host_id: int, team_number: int, team_name: str) -> tuple[int, list[dict]]:
    host_id, team_number = int(host_id), int(team_number)
    with _lock:
        room = get_player_room(host_id)
        if not room or room.host_id != host_id:
            return ERR_ROOM_LOAD, []
        room.team_names[team_number] = str(team_name)
        return 0, [{
            "recipients": list(room.members.keys()),
            "path": "notification/room/rename",
            "payload": {"state_code": 0, "team_number": team_number, "team_name": str(team_name)},
        }]


def room_kick(host_id: int, kicked_id: int) -> tuple[int, list[dict]]:
    host_id, kicked_id = int(host_id), int(kicked_id)
    with _lock:
        room = get_player_room(host_id)
        if not room or room.host_id != host_id or kicked_id not in room.members or kicked_id == host_id:
            return ERR_ROOM_LOAD, []
        room.members.pop(kicked_id, None)
        PLAYER_ROOM.pop(kicked_id, None)
        hashes = _compute_room_hashes(room)
        notifs = [{
            "recipients": [kicked_id],
            "path": "notification/room/kick",
            "payload": {"state_code": 0, "st_player_id": kicked_id},
        }]
        if room.members:
            notifs.append({
                "recipients": list(room.members.keys()),
                "path": "notification/room/leave",
                "payload": {"state_code": 0, "st_player_id": kicked_id, "hashes": hashes},
            })
        return 0, notifs


def room_open(host_id: int) -> tuple[int, dict]:
    with _lock:
        room = get_player_room(host_id)
        if not room or room.host_id != int(host_id):
            return ERR_ROOM_LOAD, {}
        room.is_open = True
        return 0, {"is_open": True}


def room_close(host_id: int) -> tuple[int, dict, list[dict]]:
    host_id = int(host_id)
    with _lock:
        room = get_player_room(host_id)
        if not room or room.host_id != host_id:
            return ERR_ROOM_LOAD, {}, []
        room.is_open = False
        others = [mid for mid in list(room.members.keys()) if mid != host_id]
        for mid in others:
            room.members.pop(mid, None)
            PLAYER_ROOM.pop(mid, None)
        notifs = []
        if others:
            notifs.append({
                "recipients": others,
                "path": "notification/room/close",
                "payload": {"state_code": 0, "st_player_id": host_id},
            })
        m = room.members[host_id]
        return 0, {
            "is_open": False,
            "st_player_ids": [m.player_id],
            "names": [m.name],
            "player_types": [m.player_type],
            "rating_ids": [m.rating_id],
            "team_numbers": [m.team_number],
            "is_hosts": [True],
        }, notifs


def _leave_room_locked(pid: int) -> list[dict]:
    pid = int(pid)
    room = get_player_room(pid)
    if not room:
        return []
    notifs: list[dict] = []
    if pid == room.host_id:
        # Host leaving dissolves the room and notifies all other members
        others = [mid for mid in list(room.members.keys()) if mid != pid]
        for mid in list(room.members.keys()):
            PLAYER_ROOM.pop(mid, None)
        ROOMS.pop(room.room_key, None)
        if others:
            notifs.append({
                "recipients": others,
                "path": "notification/room/close",
                "payload": {"state_code": 0, "st_player_id": pid},
            })
    else:
        room.members.pop(pid, None)
        PLAYER_ROOM.pop(pid, None)
        hashes = _compute_room_hashes(room)
        if room.members:
            notifs.append({
                "recipients": list(room.members.keys()),
                "path": "notification/room/leave",
                "payload": {"state_code": 0, "st_player_id": pid, "hashes": hashes},
            })
    return notifs


def room_leave(pid: int) -> list[dict]:
    with _lock:
        return _leave_room_locked(pid)


# =============================================================================
# 4. DISCONNECT CLEANUP
# =============================================================================

def on_player_disconnect(pid: int) -> list[dict]:
    """Clean up party, recruitment, and private room on last WebSocket close."""
    pid = int(pid)
    notifs: list[dict] = []
    with _lock:
        if pid in RECRUITS:
            RECRUITS.pop(pid, None)
        notifs.extend(_remove_from_party_locked(pid))
        notifs.extend(_leave_room_locked(pid))
    return notifs


# =============================================================================
# 5. LISTEN-SERVER HOST ELECTION FOR CROSS-PLAY
# =============================================================================

def _is_lan_ip(ip: str) -> bool:
    if not ip:
        return False
    if ip in ("127.0.0.1", "::1", "localhost", "0.0.0.0"):
        return False
    # Android emulator internal NAT IP is not directly reachable from outside QEMU
    if ip.startswith("10.0.2."):
        return False
    return True


def elect_listen_host(participant_ids: list[int], preferred_leader_id: int) -> tuple[int, str]:
    """Choose which player hosts the UE4 ListenServer (UDP 7777) and return (host_pid, host_ip).

    Preference order:
      1. Explicit `listen_host_ip` in server_config.json (if set) -> preferred_leader_id hosts.
      2. A participant with a directly reachable LAN IP (e.g., Quest 3 / phone on Wi-Fi: 192.168.x.x),
         since Android emulator (emulator-5558) NAT can connect OUT to any LAN IP directly.
      3. `preferred_leader_id` using `public_host` or detected local IP.
    """
    cfg = mp_db.get_server_config()
    forced_ip = (cfg.get("listen_host_ip") or "").strip()
    if forced_ip:
        return int(preferred_leader_id), forced_ip

    with _lock:
        # Check preferred leader first if it has a direct LAN IP
        ordered = [int(preferred_leader_id)] + [int(p) for p in participant_ids if int(p) != int(preferred_leader_id)]
        for pid in ordered:
            ip = (PEER_INFO.get(pid) or {}).get("remote_ip", "")
            if _is_lan_ip(ip):
                return pid, ip

        # Fallback: prefer non-emulator device (e.g. Quest 3) if known, else leader
        host_pid = int(preferred_leader_id)
        for pid in ordered:
            dev = ((PEER_INFO.get(pid) or {}).get("device_name") or "").lower()
            if dev and "sdk_gphone" not in dev and "emulator" not in dev:
                host_pid = pid
                break

    fallback_ip = (cfg.get("public_host") or "").strip() or "127.0.0.1"
    return host_pid, fallback_ip
