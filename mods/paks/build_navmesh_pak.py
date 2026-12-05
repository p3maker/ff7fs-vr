"""Give the 1.0.28 Battle Royale maps official navigation bounds for runtime bot navmesh generation
and official baked Default navmesh for MidgarSlumS4 Chocobo Stops.

The client ships MidgarSlumS4 / MidgarCityS4 with an empty always-loaded NavMesh sublevel: the
Bot navmesh lived only on the dedicated server. The engine still contains the Recast generator, so
the bot navmesh can be generated in game (Engine.ini: StRecastNavMeshBot RuntimeGeneration=Dynamic,
invoker-only generation; the BattleSystem Lua hook registers bots and the player as invokers).
Generation only happens inside a NavMeshBoundsVolume, and the S4 maps have none.

This copies the official NavMesh sublevel of MidgarSlum_Tutorial (built on the same 235 S4
sublevels) and adjusts:
  * the NavMeshBoundsVolume brush (Model points/planes/bounds and BodySetup AggGeom) grows from
    +-87,500 to +-127,500 in X/Y, and its BrushComponent moves from (-37,500, -37,500) to (0, 0),
    so the volume covers both S4 maps (bot points span +-125,000); Z stays 15,000 +- 20,000;
  * for MidgarSlumS4, RecastNavMeshDataChunk_3 (StRecastNavMeshDefault-Default, 15.1 MB, 1,368
    official tiles covering XY [-127,904..55,958] and 36/70 Chocobo Stops) is kept intact so
    CallChocobo can project spawn points on the Static Default navmesh; Bahamut and Bot chunks
    are emptied (Bot is Dynamic and never attaches baked chunks);
  * for MidgarCityS4, all three baked chunks are emptied because the tutorial Default navmesh
    matches Slums geometry/heights (Z mismatch on 74/85 City Chocobo Stops).

Builds emulador/mods/pakchunk9979_navbounds-Android_ASTC_P.pak with the packages installed at the
S4 Slums and Upper Plate NavMesh sublevel paths.
"""
import math
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bootstrap.extract_keys import find_dlc_zip, find_xapk, get_keys  # noqa: E402
from mods.paks.dump_masters import Reader, read_properties, read_tag  # noqa: E402
from mods.paks.nested_pak import open_dlc_pak  # noqa: E402
from mods.paks.pak_v9 import Pak, build_unencrypted_pak_v9  # noqa: E402

SOURCE_PAK_NAME = "pakchunk7995-Android_ASTC.pak"
SOURCE = "Level/NavMesh/MidgarSlum_Tutorial_NavMesh"
TARGETS = [
    "Game/Content/Map/MidgarSlumS4/Level/NavMesh/MidgarSlum_NavMesh",
    "Game/Content/Map/MidgarCityS4/Level/NavMesh/MidgarCity_NavMesh",
]
OUT = ROOT / "build" / "mods" / "pakchunk9979_navbounds-Android_ASTC_P.pak"
PACKAGE_TAG = 0x9E2A83C1

OLD_HALF, NEW_HALF = 87500.0, 127500.0
HALF_Z = 20000.0
OLD_LOCATION = (-37500.0, -37500.0, 15000.0)
NEW_LOCATION = (0.0, 0.0, 15000.0)
EMPTY_CHUNK_TILES = 0
SLUM_KEEP_CHUNKS = frozenset()


class Summary:
    """Offsets of the UE4.25 package summary fields this tool rewrites."""

    def __init__(self, asset: bytes):
        self.asset = asset
        self.p = 0
        self.offset_fields = []
        if self.u32() != PACKAGE_TAG:
            raise ValueError("Not a UE package")
        legacy = self.i32()
        if legacy != -4:
            self.i32()
        self.file_version = self.i32()
        self.i32()
        for _ in range(self.i32()):
            self.p += 20
        self.total_header_size = self.offset()
        self.fstring()
        self.u32()
        self.name_count, self.name_offset = self.i32(), self.offset()
        self.i32(), self.offset()  # gatherable text
        self.export_count, self.export_offset = self.i32(), self.offset()
        self.import_count, self.import_offset = self.i32(), self.offset()
        self.offset()  # depends
        self.i32(), self.offset()  # soft package references
        self.offset()  # searchable names
        self.offset()  # thumbnail table
        self.p += 16  # guid
        for _ in range(self.i32()):
            self.p += 8
        for _ in range(2):  # saved-by and compatible-with engine versions
            self.p += 10
            self.fstring()
        self.u32()  # compression flags
        if self.i32() != 0:
            raise ValueError("Compressed package")
        self.u32()  # package source
        for _ in range(self.i32()):
            self.fstring()
        if legacy > -7:
            self.i32()
        self.offset()  # asset registry data offset
        self.bulk_data_start_pos = self.p
        self.bulk_data_start = struct.unpack_from("<q", asset, self.p)[0]
        self.offset(8)
        self.offset()  # world tile info
        chunk_count = self.i32()
        self.p += 4 * chunk_count
        self.i32()  # preload dependency count
        self.offset()  # preload dependency table

    def offset(self, width=4):
        self.offset_fields.append((self.p, width))
        value = struct.unpack_from("<q" if width == 8 else "<i", self.asset, self.p)[0]
        self.p += width
        return value

    def u32(self):
        self.p += 4
        return struct.unpack_from("<I", self.asset, self.p - 4)[0]

    def i32(self):
        self.p += 4
        return struct.unpack_from("<i", self.asset, self.p - 4)[0]

    def fstring(self):
        n = self.i32()
        self.p += n if n >= 0 else -2 * n


def read_names(asset: bytes, summary: Summary) -> list[str]:
    names, p = [], summary.name_offset
    for _ in range(summary.name_count):
        n = struct.unpack_from("<i", asset, p)[0]
        p += 4
        if n < 0:
            names.append(asset[p:p - 2 * n].decode("utf-16-le")[:-1])
            p += -2 * n
        else:
            names.append(asset[p:p + n].decode("latin1")[:-1])
            p += n
        p += 4  # hashes
    return names


def name_entries(asset: bytes, summary: Summary) -> tuple[dict[str, bytes], int]:
    entries, pos = {}, summary.name_offset
    for _ in range(summary.name_count):
        start = pos
        length = struct.unpack_from("<i", asset, pos)[0]
        pos += 4
        size = length if length >= 0 else -2 * length
        name = asset[pos:pos + size].decode("latin1" if length >= 0 else "utf-16-le").rstrip("\0")
        pos += size + 4
        entries[name] = asset[start:pos]
    return entries, pos


def retarget_package(asset: bytes, uexp: bytes, reference: bytes) -> tuple[bytes, bytes]:
    """Use the target's real package/world names and serialized name hashes.

    UWorld::FindWorldInPackage looks for the world's short package name. Merely
    mounting a donor umap under the target filename leaves that lookup broken.
    Preserve all name indices and rebase header/export offsets after resizing.
    """
    summary = Summary(asset)
    names = read_names(asset, summary)
    old_entries, end = name_entries(asset, summary)
    target_entries, _ = name_entries(reference, Summary(reference))
    old_path = "/Game/Map/MidgarSlum_Tutorial/Level/NavMesh/MidgarSlum_Tutorial_NavMesh"
    target_paths = [n for n in target_entries if n.startswith("/Game/") and n.endswith("_NavMesh")]
    if len(target_paths) != 1:
        raise ValueError("Unexpected target navigation package name")
    target_path = target_paths[0]
    replacement = {old_path: target_path, old_path.rsplit("/", 1)[1]: target_path.rsplit("/", 1)[1]}
    table = b"".join(target_entries[replacement[name]] if name in replacement else old_entries[name] for name in names)
    delta = len(table) - (end - summary.name_offset)
    changed = bytearray(asset[:summary.name_offset] + table + asset[end:])
    for pos, width in summary.offset_fields:
        code = "<q" if width == 8 else "<i"
        value = struct.unpack_from(code, asset, pos)[0]
        if value >= end:
            struct.pack_into(code, changed, pos, value + delta)
    updated = Summary(bytes(changed))
    for export in read_exports(bytes(changed), updated, read_names(bytes(changed), updated)):
        struct.pack_into("<q", changed, export["entry"] + 36, export["offset"] + delta)
    verify(bytes(changed), uexp)
    return bytes(changed), uexp


def original_target_package(target: str, dlc_path: Path, key: bytes) -> bytes:
    chunk = 7988 if "MidgarCity" in target else 7987
    found = None
    for suffix in ("", "_P"):
        pak_name = f"pakchunk{chunk}-Android_ASTC{suffix}.pak"
        source = open_dlc_pak(pak_name, dlc_zip=dlc_path, key=key)
        if source is None:
            continue
        try:
            prefix = source.mount.replace("../../../", "")
            name = (target + ".umap").removeprefix(prefix)
            if name in source.entries and source.entries[name]["rawsize"] and not source.entries[name]["flags"] & 2:
                found = source.read(name)
        finally:
            source.close()
    if found is None:
        raise ValueError(f"Original target package not found for {target} in {dlc_path.name}")
    return found


def read_exports(asset: bytes, summary: Summary, names: list[str]) -> list[dict]:
    imports = []
    for i in range(summary.import_count):
        p = summary.import_offset + i * 28
        imports.append(names[struct.unpack_from("<i", asset, p + 20)[0]])  # ObjectName
    exports = []
    for i in range(summary.export_count):
        p = summary.export_offset + i * 104
        class_index = struct.unpack_from("<i", asset, p)[0]
        name_index, number = struct.unpack_from("<ii", asset, p + 16)
        name = names[name_index] + (f"_{number - 1}" if number else "")
        size, offset = struct.unpack_from("<qq", asset, p + 28)
        exports.append({"entry": p, "class": imports[-class_index - 1] if class_index < 0 else "",
                        "name": name, "size": size, "offset": offset})
    return exports


def replace_floats(data: bytes, mapping: dict[float, float]) -> tuple[bytes, int]:
    out, count = bytearray(data), 0
    for old, new in mapping.items():
        needle, value = struct.pack("<f", old), struct.pack("<f", new)
        start = 0
        while (i := out.find(needle, start)) >= 0:
            out[i:i + 4] = value
            count += 1
            start = i + 4
    return bytes(out), count


def patch_brush_model(data: bytes) -> bytes:
    radius_old = math.sqrt(2 * OLD_HALF ** 2 + HALF_Z ** 2)
    radius_new = math.sqrt(2 * NEW_HALF ** 2 + HALF_Z ** 2)
    out, count = replace_floats(data, {OLD_HALF: NEW_HALF, -OLD_HALF: -NEW_HALF})
    # 8 corner points, 6 node planes / surface bases and the box extent hold +-87,500 in X/Y.
    if count < 16:
        raise ValueError(f"Brush model: expected the +-{OLD_HALF} box, found {count} values")
    old_radius = struct.pack("<f", radius_old)
    if out.count(old_radius) != 1:
        raise ValueError("Brush model: sphere radius not found exactly once")
    return out.replace(old_radius, struct.pack("<f", radius_new))


def patch_body_setup(data: bytes) -> bytes:
    # Only the tagged AggGeom (convex vertices + ElemBox) defines the volume bounds without a brush;
    # the cooked PhysX blob that follows is collision data and stays untouched.
    cooked = data.find(b"NXS")
    if cooked < 0:
        raise ValueError("BodySetup: cooked convex data not found")
    head, count = replace_floats(data[:cooked], {OLD_HALF: NEW_HALF, -OLD_HALF: -NEW_HALF})
    if count != 8 * 2 + 4:
        raise ValueError(f"BodySetup: expected 8 vertices and ElemBox, found {count} values")
    return head + data[cooked:]


def patch_brush_component(data: bytes) -> bytes:
    old, new = struct.pack("<3f", *OLD_LOCATION), struct.pack("<3f", *NEW_LOCATION)
    if data.count(old) != 1:
        raise ValueError("BrushComponent: RelativeLocation not found exactly once")
    return data.replace(old, new)


def empty_chunk(data: bytes) -> bytes:
    # Tagged properties (NavigationDataName, None), object GUID flag, NavMeshVersion, then the
    # int64 size of the recast data counted from its own offset (URecastNavMeshDataChunk::Serialize).
    size_pos = data.find(b"\x3b" + b"\x00" * 7) + 8 + 4 + 4
    size = struct.unpack_from("<q", data, size_pos)[0]
    if size_pos + size != len(data):
        raise ValueError("Navmesh chunk: unexpected layout")
    return data[:size_pos] + struct.pack("<qi", 8 + 4, EMPTY_CHUNK_TILES)


def patch_navigation_config(data: bytes, names: list[str]) -> bytes:
    """The donor is baked-only; permit the runtime generation requested by S4."""
    reader = Reader(data, names)
    patched = bytearray(data)
    changed = 0
    while True:
        start = reader.p
        tag = read_tag(reader)
        if tag is None:
            break
        if tag["name"] == "bStrictlyStatic":
            if tag["type"] != "BoolProperty" or not tag["bool"]:
                raise ValueError("Unexpected donor navigation mode")
            patched[start + 24] = 0
            changed += 1
        reader.read(tag["size"])
    props = read_properties(Reader(bytes(patched), names))
    if changed != 1 or props["bStrictlyStatic"] or not props["bAutoSpawnMissingNavData"]:
        raise ValueError("Dynamic navigation config did not round-trip")
    return bytes(patched)


def build_package(asset: bytes, uexp: bytes, keep_chunks: frozenset[str] = frozenset()) -> tuple[bytes, bytes]:
    summary = Summary(asset)
    names = read_names(asset, summary)
    exports = read_exports(asset, summary, names)
    header = summary.total_header_size
    if len(asset) != header or struct.unpack_from("<I", uexp, len(uexp) - 4)[0] != PACKAGE_TAG:
        raise ValueError("Unexpected split package layout")
    patched_kinds = {}
    kept_names = set()
    payloads = []
    for export in sorted(exports, key=lambda e: e["offset"]):
        data = uexp[export["offset"] - header:export["offset"] - header + export["size"]]
        kind = export["class"]
        if kind == "RecastNavMeshDataChunk":
            chunk_name = read_properties(Reader(data, names)).get("NavigationDataName")
            if chunk_name in keep_chunks:
                kept_names.add(chunk_name)
            else:
                data = empty_chunk(data)
        elif kind == "Model" and export["size"] > 1000:
            data = patch_brush_model(data)
        elif kind == "BodySetup":
            data = patch_body_setup(data)
        elif kind == "BrushComponent":
            data = patch_brush_component(data)
        elif kind == "NavigationSystemModuleConfig":
            data = patch_navigation_config(data, names)
        else:
            payloads.append((export, data))
            continue
        patched_kinds[kind] = patched_kinds.get(kind, 0) + 1
        payloads.append((export, data))
    if patched_kinds != {"RecastNavMeshDataChunk": 3, "Model": 1, "BodySetup": 1,
                         "BrushComponent": 1, "NavigationSystemModuleConfig": 1}:
        raise ValueError(f"Unexpected exports patched: {patched_kinds}")
    if kept_names != set(keep_chunks):
        raise ValueError(f"Expected to keep chunks {sorted(keep_chunks)}, kept {sorted(kept_names)}")
    new_asset = bytearray(asset)
    new_uexp = bytearray()
    for export, data in payloads:
        struct.pack_into("<qq", new_asset, export["entry"] + 28, len(data), header + len(new_uexp))
        new_uexp += data
    old_bulk = summary.bulk_data_start
    if old_bulk != header + len(uexp) - 4:
        raise ValueError(f"Unexpected BulkDataStartOffset {old_bulk}")
    struct.pack_into("<q", new_asset, summary.bulk_data_start_pos, header + len(new_uexp))
    new_uexp += struct.pack("<I", PACKAGE_TAG)
    return bytes(new_asset), bytes(new_uexp)


def verify(asset: bytes, uexp: bytes) -> None:
    summary = Summary(asset)
    exports = read_exports(asset, summary, read_names(asset, summary))
    end = summary.total_header_size
    for export in sorted(exports, key=lambda e: e["offset"]):
        if export["offset"] != end:
            raise ValueError("Export data not contiguous")
        end += export["size"]
    if end + 4 != summary.total_header_size + len(uexp) or summary.bulk_data_start != end:
        raise ValueError("Package size mismatch")


def build_navmesh_pak(
    xapk_path: Path | None = None,
    dlc_path: Path | None = None,
    out_path: Path = OUT,
) -> Path:
    xapk = xapk_path or find_xapk()
    dlc = dlc_path or find_dlc_zip()
    key = get_keys(xapk).pak_key
    source = open_dlc_pak(SOURCE_PAK_NAME, dlc_zip=dlc, key=key)
    if source is None:
        raise FileNotFoundError(f"{SOURCE_PAK_NAME} not found inside {dlc.name}")
    try:
        src_asset, src_uexp = source.read(SOURCE + ".umap"), source.read(SOURCE + ".uexp")
    finally:
        source.close()
    files = {}
    sizes = []
    for target in TARGETS:
        keep = SLUM_KEEP_CHUNKS if "MidgarSlum" in target else frozenset()
        asset, uexp = build_package(src_asset, src_uexp, keep_chunks=keep)
        verify(asset, uexp)
        ref = original_target_package(target, dlc_path=dlc, key=key)
        renamed_asset, renamed_uexp = retarget_package(asset, uexp, ref)
        files[target + ".umap"] = renamed_asset
        files[target + ".uexp"] = renamed_uexp
        sizes.append(f"{target.rsplit('/', 1)[-1]}={len(renamed_uexp)}B")
    build_unencrypted_pak_v9("../../../", files, out_path)
    with Pak(out_path) as check:
        if set(check.entries) != set(files) or any(check.read(n) != d for n, d in files.items()):
            raise ValueError("Pak round-trip mismatch")
    print(f"[build_navmesh_pak] Wrote {out_path.name} ({out_path.stat().st_size:,} B): bounds +-{NEW_HALF:.0f} at "
          f"{NEW_LOCATION}, {', '.join(sizes)}")
    return out_path


def main() -> int:
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--xapk", type=Path, default=None)
    parser.add_argument("--dlc", type=Path, default=None)
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args()
    build_navmesh_pak(xapk_path=args.xapk, dlc_path=args.dlc, out_path=args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
