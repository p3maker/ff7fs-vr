"""Index every mounted UE4 asset path across pakchunk0 (XAPK) and the 35 DLC paks.

Outputs build/data/asset_index.json so build_catalog.py drops any item whose
mesh/material/sequence assets are absent from the mounted paks.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bootstrap.extract_keys import find_dlc_zip, find_xapk, get_keys  # noqa: E402
from mods.paks.dump_masters import PAK_ORDER, PATCH_PAKS_1028  # noqa: E402
from mods.paks.nested_pak import open_dlc_pak, open_obb_pak  # noqa: E402

OUT_PATH = ROOT / "build" / "data" / "asset_index.json"


def build_asset_index(
    xapk_path: Path | None = None,
    dlc_path: Path | None = None,
    out_path: Path = OUT_PATH,
) -> int:
    xapk = xapk_path or find_xapk()
    dlc = dlc_path or find_dlc_zip()
    key = get_keys(xapk).pak_key
    assets: set[str] = set()
    for pak_name in PAK_ORDER + PATCH_PAKS_1028:
        if pak_name.startswith("pakchunk0-"):
            pak = open_obb_pak(xapk, key=key)
        else:
            pak = open_dlc_pak(pak_name, dlc_zip=dlc, key=key)
            if pak is None:
                continue
        try:
            prefix = pak.mount.replace("../../../", "")
            assets.update(prefix + name for name in pak.entries)
        finally:
            pak.close()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(sorted(assets)), encoding="utf-8")
    print(f"[build_asset_index] Wrote {out_path} ({len(assets):,} assets)")
    return len(assets)


def main() -> int:
    parser = argparse.ArgumentParser(description="Build build/data/asset_index.json from game/*.zip.")
    parser.add_argument("--xapk", type=Path, default=None)
    parser.add_argument("--dlc", type=Path, default=None)
    parser.add_argument("--out", type=Path, default=OUT_PATH)
    args = parser.parse_args()
    build_asset_index(xapk_path=args.xapk, dlc_path=args.dlc, out_path=args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
