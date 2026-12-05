#!/usr/bin/env python3
"""Meta Quest 3 build: every derived artifact under build/ comes from the two user files
in game/ plus the sources in this repository.

Stages (hash-tracked in build/.provisioned.json, so unchanged stages are skipped):
  1. catalog  : DataTables + asset index -> build/data/catalog.json (read by server/)
  2. lua_pak  : patches/lua/*.patch over the XAPK originals + mods/lua/ -> pakchunk9976_luamod
  3. aux_paks : pakchunk9977/9978/9979/9981 + patches/config/Engine.ini -> build/mods/
  4. native   : native_vr/ff7fs_openxr.cpp -> build/native/libff7fs_openxr.so (+ OpenXR loader)
  5. host     : quest_host/ -> build/host/: libff7fs_host.so, mods.tar (paks, Engine.ini with
                settings.ini applied) and python.tar (embedded CPython + server/ + catalog)
  6. apks     : AppGuard-free base with the Quest manifest/smali edits and the host payloads in
                assets/ff7fs/, libUE4.so with the shared patches + the Quest patch, OpenXR, host
                and CPython libraries, obbassets; zipaligned and signed -> build/apks/

    python bootstrap/build_quest.py [--force] [--skip-apks]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bootstrap import toolchain  # noqa: E402

toolchain.apply_local_paths()

from bootstrap.extract_keys import dlc_paks_sig, find_dlc_zip, find_xapk, read_libue4_from_xapk  # noqa: E402

BUILD = ROOT / "build"
STAMP_PATH = BUILD / ".provisioned.json"
APK_DIR = BUILD / "apks"
MODS_OUT = BUILD / "mods"

SPLIT_NAMES = (
    "com.square_enix.android_googleplay.ff7fsww.apk",
    "config.arm64_v8a.apk",
    "obbassets.apk",
)
PACKAGE_APK = SPLIT_NAMES[0]
LIBUE4 = "lib/arm64-v8a/libUE4.so"
OPENXR_LIBS = ("lib/arm64-v8a/libopenxr_loader.so", "lib/arm64-v8a/libff7fs_openxr.so")
APPGUARD_ASSETS = {"assets/agconfig", "assets/agmetainfo", "assets/m8a"}
APPGUARD_LIBS = {"lib/arm64-v8a/libloader.so", "lib/arm64-v8a/libdiresu.so"}
HOST_LIB_APK = "lib/arm64-v8a/libff7fs_host.so"
HOST_ASSETS = ("mods.tar", "mods.id", "python.tar", "python.id")


# ---------------------------------------------------------------------------- helpers

def load_stamp() -> dict:
    if STAMP_PATH.is_file():
        try:
            return json.loads(STAMP_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {}


def save_stamp(stamp: dict) -> None:
    BUILD.mkdir(parents=True, exist_ok=True)
    STAMP_PATH.write_text(json.dumps(stamp, indent=2), encoding="utf-8")


def hash_paths(paths: list[Path]) -> str:
    h = hashlib.sha256()
    for p in sorted(p for p in paths if p.is_file()):
        h.update(p.relative_to(ROOT).as_posix().encode())
        h.update(p.read_bytes())
    return h.hexdigest()


def file_quick_sig(path: Path) -> str:
    st = path.stat()
    return f"{path.name}:{st.st_size}:{int(st.st_mtime)}"


def sig(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:24]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(8 * 1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def rewrite_zip(source: Path, target: Path, excluded: set[str], replaced: dict[str, bytes],
                added_stored: dict[str, bytes] | None = None,
                added_deflated: dict[str, bytes] | None = None) -> None:
    """Copy a split without its old signature, dropping/replacing members; native libs added
    stored (uncompressed) so Android can map them directly, assets added deflated."""
    with zipfile.ZipFile(source) as src, zipfile.ZipFile(target, "w") as dst:
        for info in src.infolist():
            if info.filename in excluded or info.filename.startswith("META-INF/"):
                continue
            if info.filename in replaced:
                dst.writestr(info, replaced[info.filename])
                continue
            with src.open(info) as r, dst.open(info, "w") as w:
                shutil.copyfileobj(r, w, length=1024 * 1024)
        for name, blob in (added_stored or {}).items():
            zi = zipfile.ZipInfo(name)
            zi.compress_type = zipfile.ZIP_STORED
            dst.writestr(zi, blob)
        for name, blob in (added_deflated or {}).items():
            zi = zipfile.ZipInfo(name)
            zi.compress_type = zipfile.ZIP_DEFLATED
            dst.writestr(zi, blob, compresslevel=9)


def signing_config(jdk_bin: Path) -> tuple[Path, str, str]:
    """(keystore, alias, password). FF7FS_QUEST_KEYSTORE keeps an existing install updatable;
    otherwise a local keystore is generated once (never committed)."""
    env_ks = os.environ.get("FF7FS_QUEST_KEYSTORE")
    if env_ks:
        return Path(env_ks), os.environ["FF7FS_QUEST_KEY_ALIAS"], os.environ.get("FF7FS_QUEST_KEY_PASS", "android")
    ks = BUILD / "keystore" / "quest-local.jks"
    if not ks.is_file():
        ks.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="ff7fs_ks_") as tmp:  # keytool dislikes non-ASCII paths
            tmp_ks = Path(tmp) / ks.name
            subprocess.run(
                [str(jdk_bin / "keytool.exe"), "-genkeypair", "-keystore", str(tmp_ks),
                 "-alias", "ff7fs-quest", "-keyalg", "RSA", "-keysize", "2048", "-validity", "10000",
                 "-storepass", "android", "-keypass", "android",
                 "-dname", "CN=FF7FS Quest Local Preservation, O=Community, C=US"],
                check=True, stdout=subprocess.DEVNULL,
            )
            shutil.copy2(tmp_ks, ks)
        print(f"[build_quest] Generated local signing keystore: {ks.relative_to(ROOT)}", flush=True)
    return ks, "ff7fs-quest", "android"


# ---------------------------------------------------------------------------- stages

def run_build_catalog() -> None:
    """mods/paks/build_catalog.py run as a script in this process: the Quest prep app embeds
    CPython and has no python executable to start."""
    import runpy
    script = ROOT / "mods" / "paks" / "build_catalog.py"
    argv = sys.argv
    sys.argv = [str(script)]
    try:
        runpy.run_path(str(script), run_name="__main__")
    except SystemExit as exc:
        if exc.code:
            raise RuntimeError(f"build_catalog.py exited with {exc.code}") from exc
    finally:
        sys.argv = argv


def build_native() -> tuple[Path, Path]:
    from native_vr.build_openxr import build_openxr
    return build_openxr()


def patched_libue4(xapk: Path) -> bytes:
    sys.path.insert(0, str(ROOT / "patches" / "binary"))
    from patch_libue4 import patch_bytes  # shared with emulador-pc-git
    from patch_libue4_quest import patch_bytes_quest
    data = patch_bytes(bytearray(read_libue4_from_xapk(xapk)))
    return bytes(patch_bytes_quest(data))


def build_host() -> dict[str, dict[str, bytes]]:
    """quest_host/ outputs: {"libs": {apk path: bytes}, "assets": {apk path: bytes}}."""
    from quest_host.build_host import HOST_LIB, build_host_lib, build_mods_payload
    from quest_host.python_runtime import build_python_payload
    build_host_lib()
    build_mods_payload()
    _, py_libs = build_python_payload(BUILD / "data" / "catalog.json")
    host_dir = HOST_LIB.parent
    libs = {f"lib/arm64-v8a/{name}": blob for name, blob in py_libs.items()}
    libs[HOST_LIB_APK] = HOST_LIB.read_bytes()
    assets = {f"assets/ff7fs/{n}": (host_dir / n).read_bytes() for n in HOST_ASSETS}
    return {"libs": libs, "assets": assets}


def build_apks(xapk: Path, ff7fs_oxr: Path, oxr_loader: Path, host: dict[str, dict[str, bytes]]) -> dict:
    jdk_bin = toolchain.jdk_bin()
    bt = toolchain.build_tools()
    apktool = toolchain.apktool_jar()
    keystore, alias, password = signing_config(jdk_bin)
    java = str(jdk_bin / "java.exe")

    print("[build_quest] Patching libUE4.so (shared patches + Quest)...", flush=True)
    libue4 = patched_libue4(xapk)
    APK_DIR.mkdir(parents=True, exist_ok=True)

    # apktool/aapt2 cannot open non-ASCII paths: work entirely in %TEMP%.
    with tempfile.TemporaryDirectory(prefix="ff7fs_quest_apk_") as tmp_str:
        tmp = Path(tmp_str)
        ks_tmp = tmp / "signing.jks"
        shutil.copy2(keystore, ks_tmp)
        with zipfile.ZipFile(xapk) as outer:
            for split in SPLIT_NAMES:
                outer.extract(split, tmp)

        decoded = tmp / "base_decoded"
        rebuilt = tmp / "base_rebuilt.apk"
        subprocess.run([java, "-Xmx2g", "-jar", str(apktool), "d", "-f", str(tmp / PACKAGE_APK), "-o", str(decoded)],
                       check=True)
        subprocess.run([sys.executable, str(ROOT / "patches" / "apk" / "patch_base.py"), str(decoded)], check=True)
        subprocess.run([sys.executable, str(ROOT / "patches" / "apk" / "patch_quest.py"), str(decoded)], check=True)
        subprocess.run([java, "-Xmx2g", "-jar", str(apktool), "b", "-f", str(decoded), "-o", str(rebuilt)], check=True)

        plan = {
            PACKAGE_APK: (rebuilt, APPGUARD_ASSETS, {}, {}, host["assets"]),
            "config.arm64_v8a.apk": (
                tmp / "config.arm64_v8a.apk", APPGUARD_LIBS, {LIBUE4: libue4},
                {OPENXR_LIBS[0]: oxr_loader.read_bytes(), OPENXR_LIBS[1]: ff7fs_oxr.read_bytes(), **host["libs"]},
                {},
            ),
            "obbassets.apk": (tmp / "obbassets.apk", set(), {}, {}, {}),
        }
        apksigner = bt / "lib" / "apksigner.jar"
        zipalign = bt / "zipalign.exe"
        for name, (source, excluded, replaced, added, assets) in plan.items():
            unsigned = tmp / f"{name}.unsigned"
            aligned = tmp / f"{name}.aligned"
            signed = tmp / f"{name}.signed"
            rewrite_zip(source, unsigned, excluded, replaced, added, assets)
            subprocess.run([str(zipalign), "-f", "-p", "4", str(unsigned), str(aligned)], check=True)
            subprocess.run(
                [java, "-Xmx1g", "-jar", str(apksigner), "sign", "--ks", str(ks_tmp), "--ks-key-alias", alias,
                 "--ks-pass", f"pass:{password}", "--key-pass", f"pass:{password}", "--min-sdk-version", "25",
                 "--v1-signing-enabled", "true", "--v2-signing-enabled", "true",
                 "--v3-signing-enabled", "true", "--v4-signing-enabled", "false",
                 "--out", str(signed), str(aligned)],
                check=True,
            )
            subprocess.run([java, "-jar", str(apksigner), "verify", "--min-sdk-version", "25", str(signed)], check=True)
            subprocess.run([str(zipalign), "-c", "-p", "4", str(signed)], check=True)
            shutil.copy2(signed, APK_DIR / name)
            print(f"  [APK OK] {name} ({(APK_DIR / name).stat().st_size:,} B)", flush=True)

    with zipfile.ZipFile(APK_DIR / "config.arm64_v8a.apk") as z:
        info = z.getinfo(LIBUE4)
        assert info.compress_type == zipfile.ZIP_STORED and z.read(LIBUE4) == libue4
        for lib in (*OPENXR_LIBS, *host["libs"]):
            li = z.getinfo(lib)
            assert li.compress_type == zipfile.ZIP_STORED and li.file_size > 0, lib
    with zipfile.ZipFile(APK_DIR / PACKAGE_APK) as z:
        for asset, blob in host["assets"].items():
            assert z.read(asset) == blob, asset

    report = {
        "target": "Meta Quest 3 / OpenXR (Horizon OS, Android 14)",
        "signing_alias": alias,
        "libUE4_patched_sha256": hashlib.sha256(libue4).hexdigest(),
        "apks": {p.name: {"bytes": p.stat().st_size, "sha256": sha256_file(p)} for p in sorted(APK_DIR.glob("*.apk"))},
    }
    (APK_DIR / "build-report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def run_build(force: bool = False, skip_apks: bool = False) -> dict:
    xapk = find_xapk()
    dlc = find_dlc_zip()
    stamp = load_stamp()
    hashes = stamp.setdefault("hashes", {})
    xapk_sig = file_quick_sig(xapk)
    dlc_sig = dlc_paks_sig(dlc)  # the XAPK inside the same zip is covered by xapk_sig

    # 1. Catalog
    cat_sig = sig(xapk_sig, dlc_sig, hash_paths([
        ROOT / "mods" / "paks" / "dump_masters.py",
        ROOT / "mods" / "paks" / "build_asset_index.py",
        ROOT / "mods" / "paks" / "build_catalog.py",
    ]))
    if force or not (BUILD / "data" / "catalog.json").is_file() or hashes.get("catalog") != cat_sig:
        print("[build_quest] Building DataTables & item catalog...", flush=True)
        from mods.paks.build_asset_index import build_asset_index
        from mods.paks.dump_masters import dump_all_masters
        dump_all_masters(xapk_path=xapk, dlc_path=dlc, verbose=False)
        build_asset_index(xapk_path=xapk, dlc_path=dlc)
        run_build_catalog()
        hashes["catalog"] = cat_sig
        save_stamp(stamp)

    # 2. Lua mod pak
    lua_inputs = (
        list((ROOT / "patches" / "lua").rglob("*.patch"))
        + list((ROOT / "mods" / "lua").rglob("*.lua"))
        + [ROOT / "mods" / "paks" / "build_lua_pak.py", ROOT / "tools" / "laya_logo_uasset.py"]
    )
    lua_sig = sig(xapk_sig, hash_paths(lua_inputs))
    lua_pak = MODS_OUT / "pakchunk9976_luamod-Android_ASTC_P.pak"
    if force or not lua_pak.is_file() or hashes.get("lua_pak") != lua_sig:
        print("[build_quest] Building the Lua mod pak...", flush=True)
        from mods.paks.build_lua_pak import build_lua_pak
        build_lua_pak(out_pak=lua_pak, xapk_path=xapk, verbose=False)
        hashes["lua_pak"] = lua_sig
        save_stamp(stamp)

    # 3. Auxiliary paks + Quest Engine.ini
    aux_inputs = [
        ROOT / "mods" / "paks" / "build_season_art_pak.py",
        ROOT / "mods" / "paks" / "build_native_bots_pak.py",
        ROOT / "mods" / "paks" / "build_navmesh_pak.py",
        ROOT / "mods" / "paks" / "build_ptbr_pak.py",
        ROOT / "patches" / "ptbr_overrides.json",
        ROOT / "patches" / "config" / "Engine.ini",
    ]
    aux_sig = sig(xapk_sig, dlc_sig, hash_paths(aux_inputs))
    aux_outputs = [
        MODS_OUT / "pakchunk9977_seasonart-Android_ASTC_P.pak",
        MODS_OUT / "pakchunk9978_nativebots-Android_ASTC_P.pak",
        MODS_OUT / "pakchunk9979_navbounds-Android_ASTC_P.pak",
        MODS_OUT / "pakchunk9981_ptbr-Android_ASTC_P.pak",
        MODS_OUT / "Engine.ini",
    ]
    # Optional (needs Season 1-3 XAPKs the user may not have): a missing 9977 does not force rebuilds.
    required_aux = [p for p in aux_outputs if "9977" not in p.name]
    if force or not all(p.is_file() for p in required_aux) or hashes.get("aux_paks") != aux_sig:
        print("[build_quest] Building auxiliary paks & Engine.ini...", flush=True)
        from mods.paks.build_native_bots_pak import build_native_bots_pak
        from mods.paks.build_navmesh_pak import build_navmesh_pak
        from mods.paks.build_ptbr_pak import build_ptbr_pak
        from mods.paks.build_season_art_pak import build_season_art_pak
        build_season_art_pak(xapk_path=xapk)
        build_native_bots_pak(xapk_path=xapk)
        build_navmesh_pak(xapk_path=xapk, dlc_path=dlc)
        build_ptbr_pak(xapk_path=xapk, dlc_path=dlc)
        MODS_OUT.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / "patches" / "config" / "Engine.ini", MODS_OUT / "Engine.ini")
        hashes["aux_paks"] = aux_sig
        save_stamp(stamp)

    # 4 + 5 + 6. Native OpenXR module, in-game host and APKs
    if not skip_apks:
        native_sig = sig(hash_paths([ROOT / "native_vr" / "ff7fs_openxr.cpp", ROOT / "native_vr" / "build_openxr.py"]))
        native_out = (BUILD / "native" / "libff7fs_openxr.so", BUILD / "native" / "libopenxr_loader.so")
        if force or not all(p.is_file() for p in native_out) or hashes.get("native") != native_sig:
            print("[build_quest] Building the OpenXR module...", flush=True)
            build_native()
            hashes["native"] = native_sig
            save_stamp(stamp)
        print("[build_quest] Building the in-game host (paks, embedded Python, server)...", flush=True)
        host = build_host()
        host_sig = sig(*(hashlib.sha256(b).hexdigest() for _, b in sorted({**host["libs"], **host["assets"]}.items())))
        apk_sig = sig(
            xapk_sig, hashes["native"], host_sig,
            hash_paths(list((ROOT / "patches" / "binary").rglob("*.py")) + list((ROOT / "patches" / "apk").rglob("*.py"))),
            os.environ.get("FF7FS_QUEST_KEYSTORE", "local"),
        )
        if force or not all((APK_DIR / s).is_file() for s in SPLIT_NAMES) or hashes.get("apks") != apk_sig:
            print("[build_quest] Building the Quest APK splits...", flush=True)
            build_apks(xapk, *native_out, host)
            hashes["apks"] = apk_sig
            save_stamp(stamp)

    stamp["xapk_sig"] = xapk_sig
    stamp["dlc_sig"] = dlc_sig
    save_stamp(stamp)
    print("[build_quest] build/ is up to date.", flush=True)
    return stamp


def main() -> int:
    parser = argparse.ArgumentParser(description="Meta Quest 3 build.")
    parser.add_argument("--force", action="store_true", help="Rebuild every stage")
    parser.add_argument("--skip-apks", action="store_true", help="Only build paks, catalog and Engine.ini")
    args = parser.parse_args()
    run_build(force=args.force, skip_apks=args.skip_apks)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
