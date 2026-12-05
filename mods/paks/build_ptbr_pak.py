"""Build build/mods/pakchunk9981_ptbr-Android_ASTC_P.pak (PT-BR TextMaster).

Merges the official Portuguese (Brazil) DT_TextMaster from the user's own
the v1.0.28 XAPK (10,640 officially translated strings) onto the complete
Season 1-5 EN/DT_TextMaster schema from game/ff7fs-1.0.28-dlc.zip (pakchunk9988,
26,773 rows), keeping EN as a clean fallback for post-S1 DLC keys that were left
empty in PT, plus optional authorial PT-BR overrides from patches/ptbr_overrides.json.
"""
from __future__ import annotations

import argparse
import io
import json
import struct
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bootstrap.extract_keys import find_dlc_zip, find_xapk, get_keys  # noqa: E402
from mods.paks.dump_masters import Reader, parse_datatable, parse_summary, read_tag, read_text  # noqa: E402
from mods.paks.nested_pak import open_dlc_pak, open_obb_pak  # noqa: E402
from mods.paks.pak_v9 import build_unencrypted_pak_v9  # noqa: E402

OUT_PAK = ROOT / "build" / "mods" / "pakchunk9981_ptbr-Android_ASTC_P.pak"
OVERRIDES_PATH = ROOT / "patches" / "ptbr_overrides.json"


def encode_fstring(s: str) -> bytes:
    if not s:
        return struct.pack("<i", 0)
    if all(ord(c) < 128 for c in s):
        b = s.encode("ascii") + b"\x00"
        return struct.pack("<i", len(b)) + b
    u16 = s.encode("utf-16-le") + b"\x00\x00"
    return struct.pack("<i", -(len(u16) // 2)) + u16


def encode_ftext_base(row_name: str, text: str) -> bytes:
    return (
        struct.pack("<Ib", 0, 0)
        + encode_fstring("DT_TextMaster")
        + encode_fstring(f"{row_name}_Text")
        + encode_fstring(text)
    )


def _skip_datatable_header(r: Reader) -> None:
    while True:
        tag = read_tag(r)
        if tag is None:
            break
        r.p += tag["size"]
    r.i32()


def extract_pt_payloads(pt_uasset: bytes, pt_uexp: bytes) -> tuple[dict[str, bytes], dict[str, str]]:
    names = parse_summary(pt_uasset)
    r = Reader(pt_uexp, names)
    _skip_datatable_header(r)
    count = r.i32()
    raw_out: dict[str, bytes] = {}
    txt_out: dict[str, str] = {}
    for _ in range(count):
        row_name = r.fname()
        while True:
            tag = read_tag(r)
            if tag is None:
                break
            val_start = r.p
            val_end = val_start + tag["size"]
            if tag["name"] == "Text" and tag["type"] == "TextProperty":
                parsed = read_text(r)
                src = parsed.get("src", "") if isinstance(parsed, dict) else (parsed or "")
                if src:
                    raw_out[row_name] = pt_uexp[val_start:val_end]
                    txt_out[row_name] = src
            r.p = val_end
    return raw_out, txt_out


def splice_pt_datatable(
    en_uasset: bytes,
    en_uexp: bytes,
    pt_uasset: bytes,
    pt_uexp: bytes,
    overrides: dict[str, str] | None = None,
) -> tuple[bytes, bytes, dict[str, int]]:
    from collections import Counter

    pt_payloads, pt_texts = extract_pt_payloads(pt_uasset, pt_uexp)
    overrides = overrides or {}
    names = parse_summary(en_uasset)

    r0 = Reader(en_uexp, names)
    _skip_datatable_header(r0)
    count0 = r0.i32()
    en_to_pt_cnt: dict[str, Counter] = {}
    for _ in range(count0):
        rn = r0.fname()
        while True:
            tag = read_tag(r0)
            if tag is None:
                break
            vend = r0.p + tag["size"]
            if tag["name"] == "Text" and tag["type"] == "TextProperty" and rn in pt_texts:
                parsed = read_text(r0)
                es = parsed.get("src", "") if isinstance(parsed, dict) else (parsed or "")
                if es:
                    en_to_pt_cnt.setdefault(es, Counter())[pt_texts[rn]] += 1
            r0.p = vend
    en_to_official_pt = {es: cnt.most_common(1)[0][0] for es, cnt in en_to_pt_cnt.items()}

    r = Reader(en_uexp, names)
    _skip_datatable_header(r)
    count = r.i32()

    out = bytearray()
    out.extend(en_uexp[: r.p])

    stats = {"total": count, "override": 0, "official_pt": 0, "reused_pt": 0, "en_fallback": 0, "empty": 0}
    for _ in range(count):
        row_name_start = r.p
        row_name = r.fname()
        out.extend(en_uexp[row_name_start : r.p])

        while True:
            tag_start = r.p
            tag = read_tag(r)
            if tag is None:
                out.extend(en_uexp[tag_start : r.p])
                break
            val_start = r.p
            val_end = val_start + tag["size"]
            if tag["name"] == "Text" and tag["type"] == "TextProperty":
                parsed_en = read_text(r)
                en_src = parsed_en.get("src", "") if isinstance(parsed_en, dict) else (parsed_en or "")
                r.p = val_end

                if row_name in overrides and overrides[row_name]:
                    new_payload = encode_ftext_base(row_name, overrides[row_name])
                    stats["override"] += 1
                elif row_name in pt_payloads:
                    new_payload = pt_payloads[row_name]
                    stats["official_pt"] += 1
                elif en_src and en_src in en_to_official_pt:
                    new_payload = encode_ftext_base(row_name, en_to_official_pt[en_src])
                    stats["reused_pt"] += 1
                else:
                    new_payload = en_uexp[val_start:val_end]
                    if en_src:
                        stats["en_fallback"] += 1
                    else:
                        stats["empty"] += 1

                tag_bytes = bytearray(en_uexp[tag_start:val_start])
                struct.pack_into("<i", tag_bytes, 16, len(new_payload))
                out.extend(tag_bytes)
                out.extend(new_payload)
            else:
                r.p = val_end
                out.extend(en_uexp[tag_start:val_end])

    assert en_uexp[r.p :] == b"\xc1\x83\x2a\x9e", f"Unexpected uexp tail: {en_uexp[r.p:].hex()}"
    out.extend(b"\xc1\x83\x2a\x9e")
    new_uexp = bytes(out)

    new_ua = bytearray(en_uasset)
    en_pkg = b"/Game/Master/Localize/EN/DT_TextMaster\x00"
    pt_pkg = b"/Game/Master/Localize/PT/DT_TextMaster\x00"
    p_en = en_uasset.find(en_pkg)
    p_pt = pt_uasset.find(pt_pkg)
    assert p_en >= 0 and p_pt >= 0, "Package path not found in DT_TextMaster.uasset"
    pt_hash = pt_uasset[p_pt + len(pt_pkg) : p_pt + len(pt_pkg) + 4]
    new_ua[p_en : p_en + len(pt_pkg)] = pt_pkg
    new_ua[p_en + len(pt_pkg) : p_en + len(pt_pkg) + 4] = pt_hash

    old_serial = struct.pack("<q", len(en_uexp) - 4)
    old_bulk = struct.pack("<q", len(en_uasset) + len(en_uexp) - 4)
    ss_hits = [i for i in range(len(en_uasset) - 8) if en_uasset[i : i + 8] == old_serial]
    bo_hits = [i for i in range(len(en_uasset) - 8) if en_uasset[i : i + 8] == old_bulk]
    assert len(ss_hits) == 1 and len(bo_hits) == 1, f"Ambiguous size fields: ss={ss_hits} bo={bo_hits}"
    struct.pack_into("<q", new_ua, ss_hits[0], len(new_uexp) - 4)
    struct.pack_into("<q", new_ua, bo_hits[0], len(new_ua) + len(new_uexp) - 4)
    new_uasset = bytes(new_ua)

    verify_dt = parse_datatable(new_uasset, new_uexp)
    assert len(verify_dt["rows"]) == count, f"Row count mismatch: {len(verify_dt['rows'])} != {count}"
    return new_uasset, new_uexp, stats


def build_ptbr_pak(
    out_pak: Path = OUT_PAK,
    xapk_path: Path | None = None,
    dlc_path: Path | None = None,
    overrides_path: Path = OVERRIDES_PATH,
) -> Path:
    xapk = xapk_path or find_xapk()
    dlc = dlc_path or find_dlc_zip()
    keys = get_keys(xapk)

    obb = open_obb_pak(xapk, key=keys.pak_key)
    pt_ua = obb.read("Game/Content/Master/Localize/PT/DT_TextMaster.uasset")
    pt_ue = obb.read("Game/Content/Master/Localize/PT/DT_TextMaster.uexp")

    pak9988 = open_dlc_pak("pakchunk9988-Android_ASTC_P.pak", dlc_zip=dlc, key=keys.pak_key)
    if pak9988 is None:
        raise FileNotFoundError(f"pakchunk9988-Android_ASTC_P.pak not found inside {dlc}")
    en_ua = pak9988.read("EN/DT_TextMaster.uasset")
    en_ue = pak9988.read("EN/DT_TextMaster.uexp")

    overrides: dict[str, str] = {}
    if overrides_path.is_file():
        raw = json.loads(overrides_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            overrides = {str(k): str(v) for k, v in raw.items() if isinstance(v, str) and v}

    new_ua, new_ue, stats = splice_pt_datatable(en_ua, en_ue, pt_ua, pt_ue, overrides=overrides)
    files = {
        "Game/Content/Master/Localize/PT/DT_TextMaster.uasset": new_ua,
        "Game/Content/Master/Localize/PT/DT_TextMaster.uexp": new_ue,
    }
    out_pak.parent.mkdir(parents=True, exist_ok=True)
    build_unencrypted_pak_v9("../../../", files, out_pak)
    print(
        f"[build_ptbr_pak] Wrote {out_pak} ({out_pak.stat().st_size:,} B) — "
        f"total={stats['total']} pt_official={stats['official_pt']} "
        f"pt_reused={stats['reused_pt']} pt_override={stats['override']} en_fallback={stats['en_fallback']}",
        flush=True,
    )
    return out_pak


def main() -> int:
    parser = argparse.ArgumentParser(description="Build pakchunk9981_ptbr-Android_ASTC_P.pak")
    parser.add_argument("--out", type=Path, default=OUT_PAK)
    args = parser.parse_args()
    build_ptbr_pak(out_pak=args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
