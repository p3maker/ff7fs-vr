# Architecture — FF7: The First Soldier on Meta Quest 3

How the Quest 3 edition is built, installed and run. The game is built on a Windows PC and installed over
USB, or built and installed on the headset itself by the FF7FS VR Setup app (section 4) from the same zip.
Either way it plays on the headset alone, with the server running inside the game.

---

## 1. Overview

```mermaid
flowchart LR
    subgraph PC["Windows PC (emulador-vr-git): build and install only"]
        ZIP["game/ff7fs-1.0.28-dlc.zip (35 DLC paks + ff7fs-1.0.28.xapk)"]
        BUILD["bootstrap/build_quest.py"]
        OUT["build/apks/: 3 signed APK splits"]
        QS["tools/quest_session.py (install / deploy --dlc)"]
        ZIP --> BUILD --> OUT --> QS
    end

    subgraph Quest["Meta Quest 3 (Horizon OS, ARM64): one app process"]
        GA["GameActivity.onCreate"]
        HOST["libff7fs_host.so: installs mods.tar, starts the server thread"]
        PY["libpython3.14.so: server/ff7fs_server.py on 127.0.0.1:18080"]
        UE["libUE4.so (patched)"]
        OXR["libff7fs_openxr.so + libopenxr_loader.so"]
        FILES["files/: mod paks, Engine.ini, settings, DLC, ff7fs/userdata/"]
        GA --> HOST --> PY
        GA --> UE --> OXR
        HOST --> FILES
        UE --> FILES
        UE -- "HTTP + WebSocket (loopback)" --> PY
    end

    QS -- "adb install-multiple / run-as tar (USB)" --> Quest
```

The game logic stays in the client (`libUE4.so`, Blueprints, Lua, DataTables). The server only replaces
the services that went offline: account, lobby, shop, matchmaking and results.

---

## 2. Code shared with the PC edition

`emulador-pc-git` is the single source of the server, the in-memory key recovery, the pak builders, the
`libUE4.so` patches, the AppGuard removal and the Lua tooling. `tools/sync_from_pcgit.py` copies those
files here byte for byte and records their SHA-256 in `SHARED_FROM_PCGIT.json`;
`tools/sync_from_pcgit.py --check` reports a local edit or an outdated copy. Fixes to shared files are
made in `emulador-pc-git` and synced. The server runs unchanged on the headset: it already reads its
folders from `FF7FS_*` environment variables, which the host module sets.

Quest-only code: `native_vr/`, `quest_host/`, `quest_prep/`, `patches/apk/patch_quest.py`,
`patches/binary/patch_libue4_quest.py`, `patches/config/Engine.ini`, `patches/lua/`, `mods/lua/`,
`bootstrap/build_quest.py`, `bootstrap/toolchain.py`, `bootstrap/fetch_vr_toolchain.py`,
`tools/quest_session.py`, `tools/quest_video_audio.py`, `Quest Video Audio.bat`, `Quest Video VR180.bat`,
`settings.ini`.

---

## 3. Build (`bootstrap/build_quest.py`)

Every stage is hash-tracked in `build/.provisioned.json`, so a second run only rebuilds what changed
(`--force` rebuilds everything).

1. **Keys and XAPK.** `bootstrap/extract_keys.py` unwraps `ff7fs-1.0.28.xapk` from the DLC zip once into
   `build/cache/`, checks the SHA-256 of its `libUE4.so` and slices the Pak and Lua AES keys in memory.
   Keys are never written to disk. If `game/` holds a NoxPlayer backup (`.npbk`) instead of the zip,
   `bootstrap/nox_backup.py` converts it once into the standard zip first.
2. **OpenXR module.** `native_vr/build_openxr.py` compiles `ff7fs_openxr.cpp` with NDK r27c against the
   Khronos OpenXR loader (`runtime/`).
3. **Catalog and paks.** DataTables → `build/data/catalog.json` for the server; Lua mod pak
   (`pakchunk9976`, original scripts + `patches/lua/` + `mods/lua/`), Season 1–4 art (`9977`), native
   bots (`9978`), NavMesh bounds (`9979`) and Brazilian Portuguese (`9981`), plus the Quest `Engine.ini`.
4. **Host module and payloads** (`quest_host/`):
   - `build_host.py` compiles `ff7fs_host.c` into `libff7fs_host.so` with the NDK;
   - `assets/ff7fs/mods.tar`: the mod paks, `Engine.ini` with the `settings.ini` overrides,
     `ff7fs_settings.ini` and the list of retired paks to delete;
   - `assets/ff7fs/python.tar` (`python_runtime.py`): the CPython 3.14 standard library and
     `lib-dynload` from the official CPython for Android (python.org, `runtime/python-android/`), the
     pure-Python wheels of `aiohttp` and its dependencies, `msgpack` (pure-Python files from the sdist),
     `server/` and `catalog.json`. Tests, IDLE, Tkinter and the server's PC-only tools are left out;
   - each payload has an id (`mods.id`, `python.id`: the first 32 hex digits of its SHA-256), so the
     headset extracts it only when it changed.
5. **APK splits.** The base APK is decoded with apktool and patched:
   - `patches/apk/patch_base.py` (shared): removes AppGuard and hides UE4's auxiliary `EditText`;
   - `patches/apk/patch_quest.py`: Quest/OpenXR manifest entries, `debuggable` (`run-as`, used by
     `deploy --dlc` and to read logs; the headset build of section 4 leaves it out), cleartext traffic to the local server, and `GameActivity.smali`
     changes that load the OpenXR and host libraries, call `ff7fsHostOnCreate` and `ff7fsVrOnCreate`
     before UE4 starts, and open the Quest overlay keyboard.

   `libUE4.so` gets the shared patches plus `patch_libue4_quest.py` (Nimbus gamepad Y axis at
   `0x3e06108`). The game uses `extractNativeLibs=false`, so every native library (OpenXR, host,
   `libpython3.14.so` and the `*_python.so` OpenSSL/SQLite libraries) is stored uncompressed in
   `lib/arm64-v8a/` and loaded straight from the APK. Every split is zipaligned and signed with
   `FF7FS_QUEST_KEYSTORE` or a keystore generated in `build/keystore/`. Updating an installed game
   requires the same keystore.

External tools that fail on non-ASCII Windows paths run inside `%TEMP%`.

---

## 4. Building on the headset (`quest_prep/`, FF7FS VR Setup)

The prep app `io.github.p3maker.ff7fsvr` runs the build of section 3 on the Quest, from the user's zip in
`/sdcard/FF7FS/`. `quest_prep/build_prep_app.py` builds it on the PC without Gradle (`aapt2`, `javac`, `d8`).
It carries no game file: CPython for Android and the build scripts of this repository (`assets/prep/`),
and the OpenXR, host and CPython libraries built on the PC (`lib/arm64-v8a/`). Only what does not run on
Android is replaced:

| On the PC | On the headset |
|---|---|
| Oodle DLL (paks) | `libooz.so`: ooz (GPL-3.0) + SIMDe (MIT), identical output on every Oodle block of the main pak |
| `cryptography` (pak AES) | CPython's OpenSSL through `ctypes` |
| apktool | `axml.py` + `manifest_quest.py` edit the binary manifest; `DexTool` (smali/baksmali) rebuilds only the two patched classes of `classes2.dex`; `resources.arsc` and `res/` stay as shipped |
| PowerShell (Season art, pak `9977`) | `SeasonArt.java` (Android Canvas): same shapes, colors and positions |
| `zipalign`, `apksigner` | `apk_zip.py`, apksig (Apache-2.0) |
| `adb install-multiple`, `deploy --dlc` | `PackageInstaller` session; DLC copied into the game's OBB folder |

Flow (`MainActivity`):
1. Permissions: all files access and installing apps. Android opens another app's OBB folder only to a
   process started after the install permission was granted, so the app restarts once
   (`RestartActivity`).
2. The game files: `FF7FS/ff7fs-1.0.28-dlc.zip`, or a NoxPlayer backup (`.npbk`, or its extracted
   `.vmdk`). A backup is read with `bootstrap/nox_backup.py` (`NoxBackup`) without making the zip: the
   XAPK is written into `build/cache/` and the DLC copied straight into the OBB folder (step 5), and the
   build reads the DLC paks from there (`FF7FS_DLC_ZIP` may name a folder laid out as the zip).
3. The game's signing key: `files/keys/game.p12`, imported from a `.p12` in `FF7FS/` (e.g. the keystore of
   a PC build) or generated once, with a copy in `FF7FS/ff7fs-game-key.p12`. Android updates an installed
   app only with the key that signed it; a game signed by another key must be uninstalled by the user.
4. `quest_prep/prep_pipeline.py` in the embedded CPython (`jni/ff7fs_prep.c`; the `_ff7fs_prep.call`
   module reaches Java for DexTool and the Season art): stages 1–3 of section 3, `mods.tar`, `python.tar`
   (the base carried in the app + the catalog built on the headset), the `libUE4.so` patches and the splits
   (`game_apks.py`), without `debuggable`.
5. The DLC (`PersistentDownloadDir/` of the zip or the backup) is copied into `Android/obb/<game>/`
   (resumable) and made readable by the game, which runs under another uid. From a backup this happens
   first, in step 4.
6. Signed with apksig and installed: an update keeps the installed `obbassets` split
   (`MODE_INHERIT_EXISTING`); a first install also writes and signs it.

On the PC, `prep_pipeline.py --apk build/prep/ff7fsvr.apk --zip game/ff7fs-1.0.28-dlc.zip --full --debuggable`
writes splits byte-identical to those of `game_apks.py` on the PC build.

---

## 5. Runtime on the headset

- **Host module (`quest_host/ff7fs_host.c`).** Called from `GameActivity.onCreate` before UE4:
  1. extracts `mods.tar` into `files/` when `mods.id` changed (synchronously, so UE4 mounts the new paks)
     and deletes retired paks; links each DLC pak the prep app wrote into the game's OBB folder into
     `files/PersistentDownloadDir/` (a symlink; a same-size copy left by `deploy --dlc` is replaced) and
     copies the small DLC files once;
  2. writes the server URL (`files/ff7fs_server_url.txt`, `files/mp_client.json`,
     `http://127.0.0.1:18080`), read by the Lua mod's `ConnectionManager.lua`;
  3. sets the server's `FF7FS_*` environment variables and starts a thread (8 MB stack) that extracts
     `python.tar` into `files/ff7fs/` when `python.id` changed, then runs `server/ff7fs_server.py` with
     the embedded CPython (`dlopen("libpython3.14.so")`, isolated `PyConfig`, no signal handlers).

  The server lives in the game process: it starts and ends with the game and listens only on
  `127.0.0.1`. Its stdout and stderr go to logcat (`python.stdout`, `python.stderr`). Any failure is
  logged under `FF7FS_HOST` and never stops the game.
- **OpenXR bridge (`native_vr/ff7fs_openxr.cpp`).** Injects a stereo rendering device and render-target
  manager into UE 4.25, submits two layers (the 3D stereo scene and a 2D layer with the original menus
  and HUD) and switches automatically: 2D cinema screen in title, lobby and menus; stereo 6DoF in
  matches. It reads Touch Plus input, maps it to the game's gamepad actions
  ([docs/CONTROLS.md](docs/CONTROLS.md)) and runs at 72 Hz.
- **Lua mod.** VR behaviour that needs game state (first/third-person camera, HUD visibility, scope aim,
  pickup lists) lives in the patched Lua. Lua and the native module exchange state through small files in
  the app's `files/` folder (`vr_mode_in_battle.txt`, `vr_first_person.txt`, `vr_ads_target.txt`, …).
- **Files on the headset** (the app's private `files/`):
  - `UE4Game/Game/Game/Saved/Paks/`: the mod paks; `UE4Game/Game/Game/Saved/Config/Android/Engine.ini`;
    `ff7fs_settings.ini` (all from `mods.tar`);
  - `ff7fs/`: the extracted CPython, `server/` and `data/catalog.json`; `ff7fs/userdata/`: the player
    profile (SQLite) and `logs/requests.jsonl`;
  - `PersistentDownloadDir/`: the 35 DLC paks: links to `Android/obb/<game>/PersistentDownloadDir/`
    (written by the prep app), or copies made by `tools/quest_session.py deploy --dlc` (resumable; the
    XAPK in the same zip stays on the PC).

---

## 6. Network

| Mode | How | Server listens on | Game URL |
|---|---|---|---|
| **In-game (default)** | `install`, or `deploy` | `127.0.0.1:18080` on the headset | `http://127.0.0.1:18080` |
| PC over USB (development) | `quest_session.py serve` | `127.0.0.1:18080` on the PC | `http://127.0.0.1:18080` via `adb reverse` |
| PC over Wi-Fi (development) | `Start Quest Server.bat` = `serve --lan` | `0.0.0.0:18080` on the PC | `http://<PC LAN IP>:18080` |

`serve` writes `files/ff7fs/server_url_override.txt`, which makes the host module point the game at the PC
and skip the in-game server; `deploy` (without `--pc`/`--lan`) deletes it and removes the `adb reverse`,
which would hold the port the in-game server needs. Wi-Fi mode needs a Windows Firewall rule limited to
`runtime/python/python.exe`, TCP 18080 and the local subnet (see [README](README.md#network-and-security)).
The optional Laya neural model (`laya_brain.py`, `:18099`, `127.0.0.1` only) runs only with the PC server;
on the headset the server uses its built-in decisions.

Logs: in-game server and host module in logcat (`FF7FS_HOST`, `python.stdout`, `python.stderr`) and
`files/ff7fs/userdata/logs/requests.jsonl`; PC server in `userdata/logs/`; the game's Lua log is
`files/ff7fs_lua.log` on the headset.
