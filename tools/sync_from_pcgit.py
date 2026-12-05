#!/usr/bin/env python3
"""Copy the code shared with emulador-pc-git into this repository, byte for byte.

emulador-pc-git is the single source of truth for the local server, key recovery, pak builders,
libUE4.so patches, AppGuard removal and the Lua patch tooling. This repository never edits those
files: fix them in emulador-pc-git, then run this script again.

Usage:
    python tools/sync_from_pcgit.py                 # copy from ../emulador-pc-git
    python tools/sync_from_pcgit.py --source <dir>  # copy from another checkout
    python tools/sync_from_pcgit.py --check         # fail if a shared file was edited here
                                                    # or differs from the source checkout

The list of copied files and their SHA-256 is written to SHARED_FROM_PCGIT.json.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "SHARED_FROM_PCGIT.json"
DEFAULT_SOURCE = ROOT.parent / "emulador-pc-git"

# Paths are identical in both repositories, so the shared modules (which resolve everything from
# the repository root) run here unchanged.
SHARED_FILES = [
    ".gitattributes",
    "LICENSE",
    # Local server (lobby, Ninja codec, multiplayer state, saves, Laya brain)
    "server/ff7fs_server.py",
    "server/ff7fs_dns.py",
    "server/gen_certs.py",
    "server/laya_brain.py",
    "server/lobby.py",
    "server/mitm_redirect.py",
    "server/mp_db.py",
    "server/mp_state.py",
    "server/ninja_codec.py",
    "server/player_db.py",
    "server/requirements.txt",
    # In-memory key recovery from the user's own libUE4.so; portable runtime downloader
    # (this repository keeps its own bootstrap/runtime_manifest.json: no emulator or system image)
    "bootstrap/extract_keys.py",
    "bootstrap/nox_backup.py",  # NoxPlayer backup (.npbk) -> game/ff7fs-1.0.28-dlc.zip
    "bootstrap/fetch_runtime.py",
    # Pak, DataTable and catalog builders
    "mods/paks/build_asset_index.py",
    "mods/paks/build_catalog.py",
    "mods/paks/build_lua_pak.py",
    "mods/paks/build_native_bots_pak.py",
    "mods/paks/build_navmesh_pak.py",
    "mods/paks/build_ptbr_pak.py",
    "mods/paks/build_season_art_pak.py",
    "mods/paks/dump_masters.py",
    "mods/paks/nested_pak.py",
    "mods/paks/pak_v9.py",
    "patches/ptbr_overrides.json",
    # libUE4.so patches and AppGuard removal (the Quest-only additions live in *_quest.py)
    "patches/apk/patch_base.py",
    "patches/binary/patch_libue4.py",
    "patches/binary/patch_libue4_nav_dynamic.py",
    "patches/binary/patch_libue4_nav_world.py",
    "patches/binary/patch_manifest.json",
    # Lua patch tooling and repository audit
    "tools/apply_lua_patches.py",
    "tools/dev_lua.py",
    "tools/laya_logo_uasset.py",
    "tools/packet_fields.py",
    "tools/verify_clean_repo.py",
]


def sha256(path: Path) -> str:
    """SHA-256 of the file content, independent of line endings for text files.

    Git checks files out with the endings from .gitattributes (or core.autocrlf), so the same commit
    can have CRLF in one checkout and LF in another; CRLF is hashed as LF unless the file is binary.
    """
    data = path.read_bytes()
    if b"\0" not in data:
        data = data.replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()


def source_revision(source: Path) -> str | None:
    try:
        out = subprocess.run(
            ["git", "-C", str(source), "rev-parse", "HEAD"],
            capture_output=True, text=True, check=True,
        )
        return out.stdout.strip() or None
    except (OSError, subprocess.CalledProcessError):
        return None


def sync(source: Path) -> int:
    missing = [rel for rel in SHARED_FILES if not (source / rel).is_file()]
    if missing:
        print(f"[ERR] Missing in {source}: {', '.join(missing)}")
        return 1
    files: dict[str, str] = {}
    changed = 0
    for rel in SHARED_FILES:
        src = source / rel
        dst = ROOT / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not dst.is_file() or dst.read_bytes() != src.read_bytes():
            shutil.copyfile(src, dst)
            changed += 1
            print(f"  synced {rel}")
        files[rel] = sha256(dst)
    manifest = {
        "source": "emulador-pc-git",
        "source_revision": source_revision(source),
        "synced_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "note": "Do not edit these files here. Change them in emulador-pc-git and run tools/sync_from_pcgit.py.",
        "files": files,
    }
    MANIFEST.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"[sync] {len(files)} shared file(s), {changed} updated -> {MANIFEST.name}")
    return 0


def check(source: Path) -> int:
    if not MANIFEST.is_file():
        print(f"[ERR] {MANIFEST.name} not found. Run tools/sync_from_pcgit.py first.")
        return 1
    recorded = json.loads(MANIFEST.read_text(encoding="utf-8"))["files"]
    problems = 0
    for rel in SHARED_FILES:
        local = ROOT / rel
        if rel not in recorded or not local.is_file():
            print(f"  [MISSING] {rel}")
            problems += 1
        elif sha256(local) != recorded[rel]:
            print(f"  [EDITED HERE] {rel} (edit it in emulador-pc-git instead)")
            problems += 1
        elif source.is_dir() and (source / rel).is_file() and sha256(source / rel) != recorded[rel]:
            print(f"  [OUTDATED] {rel} changed in emulador-pc-git")
            problems += 1
    if problems:
        print(f"[sync --check] {problems} problem(s).")
        return 1
    print(f"[sync --check] {len(SHARED_FILES)} shared file(s) match.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync shared code from emulador-pc-git.")
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.check:
        return check(args.source)
    if not args.source.is_dir():
        print(f"[ERR] Source checkout not found: {args.source}")
        return 1
    return sync(args.source)


if __name__ == "__main__":
    sys.exit(main())
