"""Build build/mods/pakchunk9978_nativebots-Android_ASTC_P.pak from the v1.0.28 XAPK.

Preserves the shipped 40/30 percent DiveRate table (`DT_BotSettingByMapMaster`)
so native AI balancing owns the physical/virtual candidate lifecycle cleanly.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bootstrap.extract_keys import find_xapk, get_keys  # noqa: E402
from mods.paks.dump_masters import parse_datatable  # noqa: E402
from mods.paks.nested_pak import open_obb_pak  # noqa: E402
from mods.paks.pak_v9 import Pak, build_unencrypted_pak_v9  # noqa: E402

ASSET = "Game/Content/Master/Common/DT_BotSettingByMapMaster"
OUT = ROOT / "build" / "mods" / "pakchunk9978_nativebots-Android_ASTC_P.pak"


def build_native_bots_pak(xapk_path: Path | None = None, out_path: Path = OUT) -> Path:
    xapk = xapk_path or find_xapk()
    key = get_keys(xapk).pak_key
    with open_obb_pak(xapk, key=key) as source:
        asset = source.read(ASSET + ".uasset")
        uexp = source.read(ASSET + ".uexp")
    original = parse_datatable(asset, uexp)
    if original["rows"] != {"1": {"MapId": 1, "DiveRate": 40}, "3": {"MapId": 3, "DiveRate": 30}}:
        raise ValueError("Unexpected DT_BotSettingByMapMaster table (expected v1.0.28 40/30)")
    files = {ASSET + ".uasset": asset, ASSET + ".uexp": uexp}
    build_unencrypted_pak_v9("../../../", files, out_path)
    with Pak(out_path) as verify:
        if verify.mount != "../../../" or set(verify.entries) != set(files):
            raise ValueError("Unexpected output pak contents")
        for path, data in files.items():
            if verify.read(path) != data:
                raise ValueError("Pak round-trip mismatch")
    print(f"[build_native_bots_pak] Wrote {out_path.name} ({out_path.stat().st_size:,} B)")
    return out_path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--xapk", type=Path, default=None)
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args()
    build_native_bots_pak(xapk_path=args.xapk, out_path=args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
