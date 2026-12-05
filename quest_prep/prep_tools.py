#!/usr/bin/env python3
"""Third-party pieces of the Quest prep pipeline, pinned in bootstrap/runtime_manifest.json:

  - smali/baksmali (+ dexlib2, ANTLR 3 runtime, Guava) in runtime/smali/, and DexTool
    (quest_prep/java/) compiled against them into build/prep/classes/;
  - the shared download helper (SHA-256 checked) also used by build_ooz.py.

    python quest_prep/prep_tools.py      # fetch the jars, compile DexTool
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bootstrap import toolchain  # noqa: E402

MANIFEST = ROOT / "bootstrap" / "runtime_manifest.json"
JAVA_SRC = ROOT / "quest_prep" / "java"
CLASSES = ROOT / "build" / "prep" / "classes"


def manifest(key: str) -> dict:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))[key]


def fetch(url: str, sha256: str, dest: Path, tag: str = "prep_tools") -> bytes:
    """Download url into dest once; the content must match sha256."""
    if dest.is_file():
        data = dest.read_bytes()
        if hashlib.sha256(data).hexdigest() == sha256:
            return data
    print(f"[{tag}] Downloading {url.rsplit('/', 1)[1]}...", flush=True)
    req = urllib.request.Request(url, headers={"User-Agent": "ff7fs-quest-bootstrap"})
    with urllib.request.urlopen(req) as resp:
        data = resp.read()
    digest = hashlib.sha256(data).hexdigest()
    if digest != sha256:
        raise RuntimeError(f"SHA-256 mismatch for {url}: {digest} != {sha256}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return data


def smali_jars() -> list[Path]:
    cfg = manifest("smali")
    out = []
    for jar in cfg["jars"]:
        dest = toolchain.RUNTIME / cfg["dest"] / jar["url"].rsplit("/", 1)[1]
        fetch(jar["url"], jar["sha256"], dest)
        out.append(dest)
    return out


def build_dextool() -> str:
    """Compile DexTool when its source changed; return the java classpath that runs it."""
    jars = smali_jars()
    cp = os.pathsep.join(str(j) for j in jars)
    sources = sorted(JAVA_SRC.rglob("*.java"))
    stamp = CLASSES / ".sources.sha256"
    digest = hashlib.sha256(b"".join(s.read_bytes() for s in sources) + cp.encode()).hexdigest()
    if not (stamp.is_file() and stamp.read_text(encoding="ascii") == digest):
        CLASSES.mkdir(parents=True, exist_ok=True)
        jdk = toolchain.jdk_bin()
        subprocess.run([str(jdk / "javac.exe"), "--release", "11", "-Xlint:all", "-Werror", "-cp", cp,
                        "-d", str(CLASSES), *map(str, sources)], check=True)
        stamp.write_text(digest, encoding="ascii")
        print(f"[prep_tools] Compiled {len(sources)} Java source(s) into {CLASSES.relative_to(ROOT)}", flush=True)
    return os.pathsep.join([str(CLASSES), cp])


def run_dextool(*args: str) -> None:
    """Run DexTool on the PC (the Quest app calls the same class in-process)."""
    java = toolchain.jdk_bin() / "java.exe"
    subprocess.run([str(java), "-Xmx2g", "-cp", build_dextool(), "io.github.p3maker.ff7fsvr.DexTool", *args],
                   check=True)


if __name__ == "__main__":
    print(build_dextool())
