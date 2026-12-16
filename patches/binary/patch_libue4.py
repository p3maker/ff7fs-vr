"""Reproducible 20-byte ARM64 streaming patch for FF7: The First Soldier libUE4.so (v1.0.25 and v1.0.28).

Root cause (verified via Ghidra decompilation of libUE4.so, ImageBase 0x100000):
  1. UStBattleWorldGameSettings::GetAlwaysLoadSubLevelNames (0x0604b1ac):
     On NM_ListenServer (?listen, NetMode == 2), EStSubLevelType::Streaming (2)
     fell through to the AlwaysLoad list, forcing all 165 Midgar streaming tiles
     into RAM simultaneously (~12.3 GB -> OOM kill).
     Patch: skip EStSubLevelType::Streaming (w23 == 2) in both loops (bForLoading=1/0),
     while keeping Genaral (1), Environment (3), TargetPoint (4), TargetPointNotStreaming (5).

  2. AStLevelScriptActor::BeginPlay (0x0644d8a8, insn @ 0x0644d908):
     UWorld::ProcessLevelStreamingVolumes (0x054b2a48) and
     GetShouldBeVisibleLevelsInLevelStreamingVolumes (0x062a0010) require
     `(NetMode == NM_Client) == WorldSettings->bUseClientSideLevelStreamingVolumes`.
     BeginPlay only cleared bUseClientSideLevelStreamingVolumes on NM_Standalone (w0 == 0),
     leaving it True on NM_ListenServer (w0 == 2) so the 140 LevelStreamingVolumes never fired.
     Patch: NOP the `cbnz w0, 0x644d93c` branch at 0x0644d908 so NM_ListenServer clears
     the flag identically to NM_Standalone and streams all 165 Midgar tiles on demand.
"""
import hashlib
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "work" / "lib" / "libUE4.so"
DST = ROOT / "work" / "lib" / "libUE4_midgar_stream.so"

SHA256_1025 = "06cf97cf59d064cdb71b5348b7d5385efbca93e3ea7d20e2ecb9e1f2d2a53463"
SHA256_1028 = "cce5997793004f5e474916d037f804286ccb7b65ffb0931536a4d72f9e36b02d"

PATCHES_1025 = [
    # 1) Loop 1 (bForLoading==1): cmp w25, #2; b.ne 0x604b268 -> cmp w23, #2; b.eq 0x604b268
    (0x05F4B2E0, struct.pack("<II", 0x71000B3F, 0x54FFFC21), struct.pack("<II", 0x71000AFF, 0x54FFFC20), "GetAlwaysLoadSubLevelNames Loop1"),
    # 2) Loop 2 (bForLoading==0): cmp w25, #2; b.ne 0x604b370 -> cmp w23, #2; b.eq 0x604b370
    (0x05F4B3E8, struct.pack("<II", 0x71000B3F, 0x54FFFC21), struct.pack("<II", 0x71000AFF, 0x54FFFC20), "GetAlwaysLoadSubLevelNames Loop2"),
    # 3) AStLevelScriptActor::BeginPlay: cbnz w0, 0x644d93c -> nop
    (0x0634D908, struct.pack("<I", 0x350001A0), struct.pack("<I", 0xD503201F), "AStLevelScriptActor::BeginPlay enable LSV on ListenServer"),
    # 4) Ninja outbound cipher selector @ GVA 0x035db0a0 (foff 0x034db0a0):
    #    ldr w1, [x9, w8, uxtw #2] -> ldr w1, [x9, #0xc] (always select index 3 = 0x021d4314 AES-128-CBC)
    #    Lets local preservation server decode 100% of client requests (/matching/select, /entry/register, /log/save, etc.)
    (0x034DB0A0, struct.pack("<I", 0xB8685921), struct.pack("<I", 0xB9400D21), "Ninja outbound cipher pin to AES-128-CBC (0x021d4314)"),
]

# v1.0.28: same instructions located by masked-signature + context-similarity search against
# v1.0.25 (identical surrounding code; the Ninja cipher table at GVA 0x02042928 is unchanged,
# index 3 is still 0x021d4314 AES-128-CBC).
PATCHES_1028 = [
    # [FF7FS local preservation] The optional Costa mode is the only caller.
    # AStPersonCharacterManager::DebugBotSpawn (0x602c344) gates on BattleRule->vtable[+0x558] ->
    # GameMode->vtable[+0xc08] (0x5ec7908: mov w0, wzr; ret in Shipping). Bypassing ONLY this check
    # lets Costa del Sol spawn official AI bots via DebugBotSpawn without altering global IsDebugMode.
    (0x0602C3AC, bytes.fromhex("e0130036"), bytes.fromhex("1f2003d5"),
     "AStPersonCharacterManager::DebugBotSpawn bypass Shipping IsDebugMode=false gate (tbz -> nop)"),
    (0x05F597DC, PATCHES_1025[0][1], PATCHES_1025[0][2], "GetAlwaysLoadSubLevelNames Loop1"),
    (0x05F598E4, PATCHES_1025[1][1], PATCHES_1025[1][2], "GetAlwaysLoadSubLevelNames Loop2"),
    (0x0636485C, PATCHES_1025[2][1], PATCHES_1025[2][2], "AStLevelScriptActor::BeginPlay enable LSV on ListenServer"),
    (0x034E8E00, PATCHES_1025[3][1], PATCHES_1025[3][2], "Ninja outbound cipher pin to AES-128-CBC (0x021d4314)"),
    # Battle join preparation (virtual @ 0x05E2D8D8, vtable slot 0x07819820) reads the player data set
    # by StSystemLibrary.SetLocalInitialBattleJoinData (the tutorial's official path) only when
    # IsStandalone(world) (0x0539EA34, NetMode == 0). Local matches run as ListenServer, so the saved
    # appearance was ignored and the default character was used. "tbz w0,#0,skip" -> nop: the local
    # data is also used on a listen server (the joining player is the host; bots do not join here).
    # Empty data (< 2 chars) still falls back to the default player.
    (0x05E2DB08, struct.pack("<I", 0x36000400), struct.pack("<I", 0xD503201F), "Battle join: use local initial join data on ListenServer"),
    # Missing-asset NULL dereference guard around 0x0629A548 (tombstone_12 / tombstone_15 / Quest 3 MidgarSlumS4):
    # Caller loads a SoftClassPtr synchronously (0x3dca858) and calls LoadedClass->GetDefaultObject()
    # (inlined as ldr x1, [x25, #0x118]) with no NULL check. Redirect all 3 guaranteed-NULL paths
    # (0x629a4c0 failed class match, 0x629a4fc explicit mov x25,xzr, 0x629a548 null return from 0x3dca858)
    # straight to the existing clean loop cleanup block at 0x629a5ec.
    (0x0629A4C0, struct.pack("<I", 0x9A9F0339), struct.pack("<I", 0x54000961), "Null-class guard 0x629a4c0: b.ne #0x629a5ec"),
    (0x0629A4FC, struct.pack("<I", 0xAA1F03F9), struct.pack("<I", 0x1400003C), "Null-class guard 0x629a4fc: b #0x629a5ec"),
    (0x0629A548, struct.pack("<I", 0xF9408F21), struct.pack("<I", 0x14000029), "Null-class guard 0x629a548: b #0x629a5ec"),
    # Null-weapon dereference guard in 0x0613EEE8 (tombstone_00 MidgarCityS4 match entry):
    # Caller spawns an AStWeapon actor via 0x0616D6E4 and casts to AStWeapon (0x06776300),
    # then unconditionally dereferences [x25] at 0x0613F1B4 even when SpawnActor returns NULL
    # or Cast<AStWeapon> fails. Redirect all 3 guaranteed-NULL paths to `mov w0, wzr; b #0x613f4f8`
    # (the function's clean bool=false epilogue, checked by all 4 callers).
    (0x0613F17C, struct.pack("<I", 0xB40001C0), struct.pack("<I", 0xB40000E0), "Null-weapon guard 0x613f17c: cbz x0, #0x613f198"),
    (0x0613F198, struct.pack("<I", 0xAA1F03F9), struct.pack("<I", 0x2A1F03E0), "Null-weapon guard 0x613f198: mov w0, wzr"),
    (0x0613F19C, struct.pack("<I", 0x14000006), struct.pack("<I", 0x140000D7), "Null-weapon guard 0x613f19c: b #0x613f4f8"),
    (0x0613F1B0, struct.pack("<I", 0x9A9F0339), struct.pack("<I", 0x54FFFF41), "Null-weapon guard 0x613f1b0: b.ne #0x613f198"),
]

PATCHES_BY_SHA256 = {SHA256_1025: PATCHES_1025, SHA256_1028: PATCHES_1028}


def patch_bytes(data: bytearray) -> bytearray:
    orig_sha = hashlib.sha256(data).hexdigest()
    assert orig_sha in PATCHES_BY_SHA256, f"Unexpected original SHA256: {orig_sha}"
    for foff, old, new, desc in PATCHES_BY_SHA256[orig_sha]:
        cur = bytes(data[foff : foff + len(old)])
        assert cur == old, f"Byte mismatch at 0x{foff:08x} ({desc}): {cur.hex()} != {old.hex()}"
        data[foff : foff + len(new)] = new
        print(f"[OK] Patched foff=0x{foff:08x} (GVA 0x{foff+0x100000:08x}): {desc}")
    if orig_sha == SHA256_1028:
        here = str(Path(__file__).resolve().parent)
        if here not in sys.path:
            sys.path.insert(0, here)
        from patch_libue4_nav_world import patch_navigation_world_guard
        patch_navigation_world_guard(data)
        from patch_libue4_nav_dynamic import patch_dynamic_navigation
        patch_dynamic_navigation(data)
    return data


def main() -> int:
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else SRC
    dst = Path(sys.argv[2]) if len(sys.argv) > 2 else DST
    data = patch_bytes(bytearray(src.read_bytes()))
    dst.write_bytes(data)
    new_sha = hashlib.sha256(data).hexdigest()
    print(f"[OK] Wrote {dst} ({len(data)} bytes, sha256={new_sha})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
