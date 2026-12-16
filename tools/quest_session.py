#!/usr/bin/env python3
"""Install, deploy and serve FF7FS on a Meta Quest 3 over USB.

    python tools/quest_session.py install [--no-obb] # adb install-multiple build/apks/*.apk
    python tools/quest_session.py deploy [--dlc]     # paks, Engine.ini, settings (+ 35 DLC paks)
    python tools/quest_session.py serve [--lan]      # development: the server runs on this PC

The game carries its own server (quest_host/): it starts on 127.0.0.1 inside the game process, and
the APK installs the mod paks and Engine.ini by itself, so after `install` (and `deploy --dlc`
once) no PC is needed. `deploy` pushes newer paks/settings without reinstalling.

`serve` is for server development: it writes files/ff7fs/server_url_override.txt, which makes
the game use the server on this PC instead of starting its own; `deploy` removes it again.
Security: by default the PC server listens on 127.0.0.1 only and the Quest reaches it through
`adb reverse` over the USB cable, so no port is opened on the network. `--lan` (Wi-Fi play) binds
0.0.0.0 and exposes the server to the local network; use it only on a trusted network, with a
Windows Firewall rule limited to runtime/python/python.exe, TCP 18080 and the local subnet. With
`--lan` the cable is only needed to deploy; without a headset on USB, `serve --lan` just runs the server.

The headset is auto-detected when exactly one adb device is connected; otherwise pass --serial.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bootstrap import toolchain  # noqa: E402

toolchain.apply_local_paths()

PKG = "com.square_enix.android_googleplay.ff7fsww"
APK_DIR = ROOT / "build" / "apks"
MODS_DIR = ROOT / "build" / "mods"
SETTINGS_INI = ROOT / "settings.ini"
SERVER_DIR = ROOT / "server"
LOG_DIR = ROOT / "userdata" / "logs"
HTTP_PORT, HTTPS_PORT, LAYA_PORT = 18080, 18443, 18099
OVERRIDE_URL = "ff7fs/server_url_override.txt"  # read by quest_host/ff7fs_host.c
RETIRED_PAKS = ("pakchunk9980_events-Android_ASTC_P.pak",)
LARGE_PUSH_BYTES = 64 * 1048576  # bigger paks bypass the tar stream (see Quest.push_large)


# ---------------------------------------------------------------------------- adb

class Quest:
    def __init__(self, serial: str | None):
        self.adb = toolchain.adb()
        self.serial = serial or self._detect()

    def _detect(self) -> str:
        out = subprocess.run([self.adb, "devices"], capture_output=True, text=True, check=True).stdout
        devices = [ln.split()[0] for ln in out.splitlines()[1:] if ln.strip().endswith("device")]
        if len(devices) != 1:
            raise SystemExit(f"[quest] Expected exactly one connected headset, found {devices or 'none'}. Use --serial.")
        return devices[0]

    def run(self, *args: str, check: bool = True, capture: bool = False) -> subprocess.CompletedProcess:
        env = dict(os.environ, MSYS_NO_PATHCONV="1")
        return subprocess.run([self.adb, "-s", self.serial, *args], check=check, env=env,
                              capture_output=capture, text=capture)

    def run_as(self, command: str, capture: bool = False, check: bool = True) -> subprocess.CompletedProcess:
        return self.run("shell", f"run-as {PKG} sh -c '{command}'", capture=capture, check=check)

    def push_large(self, source: Path, dest: str) -> None:
        """Copy a big file into files/<dest>: adb push to /data/local/tmp, then run-as cp.
        A single exec-in tar stream silently stopped at ~38 MB for a 1.1 GB scenario pak."""
        tmp = f"/data/local/tmp/{source.name}"
        self.run("push", str(source), tmp)
        self.run("shell", f"chmod 644 {tmp}")
        try:
            self.run_as(f"cp {tmp} files/{dest}.part && mv files/{dest}.part files/{dest}")
        finally:
            self.run("shell", f"rm -f {tmp}", check=False)
        size = self.run_as(f"stat -c %s files/{dest}", capture=True).stdout.strip()
        if size != str(source.stat().st_size):
            raise RuntimeError(f"[quest] {dest}: {size} bytes on the headset, expected {source.stat().st_size}")

    def push_tar(self, members: dict[str, bytes]) -> None:
        """Stream files into the app's private files/ dir (keeps app ownership, no root)."""
        cmd = [self.adb, "-s", self.serial, "exec-in", f"run-as {PKG} tar -xf - -C files"]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        assert proc.stdin is not None
        try:
            with tarfile.open(fileobj=proc.stdin, mode="w|", format=tarfile.USTAR_FORMAT) as tf:
                for name, data in members.items():
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    info.mode = 0o644
                    info.mtime = int(time.time())
                    tf.addfile(info, io.BytesIO(data))
            proc.stdin.close()
        except Exception:
            proc.kill()
            raise
        out, err = proc.communicate()
        if proc.returncode != 0:
            raise RuntimeError(f"adb tar failed ({proc.returncode}): {err.decode(errors='replace')} {out.decode(errors='replace')}")


# ---------------------------------------------------------------------------- settings / Engine.ini

def read_settings(path: Path = SETTINGS_INI) -> dict[str, dict[str, str]]:
    cfg: dict[str, dict[str, str]] = {}
    if not path.is_file():
        return cfg
    section = ""
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line[0] in "#;":
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip().lower()
            cfg.setdefault(section, {})
            continue
        if "=" in line and section:
            key, value = line.split("=", 1)
            for marker in (" #", "\t#", " ;", "\t;"):
                value = value.split(marker, 1)[0]
            cfg[section][key.strip().lower()] = value.strip()
    return cfg


def setting_int(cfg: dict, section: str, key: str, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(cfg.get(section, {}).get(key, ""))))
    except ValueError:
        return default


def patched_engine_ini(base: bytes, cfg: dict) -> bytes:
    """Apply settings.ini display/VR choices to [ConsoleVariables] (same rules as the former
    emuladorvr/servidor_quest.ps1 Build-PatchedVrEngineIni)."""
    overrides: dict[str, str] = {}
    preset = (cfg.get("display", {}).get("graphics_preset") or "vr").lower()
    if preset == "vr":
        overrides["r.MobileMSAA"] = str(setting_int(cfg, "vr", "msaa", 2, 0, 4))
        overrides["r.PostProcessAAQuality"] = "0"
        overrides["r.MotionBlurQuality"] = "0"
    elif preset == "low":
        overrides.update({"r.ShadowQuality": "0", "r.PostProcessAAQuality": "0", "r.BloomQuality": "0",
                          "r.MotionBlurQuality": "0", "r.MaterialQualityLevel": "0", "r.DetailMode": "0"})
    elif preset == "medium":
        overrides.update({"r.ShadowQuality": "1", "r.BloomQuality": "2", "r.MotionBlurQuality": "0"})
    elif preset == "high":
        overrides.update({"r.ShadowQuality": "2", "r.BloomQuality": "3", "r.MotionBlurQuality": "0"})
    overrides["r.ScreenPercentage"] = str(setting_int(cfg, "display", "render_scale", 100, 40, 150))
    overrides["t.MaxFPS"] = str(setting_int(cfg, "display", "max_fps", 0, 0, 120))

    out: list[str] = []
    in_cvars = False
    written: set[str] = set()

    def flush() -> None:
        for k, v in overrides.items():
            if k not in written:
                out.append(f"{k}={v}")
                written.add(k)

    for line in base.decode("utf-8-sig").splitlines():
        t = line.strip()
        if t.startswith("[") and t.endswith("]"):
            if in_cvars:
                flush()
            in_cvars = t == "[ConsoleVariables]"
            out.append(line)
            continue
        if in_cvars and t and t[0] not in ";#" and "=" in line:
            key = line.split("=", 1)[0].strip()
            if key in overrides:
                out.append(f"{key}={overrides[key]}")
                written.add(key)
                continue
        out.append(line)
    if in_cvars:
        flush()
    return ("\r\n".join(out) + "\r\n").encode("utf-8")


# ---------------------------------------------------------------------------- commands

def cmd_install(q: Quest, no_obb: bool = False) -> int:
    names = ["com.square_enix.android_googleplay.ff7fsww.apk", "config.arm64_v8a.apk"]
    if not no_obb:
        names.append("obbassets.apk")
    apks = [APK_DIR / n for n in names]
    missing = [p.name for p in apks if not p.is_file()]
    if missing:
        print(f"[quest] Missing {missing}. Run `python bootstrap/build_quest.py` first.")
        return 1
    # -p (partial) keeps the installed obbassets split, which never changes (1.1 GB).
    partial = ["-p", PKG] if no_obb else []
    print(f"[quest] Installing {len(apks)} splits on {q.serial} (keeps app data)...", flush=True)
    res = q.run("install-multiple", "-r", *partial, *[str(p) for p in apks], check=False, capture=True)
    print((res.stdout or "") + (res.stderr or ""))
    if "INSTALL_FAILED_UPDATE_INCOMPATIBLE" in (res.stdout or "") + (res.stderr or ""):
        print("[quest] The installed game has another signature. Updating it requires uninstalling first,\n"
              "        which deletes its data on the headset (DLC files, settings). Either set\n"
              "        FF7FS_QUEST_KEYSTORE to the keystore it was signed with and rebuild, or uninstall it\n"
              "        yourself after backing up what you need.")
    return res.returncode


def deploy_mods(q: Quest, pc_server_url: str | None) -> None:
    """Push paks, Engine.ini and settings. pc_server_url: use the server on this PC (development);
    None: the game's own server (removes the override and our adb reverse, which would hold the
    port the in-game server listens on)."""
    q.run_as("mkdir -p files/UE4Game/Game/Game/Saved/Paks files/UE4Game/Game/Game/Saved/Config/Android files/ff7fs")
    for stale in RETIRED_PAKS:
        q.run_as(f"rm -f files/UE4Game/Game/Game/Saved/Paks/{stale}", check=False)
    members: dict[str, bytes] = {}
    large: list[Path] = []
    for pak in sorted(MODS_DIR.glob("*.pak")):
        if pak.stat().st_size > LARGE_PUSH_BYTES:
            large.append(pak)
        else:
            members[f"UE4Game/Game/Game/Saved/Paks/{pak.name}"] = pak.read_bytes()
    engine = MODS_DIR / "Engine.ini"
    if not engine.is_file():
        raise SystemExit("[quest] build/mods/Engine.ini missing. Run `python bootstrap/build_quest.py` first.")
    cfg = read_settings()
    members["UE4Game/Game/Game/Saved/Config/Android/Engine.ini"] = patched_engine_ini(engine.read_bytes(), cfg)
    if SETTINGS_INI.is_file():
        members["ff7fs_settings.ini"] = SETTINGS_INI.read_bytes()
    if pc_server_url:
        members[OVERRIDE_URL] = (pc_server_url + "\n").encode("utf-8")
        members["ff7fs_server_url.txt"] = (pc_server_url + "\n").encode("utf-8")
        members["mp_client.json"] = json.dumps({"server_url": pc_server_url}).encode("utf-8")
    else:
        q.run_as(f"rm -f files/{OVERRIDE_URL}", check=False)
        q.run("reverse", "--remove", f"tcp:{HTTP_PORT}", check=False, capture=True)
    q.push_tar(members)
    for pak in large:
        print(f"[quest] Pushing {pak.name} ({pak.stat().st_size // 1048576} MB)...", flush=True)
        q.push_large(pak, f"UE4Game/Game/Game/Saved/Paks/{pak.name}")
    paks = [n.rsplit("/", 1)[1] for n in members if n.endswith(".pak")] + [p.name for p in large]
    where = f"server on this PC: {pc_server_url}" if pc_server_url else "in-game server"
    print(f"[quest] Deployed {len(paks)} paks ({', '.join(paks)}), Engine.ini, settings.ini; {where}", flush=True)


def deploy_dlc(q: Quest, dlc_zip: Path) -> None:
    """Copy the 35 DLC paks into files/PersistentDownloadDir; resumes by skipping same-size files.

    Only `PersistentDownloadDir/` is copied: the same zip also carries the XAPK, which stays on the PC.
    """
    listing = q.run_as('cd files && find PersistentDownloadDir -type f -exec stat -c "%s %n" {} + 2>/dev/null || true',
                       capture=True).stdout
    existing = {}
    for line in listing.splitlines():
        size, _, name = line.strip().partition(" ")
        if size.isdigit():
            existing[name] = int(size)
    with zipfile.ZipFile(dlc_zip) as zf, tempfile.TemporaryDirectory(prefix="ff7fs_dlc_") as tmp:
        xfer = Path(tmp) / "xfer.bin"
        infos = [i for i in zf.infolist() if not i.is_dir() and i.filename.startswith("PersistentDownloadDir/")]
        todo = [i for i in infos if existing.get(i.filename) != i.file_size]
        print(f"[quest] DLC: {len(infos) - len(todo)}/{len(infos)} files already on the headset", flush=True)
        for n, info in enumerate(todo, 1):
            with zf.open(info) as src, open(xfer, "wb") as dst:
                while buf := src.read(4 * 1024 * 1024):
                    dst.write(buf)
            parent = info.filename.rsplit("/", 1)[0]
            q.run("push", str(xfer), "/data/local/tmp/ff7fs_xfer.bin", capture=True)
            q.run("shell", f"run-as {PKG} mkdir -p 'files/{parent}' && cat /data/local/tmp/ff7fs_xfer.bin | "
                           f"run-as {PKG} sh -c 'cat > \"files/{info.filename}\"' && rm -f /data/local/tmp/ff7fs_xfer.bin")
            print(f"  [{n}/{len(todo)}] {info.filename} ({info.file_size / 1e6:.1f} MB)", flush=True)
    count = q.run_as("ls files/PersistentDownloadDir/*/*.pak | wc -l", capture=True).stdout.strip()
    print(f"[quest] DLC paks on the headset: {count}", flush=True)


def lan_ip() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("10.255.255.255", 1))  # no packet is sent; picks the LAN interface
        return s.getsockname()[0]


def port_in_use(port: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


def cmd_serve(q: Quest | None, lan: bool) -> int:
    host = "0.0.0.0" if lan else "127.0.0.1"
    url = f"http://{lan_ip() if lan else '127.0.0.1'}:{HTTP_PORT}"
    if q is not None:
        deploy_mods(q, url)
        if not lan:
            q.run("reverse", f"tcp:{HTTP_PORT}", f"tcp:{HTTP_PORT}")
            print(f"[quest] adb reverse tcp:{HTTP_PORT} (USB) on {q.serial}", flush=True)
    if lan:
        print(f"[quest] WARNING: --lan exposes the server on the local network at {url}", flush=True)

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, FF7FS_SETTINGS_INI=str(SETTINGS_INI), PYTHONUNBUFFERED="1")
    python = toolchain.python_exe()
    procs: list[subprocess.Popen] = []
    laya_mode = (read_settings().get("laya", {}).get("mode") or "auto").lower()
    try:
        if laya_mode != "off" and not port_in_use(LAYA_PORT):
            args = [python, "-u", "laya_brain.py", "--host", "127.0.0.1", "--port", str(LAYA_PORT)]
            if laya_mode == "heuristic" or not (ROOT / "models" / "laya-multilingual").is_dir():
                args += ["--model", ""]
            with open(LOG_DIR / "laya_out.log", "ab") as out, open(LOG_DIR / "laya_err.log", "ab") as err:
                procs.append(subprocess.Popen(args, cwd=SERVER_DIR, env=env, stdout=out, stderr=err))
            print(f"[quest] Laya brain on 127.0.0.1:{LAYA_PORT} (mode={laya_mode})", flush=True)
        if port_in_use(HTTP_PORT):
            print(f"[quest] A server is already listening on {HTTP_PORT}; reusing it. Ctrl+C to quit.", flush=True)
            while True:
                time.sleep(3600)
        print(f"[quest] Server on {host}:{HTTP_PORT}/{HTTPS_PORT}. Close this window or press Ctrl+C to stop.", flush=True)
        server = subprocess.Popen([python, "-u", "ff7fs_server.py", "--host", host,
                                   "--http-port", str(HTTP_PORT), "--https-port", str(HTTPS_PORT)],
                                  cwd=SERVER_DIR, env=env)
        procs.append(server)
        return server.wait()
    except KeyboardInterrupt:
        return 0
    finally:
        for p in procs:
            if p.poll() is None:
                p.terminate()


def main() -> int:
    parser = argparse.ArgumentParser(description="Meta Quest 3 install/deploy/serve helper.")
    parser.add_argument("--serial", help="adb serial of the headset (auto-detected when only one is connected)")
    sub = parser.add_subparsers(dest="cmd")
    p_inst = sub.add_parser("install", help="Install build/apks/*.apk")
    p_inst.add_argument("--no-obb", action="store_true",
                        help="Update only the base and arm64 splits (keeps the installed 1.1 GB obbassets split)")
    p_dep = sub.add_parser("deploy", help="Push paks, Engine.ini and settings (in-game server)")
    p_dep.add_argument("--dlc", action="store_true", help="Also copy the 35 DLC paks from game/ (resumable)")
    p_dep.add_argument("--pc", action="store_true", help="Use the server on this PC (USB, adb reverse) instead")
    p_dep.add_argument("--lan", action="store_true", help="Use the server on this PC over the LAN instead")
    p_srv = sub.add_parser("serve", help="Deploy mods/config, then run the local server (default)")
    p_srv.add_argument("--lan", action="store_true", help="Listen on the LAN for Wi-Fi play (exposes the server)")
    p_srv.add_argument("--no-device", action="store_true", help="Only run the server")
    args = parser.parse_args()

    cmd = args.cmd or "serve"
    if cmd == "serve":
        lan = getattr(args, "lan", False)
        quest = None
        if not getattr(args, "no_device", False):
            try:
                quest = Quest(args.serial)
            except SystemExit as exc:
                if not lan:
                    raise
                # Wi-Fi play without the cable: the headset keeps the URL from the last deploy.
                print(f"{exc}\n[quest] No headset over USB: serving only. The game keeps the server URL "
                      "from the last deploy; plug the cable once if this PC's address changed.", flush=True)
        return cmd_serve(quest, lan)
    quest = Quest(args.serial)
    if cmd == "install":
        return cmd_install(quest, args.no_obb)
    pc_url = None
    if args.pc or args.lan:
        pc_url = f"http://{lan_ip() if args.lan else '127.0.0.1'}:{HTTP_PORT}"
    deploy_mods(quest, pc_url)
    if args.dlc:
        from bootstrap.extract_keys import find_dlc_zip
        deploy_dlc(quest, find_dlc_zip())
    if args.pc and not args.lan:
        quest.run("reverse", f"tcp:{HTTP_PORT}", f"tcp:{HTTP_PORT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
