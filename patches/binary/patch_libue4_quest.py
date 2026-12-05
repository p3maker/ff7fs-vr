"""Quest-only libUE4.so 1.0.28 patch, applied after patches/binary/patch_libue4.py (shared with PC).

SteelSeries Nimbus (and other MFi-style pads) report +Y=up on Android HID, the opposite of generic
HID. FAndroidInputInterface::JoystickAxisEvent negates AXIS_Y; on the Quest that inverted
Gamepad_LeftY everywhere (lobby cursor, walking, vehicles). Fix: 0x3e06108 `fneg s0, s8` -> `fmov s0, s8`.
"""
from __future__ import annotations

QUEST_PATCHES = [
    (0x03E06108, bytes.fromhex("0041211e"), bytes.fromhex("0041201e"),
     "JoystickAxisEvent AXIS_Y fneg s0, s8 -> fmov s0, s8 (Nimbus LeftY)"),
]


def patch_bytes_quest(data: bytearray, verbose: bool = True) -> bytearray:
    for off, old, new, label in QUEST_PATCHES:
        cur = bytes(data[off:off + len(old)])
        if cur == new:
            continue
        if cur != old:
            raise ValueError(f"Unexpected bytes at 0x{off:x}: {cur.hex()} != {old.hex()} ({label})")
        data[off:off + len(old)] = new
        if verbose:
            print(f"[patch_libue4_quest] 0x{off:08x}: {label}", flush=True)
    return data
