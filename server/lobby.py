"""Lobby endpoint handlers backed by the item catalog (server/data/catalog.json) and the
persistent player state (player_db).

Each handler receives the decoded request `data` dict and returns the response `data` dict;
ff7fs_server.py wraps it into the Ninja-encrypted {"path", "state_code", "data"} envelope.
Field names and shapes follow the recovered Lua consumers (see tools/packet_fields.py).
"""
import json
import os
import random
import time

import player_db

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(BASE_DIR)
CATALOG_PATH = os.environ.get("FF7FS_CATALOG_PATH") or os.path.join(PROJECT_ROOT, "build", "data", "catalog.json")

with open(CATALOG_PATH, "r", encoding="utf-8") as _f:
    CATALOG = json.load(_f)

# Seasons with a pass in the catalog: 1-4 for the 1.0.25 client, 1-5 ("FINAL SEASON") for 1.0.28
SEASON_IDS = sorted(int(s) for s in CATALOG["season_pass"])

FOREVER = 0  # end_secs == 0 -> item never expires (client: isExpired = end_sec > 0)

# UENUM wire values recovered from libUE4.so reflection data (tools/ue_enum_values.py)
AVATAR_PARTS = {0: "Mesh", 1: "Hair", 2: "Face", 3: "Upper", 4: "Lower", 5: "BackBling", 6: "HeadAttachment", 7: "FaceAttachment"}
AVATAR_PARTS_IDS = {v: k for k, v in AVATAR_PARTS.items()}
WEAPON_TYPES = {"AssaultRifle": 1, "LightMachineGun": 2, "SubmachineGun": 3, "SniperRifle": 4, "Shotgun": 5,
                "Handgun": 6, "Special": 7, "Sword": 11, "Rod": 12, "Fist": 13, "Shuriken": 14, "Spear": 15,
                "Dagger": 16, "Hammer": 17, "Card": 18, "Imitation": 21}
WEAPON_BASE_TYPES = {"Gun": 1, "Melee": 2, "Imitation": 3}

HANDLERS = {}


class LobbyError(Exception):
    """Raised by a handler to answer with a non-zero state_code: the client then reports the action
    as failed (PacketUtility.checkErrorStateCode) instead of waiting for data that cannot exist."""

    def __init__(self, state_code=900001):
        super().__init__(state_code)
        self.state_code = state_code


def route(path):
    def wrap(fn):
        HANDLERS[path] = fn
        return fn
    return wrap


def handle(path: str, req: dict):
    fn = HANDLERS.get(path)
    if fn is None:
        return None
    return fn(req if isinstance(req, dict) else {})


def resources() -> dict:
    """ResourcesModel fields (Gil, Shinra Credits, Private Match keys)."""
    state = player_db.load()
    return {"item_types": [8, 30, 13], "item_ids": [0, 0, 90001001], "quantities": [state["gil"], state["gems"], 99]}


def _avatar_arrays() -> dict:
    """Per-avatar arrays (avatar 1 = male, 2 = female) used by locker/garage/lobby."""
    state = player_db.load()
    avatars = [state["avatars"]["1"], state["avatars"]["2"]]
    return {
        "avatar_ids": [1, 2],
        "sexes_of_character": [1, 2],
        "is_updated_characters": [True, True],
        "head_item_ids": [a["head"] for a in avatars],
        "hair_item_ids": [a["hair"] for a in avatars],
        "face_item_ids": [a["face"] for a in avatars],
        "body_item_ids": [a["body"] for a in avatars],
        "back_bling_item_ids": [a["back_bling"] for a in avatars],
        "facial_attachment_item_ids": [a["facial_attachment"] for a in avatars],
        "head_attachment_item_ids": [a["head_attachment"] for a in avatars],
        "eye_item_ids": [a["eye"] for a in avatars],
        "eyebrow_item_ids": [a["eyebrow"] for a in avatars],
        "mouth_item_ids": [a["mouth"] for a in avatars],
        "nose_item_ids": [a["nose"] for a in avatars],
        "contour_ids": [a["contour"] for a in avatars],
        "hair_color_ids": [_valid_color(a["hair_color"], COLOR_HAIR) for a in avatars],
        "left_eye_color_ids": [_valid_color(a["left_eye_color"], COLOR_EYES) for a in avatars],
        "right_eye_color_ids": [_valid_color(a["right_eye_color"], COLOR_EYES) for a in avatars],
        "skin_color_ids": [_valid_color(a["skin_color"], COLOR_SKIN) for a in avatars],
        "voice_preset_ids": [a["voice_preset"] for a in avatars],
        "dive_effect_item_ids": [a["dive_effect"] for a in avatars],
        "kill_effect_item_ids": [a["kill_effect"] for a in avatars],
    }


def current_avatar_fields() -> dict:
    a = player_db.current_avatar()
    return {
        "sex": a["sex"], "sex_of_character": a["sex"], "avatar_id": player_db.load()["current_avatar_id"],
        "head_item_id": a["head"], "hair_item_id": a["hair"], "face_item_id": a["face"], "body_item_id": a["body"],
        "back_bling_item_id": a["back_bling"], "facial_attachment_item_id": a["facial_attachment"],
        "head_attachment_item_id": a["head_attachment"], "eye_item_id": a["eye"], "eyebrow_item_id": a["eyebrow"],
        "mouth_item_id": a["mouth"], "nose_item_id": a["nose"], "contour_id": a["contour"],
        "hair_color_id": _valid_color(a["hair_color"], COLOR_HAIR),
        "left_eye_color_id": _valid_color(a["left_eye_color"], COLOR_EYES),
        "right_eye_color_id": _valid_color(a["right_eye_color"], COLOR_EYES),
        "skin_color_id": _valid_color(a["skin_color"], COLOR_SKIN),
        "voice_preset_id": a["voice_preset"], "dive_effect_item_id": a["dive_effect"],
        "kill_effect_item_id": a["kill_effect"],
    }


def _initial_avatar_fields() -> dict:
    m, f = player_db.STARTER[1], player_db.STARTER[2]
    return {
        "initial_male_head_item_id": m["head"], "initial_male_hair_item_id": m["hair"], "initial_male_body_item_id": m["body"],
        "initial_female_head_item_id": f["head"], "initial_female_hair_item_id": f["hair"], "initial_female_body_item_id": f["body"],
    }


def _owned_list(ids, **extra_arrays) -> dict:
    """Common per-item arrays for "my items" lists (all owned forever, nothing new)."""
    n = len(ids)
    out = {"item_ids": list(ids), "created_ats": [0] * n, "end_secs": [FOREVER] * n, "new_arrivals": [False] * n}
    for key, value in extra_arrays.items():
        out[key] = [value] * n
    return out


# =============================================================================
# Progression ownership & anti-duplicate Secret Box cosmetic pool
# (_dev-max.json uses unlock_all=True; _new-game.json uses unlock_all=False)
# =============================================================================

DUMMY_AVATAR_IDS = {72001009}  # ♂ Head (Dummy) — never shown or dropped
STARTER_EMOTE_IDS = {96100001, 96100003, 96100005, 96100027, 96300001}
MYTHIC_R4_SUBWEIGHT = 0.15     # Relative sub-weight inside R4 for Summon skins & Dive/Kill effects

_VALID_HONOR_IDS = frozenset(CATALOG["honors"])
_PROGRESSION_CACHE = None


def _progression_pools() -> dict:
    """Lazily build and cache starter, Season Pass, gameplay-honor, and Secret Box cosmetic pools."""
    global _PROGRESSION_CACHE
    if _PROGRESSION_CACHE is not None:
        return _PROGRESSION_CACHE

    skinnable_weapons = [
        w for w in _weapons()
        if w["type"] not in ("Special", "Imitation")
        and w.get("skinnable", True)
        and w["series"] not in NON_SKINNABLE_WEAPON_SERIES
    ]

    starter = set()
    # Character creation heads (12) + hairs (23) + recruit training outfits (2)
    for a in CATALOG["avatar"]:
        if a["id"] in DUMMY_AVATAR_IDS:
            continue
        if a["parts"] in ("Mesh", "Hair"):
            starter.add(a["id"])
    starter.update({player_db.STARTER[1]["body"], player_db.STARTER[2]["body"]})
    # Default skins for all 20 skinnable weapons + 5 vehicles + default Bahamut + starter pennant + Sortie BGM + starter emotes
    starter.update(w["default_skin"] for w in skinnable_weapons)
    starter.update(v["skins"][0] for v in CATALOG["vehicles"] if v.get("skins"))
    starter.add(555010004)  # Bahamut (FF7R)
    starter.add(92200001)   # Starter pennant
    starter.add(101100000)  # Sortie (Home BGM)
    starter.update(STARTER_EMOTE_IDS)

    season_pass_items = set()
    for rows in CATALOG["season_pass"].values():
        for row in rows:
            for it in row.get("items", []):
                iid = int(it["id"])
                if iid not in DUMMY_AVATAR_IDS:
                    season_pass_items.add(iid)

    gameplay_honors = {
        171101001, 171102008, 171102009, 171102033, 171102010, 171102011,
        171102025, 171102026, 171102006, 171102007, 171102014, 171102015,
        171102016, 171102048, 171102049, 171102050, 171102051, 171102052,
        171102053, 171102059, 171102060, 171102028, 171102029, 171102030,
        171102056,
        *MASTER_TITLES.values(),
    }

    all_collectibles = set()
    all_collectibles.update(a["id"] for a in CATALOG["avatar"] if a["id"] not in DUMMY_AVATAR_IDS)
    for w in skinnable_weapons:
        all_collectibles.update(w["skins"])
    for v in CATALOG["vehicles"]:
        all_collectibles.update(v["skins"])
    all_collectibles.update(CATALOG["emotes"])
    all_collectibles.update(CATALOG["pennants"])
    all_collectibles.update(CATALOG["bgms"])
    all_collectibles.update(CATALOG["honors"])
    all_collectibles.update(c["id"] for c in CATALOG["chocobo_avatar"])
    all_collectibles.update(e["id"] for e in CATALOG["effects"])
    all_collectibles.update(s["id"] for s in CATALOG["summon_skins"])

    excluded = starter | season_pass_items | gameplay_honors | DUMMY_AVATAR_IDS
    orphan_pool = sorted(all_collectibles - excluded)

    rarity_map = CATALOG.get("rarity", {})
    by_rarity = {1: [], 2: [], 3: [], 4: []}
    for iid in orphan_pool:
        r = int(rarity_map.get(str(iid), 2))
        if r not in by_rarity:
            r = 2
        by_rarity[r].append(iid)

    mythic_r4 = {555010005, 555010006} | {e["id"] for e in CATALOG["effects"]}

    _PROGRESSION_CACHE = {
        "starter": frozenset(starter),
        "shop_and_box_items": frozenset(orphan_pool),
        "season_pass": frozenset(season_pass_items),
        "gameplay_honors": frozenset(gameplay_honors),
        "orphan_by_rarity": {r: tuple(ids) for r, ids in by_rarity.items()},
        "mythic_r4": frozenset(mythic_r4),
    }
    return _PROGRESSION_CACHE


def _is_unlock_all() -> bool:
    return bool(player_db.load().get("unlock_all", False))


def _owned_items_set():
    """Return None when unlock_all=True, or the full set of owned non-cumulative item_ids.

    Anti-gacha progression (unlock_all=False): every player starts with all Starter, Shop,
    and Loot Box / Shinra Pack cosmetics already unlocked (zero gambling/draws). Only
    Season Pass track rewards (Seasons 1-5) and gameplay achievement Honors remain locked
    to be earned naturally by playing matches and leveling up seasons.
    """
    state = player_db.load()
    if state.get("unlock_all", False):
        return None
    pools = _progression_pools()
    owned = set(pools["starter"]) | pools["shop_and_box_items"]
    owned.update(int(i) for i in state.get("owned_items", []))
    owned.update(int(i) for i in state.get("unlocked_honors", []))
    return owned


def _filter_owned(ids, always_keep=()) -> list:
    owned = _owned_items_set()
    if owned is None:
        return [i for i in ids if i not in DUMMY_AVATAR_IDS]
    keep = owned | {int(k) for k in always_keep if k}
    return [i for i in ids if i in keep and i not in DUMMY_AVATAR_IDS]


def _grant_item(state: dict, item_id: int) -> bool:
    """Grant a non-cumulative item to state['owned_items'] (and unlocked_honors if it is a title)."""
    item_id = int(item_id)
    if item_id <= 0 or item_id in DUMMY_AVATAR_IDS:
        return False
    owned_list = state.setdefault("owned_items", [])
    added = False
    if item_id not in owned_list:
        owned_list.append(item_id)
        added = True
    if item_id in _VALID_HONOR_IDS:
        unlocked = state.setdefault("unlocked_honors", [])
        if item_id not in unlocked:
            unlocked.append(item_id)
            state.setdefault("honor_timestamps", {})[str(item_id)] = int(time.time())
            added = True
    return added


def _grant_season_pass_items_up_to(state: dict, sid: int, max_level: int) -> list:
    """Grant all Season Pass rewards for `sid` with level <= max_level; return newly granted item dicts."""
    newly = []
    for row in CATALOG["season_pass"].get(str(sid), []):
        if int(row["level"]) <= int(max_level):
            for it in row.get("items", []):
                iid = int(it["id"])
                if _grant_item(state, iid):
                    newly.append({"item_id": iid, "item_type": int(it["type"]), "level": int(row["level"])})
    return newly


def _roll_secret_box_cosmetic(state: dict, box_id: int):
    """Roll 1 anti-duplicate non-cumulative shop/gacha/event item weighted by box tier & rarity.

    Returns (item_id, item_type) after persisting it via _grant_item, or None if 100% collected.
    """
    pools = _progression_pools()
    owned = set(pools["starter"])
    owned.update(int(i) for i in state.get("owned_items", []))
    owned.update(int(i) for i in state.get("unlocked_honors", []))

    rem = {
        r: [iid for iid in pools["orphan_by_rarity"][r] if iid not in owned]
        for r in (1, 2, 3, 4)
    }
    if not any(rem.values()):
        return None

    weights = SECRET_BOX_RARITY_WEIGHTS.get(box_id, SECRET_BOX_RARITY_WEIGHTS[SECRET_BOX_DEFAULT_ID])
    rarities = [r for r, _ in weights]
    r_weights = [w for _, w in weights]
    target_r = random.choices(rarities, weights=r_weights, k=1)[0]

    chosen_r = None
    if rem[target_r]:
        chosen_r = target_r
    else:
        # Promote upward first so completing lower tiers rewards higher rarities; fall back downward if needed
        for cand_r in list(range(target_r + 1, 5)) + list(range(target_r - 1, 0, -1)):
            if rem[cand_r]:
                chosen_r = cand_r
                break
    if chosen_r is None:
        return None

    candidates = rem[chosen_r]
    if chosen_r == 4:
        mythic = pools["mythic_r4"]
        c_weights = [MYTHIC_R4_SUBWEIGHT if iid in mythic else 1.0 for iid in candidates]
        chosen_id = random.choices(candidates, weights=c_weights, k=1)[0]
    else:
        chosen_id = random.choice(candidates)

    _grant_item(state, chosen_id)
    item_type = int(CATALOG["item_type"].get(str(chosen_id), 10))
    return chosen_id, item_type


# =============================================================================
# Locker (Barracks > Locker): skins, effects, emotes, voices
# =============================================================================

# Skin effects (DT_EffectItemMaster) unlock only with their body skin (male + female versions)
EFFECT_SKINS = {
    97400001: (75401005, 75402005), 97400002: (75401005, 75402005),  # Sephiroth (FF7R)
    97400003: (75401071, 75402071), 97400004: (75401071, 75402071),  # Awakened Chaos
    97400005: (75401084, 75402084), 97400006: (75401084, 75402084),  # Weiss Empowered
}


@route("/locker/load")
def locker_load(req):
    effect_type = {e["id"]: (1 if e["type"] == "Dive" else 2) for e in CATALOG["effects"]}
    effects = [(eid, skin) for eid, skins in EFFECT_SKINS.items() if eid in effect_type for skin in skins]
    owned = _owned_items_set()
    avail_effects = (
        [True] * len(effects) if owned is None
        else [(eid in owned or skin in owned) for eid, skin in effects]
    )
    data = {
        "categories": [1, 2, 3, 4],
        "category_new_arrivals": [False] * 4,
        "parts_types": list(AVATAR_PARTS_IDS[p] for p in ("Upper", "Hair", "HeadAttachment", "FaceAttachment", "BackBling")),
        "parts_type_new_arrivals": [False] * 5,
        "item_ids_for_version_change": [], "new_arrivals_for_version_change": [],
        "is_acquired_base_item": [], "end_secs_for_version_change": [],
        "effect_item_ids": [eid for eid, _ in effects],
        "effect_types": [effect_type[eid] for eid, _ in effects],
        "required_item_ids": [skin for _, skin in effects],
        "new_arrivals_for_effect": [False] * len(effects),
        "overlapped_skin_item_ids": [0] * len(effects),
        "overlapped_counts": [0] * len(effects),
        "is_available_effects": avail_effects,
        # Emotes (LockerEmoteModel) and voices (LockerVoiceModel)
        "types_of_emote_preset": EMOTE_TYPES,
        "slots_of_emote_preset": emote_slots(0)[0],
        "item_ids_of_emote_preset": emote_slots(0)[1],
        "is_unavailable_voice_item": [],
        "price_to_voice_item": 0,
        "item_types_of_item": [8, 30, 13], "item_ids_of_item": [0, 0, 90001001],
        "quantities_of_item": resources()["quantities"],
    }
    data.update(_voice_fields())
    data.update(_avatar_arrays())
    data.update(current_avatar_fields())
    data.update(_initial_avatar_fields())
    return data


def _voice_preset(preset_id):
    return next((v for v in CATALOG["voice_presets"] if v["id"] == preset_id), CATALOG["voice_presets"][0])


def _equipped_voice_item(preset, voice_type):
    saved = player_db.load()["voice_items"].get(f"{preset['id']}:{voice_type}")
    lines = preset["types"].get(str(voice_type), [0])
    return saved if saved in lines else lines[0]


def _voice_fields() -> dict:
    presets = CATALOG["voice_presets"]
    pairs = [(p, int(t)) for p in presets for t in p["types"]]
    return {
        "preset_ids_of_voice_preset_master": [p["id"] for p in presets],
        "sexes_of_voice_preset_master": [p["sex"] for p in presets],
        "currency_item_ids": [p["currency_item_id"] for p in presets],
        "currency_quantities": [p["currency_quantity"] for p in presets],
        "is_unavailable_voice_preset": [False] * len(presets),
        "preset_ids_of_voice_type_preset": [p["id"] for p, _ in pairs],
        "types_of_voice_type_preset": [t for _, t in pairs],
        "item_ids_of_voice_type_preset": [_equipped_voice_item(p, t) for p, t in pairs],
        "initial_item_ids_of_voice_item_master": [p["types"][str(t)][0] for p, t in pairs],
    }


@route("/voice/load")
def voice_load(req):
    preset = _voice_preset(req.get("preset_id", player_db.current_avatar()["voice_preset"]))
    voice_type = req.get("type", 1)
    lines = preset["types"].get(str(voice_type), [])
    return {"preset_id": preset["id"], "type": voice_type, "item_ids": lines,
            "is_unavailable_voice_item": [False] * len(lines)}


@route("/voice/save")
def voice_save(req):
    preset = _voice_preset(req.get("preset_id"))
    voice_type = req.get("type", 1)
    if req.get("item_id") in preset["types"].get(str(voice_type), []):
        player_db.load()["voice_items"][f"{preset['id']}:{voice_type}"] = req["item_id"]
        player_db.save()
    return {"preset_id": preset["id"], "type": voice_type, "item_id": _equipped_voice_item(preset, voice_type)}


@route("/voice/switch")
def voice_switch(req):
    preset = _voice_preset(req.get("preset_id"))
    avatar = player_db.load()["avatars"][str(preset["sex"])]
    avatar["voice_preset"] = preset["id"]
    player_db.save()
    return {"sex": preset["sex"], "preset_id": preset["id"]}


@route("/avatar/load")
def avatar_load(req):
    parts_type = req.get("parts_type", AVATAR_PARTS_IDS["Upper"])
    parts = AVATAR_PARTS.get(parts_type, "Upper")
    av = player_db.current_avatar()
    sex = av["sex"]
    part_key = {"Mesh": "head", "Hair": "hair", "Upper": "body", "BackBling": "back_bling",
                "HeadAttachment": "head_attachment", "FaceAttachment": "facial_attachment"}.get(parts)
    equipped_id = av.get(part_key, 0) if part_key else 0
    raw_ids = [a["id"] for a in CATALOG["avatar"] if a["parts"] == parts and a["sex"] in (sex, 0, 3)]
    ids = _filter_owned(raw_ids, always_keep={equipped_id} if equipped_id else ())
    data = {"parts_type": parts_type}
    data.update(_owned_list(ids, source_ids=0, source_types=0, source_image_ids=0,
                            max_overlapped_counts=0, current_overlapped_counts=0))
    return data


@route("/avatar/save")
def avatar_save(req):
    state = player_db.load()
    avatar = player_db.current_avatar()
    for key, field in (("hair", "hair_item_id"), ("body", "body_item_id"), ("back_bling", "back_bling_item_id"),
                       ("head_attachment", "head_attachment_item_id"), ("facial_attachment", "facial_attachment_item_id"),
                       ("dive_effect", "dive_effect_item_id"), ("kill_effect", "kill_effect_item_id")):
        if field in req:
            avatar[key] = req[field]
    player_db.save()
    data = current_avatar_fields()
    data["avatar_id"] = state["current_avatar_id"]
    return data


@route("/appearance/switch")
def appearance_switch(req):
    state = player_db.load()
    state["current_avatar_id"] = 2 if state["current_avatar_id"] == 1 else 1
    player_db.save()
    data = current_avatar_fields()
    data.update(_avatar_arrays())
    return data


FACIAL_PARTS = {"Face": 0, "Eyebrows": 1, "Eyes": 2, "Nose": 3, "Mouth": 4}  # EFacialParts
COLOR_EYES, COLOR_HAIR, COLOR_SKIN = 1, 2, 3  # Define.CharacterPartsColorType
AVATAR_PARTS_SEX_UNISEX = 3  # Define.AvatarPartsSexType (catalog uses 0 for unisex)
INITIAL_FACIAL_PRESETS = {1: 0, 2: 1}  # FacialPresetItemMaster "男性標準" / "女性標準"


def _facial_colors(part):
    return [c["id"] for c in CATALOG["facial_colors"] if c["part"] == part]


def _valid_color(color_id, part):
    """Saved ids outside the part's range (old saves used 1 everywhere) fall back to its first color;
    the customization screen looks every color up in its part's list."""
    ids = _facial_colors(part)
    return color_id if color_id in ids else ids[0]


# Hair and colors each "Base Appearance" preset applies. These were server data; they were read off
# the preset thumbnails (T_FacialPreset_<n>): hair by matching the hair icons (T_FacialItem_<id>),
# colors by tone (hair: 1 brown, 3 grey, 4 blond, 5 ginger, 6 black; skin from lightest 33 / 28 / 34
# / 29 to darkest 35; eyes by their visible color).
#                preset: (hair item, hair color, eye color, skin color)
FACIAL_PRESET_LOOKS = {
    0: (78001001, 1, 14, 28), 2: (78001003, 4, 23, 34), 4: (78001008, 5, 26, 34),
    6: (78001010, 4, 20, 28), 8: (78001011, 6, 20, 35), 10: (78001004, 3, 15, 34),
    1: (78002001, 1, 15, 33), 3: (78002003, 1, 26, 33), 5: (78002006, 5, 25, 33),
    7: (78002005, 4, 27, 29), 9: (78002004, 1, 18, 33), 11: (78002011, 6, 20, 35),
}


def _initial_facial_preset(preset):
    """First choice of every part of a facial preset, plus the preset's hair and colors."""
    rows = [p for p in CATALOG["facial_presets"] if p["preset"] == preset]
    first = {}
    for p in rows:
        first.setdefault(p["parts"], p)
    sex = rows[0]["sex"]
    face = first["Face"]
    hair, hair_color, eye_color, skin_color = FACIAL_PRESET_LOOKS.get(
        preset, (player_db.STARTER[sex]["hair"], _facial_colors(COLOR_HAIR)[0], _facial_colors(COLOR_EYES)[0],
                 _facial_colors(COLOR_SKIN)[0]))
    return {
        "preset": preset, "sex": sex, "hair": hair, "face": face["item"],
        "eyebrow": first["Eyebrows"]["item"], "eye": first["Eyes"]["item"], "nose": first["Nose"]["item"],
        "mouth": first["Mouth"]["item"], "contour": (face["contours"] or [0])[0],
        "hair_color": hair_color, "eye_color": eye_color, "skin_color": skin_color,
    }


def _facial_preset_for_avatar(avatar: dict) -> int:
    """Resolve the facial preset id that owns this avatar's saved face/parts."""
    sex = avatar.get("sex", 1)
    presets = CATALOG["facial_presets"]
    for part_name, key in (("Face", "face"), ("Eyes", "eye"), ("Eyebrows", "eyebrow"),
                           ("Nose", "nose"), ("Mouth", "mouth")):
        item_id = avatar.get(key)
        if not item_id:
            continue
        for p in presets:
            if p["sex"] == sex and p["parts"] == part_name and p["item"] == item_id:
                return p["preset"]
    return INITIAL_FACIAL_PRESETS[sex]


@route("/appearance/load")
def appearance_load(req):
    """Character customization screen (Barracks > Locker > customize, CharacterCreatePage CUSTOM;
    CharacterCreate/CharacterCustomModel.lua PK_LOBBY_APPEARANCE_LOAD)."""
    state = player_db.load()
    avatars = [state["avatars"]["1"], state["avatars"]["2"]]
    resolved_presets = [_facial_preset_for_avatar(a) for a in avatars]
    cur_idx = 0 if player_db.current_avatar()["sex"] == 1 else 1

    # Ensure each avatar's facial parts exist inside its resolved preset so setCursor() never hits nil
    presets = CATALOG["facial_presets"]
    for idx, a in enumerate(avatars):
        pid = resolved_presets[idx]
        part_items = {}
        for p in presets:
            if p["preset"] == pid:
                part_items.setdefault(p["parts"], []).append(p["item"])
        for pname, akey in (("Face", "face"), ("Eyebrows", "eyebrow"), ("Eyes", "eye"),
                            ("Nose", "nose"), ("Mouth", "mouth")):
            valid = part_items.get(pname)
            if valid and a.get(akey) not in valid:
                a[akey] = valid[0]

    data = _avatar_arrays()
    data.update(current_avatar_fields())
    data.update({
        "preset_id": resolved_presets[cur_idx],
        "facial_preset_ids": resolved_presets,
        # the customization screen shows the starter outfit: an equipped full-body skin (e.g. the low
        # poly ones) covers head and hair and hid every change; saving keeps the equipped outfit
        "initial_body_item_ids": [player_db.STARTER[1]["body"], player_db.STARTER[2]["body"]],
        "hair_color_ids": [_valid_color(a["hair_color"], COLOR_HAIR) for a in avatars],
        "left_eye_color_ids": [_valid_color(a["left_eye_color"], COLOR_EYES) for a in avatars],
        "right_eye_color_ids": [_valid_color(a["right_eye_color"], COLOR_EYES) for a in avatars],
        "skin_color_ids": [_valid_color(a["skin_color"], COLOR_SKIN) for a in avatars],
    })

    face_contours = {p["item"]: p["contours"] for p in presets if p["parts"] == "Face" and p["contours"]}
    data["contour_ids"] = [a["contour"] if a["contour"] in face_contours.get(a["face"], [a["contour"]])
                           else face_contours[a["face"]][0] for a in avatars]
    data.update({
        "preset_ids_of_facial_preset_item_master": [p["preset"] for p in presets],
        "parts_types_of_facial_preset_item_master": [FACIAL_PARTS[p["parts"]] for p in presets],
        "item_ids_of_facial_preset_item_master": [p["item"] for p in presets],
        "parts_sexes_of_facial_preset_item_master": [p["sex"] for p in presets],
    })
    contours = [(p["item"], c) for p in presets if p["parts"] == "Face" for c in p["contours"]]
    data["face_item_ids_of_facial_preset_item_master"] = [face for face, _ in contours]
    data["contour_ids_of_facial_preset_item_master"] = [c for _, c in contours]

    # head/hair choices: every owned head (Mesh) and hair of the catalog (excluding Dummy head)
    heads_hairs = [a for a in CATALOG["avatar"] if a["parts"] in ("Mesh", "Hair") and a["id"] not in DUMMY_AVATAR_IDS]
    data["parts_types_of_avatar_item_master"] = [AVATAR_PARTS_IDS[a["parts"]] for a in heads_hairs]
    data["parts_sexes_of_avatar_item_master"] = [a["sex"] if a["sex"] in (1, 2) else AVATAR_PARTS_SEX_UNISEX
                                                 for a in heads_hairs]
    data["item_ids_of_avatar_item_master"] = [a["id"] for a in heads_hairs]

    colors = CATALOG["facial_colors"]
    data.update({
        "facial_color_ids": [c["id"] for c in colors],
        "parts_types_of_facial_color_master": [c["part"] for c in colors],
        "reds": [c["rgb"][0] for c in colors], "greens": [c["rgb"][1] for c in colors],
        "blues": [c["rgb"][2] for c in colors],
    })

    # voice items, aligned with the sex of their preset
    voice_rows = [(v["id"], v["sex"], item) for v in CATALOG["voice_presets"]
                  for items in v["types"].values() for item in items]
    data["preset_ids_of_voice_item_master"] = [preset for preset, _, _ in voice_rows]
    data["sexes_of_voice_preset_master"] = [sex for _, sex, _ in voice_rows]
    data["item_ids_of_voice_item_master"] = [item for _, _, item in voice_rows]

    initial = {sex: _initial_facial_preset(preset) for sex, preset in INITIAL_FACIAL_PRESETS.items()}
    data.update({
        "initial_preset_ids_of_facial_preset_item_master": [initial[1]["preset"], initial[2]["preset"]],
        "initial_head_item_ids": [player_db.STARTER[1]["head"], player_db.STARTER[2]["head"]],
        "initial_hair_item_ids": [player_db.STARTER[1]["hair"], player_db.STARTER[2]["hair"]],
        "initial_face_item_ids": [initial[s]["face"] for s in (1, 2)],
        "initial_eyebrow_item_ids": [initial[s]["eyebrow"] for s in (1, 2)],
        "initial_eye_item_ids": [initial[s]["eye"] for s in (1, 2)],
        "initial_nose_item_ids": [initial[s]["nose"] for s in (1, 2)],
        "initial_mouth_item_ids": [initial[s]["mouth"] for s in (1, 2)],
        "initial_contour_ids": [initial[s]["contour"] for s in (1, 2)],
        "initial_hair_color_ids": [initial[s]["hair_color"] for s in (1, 2)],
        "initial_eye_color_ids": [initial[s]["eye_color"] for s in (1, 2)],
        "initial_skin_color_ids": [initial[s]["skin_color"] for s in (1, 2)],
        "initial_preset_ids_of_voice_preset_master": [
            next(v["id"] for v in CATALOG["voice_presets"] if v["sex"] == s and v["default"]) for s in (1, 2)],
    })
    defaults = [_initial_facial_preset(preset) for preset in sorted({p["preset"] for p in presets})]
    data.update({
        "preset_ids_of_initial_facial_preset_item_master": [d["preset"] for d in defaults],
        "hair_item_ids_of_initial_facial_preset_item_master": [d["hair"] for d in defaults],
        "face_item_ids_of_initial_facial_preset_item_master": [d["face"] for d in defaults],
        "eyebrow_item_ids_of_initial_facial_preset_item_master": [d["eyebrow"] for d in defaults],
        "eye_item_ids_of_initial_facial_preset_item_master": [d["eye"] for d in defaults],
        "nose_item_ids_of_initial_facial_preset_item_master": [d["nose"] for d in defaults],
        "mouth_item_ids_of_initial_facial_preset_item_master": [d["mouth"] for d in defaults],
        "contour_ids_of_initial_facial_preset_item_master": [d["contour"] for d in defaults],
        "hair_color_ids_of_initial_facial_preset_item_master": [d["hair_color"] for d in defaults],
        "eye_color_ids_of_initial_facial_preset_item_master": [d["eye_color"] for d in defaults],
        "skin_color_ids_of_initial_facial_preset_item_master": [d["skin_color"] for d in defaults],
    })
    return data


@route("/appearance/save")
def appearance_save(req):
    state = player_db.load()
    sex = req.get("sex", player_db.current_avatar()["sex"])
    if sex in (1, 2):
        state["current_avatar_id"] = sex
    avatar = player_db.current_avatar()
    for key, field in (("face", "face_item_id"), ("eyebrow", "eyebrow_item_id"), ("eye", "eye_item_id"),
                       ("nose", "nose_item_id"), ("mouth", "mouth_item_id"), ("voice_preset", "voice_preset_id"),
                       ("hair_color", "hair_color_id"), ("left_eye_color", "left_eye_color_id"),
                       ("right_eye_color", "right_eye_color_id"), ("skin_color", "skin_color_id"),
                       ("contour", "contour_id"), ("head", "head_item_id"), ("hair", "hair_item_id"),
                       ("body", "body_item_id")):
        if field in req:
            avatar[key] = req[field]
    player_db.save()
    data = current_avatar_fields()
    data.update(_avatar_arrays())
    return data


# Define.LockerEmoteType -> emote item id prefixes (gestures 9610/9620, poses 9630, victory holograms 9640)
EMOTE_TYPE_PREFIXES = {0: ("9610", "9620"), 1: ("9610", "9620"), 2: ("9630",), 3: ("9630",), 4: ("9640",)}
EMOTE_TYPES = [1, 0, 2, 3, 4]


def _emotes_of_type(emote_type):
    prefixes = EMOTE_TYPE_PREFIXES.get(emote_type, ())
    raw = [e for e in CATALOG["emotes"] if str(e)[:4] in prefixes]
    return _filter_owned(raw)


EMOTE_RING_SLOTS = 8  # LockerEmoteRingPanelView.EMOTE_AMOUNT (home and battle rings)
EMOTE_RING_TYPES = (0, 1)  # Define.LockerEmoteType HOME, BATTLE; START/WIN/RESULT use slot 1 only


def _ensure_default_emotes(emote_type):
    """Once per emote type, a type with nothing equipped gets the first catalog emotes, so the emote
    rings never open empty (a fresh save has none); Locker changes, including emptying a ring, stick."""
    state = player_db.load()
    if emote_type in state["emote_types_defaulted"]:
        return
    prefix = f"{emote_type}:"
    if not any(k.startswith(prefix) for k in state["emote_slots"]):
        count = EMOTE_RING_SLOTS if emote_type in EMOTE_RING_TYPES else 1
        for slot, item_id in enumerate(_emotes_of_type(emote_type)[:count], start=1):
            state["emote_slots"][f"{prefix}{slot}"] = item_id
    state["emote_types_defaulted"].append(emote_type)
    player_db.save()


def emote_slots(emote_type):
    """Equipped (slots, item_ids) for one emote type, ordered by slot."""
    _ensure_default_emotes(emote_type)
    prefix = f"{emote_type}:"
    slots = sorted((int(k[len(prefix):]), v) for k, v in player_db.load()["emote_slots"].items() if k.startswith(prefix))
    return [s for s, _ in slots], [i for _, i in slots]


@route("/emote/load")
def emote_load(req):
    emote_type = req.get("type", 1)
    slots, item_ids = emote_slots(emote_type)
    emotes = _emotes_of_type(emote_type)
    return {
        "type": emote_type,
        "slots": slots,
        "item_ids": item_ids,
        "item_ids_of_emote_item_master": emotes,
        "created_ats": [0] * len(emotes),
        "end_secs": [FOREVER] * len(emotes),
        "new_arrivals": [False] * len(emotes),
    }


@route("/emote/save")
def emote_save(req):
    emote_type, slot, item = req.get("type", 1), req.get("slot"), req.get("item_id", 0)
    if slot is not None:
        key = f"{emote_type}:{slot}"
        if item:
            player_db.load()["emote_slots"][key] = item
        else:
            player_db.load()["emote_slots"].pop(key, None)
        player_db.save()
    slots, item_ids = emote_slots(emote_type)
    return {"type": emote_type, "slots": slots, "item_ids": item_ids}


# =============================================================================
# Style Mastery (bangles): every ability/skill unlocked, mastery at max level
# =============================================================================

SKILL_BOOKS = {b: 161301000 + b for b in range(1, 9)}  # Skill Book (Warrior..Trickster), bangle id order
MASTER_TITLES = {1: 171102001, 2: 171102002, 3: 171102005, 4: 171102003, 5: 171102085, 6: 171102004,
                 7: 171102132, 8: 171102203}


def _bangle(bangle_id):
    return next((b for b in CATALOG["bangles"] if b["id"] == bangle_id), CATALOG["bangles"][0])


def _bangle_preset(bangle):
    saved = player_db.load()["bangles"].get(str(bangle["id"]), {})
    ability = saved.get("ability_id", bangle["abilities"][0])
    skill = saved.get("skill_id", bangle["skills"][0])
    if ability not in bangle["abilities"]:
        ability = bangle["abilities"][0]
    if skill not in bangle["skills"]:
        skill = bangle["skills"][0]
    return ability, skill


@route("/bangle/load")
def bangle_load(req):
    ids = [b["id"] for b in CATALOG["bangles"]]
    return {"item_ids": [], "item_types": [], "quantities": [], "bangle_ids": ids, "releasables": [False] * len(ids)}


@route("/bangle/find")
def bangle_find(req):
    bangle = _bangle(req.get("bangle_id", 1))
    ability, skill = _bangle_preset(bangle)
    n_ab, n_sk = len(bangle["abilities"]), len(bangle["skills"])
    max_level = player_db.MAX_BANGLE_LEVEL
    bm = _bangle_mastery_state(bangle["id"])
    cur_level = bm["level"]
    cur_exp = bm["exp"]
    # Rewards: the style's Skill Book every 5 levels, its "Master <style>" title at the cap
    reward_levels = list(range(5, max_level, 5)) + [max_level]
    reward_types = [21] * (len(reward_levels) - 1) + [28]
    reward_items = [SKILL_BOOKS[bangle["id"]]] * (len(reward_levels) - 1) + [MASTER_TITLES[bangle["id"]]]
    return {
        "bangle_id": bangle["id"],
        "bangle_feature": bangle["feature"],
        "ability_ids": bangle["abilities"],
        "is_available_abilities": [True] * n_ab,
        "item_ids_of_bangle_mastery_ability_master": [0] * n_ab,
        "quantities_of_bangle_mastery_ability_master": [0] * n_ab,
        "preset_ability_id": ability,
        "skill_ids": bangle["skills"],
        "is_available_skills": [True] * n_sk,
        "item_ids_of_bangle_mastery_skill_master": [0] * n_sk,
        "quantities_of_bangle_mastery_skill_master": [0] * n_sk,
        "preset_skill_id": skill,
        "level": cur_level,
        "max_level": max_level,
        "min_exp": 1000 * (cur_level - 1),
        "max_exp": 1000 * min(cur_level, max_level),
        "exp": cur_exp,
        "levels": reward_levels,
        "item_types": reward_types,
        "item_ids": reward_items,
        "quantities": [1] * len(reward_levels),
    }


@route("/bangle/save")
def bangle_save(req):
    bangle = _bangle(req.get("bangle_id", 1))
    entry = player_db.load()["bangles"].setdefault(str(bangle["id"]), {})
    if req.get("ability_id") in bangle["abilities"]:
        entry["ability_id"] = req["ability_id"]
    if req.get("skill_id") in bangle["skills"]:
        entry["skill_id"] = req["skill_id"]
    player_db.save()
    ability, skill = _bangle_preset(bangle)
    return {"bangle_id": bangle["id"], "ability_id": ability, "skill_id": skill}


# =============================================================================
# Barracks top (garage/load), Armory (weapon skins)
# =============================================================================

def _weapons():
    """One entry per weapon series (tiers of the same series share skins)."""
    seen, out = set(), []
    for w in CATALOG["weapons"]:
        if w["series"] not in seen:
            seen.add(w["series"])
            out.append(w)
    return out


def _weapon(item_id):
    return next((w for w in CATALOG["weapons"] if w["id"] == item_id), None)


def _equipped_weapon_skin(weapon):
    skin = player_db.load()["weapon_skins"].get(str(weapon["id"]), weapon["default_skin"])
    return skin if skin in weapon["skins"] else weapon["default_skin"]


def _vehicle(item_id):
    return next((v for v in CATALOG["vehicles"] if v["id"] == item_id), CATALOG["vehicles"][0])


def _equipped_vehicle_skin(vehicle):
    skin = player_db.load()["vehicle_skins"].get(str(vehicle["id"]), vehicle["skins"][0])
    return skin if skin in vehicle["skins"] else vehicle["skins"][0]


def chocobo_fields() -> dict:
    c = player_db.load()["chocobo"]
    return {"appearance_of_chocobo": c["appearance"], "color_of_chocobo": c["color"],
            "harness_item_id": c["harness"], "saddle_item_id": c["saddle"], "barding_item_id": c["barding"]}


@route("/garage/load")
def garage_load(req):
    melee = [w for w in _weapons() if w["base_type"] == "Melee"]
    data = {
        "item_ids_of_weapon_item_master": [w["id"] for w in melee],
        "skin_item_ids_of_weapon_preset": [_equipped_weapon_skin(w) for w in melee],
        "item_ids_of_vehicle_preset": [v["id"] for v in CATALOG["vehicles"]],
        "skin_item_ids_of_vehicle_preset": [_equipped_vehicle_skin(v) for v in CATALOG["vehicles"]],
    }
    data.update(chocobo_fields())
    data.update(current_avatar_fields())
    data.update(_avatar_arrays())
    return data


# WeaponSeriesMaster rows with IsSkinnable=False (legendary/special weapons with no Armoury skin icons:
# Dual Wheeler 2104, Gryphon 2202, Chimeric Vengeance 2403, Cyclops Roar 2405, plus Special/non-skinnable Swords).
NON_SKINNABLE_WEAPON_SERIES = {
    1901, 1902, 1904, 1905,
    2104, 2202, 2403, 2405,
    2701, 2702, 2703, 2704, 2705, 2706, 2707, 2708,
}


@route("/armoury/load")
def armoury_load(req):
    # ArmouryTopPanelView.ICON_IMAGES has no entry for Special/Imitation weapons, and IsSkinnable=False
    # weapons have no T_GunSkinIcon_* / T_ItemIcon_* thumbnails (official Armoury hides them).
    weapons = [
        w for w in _weapons()
        if w["type"] not in ("Special", "Imitation")
        and w.get("skinnable", True)
        and w["series"] not in NON_SKINNABLE_WEAPON_SERIES
    ]
    return {
        "item_ids": [w["id"] for w in weapons],
        "weapon_base_types": [WEAPON_BASE_TYPES[w["base_type"]] for w in weapons],
        "weapon_types": [WEAPON_TYPES[w["type"]] for w in weapons],
        "new_arrivals": [False] * len(weapons),
    }


@route("/weapon/load")
def weapon_load(req):
    weapon = _weapon(req.get("item_id")) or _weapons()[0]
    equipped = _equipped_weapon_skin(weapon)
    skins = _filter_owned(weapon["skins"], always_keep={weapon["default_skin"], equipped})
    return {
        "item_id": weapon["id"],
        "skin_item_id": equipped,
        "skin_item_ids": skins,
        "new_arrivals": [False] * len(skins),
        "end_secs": [FOREVER] * len(skins),
        "is_multiple_possession": [False] * len(skins),
        "skin_theme_item_ids": [0] * len(skins),
    }


@route("/weapon/save")
def weapon_save(req):
    weapon = _weapon(req.get("item_id"))
    if weapon and req.get("skin_item_id") in weapon["skins"]:
        player_db.load()["weapon_skins"][str(weapon["id"])] = req["skin_item_id"]
        player_db.save()
    weapon = weapon or _weapons()[0]
    return {"item_id": weapon["id"], "skin_item_id": _equipped_weapon_skin(weapon)}


# =============================================================================
# Garage (vehicles + chocobos)
# =============================================================================

# Define.StorageCategoryTabType positional order (1=Bike, 2=Jeep, 3=Truck[hidden], 4=SportsCar, 5=Helicopter)
STORAGE_VEHICLE_ORDER = [134101000, 133101000, 123101000, 137101000, 135101000]


@route("/storage/load")
def storage_load(req):
    """Garage: the vehicles and the Chocobo Farm stable (the selected chocobo is the farm preset)."""
    by_id = {v["id"]: v for v in CATALOG["vehicles"]}
    vehicles = [by_id[vid] for vid in STORAGE_VEHICLE_ORDER if vid in by_id]
    vehicles.extend(v for v in CATALOG["vehicles"] if v["id"] not in STORAGE_VEHICLE_ORDER)
    farm = _farm()
    chocobos = farm["chocobos"]
    n = len(chocobos)
    data = {
        "vehicle_item_ids": [v["id"] for v in vehicles],
        "initial_item_ids": [v["skins"][0] for v in vehicles],
        "new_arrivals": [False] * len(vehicles),
        "chocobo_id": farm["preset"],
        "harness_item_ids": [c["harness"] for c in chocobos], "saddle_item_ids": [c["saddle"] for c in chocobos],
        "barding_item_ids": [c["barding"] for c in chocobos],
        "created_ats": [0] * n,
    }
    data.update(_chocobo_arrays(chocobos, ""))
    for stat in CHOCOBO_STATS:
        data["max_" + stat] = CHOCOBO_STAT_MAX
    return data


@route("/vehicle/load")
def vehicle_load(req):
    vehicle = _vehicle(req.get("item_id"))
    equipped = _equipped_vehicle_skin(vehicle)
    skins = _filter_owned(vehicle["skins"], always_keep={vehicle["skins"][0], equipped})
    return {
        "item_id": vehicle["id"],
        "skin_item_id": equipped,
        "skin_item_ids": skins,
        "created_ats": [0] * len(skins),
        "new_arrivals": [False] * len(skins),
        "end_secs": [FOREVER] * len(skins),
        "effect_exists": False,
        "effect_setting_exists": False,
        "season_id": player_db.load()["selected_season_id"],
    }


@route("/vehicle/save")
def vehicle_save(req):
    vehicle = _vehicle(req.get("item_id"))
    if req.get("skin_item_id") in vehicle["skins"]:
        player_db.load()["vehicle_skins"][str(vehicle["id"])] = req["skin_item_id"]
        player_db.save()
    return {"item_id": vehicle["id"], "skin_item_id": _equipped_vehicle_skin(vehicle),
            "effect_exists": bool(req.get("effect_exists", False))}


# =============================================================================
# Misc (BGM + summon skins)
# =============================================================================

BGM_TYPES = [1, 2, 3]  # Define.ExtraBgmType: home, juke box, car audio
SUMMON_TYPES = {"Bahamut": 1, "Ifrit": 2, "Shiva": 3, "Grangalan": 4, "HalloweenGrangalan": 5}


@route("/extra/load")
def extra_load(req):
    summon_types = sorted({SUMMON_TYPES[s["summon_type"]] for s in CATALOG["summon_skins"]})
    return {"categories": [1, 2], "category_new_arrivals": [False, False],
            "summon_types": summon_types, "summon_type_new_arrivals": [False] * len(summon_types)}


def _bgm_entry(bgm_type: int) -> dict:
    bgm = player_db.load().get("bgm", {})
    bgms = CATALOG["bgms"]
    default_id = bgms[0] if bgms else 0
    raw = bgm.get(str(bgm_type))
    if isinstance(raw, dict):
        return {"item_id": int(raw.get("item_id", default_id)), "random": bool(raw.get("random", False))}
    return {"item_id": default_id, "random": False}


def _equipped_home_bgm_id() -> int:
    all_bgms = CATALOG["bgms"]
    owned_bgms = _filter_owned(all_bgms, always_keep={101100000})
    entry = _bgm_entry(1)
    if entry["random"] and owned_bgms:
        pool = owned_bgms[1:] if len(owned_bgms) > 1 else owned_bgms
        return random.choice(pool)
    if entry["item_id"] in all_bgms:
        return entry["item_id"]
    return all_bgms[0] if all_bgms else 0


equipped_home_bgm_id = _equipped_home_bgm_id


@route("/bgm/load")
def bgm_load(req):
    bgms = _filter_owned(CATALOG["bgms"], always_keep={101100000})
    equipped = [_bgm_entry(t) for t in BGM_TYPES]
    return {
        "item_ids_by_sound_item_master": bgms,
        "new_arrivals": [False] * len(bgms),
        "created_ats": [0] * len(bgms),
        "end_secs": [FOREVER] * len(bgms),
        "types": BGM_TYPES,
        "item_ids": [e["item_id"] if e["item_id"] in bgms else bgms[0] for e in equipped],
        "randoms": [e["random"] for e in equipped],
    }


@route("/bgm/save")
def bgm_save(req):
    bgm_type = int(req.get("type", 1))
    is_random = bool(req.get("random", False))
    item_id = int(req.get("item_id", 0))
    bgms = _filter_owned(CATALOG["bgms"], always_keep={101100000})
    # Clean legacy stray flat keys if present
    bgm_map = player_db.load()["bgm"]
    for stray in ("type", "item_id", "random"):
        bgm_map.pop(stray, None)
    entry = {"item_id": item_id, "random": is_random}
    bgm_map[str(bgm_type)] = entry
    player_db.save()
    # When random is selected for Home BGM, return a concrete track id alongside random=True
    # so ExtraBgmModel marks Random equipped AND ExtraBgmPresenter updates _lobbyBgmNameKey!
    resp_item_id = item_id
    if is_random and bgms:
        pool = bgms[1:] if len(bgms) > 1 else bgms
        resp_item_id = random.choice(pool)
    return {"type": bgm_type, "item_id": resp_item_id, "random": is_random}


@route("/summon/load")
def summon_load(req):
    summon_type = req.get("summon_type", 1)
    raw_skins = [s["id"] for s in CATALOG["summon_skins"] if SUMMON_TYPES[s["summon_type"]] == summon_type]
    equipped = player_db.load()["summon_skins"].get(str(summon_type), 0)
    always = ({555010004} if summon_type == 1 else set()) | ({equipped} if equipped else set())
    skins = _filter_owned(raw_skins, always_keep=always)
    return {"summon_type": summon_type, "item_id": equipped if equipped in skins else 0,
            "item_ids": skins, "new_arrivals": [False] * len(skins)}


@route("/summon/save")
def summon_save(req):
    summon_type = req.get("summon_type", 1)
    player_db.load()["summon_skins"][str(summon_type)] = req.get("item_id", 0)
    player_db.save()
    return {"summon_type": summon_type, "item_id": req.get("item_id", 0)}


# =============================================================================
# Profile: titles (honors), banners (pennants), basic info, battle record
# =============================================================================

def _honor_group(item_id):
    """Every title is its own group (grade 1): group = 1-based index in the catalog."""
    try:
        return CATALOG["honors"].index(item_id) + 1
    except ValueError:
        return 0


@route("/honor/load")
def honor_load(req):
    honors = CATALOG["honors"]
    n = len(honors)
    state = player_db.load()
    equipped = state["honor_item_id"]
    if _is_unlock_all():
        received = [True] * n
    else:
        unlocked = set(state.get("unlocked_honors", [])) | (set(state.get("owned_items", [])) & _VALID_HONOR_IDS)
        received = [hid in unlocked for hid in honors]
    group = _honor_group(equipped)
    return {
        "group": group, "grade": 1 if group else 0,
        "groups": list(range(1, n + 1)), "grades": [1] * n, "item_ids": honors,
        "challenge_action_ids": [0] * n, "hideen_description": [False] * n,
        "is_receiveds": received,
        "measurement_values": [1] * n, "achievement_counts": [1] * n, "selection_counts": [1] * n,
        "step_values": [1] * n, "current_values": [1 if r else 0 for r in received], "values": [1] * n,
    }


@route("/honor/save")
def honor_save(req):
    item_id = req.get("item_id", 0)
    state = player_db.load()
    state["honor_item_id"] = item_id if item_id in CATALOG["honors"] else 0
    player_db.save()
    group = _honor_group(state["honor_item_id"])
    return {"group": group, "grade": 1 if group else 0, "item_id": state["honor_item_id"]}


@route("/pennant/load")
def pennant_load(req):
    equipped = player_db.load()["pennant_item_id"]
    pennants = _filter_owned(CATALOG["pennants"], always_keep={92200001, equipped})
    data = {"item_id": equipped}
    data.update(_owned_list(pennants))
    return data


@route("/pennant/save")
def pennant_save(req):
    if req.get("item_id") in CATALOG["pennants"]:
        player_db.load()["pennant_item_id"] = req["item_id"]
        player_db.save()
    return {"item_id": player_db.load()["pennant_item_id"]}


def rating_fields() -> dict:
    ratings = player_db.load()["ratings"]
    r1 = int(ratings.get("1", 1000))
    r3 = int(ratings.get("3", 1000))
    t1 = _rating_tier(r1)
    t3 = _rating_tier(r3)
    return {
        "team_types": [1, 3],
        "rating_ids": [t1[0], t3[0]],
        "ratings": [r1, r3],
        "min_ratings": [t1[3], t3[3]],
        "max_ratings": [t1[4], t3[4]],
        "rankings": [1, 1],
        "border_ranking": 100,
    }


@route("/profile/load")
def profile_load(req):
    req_pid = int(req.get("requested_st_player_id") or 0)
    me_pid = player_db.current_player_id()
    target_pid = req_pid if (req_pid > 0 and req_pid != me_pid) else me_pid
    tok = player_db.set_current_player(target_pid) if target_pid != me_pid else None
    try:
        state = player_db.load()
        unlocked = state.get("unlocked_honors", [])
        ts_map = state.get("honor_timestamps", {})
        recent = list(reversed(unlocked[-3:])) if unlocked else []
        recent_ts = [int(ts_map.get(str(hid), 0)) for hid in recent]
        total_exp = int(state.get("total_exp", 0))
        sid = season_id()
        bp = _battle_pass_state(sid)
        is_max_bp = (bp["level"] >= season_max_level(sid))
        data = {
            "st_player_id": target_pid, "name": state["name"],
            # ProfileBasicInfoView:setExp renders `for i = 1, maxExp do` star widgets (must be 10, never 1000!)
            "level": bp["level"], "current_exp": 10 if is_max_bp else bp["exp"], "exp": 10, "total_exp": total_exp,
            "season_id": sid, "season_ids": list(reversed(SEASON_IDS)),
            "pennant_item_id": state["pennant_item_id"], "honor_item_id": state["honor_item_id"],
            # Title history panel only fits a few entries (more overflow onto the season level panel)
            "honor_item_ids": recent, "created_ats": recent_ts,
            "view_type": 1 if target_pid == me_pid else 2, "price_to_rename": 0, "renamable_sec": 0, "rename_interval_sec": 0,
        }
        data.update(rating_fields())
        return data
    finally:
        if tok is not None:
            player_db.reset_current_player(tok)


EXCLUDED_HOME_BACKGROUNDS = {2, 4, 6, 7, 9, 10, 11, 12}


def _valid_home_backgrounds() -> list[int]:
    raw = CATALOG.get("home_backgrounds") or list(range(1, 14))
    return [bg for bg in raw if bg not in EXCLUDED_HOME_BACKGROUNDS]


# Official Home BGM item IDs paired with each enabled LobbyHome background (SoundItemMaster)
HOME_BACKGROUND_BGM_ITEMS = {
    1: 101100000,   # Midgar Standard -> Sortie
    13: 101100030,  # Xmas 2 (Seventh Heaven) -> The Holidays
    3: 101100031,   # New Year -> New Year
    5: 101100035,   # Easter / Egg Hunt -> Egg Hunter
    8: 101100038,   # Summer Beach -> Hot Summer Splash
}


def select_home_background(bg_id: int) -> None:
    valid = _valid_home_backgrounds()
    bg_id = int(bg_id)
    state = player_db.load()
    if bg_id in valid:
        changed = False
        if bg_id != state.get("home_background_id"):
            state["home_background_id"] = bg_id
            changed = True
        bgm_item_id = HOME_BACKGROUND_BGM_ITEMS.get(bg_id)
        if bgm_item_id and bgm_item_id in CATALOG.get("bgms", []):
            bgm_map = state.setdefault("bgm", {})
            for stray in ("type", "item_id", "random"):
                bgm_map.pop(stray, None)
            new_entry = {"item_id": bgm_item_id, "random": False}
            if bgm_map.get("1") != new_entry:
                bgm_map["1"] = new_entry
                changed = True
        if changed:
            player_db.save()


@route("/profile/aggregate")
def profile_aggregate(req):
    req_pid = int(req.get("requested_st_player_id") or 0)
    # Season switch tab of the Lua mod (mods/lua/Lobby/Season/SeasonPresenter.lua) sends player id 0
    if req_pid == 0 and req.get("season_id"):
        select_season(req["season_id"])
    # Lobby background switcher button sends player id -999 with home_background_id in season_id
    elif req_pid == -999 and req.get("season_id"):
        select_home_background(req["season_id"])
    me_pid = player_db.current_player_id()
    target_pid = req_pid if (req_pid > 0 and req_pid != me_pid) else me_pid
    tok = player_db.set_current_player(target_pid) if target_pid != me_pid else None
    try:
        state = player_db.load()
        solo, trio = state["records"]["solo"], state["records"]["trio"]

        def kd(r):
            return round(r["kills"] / r["deaths"], 2) if r["deaths"] else float(r["kills"])

        def avg(r):
            return round(r["damage"] / r["played"], 1) if r["played"] else 0.0

        total = {k: solo.get(k, 0) + trio.get(k, 0) for k in ("played", "wins", "top10", "kills", "deaths", "damage")}
        data = {
            "level": state["level"], "total_exp": state["total_exp"],
            "total_played_count": total["played"], "total_win_count": total["wins"], "total_ranked_count": total["top10"],
            "total_average_gave_damage": avg(total), "total_killed_count": total["kills"], "total_kill_death": kd(total),
            "solo_played_count": solo["played"], "solo_win_count": solo["wins"], "solo_ranked_count": solo["top10"],
            "solo_average_gave_damage": avg(solo), "solo_killed_count": solo["kills"], "solo_kill_death": kd(solo),
            "trio_played_count": trio["played"], "trio_win_count": trio["wins"], "trio_ranked_count": trio["top10"],
            "trio_average_gave_damage": avg(trio), "trio_killed_count": trio["kills"], "trio_kill_death": kd(trio),
            "assisted_count": trio["assists"], "raised_count": trio["revivals"], "respawned_count": trio["respawns"],
            "max_gave_damage": max(solo["max_damage"], trio["max_damage"]),
            "max_killed_count": max(solo["max_kills"], trio["max_kills"]),
        }
        data.update(rating_fields())
        return data
    finally:
        if tok is not None:
            player_db.reset_current_player(tok)


@route("/rating/aggregate")
def rating_aggregate(req):
    """v1.0.28 end-of-service "Full Season Result" page (Lobby/FullSeasonResult/FullSeasonResultModel.lua)."""
    state = player_db.load()
    data = {
        "name": state["name"], "item_id_of_honor": state["honor_item_id"], "grade_of_honor": 0,
        "item_id_of_pennant": state["pennant_item_id"],
        "rating_id": rating_fields()["rating_ids"][0], "main_rank": 1, "ranking": rating_fields()["rankings"][0],
        "totaling_ends_at": 1694789999,  # 2023-09-15 23:59:59, the service-end date hardcoded in the client
    }
    data.update(current_avatar_fields())
    c = state["chocobo"]
    data.update({"chocobo_color_id": c["color"], "appearance": c["appearance"], "harness_item_id": c["harness"],
                 "saddle_item_id": c["saddle"], "barding_item_id": c["barding"]})
    return data


@route("/player/rename")
def player_rename(req):
    name = req.get("name")
    dry_run = bool(req.get("dry_run"))
    state = player_db.load()
    if name and not dry_run:
        state["name"] = name
        # During New Game tutorial step 200 (PLAYER_NAME), saving the name advances to step 300 (BASIC tutorial mission)
        if not state.get("tutorial_completed", True) and int(state.get("next_tutorial_step", 9999)) == 200:
            state["next_tutorial_step"] = 300
        player_db.save()
    return {
        "name": name or state["name"],
        "dry_run": dry_run,
        "renamable_sec": 0,
        "item_types": [],
        "item_ids": [],
        "quantities": [],
    }


# =============================================================================
# Lobby home (lobby/load): values that come from the player save
# =============================================================================

def lobby_load_overrides() -> dict:
    state = player_db.load()
    avatar = current_avatar_fields()
    party = {k + "s": [v] for k, v in avatar.items()
             if k.endswith("_item_id") or k.endswith("_color_id") or k in ("contour_id", "voice_preset_id")}
    party.update({"sexes": [avatar["sex"]], "player_names": [state["name"]],
                  "honor_item_ids": [state["honor_item_id"]], "nameplate_ids": [state["pennant_item_id"]]})
    data = dict(avatar)
    data.update(party)
    data.update(chocobo_fields())
    data.update(resources())
    home_slots, home_items = emote_slots(0)
    rf = rating_fields()
    sid = season_id()
    bp = _battle_pass_state(sid)
    data.update({
        "name": state["name"],
        "level": bp["level"],  # LobbyModel: season pass level badge (account level is in profile)
        "season_id": sid,
        "current_battle_pass_exp": bp["exp"],
        "battle_pass_end_sec": 86400 * 365,
        "is_battle_pass_purchased": True,
        "battle_result_exists": has_pending_battle_result(),
        "rating_ids_of_rating": rf["rating_ids"],
        "ratings": rf["ratings"],
        "min_ratings": rf["min_ratings"],
        "max_ratings": rf["max_ratings"],
        "rating_ids_of_rating_master": [row[0] for row in RATING_TABLE],
        "main_ranks": [row[1] for row in RATING_TABLE],
        "sub_ranks": [row[2] for row in RATING_TABLE],
        "destination_of_shop_top_master": SHOP_PAGE_DESTINATION,
        "honor_item_id": state["honor_item_id"], "nameplate_id": state["pennant_item_id"],
        "home_background_id": state["home_background_id"] if state["home_background_id"] not in EXCLUDED_HOME_BACKGROUNDS else 1,
        "bgm_item_id": _equipped_home_bgm_id(),
        "item_ids_of_emote_preset": home_items, "slots_of_emote_preset": home_slots,
        "colors_of_chocobo": [state["chocobo"]["color"]], "appearances_of_chocobo": [state["chocobo"]["appearance"]],
        "harness_item_ids": [state["chocobo"]["harness"]], "saddle_item_ids": [state["chocobo"]["saddle"]],
        "barding_item_ids": [state["chocobo"]["barding"]],
    })
    data.update(lobby_challenge_fields())
    return data


# =============================================================================
# Item shop: every item that has a shop banner icon, priced at 0 Gil
# =============================================================================

SHOP_ID = 510001          # "Specialty Shop" (Shop_510001_ShopTabName)
SHOP_IMAGE_ID = 5001      # T_TextImageShopTitle_5001 / T_ButtonThemeShop_5001
SHOP_BG_IMAGE_ID = 1      # T_ShopBackground_1
ITEM_SHOP_TYPE = 5        # Define.ShopType.ITEM_SHOP
SHOP_PAGE_DESTINATION = 2  # Define.CommonDestinationType.SHOP_PAGE


# The shop screen has no scrolling: the official shop showed one small themed lineup at a time,
# while the catalog holds every season's products. Products are split into category pages, each a
# shop id of its own (SHOP_PAGE_BASE + category * 100 + page); the Lua mod
# (mods/lua_1028/Lobby/ItemShop/Top/LobbyItemShopSelectShopPresenter.lua) turns them into one tab
# per category plus previous/next page arrows. Medium banners and small icons get separate pages
# because they are laid out in different rows.
SHOP_PAGE_BASE = 900000
SHOP_MEDIUM_PER_PAGE = 6   # Define.LobbyItemShopPickupPanelSizeType.Medium (pickup row; 7 overflow the screen)
SHOP_SMALL_PER_PAGE = 16   # .Small (2-row grid)
SHOP_SIZE_SMALL = 3
SHOP_CATEGORIES = [  # (category, matcher); the order is the tab order in the mod
    (1, lambda p, part: p["type"] == 10 and part == "Upper"),                 # Outfits
    (2, lambda p, part: p["type"] == 10 and part != "Upper"),                 # Accessories
    (3, lambda p, part: p["type"] in (27, 32)),                               # Weapon skins / themes
    (4, lambda p, part: p["type"] == 31),                                     # Vehicle skins
    (5, lambda p, part: p["type"] == 16),                                     # Chocobo
    (6, lambda p, part: p["type"] == 25),                                     # Emotes
]


def _shop_pages():
    """{page shop id: [products]} in tab order."""
    parts = {a["id"]: a["parts"] for a in CATALOG["avatar"]}
    pages = {}
    for category, matches in SHOP_CATEGORIES:
        products = [p for p in CATALOG["shop"] if matches(p, parts.get(p["item"]))]
        medium = [p for p in products if p["size"] != SHOP_SIZE_SMALL]
        small = [p for p in products if p["size"] == SHOP_SIZE_SMALL]
        chunks = ([medium[i:i + SHOP_MEDIUM_PER_PAGE] for i in range(0, len(medium), SHOP_MEDIUM_PER_PAGE)]
                  + [small[i:i + SHOP_SMALL_PER_PAGE] for i in range(0, len(small), SHOP_SMALL_PER_PAGE)])
        for page, chunk in enumerate(chunks, start=1):
            pages[SHOP_PAGE_BASE + category * 100 + page] = chunk
    return pages


SHOP_PAGES = _shop_pages()


def _shop_view_type(item):
    """LobbyItemShopProductViewType: 0 unisex, 1 man, 2 woman (avatar items only)."""
    sex = next((a["sex"] for a in CATALOG["avatar"] if a["id"] == item["item"]), 0)
    return sex if sex in (1, 2) else 0


@route("/shop/load")
def shop_load(req):
    page_id = req.get("shop_id") if req.get("shop_id") in SHOP_PAGES else next(iter(SHOP_PAGES))
    products = SHOP_PAGES[page_id]
    page_ids = list(SHOP_PAGES)
    n = len(products)
    data = {
        "type": req.get("type", ITEM_SHOP_TYPE), "sex": player_db.current_avatar()["sex"],
        "shop_ids": [page_id] * n, "quotas": [1] * n, "end_secs": [86400 * 365] * n,
        "bg_image_ids": [SHOP_BG_IMAGE_ID] * n, "shop_image_ids": [SHOP_IMAGE_ID] * n,
        "item_shop_product_ids_for_product": [p["product"] for p in products],
        "types_for_product": [_shop_view_type(p) for p in products],
        "product_item_ids": [p["item"] for p in products],
        "product_item_types": [p["type"] for p in products],
        "currency_item_ids": [0] * n, "currency_item_types": [8] * n,
        "currency_quantities": [0] * n, "discounted_currency_quantities": [0] * n,
        "discount_percents": [0] * n, "is_sales": [False] * n, "is_sold_outs": [False] * n,
        "is_new_arrivals": [False] * n, "is_recommendations": [False] * n, "is_product_sets": [False] * n,
        "banner_sizes": [p["size"] for p in products],
        "icon_ids": [p["item"] for p in products],
        "item_shop_product_ids_for_conversion": [], "types_for_conversion": [],
        "converted_item_ids": [], "converted_item_types": [], "converted_quantities": [],
        "shop_ids_for_deleted_discount_ticket": [],
        "shop_ids_for_tab": [SHOP_ID], "shop_types_for_tab": [ITEM_SHOP_TYPE], "shop_image_ids_for_tab": [SHOP_IMAGE_ID],
        "shop_new_arrivals_for_tab": [False], "shop_discount_percents_for_tab": [0],
        "gacha_ids_for_tab": [], "gacha_types_for_tab": [], "gacha_image_ids_for_tab": [], "gacha_new_arrivals_for_tab": [],
        "shop_ids_for_type": page_ids, "shop_image_ids_for_type": [SHOP_IMAGE_ID] * len(page_ids),
        "end_secs_for_type": [86400 * 365] * len(page_ids),
        "discount_ticket_item_id": 0, "discount_ticket_quantity": 0, "discount_percent_for_discount_ticket": 0,
        "discount_ticket_end_secs": [], "discount_percent_for_lobby": 0,
        "remaining_count": 0, "max_remaining_count": 0,
        "initial_male_body_item_id": player_db.STARTER[1]["body"],
        "initial_female_body_item_id": player_db.STARTER[2]["body"],
    }
    data.update(_avatar_arrays())
    data.update(resources())
    data.update(chocobo_fields())
    return data


@route("/shop/purchase")
def shop_purchase(req):
    product = next((p for p in CATALOG["shop"] if p["product"] == req.get("item_shop_product_id")), None)
    data = {
        "item_shop_product_id": req.get("item_shop_product_id", 0), "type": req.get("type", ITEM_SHOP_TYPE),
        "item_types": [product["type"]] if product else [], "item_ids": [product["item"]] if product else [],
        "quantities": [1] if product else [], "is_recommendations": [False] if product else [],
        "converted_item_ids": [], "converted_item_types": [], "converted_quantities": [],
        "discount_ticket_item_id": 0, "discount_ticket_quantity": 0, "discount_percent_for_discount_ticket": 0,
        "discount_ticket_end_secs": [],
    }
    data.update(resources())
    return data


# =============================================================================
# Season pass: official rewards of seasons 1-4, pass owned, level at the cap
# =============================================================================

def season_id() -> int:
    sid = player_db.load()["selected_season_id"]
    return sid if str(sid) in CATALOG["season_pass"] else SEASON_IDS[-1]


def select_season(sid) -> None:
    """Switch the season shown in the lobby/season pass (Profile > record dropdown or /admin)."""
    if str(sid) in CATALOG["season_pass"] and sid != player_db.load()["selected_season_id"]:
        player_db.load()["selected_season_id"] = sid
        player_db.save()


def season_max_level(sid) -> int:
    return max(r["level"] for r in CATALOG["season_pass"][str(sid)])


def season_level(sid) -> int:
    """Persisted season pass level for this season."""
    return _battle_pass_state(sid)["level"]


def _season_rewards(sid):
    rows = [(r, item) for r in CATALOG["season_pass"][str(sid)] for item in r["items"]]
    recommended = {id(item) for r, item in rows if item["banner"] == 3} or {id(rows[0][1])}
    return {
        "battle_pass_reward_ids": [r["reward"] for r, _ in rows],
        "levels": [r["level"] for r, _ in rows],
        "is_frees": [r["reward"] % 1000 == 0 for r, _ in rows],
        "reward_item_ids": [item["id"] for _, item in rows],
        "reward_item_types": [item["type"] for _, item in rows],
        "reward_quantities": [1] * len(rows),
        "types": [item["sex"] for _, item in rows],
        "banner_sizes": [item["banner"] for _, item in rows],
        "icon_ids": [item["id"] if item["banner"] != 2 else 0 for _, item in rows],
        "is_recommendations": [id(item) in recommended for _, item in rows],
    }


def _season_common(sid) -> dict:
    bp = _battle_pass_state(sid)
    level = bp["level"]
    max_lvl = season_max_level(sid)
    data = {
        "season_id": sid, "end_sec": 86400 * 365,
        # BattlePassView:setLevel lights star i (1..10) when currentExp >= i
        "current_exp": 10 if level >= max_lvl else bp["exp"], "exp": 10, "level": level, "is_purchased": True,
        "new_arrival_of_challenge": False, "has_battle_pass_item": False, "battle_pass_item_id": 0,
        "types_of_battle_pass_master": [1], "currency_item_ids_of_battle_pass_master": [0],
        "currency_item_types_of_battle_pass_master": [30], "currency_quantities_of_battle_pass_master": [0],
        "original_currency_quantities": [0], "level_currency_item_id": 0, "level_currency_item_type": 30,
        "level_currency_quantity": 0, "purchase_limit_levels_of_battle_pass_master": [max_lvl],
        "level_bonuses_of_battle_pass_master": [0], "level_purchase_limit_level": max_lvl,
        "piece_ids": [], "types_of_piece_master": [], "is_exchangeables_piece": [],
        "challenge_id_of_challenge_point_reward_master": 0,
        "sex": player_db.current_avatar()["sex"],
        "initial_male_body_item_id": player_db.STARTER[1]["body"],
        "initial_female_body_item_id": player_db.STARTER[2]["body"],
    }
    data.update(_avatar_arrays())
    data.update(chocobo_fields())
    data.update(resources())
    return data


@route("/season/load")
def season_load(req):
    sid = season_id()
    data = _season_common(sid)
    data.update(_season_rewards(sid))
    return data


@route("/season/detail")
def season_detail(req):
    sid = season_id()
    data = _season_common(sid)
    data.update(_season_rewards(sid))
    return data


# =============================================================================
# Challenges: official Daily (10001) and Week 1-13 (20041-20053) challenge ids,
# with real ChallengeAction ids; progress comes from the player's match records
# =============================================================================

DAILY_CHALLENGE_ID = 10001
WEEKLY_CHALLENGE_IDS = list(range(20041, 20054))
CHALLENGE_BACKGROUNDS = [1, 2, 3, 4, 8, 13, 17, 18, 19, 20, 21, 22, 23, 24]  # Challenge/Background T_Background_<id>
REWARD_PIECE = 142104001  # N Data Type-1 (Season 4)

# (ChallengeAction id, required value, record key used for progress)
DAILY_GROUPS = [(10001, 3, "played"), (10008, 1, "wins"), (10009, 2, "top10")]
WEEKLY_ACTIONS = [(10001, 10, "played"), (10006, 5, "solo_played"), (10007, 5, "trio_played"), (10008, 3, "wins"),
                  (10009, 5, "top10"), (10002, 3, "played"), (10003, 3, "played"), (10004, 3, "played"),
                  (10005, 3, "played"), (10028, 3, "played")]


def _record_value(key) -> int:
    records = player_db.load()["records"]
    solo, trio = records["solo"], records["trio"]
    if key == "solo_played":
        return solo["played"]
    if key == "trio_played":
        return trio["played"]
    return solo.get(key, 0) + trio.get(key, 0)


def _challenge_groups(challenge_id):
    if challenge_id == DAILY_CHALLENGE_ID:
        groups = DAILY_GROUPS
    else:
        week = challenge_id - WEEKLY_CHALLENGE_IDS[0]
        groups = [WEEKLY_ACTIONS[(week + i) % len(WEEKLY_ACTIONS)] for i in range(4)]
    return [{"group": challenge_id * 10 + i + 1, "action": action, "value": value,
             "current": min(_record_value(key), value)} for i, (action, value, key) in enumerate(groups)]


def _challenge_group_arrays(challenge_id) -> dict:
    groups = _challenge_groups(challenge_id)
    n = len(groups)
    return {
        "challenge_group_ids": [g["group"] for g in groups],
        "challenge_action_ids": [g["action"] for g in groups],
        "measurement_values": [g["value"] for g in groups],
        "achievement_counts": [1] * n, "selection_counts": [0] * n,
        "current_values": [g["current"] for g in groups],
        "values": [g["value"] for g in groups],
        "statuses": [0] * n, "steps": [1] * n, "current_steps": [1] * n,
        "item_types": [23] * n, "item_ids": [REWARD_PIECE] * n, "quantities": [5] * n,
    }


def _season_pass_challenge_fields() -> dict:
    bp = _battle_pass_state(season_id())
    level = bp["level"]
    max_lvl = season_max_level(season_id())
    return {
        "level": level, "next_reward_level": min(level + 1, max_lvl), "item_type": 0, "item_id": 0, "quantity": 0,
        "is_free": True, "is_purchased": True,
        "battle_pass_exp_item_type": 0, "battle_pass_exp_item_id": 0, "battle_pass_exp_quantity": 0,
        "current_battle_pass_exp": 10 if level >= max_lvl else bp["exp"], "battle_pass_exp": 10, "current_exp": (10 if level >= max_lvl else bp["exp"]) * 100, "exp": 1000,
    }


@route("/challenge/load")
def challenge_load(req):
    ids = [DAILY_CHALLENGE_ID] + WEEKLY_CHALLENGE_IDS
    data = {
        "challenge_ids": ids,
        "challenge_types": [1] + [2] * len(WEEKLY_CHALLENGE_IDS),
        "beginning_secs": [0] * len(ids),
        "end_secs": [86400] + [86400 * 7] * len(WEEKLY_CHALLENGE_IDS),
        "new_arrivals": [False] * len(ids),
        "bg_image_ids": [CHALLENGE_BACKGROUNDS[i % len(CHALLENGE_BACKGROUNDS)] for i in range(len(ids))],
        "tab_image_ids": [0] * len(ids),
    }
    data.update(_season_pass_challenge_fields())
    return data


@route("/challenge/find")
def challenge_find(req):
    challenge_id = req.get("challenge_id", DAILY_CHALLENGE_ID)
    data = {
        "challenge_id": challenge_id,
        "challenge_type": 1 if challenge_id == DAILY_CHALLENGE_ID else 2,
        "challenge_point_item_type": 0, "challenge_point_item_id": 0,
        "current_point": 0, "previous_reward_point": 0, "next_reward_point": 0,
        "item_type": 0, "item_id": 0, "quantity": 0,
        "required_item_id_to_change": 0, "required_quantity_to_change": 0,
        "required_item_id_to_restock": 0, "required_quantity_to_restock": 0,
        "url": "",
    }
    data.update(_challenge_group_arrays(challenge_id))
    return data


def lobby_challenge_fields() -> dict:
    """Daily challenge summary shown on the lobby home panel (LobbyChallengePresenter)."""
    groups = _challenge_groups(DAILY_CHALLENGE_ID)
    n = len(groups)
    return {
        "challenge_indexes": list(range(1, n + 1)), "challenge_types": [1] * n,
        "challenge_ids": [DAILY_CHALLENGE_ID] * n, "challenge_group_ids": [g["group"] for g in groups],
        "end_secs_of_challenge_master": [86400] * n,
        "challenge_action_ids": [g["action"] for g in groups],
        "measurement_values": [g["value"] for g in groups],
        "achievement_counts": [1] * n, "selection_counts": [0] * n,
        "current_values": [g["current"] for g in groups], "values": [g["value"] for g in groups],
        "item_types_of_challenge_reward_master": [23] * n,
        "item_ids_of_challenge_reward_master": [REWARD_PIECE] * n,
        "quantities_of_challenge_reward_master": [5] * n,
    }


# =============================================================================
# Chocobo Farm: a persistent stable (player.json "chocobo_farm") with the official mechanics read
# from the item texts: feeds raise one stat and lower two, nuts raise two stats of the hatchling,
# breeding releases both parents and lays an egg, "mature" shortens the hatching by 2 hours
# =============================================================================

CHOCOBO_ITEM_ID = 123101000                                # "Chocobo" vehicle item
CHOCOBO_FEED_TYPE, CHOCOBO_NUT_TYPE = 17, 20               # Define.ItemType.CHOCOBO_FEED / CHOCOBO_MATE
CHOCOBO_STATS = ("speed", "stamina", "jump", "attack", "hp")
CHOCOBO_STAT_MAX = 100
CHOCOBO_STAT_UP, CHOCOBO_STAT_DOWN = 10, 5
# feed item: (stat raised, stats lowered)   (Item_<id>_Description)
CHOCOBO_FEED_EFFECTS = {
    151001001: ("speed", ("attack", "stamina")),   # Curiel Root
    151001002: ("stamina", ("jump", "speed")),     # Pahsana Fruit
    151001003: ("hp", ("jump", "speed")),          # Tantalplant
    151001004: ("attack", ("hp", "stamina")),      # Krakka Root
    151001005: ("jump", ("attack", "hp")),         # Gysahl Greens
}
# mating nut: stats raised on the hatchling
CHOCOBO_NUT_EFFECTS = {
    152001001: ("jump", "speed"),      # Pram Nut
    152001002: ("hp", "stamina"),      # Lasan Nut
    152001003: ("attack", "hp"),       # Saraha Nut
    152001004: ("attack", "speed"),    # Luchile Nut
    152001005: ("jump", "stamina"),    # Pepio Nut
}
CHOCOBO_FEEDS, CHOCOBO_NUTS = list(CHOCOBO_FEED_EFFECTS), list(CHOCOBO_NUT_EFFECTS)
CHOCOBO_ITEM_QUANTITY = 99  # feeds/nuts in stock; used up by feeding/breeding, refilled every day
# (1.0.28 removed the farm shop packets and match rewards need the battle backend, so nothing
# else could restock them)
CHOCOBO_EGGS = list(range(62103001, 62103008))                 # Egg (Red) .. Egg (Purple)
CHOCOBO_RARE_EGGS = list(range(62203001, 62203011))            # Rare Egg (...)
CHOCOBO_SUPER_RARE_EGG = 62303001                              # Super Rare Egg (Rainbow)
# Define.ChocoboFarmTutorialStep.TUTORIAL_COMPLETED: any other step keeps the farm page's back
# blocked (ChocoboFarmPage:setEnableBack), so the lobby button could not leave the farm
CHOCOBO_TUTORIAL_COMPLETED = 9999
CHOCOBO_HATCHING_SEC = 2 * 3600  # one "mature" (2 hours) hatches it
CHOCOBO_EGG_SLOTS = 4
FARM_CHOCOBO_COUNT = 10  # the farm plaza level only has CHOCOBO_PLAZA_<n> target points for 10


def _farm() -> dict:
    """Farm state: 10 colorful chocobos when unlock_all=True, or 1 starter yellow chocobo in progression mode."""
    state = player_db.load()
    farm = state.get("chocobo_farm")
    if not farm or "chocobos" not in farm:
        if _is_unlock_all():
            colors, appearances = CATALOG["chocobo_colors"], CATALOG["chocobo_appearances"]
            chocobos = []
            for i in range(FARM_CHOCOBO_COUNT):
                cid = i + 1
                stats = {s: 40 + (cid * 7 + k * 11) % 25 for k, s in enumerate(CHOCOBO_STATS)}
                chocobos.append({
                    "id": cid, "name": "Chocobo %d" % cid, "sex": 1 + (cid % 2), "color": colors[i % len(colors)],
                    "appearance": appearances[i % len(appearances)], "father": "", "mother": "",
                    "harness": 0, "saddle": 0, "barding": 0,
                    "stats": stats, "lower": {s: 30 for s in CHOCOBO_STATS},
                })
            next_id = FARM_CHOCOBO_COUNT + 1
        else:
            chocobos = [{
                "id": 1, "name": "Chocobo 1", "sex": 1, "color": 1, "appearance": 1,
                "father": "", "mother": "", "harness": 0, "saddle": 0, "barding": 0,
                "stats": {s: 30 for s in CHOCOBO_STATS},
                "lower": {s: 30 for s in CHOCOBO_STATS},
            }]
            next_id = 2
        selected = state["chocobo"].get("chocobo_id", 1)
        farm = {"chocobos": chocobos, "eggs": [], "next_id": next_id,
                "preset": selected if any(c["id"] == selected for c in chocobos) else 1}
        state["chocobo_farm"] = farm
        player_db.save()
    return farm


def _farm_chocobo(chocobo_id):
    return next((c for c in _farm()["chocobos"] if c["id"] == chocobo_id), None)


def _sync_lobby_chocobo():
    """The lobby / battle chocobo (player.json "chocobo") follows the farm preset."""
    state, farm = player_db.load(), _farm()
    c = _farm_chocobo(farm["preset"]) or (farm["chocobos"][0] if farm["chocobos"] else None)
    if c is None:
        return
    farm["preset"] = c["id"]
    state["chocobo"].update({"chocobo_id": c["id"], "appearance": c["appearance"], "color": c["color"],
                             "harness": c["harness"], "saddle": c["saddle"], "barding": c["barding"]})


def _chocobo_arrays(chocobos, suffix):
    """Per-chocobo arrays; the farm packets use "<field>s_of_chocobo", the garage plain "<field>s"."""
    def key(name):
        return name + suffix
    data = {
        key("chocobo_ids"): [c["id"] for c in chocobos], key("names"): [c["name"] for c in chocobos],
        key("sexes"): [c["sex"] for c in chocobos], key("chocobo_color_ids"): [c["color"] for c in chocobos],
        key("appearances"): [c["appearance"] for c in chocobos],
        key("chocobo_ability_ids_1"): [0] * len(chocobos), key("chocobo_ability_ids_2"): [0] * len(chocobos),
    }
    for stat in CHOCOBO_STATS:
        data[key(stat + "s")] = [c["stats"][stat] for c in chocobos]
        data[key("lower_" + stat + "s")] = [c["lower"][stat] for c in chocobos]
    return data


def _chocobo_detail(c) -> dict:
    """Single chocobo fields (PK_LOBBY_CHOCOBO_SAVE)."""
    data = {"chocobo_id": c["id"], "item_id": CHOCOBO_ITEM_ID, "name": c["name"], "sex": c["sex"],
            "chocobo_color_id": c["color"], "chocobo_ability_id_1": 0, "chocobo_ability_id_2": 0, "call_count": 0,
            "appearance": c["appearance"], "father_name": c["father"], "mother_name": c["mother"]}
    for stat in CHOCOBO_STATS:
        data[stat] = c["stats"][stat]
        data["lower_" + stat] = c["lower"][stat]
    return data


def _chocobo_stock() -> dict:
    """{item id (str): quantity} of feeds and nuts, refilled daily (no Secret Box lottery)."""
    farm = _farm()
    today = time.strftime("%Y-%m-%d")
    if farm.get("items_refilled") != today or "items" not in farm:
        farm["items"] = {str(i): CHOCOBO_ITEM_QUANTITY for i in CHOCOBO_FEEDS + CHOCOBO_NUTS}
        farm["items_refilled"] = today
        player_db.save()
    return farm["items"]


def _use_chocobo_item(item_id) -> bool:
    stock = _chocobo_stock()
    if stock.get(str(item_id), 0) <= 0:
        return False
    stock[str(item_id)] -= 1
    return True


def _chocobo_items() -> dict:
    ids = CHOCOBO_FEEDS + CHOCOBO_NUTS
    stock = _chocobo_stock()
    return {"item_ids_of_item": ids,
            "item_types_of_item": [CHOCOBO_FEED_TYPE] * len(CHOCOBO_FEEDS) + [CHOCOBO_NUT_TYPE] * len(CHOCOBO_NUTS),
            "quantities_of_item": [stock.get(str(i), 0) for i in ids]}


def _egg_remaining(egg) -> int:
    return max(0, int(egg["ready_at"] - time.time()))


def _egg_arrays() -> dict:
    eggs = _farm()["eggs"]
    return {"slots": [e["slot"] for e in eggs], "item_ids": [e["item"] for e in eggs],
            "remaining_hatching_secs": [_egg_remaining(e) for e in eggs],
            "hatching_secs": [e["hatching_sec"] for e in eggs],
            "father_names": [e["father"] for e in eggs], "mother_names": [e["mother"] for e in eggs],
            "new_arrivals": [e.get("new", False) for e in eggs]}


def _release(chocobo_ids) -> bool:
    """Removes chocobos; True when the preset chocobo was one of them."""
    farm = _farm()
    farm["chocobos"] = [c for c in farm["chocobos"] if c["id"] not in chocobo_ids]
    reset = farm["preset"] in chocobo_ids
    if reset and farm["chocobos"]:
        farm["preset"] = farm["chocobos"][0]["id"]
    _sync_lobby_chocobo()
    return reset


@route("/chocobo/load")
def chocobo_load(req):
    farm = _farm()
    chocobos = farm["chocobos"]
    n = len(chocobos)
    equipped_gear = {c[k] for c in chocobos for k in ("harness", "saddle", "barding") if c.get(k)}
    skins = _filter_owned([c["id"] for c in CATALOG["chocobo_avatar"]], always_keep=equipped_gear)
    eggs = _egg_arrays()

    def feed_column(stat):
        return [CHOCOBO_STAT_UP if up == stat else -CHOCOBO_STAT_DOWN if stat in down else 0
                for up, down in CHOCOBO_FEED_EFFECTS.values()]

    def nut_column(stat):
        return [CHOCOBO_STAT_UP if stat in stats else 0 for stats in CHOCOBO_NUT_EFFECTS.values()]

    data = {
        "chocobo_id_of_chocobo_preset": farm["preset"],
        "item_ids_of_chocobo": [CHOCOBO_ITEM_ID] * n,
        "call_counts_of_chocobo": [0] * n,
        "father_names_of_chocobo": [c["father"] for c in chocobos],
        "mother_names_of_chocobo": [c["mother"] for c in chocobos],
        "harness_item_ids_of_chocobo_avatar": [c["harness"] for c in chocobos],
        "saddle_item_ids_of_chocobo_avatar": [c["saddle"] for c in chocobos],
        "barding_item_ids_of_chocobo_avatar": [c["barding"] for c in chocobos],
        "item_ids_of_chocobo_breeding_item": CHOCOBO_FEEDS,
        "max_quantities_of_chocobo_breeding_item": [CHOCOBO_ITEM_QUANTITY] * len(CHOCOBO_FEEDS),
        "item_ids_of_chocobo_mating_item": CHOCOBO_NUTS,
        "max_quantities_of_chocobo_mating_item": [CHOCOBO_ITEM_QUANTITY] * len(CHOCOBO_NUTS),
        "item_ids_of_chocobo_avatar_item": skins,
        "created_ats_of_chocobo_avatar_item": [0] * len(skins),
        "end_secs_of_chocobo_avatar_item": [FOREVER] * len(skins),
        "new_arrivals_of_chocobo_avatar_item": [False] * len(skins),
        "slots": eggs["slots"], "hatching_secs": eggs["hatching_secs"],
        "remaining_hatching_secs": eggs["remaining_hatching_secs"], "new_arrivals_of_chocobo_egg": eggs["new_arrivals"],
        "max_count_of_chocobo_party": FARM_CHOCOBO_COUNT, "upper_max_count_of_chocobo_party": FARM_CHOCOBO_COUNT,
        "max_slot_of_chocobo_egg": CHOCOBO_EGG_SLOTS,
        "price_to_extend": 0, "price_to_mature": 0, "price_to_rename": 0,
        "tutorial_step": CHOCOBO_TUTORIAL_COMPLETED,
    }
    data.update(_chocobo_arrays(chocobos, "_of_chocobo"))
    for stat in CHOCOBO_STATS:
        data["max_" + stat] = CHOCOBO_STAT_MAX
        data[stat + "s_of_chocobo_breeding_item"] = feed_column(stat)
        data[stat + "s_of_chocobo_mating_item"] = nut_column(stat)
    data.update(_chocobo_items())
    return data


@route("/chocobo/check")
def chocobo_check(req):
    return _egg_arrays()


@route("/chocobo/breed")
def chocobo_breed(req):
    """Feeding: the feed's stat goes up, two others go down (never below the chocobo's lower stats)."""
    c, effect = _farm_chocobo(req.get("chocobo_id")), CHOCOBO_FEED_EFFECTS.get(req.get("item_id"))
    if c and effect and _use_chocobo_item(req.get("item_id")):
        up, down = effect
        c["stats"][up] = min(CHOCOBO_STAT_MAX, c["stats"][up] + CHOCOBO_STAT_UP)
        for stat in down:
            c["stats"][stat] = max(c["lower"][stat], c["stats"][stat] - CHOCOBO_STAT_DOWN)
        player_db.save()
    stats = c["stats"] if c else {s: 0 for s in CHOCOBO_STATS}
    data = {"chocobo_id": req.get("chocobo_id"), "item_id": req.get("item_id"), "item_type": CHOCOBO_FEED_TYPE,
            "quantity": _chocobo_stock().get(str(req.get("item_id")), 0)}
    data.update(stats)
    return data


@route("/chocobo/mate")
def chocobo_mate(req):
    """Breeding: both parents are released to the wild and an egg is laid (ChocoboFarmText_CouplingPopupDeleteMessage)."""
    farm = _farm()
    father, mother = _farm_chocobo(req.get("father_chocobo_id")), _farm_chocobo(req.get("mother_chocobo_id"))
    if not father or not mother or len(farm["eggs"]) >= CHOCOBO_EGG_SLOTS:
        raise LobbyError()
    rng = random.Random()
    roll = rng.random()
    if roll < 0.02:
        item = CHOCOBO_SUPER_RARE_EGG
    elif roll < 0.15:
        item = rng.choice(CHOCOBO_RARE_EGGS)
    else:
        item = rng.choice(CHOCOBO_EGGS)
    boosted = CHOCOBO_NUT_EFFECTS.get(req.get("item_id"), ()) if _use_chocobo_item(req.get("item_id")) else ()
    lower = {s: (father["lower"][s] + mother["lower"][s]) // 2 for s in CHOCOBO_STATS}
    stats = {s: max(lower[s], min(CHOCOBO_STAT_MAX, (father["stats"][s] + mother["stats"][s]) // 2
                                  + rng.randint(-3, 5) + (CHOCOBO_STAT_UP if s in boosted else 0)))
             for s in CHOCOBO_STATS}
    slot = next(i for i in range(1, CHOCOBO_EGG_SLOTS + 1) if all(e["slot"] != i for e in farm["eggs"]))
    egg = {"slot": slot, "item": item, "hatching_sec": CHOCOBO_HATCHING_SEC,
           "ready_at": time.time() + CHOCOBO_HATCHING_SEC, "father": father["name"], "mother": mother["name"],
           "color": rng.choice([father["color"], mother["color"]] * 4 + CATALOG["chocobo_colors"]),
           "appearance": rng.choice(CATALOG["chocobo_appearances"]), "sex": rng.choice((1, 2)),
           "stats": stats, "lower": lower, "new": True}
    farm["eggs"].append(egg)
    reset = _release({father["id"], mother["id"]})
    player_db.save()
    data = {"chocobo_ids": [father["id"], mother["id"]], "is_initialized_chocobo_preset": reset,
            "slot": slot, "item_id_of_chocobo_egg": item, "remaining_hatching_sec": _egg_remaining(egg),
            "hatching_sec": egg["hatching_sec"], "father_name": egg["father"], "mother_name": egg["mother"],
            "chocobo_color_ids": [father["color"], mother["color"]]}
    data.update(_chocobo_items())
    return data


@route("/chocobo/mature")
def chocobo_mature(req):
    """Shortens the hatching by 2 hours (free)."""
    egg = next((e for e in _farm()["eggs"] if e["slot"] == req.get("slot")), None)
    if egg:
        egg["ready_at"] -= CHOCOBO_HATCHING_SEC
        player_db.save()
    return {"slot": req.get("slot"), "remaining_hatching_sec": _egg_remaining(egg) if egg else 0}


@route("/chocobo/save")
def chocobo_save(req):
    """Hatching: the egg in `slot` becomes a chocobo."""
    farm = _farm()
    egg = next((e for e in farm["eggs"] if e["slot"] == req.get("slot")), None)
    if egg is None or len(farm["chocobos"]) >= FARM_CHOCOBO_COUNT:
        raise LobbyError()
    cid = farm["next_id"]
    farm["next_id"] += 1
    chocobo = {"id": cid, "name": "Chocobo %d" % cid, "sex": egg["sex"], "color": egg["color"],
               "appearance": egg["appearance"], "father": egg["father"], "mother": egg["mother"],
               "harness": 0, "saddle": 0, "barding": 0, "stats": egg["stats"], "lower": egg["lower"]}
    farm["chocobos"].append(chocobo)
    farm["eggs"].remove(egg)
    player_db.save()
    data = _chocobo_detail(chocobo)
    data["slot"] = egg["slot"]
    return data


@route("/chocobo/discard")
def chocobo_discard(req):
    farm = _farm()
    farm["eggs"] = [e for e in farm["eggs"] if e["slot"] != req.get("slot")]
    player_db.save()
    return {"slot": req.get("slot")}


@route("/chocobo/delete")
def chocobo_delete(req):
    reset = _release({req.get("chocobo_id")})
    player_db.save()
    # ChocoboFarmShopModel also handles this packet and reads the item stock without the _of_item
    # suffix; a missing list aborted the dispatch and left the farm half-updated (Breeding hung)
    items = {k[:-len("_of_item")]: v for k, v in _chocobo_items().items()}
    return {"chocobo_id": req.get("chocobo_id"), "is_initialized_chocobo_preset": reset, **items}


@route("/chocobo/preset")
def chocobo_preset(req):
    if _farm_chocobo(req.get("chocobo_id")):
        _farm()["preset"] = req.get("chocobo_id")
        _sync_lobby_chocobo()
        player_db.save()
    return {"chocobo_id": _farm()["preset"]}


@route("/chocobo/rename")
def chocobo_rename(req):
    c = _farm_chocobo(req.get("chocobo_id"))
    if c and not req.get("dry_run") and req.get("name"):
        c["name"] = req["name"]
        player_db.save()
    return {"chocobo_id": req.get("chocobo_id"), "name": req.get("name", ""), "dry_run": bool(req.get("dry_run"))}


@route("/chocobo/equip")
def chocobo_equip(req):
    c = _farm_chocobo(req.get("chocobo_id"))
    if c:
        for key in ("harness", "saddle", "barding"):
            c[key] = req.get(key + "_item_id", c[key])
        _sync_lobby_chocobo()
        player_db.save()
    return {"chocobo_ids": [c["id"]] if c else [], "harness_item_ids": [c["harness"]] if c else [],
            "saddle_item_ids": [c["saddle"]] if c else [], "barding_item_ids": [c["barding"]] if c else []}


@route("/chocobo/extend")
def chocobo_extend(req):
    return {"max_count": FARM_CHOCOBO_COUNT}  # the plaza has no room for more


@route("/chocobo/withdraw")
def chocobo_withdraw(req):
    return {"type": req.get("type", 0)}


@route("/chocobo/finish")
def chocobo_finish(req):
    return {"chocobo_id": _farm()["preset"], "tutorial_step": CHOCOBO_TUTORIAL_COMPLETED}


# =============================================================================
# Post-Battle Result, Progression, Achievements & Rewards
# (/result/create, /result/load, /result/seek, /result/finish)
# =============================================================================

# Official 27-tier Rating ladder (TextMaster Rating_1_Name..Rating_27_Name, MAX_RATING_EXP = 9100)
# Tuple: (rating_id, main_rank, sub_rank, min_rating)
RATING_TABLE = [
    (1, 1, 5, 0),     (2, 1, 4, 100),   (3, 1, 3, 200),   (4, 1, 2, 300),   (5, 1, 1, 400),
    (6, 2, 5, 550),   (7, 2, 4, 750),   (8, 2, 3, 950),   (9, 2, 2, 1150),  (10, 2, 1, 1350),
    (11, 3, 5, 1600), (12, 3, 4, 1900), (13, 3, 3, 2200), (14, 3, 2, 2500), (15, 3, 1, 2800),
    (16, 4, 5, 3200), (17, 4, 4, 3600), (18, 4, 3, 4000), (19, 4, 2, 4400), (20, 4, 1, 4800),
    (21, 5, 3, 5300), (22, 5, 2, 5800), (23, 5, 1, 6300),
    (24, 6, 2, 6900), (25, 6, 1, 7600),
    (26, 7, 1, 8300),
    (27, 8, 1, 9100),
]

RESULT_STEP_TEAM_SCORE = 1
RESULT_STEP_RATING = 2
RESULT_STEP_REWARD = 3
RESULT_STEP_BANGLE_MASTERY = 5
RESULT_STEP_BATTLE_PASS = 6
RESULT_STEP_COMPLETED = 9999

SECRET_BOX_DEFAULT_ID = 62202001   # Secret Box (DT_BattleRewardItemMaster)
SECRET_BOX_SPECIAL_ID = 62202002   # Holiday Gift Box (DT_BattleRewardItemMaster)
SECRET_BOX_RARE_ID = 62202003      # Secret Box [25th] (DT_BattleRewardItemMaster)
SECRET_BOX_RARITY_WEIGHTS = {
    SECRET_BOX_DEFAULT_ID: ((1, 65), (2, 28), (3, 6), (4, 1)),
    SECRET_BOX_SPECIAL_ID: ((1, 20), (2, 50), (3, 24), (4, 6)),
    SECRET_BOX_RARE_ID:    ((1, 0),  (2, 25), (3, 55), (4, 20)),
}
MOOGLE_BELL_ITEM_ID = 63301001     # Moogle Medal / Bell (LobbyResultRewardView.MOOGLE_BELL_ITEM_ID)
SEASON_DATA_PIECES = {
    1: [142101001, 142101002, 142101003],
    2: [142102001, 142102002, 142102003],
    3: [142103001, 142103002, 142103003],
    4: [142104001, 142104002, 142104003],
    5: [142105001, 142104002, 142104003],
}

_ACTIVE_MATCH_META: dict[int, dict] = {}
_PENDING_RESULT: dict[int, dict] = {}


def set_active_match_meta(meta: dict) -> None:
    _ACTIVE_MATCH_META[player_db.current_player_id()] = dict(meta or {})


def has_pending_battle_result() -> bool:
    return player_db.current_player_id() in _PENDING_RESULT


def _rating_tier(rp: int):
    rp = max(0, int(rp))
    chosen = RATING_TABLE[0]
    next_min = RATING_TABLE[1][3]
    for idx, row in enumerate(RATING_TABLE):
        if rp >= row[3]:
            chosen = row
            next_min = RATING_TABLE[idx + 1][3] if idx + 1 < len(RATING_TABLE) else row[3] + 1000
        else:
            break
    return chosen[0], chosen[1], chosen[2], chosen[3], next_min


def _battle_pass_state(sid) -> dict:
    state = player_db.load()
    bp_map = state.setdefault("battle_pass", {})
    key = str(sid)
    max_lvl = season_max_level(sid)
    entry = bp_map.get(key)
    if not isinstance(entry, dict):
        entry = {"level": 1, "exp": 0}
        bp_map[key] = entry
    entry["level"] = max(1, min(max_lvl, int(entry.get("level", 1))))
    entry["exp"] = max(0, min(9, int(entry.get("exp", 0))))
    return entry


def _bangle_mastery_state(bangle_id: int) -> dict:
    state = player_db.load()
    bm_map = state.setdefault("bangle_mastery", {})
    bid = bangle_id if 1 <= int(bangle_id) <= 8 else 1
    key = str(bid)
    max_lvl = player_db.MAX_BANGLE_LEVEL
    entry = bm_map.get(key)
    if not isinstance(entry, dict):
        entry = {"level": 1, "exp": 0}
        bm_map[key] = entry
    entry["level"] = max(1, min(max_lvl, int(entry.get("level", 1))))
    entry["exp"] = max(0, min(max_lvl * 1000, int(entry.get("exp", 0))))
    return entry


def _pick_int(d: dict, *keys, default=0) -> int:
    for k in keys:
        if k in d and d[k] is not None:
            try:
                return int(float(d[k]))
            except (TypeError, ValueError):
                pass
    return int(default)


def _pick_float(d: dict, *keys, default=0.0) -> float:
    for k in keys:
        if k in d and d[k] is not None:
            try:
                return float(d[k])
            except (TypeError, ValueError):
                pass
    return float(default)


def _parse_personal_score_payload(raw_payload) -> dict:
    """Parse BattleSystem's JSON envelope + UE4's StBattleLibrary.GetLocalPersonalScoreJsonString."""
    env = {}
    if isinstance(raw_payload, dict):
        env = raw_payload
    elif isinstance(raw_payload, str) and raw_payload.strip():
        try:
            parsed = json.loads(raw_payload)
            if isinstance(parsed, dict):
                env = parsed
        except Exception:
            env = {}

    raw_ue = {}
    raw_str = env.get("raw_score_str")
    if isinstance(raw_str, str) and raw_str.strip():
        try:
            parsed_ue = json.loads(raw_str)
            if isinstance(parsed_ue, dict):
                raw_ue = parsed_ue
        except Exception:
            raw_ue = {}
    elif not raw_str and env and "raw_score_str" not in env:
        # Caller passed UE4 GetLocalPersonalScoreJsonString directly
        raw_ue = env

    # Merge: UE4 C++ stats take priority where non-zero, Lua envelope fills fallbacks
    merged = dict(env)
    for k, v in raw_ue.items():
        if v is not None and (k not in merged or merged[k] in (0, "", None)):
            merged[k] = v

    meta = dict(_ACTIVE_MATCH_META.get(player_db.current_player_id()) or {})
    battle_mode_id = _pick_int(merged, "battle_mode_id", default=meta.get("battle_mode_id", 2))
    if battle_mode_id <= 0:
        battle_mode_id = meta.get("battle_mode_id", 2)
    team_type = _pick_int(merged, "team_type", "battle_join_type", default=meta.get("team_type", 1))
    if team_type not in (1, 3):
        team_type = 1
    battle_map_id = _pick_int(merged, "battle_map_id", default=meta.get("battle_map_id", 1))
    battle_environment = _pick_int(merged, "battle_environment", default=meta.get("battle_environment", 1))
    sid = meta.get("season_id") or season_id()
    total_players = max(
        _pick_int(merged, "max_player_count", "total_player_count", "player_count", default=meta.get("total_player_count", 16)),
        2,
    )
    rank = _pick_int(merged, "rank", "team_rank", default=0)
    if rank <= 0:
        # Fallback if player left mid-match before FixedTeamRank
        rank = max(2, min(total_players, _pick_int(merged, "player_count", default=total_players)))
    rank = max(1, min(total_players, rank))

    kills = max(0, _pick_int(raw_ue, "killed_count", "kill_count", default=_pick_int(env, "kills", default=0)))
    assists = max(0, _pick_int(raw_ue, "assist_count", "assisted_count", default=_pick_int(env, "assists", default=0)))
    gave_damage = max(0, _pick_int(raw_ue, "gave_damage", "damage", "total_damage", default=kills * 180))
    received_damage = max(0, _pick_int(raw_ue, "received_damage", "taken_damage", default=0 if rank == 1 else 200))
    recovered_hp = max(0, _pick_int(raw_ue, "recovered_hp", "healed_hp", default=0))
    alive_sec = max(0, _pick_int(raw_ue, "alive_seconds", "alive_sec", "battle_time", default=_pick_int(env, "alive_sec", default=0)))
    moved_distance = max(0, _pick_int(raw_ue, "moved_distance", "move_distance", default=alive_sec * 3))
    head_shot_kills = max(0, _pick_int(raw_ue, "head_shot_kill_count", "killed_head_shot_count", default=0))
    head_shot_rate = int(round(max(0.0, min(100.0, _pick_float(raw_ue, "head_shot_rate", default=(head_shot_kills * 100.0 / kills) if kills > 0 else 0.0)))))
    hit_rate = int(round(max(0.0, min(100.0, _pick_float(raw_ue, "hit_rate", default=35.0 if gave_damage > 0 else 0.0)))))
    opened_chests = max(0, _pick_int(raw_ue, "opened_treasure_box_count", "treasure_box_count", default=0))
    summoned_count = max(0, _pick_int(raw_ue, "summoned_count", "summon_count", default=0))
    raised_count = max(0, _pick_int(raw_ue, "raised_count", "revived_count", default=0))
    respawned_count = max(0, _pick_int(raw_ue, "respawned_count", "respawn_count", default=0))
    bangle_id = _pick_int(raw_ue, "last_used_bangle_id", "bangle_id", default=_pick_int(env, "bangle_id", default=1))
    if not (1 <= bangle_id <= 8):
        bangle_id = 1

    # Parse monster kill breakdown if present in UE4 JSON
    monster_kills = {}
    raw_mk = raw_ue.get("monster_kill_counts")
    if isinstance(raw_mk, dict):
        for mid_k, cnt in raw_mk.items():
            try:
                mid_i, cnt_i = int(mid_k), int(cnt)
                if mid_i > 0 and cnt_i > 0:
                    monster_kills[mid_i] = cnt_i
            except (TypeError, ValueError):
                pass
    elif isinstance(raw_mk, list):
        for item in raw_mk:
            if isinstance(item, dict):
                mid_i = _pick_int(item, "monster_id", "id", default=0)
                cnt_i = _pick_int(item, "kill_count", "count", default=0)
                if mid_i > 0 and cnt_i > 0:
                    monster_kills[mid_i] = monster_kills.get(mid_i, 0) + cnt_i
    killed_monsters = max(
        sum(monster_kills.values()),
        _pick_int(raw_ue, "killed_monster_count", "monster_kill_count", default=0),
    )
    if killed_monsters > 0 and not monster_kills:
        monster_kills[10001] = killed_monsters  # Guard Hound fallback

    return {
        "battle_mode_id": battle_mode_id,
        "team_type": team_type,
        "battle_map_id": battle_map_id,
        "battle_environment": battle_environment,
        "season_id": sid,
        "total_player_count": total_players,
        "rank": rank,
        "kills": kills,
        "assists": assists,
        "gave_damage": gave_damage,
        "received_damage": received_damage,
        "recovered_hp": recovered_hp,
        "alive_sec": alive_sec,
        "moved_distance": moved_distance,
        "head_shot_kills": head_shot_kills,
        "head_shot_rate": head_shot_rate,
        "hit_rate": hit_rate,
        "opened_chests": opened_chests,
        "summoned_count": summoned_count,
        "raised_count": raised_count,
        "respawned_count": respawned_count,
        "bangle_id": bangle_id,
        "killed_monsters": killed_monsters,
        "monster_kills": monster_kills,
        "match_event": str(env.get("match_event", "normal")),
        "reason": str(env.get("reason", "")),
    }


def _evaluate_new_honors(state: dict, stats: dict, gil_earned: int, bangle_post_level: int) -> list:
    """Unlock authentic official Honors/Titles met during this match and persist them in player.json."""
    unlocked = state.setdefault("unlocked_honors", [])
    ts_map = state.setdefault("honor_timestamps", {})
    career = state["career_stats"]
    records = state["records"]
    total_played = records["solo"]["played"] + records["trio"]["played"]
    valid_honors = set(CATALOG["honors"])
    now = int(time.time())
    newly = []

    def grant(hid: int):
        if hid in valid_honors and hid not in unlocked:
            unlocked.append(hid)
            ts_map[str(hid)] = now
            newly.append(hid)

    # First completed match -> Beginner (171101001)
    if total_played >= 1:
        grant(171101001)
    if total_played >= 100:
        grant(171102008)  # Rookie
    if total_played >= 1000:
        grant(171102009)  # Veteran
    # Combat honors
    if stats["kills"] >= 1:
        grant(171102033)  # First Blood
    if stats["kills"] >= 5:
        grant(171102010)  # Ace
    if stats["kills"] >= 10:
        grant(171102011)  # Reaper
    if stats["head_shot_kills"] >= 3:
        grant(171102025)  # Marksman
    if stats["head_shot_kills"] >= 5:
        grant(171102026)  # Headshot Hunter
    # Victory / streak / special honors
    if stats["rank"] == 1:
        if stats["gave_damage"] == 0:
            grant(171102006)  # Pacifist
        if stats["kills"] == 0:
            grant(171102007)  # Phantom
        if career.get("win_streak", 0) >= 3:
            grant(171102014)  # Third Time's the Charm
        if career.get("win_streak", 0) >= 5:
            grant(171102015)  # Too Good to Lose
        if career.get("win_streak", 0) >= 10:
            grant(171102016)  # Untouchable
    # Economy / Exploration / Monsters / Summons
    if gil_earned >= 500:
        grant(171102048)  # Deep Pockets
    if gil_earned >= 1000:
        grant(171102049)  # Moneybags
    if gil_earned >= 2000:
        grant(171102050)  # Midas Touch
    if stats["killed_monsters"] >= 10:
        grant(171102051)  # Monster Masher
    if stats["killed_monsters"] >= 20:
        grant(171102052)  # Monster Slayer
    if stats["killed_monsters"] >= 30:
        grant(171102053)  # Monster Exterminator
    if stats["opened_chests"] >= 10:
        grant(171102059)  # Scavenger
    if stats["opened_chests"] >= 20:
        grant(171102060)  # Treasure Hunter
    if career.get("summons", 0) >= 3:
        grant(171102028)  # Summoner
    if career.get("summons", 0) >= 10:
        grant(171102029)  # Adept Summoner
    if career.get("summons", 0) >= 30:
        grant(171102030)  # Summoner Supreme
    if career.get("moved_distance", 0) >= 100000:
        grant(171102056)  # Marathoner
    # Style mastery Lv. 30 title
    if bangle_post_level >= player_db.MAX_BANGLE_LEVEL and stats["bangle_id"] in MASTER_TITLES:
        grant(MASTER_TITLES[stats["bangle_id"]])

    return newly


def _build_battle_pass_step(sid: int, bp_pre_lvl: int, bp_pre_exp: int, bp_stars_gained: int, bp_post_lvl: int, bp_post_exp: int, extra_acquired=None) -> dict:
    """Build LobbyResultModel.initializeBattlePassData payload with official rewards & challenge progress."""
    sp_rows = CATALOG["season_pass"][str(sid)]
    max_lvl = max(r["level"] for r in sp_rows)
    rewards_by_lvl = {}
    for r in sp_rows:
        lvl = r["level"]
        is_free = (r["reward"] % 1000 == 0)
        for item in r["items"]:
            rewards_by_lvl.setdefault(lvl, []).append({
                "item_id": item["id"],
                "item_type": item["type"],
                "quantity": 1,
                "is_free": is_free,
            })

    levels = list(range(1, max_lvl + 1))
    reward_lvls_sorted = sorted(rewards_by_lvl.keys())
    next_reward_levels = []
    for lvl in levels:
        nxt = next((rl for rl in reward_lvls_sorted if rl >= lvl), max_lvl)
        next_reward_levels.append(nxt)

    bp_reward_indexes = []
    bp_reward_item_ids = []
    bp_reward_item_types = []
    bp_reward_quantities = []
    bp_reward_is_frees = []
    for idx_1based, lvl in enumerate(levels, start=1):
        for it in rewards_by_lvl.get(lvl, []):
            bp_reward_indexes.append(idx_1based)
            bp_reward_item_ids.append(it["item_id"])
            bp_reward_item_types.append(it["item_type"])
            bp_reward_quantities.append(it["quantity"])
            bp_reward_is_frees.append(it["is_free"])

    acquired_ids, acquired_types, acquired_qtys, dup_groups = [], [], [], []
    seen_acq = set()
    if extra_acquired:
        for it in extra_acquired:
            iid = it["item_id"]
            if iid not in seen_acq:
                seen_acq.add(iid)
                acquired_ids.append(iid)
                acquired_types.append(it["item_type"])
                acquired_qtys.append(1)
                dup_groups.append(0)
    if bp_post_lvl > bp_pre_lvl:
        for lvl in range(bp_pre_lvl + 1, bp_post_lvl + 1):
            for it in rewards_by_lvl.get(lvl, []):
                iid = it["item_id"]
                if iid not in seen_acq:
                    seen_acq.add(iid)
                    acquired_ids.append(iid)
                    acquired_types.append(it["item_type"])
                    acquired_qtys.append(it["quantity"])
                    dup_groups.append(0)

    # Challenge progress panels (Daily + Week 1)
    ch_ids, ch_gids, ch_types, ch_actions = [], [], [], []
    ch_meas, ch_ach, ch_sel, ch_vals, ch_cur = [], [], [], [], []
    ch_iids, ch_itypes, ch_iqtys = [], [], []
    for cid, ctype in ((DAILY_CHALLENGE_ID, 1), (WEEKLY_CHALLENGE_IDS[0], 2)):
        for g in _challenge_groups(cid):
            ch_ids.append(cid)
            ch_gids.append(g["group"])
            ch_types.append(ctype)
            ch_actions.append(g["action"])
            ch_meas.append(g["value"])
            ch_ach.append(1)
            ch_sel.append(0)
            ch_vals.append(g["value"])
            ch_cur.append(g["current"])
            ch_iids.append(0)
            ch_itypes.append(33)  # Define.ItemType.BATTLE_PASS_EXP
            ch_iqtys.append(2)

    return {
        "step": RESULT_STEP_BATTLE_PASS,
        "season_id": sid,
        "is_purchased": True,
        "pre_battle_pass_exp": bp_pre_exp,
        "pre_level": bp_pre_lvl,
        "acquired_battle_pass_exp": bp_stars_gained,
        "post_battle_pass_exp": bp_post_exp,
        "post_level": bp_post_lvl,
        "acquired_item_ids_of_battle_pass_reward_master": acquired_ids,
        "acquired_item_types_of_battle_pass_reward_master": acquired_types,
        "acquired_quantities_of_battle_pass_reward_master": acquired_qtys,
        "duplicate_groups": dup_groups,
        "locked_item_ids_of_battle_pass_reward_master": [],
        "locked_item_types_of_battle_pass_reward_master": [],
        "locked_quantities_of_battle_pass_reward_master": [],
        "levels": levels,
        "next_reward_levels": next_reward_levels,
        "battle_pass_reward_indexes": bp_reward_indexes,
        "item_ids_of_battle_pass_reward_type_master": bp_reward_item_ids,
        "item_types_of_battle_pass_reward_type_master": bp_reward_item_types,
        "quantities_of_battle_pass_reward_type_master": bp_reward_quantities,
        "is_frees": bp_reward_is_frees,
        "challenge_ids": ch_ids,
        "challenge_group_ids": ch_gids,
        "challenge_types": ch_types,
        "challenge_action_ids": ch_actions,
        "measurement_values": ch_meas,
        "achievement_counts": ch_ach,
        "selection_counts": ch_sel,
        "values": ch_vals,
        "current_values": ch_cur,
        "item_ids": ch_iids,
        "item_types": ch_itypes,
        "quantities": ch_iqtys,
        "challenge_id_of_challenge_point_reward_master": 0,
        "current_point": 0,
        "previous_reward_point": 0,
        "next_reward_point": 0,
        "item_id_of_challenge_point_reward_master": 0,
        "item_type_of_challenge_point_reward_master": 0,
        "quantity_of_challenge_point_reward_master": 0,
        "battle_pass_exp_item_ids": [],
        "battle_pass_exp_item_types": [],
        "battle_pass_exp_quantities": [],
        "exps": [],
        "current_exps": [],
    }


def _build_bangle_mastery_step(bangle_id: int, pre_lvl: int, pre_exp: int, post_lvl: int, post_exp: int, breakdown: dict) -> dict:
    """Build LobbyResultModel.initializeBangleMasteryData payload."""
    max_lvl = player_db.MAX_BANGLE_LEVEL
    levels = list(range(1, max_lvl + 1))
    min_exps = [1000 * (lvl - 1) for lvl in levels]
    reward_levels = list(range(5, max_lvl, 5)) + [max_lvl]
    next_reward_levels = [next((rl for rl in reward_levels if rl >= lvl), max_lvl) for lvl in levels]

    bm_reward_indexes = list(reward_levels)  # 1-based index == level
    bm_reward_types = [21] * (len(reward_levels) - 1) + [28]
    bm_reward_items = [SKILL_BOOKS[bangle_id]] * (len(reward_levels) - 1) + [MASTER_TITLES[bangle_id]]
    bm_reward_qtys = [1] * len(reward_levels)

    acq_ids, acq_types, acq_qtys, dup_groups = [], [], [], []
    if post_lvl > pre_lvl:
        for rl, itype, iid in zip(reward_levels, bm_reward_types, bm_reward_items):
            if pre_lvl < rl <= post_lvl:
                acq_ids.append(iid)
                acq_types.append(itype)
                acq_qtys.append(1)
                dup_groups.append(0)

    return {
        "step": RESULT_STEP_BANGLE_MASTERY,
        "bangle_id": bangle_id,
        "max_bangle_level": max_lvl,
        "pre_exp": pre_exp,
        "pre_level": pre_lvl,
        "post_exp": post_exp,
        "post_level": post_lvl,
        "changed_exp": breakdown["total"],
        "changed_exp_by_killed_and_assisted_count": breakdown["kills"],
        "changed_exp_by_rank": breakdown["rank"],
        "changed_exp_by_alive_round": breakdown["alive"],
        "changed_exp_by_opened_treasure_box_count": breakdown["chests"],
        "changed_exp_by_killed_head_shot_count": breakdown["headshots"],
        "changed_exp_by_friend_count": breakdown["friends"],
        "levels": levels,
        "min_exps": min_exps,
        "next_reward_levels": next_reward_levels,
        "bangle_mastery_reward_indexes": bm_reward_indexes,
        "item_ids": bm_reward_items,
        "item_types": bm_reward_types,
        "quantities": bm_reward_qtys,
        "acquired_item_ids": acq_ids,
        "acquired_item_types": acq_types,
        "acquired_quantities": acq_qtys,
        "duplicate_groups": dup_groups,
    }


@route("/result/create")
def result_create(req):
    """Consume post-battle stats, update & atomically persist player state, and queue LobbyResultPage steps."""
    state = player_db.load()
    stats = _parse_personal_score_payload(req.get("personal_score", ""))

    bm_id = stats["battle_mode_id"]
    if bm_id == 4 and not state.get("tutorial_match_completed", True):
        state["tutorial_match_completed"] = True
    team_type = stats["team_type"]
    rank = stats["rank"]
    total_players = stats["total_player_count"]
    sid = stats["season_id"]
    bangle_id = stats["bangle_id"]
    is_win = (rank == 1)
    is_top10 = (1 <= rank <= 10)

    # 1. Update persistent Solo/Trio battle records & career stats
    rec_key = "trio" if team_type == 3 else "solo"
    rec = state["records"][rec_key]
    rec["played"] += 1
    if is_win:
        rec["wins"] += 1
    if is_top10:
        rec["top10"] += 1
    rec["kills"] += stats["kills"]
    if not is_win:
        rec["deaths"] += 1
    rec["damage"] += stats["gave_damage"]
    rec["max_damage"] = max(rec["max_damage"], stats["gave_damage"])
    rec["max_kills"] = max(rec["max_kills"], stats["kills"])
    if rec_key == "trio":
        rec["assists"] += stats["assists"]
        rec["revivals"] += stats["raised_count"]
        rec["respawns"] += stats["respawned_count"]

    career = state["career_stats"]
    career["monsters_killed"] = career.get("monsters_killed", 0) + stats["killed_monsters"]
    career["chests_opened"] = career.get("chests_opened", 0) + stats["opened_chests"]
    career["summons"] = career.get("summons", 0) + stats["summoned_count"]
    career["moved_distance"] = career.get("moved_distance", 0) + stats["moved_distance"]
    career["healed_hp"] = career.get("healed_hp", 0) + stats["recovered_hp"]
    if is_win:
        career["win_streak"] = career.get("win_streak", 0) + 1
        career["best_win_streak"] = max(career.get("best_win_streak", 0), career["win_streak"])
        bw = career.setdefault("bangle_wins", {})
        bw[str(bangle_id)] = bw.get(str(bangle_id), 0) + 1
    else:
        career["win_streak"] = 0

    # 2. Compute & persist Gil + Moogle Medals + Player Career XP
    rank_ratio = max(0.0, (total_players - rank) / max(1, total_players - 1))
    gil_earned = max(150, int(150 + 500 * rank_ratio + stats["kills"] * 80 + stats["killed_monsters"] * 25 + stats["alive_sec"] // 4))
    moogle_medals = 1 + (1 if rank <= 5 else 0) + (1 if is_win else 0)
    state["gil"] = int(state.get("gil", 0)) + gil_earned
    state["moogle_medals"] = int(state.get("moogle_medals", 0)) + moogle_medals

    # 3. Compute & persist Bangle Mastery XP
    bm = _bangle_mastery_state(bangle_id)
    bm_pre_lvl, bm_pre_exp = bm["level"], bm["exp"]
    exp_kills = (stats["kills"] * 120) + (stats["assists"] * 45)
    exp_rank = max(80, int(100 + 450 * rank_ratio))
    exp_alive = min(300, max(20, (stats["alive_sec"] // 25) * 25))
    exp_chests = stats["opened_chests"] * 20
    exp_hs = stats["head_shot_kills"] * 60
    exp_friends = 0
    bm_total_gain = max(120, exp_kills + exp_rank + exp_alive + exp_chests + exp_hs + exp_friends)
    max_bm_exp = player_db.MAX_BANGLE_LEVEL * 1000
    bm_post_exp = min(max_bm_exp, bm_pre_exp + bm_total_gain)
    bm_post_lvl = min(player_db.MAX_BANGLE_LEVEL, (bm_post_exp // 1000) + 1)
    bm["exp"] = bm_post_exp
    bm["level"] = bm_post_lvl
    bm_breakdown = {
        "total": bm_total_gain, "kills": exp_kills, "rank": exp_rank,
        "alive": exp_alive, "chests": exp_chests, "headshots": exp_hs, "friends": exp_friends,
    }
    state["total_exp"] = int(state.get("total_exp", 0)) + bm_total_gain

    # Credit any newly unlocked Skill Books into player.json
    if bm_post_lvl > bm_pre_lvl:
        sb_map = state.setdefault("skill_books", {})
        for rl in range(5, player_db.MAX_BANGLE_LEVEL, 5):
            if bm_pre_lvl < rl <= bm_post_lvl:
                sb_id = str(SKILL_BOOKS[bangle_id])
                sb_map[sb_id] = sb_map.get(sb_id, 0) + 1

    # 4. Compute & persist Battle Pass Stars (10 stars = 1 level)
    bp = _battle_pass_state(sid)
    bp_pre_lvl, bp_pre_exp = bp["level"], bp["exp"]
    bp_max_lvl = season_max_level(sid)
    bp_stars_gained = min(10, 2 + (3 if is_win else (2 if rank <= 5 else (1 if is_top10 else 0))) + min(4, stats["kills"]))
    total_stars = bp_pre_exp + bp_stars_gained
    bp_post_lvl = min(bp_max_lvl, bp_pre_lvl + (total_stars // 10))
    bp_post_exp = total_stars % 10 if bp_post_lvl < bp_max_lvl else 0
    bp["level"] = bp_post_lvl
    bp["exp"] = bp_post_exp
    newly_bp_items = []
    if not _is_unlock_all():
        newly_bp_items = _grant_season_pass_items_up_to(state, sid, bp_post_lvl)

    # 5. Compute & persist Rating RP (for Rank Match modes 1 / 8)
    is_rank_match = bm_id in (1, 8)
    rating_step_data = None
    if is_rank_match:
        r_key = str(team_type)
        pre_rp = int(state["ratings"].get(r_key, 1000))
        pre_rid, pre_main, pre_sub, _, _ = _rating_tier(pre_rp)
        rp_kills = min(120, stats["kills"] * 20 + stats["assists"] * 10)
        rp_rank = 100 if is_win else (65 if rank <= 3 else (40 if rank <= 6 else (20 if is_top10 else 5)))
        rp_alive = min(40, max(5, (stats["alive_sec"] // 30) * 5))
        rp_cost = 0 if pre_main <= 2 else -min(25, (pre_main - 2) * 5)
        rp_delta = rp_kills + rp_rank + rp_alive + rp_cost
        post_rp = max(0, pre_rp + rp_delta)
        post_rid, post_main, post_sub, _, _ = _rating_tier(post_rp)
        state["ratings"][r_key] = post_rp
        rating_step_data = {
            "step": RESULT_STEP_RATING,
            "pre_rating": pre_rp,
            "pre_rating_id": pre_rid,
            "pre_main_rank": pre_main,
            "pre_sub_rank": pre_sub,
            "changed_rating": rp_delta,
            "changed_rating_by_killed_and_assisted_count": rp_kills,
            "changed_rating_by_rank": rp_rank,
            "changed_rating_by_alive_round": rp_alive,
            "changed_rating_by_cost": rp_cost,
            "post_rating": post_rp,
            "post_rating_id": post_rid,
            "post_main_rank": post_main,
            "post_sub_rank": post_sub,
            "rating_ids": [r[0] for r in RATING_TABLE],
            "min_ratings": [r[3] for r in RATING_TABLE],
            "main_ranks": [r[1] for r in RATING_TABLE],
            "sub_ranks": [r[2] for r in RATING_TABLE],
            "ranking": 0,
            "border_ranking": 100,
            "is_exemption": (rp_cost == 0),
        }

    # 6. Evaluate & persist newly unlocked official Honors / Achievements
    newly_honors = _evaluate_new_honors(state, stats, gil_earned, bm_post_lvl)

    # 7. Deterministic Monster Data Pieces (post-battle Secret Box / Loot Box draws removed!)
    piece_pool = SEASON_DATA_PIECES.get(sid, SEASON_DATA_PIECES[4])
    pieces_map = state.setdefault("monster_pieces", {})
    box_cosmetic_drops = []

    # Monster kills & dropped Data Pieces
    m_ids, m_kills = [], []
    mp_indexes, mp_item_ids, mp_item_types, mp_qtys = [], [], [], []
    for m_idx, (mid, mcnt) in enumerate(sorted(stats["monster_kills"].items()), start=1):
        m_ids.append(mid)
        m_kills.append(mcnt)
        piece_id = piece_pool[(m_idx - 1) % len(piece_pool)]
        drop_qty = max(1, min(10, mcnt))
        pieces_map[str(piece_id)] = pieces_map.get(str(piece_id), 0) + drop_qty
        mp_indexes.append(m_idx)
        mp_item_ids.append(piece_id)
        mp_item_types.append(23)
        mp_qtys.append(drop_qty)

    # 8. Persist match history entry & save player.json atomically!
    player_db.record_match({
        "battle_mode_id": bm_id,
        "team_type": team_type,
        "battle_map_id": stats["battle_map_id"],
        "battle_environment": stats["battle_environment"],
        "season_id": sid,
        "bangle_id": bangle_id,
        "rank": rank,
        "total_players": total_players,
        "kills": stats["kills"],
        "assists": stats["assists"],
        "gave_damage": stats["gave_damage"],
        "killed_monsters": stats["killed_monsters"],
        "alive_sec": stats["alive_sec"],
        "gil_earned": gil_earned,
        "bangle_exp_earned": bm_total_gain,
        "battle_pass_stars": bp_stars_gained,
        "new_honors": newly_honors,
        "match_event": stats["match_event"],
    })

    # 9. Build multi-step official LobbyResultPage session
    av = current_avatar_fields()
    _, home_emotes = emote_slots(0)
    first_emote = CATALOG["emotes"][0] if CATALOG["emotes"] else 0
    if isinstance(first_emote, dict):
        first_emote = first_emote.get("id", 0)
    emote_id = next((e for e in home_emotes if e), first_emote)
    team_score_step = {
        "step": RESULT_STEP_TEAM_SCORE,
        "st_player_ids": [player_db.current_player_id()],
        "names": [state["name"]],
        "killed_counts": [stats["kills"]],
        "gave_damages": [stats["gave_damage"]],
        "alive_secs": [stats["alive_sec"]],
        "raised_counts": [stats["raised_count"]],
        "nameplate_ids": [state["pennant_item_id"]],
        "assisted_counts": [stats["assists"]],
        "head_shot_rates": [stats["head_shot_rate"]],
        "hit_rates": [stats["hit_rate"]],
        "moved_distances": [stats["moved_distance"]],
        "received_damages": [stats["received_damage"]],
        "recovered_hps": [stats["recovered_hp"]],
        "killed_monster_counts": [stats["killed_monsters"]],
        "summoned_counts": [stats["summoned_count"]],
        "respawned_counts": [stats["respawned_count"]],
        # Control match fallbacks
        "died_counts": [0 if is_win else 1],
        "defensive_killed_counts": [0],
        "offensive_killed_counts": [stats["kills"]],
        "defensive_gave_damages": [0],
        "offensive_gave_damages": [stats["gave_damage"]],
        # 3D avatar & facial data
        "avatar_ids": [av["avatar_id"]],
        "head_item_ids": [av["head_item_id"]],
        "hair_item_ids": [av["hair_item_id"]],
        "body_item_ids": [av["body_item_id"]],
        "facial_attachment_item_ids": [av["facial_attachment_item_id"]],
        "back_bling_item_ids": [av["back_bling_item_id"]],
        "head_attachment_item_ids": [av["head_attachment_item_id"]],
        "sexes": [av["sex"]],
        "item_ids_of_emote": [emote_id],
        "voice_preset_ids": [av["voice_preset_id"]],
        "face_item_ids": [av["face_item_id"]],
        "eyebrow_item_ids": [av["eyebrow_item_id"]],
        "eye_item_ids": [av["eye_item_id"]],
        "nose_item_ids": [av["nose_item_id"]],
        "mouth_item_ids": [av["mouth_item_id"]],
        "hair_color_ids": [av["hair_color_id"]],
        "left_eye_color_ids": [av["left_eye_color_id"]],
        "right_eye_color_ids": [av["right_eye_color_id"]],
        "skin_color_ids": [av["skin_color_id"]],
        "contour_ids": [av["contour_id"]],
        "item_ids_of_honor": [state["honor_item_id"]],
        "grades_of_honor": [1 if state["honor_item_id"] else 0],
        "item_ids_of_pennant": [state["pennant_item_id"]],
        "is_friends": [False],
        "is_friend_requestings": [False],
        "player_statuses": [1],
        # Newly unlocked Honors / Achievements popup banner
        "acquired_item_ids_of_honor": newly_honors,
        "acquired_grades_of_honor": [1] * len(newly_honors),
        "challenge_action_ids": [0] * len(newly_honors),
        "measurement_values": [0] * len(newly_honors),
        "achievement_counts": [0] * len(newly_honors),
        "selection_counts": [0] * len(newly_honors),
        "changed_point": 0,
        "pre_point": 0,
        "post_point": 0,
    }

    battle_pass_step = _build_battle_pass_step(
        sid, bp_pre_lvl, bp_pre_exp, bp_stars_gained, bp_post_lvl, bp_post_exp,
        extra_acquired=newly_bp_items,
    )
    bangle_step = _build_bangle_mastery_step(bangle_id, bm_pre_lvl, bm_pre_exp, bm_post_lvl, bm_post_exp, bm_breakdown)

    # Post-battle flow: Score/XP/Level -> Rating (if ranked) -> Season Pass -> Style Mastery -> Done.
    # No Secret Box / Loot Box draw screen (anti-gacha preservation).
    steps = [team_score_step]
    if rating_step_data is not None:
        steps.append(rating_step_data)
    steps.append(battle_pass_step)
    steps.append(bangle_step)
    steps.append({"step": RESULT_STEP_COMPLETED})

    _PENDING_RESULT[player_db.current_player_id()] = {
        "load_data": {
            "battle_mode_id": bm_id,
            "team_type": team_type,
            "rank": rank,
            "battle_map_id": stats["battle_map_id"],
            "battle_environment": stats["battle_environment"],
            "total_player_count": total_players,
        },
        "steps": steps,
        "seek_idx": 0,
    }
    print(
        f"         [RESULT] saved match pid={player_db.current_player_id()} rank={rank}/{total_players} kills={stats['kills']} "
        f"dmg={stats['gave_damage']} gil=+{gil_earned} bp=Lv{bp_pre_lvl}.{bp_pre_exp}->Lv{bp_post_lvl}.{bp_post_exp} "
        f"bangle{bangle_id}=Lv{bm_pre_lvl}->Lv{bm_post_lvl} honors={newly_honors} "
        f"bp_items=+{len(newly_bp_items)} box_cosmetics={box_cosmetic_drops}",
        flush=True,
    )
    return {}


@route("/result/load")
def result_load(req):
    pending = _PENDING_RESULT.get(player_db.current_player_id())
    data = dict(pending["load_data"]) if pending else {
        "battle_mode_id": 2, "team_type": 1, "rank": 1,
        "battle_map_id": 1, "battle_environment": 1, "total_player_count": 16,
    }
    data.update(resources())
    return data


@route("/result/seek")
def result_seek(req):
    pending = _PENDING_RESULT.get(player_db.current_player_id())
    if not pending:
        return {"step": RESULT_STEP_COMPLETED}
    idx = pending["seek_idx"]
    steps = pending["steps"]
    if idx < len(steps):
        pending["seek_idx"] = idx + 1
        return steps[idx]
    return {"step": RESULT_STEP_COMPLETED}


@route("/result/finish")
def result_finish(req):
    _PENDING_RESULT.pop(player_db.current_player_id(), None)
    return {"moogle_shop_type": 0}
