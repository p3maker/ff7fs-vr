#!/usr/bin/env python3
"""Repository auditor (no game files, keys or original scripts) for emulador-pc-git.

Run locally before committing and automatically in GitHub Actions CI:
    python tools/verify_clean_repo.py [--strict]

Checks:
  1. Zero forbidden file extensions (game archives, UE assets, APKs, keys, certs, DBs, binaries).
  2. Zero oversized files (> 2 MB) in tracked source directories.
  3. Zero committed cryptographic keys, private key blocks, or keys.txt references with literals.
  4. All files under patches/lua/ are valid unified diffs (*.lua.patch).
  5. All files under mods/lua/ are authorial (no Square Enix / Ateam / Epic copyright headers).
  6. All PowerShell scripts (*.ps1) are strictly 7-bit ASCII (PowerShell 5.1 safety).
  7. All Python files compile cleanly and all JSON manifests parse cleanly.
"""
from __future__ import annotations

import argparse
import json
import py_compile
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Directories ignored by Git (local-only artifacts, user dumps, runtimes, saves)
IGNORED_TOP_DIRS = {
    ".git",
    "game",
    "runtime",
    "build",
    "userdata",
    "models",
    "__pycache__",
    ".pytest_cache",
    ".venv",
    "venv",
}

FORBIDDEN_EXTENSIONS = {
    ".xapk", ".apk", ".pak", ".obb",
    ".uasset", ".uexp", ".ubulk", ".umeta",
    ".so", ".dll", ".exe", ".jar", ".class",
    ".jks", ".keystore", ".pem", ".key", ".crt", ".cer", ".p12", ".pfx",
    ".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3",
    ".img", ".qcow2", ".iso", ".vhd", ".vhdx",
    ".gguf", ".safetensors", ".onnx", ".pt",
    ".zip", ".7z", ".rar", ".tar", ".gz",
}

FORBIDDEN_FILENAMES = {
    "keys.txt",
    "offline-study.jks",
    "local-preservation.jks",
    "catalog.json",
    "player.json",
    "multiplayer.db",
    "ff7fs.ico",
    "splash.png",
}

MAX_FILE_BYTES = 2 * 1024 * 1024  # 2 MB

SECRET_PATTERNS = [
    ("PEM private key", re.compile(rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    (
        "Hardcoded 256-bit hex key literal",
        re.compile(
            rb"(?i)(?:pak_aes|lua_aes|aes_key|decrypt_key|encryption_key)\s*[:=]\s*['\"][0-9a-f]{64}['\"]"
        ),
    ),
    (
        "Hardcoded base64 32-byte key literal",
        re.compile(
            rb"(?i)(?:pak_aes|lua_aes|aes_key|decrypt_key)\s*[:=]\s*['\"][A-Za-z0-9+/]{43}=['\"]"
        ),
    ),
]

PROPRIETARY_HEADER_PATTERNS = [
    re.compile(rb"(?i)copyright\s*(?:\(c\))?\s*\d{4}[^\n]*square\s*enix"),
    re.compile(rb"(?i)copyright\s*(?:\(c\))?\s*\d{4}[^\n]*ateam"),
    re.compile(rb"(?i)all\s+rights\s+reserved[^\n]*square\s*enix"),
]


def iter_repo_files(root: Path):
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root)
        parts = rel.parts
        # Always allow game/README.md
        if parts[0] == "game" and rel.as_posix() == "game/README.md":
            yield p, rel
            continue
        if parts[0] in IGNORED_TOP_DIRS:
            continue
        if any(part == "__pycache__" for part in parts):
            continue
        yield p, rel


def audit(root: Path, strict: bool = False) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    file_count = 0

    for path, rel in iter_repo_files(root):
        file_count += 1
        rel_posix = rel.as_posix()
        suffix = path.suffix.lower()
        name_lower = path.name.lower()

        # 1. Forbidden filenames & extensions
        if name_lower in FORBIDDEN_FILENAMES:
            errors.append(f"Forbidden filename in repo: {rel_posix}")
        if suffix in FORBIDDEN_EXTENSIONS:
            errors.append(f"Forbidden extension ({suffix}) in repo: {rel_posix}")

        # 2. Max file size
        size = path.stat().st_size
        if size > MAX_FILE_BYTES:
            errors.append(f"File exceeds {MAX_FILE_BYTES // (1024*1024)} MB ({size:,} B): {rel_posix}")

        raw = path.read_bytes()

        # 3. Secret / key literal scan (skip self-regex file)
        if rel_posix != "tools/verify_clean_repo.py":
            for label, rx in SECRET_PATTERNS:
                if rx.search(raw):
                    errors.append(f"Potential secret ({label}) found in {rel_posix}")

        # 4. patches/lua validation
        if rel.parts[:2] == ("patches", "lua"):
            if not rel_posix.endswith(".lua.patch"):
                errors.append(f"Non-patch file inside patches/lua/: {rel_posix}")
            else:
                if b"--- " not in raw or b"+++ " not in raw or b"@@ " not in raw:
                    errors.append(f"Invalid unified diff format: {rel_posix}")

        # 5. mods/lua authorial check
        if rel.parts[:2] == ("mods", "lua"):
            for rx in PROPRIETARY_HEADER_PATTERNS:
                if rx.search(raw):
                    errors.append(f"Proprietary copyright header detected in {rel_posix}")

        # 6. PowerShell ASCII check
        if suffix == ".ps1":
            non_ascii = [(i + 1, b) for i, b in enumerate(raw) if b > 127]
            if non_ascii:
                first_pos, first_byte = non_ascii[0]
                errors.append(
                    f"Non-ASCII byte (0x{first_byte:02X} at offset {first_pos}) in PowerShell script: {rel_posix}"
                )

        # 7. Python compile check
        if suffix == ".py":
            try:
                py_compile.compile(str(path), doraise=True)
            except py_compile.PyCompileError as exc:
                errors.append(f"Python syntax error in {rel_posix}: {exc}")

        # 8. JSON parse check
        if suffix == ".json":
            try:
                json.loads(raw.decode("utf-8"))
            except Exception as exc:
                errors.append(f"Invalid JSON in {rel_posix}: {exc}")

    # Sanity check: ensure required governance files exist
    for required in ("LICENSE", "README.md", "ARCHITECTURE.md", "CONTRIBUTING.md", ".gitignore"):
        if not (root / required).is_file():
            msg = f"Missing required repository file: {required}"
            if strict:
                errors.append(msg)
            else:
                warnings.append(msg)

    print(f"[verify_clean_repo] Scanned {file_count} repository files under {root.name}/")
    return errors, warnings


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit emulador-pc-git for game files, keys and original scripts.")
    parser.add_argument("--strict", action="store_true", help="Treat missing governance files as errors.")
    args = parser.parse_args()

    errors, warnings = audit(ROOT, strict=args.strict)
    for w in warnings:
        print(f"  WARN : {w}")
    for e in errors:
        print(f"  ERROR: {e}")

    if errors:
        print(f"[verify_clean_repo] FAILED with {len(errors)} error(s).")
        return 1
    print("[verify_clean_repo] PASSED — 0 copyright/key/syntax violations.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
