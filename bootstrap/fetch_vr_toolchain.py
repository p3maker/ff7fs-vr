#!/usr/bin/env python3
"""Download the Quest-only native toolchain into runtime/: Android NDK r27c and the Khronos OpenXR
loader for Android (Apache-2.0). Both are only needed to compile native_vr/ff7fs_openxr.cpp.

    python bootstrap/fetch_vr_toolchain.py

Skips anything already present (or provided through FF7FS_NDK_ROOT / FF7FS_OPENXR_DIR).
"""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bootstrap import toolchain  # noqa: E402

MANIFEST = ROOT / "bootstrap" / "runtime_manifest.json"


def download(url: str, dest: Path, label: str) -> Path:
    print(f"[fetch_vr_toolchain] Downloading {label}...", flush=True)
    req = urllib.request.Request(url, headers={"User-Agent": "ff7fs-quest-bootstrap"})
    with urllib.request.urlopen(req) as resp, open(dest, "wb") as out:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        last = -10
        while chunk := resp.read(4 * 1024 * 1024):
            out.write(chunk)
            done += len(chunk)
            if total:
                pct = done * 100 // total
                if pct >= last + 10:
                    print(f"  {label}: {pct}% ({done // (1024 * 1024)} MB)", flush=True)
                    last = pct
    return dest


def extract_strip_root(zip_path: Path, dest: Path) -> None:
    """Extract a zip whose members share one top-level folder, dropping that folder."""
    with zipfile.ZipFile(zip_path) as z:
        names = [n for n in z.namelist() if n and not n.endswith("/")]
        prefix = names[0].split("/", 1)[0] + "/"
        strip = all(n.startswith(prefix) for n in names)
        for info in z.infolist():
            if info.is_dir():
                continue
            rel = info.filename[len(prefix):] if strip else info.filename
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(target, "wb") as out:
                while buf := src.read(1024 * 1024):
                    out.write(buf)


def ensure_ndk(cfg: dict) -> None:
    try:
        print(f"[fetch_vr_toolchain] NDK present: {toolchain.ndk_root()}")
        return
    except FileNotFoundError:
        pass
    dest = toolchain.RUNTIME / cfg["dest"]
    with tempfile.TemporaryDirectory(prefix="ff7fs_ndk_") as tmp:
        zpath = download(cfg["url"], Path(tmp) / "ndk.zip", f"Android NDK {cfg['version']}")
        print("[fetch_vr_toolchain] Extracting NDK (this takes a while)...", flush=True)
        extract_strip_root(zpath, dest)
    print(f"[fetch_vr_toolchain] NDK ready: {toolchain.ndk_root()}")


def ensure_openxr(cfg: dict) -> None:
    try:
        print(f"[fetch_vr_toolchain] OpenXR loader present: {toolchain.openxr_dir()}")
        return
    except FileNotFoundError:
        pass
    dest = toolchain.RUNTIME / cfg["dest"]
    with tempfile.TemporaryDirectory(prefix="ff7fs_oxr_") as tmp:
        aar = download(cfg["url"], Path(tmp) / "openxr.aar", f"OpenXR loader {cfg['version']}")
        sha1 = hashlib.sha1(aar.read_bytes()).hexdigest()
        if sha1 != cfg["sha1"]:
            raise RuntimeError(f"OpenXR loader SHA-1 mismatch: {sha1} != {cfg['sha1']}")
        dest.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(aar) as z:
            z.extractall(dest)
    print(f"[fetch_vr_toolchain] OpenXR loader ready: {toolchain.openxr_dir()}")


def main() -> int:
    toolchain.apply_local_paths()
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    ensure_openxr(manifest["openxr_loader"])
    ensure_ndk(manifest["android_ndk"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
