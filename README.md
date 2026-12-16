# FF7: The First Soldier — Offline Preservation for Meta Quest 3 (VR)

Final Fantasy VII: The First Soldier shut down in January 2023. This is the first fan preservation project brings version 1.0.28 back, offline, with native OpenXR VR and the game's own bots, bosses and events.

> **Language:** English | [Português (Brasil)](README.pt-BR.md)

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)
[![Platform: Meta Quest 3](https://img.shields.io/badge/Platform-Meta%20Quest%203%20(OpenXR)-1c1e20.svg)](#requirements)
[![Game version: 1.0.28](https://img.shields.io/badge/Game%20version-1.0.28%20(UE%204.25)-informational.svg)](#quick-start)

A build pipeline, VR module and local server that let *Final Fantasy VII: The First Soldier*
(`com.square_enix.android_googleplay.ff7fsww`, version **1.0.28**) run natively on the **Meta Quest 3**
after its official servers were shut down in January 2023. Matches are rendered in stereo 6DoF VR; menus
are shown on a 2D screen. A local Python server answers the requests the official servers used to handle
(account, lobby, shop, match results).

> ### Legal notice
> - This project is **not affiliated with or endorsed by Square Enix / Ateam**.
> - This repository **contains no game files, scripts or keys**. Changes to the game's own scripts are
>   kept as diffs (`patches/lua/*.patch`) and applied on your computer to your own copy.
> - You need your own backup of version **1.0.28** (see [Quick start](#quick-start)).
> - Non-commercial preservation project, licensed under [GPL-3.0](LICENSE).

<p align="center">
  <img src="docs/images/screenshot-01.jpg" width="49%" alt="Squad in the helicopter before the drop">
  <img src="docs/images/screenshot-02.jpg" width="49%" alt="Battle Royale match in Midgar">
</p>
<p align="center">
  <img src="docs/images/screenshot-04.jpg" width="98.5%" alt="Sephiroth in the Midgar Slums">
</p>
<p align="center">
  <img src="docs/images/screenshot-05.jpg" width="49%" alt="Seventh Heaven in the Midgar Slums">
  <img src="docs/images/screenshot-06.jpg" width="49%" alt="First-person view in VR">
</p>

---

## Quick start

The game is built on a Windows PC and installed on the headset over USB. It carries its own server, which
starts inside the game on the headset and listens only on `127.0.0.1`, so the PC is not needed to play.

1. Download or clone this repository.
2. Put your **v1.0.28** backup in [`game/`](game/README.md), either:
   - `ff7fs-1.0.28-dlc.zip`, holding `PersistentDownloadDir/` (the 35 DLC paks) and `ff7fs-1.0.28.xapk` at its root, or
   - a NoxPlayer backup (`.npbk`) of your own 64-bit install, converted into that archive on the first build.
3. Download the portable tools into `runtime/` (once). These two commands need Python 3 installed on the
   PC; every later command uses the portable copy in `runtime\python\`:
   ```powershell
   python bootstrap\fetch_runtime.py        # Python 3.12, JDK 21, apktool, luac 5.3, Oodle, platform-tools, build-tools
   python bootstrap\fetch_vr_toolchain.py   # Android NDK r27c and the Khronos OpenXR loader
   ```
4. Build the Quest APKs and paks into `build/`:
   ```powershell
   .\runtime\python\python.exe bootstrap\build_quest.py
   ```
5. With the headset connected by USB (developer mode on), install the game and copy the DLC (once):
   ```powershell
   .\runtime\python\python.exe tools\quest_session.py install
   .\runtime\python\python.exe tools\quest_session.py deploy --dlc
   ```
6. Open the game on the headset. The cable is no longer needed.

After a rebuild, `tools\quest_session.py install --no-obb` updates only the two small splits and keeps the
1.1 GB `obbassets` split already on the headset. Your profile and the server logs stay on the headset, in
the game's private `files/ff7fs/userdata/`.

### Building on the headset (FF7FS VR Setup)

The **FF7FS VR Setup** app (`quest_prep/`) builds and installs the game on the headset itself, with no PC
and no download:

1. Install FF7FS VR Setup from its SideQuest listing, *FF7 The First Soldier VR*, or build it with
   `.\runtime\python\python.exe quest_prep\build_prep_app.py` (after step 3 above) and install
   `build\prep\ff7fsvr.apk`.
2. Copy `ff7fs-1.0.28-dlc.zip` into the `FF7FS` folder of the headset's storage. A NoxPlayer backup
   (`.npbk`) of your own 64-bit install works too, in its place: the app reads the game and the DLC
   straight from it, without making the zip. Keep it there: a later rebuild reads it again.
3. Open the app, allow access to all files and installing apps, and press **Build and install the game**.
   It takes a few minutes; the first run also copies the DLC (about 3 GB).

The app signs the game with its own key and keeps a copy in `FF7FS/ff7fs-game-key.p12`: keep it, because
updating the game needs it. To update a game installed from a PC build, put that build's keystore,
converted to PKCS#12 (`keytool -importkeystore ... -deststoretype PKCS12`, password `android`), in `FF7FS/`
first. The game it builds is not `debuggable`, so `quest_session.py deploy` and `run-as` work only with a
PC build.

---

## Status and limitations

What works:
- Native OpenXR VR (`native_vr/ff7fs_openxr.cpp`): stereo 6DoF rendering in matches at 72 Hz, the
  original 2D menus and HUD on a separate layer, a 2D screen for the title and lobby, and a comfort
  vignette.
- First- and third-person VR cameras, a spectator camera, right-hand 6DoF aiming for scopes and a laser
  pointer for menus. Touch Plus and Bluetooth gamepad bindings are in [docs/CONTROLS.md](docs/CONTROLS.md).
- Lobby, menus and matches offline, with the same server as the PC edition (`emulador-pc-git`; the shared
  files are listed in `SHARED_FROM_PCGIT.json`). Matches use the game's native bots, bosses and events.
- The server runs inside the game on the headset (`quest_host/`): the official CPython for Android runs it
  in a thread of the game process, so it starts and stops with the game and opens no network port.
- `settings.ini` for graphics, Laya and gameplay options, built into the APK and applied on every deploy.

Limitations:
- No online multiplayer over the internet (multiplayer matches on the same server worked, but are still under development)
- Post-match reward amounts (XP, Gil, Moogle Medals, Season Pass stars) are **estimates**: the original
  formulas ran on the official server and were not preserved. Other reconstructed data is marked as
  inferred in the code.
- Only version 1.0.28 (64-bit) is supported, and only the Meta Quest 3 has been tested.

Additions that are not part of the original game, all optional:
- **Laya**, an AI teammate/player (Lobby toggle). On the headset it uses the server's built-in decisions;
  the optional neural model needs the server on the PC (`tools/quest_session.py serve`).
- **Buster Sword Mimic** ornaments (`settings.ini`, `[Gameplay] buster_sword`).
- **Legend hero transformation** when landing with the FF7 body skins.
- **Brazilian Portuguese** translation (`settings.ini`, `[Gameplay] language`).

---

## Requirements

| Component | Requirement |
|---|---|
| **Headset** | Meta Quest 3 with developer mode on |
| **PC** | Windows 10/11 64-bit, Python 3 for the first two commands, ~20 GB free (`game/`, `runtime/`, `build/`) |
| **Headset storage** | ~5 GB free (game and 35 DLC paks) |
| **Connection** | USB cable to install; none to play |

---

## Network and security

- The server inside the game listens only on `127.0.0.1` of the headset: no port is opened on the network.
- For server development the game can use the server on the PC instead. `Start Quest Server.bat` runs
  `tools/quest_session.py serve --lan`, which listens on your home network and tells the game to use it;
  `tools/quest_session.py deploy` switches back to the server inside the game.
- For that PC server, Windows Firewall needs **one** rule, created once as administrator. It is limited to this repository's
  Python, TCP port 18080 and the local subnet:
  ```powershell
  New-NetFirewallRule -DisplayName "FF7FS Quest server (Wi-Fi)" -Direction Inbound -Action Allow -Program "<repo>\runtime\python\python.exe" -Protocol TCP -LocalPort 18080 -RemoteAddress LocalSubnet -Profile Any
  ```
  Create it **before** the first start: if Windows asks and you press *Cancel*, it adds a block rule that
  overrides the allow rule.
- USB-only play: `.\runtime\python\python.exe tools\quest_session.py serve` (listens on `127.0.0.1` and
  reaches the headset through `adb reverse`; no port is opened).
- Do not expose the server to the internet.

---

## Repository layout

| Folder | In Git | Purpose |
|---|:---:|---|
| `native_vr/` | Yes | OpenXR module (`ff7fs_openxr.cpp`) and its NDK build script |
| `quest_host/` | Yes | Module that installs the paks and runs the server inside the game; embedded Python build |
| `quest_prep/` | Yes | FF7FS VR Setup, the SideQuest app that builds and installs the game on the headset (Java, JNI bridge to the embedded CPython, `ooz`, binary manifest editor, DexTool) |
| `patches/` | Yes | Quest manifest/smali patch, `libUE4.so` patches, Quest `Engine.ini`, Lua diffs |
| `mods/` | Yes | Lua modules written for this project and the pak/catalog builders |
| `bootstrap/` | Yes | Tool downloads, key reading, `build_quest.py` |
| `server/` | Yes | Local server (copy of `emulador-pc-git/server/`) |
| `tools/` | Yes | `quest_session.py`, `quest_video_audio.py` (game audio back into Quest videos), `sync_from_pcgit.py`, `dev_lua.py`, repository audit |
| `docs/` | Yes | [Controls](docs/CONTROLS.md), [Troubleshooting](docs/TROUBLESHOOTING.md) |
| `game/` | No | Your game backup |
| `runtime/` | No | Portable Python, JDK, Android build-tools, NDK, OpenXR loader, apktool, CPython for Android, ooz sources |
| `build/` | No | Built APKs, paks, `catalog.json`, keystore |
| `userdata/` | No | Saves and server logs |

---

## Documentation

- [ARCHITECTURE.md](ARCHITECTURE.md) — how the Quest build, the OpenXR module and the server fit together.
- [CONTRIBUTING.md](CONTRIBUTING.md) — development workflow, shared code and rules for pull requests.
- [docs/CONTROLS.md](docs/CONTROLS.md) — Touch Plus and gamepad bindings.
- [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) — install, network and build problems.

---

## Contributing

Contributions are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) first; every pull request is checked by
`tools/verify_clean_repo.py` so that no game files or keys enter the repository. Server and build code
shared with the PC edition is changed in `emulador-pc-git` and copied here with `tools/sync_from_pcgit.py`.

---

## Credits

- Developed by **[p3maker](https://github.com/p3maker)**.
- *Final Fantasy VII: The First Soldier* was developed by Ateam Entertainment and published by Square Enix.
- Third-party tools downloaded by the bootstrap scripts: Python, Eclipse Temurin, the Android SDK build
  tools and NDK, the Khronos OpenXR loader (Apache-2.0), apktool, Lua 5.3, CPython for Android (PSF-2.0),
  ooz (GPL-3.0) and SIMDe (MIT), each under its own license.

## License

Copyright (C) 2026 p3maker. The source code in this repository is licensed under the
**GNU General Public License v3.0** — see [LICENSE](LICENSE).
*Final Fantasy VII: The First Soldier* and all related names, trademarks and assets belong to
Square Enix Co., Ltd. and Ateam Entertainment Inc.
