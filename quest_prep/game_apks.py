#!/usr/bin/env python3
"""Assemble the three unsigned Quest APK splits of the game without apktool or aapt2.

This is the APK stage of bootstrap/build_quest.py done the way the Quest prep app will do it:

  base split   AndroidManifest.xml edited in its binary form (manifest_quest.py); classes2.dex
               with only GameActivity and Diresu disassembled, patched with the same smali edits
               (patches/apk/patch_base.py, patch_quest.py) and assembled back (java/DexTool);
               resources.arsc, res/ and classes.dex kept as shipped; AppGuard assets removed;
               the in-game host payloads added under assets/ff7fs/
  config split libUE4.so patched, AppGuard libraries removed, the OpenXR / host / CPython
               libraries added uncompressed
  obbassets    copied without its old signature

Every split is aligned like `zipalign -p 4` (apk_zip.py) and left unsigned: the PC signs with
apksigner, the Quest app with apksig (the library apksigner is built on).

    python quest_prep/game_apks.py      # PC check: build/prep/apks/*.unsigned.apk from build/
"""
from __future__ import annotations

import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from quest_prep.apk_zip import check_alignment, rewrite_apk  # noqa: E402
from quest_prep.manifest_quest import patch_manifest_bytes  # noqa: E402

SPLIT_NAMES = (
    "com.square_enix.android_googleplay.ff7fsww.apk",
    "config.arm64_v8a.apk",
    "obbassets.apk",
)
PACKAGE_APK = SPLIT_NAMES[0]
LIBUE4 = "lib/arm64-v8a/libUE4.so"
APPGUARD_ASSETS = {"assets/agconfig", "assets/agmetainfo", "assets/m8a"}
APPGUARD_LIBS = {"lib/arm64-v8a/libloader.so", "lib/arm64-v8a/libdiresu.so"}
PATCHED_CLASSES = ("Lcom/epicgames/ue4/GameActivity;", "Lcom/nhnent/appguard/Diresu;")
PATCHED_DEX = "classes2.dex"

# DexTool runner: ("disassemble", dex, out_dir, *classes) / ("assemble", dex, smali_dir, out_dex)
DexToolRunner = Callable[..., None]


def patched_classes2(dex: bytes, run_dextool: DexToolRunner, work: Path) -> bytes:
    sys.path.insert(0, str(ROOT / "patches" / "apk"))
    import patch_base  # shared with emulador-pc-git
    import patch_quest
    src = work / "classes2.dex"
    src.write_bytes(dex)
    smali = work / "smali"
    run_dextool("disassemble", str(src), str(smali / "smali_classes2"), *PATCHED_CLASSES)
    patch_base.patch_smali(smali)
    patch_quest.patch_gameactivity(smali)
    out = work / "classes2.patched.dex"
    run_dextool("assemble", str(src), str(smali / "smali_classes2"), str(out))
    return out.read_bytes()


def build_unsigned_splits(splits: dict[str, Path], libue4: bytes, libs: dict[str, bytes], assets: dict[str, bytes],
                          out_dir: Path, run_dextool: DexToolRunner, debuggable: bool = True,
                          names: tuple[str, ...] = SPLIT_NAMES) -> dict[str, Path]:
    """splits: the three original split APKs; libs: lib/arm64-v8a/* to add (stored);
    assets: assets/* to add to the base split (deflated); names: the splits to write (an update
    that keeps the installed obbassets skips it). Returns {split name: unsigned APK}."""
    out_dir.mkdir(parents=True, exist_ok=True)
    out: dict[str, Path] = {}
    with zipfile.ZipFile(splits[PACKAGE_APK]) as base:
        manifest = patch_manifest_bytes(base.read("AndroidManifest.xml"), debuggable)
        dex2 = base.read(PATCHED_DEX)
    with tempfile.TemporaryDirectory(prefix="ff7fs_prep_dex_") as tmp:
        dex2 = patched_classes2(dex2, run_dextool, Path(tmp))
    plan = {
        PACKAGE_APK: (APPGUARD_ASSETS, {"AndroidManifest.xml": manifest, PATCHED_DEX: dex2}, {}, assets),
        "config.arm64_v8a.apk": (APPGUARD_LIBS, {LIBUE4: libue4}, libs, {}),
        "obbassets.apk": (set(), {}, {}, {}),
    }
    for name, (excluded, replaced, stored, deflated) in plan.items():
        if name not in names:
            continue
        target = out_dir / name.replace(".apk", ".unsigned.apk")
        rewrite_apk(splits[name], target, excluded, replaced, stored, deflated)
        bad = check_alignment(target)
        if bad:
            raise RuntimeError(f"{target.name}: unaligned entries {bad[:5]}")
        out[name] = target
        print(f"  [unsigned] {target.name} ({target.stat().st_size:,} B)", flush=True)
    return out


def main() -> int:
    """PC check: the same inputs as bootstrap/build_quest.py's APK stage, from an existing build/."""
    from bootstrap import build_quest
    from bootstrap.extract_keys import find_xapk
    from quest_prep.prep_tools import run_dextool
    xapk = find_xapk()
    host = build_quest.build_host()
    native = ROOT / "build" / "native"
    libs = {
        "lib/arm64-v8a/libopenxr_loader.so": (native / "libopenxr_loader.so").read_bytes(),
        "lib/arm64-v8a/libff7fs_openxr.so": (native / "libff7fs_openxr.so").read_bytes(),
        **host["libs"],
    }
    libue4 = build_quest.patched_libue4(xapk)
    with tempfile.TemporaryDirectory(prefix="ff7fs_prep_splits_") as tmp:
        with zipfile.ZipFile(xapk) as outer:
            for split in SPLIT_NAMES:
                outer.extract(split, tmp)
        build_unsigned_splits({s: Path(tmp) / s for s in SPLIT_NAMES}, libue4, libs, host["assets"],
                              ROOT / "build" / "prep" / "apks", run_dextool)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
