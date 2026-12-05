#!/usr/bin/env python3
"""Build libooz.so: the open-source Oodle decompressor for reading the game paks on the Quest.

The game's paks are compressed with Oodle (Kraken), whose library exists only for the PC. ooz
(Powzix, GPL-3.0-or-later) decompresses the same formats; on the 1.0.28 paks it is byte-identical
to the official Oodle library (all 69,170 Oodle blocks of the main pak, checked on 2026-12-05).

  1. Downloads kraken.cpp, lzna.cpp, bitknit.cpp at a pinned commit and SIMDe's amalgamated
     x86/sse2.h (MIT), all checked against the SHA-256 in bootstrap/runtime_manifest.json, into
     runtime/ooz/.
  2. Points them at quest_prep/ooz_compat.h instead of the MSVC stdafx.h and replaces ooz's
     command-line tool with one exported C function:
         int ooz_decompress(const uint8_t *src, size_t src_len, uint8_t *dst, size_t dst_len);
     It returns dst_len on success and may write up to 64 bytes past dst + dst_len.
  3. Compiles build/prep/libooz.so with the NDK (arm64, libc++ linked statically).

mods/paks/pak_v9.py loads it when there is no Oodle DLL (FF7FS_OOZ_LIB or libooz.so).

    python quest_prep/build_ooz.py
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bootstrap import toolchain  # noqa: E402

MANIFEST = ROOT / "bootstrap" / "runtime_manifest.json"
COMPAT = ROOT / "quest_prep" / "ooz_compat.h"
OUT = ROOT / "build" / "prep" / "libooz.so"
CLI_MARKER = "// The decompressor will write outside of the target buffer."
EXPORT = '''
extern "C" __attribute__((visibility("default")))
int ooz_decompress(const uint8_t *src, size_t src_len, uint8_t *dst, size_t dst_len) {
  return Kraken_Decompress(src, src_len, dst, dst_len);
}
'''


def _manifest() -> dict:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))["ooz"]


def _fetch(url: str, sha256: str, dest: Path) -> bytes:
    if dest.is_file():
        data = dest.read_bytes()
        if hashlib.sha256(data).hexdigest() == sha256:
            return data
    print(f"[build_ooz] Downloading {url.rsplit('/', 1)[1]}...", flush=True)
    req = urllib.request.Request(url, headers={"User-Agent": "ff7fs-quest-bootstrap"})
    with urllib.request.urlopen(req) as resp:
        data = resp.read()
    digest = hashlib.sha256(data).hexdigest()
    if digest != sha256:
        raise RuntimeError(f"SHA-256 mismatch for {url}: {digest} != {sha256}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return data


def sources() -> dict[str, bytes]:
    """{relative path: content} of the adapted ooz sources, ooz_compat.h and x86/sse2.h."""
    cfg = _manifest()
    rt = toolchain.RUNTIME / cfg["dest"]
    out: dict[str, bytes] = {"ooz_compat.h": COMPAT.read_bytes()}
    for f in cfg["files"]:
        name = f["url"].rsplit("/", 1)[1]
        text = _fetch(f["url"], f["sha256"], rt / name).decode("latin-1")
        if text.count('#include "stdafx.h"') != 1:
            raise RuntimeError(f"{name}: expected one stdafx.h include")
        text = text.replace('#include "stdafx.h"', '#include "ooz_compat.h"')
        if name == "kraken.cpp":
            if text.count(CLI_MARKER) != 1:
                raise RuntimeError("kraken.cpp: command-line section marker not found")
            text = text[: text.index(CLI_MARKER)] + EXPORT
        out[name] = text.encode("latin-1")
    simde = cfg["simde"]
    archive = rt / simde["url"].rsplit("/", 1)[1]
    _fetch(simde["url"], simde["sha256"], archive)
    with tarfile.open(archive, "r:xz") as tf:
        out["x86/sse2.h"] = tf.extractfile(simde["member"]).read()
    return out


def build_ooz() -> Path:
    clang = toolchain.ndk_root() / "toolchains" / "llvm" / "prebuilt" / "windows-x86_64" / "bin" / "clang++.exe"
    if not clang.is_file():
        raise FileNotFoundError(f"Missing NDK clang++: {clang}")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    # clang/lld on Windows fail on non-ASCII paths (e.g. "Área de Trabalho"): build in %TEMP%.
    with tempfile.TemporaryDirectory(prefix="ff7fs_ooz_build_") as tmp_str:
        tmp = Path(tmp_str)
        for rel, data in sources().items():
            (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
            (tmp / rel).write_bytes(data)
        out_tmp = tmp / OUT.name
        subprocess.run([
            str(clang), "--target=aarch64-linux-android29", "-std=c++14", "-O2", "-w", "-fPIC", "-shared",
            "-fvisibility=hidden", f"-I{tmp}", *(str(tmp / n) for n in ("kraken.cpp", "lzna.cpp", "bitknit.cpp")),
            "-static-libstdc++", "-Wl,-soname,libooz.so", "-Wl,--no-undefined", "-o", str(out_tmp),
        ], check=True)
        shutil.copy2(out_tmp, OUT)
    print(f"[build_ooz] {OUT.relative_to(ROOT)} ({OUT.stat().st_size:,} B)", flush=True)
    return OUT


if __name__ == "__main__":
    build_ooz()
