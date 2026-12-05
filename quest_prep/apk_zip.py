"""Write APK zips with zipalign's alignment, in Python (zipalign does not run on the Quest).

Uncompressed entries start on a 4-byte boundary, and uncompressed native libraries (.so) on a
4096-byte page boundary (`zipalign -p 4`), so Android can map resources.arsc and the libraries
straight from the APK. The padding goes in an extra field with zipalign's own id (0xd935).
Signing (apksig) keeps the alignment; `zipalign -c -p 4` accepts the result.
"""
from __future__ import annotations

import shutil
import struct
import zipfile
from pathlib import Path

ALIGN_EXTRA_ID = 0xD935
LOCAL_HEADER = 30


def _alignment(name: str) -> int:
    return 4096 if name.endswith(".so") else 4


def _aligned_info(zf: zipfile.ZipFile, info: zipfile.ZipInfo) -> zipfile.ZipInfo:
    """Copy of info whose data starts aligned when written next in zf (stored entries only)."""
    out = zipfile.ZipInfo(info.filename, date_time=info.date_time)
    out.compress_type = info.compress_type
    out.external_attr = info.external_attr
    out.create_system = info.create_system
    if info.compress_type != zipfile.ZIP_STORED:
        return out
    align = _alignment(info.filename)
    offset = zf.fp.tell()
    name_len = len(info.filename.encode("utf-8"))
    data_at = offset + LOCAL_HEADER + name_len + 6  # with the 6-byte alignment extra field
    pad = (-data_at) % align
    out.extra = struct.pack("<HHH", ALIGN_EXTRA_ID, 2 + pad, align) + b"\x00" * pad
    return out


def write_apk(target: Path, entries: list[tuple[zipfile.ZipInfo, object]]) -> None:
    """entries: (ZipInfo with name and compress_type, bytes or a readable binary stream)."""
    with zipfile.ZipFile(target, "w", allowZip64=False) as zf:
        for info, payload in entries:
            zi = _aligned_info(zf, info)
            if isinstance(payload, (bytes, bytearray)):
                zf.writestr(zi, bytes(payload), compresslevel=9 if zi.compress_type == zipfile.ZIP_DEFLATED else None)
            else:
                with zf.open(zi, "w") as w:
                    shutil.copyfileobj(payload, w, length=1024 * 1024)


def rewrite_apk(source: Path, target: Path, excluded: set[str] = frozenset(), replaced: dict[str, bytes] | None = None,
                added_stored: dict[str, bytes] | None = None, added_deflated: dict[str, bytes] | None = None) -> None:
    """Copy an APK split without its signature, dropping/replacing members; added native libraries
    are stored (uncompressed), added assets deflated; every stored entry is aligned."""
    replaced = replaced or {}
    with zipfile.ZipFile(source) as src:
        def entries():
            for info in src.infolist():
                name = info.filename
                if name in excluded or name.startswith("META-INF/") or name.endswith("/"):
                    continue
                if name in replaced:
                    yield info, replaced[name]
                else:
                    with src.open(info) as r:
                        yield info, r
            for blobs, method in ((added_stored, zipfile.ZIP_STORED), (added_deflated, zipfile.ZIP_DEFLATED)):
                for name, blob in (blobs or {}).items():
                    zi = zipfile.ZipInfo(name, date_time=(1981, 1, 1, 1, 1, 2))
                    zi.compress_type = method
                    yield zi, blob
        write_apk(target, entries())


def check_alignment(path: Path) -> list[str]:
    """Names of stored entries whose data is not aligned (empty when the APK is aligned)."""
    bad = []
    with open(path, "rb") as f, zipfile.ZipFile(path) as zf:
        for info in zf.infolist():
            if info.compress_type != zipfile.ZIP_STORED:
                continue
            f.seek(info.header_offset)
            hdr = f.read(LOCAL_HEADER)
            name_len, extra_len = struct.unpack_from("<HH", hdr, 26)
            if (info.header_offset + LOCAL_HEADER + name_len + extra_len) % _alignment(info.filename):
                bad.append(info.filename)
    return bad
