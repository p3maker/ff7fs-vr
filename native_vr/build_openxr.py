#!/usr/bin/env python3
"""Compile native_vr/ff7fs_openxr.cpp into build/native/libff7fs_openxr.so (Android NDK r27c,
aarch64-linux-android29-clang++, Khronos OpenXR 1.1.65 headers/loader).

    python native_vr/build_openxr.py
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bootstrap import toolchain  # noqa: E402

SRC = ROOT / "native_vr" / "ff7fs_openxr.cpp"
OUT_DIR = ROOT / "build" / "native"
OUT = OUT_DIR / "libff7fs_openxr.so"
LOADER_OUT = OUT_DIR / "libopenxr_loader.so"


def build_openxr() -> tuple[Path, Path]:
    """Return (libff7fs_openxr.so, libopenxr_loader.so) under build/native/."""
    ndk_bin = toolchain.ndk_root() / "toolchains" / "llvm" / "prebuilt" / "windows-x86_64" / "bin"
    clangxx = ndk_bin / "aarch64-linux-android29-clang++.cmd"
    oxr = toolchain.openxr_dir()
    oxr_inc = toolchain.openxr_include(oxr)
    oxr_lib = oxr / "jni" / "arm64-v8a" / "libopenxr_loader.so"
    if not clangxx.is_file():
        raise FileNotFoundError(f"Missing NDK clang++: {clangxx}")
    if not (oxr_inc / "openxr" / "openxr.h").is_file():
        raise FileNotFoundError(f"Missing OpenXR headers: {oxr_inc}")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    # clang/lld on Windows fail on non-ASCII paths (e.g. "Área de Trabalho"): build in %TEMP%.
    with tempfile.TemporaryDirectory(prefix="ff7fs_oxr_build_") as tmp_str:
        tmp = Path(tmp_str)
        shutil.copy2(SRC, tmp / SRC.name)
        shutil.copytree(oxr_inc, tmp / "include")
        (tmp / "lib").mkdir()
        shutil.copy2(oxr_lib, tmp / "lib" / "libopenxr_loader.so")
        out_tmp = tmp / OUT.name
        cmd = [
            str(clangxx), "-std=c++17", "-O2", f"-ffile-prefix-map={tmp}=.", "-Wall", "-Wextra", "-Wno-missing-field-initializers",
            "-fPIC", "-shared", f"-I{tmp / 'include'}", str(tmp / SRC.name),
            f"-L{tmp / 'lib'}", "-lopenxr_loader", "-lEGL", "-lGLESv3", "-lOpenSLES", "-landroid", "-llog",
            "-static-libstdc++", "-Wl,-soname,libff7fs_openxr.so", "-o", str(out_tmp),
        ]
        subprocess.run(cmd, check=True)
        shutil.copy2(out_tmp, OUT)
    shutil.copy2(oxr_lib, LOADER_OUT)
    print(f"[build_openxr] {OUT.relative_to(ROOT)} ({OUT.stat().st_size:,} B)", flush=True)
    return OUT, LOADER_OUT


def main() -> int:
    toolchain.apply_local_paths()
    build_openxr()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
