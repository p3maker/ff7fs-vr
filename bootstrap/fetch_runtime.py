#!/usr/bin/env python3
"""Download and provision isolated portable runtimes into runtime/.

Idempotent: skips any component already installed under runtime/.
Components provisioned:
  - runtime/python/  (Python 3.12 embeddable + pip + server/requirements.txt)
  - runtime/jdk21/   (Eclipse Temurin JDK 21 for apktool, keytool, apksigner)
  - runtime/tools/   (apktool.jar, oo2core_9_win64.dll, optional luac53.exe)
  - runtime/sdk/     (Android platform-tools, build-tools, emulator, API 35 x86_64 image)
"""
from __future__ import annotations

import argparse
import importlib
import json
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "runtime"
MANIFEST_PATH = ROOT / "bootstrap" / "runtime_manifest.json"
USER_AGENT = "FF7FS-Preservation-Bootstrapper/1.0"


def load_manifest() -> dict:
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


# --- TLS fallbacks ------------------------------------------------------------------------------
# Python's ssl module only trusts the root certificates already present in the Windows store. Windows
# itself installs a missing root on demand (automatic root update), so a download host can work in
# PowerShell or a browser and still fail here with CERTIFICATE_VERIFY_FAILED on fresh installs.
# Fallback order, never disabling verification:
#   1. urllib + Windows store (default);
#   2. urllib + certifi's Mozilla CA bundle (pip vendors it; pip is installed before this runs);
#   3. Windows' own curl.exe (Schannel, uses Windows' certificate validation and root update).
CURL_EXE = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "curl.exe"


def _is_cert_error(exc: BaseException) -> bool:
    if isinstance(exc, ssl.SSLCertVerificationError):
        return True
    return isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, ssl.SSLCertVerificationError)


def _certifi_context() -> ssl.SSLContext | None:
    for module_name in ("certifi", "pip._vendor.certifi"):
        try:
            module = importlib.import_module(module_name)
            return ssl.create_default_context(cafile=module.where())
        except Exception:
            continue
    return None


def _urlopen(url: str, timeout: int):
    """urlopen with the Windows store, then certifi. Re-raises the certificate error if both fail."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except Exception as exc:
        if not _is_cert_error(exc):
            raise
        first_error = exc
    ctx = _certifi_context()
    if ctx is None:
        raise first_error
    print("[fetch_runtime] Certificate check failed with the Windows store; retrying with the certifi CA bundle...",
          flush=True)
    return urllib.request.urlopen(req, timeout=timeout, context=ctx)


def _curl_command() -> list[str]:
    return [str(CURL_EXE), "--location", "--fail", "--silent", "--show-error", "--retry", "2",
            "--connect-timeout", "30", "--speed-limit", "1024", "--speed-time", "120",
            "--user-agent", USER_AGENT]


def _require_curl(cause: BaseException) -> None:
    if not CURL_EXE.is_file():
        raise RuntimeError(
            f"TLS certificate verification failed ({cause}) and {CURL_EXE} is not available. "
            "An antivirus or proxy that inspects HTTPS traffic can cause this; see docs/TROUBLESHOOTING.md."
        ) from cause
    print("[fetch_runtime] Certificate check failed again; retrying with Windows curl.exe...", flush=True)


def _curl_download(url: str, tmp: Path, label: str, cause: BaseException) -> None:
    _require_curl(cause)
    tmp.unlink(missing_ok=True)
    proc = subprocess.Popen([*_curl_command(), "--output", str(tmp), url],
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    last_report = 0.0
    while proc.poll() is None:
        time.sleep(1)
        if time.monotonic() - last_report >= 10 and tmp.exists():
            print(f"  {label}: {tmp.stat().st_size // (1024*1024)} MB downloaded", flush=True)
            last_report = time.monotonic()
    stderr = proc.stderr.read().strip() if proc.stderr else ""
    if proc.returncode != 0:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"curl.exe failed to download {label} (exit {proc.returncode}): {stderr}") from cause


def fetch_bytes(url: str, timeout: int = 30) -> bytes:
    """Read a small document (e.g. an SDK repository XML) with the same TLS fallbacks as download_file."""
    try:
        with _urlopen(url, timeout) as resp:
            return resp.read()
    except Exception as exc:
        if not _is_cert_error(exc):
            raise
        cause = exc
    _require_curl(cause)
    proc = subprocess.run([*_curl_command(), url], capture_output=True,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if proc.returncode != 0:
        raise RuntimeError(f"curl.exe failed to read {url} (exit {proc.returncode}): "
                           f"{proc.stderr.decode(errors='replace').strip()}") from cause
    return proc.stdout


def download_file(url: str, dest: Path, label: str) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    print(f"[fetch_runtime] Downloading {label}...", flush=True)
    try:
        resp = _urlopen(url, 120)
    except Exception as exc:
        if not _is_cert_error(exc):
            raise
        _curl_download(url, tmp, label, exc)
        tmp.replace(dest)
        return dest
    with resp, tmp.open("wb") as out:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        last_pct = -10
        while True:
            chunk = resp.read(256 * 1024)
            if not chunk:
                break
            out.write(chunk)
            done += len(chunk)
            if total > 0:
                pct = int(done * 100 / total)
                if pct >= last_pct + 10:
                    print(f"  {label}: {pct}% ({done // (1024*1024)} / {total // (1024*1024)} MB)", flush=True)
                    last_pct = pct
    tmp.replace(dest)
    return dest


def ensure_python(manifest: dict) -> Path:
    py_dir = RUNTIME / "python"
    py_exe = py_dir / "python.exe"
    if not py_exe.is_file():
        cfg = manifest["python_embed"]
        with tempfile.TemporaryDirectory(prefix="ff7fs_py_") as tmp:
            zpath = download_file(cfg["url"], Path(tmp) / "python.zip", f"Python {cfg['version']}")
            py_dir.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(zpath, "r") as z:
                z.extractall(py_dir)
            # Enable site-packages in embeddable Python ._pth file
            for pth in py_dir.glob("python*._pth"):
                lines = pth.read_text(encoding="utf-8").splitlines()
                new_lines = [
                    "import site" if line.strip() == "#import site" else line
                    for line in lines
                ]
                if "Lib\\site-packages" not in new_lines:
                    new_lines.append("Lib\\site-packages")
                pth.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
            get_pip = download_file(cfg["get_pip_url"], Path(tmp) / "get-pip.py", "pip")
            subprocess.run([str(py_exe), str(get_pip), "--no-warn-script-location"], check=True)

    # Ensure server & branding Python dependencies are installed
    check = subprocess.run(
        [str(py_exe), "-c", "import aiohttp, msgpack, cryptography, PIL, astc_decomp_faster"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if check.returncode != 0:
        req_file = ROOT / "server" / "requirements.txt"
        print("[fetch_runtime] Installing server Python packages (aiohttp, msgpack, cryptography)...", flush=True)
        subprocess.run(
            [str(py_exe), "-m", "pip", "install", "--no-warn-script-location", "-r", str(req_file)],
            check=True,
        )
    return py_exe


def ensure_jdk(manifest: dict) -> Path:
    jdk_dir = RUNTIME / "jdk21"
    java_exe = next(jdk_dir.rglob("bin/java.exe"), None) if jdk_dir.is_dir() else None
    if java_exe is not None:
        return java_exe.parent.parent
    cfg = manifest["jdk21"]
    with tempfile.TemporaryDirectory(prefix="ff7fs_jdk_") as tmp:
        zpath = download_file(cfg["url"], Path(tmp) / "jdk21.zip", "Temurin JDK 21")
        jdk_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zpath, "r") as z:
            z.extractall(jdk_dir)
    java_exe = next(jdk_dir.rglob("bin/java.exe"))
    return java_exe.parent.parent


def ensure_tools(manifest: dict) -> None:
    tools_dir = RUNTIME / "tools"
    tools_dir.mkdir(parents=True, exist_ok=True)

    apktool_cfg = manifest["apktool"]
    apktool_jar = tools_dir / apktool_cfg["filename"]
    if not apktool_jar.is_file():
        download_file(apktool_cfg["url"], apktool_jar, f"apktool {apktool_cfg['version']}")

    oodle_cfg = manifest["oodle"]
    oodle_dll = tools_dir / oodle_cfg["filename"]
    if not oodle_dll.is_file() and not (tools_dir / "oo2core_9_win64.dll").is_file():
        extract_member = oodle_cfg.get("extract_member")
        if extract_member:
            with tempfile.TemporaryDirectory(prefix="ff7fs_oodle_") as tmp:
                zpath = download_file(oodle_cfg["url"], Path(tmp) / "oodle.zip", f"Oodle {oodle_cfg['version']}")
                with zipfile.ZipFile(zpath, "r") as z:
                    oodle_dll.write_bytes(z.read(extract_member))
        else:
            download_file(oodle_cfg["url"], oodle_dll, f"Oodle {oodle_cfg['version']}")

    luac_cfg = manifest.get("luac53")
    if luac_cfg and not (tools_dir / "luac53.exe").is_file():
        try:
            with tempfile.TemporaryDirectory(prefix="ff7fs_lua_") as tmp:
                zpath = download_file(luac_cfg["url"], Path(tmp) / "lua53.zip", f"Lua {luac_cfg['version']}")
                with zipfile.ZipFile(zpath, "r") as z:
                    for member in z.namelist():
                        if member.endswith("luac53.exe") or member.endswith("lua53.dll"):
                            (tools_dir / Path(member).name).write_bytes(z.read(member))
        except Exception as exc:
            if not luac_cfg.get("optional"):
                raise
            print(f"[fetch_runtime] Optional luac53 download skipped: {exc}", flush=True)


def _resolve_google_sdk_url(xml_url: str, pkg_id: str, host_os: str = "windows") -> str:
    """Resolve the official Google download URL for an Android SDK package from its XML repository."""
    root = ET.fromstring(fetch_bytes(xml_url, timeout=30))
    base_url = xml_url.rsplit("/", 1)[0] + "/"
    for pkg in root.iter("remotePackage"):
        if pkg.attrib.get("path") != pkg_id:
            continue
        for arch in pkg.findall(".//archive"):
            os_el = arch.find("host-os")
            if os_el is not None and os_el.text != host_os:
                continue
            url_el = arch.find(".//complete/url")
            if url_el is not None and url_el.text:
                u = url_el.text.strip()
                return u if u.startswith("http") else (base_url + u)
    raise RuntimeError(f"Package {pkg_id!r} not found in Google repository {xml_url}")


def _extract_zip_strip_root(zip_path: Path, dest_dir: Path, label: str) -> None:
    """Extract a Google SDK zip stripping its single top-level folder, with antivirus-safe retries."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as z:
        members = [m for m in z.infolist() if not m.is_dir()]
        # Detect common single top-level directory (e.g. 'emulator/', 'platform-tools/', 'android-15/', 'x86_64/')
        top_dirs = {m.filename.split("/", 1)[0] for m in members if "/" in m.filename}
        strip_prefix = (next(iter(top_dirs)) + "/") if len(top_dirs) == 1 else ""
        total = len(members)
        last_pct = -20
        for idx, info in enumerate(members, start=1):
            rel = info.filename
            if strip_prefix and rel.startswith(strip_prefix):
                rel = rel[len(strip_prefix) :]
            if not rel:
                continue
            target = (dest_dir / rel).resolve()
            if not target.is_relative_to(dest_dir.resolve()):
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            for attempt in range(1, 6):
                try:
                    with z.open(info, "r") as src, target.open("wb") as dst:
                        shutil.copyfileobj(src, dst, length=2 * 1024 * 1024)
                    break
                except PermissionError:
                    if attempt == 5:
                        raise
                    time.sleep(0.5)
            pct = int(idx * 100 / max(1, total))
            if pct >= last_pct + 20 or idx == total:
                print(f"  Extracting {label}: {pct}% ({idx}/{total} files)", flush=True)
                last_pct = pct


def ensure_android_sdk(manifest: dict, _jdk_home: Path) -> Path:
    sdk_dir = RUNTIME / "sdk"
    sdk_cfg = manifest["android_sdk"]
    xml_cache: dict[str, str] = {}

    for pkg in sdk_cfg["packages"]:
        dest_dir = sdk_dir / pkg["dest"]
        marker = dest_dir / pkg["marker"]
        if marker.is_file():
            continue
        pkg_id = pkg["id"]
        if pkg.get("url"):
            # Pinned build: the repository XML only lists the newest builds (often a dev channel).
            url = pkg["url"]
        else:
            xml_url = sdk_cfg[pkg["xml"]]
            if pkg_id not in xml_cache:
                xml_cache[pkg_id] = _resolve_google_sdk_url(xml_url, pkg_id)
            url = xml_cache[pkg_id]
        with tempfile.TemporaryDirectory(prefix="ff7fs_sdk_") as tmp:
            zpath = download_file(url, Path(tmp) / "pkg.zip", f"Android SDK ({pkg_id})")
            print(f"[fetch_runtime] Extracting {pkg_id}...", flush=True)
            _extract_zip_strip_root(zpath, dest_dir, pkg_id)

    return sdk_dir


def provision_runtime(skip_sdk: bool = False) -> None:
    manifest = load_manifest()
    ensure_python(manifest)
    jdk_home = ensure_jdk(manifest)
    ensure_tools(manifest)
    if not skip_sdk:
        ensure_android_sdk(manifest, jdk_home)
    print("[fetch_runtime] Portable runtime is ready.", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Provision isolated portable runtime into runtime/.")
    parser.add_argument("--skip-sdk", action="store_true", help="Skip Android SDK/system-image download")
    args = parser.parse_args()
    provision_runtime(skip_sdk=args.skip_sdk)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
