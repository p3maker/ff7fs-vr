# Contributing

Thank you for helping preserve *Final Fantasy VII: The First Soldier*. The project is licensed under
**GPL-3.0**. It must stay free of game content, so please read the rules below before opening a pull request.

Commands use the portable Python in `runtime\python\python.exe` (see step 3 of the README); run them from
the repository folder in PowerShell.

## 1. What must never be committed

- Anything from `game/`, `build/`, `runtime/` or `userdata/`, or `local_paths.json`.
- `.xapk`, `.apk`, `.pak`, `.obb`, `.uasset`, `.uexp`, `.ubulk`, `.so`, `.jks`, `.pem`, `.key`, `.crt`, `.db`
  or `.img` files.
- Any original game script in full. Changes to the game's scripts go in minimal unified diffs under
  `patches/lua/<path>.lua.patch`.
- Any key or secret (Pak or Lua AES key, keystore password, private key).
- Any file larger than 2 MB.

Every pull request is checked by `tools/verify_clean_repo.py` in GitHub Actions. Run it before committing:

```powershell
.\runtime\python\python.exe tools\verify_clean_repo.py --strict
```

## 2. Code shared with `emulador-pc-git`

The files listed in `SHARED_FROM_PCGIT.json` (server, key reading, pak builders, `libUE4.so` patches,
AppGuard removal, Lua tooling) are byte-for-byte copies from the PC edition. **Do not edit them here.**
Change them in `emulador-pc-git`, then:

```powershell
.\runtime\python\python.exe tools\sync_from_pcgit.py          # copy and update SHARED_FROM_PCGIT.json
.\runtime\python\python.exe tools\sync_from_pcgit.py --check  # every shared file must match
```

Quest-only code lives in its own files: `native_vr/`, `quest_host/`, `quest_prep/`, `patches/apk/patch_quest.py`,
`patches/binary/patch_libue4_quest.py`, `patches/config/Engine.ini`, `patches/lua/`, `mods/lua/`,
`bootstrap/build_quest.py`, `bootstrap/toolchain.py`, `bootstrap/fetch_vr_toolchain.py`,
`tools/quest_session.py`, `settings.ini`.

## 3. Changing Lua scripts

The Quest has its own Lua patch set; a fix that also applies to the PC edition must be made in both
repositories.

1. Extract the original scripts from your own backup and apply the existing patches:
   ```powershell
   .\runtime\python\python.exe tools\dev_lua.py unpack
   ```
   Originals go to `build/work_lua/orig/`, editable patched copies to `build/work_lua/mod/`. To start
   changing a script that has no patch yet:
   ```powershell
   .\runtime\python\python.exe tools\dev_lua.py add Battle/SomeScript.lua
   ```
2. Edit the files in `build/work_lua/mod/` (or in `mods/lua/` for modules written for this project).
   - Mark every change inside a game script with `-- [FF7FS local preservation]`.
   - Keep CRLF line endings.
3. Write the diffs back to `patches/lua/` and check them:
   ```powershell
   .\runtime\python\python.exe tools\dev_lua.py export-patches
   .\runtime\python\python.exe tools\dev_lua.py verify
   ```
4. Test on the headset. `dev_lua.py build --push` targets the PC emulator; on the Quest, rebuild and
   deploy instead (`deploy` pushes the new paks without reinstalling), then reopen the game:
   ```powershell
   .\runtime\python\python.exe bootstrap\build_quest.py
   .\runtime\python\python.exe tools\quest_session.py deploy
   ```

## 4. Working with the headset

- Ask the headset's owner before installing, deploying or stopping the game.
- **Never uninstall the game**: that deletes its data on the headset (35 DLC paks, settings).
- `quest_session.py install` updates in place only when the APKs are signed with the same keystore as the
  installed game (`FF7FS_QUEST_KEYSTORE`, `FF7FS_QUEST_KEY_ALIAS`, `FF7FS_QUEST_KEY_PASS`).
- Tool locations come from `bootstrap/toolchain.py`: environment variables, `runtime/`, or a git-ignored
  `local_paths.json`.
- After a rebuild, `quest_session.py install --no-obb` reinstalls only the two small splits and keeps the
  1.1 GB `obbassets` split on the headset.
- The prep app (`quest_prep/build_prep_app.py` → `build/prep/ff7fsvr.apk`) is signed with its own key,
  `build/keystore/ff7fsvr-app.p12`, generated once and never committed: SideQuest and Android accept its
  updates only with that key. Its optional icon and header image come from outside the repository
  (`FF7FS_PREP_ICON`, `FF7FS_PREP_BANNER`). Check its pipeline on the PC with `quest_prep/prep_pipeline.py`
  (see ARCHITECTURE.md, section 4) and its log with `adb logcat -s FF7FS_PREP python.stdout python.stderr`.
- The server runs inside the game (`quest_host/`). To work on the server, run it on the PC instead:
  `quest_session.py serve` (USB) or `serve --lan`; `quest_session.py deploy` switches back.
- Logs: in-game server and host module `adb logcat -s FF7FS_HOST python.stdout python.stderr` and
  `files/ff7fs/userdata/logs/` on the headset; PC server `userdata/logs/`; the game's Lua log
  (`adb shell run-as com.square_enix.android_googleplay.ff7fsww cat files/ff7fs_lua.log`); VR module:
  `adb logcat -s FF7FS_OXR`.

## 5. Conventions

- Code, comments, commit messages and log output in English.
- `.ps1` and `.bat` files: 7-bit ASCII only (Windows PowerShell 5.1 reads files without a BOM as ANSI).
- Lua: Lua 5.3 (`goto` and labels are allowed), CRLF line endings. In slua, widgets have no `GetName()`
  (use `tostring(widget)`), and widgets are positioned through `widget.Slot`.
- Do not assume the repository path is ASCII: run `aapt2`, `apktool` and `zipalign` in `%TEMP%`.
- The server listens on `127.0.0.1` unless `--lan` is passed. Never bind it to the internet or widen the
  firewall rule beyond the local subnet.
- Game logic belongs to the client. Prefer making the original code path work offline over reimplementing
  it; values that cannot be traced to the game's tables or binary must be marked as inferred.

## 6. Before opening a pull request

1. `tools\verify_clean_repo.py --strict` passes.
2. `tools\sync_from_pcgit.py --check` reports that every shared file matches.
3. Modified Python files compile (`python -m py_compile`).
4. `tools\dev_lua.py verify` passes if you changed `patches/lua/` (every patch applies without fuzz and
   passes `luac53 -p`).
5. The change was tested on a Meta Quest 3, or the pull request explains why not.
