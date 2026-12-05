#!/usr/bin/env python3
"""Contributor CLI for Lua modding in emulador-pc-git.

Subcommands:
  unpack          Extract original v1.0.28 scripts for all patches/lua/*.patch into
                  build/work_lua/orig/ and write patched editable copies into build/work_lua/mod/.
  add <rel.lua>   Extract an additional original script from game/ into orig/ and mod/.
  export-patches  Diff build/work_lua/orig/ vs build/work_lua/mod/ -> patches/lua/*.lua.patch.
  verify          Apply every patches/lua/*.patch in memory against XAPK originals & check Lua 5.3 syntax.
  build [--push]  Build build/mods/pakchunk9976_luamod-Android_ASTC_P.pak (optionally push to emulator-5558).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bootstrap.extract_keys import find_xapk, get_keys  # noqa: E402
from mods.paks.build_lua_pak import (  # noqa: E402
    AUTHORIAL_DIR,
    PATCHES_DIR,
    LuaSyntaxValidator,
    build_lua_pak,
    decrypt_lua,
    reconstruct_all_scripts,
)
from mods.paks.nested_pak import open_obb_pak  # noqa: E402
from tools.apply_lua_patches import apply_patch_file, make_unified_patch  # noqa: E402

WORK_DIR = ROOT / "build" / "work_lua"
ORIG_DIR = WORK_DIR / "orig"
MOD_DIR = WORK_DIR / "mod"


def cmd_unpack(args: argparse.Namespace) -> int:
    xapk = find_xapk()
    keys = get_keys(xapk)
    patch_files = sorted(PATCHES_DIR.rglob("*.lua.patch"))
    if not patch_files:
        print("[dev_lua] No patches found under patches/lua/.")
        return 0

    with open_obb_pak(xapk, key=keys.pak_key) as pak:
        for pfile in patch_files:
            rel_lua = pfile.relative_to(PATCHES_DIR).as_posix()[:-len(".patch")]
            pak_entry = "Game/Content/Lua/" + rel_lua[:-4] + ".luac"
            orig_bytes = decrypt_lua(pak.read(pak_entry), keys.lua_key)
            mod_bytes = apply_patch_file(orig_bytes, pfile)

            orig_out = ORIG_DIR / rel_lua
            mod_out = MOD_DIR / rel_lua
            orig_out.parent.mkdir(parents=True, exist_ok=True)
            mod_out.parent.mkdir(parents=True, exist_ok=True)
            orig_out.write_bytes(orig_bytes)
            if args.force or not mod_out.exists():
                mod_out.write_bytes(mod_bytes)
            print(f"  unpacked {rel_lua}")

    print(f"[dev_lua] Ready! Edit patched scripts in: {MOD_DIR}")
    print(f"          Edit authorial modules in   : {AUTHORIAL_DIR}")
    return 0


def cmd_add(args: argparse.Namespace) -> int:
    rel_lua = args.script.replace("\\", "/").lstrip("/")
    if not rel_lua.endswith(".lua"):
        rel_lua += ".lua"
    xapk = find_xapk()
    keys = get_keys(xapk)
    pak_entry = "Game/Content/Lua/" + rel_lua[:-4] + ".luac"
    with open_obb_pak(xapk, key=keys.pak_key) as pak:
        if pak_entry not in pak.entries:
            print(f"[ERR] Script not found in XAPK pakchunk0: {pak_entry}")
            return 1
        orig_bytes = decrypt_lua(pak.read(pak_entry), keys.lua_key)

    orig_out = ORIG_DIR / rel_lua
    mod_out = MOD_DIR / rel_lua
    orig_out.parent.mkdir(parents=True, exist_ok=True)
    mod_out.parent.mkdir(parents=True, exist_ok=True)
    orig_out.write_bytes(orig_bytes)
    if not mod_out.exists() or args.force:
        mod_out.write_bytes(orig_bytes)
    print(f"[dev_lua] Added {rel_lua} -> edit {mod_out} then run `dev_lua.py export-patches`.")
    return 0


def cmd_export_patches(_args: argparse.Namespace) -> int:
    if not ORIG_DIR.is_dir() or not MOD_DIR.is_dir():
        print("[ERR] Run `python tools/dev_lua.py unpack` first.")
        return 1

    written = 0
    unchanged = 0
    for mod_file in sorted(MOD_DIR.rglob("*.lua")):
        rel = mod_file.relative_to(MOD_DIR).as_posix()
        orig_file = ORIG_DIR / rel
        if not orig_file.is_file():
            print(f"  [SKIP] {rel} has no original in orig/ (put brand-new authorial modules in mods/lua/)")
            continue
        orig_bytes = orig_file.read_bytes()
        mod_bytes = mod_file.read_bytes()
        patch_out = PATCHES_DIR / (rel + ".patch")
        if orig_bytes == mod_bytes:
            if patch_out.exists():
                patch_out.unlink()
            unchanged += 1
            continue
        patch_bytes = make_unified_patch(orig_bytes, mod_bytes, rel)
        # Round-trip self-check before writing
        reconstructed = apply_patch_file_bytes(orig_bytes, patch_bytes, rel)
        if reconstructed != mod_bytes:
            raise RuntimeError(f"Round-trip patch verification failed for {rel}")
        patch_out.parent.mkdir(parents=True, exist_ok=True)
        patch_out.write_bytes(patch_bytes)
        written += 1
        print(f"  exported patches/lua/{rel}.patch ({len(patch_bytes):,} B)")

    print(f"[dev_lua] Exported {written} patch(es) ({unchanged} unchanged skipped).")
    return 0


def apply_patch_file_bytes(orig_bytes: bytes, patch_bytes: bytes, label: str) -> bytes:
    from tools.apply_lua_patches import apply_unified_patch
    return apply_unified_patch(orig_bytes, patch_bytes, label=label)


def cmd_verify(_args: argparse.Namespace) -> int:
    scripts, _lua_key = reconstruct_all_scripts()
    validator = LuaSyntaxValidator()
    errors = 0
    for rel_lua, source in sorted(scripts.items()):
        err = validator.check(source, rel_lua)
        if err:
            print(f"  [SYNTAX ERR] {err}")
            errors += 1
    if errors:
        print(f"[dev_lua] FAILED with {errors} syntax error(s).")
        return 1
    mode = "luac53/lupa verified" if validator.available else "patches applied cleanly (luac53 not installed yet)"
    print(f"[dev_lua] Verified {len(scripts)} Lua script(s) — {mode}.")
    return 0


def cmd_build(args: argparse.Namespace) -> int:
    override = MOD_DIR if (args.from_work and MOD_DIR.is_dir()) else None
    out_pak, _ = build_lua_pak(override_mod_dir=override, allow_no_luac=True)
    if args.push:
        import subprocess
        adb = ROOT / "runtime" / "sdk" / "platform-tools" / "adb.exe"
        adb_cmd = str(adb) if adb.is_file() else "adb"
        dev_paks = "/data/data/com.square_enix.android_googleplay.ff7fsww/files/UE4Game/Game/Game/Saved/Paks"
        subprocess.run([adb_cmd, "-s", args.serial, "push", str(out_pak), f"{dev_paks}/{out_pak.name}"], check=True)
        subprocess.run([adb_cmd, "-s", args.serial, "shell", f"chmod 666 {dev_paks}/{out_pak.name}"], check=True)
        print(f"[dev_lua] Pushed {out_pak.name} to {args.serial}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Lua mod developer CLI.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_unp = sub.add_parser("unpack", help="Unpack originals and apply patches into build/work_lua/")
    p_unp.add_argument("--force", action="store_true", help="Overwrite existing files in build/work_lua/mod/")
    p_unp.set_defaults(func=cmd_unpack)

    p_add = sub.add_parser("add", help="Extract an additional original script from XAPK to edit")
    p_add.add_argument("script", help="Relative Lua path, e.g. Battle/BattleSystem.lua")
    p_add.add_argument("--force", action="store_true")
    p_add.set_defaults(func=cmd_add)

    p_exp = sub.add_parser("export-patches", help="Export diffs from build/work_lua/ into patches/lua/")
    p_exp.set_defaults(func=cmd_export_patches)

    p_ver = sub.add_parser("verify", help="Verify all patches/lua/*.patch apply cleanly and pass Lua 5.3 syntax")
    p_ver.set_defaults(func=cmd_verify)

    p_bld = sub.add_parser("build", help="Build pakchunk9976_luamod-Android_ASTC_P.pak")
    p_bld.add_argument("--from-work", action="store_true", help="Build from build/work_lua/mod/ instead of patches/lua/")
    p_bld.add_argument("--push", action="store_true", help="Push built pak to emulator-5558")
    p_bld.add_argument("--serial", default="emulator-5558")
    p_bld.set_defaults(func=cmd_build)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
