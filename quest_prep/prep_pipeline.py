#!/usr/bin/env python3
"""Build the game for the Meta Quest on the headset, from the user's zip or NoxPlayer backup (SPEC-VR phase 4).

Runs inside the prep app (io.github.p3maker.ff7fsvr), in its embedded CPython (PrepBridge.java,
quest_prep/app/jni/ff7fs_prep.c). It is bootstrap/build_quest.py with the Quest replacements:

  stages 1-3  catalog, Lua pak, auxiliary paks: build_quest.run_build(skip_apks=True); the
              Season art atlases (pak 9977) are drawn by the app with Android's Canvas
  host        the OpenXR module, the in-game host and the CPython libraries come built from the
              PC inside the prep app's own APK (lib/arm64-v8a/), with the base of python.tar
              (assets/prep/python_base.tar); the headset adds mods.tar and the catalog
  apks        libUE4.so patched by the shared patches; the splits are assembled by game_apks.py
              (DexTool runs in the app's process) and left unsigned: the app signs them (apksig)
              and installs them (PackageInstaller)
  dlc         the 35 DLC paks are copied into the game's OBB folder; the in-game host links
              them into files/PersistentDownloadDir/ (quest_host/ff7fs_host.c)

    prep_pipeline.py --apk <prep app APK> --zip <user zip or .npbk> [--obb <game OBB dir>]
                     [--full] [--debuggable] [--settings <settings.ini>]

A NoxPlayer backup (.npbk, or its extracted .vmdk; bootstrap/nox_backup.py) is read without making the
4 GB zip: the XAPK is written into build/cache/ and the DLC is copied straight into the OBB folder
(--obb is then required), and the build reads the DLC paks from there.

--full also writes the obbassets split (first install, or an install signed by another key);
an update keeps the installed one. Output: build/prep/apks/*.unsigned.apk and
build/prep/report.json. On the PC (a check), DexTool and the Season art run as in the PC build.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import sys
import tarfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    import _ff7fs_prep as bridge  # built into the prep app (jni/ff7fs_prep.c)
except ImportError:
    bridge = None

PREP_OUT = ROOT / "build" / "prep"
APK_OUT = PREP_OUT / "apks"
REPORT = PREP_OUT / "report.json"
PYTHON_BASE_ASSET = "assets/prep/python_base.tar"
LIB_DIR = "lib/arm64-v8a/"
# Built on the PC, carried in the prep app's APK, added to the game's config split.
GAME_LIBS = ("libopenxr_loader.so", "libff7fs_openxr.so", "libff7fs_host.so")
DLC_PREFIX = "PersistentDownloadDir/"
STAGES = ("Game files", "Catalog and paks", "In-game server", "Game APK", "DLC")
BACKUP_SUFFIXES = (".npbk", ".vmdk")
XAPK_MEMBER = "ff7fs-1.0.28.xapk"
XAPK_MTIME = 1640995200  # 2022-01-01: a fixed date, so the stage stamps survive rewriting the XAPK
PREVIEW_DIR: Path | None = None  # --preview-dir: PNG copies of the Season atlases the app draws


def progress(stage: int, text: str) -> None:
    line = f"[prep] ({stage + 1}/{len(STAGES)}) {STAGES[stage]}: {text}"
    print(line, flush=True)
    if bridge is not None:
        bridge.call("progress", json.dumps({"stage": stage, "stages": len(STAGES), "text": text}))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(8 << 20):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------------------- Quest replacements

def run_dextool(*args: str) -> None:
    if bridge is None:
        from quest_prep.prep_tools import run_dextool as pc_dextool
        pc_dextool(*args)
    else:
        bridge.call("dextool", json.dumps(list(args)))


def season_renderer(season: int, theme: dict, preview_png: Path | None) -> bytes:
    """Season atlas drawn by the app (SeasonArt.java): BGRA bytes, as the PowerShell script."""
    out = PREP_OUT / "work" / f"season{season}.bgra"
    out.parent.mkdir(parents=True, exist_ok=True)
    if preview_png is None and PREVIEW_DIR is not None:
        PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
        preview_png = PREVIEW_DIR / f"season{season}_atlas.png"
    bridge.call("season_art", json.dumps({"season": season, "theme": theme, "out": str(out),
                                          "preview": str(preview_png) if preview_png else ""}))
    data = out.read_bytes()
    out.unlink()
    return data


# ---------------------------------------------------------------------------- stages

def build_host_payloads(prep_apk: zipfile.ZipFile) -> dict[str, bytes]:
    """assets/ff7fs/{mods,python}.{tar,id} for the base split."""
    from quest_host.build_host import OUT_DIR, build_mods_payload
    from quest_host.python_runtime import write_python_payload
    build_mods_payload()
    with tarfile.open(fileobj=io.BytesIO(prep_apk.read(PYTHON_BASE_ASSET)), mode="r") as tf:
        base = {ti.name: tf.extractfile(ti).read() for ti in tf if ti.isfile()}
    write_python_payload(base, (ROOT / "build" / "data" / "catalog.json").read_bytes(), OUT_DIR)
    return {f"assets/ff7fs/{n}": (OUT_DIR / n).read_bytes() for n in ("mods.tar", "mods.id", "python.tar", "python.id")}


def game_libs(prep_apk: zipfile.ZipFile) -> dict[str, bytes]:
    """In the order of bootstrap/build_quest.py (OpenXR, CPython, host), so the split is the same."""
    from quest_host.python_runtime import APK_LIBS
    names = (*GAME_LIBS[:2], *sorted(APK_LIBS), GAME_LIBS[2])
    return {LIB_DIR + n: prep_apk.read(LIB_DIR + n) for n in names}


def copy_dlc(zip_path: Path, obb: Path) -> dict:
    """PersistentDownloadDir/ of the user's zip into the game's OBB folder; files already there
    with the same size are kept, so an interrupted copy resumes."""
    with zipfile.ZipFile(zip_path) as z:
        infos = [i for i in z.infolist() if not i.is_dir() and i.filename.startswith(DLC_PREFIX)]
        if not infos:
            raise FileNotFoundError(f"{zip_path.name} has no {DLC_PREFIX} (the DLC)")
        total = sum(i.file_size for i in infos)
        done = kept = 0
        last = 0.0
        for info in infos:
            target = obb / info.filename
            if target.is_file() and target.stat().st_size == info.file_size:
                kept += 1
                done += info.file_size
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            part = target.with_name(target.name + ".part")
            with z.open(info) as src, open(part, "wb") as dst:
                while chunk := src.read(8 << 20):
                    dst.write(chunk)
                    done += len(chunk)
                    if time.monotonic() - last > 1.0:
                        last = time.monotonic()
                        progress(4, f"{done >> 20} / {total >> 20} MB")
            part.replace(target)
    share_with_game(obb / DLC_PREFIX.rstrip("/"))
    return {"files": len(infos), "kept": kept, "bytes": total}


def from_backup(backup: Path, obb: Path) -> dict:
    """The game files of a NoxPlayer backup: the XAPK into build/cache/, the DLC into the OBB folder.
    Points the shared build at both (FF7FS_XAPK, FF7FS_DLC_ZIP as a folder)."""
    from bootstrap.nox_backup import NoxBackup
    with NoxBackup(backup) as nb:
        xapk = ROOT / "build" / "cache" / XAPK_MEMBER
        progress(0, f"writing {XAPK_MEMBER} from the backup")
        nb.write_xapk(xapk)
        os.utime(xapk, (XAPK_MTIME, XAPK_MTIME))
        last = 0.0

        def copied(done: int, total: int) -> None:
            nonlocal last
            if time.monotonic() - last > 1.0:
                last = time.monotonic()
                progress(0, f"copying the DLC from the backup: {done >> 20} / {total >> 20} MB")

        progress(0, "copying the DLC from the backup")
        dlc = nb.copy_dlc(obb, copied)
    share_with_game(obb / DLC_PREFIX.rstrip("/"))
    os.environ["FF7FS_XAPK"] = str(xapk)
    os.environ["FF7FS_DLC_ZIP"] = str(obb)
    return dlc


def share_with_game(top: Path) -> None:
    """Let the game read what this app wrote. The files belong to the app's uid (mode 0660), the
    game runs as another uid and could not enter the folders. Only the game reaches them: its OBB
    folder (owned by the game, mode 2770) closes the way to every other app. What the game owns
    (e.g. PersistentDownloadDir/ itself) it reads already, and only its owner may change it."""
    if not hasattr(os, "getuid"):  # a check on the Windows PC: no uids there
        return
    me = os.getuid()

    def share(path: str, mode: int) -> None:
        if os.stat(path).st_uid == me:
            os.chmod(path, mode)

    for dirpath, _dirnames, filenames in os.walk(top):
        share(dirpath, 0o2755)
        for name in filenames:
            share(os.path.join(dirpath, name), 0o644)


def run(prep_apk_path: Path, zip_path: Path, obb: Path | None, full: bool, debuggable: bool,
        settings: Path | None) -> dict:
    t0 = time.monotonic()
    backup = zip_path.suffix.lower() in BACKUP_SUFFIXES
    if backup and obb is None:
        raise ValueError("A NoxPlayer backup needs --obb: the DLC is copied there and read from there")
    os.environ["FF7FS_DLC_ZIP"] = str(zip_path)
    if settings is not None:
        shutil.copy2(settings, ROOT / "settings.ini")
    if bridge is not None:
        from mods.paks import build_season_art_pak
        build_season_art_pak.SEASON_RENDERER = season_renderer

    progress(0, f"reading {zip_path.name}")
    dlc = from_backup(zip_path, obb) if backup else None
    from bootstrap import build_quest
    from bootstrap.extract_keys import find_xapk
    xapk = find_xapk()

    progress(1, "DataTables, catalog, Lua and auxiliary paks")
    build_quest.run_build(skip_apks=True)

    with zipfile.ZipFile(prep_apk_path) as prep_apk:
        progress(2, "mods.tar and python.tar")
        assets = build_host_payloads(prep_apk)
        libs = game_libs(prep_apk)

    progress(3, "patching libUE4.so")
    libue4 = build_quest.patched_libue4(xapk)
    from quest_prep.game_apks import PACKAGE_APK, SPLIT_NAMES, build_unsigned_splits
    names = SPLIT_NAMES if full else SPLIT_NAMES[:2]
    work = PREP_OUT / "work" / "splits"
    shutil.rmtree(work, ignore_errors=True)
    shutil.rmtree(APK_OUT, ignore_errors=True)
    with zipfile.ZipFile(xapk) as outer:
        for name in names:
            progress(3, f"extracting {name}")
            outer.extract(name, work)
    progress(3, "assembling the splits (manifest, classes2.dex, libraries)")
    out = build_unsigned_splits({n: work / n for n in names}, libue4, libs, assets, APK_OUT, run_dextool,
                                debuggable=debuggable, names=names)
    shutil.rmtree(work, ignore_errors=True)

    if obb is not None and not backup:
        progress(4, f"copying into {obb}")
        dlc = copy_dlc(zip_path, obb)

    report = {
        "seconds": round(time.monotonic() - t0, 1),
        "full": full,
        "debuggable": debuggable,
        "splits": {name: {"file": p.name, "bytes": p.stat().st_size, "sha256": sha256_file(p)}
                   for name, p in out.items()},
        "package_split": PACKAGE_APK,
        "host": {n: (ROOT / "build" / "host" / f"{n}.id").read_text(encoding="ascii").strip()
                 for n in ("mods", "python")},
        "dlc": dlc,
    }
    REPORT.write_text(json.dumps(report, indent=2), encoding="utf-8")
    progress(4 if dlc else 3, f"done in {report['seconds']} s")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--apk", type=Path, required=True, help="The prep app's own APK (built libraries, python base)")
    parser.add_argument("--zip", type=Path, required=True,
                        help="The user's ff7fs-1.0.28-dlc.zip, or a NoxPlayer backup (.npbk/.vmdk) of their install")
    parser.add_argument("--obb", type=Path, help="The game's OBB folder (copy the DLC there)")
    parser.add_argument("--full", action="store_true", help="Also write the obbassets split")
    parser.add_argument("--debuggable", action="store_true", help="android:debuggable, as the PC build")
    parser.add_argument("--settings", type=Path, help="settings.ini to build with")
    parser.add_argument("--preview-dir", type=Path, help="Also save the Season atlases the app draws as PNG here")
    args = parser.parse_args()
    global PREVIEW_DIR
    PREVIEW_DIR = args.preview_dir
    run(args.apk, args.zip, args.obb, args.full, args.debuggable, args.settings)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
