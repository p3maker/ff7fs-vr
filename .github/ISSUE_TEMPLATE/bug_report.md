---
name: Bug Report
about: Report a bug in the Quest build, the VR module, the server, or the Lua patches
title: "[Bug]: "
labels: bug
---

### Summary
A concise description of what went wrong.

### Environment
- **Headset:** Meta Quest 3 — Horizon OS version:
- **Connection:** Wi-Fi (`Start Quest Server.bat`) / USB (`quest_session.py serve`)
- **Controllers:** Touch Plus / Bluetooth gamepad (model):
- **Windows version:** (e.g., Windows 11 23H2)
- **Repo commit SHA:** (output of `git rev-parse --short HEAD`)

### Steps to Reproduce
1. ...
2. ...
3. ...

### Expected vs Actual Behavior
- **Expected:**
- **Actual:**

### Logs (do not attach game files or keys)
Relevant parts of:
- the `Start Quest Server.bat` window or `userdata/logs/requests.jsonl`
- `adb shell run-as com.square_enix.android_googleplay.ff7fsww cat files/ff7fs_lua.log`
- `adb logcat -s FF7FS_OXR` (VR module)
