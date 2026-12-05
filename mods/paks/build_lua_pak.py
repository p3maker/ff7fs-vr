"""Build build/mods/pakchunk9976_luamod-Android_ASTC_P.pak from patches/lua and mods/lua.

Pipeline (zero copyrighted Lua files in Git):
  1. Recover Pak + Lua AES-256 keys in memory from the XAPK inside `game/ff7fs-1.0.28-dlc.zip`.
  2. For every `patches/lua/<module>.lua.patch`:
       - Read `Game/Content/Lua/<module>.luac` from `pakchunk0` (nested inside XAPK).
       - Decrypt with the in-memory Lua AES-256 key and strip trailing space padding.
       - Apply the unified diff strictly via `tools.apply_lua_patches`.
  3. Load every 100% authorial script under `mods/lua/**/*.lua` (e.g. `LayaDirector.lua`).
  4. Validate Lua 5.3 syntax on every script (`runtime/tools/luac53.exe` or `lupa.lua53`).
  5. Encrypt with AES-256-ECB + trailing ASCII space padding (`0x20`, never NUL) and
     pack into an unencrypted UE 4.25 Pak v9 with `_P` patch priority.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bootstrap.extract_keys import find_xapk, get_keys  # noqa: E402
from mods.paks.nested_pak import open_obb_pak  # noqa: E402
from mods.paks.pak_v9 import Pak, aes_ecb_decrypt, aes_ecb_encrypt, build_unencrypted_pak_v9  # noqa: E402
from tools.apply_lua_patches import apply_patch_file  # noqa: E402

PATCHES_DIR = ROOT / "patches" / "lua"
AUTHORIAL_DIR = ROOT / "mods" / "lua"
OUT_PAK = ROOT / "build" / "mods" / "pakchunk9976_luamod-Android_ASTC_P.pak"
DEVICE_PAKS = "/data/data/com.square_enix.android_googleplay.ff7fsww/files/UE4Game/Game/Game/Saved/Paks"


def decrypt_lua(blob: bytes, lua_key: bytes) -> bytes:
    """Decrypt a shipped .luac (AES-256-ECB, trailing space-padded to 16 B)."""
    plain = aes_ecb_decrypt(blob, lua_key)
    # Shipped scripts are padded to 16-byte blocks with trailing ASCII spaces (0x20)
    return plain.rstrip(b" \x00")


def encrypt_lua(source: bytes, lua_key: bytes) -> bytes:
    """Encrypt a Lua source with AES-256-ECB and trailing space padding (never NUL)."""
    padded = source + b" " * (-len(source) % 16)
    return aes_ecb_encrypt(padded, lua_key)


def _find_luac() -> str | None:
    candidates = [
        ROOT / "runtime" / "tools" / "luac53.exe",
        ROOT / "runtime" / "tools" / "luac.exe",
    ]
    for c in candidates:
        if c.is_file():
            return str(c)
    for name in ("luac53", "luac5.3", "luac"):
        found = shutil.which(name)
        if found:
            return found
    return None


class LuaSyntaxValidator:
    """Validate Lua 5.3 syntax using luac53 CLI or optional lupa.lua53."""

    def __init__(self) -> None:
        self.luac_bin = _find_luac()
        self.lua_rt = None
        if self.luac_bin is None:
            try:
                from lupa.lua53 import LuaRuntime  # type: ignore
                self.lua_rt = LuaRuntime()
            except ImportError:
                self.lua_rt = None

    @property
    def available(self) -> bool:
        return self.luac_bin is not None or self.lua_rt is not None

    def check(self, source: bytes, name: str) -> str | None:
        if self.luac_bin is not None:
            proc = subprocess.run(
                [self.luac_bin, "-p", "-"],
                input=source,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            if proc.returncode != 0:
                return f"{name}: {proc.stderr.decode('utf-8', errors='replace').strip()}"
            return None
        if self.lua_rt is not None:
            fn = self.lua_rt.eval("function(src, n) local f, e = load(src, n) return e end")
            err = fn(source, name)
            return str(err) if err else None
        return None


def reconstruct_all_scripts(
    xapk_path: Path | None = None,
    override_mod_dir: Path | None = None,
) -> tuple[dict[str, bytes], bytes]:
    """Return ({'Relative/Path.lua': source_bytes}, lua_key) in memory."""
    xapk = xapk_path or find_xapk()
    keys = get_keys(xapk)
    scripts: dict[str, bytes] = {}

    if override_mod_dir is not None:
        # Dev mode: read edited copies from build/work_lua/mod/
        for src in sorted(override_mod_dir.rglob("*.lua")):
            rel = src.relative_to(override_mod_dir).as_posix()
            scripts[rel] = src.read_bytes()
    else:
        # Extract original scripts from XAPK and apply patches/lua/*.patch
        patch_files = sorted(PATCHES_DIR.rglob("*.lua.patch"))
        if patch_files:
            with open_obb_pak(xapk, key=keys.pak_key) as pak:
                for pfile in patch_files:
                    rel_patch = pfile.relative_to(PATCHES_DIR).as_posix()
                    rel_lua = rel_patch[:-len(".patch")]  # e.g. Battle/BattleSystem.lua
                    pak_entry = "Game/Content/Lua/" + rel_lua[:-4] + ".luac"
                    orig_raw = decrypt_lua(pak.read(pak_entry), keys.lua_key)
                    scripts[rel_lua] = apply_patch_file(orig_raw, pfile)

    # Overlay 100% authorial Lua modules (e.g. System/LayaDirector.lua)
    if AUTHORIAL_DIR.is_dir():
        for src in sorted(AUTHORIAL_DIR.rglob("*.lua")):
            rel = src.relative_to(AUTHORIAL_DIR).as_posix()
            scripts[rel] = src.read_bytes()

    return scripts, keys.lua_key


def build_lua_pak(
    out_pak: Path = OUT_PAK,
    xapk_path: Path | None = None,
    override_mod_dir: Path | None = None,
    allow_no_luac: bool = False,
    verbose: bool = True,
) -> tuple[Path, int]:
    scripts, lua_key = reconstruct_all_scripts(xapk_path=xapk_path, override_mod_dir=override_mod_dir)
    validator = LuaSyntaxValidator()
    if not validator.available and not allow_no_luac:
        print(
            "[WARN] No Lua 5.3 syntax checker (luac53 / lupa) found — "
            "run bootstrap/fetch_runtime.py to install luac53. Continuing without syntax check."
        )

    pak_files: dict[str, bytes] = {}
    for rel_lua, source in sorted(scripts.items()):
        rel_luac = rel_lua[:-4] + ".luac"
        err = validator.check(source, rel_lua)
        if err:
            raise SyntaxError(f"Lua 5.3 syntax error in {err}")
        pak_files["Game/Content/Lua/" + rel_luac] = encrypt_lua(source, lua_key)
        if verbose:
            print(f"  + {rel_luac} ({len(source):,} B)")

    # Embed native UE4.25 red Laya logo UTexture2D assets (derived from XAPK BGRA UI template)
    xapk = xapk_path or find_xapk()
    keys = get_keys(xapk)
    from tools.laya_logo_uasset import build_laya_logo_uassets  # noqa: E402
    with open_obb_pak(xapk, key=keys.pak_key) as obb_pak:
        logo_assets = build_laya_logo_uassets(obb_pak)
        pak_files.update(logo_assets)
        if verbose:
            print(f"  + {len(logo_assets)} native UE4 red Laya logo UTexture2D files")

    build_unencrypted_pak_v9("../../../", pak_files, out_pak)
    with Pak(out_pak) as verify:
        assert len(verify.entries) == len(pak_files)
        for k, v in pak_files.items():
            assert verify.read(k) == v
    if verbose:
        print(f"[build_lua_pak] Wrote {out_pak} ({out_pak.stat().st_size:,} B, {len(pak_files)} scripts)")
    return out_pak, len(pak_files)


def main() -> int:
    parser = argparse.ArgumentParser(description="Build pakchunk9976_luamod from patches/lua + mods/lua.")
    parser.add_argument("--xapk", type=Path, default=None, help="Path to the v1.0.28 XAPK (default: inside game/ff7fs-1.0.28-dlc.zip)")
    parser.add_argument("--out", type=Path, default=OUT_PAK, help="Output pak path")
    parser.add_argument("--work-mod", type=Path, default=None, help="Optional dev workspace (build/work_lua/mod)")
    parser.add_argument("--push", action="store_true", help="Push built pak to emulator-5558")
    parser.add_argument("--serial", default="emulator-5558", help="Target ADB serial (default: emulator-5558)")
    parser.add_argument("--allow-no-luac", action="store_true")
    args = parser.parse_args()

    out_pak, _count = build_lua_pak(
        out_pak=args.out.resolve(),
        xapk_path=args.xapk,
        override_mod_dir=args.work_mod,
        allow_no_luac=args.allow_no_luac,
    )

    if args.push:
        adb = ROOT / "runtime" / "sdk" / "platform-tools" / "adb.exe"
        adb_cmd = str(adb) if adb.is_file() else "adb"
        subprocess.run([adb_cmd, "-s", args.serial, "push", str(out_pak), f"{DEVICE_PAKS}/{out_pak.name}"], check=True)
        subprocess.run([adb_cmd, "-s", args.serial, "shell", f"chmod 666 {DEVICE_PAKS}/{out_pak.name}"], check=True)
        print(f"[build_lua_pak] Pushed to {args.serial}:{DEVICE_PAKS}/{out_pak.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
