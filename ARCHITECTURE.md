# Architecture — FF7: The First Soldier on Meta Quest 3

How the Quest 3 edition is built, installed and run. A standalone SideQuest app (no PC) is planned;
this document describes what exists today (phase 1: build and server on the PC).

---

## 1. Overview

```mermaid
flowchart LR
    subgraph PC["Windows PC (emulador-vr-git)"]
        ZIP["game/ff7fs-1.0.28-dlc.zip (35 DLC paks + ff7fs-1.0.28.xapk)"]
        BUILD["bootstrap/build_quest.py"]
        OUT["build/: 3 APK splits + mod paks + catalog.json + Engine.ini"]
        QS["tools/quest_session.py (install / deploy / serve)"]
        SRV["server/ff7fs_server.py (:18080) + laya_brain.py (:18099)"]
        ZIP --> BUILD --> OUT --> QS
        QS --> SRV
    end

    subgraph Quest["Meta Quest 3 (Horizon OS, ARM64)"]
        APK["Patched game APK (debuggable, OpenXR)"]
        UE["libUE4.so (patched)"]
        OXR["libff7fs_openxr.so + libopenxr_loader.so"]
        FILES["files/: paks, Engine.ini, settings.ini, server URL, DLC"]
        APK --> UE --> OXR
        UE --> FILES
    end

    QS -- "adb install-multiple / run-as tar (USB)" --> Quest
    UE -- "HTTP + WebSocket (Wi-Fi, or USB via adb reverse)" --> SRV
```

The game logic stays in the client (`libUE4.so`, Blueprints, Lua, DataTables). The server only replaces
the services that went offline: account, lobby, shop, matchmaking and results.

---

## 2. Code shared with the PC edition

`emulador-pc-git` is the single source of the server, the in-memory key recovery, the pak builders, the
`libUE4.so` patches, the AppGuard removal and the Lua tooling. `tools/sync_from_pcgit.py` copies those
files here byte for byte and records their SHA-256 in `SHARED_FROM_PCGIT.json`;
`tools/sync_from_pcgit.py --check` reports a local edit or an outdated copy. Fixes to shared files are
made in `emulador-pc-git` and synced.

Quest-only code: `native_vr/`, `patches/apk/patch_quest.py`, `patches/binary/patch_libue4_quest.py`,
`patches/config/Engine.ini`, `patches/lua/`, `mods/lua/`, `bootstrap/build_quest.py`,
`bootstrap/toolchain.py`, `bootstrap/fetch_vr_toolchain.py`, `tools/quest_session.py`, `settings.ini`.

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
3. **APK splits.** The base APK is decoded with apktool and patched:
   - `patches/apk/patch_base.py` (shared): removes AppGuard and hides UE4's auxiliary `EditText`;
   - `patches/apk/patch_quest.py`: Quest/OpenXR manifest entries, `debuggable` (needed for `run-as`),
     cleartext traffic to the local server, and `GameActivity.smali` changes that load the OpenXR
     libraries, call `ff7fsVrOnCreate` and open the Quest overlay keyboard.

   `libUE4.so` gets the shared patches plus `patch_libue4_quest.py` (Nimbus gamepad Y axis at
   `0x3e06108`). The OpenXR libraries are stored uncompressed; every split is zipaligned and signed with
   `FF7FS_QUEST_KEYSTORE` or a keystore generated in `build/keystore/`. Updating an installed game
   requires the same keystore.
4. **Catalog and paks.** DataTables → `build/data/catalog.json` for the server; Lua mod pak
   (`pakchunk9976`, original scripts + `patches/lua/` + `mods/lua/`), Season 1–4 art (`9977`), native
   bots (`9978`), NavMesh bounds (`9979`) and Brazilian Portuguese (`9981`), plus the Quest `Engine.ini`.

External tools that fail on non-ASCII Windows paths run inside `%TEMP%`.

---

## 4. Runtime on the headset

- **OpenXR bridge (`native_vr/ff7fs_openxr.cpp`).** Injects a stereo rendering device and render-target
  manager into UE 4.25, submits two layers (the 3D stereo scene and a 2D layer with the original menus
  and HUD) and switches automatically: 2D cinema screen in title, lobby and menus; stereo 6DoF in
  matches. It reads Touch Plus input, maps it to the game's gamepad actions
  ([docs/CONTROLS.md](docs/CONTROLS.md)) and runs at 72 Hz.
- **Lua mod.** VR behaviour that needs game state (first/third-person camera, HUD visibility, scope aim,
  pickup lists) lives in the patched Lua. Lua and the native module exchange state through small files in
  the app's `files/` folder (`vr_mode_in_battle.txt`, `vr_first_person.txt`, `vr_ads_target.txt`, …).
- **Deployed files** (`tools/quest_session.py deploy`, streamed as a tar through `run-as`):
  - `files/UE4Game/Game/Game/Saved/Paks/`: the mod paks;
  - `files/UE4Game/Game/Game/Saved/Config/Android/Engine.ini`: the Quest `Engine.ini` with the
    `settings.ini` overrides;
  - `files/ff7fs_settings.ini`, `files/ff7fs_server_url.txt`, `files/mp_client.json`: settings and the
    server URL read by `ConnectionManager.lua`;
  - `files/PersistentDownloadDir/`: the 35 DLC paks (`deploy --dlc`, resumable; the XAPK in the same zip
    stays on the PC).

---

## 5. Network

| Mode | Command | Server listens on | Game URL |
|---|---|---|---|
| Wi-Fi (default launcher) | `Start Quest Server.bat` = `serve --lan` | `0.0.0.0:18080` | `http://<PC LAN IP>:18080` |
| USB only | `quest_session.py serve` | `127.0.0.1:18080` | `http://127.0.0.1:18080` via `adb reverse` |

Wi-Fi mode needs a Windows Firewall rule limited to `runtime/python/python.exe`, TCP 18080 and the local
subnet (see [README](README.md#network-and-security)). The Laya brain (`:18099`) is only called by the server
and always listens on `127.0.0.1`. Server logs go to `userdata/logs/`; the game's Lua log is
`files/ff7fs_lua.log` on the headset.
