"""Restore geometry registration when StNavigationSystemConfig requests Dynamic.

The shipping StNavigationSystemV1 constructor disables both navigation component
notifications. Its Dynamic-mode virtual at 0x5e28ba0 is an empty RET, so the
process-wide strictly-static flag left by a prior world also remains set.
Consequently the Bot Recast generator receives an empty navigation octree even
though meshes, NavCollision, bounds, and invokers exist in the listen server.

Restore these three initialization flags before world components register.
Static-mode setup and all AI/combat decisions remain in the original code.
Apply after patch_navigation_world_guard, using the next executable padding.
"""
import struct
import sys
from pathlib import Path

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
from patch_libue4_nav_world import branch

HOOK = 0x5E28BA0
STUB = 0x71F9E50
STATIC_FLAG = 0x804F0F8
COMPONENT_NOTIFICATIONS = 0x7D253AC
GEOMETRY_NOTIFICATIONS = 0x7D24B8C
ORIGINAL = 0xD65F03C0  # ret


def adrp(pc: int, address: int, register: int) -> int:
    pages = ((address & ~0xFFF) - (pc & ~0xFFF)) // 0x1000
    if not -(1 << 20) <= pages < (1 << 20):
        raise ValueError("ADRP out of range")
    return 0x90000000 | ((pages & 3) << 29) | (((pages >> 2) & 0x7FFFF) << 5) | register


def strb(register: int, base: int, offset: int) -> int:
    if not 0 <= offset < 0x1000:
        raise ValueError("STRB offset out of range")
    return 0x39000000 | (offset << 10) | (base << 5) | register


def stub_bytes() -> bytes:
    return struct.pack("<8I",
                       adrp(STUB, STATIC_FLAG, 8), strb(31, 8, STATIC_FLAG & 0xFFF),
                       0x52800029,  # mov w9, #1
                       adrp(STUB + 12, COMPONENT_NOTIFICATIONS, 8),
                       strb(9, 8, COMPONENT_NOTIFICATIONS & 0xFFF),
                       adrp(STUB + 20, GEOMETRY_NOTIFICATIONS, 8),
                       strb(9, 8, GEOMETRY_NOTIFICATIONS & 0xFFF), ORIGINAL)


def patch_dynamic_navigation(data: bytearray) -> None:
    if struct.unpack_from("<I", data, HOOK)[0] != ORIGINAL:
        raise ValueError("Dynamic navigation hook does not match the original 1.0.28 RET")
    stub = stub_bytes()
    if any(data[STUB:STUB + len(stub)]):
        raise ValueError("Dynamic navigation stub padding is not empty")
    phoff = struct.unpack_from("<Q", data, 32)[0]
    entsize, count = struct.unpack_from("<HH", data, 54)
    for index in range(count):
        offset = phoff + index * entsize
        typ, flags, fileoff, va, _, filesz, memsz, _ = struct.unpack_from("<IIQQQQQQ", data, offset)
        if typ == 1 and flags & 1 and va + filesz == STUB:
            if fileoff != va or filesz != memsz or STUB + len(stub) > 0x71FA000:
                raise ValueError("Unexpected executable segment layout")
            struct.pack_into("<QQ", data, offset + 32, filesz + len(stub), memsz + len(stub))
            break
    else:
        raise ValueError("Apply the navigation World guard before the Dynamic patch")
    struct.pack_into("<I", data, HOOK, branch(HOOK, STUB))
    data[STUB:STUB + len(stub)] = stub
    print("[OK] Dynamic navigation: clear static lock and enable geometry/component notifications")
