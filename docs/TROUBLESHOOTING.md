# Troubleshooting — Meta Quest 3

## 1. The build cannot find the game files

`game/` must hold one archive, `ff7fs-1.0.28-dlc.zip`, with `PersistentDownloadDir/` (35 DLC paks) and
`ff7fs-1.0.28.xapk` at its root. If the build says the zip "does not contain the v1.0.28 XAPK", add
`ff7fs-1.0.28.xapk` to the root of the zip (store, no compression, is fastest). See
[game/README.md](../game/README.md).

A NoxPlayer backup (`.npbk`) of your own install also works. It must come from a 64-bit Nox instance
(Android 9); if the `.npbk` is compressed, extract its `*-disk2.vmdk` with 7-Zip and use it in place
of the backup.

## 2. `adb` finds no headset, or the connection keeps dropping

- Turn on developer mode for the headset in the Meta Horizon app and accept the USB debugging prompt
  inside the headset.
- Two different `adb` versions on the same PC (for example SideQuest's and an Android SDK's) take over
  each other's server on port 5037. `bootstrap/toolchain.py` prefers SideQuest's `adb`; set `FF7FS_ADB`
  to force one.
- With more than one device connected, pass `--serial` to `tools/quest_session.py`.

## 3. `INSTALL_FAILED_UPDATE_INCOMPATIBLE`

The installed game was signed with another keystore. Build with the original one
(`FF7FS_QUEST_KEYSTORE`, `FF7FS_QUEST_KEY_ALIAS`, `FF7FS_QUEST_KEY_PASS`) to update in place.
Uninstalling also works but **deletes the game's data on the headset** (35 DLC paks, settings): copy the
DLC again afterwards with `quest_session.py deploy --dlc`.

## 4. The game stays on the connection screen

The game starts its own server on `127.0.0.1:18080` a few seconds after it opens (the first start after
an install takes longer: it extracts the server, ~20 MB). Check what the host module did:

```powershell
adb logcat -s FF7FS_HOST python.stdout python.stderr
```

- `server on the PC: ... (in-game server not started)`: the game is set to use a server on the PC
  (`files/ff7fs/server_url_override.txt`, left there by `tools/quest_session.py serve`). Run `tools/quest_session.py deploy` to go back to the in-game server,
  or start the PC server again.
- An `adb reverse tcp:18080` from an old `serve` session holds the port on the headset; `deploy` removes
  it (`adb reverse --remove tcp:18080` does the same).
- A Python traceback under `python.stderr`: report it with the log.

When the game uses the server on the PC over Wi-Fi (`Start Quest Server.bat`):
- the window must be open, and the PC and the headset must be on the same network;
- Windows Firewall needs the rule for `runtime/python/python.exe`, TCP 18080, local subnet (see the
  [README](../README.md#network-and-security)). If you pressed *Cancel* on Windows' firewall prompt, delete
  the block rule it created for that `python.exe` (*Windows Defender Firewall → Advanced settings →
  Inbound Rules*);
- the headset stores the PC address from the last deploy. If it changed, connect the cable once and run
  `Start Quest Server.bat` again, or `tools/quest_session.py deploy --lan`.

## 5. Logs

- In-game server and host module: `adb logcat -s FF7FS_HOST python.stdout python.stderr`, and the request
  log on the headset:
  ```powershell
  adb shell run-as com.square_enix.android_googleplay.ff7fsww cat files/ff7fs/userdata/logs/requests.jsonl
  ```
- Server on the PC: the `Start Quest Server.bat` window and `userdata/logs/requests.jsonl`.
- Game (Lua):
  ```powershell
  adb shell run-as com.square_enix.android_googleplay.ff7fsww cat files/ff7fs_lua.log
  ```
- Native VR module: `adb logcat -s FF7FS_OXR`.

## 6. Build fails on a path with accents

`aapt2` and `apktool` cannot open non-ASCII paths (for example `Área de Trabalho`). The build already runs
them in `%TEMP%`; if `%TEMP%` itself has non-ASCII characters, point `TEMP`/`TMP` to an ASCII folder.
