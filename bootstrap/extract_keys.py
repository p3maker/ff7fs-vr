"""In-memory key recovery & archive discovery for FF7FS v1.0.28.

Zero cryptographic keys are stored in this repository. Instead, this module
reads the Pak AES-256 key and slua AES-256 key directly from the user's own
`game/ff7fs-1.0.28-dlc.zip` -> `ff7fs-1.0.28.xapk` -> `config.arm64_v8a.apk` -> `lib/arm64-v8a/libUE4.so`
after verifying its exact v1.0.28 SHA-256 digest. Keys live strictly in memory.

The single user-supplied archive `game/ff7fs-1.0.28-dlc.zip` holds the 35 DLC paks under
`PersistentDownloadDir/` plus the v1.0.28 XAPK at its root (`ff7fs-1.0.28.xapk`, stored).
A NoxPlayer backup (`*.npbk`) of the user's own install is accepted instead: it is converted once into
that archive by `bootstrap/nox_backup.py`.
"""
from __future__ import annotations

import hashlib
import os
import zipfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Verified v1.0.28 libUE4.so metadata (arm64-v8a split)
EXPECTED_LIBUE4_SHA256 = "cce5997793004f5e474916d037f804286ccb7b65ffb0931536a4d72f9e36b02d"
EXPECTED_LIBUE4_SIZE = 131312232
PAK_KEY_OFFSET = 0x1F34550
LUA_KEY_OFFSET = 0x1E97088
KEY_LEN = 32
XAPK_MEMBER = "ff7fs-1.0.28.xapk"


@dataclass(frozen=True)
class GameKeys:
    pak_key: bytes
    lua_key: bytes
    libue4_sha256: str


def _unwrap_xapk_if_nested(candidate: Path, root: Path) -> Path:
    """If a user-supplied .zip wraps an inner *.xapk file, unwrap it once into build/cache/."""
    with zipfile.ZipFile(candidate, "r") as z:
        names = z.namelist()
        if "config.arm64_v8a.apk" in names:
            return candidate
        inner_xapk = next((n for n in names if n.lower().endswith(".xapk")), None)
        if inner_xapk is None:
            return candidate
        info = z.getinfo(inner_xapk)
        cache_dir = root / "build" / "cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        out_xapk = cache_dir / Path(inner_xapk).name
        if out_xapk.is_file() and out_xapk.stat().st_size == info.file_size:
            return out_xapk
        print(f"[extract_keys] Unwrapping nested {inner_xapk} from {candidate.name}...", flush=True)
        tmp_out = out_xapk.with_suffix(".xapk.part")
        with z.open(info, "r") as src, tmp_out.open("wb") as dst:
            while True:
                buf = src.read(4 * 1024 * 1024)
                if not buf:
                    break
                dst.write(buf)
        tmp_out.replace(out_xapk)
        return out_xapk


def find_xapk(root: Path = ROOT) -> Path:
    """Locate the v1.0.28 XAPK, which travels inside game/ff7fs-1.0.28-dlc.zip (unwrapped once into build/cache/)."""
    env_override = os.environ.get("FF7FS_XAPK")
    if env_override:
        p = Path(env_override)
        if p.is_file():
            return _unwrap_xapk_if_nested(p, root)
    dlc = find_dlc_zip(root)
    xapk = _unwrap_xapk_if_nested(dlc, root)
    if xapk == dlc:
        raise FileNotFoundError(
            f"{dlc} does not contain the v1.0.28 XAPK. "
            f"Expected '{XAPK_MEMBER}' at the root of 'ff7fs-1.0.28-dlc.zip'."
        )
    return xapk


def find_dlc_zip(root: Path = ROOT) -> Path:
    """Locate the user-supplied v1.0.28 game archive under game/.

    Fallback: if game/ holds only a NoxPlayer backup (*.npbk, or its extracted *.vmdk) of the user's
    own install, convert it once into game/ff7fs-1.0.28-dlc.zip (bootstrap/nox_backup.py).

    FF7FS_DLC_ZIP may also name a folder laid out as the archive (PersistentDownloadDir/...): the Quest
    prep app copies the DLC there from a NoxPlayer backup and builds from it, without the archive.
    """
    env_override = os.environ.get("FF7FS_DLC_ZIP")
    if env_override:
        p = Path(env_override)
        if p.is_file() or p.is_dir():
            return p
    game_dir = root / "game"
    candidate = game_dir / "ff7fs-1.0.28-dlc.zip"
    if candidate.is_file():
        return candidate
    try:
        from bootstrap import nox_backup
    except ImportError:  # run as a plain script from bootstrap/
        import nox_backup  # type: ignore[no-redef]
    backup = nox_backup.find_backup(game_dir)
    if backup is not None:
        return nox_backup.convert_nox_backup(backup, candidate)
    raise FileNotFoundError(
        f"Missing v1.0.28 game archive in {game_dir}. "
        f"Expected 'ff7fs-1.0.28-dlc.zip' (35 DLC paks + '{XAPK_MEMBER}'), "
        "or a NoxPlayer backup (*.npbk) of your own v1.0.28 install."
    )


def dlc_paks_sig(dlc_zip: Path) -> str:
    """Signature of the DLC paks only (names, sizes, CRC-32 from the zip directory), ignoring the XAPK.
    For a DLC folder (see find_dlc_zip): names and sizes."""
    h = hashlib.sha256()
    if Path(dlc_zip).is_dir():
        h.update(b"folder;")
        for p in sorted(f for f in Path(dlc_zip).rglob("*") if f.is_file() and not f.name.endswith(".part")):
            h.update(f"{p.relative_to(dlc_zip).as_posix()}|{p.stat().st_size};".encode("utf-8"))
        return h.hexdigest()[:24]
    with zipfile.ZipFile(dlc_zip, "r") as z:
        for info in sorted(z.infolist(), key=lambda i: i.filename):
            if info.is_dir() or info.filename.lower().endswith(".xapk"):
                continue
            h.update(f"{info.filename}|{info.file_size}|{info.CRC:08x};".encode("utf-8"))
    return h.hexdigest()[:24]


def read_libue4_from_xapk(xapk_path: Path) -> bytes:
    """Extract lib/arm64-v8a/libUE4.so in memory from config.arm64_v8a.apk inside the XAPK."""
    with zipfile.ZipFile(xapk_path, "r") as outer:
        if "config.arm64_v8a.apk" not in outer.namelist():
            raise ValueError(f"{xapk_path.name} does not contain config.arm64_v8a.apk")
        with outer.open("config.arm64_v8a.apk") as split_stream:
            with zipfile.ZipFile(split_stream, "r") as split_zip:
                return split_zip.read("lib/arm64-v8a/libUE4.so")


def extract_keys_from_bytes(libue4_bytes: bytes) -> GameKeys:
    """Validate v1.0.28 libUE4.so bytes and slice Pak + Lua AES-256 keys in memory."""
    digest = hashlib.sha256(libue4_bytes).hexdigest()
    if len(libue4_bytes) != EXPECTED_LIBUE4_SIZE or digest != EXPECTED_LIBUE4_SHA256:
        raise ValueError(
            "Unexpected libUE4.so binary — this emulator requires FF7FS v1.0.28.\n"
            f"  Expected: {EXPECTED_LIBUE4_SIZE} B, sha256={EXPECTED_LIBUE4_SHA256}\n"
            f"  Actual  : {len(libue4_bytes)} B, sha256={digest}"
        )
    pak_key = libue4_bytes[PAK_KEY_OFFSET : PAK_KEY_OFFSET + KEY_LEN]
    lua_key = libue4_bytes[LUA_KEY_OFFSET : LUA_KEY_OFFSET + KEY_LEN]
    if len(pak_key) != KEY_LEN or len(lua_key) != KEY_LEN:
        raise RuntimeError("Failed to slice 32-byte AES keys from libUE4.so")
    return GameKeys(pak_key=pak_key, lua_key=lua_key, libue4_sha256=digest)


@lru_cache(maxsize=4)
def get_keys(xapk_path: str | Path | None = None) -> GameKeys:
    """Recover and cache Pak + Lua AES-256 keys in memory from the user's XAPK."""
    path = Path(xapk_path).resolve() if xapk_path is not None else find_xapk().resolve()
    lib_bytes = read_libue4_from_xapk(path)
    return extract_keys_from_bytes(lib_bytes)


def main() -> int:
    path = find_xapk()
    keys = get_keys(path)
    # Never print raw keys to stdout; report only verification digests
    print(f"[extract_keys] Verified v1.0.28 libUE4.so inside {path.name}")
    print(f"  libUE4.so sha256 : {keys.libue4_sha256}")
    print(f"  pak_key   sha256 : {hashlib.sha256(keys.pak_key).hexdigest()[:16]}... ({len(keys.pak_key)} B)")
    print(f"  lua_key   sha256 : {hashlib.sha256(keys.lua_key).hexdigest()[:16]}... ({len(keys.lua_key)} B)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
