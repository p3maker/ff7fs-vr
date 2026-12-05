"""Build emulador/server/data/catalog.json: every cosmetic/unlockable the client can display.

Sources are the DataTables dumped by tools/dump_masters.py (work/masters_json/). Items whose
mesh/material/sequence assets are absent from every mounted pak are dropped, because the
client crashes natively when it tries to load a missing avatar/weapon/vehicle mesh.

Run after tools/dump_masters.py:
    python tools/build_catalog.py      # 1.0.28 -> emulador/server/data/catalog.json
    (1.0.25: --masters work/masters_json --asset-index work/asset_index.json --out <file>)
"""
import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MASTERS = ROOT / "build" / "data" / "masters_json"
ASSET_INDEX = ROOT / "build" / "data" / "asset_index.json"
OUT = ROOT / "build" / "data" / "catalog.json"

ITEM_TYPE_IDS = {  # EItemType (DataTable) -> Define.ItemType (Lua / wire protocol)
    "EItemType::Avatar": 10, "EItemType::Vehicle": 12, "EItemType::ChocoboAvatar": 16,
    "EItemType::Voice": 24, "EItemType::Emote": 25, "EItemType::Bgm": 26,
    "EItemType::WeaponSkin": 27, "EItemType::Honor": 28, "EItemType::Penntant": 29,
    "EItemType::VehicleSkin": 31, "EItemType::WeaponSkinTheme": 32,
    "EItemType::SummonSkin": 36, "EItemType::Effect": 39, "EItemType::Facial": 10,
}


def rows(table):
    return json.loads((MASTERS / f"{table}.json").read_text(encoding="utf-8"))["rows"]


def main() -> int:
    global MASTERS
    parser = argparse.ArgumentParser()
    parser.add_argument("--masters", type=Path, default=MASTERS)
    parser.add_argument("--asset-index", type=Path, default=ASSET_INDEX)
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args()
    MASTERS = args.masters
    out = args.out
    assets = set(json.loads(args.asset_index.read_text()))

    def present(*values):
        for v in values:
            items = v if isinstance(v, list) else [v]
            for it in items:
                path = it.get("path") if isinstance(it, dict) else it
                if not path or path == "None" or not path.startswith("/Game/"):
                    continue
                if "Game/Content/" + path[6:].split(".")[0] + ".uasset" not in assets:
                    return False
        return True

    items = rows("ItemMaster")
    rarity = {int(k): v.get("Rarity", 1) for k, v in items.items()}
    item_type = {int(k): ITEM_TYPE_IDS.get(v["ItemType"]) for k, v in items.items()}

    catalog = {"rarity": rarity, "item_type": {k: v for k, v in item_type.items() if v}}

    # Avatar parts (head/hair/body/back bling/attachments), per sex
    avatar = []
    for k, r in rows("AvatarItemMaster").items():
        if not present(r["LowMeshPath"], r["HighMeshPath"], r["LowMaterialPaths"], r["HighMaterialPaths"]):
            continue
        if int(k) not in rarity:
            continue
        avatar.append({"id": int(k), "parts": r["PartsType"].split("::")[1], "sex": r["PartsSex"],
                       "base": r.get("BaseItemId", 0)})
    catalog["avatar"] = sorted(avatar, key=lambda a: a["id"])

    facial = []
    for k, r in rows("FacialItemMaster").items():
        if present(r["LowMeshPath"], r["HighMeshPath"]):
            facial.append({"id": int(k), "parts": r["PartsType"].split("::")[1], "sex": r["PartsSex"]})
    catalog["facial"] = sorted(facial, key=lambda a: a["id"])

    # Character customization (lobby/appearance/load): facial presets (face/eyebrows/eyes/nose/mouth
    # choices per preset, face contours) and the facial colors. FacialColorMaster only holds the
    # color code; which part a color belongs to was server data, so it follows the id ranges
    # (1-13 hair tints, 14-27 eye colors, 28-37 skin tones; 38-40 were appended later: green/teal
    # hair and black eyes). Colors are sent linear, like StFacialColorMaster.GetFacialLinearColor.
    facial_ids = {f["id"]: f for f in catalog["facial"]}
    catalog["facial_presets"] = [
        {"preset": r["PresetId"], "item": r["ItemId"], "parts": facial_ids[r["ItemId"]]["parts"],
         "sex": facial_ids[r["ItemId"]]["sex"], "contours": r["ContourIds"]}
        for _, r in sorted(rows("FacialPresetItemMaster").items(), key=lambda kv: int(kv[0]))
        if r["ItemId"] in facial_ids]

    def color_part(color_id):  # Define.CharacterPartsColorType: EYES 1, HAIR 2, SKIN 3
        if color_id <= 13 or color_id in (38, 40):
            return 2
        if color_id <= 27 or color_id == 39:
            return 1
        return 3

    # Verified in libUE4.so 1.0.28 StFacialColorMaster::GetFacialLinearColor (0x61d99c4):
    # the game converts hex ColorCode via straight byte / 255.0f (ReinterpretAsLinear), NOT sRGB^2.4.
    catalog["facial_colors"] = [
        {"id": r["FacialColorId"], "part": color_part(r["FacialColorId"]),
         "rgb": [round(int(r["ColorCode"][i:i + 2], 16) / 255.0, 6) for i in (0, 2, 4)]}
        for r in sorted(rows("FacialColorMaster").values(), key=lambda r: r["FacialColorId"])]

    catalog["effects"] = sorted(
        ({"id": int(k), "type": r["EffectType"].split("::")[1]} for k, r in rows("EffectItemMaster").items()
         if present(r["EffectClass"]) and int(k) in rarity),
        key=lambda e: e["id"])

    catalog["emotes"] = sorted(int(k) for k, r in rows("EmoteItemMaster").items()
                               if present(r["LevelSequence"]) and int(k) in rarity)

    # Voice lines: SoundMasterKey "Voice_<preset>_<Type>_<n>" -> VoiceType 1/2/3
    voice_types = {"DescentStart": 1, "TargetKill": 2, "ResultWin": 3}
    voice_lines = defaultdict(lambda: defaultdict(list))
    for k, r in rows("SoundItemMaster").items():
        parts = r["SoundMasterKey"].split("_")
        if k.startswith("95") and len(parts) == 4 and parts[2] in voice_types and int(k) in rarity:
            voice_lines[int(parts[1])][voice_types[parts[2]]].append(int(k))
    catalog["voice_presets"] = [{"id": r["PresetId"], "sex": r["Sex"], "default": r["bIsDefault"],
                                 "currency_item_id": r["CurrencyItemId"], "currency_quantity": r["CurrencyQuantity"],
                                 "types": {t: sorted(ids) for t, ids in sorted(voice_lines[r["PresetId"]].items())}}
                                for r in sorted(rows("VoicePresetMaster").values(), key=lambda r: r["PresetId"])]

    catalog["honors"] = sorted(k for k, t in item_type.items() if t == 28)
    catalog["pennants"] = sorted(int(k) for k in rows("PennantItemMaster") if int(k) in rarity)
    catalog["bgms"] = sorted(k for k, t in item_type.items() if t == 26)

    weapons = rows("WeaponItemMaster")
    weapon_series = rows("WeaponSeriesMaster")
    skins_by_series = defaultdict(list)
    for k, r in rows("WeaponSkinMaster").items():
        if int(k) in rarity and present(r.get("HighMeshPath"), r.get("LowMeshPath")):
            skins_by_series[r["TargetWeaponSeriesId"]].append((int(k), r["IsDefault"]))
    weapon_list = []
    for k, r in weapons.items():
        skins = sorted(skins_by_series.get(r["WeaponSeriesId"], []))
        if not skins:
            continue
        default = next((s for s, d in skins if d), skins[0][0])
        is_skinnable = bool(weapon_series.get(str(r["WeaponSeriesId"]), {}).get("IsSkinnable", True))
        weapon_list.append({"id": int(k), "series": r["WeaponSeriesId"],
                            "type": r["WeaponType"].split("::")[1], "base_type": r["WeaponBaseType"].split("::")[1],
                            "skinnable": is_skinnable,
                            "default_skin": default, "skins": [s for s, _ in skins]})
    catalog["weapons"] = sorted(weapon_list, key=lambda w: w["id"])

    vehicle_skins = defaultdict(list)
    for k, r in rows("VehicleSkinItemMaster").items():
        if present(r["MeshPath"], r["MaterialPath"]) and int(k) in rarity:
            vehicle_skins[r["VehicleItemId"]].append(int(k))
    catalog["vehicles"] = [{"id": int(k), "skins": sorted(vehicle_skins.get(int(k), [int(k)]))}
                           for k in rows("VehicleMaster")]

    catalog["summon_skins"] = [{"id": int(k), "summon_type": r["SummonType"].split("::")[1], "initial": r["InitialSkin"]}
                               for k, r in rows("SummonSkinItemMaster").items()]

    catalog["chocobo_avatar"] = sorted(
        ({"id": int(k), "type": r["Type"].split("::")[1]} for k, r in rows("ChocoboAvatarItemMaster").items()
         if present(r["MeshPath"], r["MaterialPath"], r["SecondMeshPath"], r["ThirdMeshPath"]) and int(k) in rarity),
        key=lambda c: c["id"])

    catalog["bangles"] = [{"id": r["BangleId"], "type": r["BangleType"].split("::")[1], "feature": r["BangleFeature"],
                           "abilities": r["BangleMateriais"], "skills": r["BangleSkills"], "melee": r["MeleeItemId"]}
                          for r in rows("BangleMaster").values() if r["bIsAvailable"]]

    catalog["home_backgrounds"] = sorted(int(k) for k in rows("HomeBackgroundMaster"))
    catalog["chocobo_colors"] = sorted(int(k) for k in rows("ChocoboColorMaster"))
    catalog["chocobo_appearances"] = sorted(int(k) for k in rows("ChocoboAppearanceMaster"))

    # Item shop: only items that have a shop banner icon (T_ShopItemMedium_<id> /
    # T_ShopAvatarSkinIconSmall_<id>); product ids are the official ItemShopProduct ids whose
    # localized name matches the item name, so the client shows the original product names.
    text = rows("TextMaster_EN")

    def text_of(key):
        value = text.get(key, {}).get("Text")
        return value.get("src") if isinstance(value, dict) else value

    products_by_name = defaultdict(list)
    for key in text:
        m = re.match(r"ItemShopProduct_(\d+)_Name$", key)
        if m:
            products_by_name[text_of(key)].append(int(m.group(1)))
    shop_icons = defaultdict(set)
    for path in assets:
        m = re.search(r"ItemIcon/Frames/T_(ShopItemMedium|ShopAvatarSkinIconSmall)_(\d+)\.uasset$", path)
        if m:
            shop_icons[m.group(1)].add(int(m.group(2)))
    owned_ids = ({a["id"] for a in catalog["avatar"]} | set(catalog["emotes"]) | {c["id"] for c in catalog["chocobo_avatar"]}
                 | {s for w in catalog["weapons"] for s in w["skins"]} | {s for v in catalog["vehicles"] for s in v["skins"]})
    shop = []
    used_products = set()
    for size, kind in ((2, "ShopItemMedium"), (3, "ShopAvatarSkinIconSmall")):
        for item_id in sorted(shop_icons[kind]):
            if item_id not in rarity or (item_type.get(item_id) and item_id not in owned_ids and item_type[item_id] != 32):
                continue
            name = text_of(f"Item_{item_id}_Name") or ""
            candidates = [p for n in (name, name.rstrip(" ♂♀")) for p in products_by_name.get(n, []) if p not in used_products]
            product_id = candidates[0] if candidates else 900000 + len(shop)
            used_products.add(product_id)
            shop.append({"product": product_id, "item": item_id, "type": item_type.get(item_id) or 10, "size": size})
    catalog["shop"] = shop

    # Season pass: BattlePassReward_<S><LLL><NNN>_Name (season S, level LLL) -> items with the same name
    items_by_name = defaultdict(list)
    for key in text:
        m = re.match(r"Item_(\d+)_Name$", key)
        if m and int(m.group(1)) in rarity and item_type.get(int(m.group(1))):
            items_by_name[text_of(key)].append(int(m.group(1)))
    avatar_sex = {a["id"]: a["sex"] for a in catalog["avatar"]}
    # Define.BattlePassBannerSize: LARGE (1) -> T_BattlePassItem_<id>, DOUBLE_LARGE (3) -> T_BattlePassItemLarge_<id>
    bp_banner = {}
    for path in assets:
        m = re.search(r"ItemIcon/Frames/T_BattlePassItem(Large)?_(\d+)\.uasset$", path)
        if m:
            bp_banner[int(m.group(2))] = 3 if m.group(1) else 1
    # Reward names sometimes differ from item names only in spacing ("To Each Battlefield(Ex)")
    items_by_squeezed_name = defaultdict(list)
    for item_name, ids in items_by_name.items():
        items_by_squeezed_name[item_name.replace(" ", "")].extend(ids)
    season_pass = defaultdict(list)
    for key in sorted(text):
        m = re.match(r"BattlePassReward_(\d)(\d{3})(\d{3})_Name$", key)
        if not m:
            continue
        name = text_of(key) or ""
        matches = (items_by_name.get(name) or [i for n in (name + " ♂", name + " ♀") for i in items_by_name.get(n, [])]
                   or items_by_squeezed_name.get(name.replace(" ", ""), []))
        matches = [i for i in matches if i in owned_ids or item_type[i] in (28, 29, 26, 36)]
        if not matches:
            continue
        season_pass[int(m.group(1))].append({
            "reward": int(m.group(1) + m.group(2) + m.group(3)), "level": int(m.group(2)),
            "items": [{"id": i, "type": item_type[i], "sex": avatar_sex.get(i, 0) if avatar_sex.get(i) in (1, 2) else 0,
                       "banner": bp_banner.get(i, 2)} for i in matches]})
    catalog["season_pass"] = {str(s): r for s, r in sorted(season_pass.items())}

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(catalog, separators=(",", ":")), encoding="utf-8")
    for key, value in catalog.items():
        if isinstance(value, list):
            print(f"  {key}: {len(value)}")
    print(f"Wrote {out} ({out.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
