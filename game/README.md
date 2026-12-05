# `game/` — your game backup

Used by the builds made on the PC (phase 1). In the planned standalone Quest app, the same file will go in
a folder on the headset.

Put **one file** here, made from your own copy of *Final Fantasy VII: The First Soldier* (version **1.0.28**):

- `ff7fs-1.0.28-dlc.zip`, holding:
  - the `PersistentDownloadDir/` folder with the 35 DLC paks downloaded from the official server;
  - `ff7fs-1.0.28.xapk` at the root of the zip. It can be stored without compression (*store*), which makes
    the first build faster.

```
ff7fs-1.0.28-dlc.zip
├── PersistentDownloadDir/pakchunk…-Android_ASTC_P/…
└── ff7fs-1.0.28.xapk
```

The build extracts the XAPK once into `build/cache/`. `quest_session.py deploy --dlc` copies only
`PersistentDownloadDir/` to the headset; the XAPK stays on the PC.

## Alternative: NoxPlayer backup

A backup of your NoxPlayer instance (`.npbk`) also works: put it here instead of the zip. On the first
build, `bootstrap/nox_backup.py` builds `ff7fs-1.0.28-dlc.zip` from it:

- it copies only the installed game (the 3 APKs, checked against the official 1.0.28 ones) and the
  `PersistentDownloadDir/` folder. Nothing else in the backup is read;
- it needs a **64-bit** instance (Android 9 on Nox) and about 6 GB of free space. After the conversion the
  `.npbk` can be deleted.

If 7-Zip shows that the `.npbk` is compressed, extract its `*-disk2.vmdk` file into this folder; the
converter also accepts the `.vmdk`.

> This folder is listed in `.gitignore`; its contents must never be uploaded.
