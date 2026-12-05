#!/usr/bin/env python3
"""Embedded Python for the in-game server on the Meta Quest.

Downloads the official CPython for Android (python.org) and the pure-Python packages the server
needs (pinned with SHA-256 in bootstrap/runtime_manifest.json) into runtime/python-android/, then
packs what the headset needs:

  build/host/python.tar  ff7fs/python/  trimmed standard library + lib-dynload + site-packages
                         ff7fs/server/  server/*.py (the copy synced from emulador-pc-git)
                         ff7fs/data/    catalog.json (built from the user's game files)
  shared libraries       libpython3.14.so and its OpenSSL/SQLite libraries, which go into the
                         APK's lib/arm64-v8a/ (as in CPython's own Android testbed)

quest_host/ff7fs_host.c extracts python.tar into the app's files/ when its id changes and runs
the server in a thread of the game process.

    python quest_host/python_runtime.py      # fetch + build build/host/python.tar
"""
from __future__ import annotations

import hashlib
import io
import json
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bootstrap import toolchain  # noqa: E402

MANIFEST = ROOT / "bootstrap" / "runtime_manifest.json"
OUT_DIR = ROOT / "build" / "host"
PY_VER = "3.14"
TRIPLET = "aarch64-linux-android"

# Shared libraries loaded by name, so they must sit in the APK's native library directory.
APK_LIBS = ("libpython3.14.so", "libcrypto_python.so", "libssl_python.so", "libsqlite3_python.so")

# Standard library parts a headless HTTP server never imports.
STDLIB_SKIP_DIRS = {
    "test", "idlelib", "tkinter", "turtledemo", "ensurepip", "pydoc_data", "site-packages",
    f"config-{PY_VER}-{TRIPLET}", "__pycache__", "venv", "lib2to3", "__phello__",
}
STDLIB_SKIP_FILES = {"turtle.py", "pydoc.py"}
DYNLOAD_SKIP_PREFIXES = ("_test", "_xxtest", "xx", "_ctypes_test")
# Server modules that only make sense on the PC (DNS redirect, MITM proxy, TLS certificates,
# the Laya neural model, which needs PyTorch). The server falls back without Laya.
SERVER_SKIP = {"ff7fs_dns.py", "mitm_redirect.py", "gen_certs.py", "laya_brain.py"}


def _manifest() -> dict:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))["python_android"]


def runtime_dir() -> Path:
    return toolchain.RUNTIME / _manifest()["dest"]


def _fetch(url: str, sha256: str, dest: Path) -> Path:
    if dest.is_file() and hashlib.sha256(dest.read_bytes()).hexdigest() == sha256:
        return dest
    print(f"[python_runtime] Downloading {url.rsplit('/', 1)[1]}...", flush=True)
    req = urllib.request.Request(url, headers={"User-Agent": "ff7fs-quest-bootstrap"})
    with urllib.request.urlopen(req) as resp:
        data = resp.read()
    digest = hashlib.sha256(data).hexdigest()
    if digest != sha256:
        raise RuntimeError(f"SHA-256 mismatch for {url}: {digest} != {sha256}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return dest


def ensure_runtime() -> Path:
    """Download (once) the CPython for Android archive and the package files; return runtime dir."""
    cfg = _manifest()
    rt = runtime_dir()
    _fetch(cfg["url"], cfg["sha256"], rt / "downloads" / cfg["url"].rsplit("/", 1)[1])
    for pkg in cfg["packages"]:
        _fetch(pkg["url"], pkg["sha256"], rt / "downloads" / pkg["url"].rsplit("/", 1)[1])
    return rt


def _stdlib_members(archive: Path) -> tuple[dict[str, bytes], dict[str, bytes]]:
    """prefix/lib/python3.14/** (trimmed) and the APK libraries from the CPython archive."""
    members: dict[str, bytes] = {}
    libs: dict[str, bytes] = {}
    stdlib = f"prefix/lib/python{PY_VER}/"
    with tarfile.open(archive, "r:gz") as tf:
        for ti in tf:
            if not ti.isfile():
                continue
            name = ti.name[2:] if ti.name.startswith("./") else ti.name
            if name.startswith("prefix/lib/") and name.count("/") == 2 and name.rsplit("/", 1)[1] in APK_LIBS:
                libs[name.rsplit("/", 1)[1]] = tf.extractfile(ti).read()
                continue
            if not name.startswith(stdlib):
                continue
            rel = name[len(stdlib):]
            parts = rel.split("/")
            if any(p in STDLIB_SKIP_DIRS for p in parts[:-1]) or rel in STDLIB_SKIP_FILES:
                continue
            if parts[0] == "lib-dynload" and parts[-1].startswith(DYNLOAD_SKIP_PREFIXES):
                continue
            members[f"ff7fs/python/lib/python{PY_VER}/{rel}"] = tf.extractfile(ti).read()
    missing = [n for n in APK_LIBS if n not in libs]
    if missing:
        raise RuntimeError(f"{archive.name} lacks {missing}")
    return members, libs


def _package_members(rt: Path) -> dict[str, bytes]:
    site = f"ff7fs/python/lib/python{PY_VER}/site-packages/"
    members: dict[str, bytes] = {}
    for pkg in _manifest()["packages"]:
        path = rt / "downloads" / pkg["url"].rsplit("/", 1)[1]
        if path.suffix == ".whl":
            with zipfile.ZipFile(path) as z:
                for info in z.infolist():
                    if info.is_dir() or info.filename.endswith((".c", ".h", ".pyx", ".pxd", ".so")):
                        continue
                    members[site + info.filename] = z.read(info)
        else:  # sdist: only the pure-Python modules listed in the manifest
            wanted = set(pkg["sdist_members"])
            with tarfile.open(path, "r:gz") as tf:
                for ti in tf:
                    rel = ti.name.split("/", 1)[1] if "/" in ti.name else ti.name
                    if ti.isfile() and rel in wanted:
                        members[site + rel] = tf.extractfile(ti).read()
                        wanted.discard(rel)
            if wanted:
                raise RuntimeError(f"{path.name} lacks {sorted(wanted)}")
    return members


CATALOG_MEMBER = "ff7fs/data/catalog.json"


def python_base_members() -> tuple[dict[str, bytes], dict[str, bytes]]:
    """({python.tar member: bytes} without the catalog, {APK library name: bytes}).

    The Quest prep app carries these members as assets/prep/python_base.tar (also its own
    Python) and adds the catalog it builds from the user's files (write_python_payload)."""
    rt = ensure_runtime()
    cfg = _manifest()
    members, libs = _stdlib_members(rt / "downloads" / cfg["url"].rsplit("/", 1)[1])
    members.update(_package_members(rt))
    for src in sorted((ROOT / "server").glob("*.py")):
        if src.name not in SERVER_SKIP:
            members[f"ff7fs/server/{src.name}"] = src.read_bytes()
    return members, libs


def build_python_payload(catalog: Path, out_dir: Path = OUT_DIR) -> tuple[Path, dict[str, bytes]]:
    """Write build/host/python.tar (+ python.id) and return (tar path, {lib name: bytes})."""
    members, libs = python_base_members()
    return write_python_payload(members, catalog.read_bytes(), out_dir), libs


def read_tar_members(path: Path) -> dict[str, bytes]:
    with tarfile.open(path, "r") as tf:
        return {ti.name: tf.extractfile(ti).read() for ti in tf if ti.isfile()}


def write_python_payload(base: dict[str, bytes], catalog: bytes, out_dir: Path = OUT_DIR) -> Path:
    """python.tar = base members + catalog, in a fixed order (same inputs, same id)."""
    members = {**base, CATALOG_MEMBER: catalog}
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tf:
        for name in sorted(members):  # deterministic: same inputs give the same id
            ti = tarfile.TarInfo(name)
            ti.size = len(members[name])
            ti.mode = 0o644
            ti.mtime = 0
            tf.addfile(ti, io.BytesIO(members[name]))
    data = buf.getvalue()
    out_dir.mkdir(parents=True, exist_ok=True)
    tar_path = out_dir / "python.tar"
    tar_path.write_bytes(data)
    (out_dir / "python.id").write_text(hashlib.sha256(data).hexdigest()[:32] + "\n", encoding="ascii")
    print(f"[python_runtime] {tar_path.name}: {len(members)} files, {len(data) / 1e6:.1f} MB", flush=True)
    return tar_path


def python_include_dir() -> Path:
    """Headers for compiling quest_host/ff7fs_host.c (extracted once from the archive)."""
    rt = ensure_runtime()
    inc = rt / "include" / f"python{PY_VER}"
    if not (inc / "Python.h").is_file():
        cfg = _manifest()
        prefix = f"prefix/include/python{PY_VER}/"
        with tarfile.open(rt / "downloads" / cfg["url"].rsplit("/", 1)[1], "r:gz") as tf:
            for ti in tf:
                name = ti.name[2:] if ti.name.startswith("./") else ti.name
                if ti.isfile() and name.startswith(prefix):
                    target = inc / name[len(prefix):]
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(tf.extractfile(ti).read())
    return inc


def main() -> int:
    toolchain.apply_local_paths()
    catalog = ROOT / "build" / "data" / "catalog.json"
    if not catalog.is_file():
        print("[python_runtime] build/data/catalog.json missing. Run `python bootstrap/build_quest.py` first.")
        return 1
    build_python_payload(catalog)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
