"""Open pakchunk0 directly inside the v1.0.28 XAPK (from game/ff7fs-1.0.28-dlc.zip) without extracting 1.2 GB.

The OBB (`assets/main.obb.png`) is stored uncompressed inside `obbassets.apk`,
which is stored uncompressed inside the XAPK zip, and the OBB zip stores
`pakchunk0-Android_ASTC.pak` uncompressed. This exposes that byte range as a
seekable window and obtains the Pak AES key in memory via `bootstrap.extract_keys`.
"""
from __future__ import annotations

import io
import struct
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bootstrap.extract_keys import find_dlc_zip, find_xapk, get_keys  # noqa: E402
from mods.paks.pak_v9 import Pak  # noqa: E402

OBB_NAME = "assets/main.obb.png"
OBB_APK = "obbassets.apk"


class SubFile(io.RawIOBase):
    """Seekable byte-range view into an open binary file."""

    def __init__(self, f, offset: int, size: int, close_parent: bool = False):
        self.f = f
        self.offset = offset
        self.size = size
        self.pos = 0
        self._close_parent = close_parent

    def seekable(self) -> bool:
        return True

    def readable(self) -> bool:
        return True

    def seek(self, pos: int, whence: int = 0) -> int:
        if whence == 0:
            self.pos = pos
        elif whence == 1:
            self.pos += pos
        elif whence == 2:
            self.pos = self.size + pos
        else:
            raise ValueError(f"Invalid whence: {whence}")
        return self.pos

    def tell(self) -> int:
        return self.pos

    def read(self, n: int = -1) -> bytes:
        if n < 0:
            n = self.size - self.pos
        n = max(0, min(n, self.size - self.pos))
        self.f.seek(self.offset + self.pos)
        data = self.f.read(n)
        self.pos += len(data)
        return data

    def close(self) -> None:
        if self._close_parent and self.f:
            self.f.close()
        super().close()


def _stored_member(f, base: int, size: int, name: str) -> tuple[int, int]:
    """Return (absolute_offset, file_size) of a ZIP_STORED member in [base, base+size)."""
    with zipfile.ZipFile(SubFile(f, base, size), "r") as z:
        info = z.getinfo(name)
        if info.compress_type != zipfile.ZIP_STORED:
            raise ValueError(f"Expected uncompressed (ZIP_STORED) member: {name}")
        f.seek(base + info.header_offset)
        header = f.read(30)
        name_len, extra_len = struct.unpack_from("<HH", header, 26)
        return base + info.header_offset + 30 + name_len + extra_len, info.file_size


def open_obb_pak(package: str | Path | None = None, key: bytes | None = None) -> Pak:
    """Open pakchunk0 directly inside the v1.0.28 XAPK without extracting to disk."""
    path = Path(package) if package is not None else find_xapk()
    if key is None:
        key = get_keys(path).pak_key

    f = path.open("rb")
    try:
        total = path.stat().st_size
        base, size = 0, total
        with zipfile.ZipFile(path, "r") as outer:
            if OBB_APK in outer.namelist():
                base, size = _stored_member(f, 0, total, OBB_APK)
        base, size = _stored_member(f, base, size, OBB_NAME)
        with zipfile.ZipFile(SubFile(f, base, size), "r") as obb_zip:
            pak_name = next(n for n in obb_zip.namelist() if n.endswith(".pak"))
        offset, length = _stored_member(f, base, size, pak_name)
        window = SubFile(f, offset, length, close_parent=True)
        pak = Pak(window, key=key, name=f"{path.name}!{pak_name}")
        pak._owns_stream = True
        return pak
    except Exception:
        f.close()
        raise


def open_dlc_pak(
    pak_filename: str,
    dlc_zip: str | Path | None = None,
    key: bytes | None = None,
) -> Pak | None:
    """Open a named DLC .pak directly from game/ff7fs-1.0.28-dlc.zip without disk extraction.

    Uses a zero-copy SubFile window when ZIP_STORED, or an in-memory BytesIO when ZIP_DEFLATED.
    `dlc_zip` may also be a folder laid out as the archive (see extract_keys.find_dlc_zip).
    Returns None if `pak_filename` is not present inside the DLC archive.
    """
    zpath = Path(dlc_zip) if dlc_zip is not None else find_dlc_zip()
    if key is None:
        key = get_keys().pak_key

    if zpath.is_dir():
        found = sorted(zpath.rglob(pak_filename))
        if not found:
            return None
        return Pak(found[0], key=key, name=f"{zpath.name}/{pak_filename}")

    with zipfile.ZipFile(zpath, "r") as z:
        member = next((n for n in z.namelist() if n.endswith("/" + pak_filename) or n == pak_filename), None)
        if member is None:
            return None
        info = z.getinfo(member)
        if info.compress_type == zipfile.ZIP_STORED:
            f = zpath.open("rb")
            try:
                f.seek(info.header_offset)
                hdr = f.read(30)
                name_len, extra_len = struct.unpack_from("<HH", hdr, 26)
                data_off = info.header_offset + 30 + name_len + extra_len
                window = SubFile(f, data_off, info.file_size, close_parent=True)
                pak = Pak(window, key=key, name=f"{zpath.name}!{pak_filename}")
                pak._owns_stream = True
                return pak
            except Exception:
                f.close()
                raise
        raw = z.read(member)
    buf = io.BytesIO(raw)
    pak = Pak(buf, key=key, name=f"{zpath.name}!{pak_filename}")
    pak._owns_stream = True
    return pak

