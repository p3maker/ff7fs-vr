"""Dump every UE4.25 DataTable (DT_*.uasset/.uexp) from the game paks to JSON.

Paks are applied in mount priority (pakchunk0 first, then the DLC chunks installed on the
device), so a DLC table replaces the base one exactly like in game. By default pakchunk0 comes
from ff7fs-1.0.28.xapk and the 1.0.28 _P chunks are included. Output:
    work/masters_json_1028/<TableName>.json   -> {"row_struct": ..., "rows": {RowName: {...}}}
    work/masters_json_1028/Text_<LANG>.json   -> localized TextMaster rows
(1.0.25: --base "" --out work/masters_json)

Cooked 4.25 packages use tagged properties, so every value carries its byte size: values of
unknown native structs are kept as hex instead of aborting the table.
"""
import argparse
import json
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bootstrap.extract_keys import find_dlc_zip, find_xapk, get_keys  # noqa: E402
from mods.paks.nested_pak import open_dlc_pak, open_obb_pak  # noqa: E402

OUT_DIR = ROOT / "build" / "data" / "masters_json"
PAK_ORDER = [
    "pakchunk0-Android_ASTC.pak",
    "pakchunk6999-Android_ASTC.pak",
    *[f"pakchunk{n}-Android_ASTC.pak" for n in range(7987, 8000)],
    "pakchunk9968-Android_ASTC.pak",
    "pakchunk9975-Android_ASTC.pak",
    "pakchunk9995-Android_ASTC.pak",
    "pakchunk9998-Android_ASTC.pak",
]
# 1.0.28 patch chunks (higher mount priority); only mountable by the 1.0.28 binary, so they are
# read only together with --base ff7fs-1.0.28.xapk
PATCH_PAKS_1028 = [f"pakchunk{n}-Android_ASTC_P.pak" for n in (6999, 7986, 7987, 7988, 7989, 7990, 7991, 7993, 7996,
                                                              7998, 9968, 9970, 9975, 9988, 9992, 9995, 9997, 9998)]


class Reader:
    def __init__(self, data: bytes, names: list):
        self.d = data
        self.p = 0
        self.names = names

    def read(self, n):
        b = self.d[self.p:self.p + n]
        if len(b) != n:
            raise EOFError
        self.p += n
        return b

    def i32(self):
        return struct.unpack("<i", self.read(4))[0]

    def u32(self):
        return struct.unpack("<I", self.read(4))[0]

    def i64(self):
        return struct.unpack("<q", self.read(8))[0]

    def f32(self):
        return round(struct.unpack("<f", self.read(4))[0], 6)

    def u8(self):
        return self.read(1)[0]

    def fname(self):
        idx, num = struct.unpack("<ii", self.read(8))
        name = self.names[idx]
        return name if num == 0 else f"{name}_{num - 1}"

    def fstring(self):
        n = self.i32()
        if n == 0:
            return ""
        if n < 0:
            return self.read(-n * 2).decode("utf-16-le", "replace").rstrip("\0")
        return self.read(n).decode("utf-8", "replace").rstrip("\0")

    def guid(self):
        return self.read(16).hex()


def parse_summary(asset: bytes):
    r = Reader(asset, [])
    assert r.u32() == 0x9E2A83C1
    legacy = r.i32()
    if legacy != -4:
        r.i32()
    r.i32(), r.i32()
    for _ in range(r.i32()):
        r.read(20)
    r.i32()  # TotalHeaderSize
    r.fstring()
    r.u32()
    name_count, name_offset = r.i32(), r.i32()
    names = []
    r.p = name_offset
    for _ in range(name_count):
        names.append(r.fstring())
        r.read(4)  # non-case / case preserving hashes
    return names


NATIVE_STRUCT_SIZES = {
    "Vector": 12, "Vector2D": 8, "Rotator": 12, "Quat": 16, "Color": 4, "LinearColor": 16,
    "Guid": 16, "DateTime": 8, "Timespan": 8, "IntPoint": 8, "IntVector": 12, "Vector4": 16,
    "Box": 25, "Box2D": 17, "FrameNumber": 4,
}


def read_text(r: Reader):
    r.u32()
    history = struct.unpack("<b", r.read(1))[0]
    if history == -1:
        return r.fstring() if r.i32() else ""
    if history == 0:
        ns, key, src = r.fstring(), r.fstring(), r.fstring()
        return {"ns": ns, "key": key, "src": src}
    if history == 11:
        return {"table": r.fname(), "key": r.fstring()}
    raise ValueError(f"text history {history}")


def read_struct_value(r: Reader, struct_name: str, end: int):
    if struct_name in NATIVE_STRUCT_SIZES:
        raw = r.read(NATIVE_STRUCT_SIZES[struct_name])
        if struct_name in ("Vector", "Rotator", "Vector2D", "Quat", "LinearColor", "Vector4"):
            return list(struct.unpack("<%df" % (len(raw) // 4), raw))
        if struct_name == "Color":
            return list(raw)
        return raw.hex()
    if struct_name in ("SoftObjectPath", "SoftClassPath", "StringAssetReference"):
        return {"path": r.fname(), "sub": r.fstring()}
    if struct_name == "GameplayTagContainer":
        return [r.fname() for _ in range(r.i32())]
    return read_properties(r, end)


def read_value(r: Reader, ptype: str, size: int, tag: dict):
    end = r.p + size
    if ptype == "IntProperty":
        return r.i32()
    if ptype in ("UInt32Property",):
        return r.u32()
    if ptype in ("Int64Property", "UInt64Property"):
        return r.i64()
    if ptype == "Int16Property":
        return struct.unpack("<h", r.read(2))[0]
    if ptype == "Int8Property":
        return struct.unpack("<b", r.read(1))[0]
    if ptype == "FloatProperty":
        return r.f32()
    if ptype == "DoubleProperty":
        return struct.unpack("<d", r.read(8))[0]
    if ptype == "BoolProperty":
        return bool(tag.get("bool"))
    if ptype == "ByteProperty":
        return r.u8() if size == 1 else r.fname()
    if ptype in ("EnumProperty", "NameProperty"):
        return r.fname()
    if ptype == "StrProperty":
        return r.fstring()
    if ptype == "TextProperty":
        return read_text(r)
    if ptype in ("ObjectProperty", "ClassProperty", "WeakObjectProperty", "InterfaceProperty"):
        return r.i32()
    if ptype in ("SoftObjectProperty", "SoftClassProperty"):
        return {"path": r.fname(), "sub": r.fstring()}
    if ptype == "StructProperty":
        return read_struct_value(r, tag["struct"], end)
    if ptype in ("ArrayProperty", "SetProperty"):
        if ptype == "SetProperty":
            for _ in range(r.i32()):
                pass
        count = r.i32()
        inner = tag["inner"]
        if inner == "StructProperty":
            inner_tag = read_tag(r)
            return [read_struct_value(r, inner_tag["struct"], end) for _ in range(count)]
        if inner == "ByteProperty":
            elem = (end - r.p) // count if count else 1
            return [r.u8() if elem == 1 else r.fname() for _ in range(count)]
        return [read_value(r, inner, 0, {}) for _ in range(count)]
    raise ValueError(f"unsupported {ptype}")


def read_tag(r: Reader):
    name = r.fname()
    if name == "None":
        return None
    tag = {"name": name, "type": r.fname(), "size": r.i32(), "index": r.i32()}
    t = tag["type"]
    if t == "StructProperty":
        tag["struct"] = r.fname()
        r.guid()
    elif t == "BoolProperty":
        tag["bool"] = r.u8()
    elif t in ("ByteProperty", "EnumProperty"):
        tag["enum"] = r.fname()
    elif t in ("ArrayProperty", "SetProperty"):
        tag["inner"] = r.fname()
    elif t == "MapProperty":
        tag["inner"], tag["value"] = r.fname(), r.fname()
    if r.u8():
        r.guid()
    return tag


def read_properties(r: Reader, end: int = None):
    out = {}
    while True:
        tag = read_tag(r)
        if tag is None:
            return out
        start = r.p
        try:
            value = read_value(r, tag["type"], tag["size"], tag)
            if tag["type"] != "BoolProperty" and r.p != start + tag["size"]:
                raise ValueError("size mismatch")
        except Exception:
            r.p = start
            value = {"raw": r.read(tag["size"]).hex()}
        key = tag["name"] if tag["index"] == 0 else f"{tag['name']}[{tag['index']}]"
        out[key] = value


def parse_datatable(asset: bytes, uexp: bytes):
    names = parse_summary(asset)
    r = Reader(uexp, names)
    header = read_properties(r)
    r.i32()  # object guid flag
    rows = {}
    for _ in range(r.i32()):
        row_name = r.fname()
        rows[row_name] = read_properties(r)
    return {"row_struct": header.get("RowStruct"), "rows": rows}


def dump_all_masters(
    xapk_path: Path | None = None,
    dlc_path: Path | None = None,
    out_dir: Path = OUT_DIR,
    verbose: bool = True,
) -> int:
    xapk = xapk_path or find_xapk()
    dlc = dlc_path or find_dlc_zip()
    key = get_keys(xapk).pak_key
    opened = []
    tables = {}
    try:
        for pak_name in PAK_ORDER + PATCH_PAKS_1028:
            if pak_name.startswith("pakchunk0-"):
                pak = open_obb_pak(xapk, key=key)
            else:
                pak = open_dlc_pak(pak_name, dlc_zip=dlc, key=key)
                if pak is None:
                    continue
            opened.append(pak)
            prefix = pak.mount.replace("../../../", "")
            for name in pak.entries:
                full = prefix + name
                if "/DT_" in full and full.endswith(".uasset"):
                    base = full[: -len(".uasset")]
                    tables[base] = (pak, name[: -len(".uasset")])
        out_dir.mkdir(parents=True, exist_ok=True)
        ok = 0
        for base, (pak, entry) in sorted(tables.items()):
            table = base.rsplit("/DT_", 1)[1]
            if "/Localize/" in base:
                table = f"{table}_{base.split('/Localize/')[1].split('/')[0]}"
            try:
                data = parse_datatable(pak.read(entry + ".uasset"), pak.read(entry + ".uexp"))
            except Exception as exc:
                if verbose:
                    print(f"[FAIL] {table}: {exc}")
                continue
            data["source"] = f"{pak.path.name}:{entry}"
            (out_dir / f"{table}.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            ok += 1
            if verbose:
                print(f"  {table}: {len(data['rows'])} rows ({pak.path.name})")
        print(f"[dump_masters] Dumped {ok}/{len(tables)} DataTables to {out_dir}")
        return ok
    finally:
        for p in opened:
            p.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Dump UE4.25 DataTables from game/*.zip into build/data/masters_json/.")
    parser.add_argument("--xapk", type=Path, default=None)
    parser.add_argument("--dlc", type=Path, default=None)
    parser.add_argument("--out", type=Path, default=OUT_DIR)
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args()
    dump_all_masters(xapk_path=args.xapk, dlc_path=args.dlc, out_dir=args.out, verbose=not args.quiet)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
