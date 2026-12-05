"""Guard a destroyed 1.0.28 navigation actor's null World during phase changes.

Live crash: 2026-11-25 21:44, tombstone_11, fault 0x11a. Guest LR maps to
0x5cf4a5c; the callee at 0x57e641c reads World->WorldType with World=null.
Guest PC points to the phase delegate's return site, not the faulting load.
Preserve the original path for valid worlds and return before rebuilding when
GetWorld returned null. Use zero padding at the end of the executable PT_LOAD;
extend its file/memory size to cover the three-instruction stub explicitly.
"""
import struct

HOOK = 0x5CF4A3C
RESUME = HOOK + 4
RETURN = 0x5CF4C60
STUB = 0x71F9E40
ORIGINAL = 0xF9400268  # ldr x8, [x19]


def branch(pc: int, target: int) -> int:
    delta = target - pc
    if delta % 4 or not -(1 << 27) <= delta < (1 << 27):
        raise ValueError("Branch out of range")
    return 0x14000000 | ((delta // 4) & 0x3FFFFFF)


def patch_navigation_world_guard(data: bytearray) -> None:
    if struct.unpack_from("<I", data, HOOK)[0] != ORIGINAL:
        raise ValueError("Navigation hook does not match the original 1.0.28 instruction")
    # CBZ has a +/-1 MiB range, so the distant stub uses CBNZ to skip a B.
    stub = struct.pack("<IIII", 0xB5000040, branch(STUB + 4, RETURN),
                       ORIGINAL, branch(STUB + 12, RESUME))
    if any(data[STUB:STUB + len(stub)]):
        raise ValueError("Navigation stub padding is not empty")
    phoff = struct.unpack_from("<Q", data, 32)[0]
    entsize, count = struct.unpack_from("<HH", data, 54)
    found = False
    for index in range(count):
        offset = phoff + index * entsize
        typ, flags, fileoff, va, _, filesz, memsz, _ = struct.unpack_from("<IIQQQQQQ", data, offset)
        if typ == 1 and flags & 1 and va + filesz == STUB:
            if fileoff != va or filesz != memsz or STUB + len(stub) > 0x71FA000:
                raise ValueError("Unexpected executable segment layout")
            struct.pack_into("<QQ", data, offset + 32, filesz + len(stub), memsz + len(stub))
            found = True
            break
    if not found:
        raise ValueError("Executable segment padding not found")
    struct.pack_into("<I", data, HOOK, branch(HOOK, STUB))
    data[STUB:STUB + len(stub)] = stub
    print("[OK] Navigation World guard: null -> return; valid -> original rebuild")
