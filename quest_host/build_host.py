#!/usr/bin/env python3
"""Build the in-game host for the Meta Quest (see quest_host/ff7fs_host.c):

  build/host/libff7fs_host.so  NDK r27c, aarch64-linux-android29-clang, CPython headers
  build/host/mods.tar (+ .id)  build/mods/*.pak, Engine.ini with settings.ini applied, settings.ini
                               and ff7fs/remove.txt (retired paks), extracted into files/
  build/host/python.tar (+ .id) and the libpython libraries, by quest_host/python_runtime.py

    python quest_host/build_host.py
"""
from __future__ import annotations

import hashlib
import io
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bootstrap import toolchain  # noqa: E402

SRC = ROOT / "quest_host" / "ff7fs_host.c"
OUT_DIR = ROOT / "build" / "host"
HOST_LIB = OUT_DIR / "libff7fs_host.so"
MODS_DIR = ROOT / "build" / "mods"
SETTINGS_INI = ROOT / "settings.ini"
PAKS_REL = "UE4Game/Game/Game/Saved/Paks"
ENGINE_INI_REL = "UE4Game/Game/Game/Saved/Config/Android/Engine.ini"
RETIRED_PAKS = ("pakchunk9980_events-Android_ASTC_P.pak",)
# Optional large scenario PAKs (e.g. Costa del Sol, 2.85 GB) are deployed via quest_session.py
# directly into Saved/Paks; embedding them in base.apk exceeds ZIP32/zipalign limits.
MAX_EMBED_PAK_BYTES = 64 * 1048576


def build_host_lib() -> Path:
    from quest_host.python_runtime import python_include_dir
    ndk_bin = toolchain.ndk_root() / "toolchains" / "llvm" / "prebuilt" / "windows-x86_64" / "bin"
    clang = ndk_bin / "aarch64-linux-android29-clang.cmd"
    if not clang.is_file():
        raise FileNotFoundError(f"Missing NDK clang: {clang}")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    # clang/lld on Windows fail on non-ASCII paths (e.g. "Área de Trabalho"): build in %TEMP%.
    with tempfile.TemporaryDirectory(prefix="ff7fs_host_build_") as tmp_str:
        tmp = Path(tmp_str)
        shutil.copy2(SRC, tmp / SRC.name)
        shutil.copytree(python_include_dir(), tmp / "include")
        out_tmp = tmp / HOST_LIB.name
        subprocess.run([
            str(clang), "-std=c11", "-O2", f"-ffile-prefix-map={tmp}=.", "-Wall", "-Wextra", "-Werror", "-fPIC", "-shared",
            f"-I{tmp / 'include'}", str(tmp / SRC.name), "-landroid", "-llog", "-ldl",
            "-Wl,-soname,libff7fs_host.so", "-Wl,--no-undefined", "-o", str(out_tmp),
        ], check=True)
        shutil.copy2(out_tmp, HOST_LIB)
    print(f"[build_host] {HOST_LIB.relative_to(ROOT)} ({HOST_LIB.stat().st_size:,} B)", flush=True)
    return HOST_LIB


def _write_tar(members: dict[str, bytes], name: str) -> Path:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tf:
        for member in sorted(members):
            ti = tarfile.TarInfo(member)
            ti.size = len(members[member])
            ti.mode = 0o644
            ti.mtime = 0
            tf.addfile(ti, io.BytesIO(members[member]))
    data = buf.getvalue()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / f"{name}.tar"
    path.write_bytes(data)
    (OUT_DIR / f"{name}.id").write_text(hashlib.sha256(data).hexdigest()[:32] + "\n", encoding="ascii")
    return path


def build_mods_payload() -> Path:
    from tools.quest_session import patched_engine_ini, read_settings
    engine = MODS_DIR / "Engine.ini"
    # Optional local scenario PAKs (pakchunk98*, e.g. Costa del Sol city/audio/gameplay) are
    # deployed directly to Saved/Paks via quest_session.py and never embedded inside base.apk.
    paks = [
        p for p in sorted(MODS_DIR.glob("*.pak"))
        if p.stat().st_size <= MAX_EMBED_PAK_BYTES and not p.name.startswith("pakchunk98")
    ]
    if not engine.is_file() or not paks:
        raise FileNotFoundError("build/mods is incomplete. Run `python bootstrap/build_quest.py` first.")
    members = {f"{PAKS_REL}/{p.name}": p.read_bytes() for p in paks}
    members[ENGINE_INI_REL] = patched_engine_ini(engine.read_bytes(), read_settings())
    if SETTINGS_INI.is_file():
        members["ff7fs_settings.ini"] = SETTINGS_INI.read_bytes()
    members["ff7fs/remove.txt"] = "".join(f"{PAKS_REL}/{n}\n" for n in RETIRED_PAKS).encode("ascii")
    path = _write_tar(members, "mods")
    print(f"[build_host] {path.relative_to(ROOT)}: {len(paks)} paks, Engine.ini, settings.ini "
          f"({path.stat().st_size / 1e6:.1f} MB)", flush=True)
    return path


def main() -> int:
    toolchain.apply_local_paths()
    build_host_lib()
    build_mods_payload()
    from quest_host.python_runtime import build_python_payload
    build_python_payload(ROOT / "build" / "data" / "catalog.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
