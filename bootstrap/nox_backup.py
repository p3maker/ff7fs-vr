"""Convert a NoxPlayer backup of the user's own FF7FS v1.0.28 install into game/ff7fs-1.0.28-dlc.zip.

A NoxPlayer backup (`.npbk`) is an uncompressed 7z archive holding the Nox VM's data disk as a sparse
VMDK. That disk carries the Android `/data` partition (ext4), where the installed game lives:

    /app/com.square_enix.android_googleplay.ff7fsww-*/base.apk, split_config.arm64_v8a.apk,
                                                      split_obbassets.apk
    /data/com.square_enix.android_googleplay.ff7fsww/files/PersistentDownloadDir/   (35 DLC paks)

Only those files are copied: the three splits become `ff7fs-1.0.28.xapk` (official member names) and
the DLC folder is copied as is, giving the same `ff7fs-1.0.28-dlc.zip` the rest of the build expects.
`NoxBackup` gives the same files without the archive (the Quest prep app writes the XAPK and copies the
DLC straight into the game's folder, saving the 4 GB archive on the headset).
Nothing else in the backup is read (account data, other apps, Nox's own files). The backup itself is
opened read-only. Pure Python: no 7-Zip, no disk mounting.

The Nox instance must be 64-bit (Android 9 in Nox), because the game must be installed as arm64-v8a.

Usage:
    python bootstrap/nox_backup.py                       # first *.npbk / *.vmdk in game/
    python bootstrap/nox_backup.py "game/My backup.npbk" [--out game/ff7fs-1.0.28-dlc.zip]
"""
from __future__ import annotations

import argparse
import shutil
import struct
import sys
import zipfile
from pathlib import Path
from typing import Callable, Iterator

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "com.square_enix.android_googleplay.ff7fsww"
XAPK_MEMBER = "ff7fs-1.0.28.xapk"
DLC_DIR = "PersistentDownloadDir"
EXPECTED_PAKS = 35
BACKUP_PATTERNS = ("*.npbk", "*.vmdk")

# Installed split name -> (name inside the v1.0.28 XAPK, size, CRC-32 of the official v1.0.28 file)
SPLITS = {
    "base.apk": (f"{PACKAGE}.apk", 7_583_304, 0x9BD464A6),
    "split_config.arm64_v8a.apk": ("config.arm64_v8a.apk", 149_394_195, 0x55B50CAF),
    "split_obbassets.apk": ("obbassets.apk", 1_154_900_382, 0x72C7A9B6),
}

SECTOR = 512
CHUNK_BLOCKS = 1024  # 4 MiB reads with 4 KiB ext4 blocks
FIXED_DATE = (2022, 1, 1, 0, 0, 0)  # deterministic zip timestamps


class BackupError(RuntimeError):
    """The backup cannot be converted; the message tells the user why."""


# --------------------------------------------------------------------------- sparse VMDK

class SparseVmdk:
    """Read-only view of a hosted sparse VMDK ("KDMV") that starts at `base` inside `f`."""

    def __init__(self, f, base: int):
        self.f, self.base = f, base
        f.seek(base)
        h = f.read(SECTOR)
        if h[:4] != b"KDMV":
            raise BackupError("Not a sparse VMDK.")
        (_ver, _flags, capacity, grain, _desc_off, _desc_sz, gte_per_gt,
         _rgd, gd, _overhead) = struct.unpack_from("<IIQQQQIQQQ", h, 4)
        compress = struct.unpack_from("<H", h, 77)[0]
        if compress != 0 or gd in (0, 0xFFFFFFFFFFFFFFFF):
            raise BackupError("Compressed (stream-optimized) VMDK disks are not supported.")
        self.grain_bytes = grain * SECTOR
        self.gte_per_gt = gte_per_gt
        self.size = capacity * SECTOR
        n_gt = (capacity // grain + gte_per_gt - 1) // gte_per_gt
        f.seek(base + gd * SECTOR)
        self.gd = struct.unpack(f"<{n_gt}I", f.read(4 * n_gt))
        self._gt_cache: dict[int, tuple[int, ...] | None] = {}

    @staticmethod
    def looks_valid(h: bytes) -> bool:
        if len(h) < 80 or h[:4] != b"KDMV":
            return False
        ver, _flags, capacity, grain = struct.unpack_from("<IIQQ", h, 4)
        gte_per_gt = struct.unpack_from("<I", h, 44)[0]
        return ver in (1, 2, 3) and capacity > 0 and grain >= 8 and grain & (grain - 1) == 0 and gte_per_gt > 0

    def _gt(self, i: int):
        if i not in self._gt_cache:
            off = self.gd[i] if i < len(self.gd) else 0
            if off == 0:
                self._gt_cache[i] = None
            else:
                self.f.seek(self.base + off * SECTOR)
                self._gt_cache[i] = struct.unpack(f"<{self.gte_per_gt}I", self.f.read(4 * self.gte_per_gt))
        return self._gt_cache[i]

    def read(self, pos: int, n: int) -> bytes:
        out = bytearray()
        while n > 0:
            g, within = divmod(pos, self.grain_bytes)
            take = min(n, self.grain_bytes - within)
            gt = self._gt(g // self.gte_per_gt)
            sec = gt[g % self.gte_per_gt] if gt else 0
            if sec <= 1:  # unallocated or zeroed grain
                out += bytes(take)
            else:
                self.f.seek(self.base + sec * SECTOR + within)
                out += self.f.read(take)
            pos += take
            n -= take
        return bytes(out)


# --------------------------------------------------------------------------- ext4 (read-only)

class Ext4:
    """Just enough ext4 to walk directories and stream extent-mapped files."""

    def __init__(self, dev: SparseVmdk, offset: int):
        self.dev, self.offset = dev, offset
        sb = dev.read(offset + 1024, 1024)
        if struct.unpack_from("<H", sb, 0x38)[0] != 0xEF53:
            raise BackupError("No ext4 file system at this offset.")
        self.bs = 1024 << struct.unpack_from("<I", sb, 0x18)[0]
        self.first_data_block = struct.unpack_from("<I", sb, 0x14)[0]
        self.inodes_per_group = struct.unpack_from("<I", sb, 0x28)[0]
        self.inode_size = struct.unpack_from("<H", sb, 0x58)[0]
        incompat = struct.unpack_from("<I", sb, 0x60)[0]
        if incompat & 0x10:  # meta_bg moves group descriptors around
            raise BackupError("ext4 meta_bg layout is not supported.")
        self.desc_size = (struct.unpack_from("<H", sb, 0xFE)[0] or 32) if incompat & 0x80 else 32

    def _blocks(self, block: int, count: int = 1) -> bytes:
        return self.dev.read(self.offset + block * self.bs, count * self.bs)

    def _inode(self, ino: int) -> bytes:
        group, index = divmod(ino - 1, self.inodes_per_group)
        desc_pos = self.offset + (self.first_data_block + 1) * self.bs + group * self.desc_size
        d = self.dev.read(desc_pos, self.desc_size)
        table = struct.unpack_from("<I", d, 8)[0]
        if self.desc_size >= 64:
            table |= struct.unpack_from("<I", d, 0x28)[0] << 32
        return self.dev.read(self.offset + table * self.bs + index * self.inode_size, self.inode_size)

    def _extents(self, node: bytes) -> Iterator[tuple[int, int, int, bool]]:
        magic, entries, _max, depth = struct.unpack_from("<HHHH", node, 0)
        if magic != 0xF30A:
            raise BackupError("Unsupported ext4 file mapping (only extents are supported).")
        for i in range(entries):
            e = node[12 + 12 * i: 24 + 12 * i]
            if depth == 0:
                logical, length, hi, lo = struct.unpack("<IHHI", e)
                unwritten = length > 32768
                yield logical, (hi << 32) | lo, length - 32768 if unwritten else length, unwritten
            else:
                _logical, lo, hi, _unused = struct.unpack("<IIHH", e)
                yield from self._extents(self._blocks((hi << 32) | lo))

    def size_of(self, ino: int) -> int:
        i = self._inode(ino)
        return struct.unpack_from("<I", i, 4)[0] | (struct.unpack_from("<I", i, 0x6C)[0] << 32)

    def stream(self, ino: int) -> Iterator[bytes]:
        """Yield the file's bytes in order (holes and unwritten extents read as zeros)."""
        i = self._inode(ino)
        size = struct.unpack_from("<I", i, 4)[0] | (struct.unpack_from("<I", i, 0x6C)[0] << 32)
        flags = struct.unpack_from("<I", i, 0x20)[0]
        if flags & 0x10000000:  # inline data
            yield i[0x28:0x28 + 60][:size]
            return
        if not flags & 0x80000:
            raise BackupError("Unsupported ext4 file mapping (only extents are supported).")
        pos = 0
        for logical, physical, length, unwritten in sorted(self._extents(i[0x28:0x28 + 60])):
            start = logical * self.bs
            if start >= size:
                break
            while pos < start:  # hole
                n = min(start - pos, CHUNK_BLOCKS * self.bs)
                yield bytes(n)
                pos += n
            for k in range(0, length, CHUNK_BLOCKS):
                if pos >= size:
                    return
                count = min(CHUNK_BLOCKS, length - k)
                data = bytes(count * self.bs) if unwritten else self._blocks(physical + k, count)
                data = data[: size - pos]
                yield data
                pos += len(data)
        while pos < size:  # trailing hole
            n = min(size - pos, CHUNK_BLOCKS * self.bs)
            yield bytes(n)
            pos += n

    def listdir(self, ino: int) -> list[tuple[str, int, bool]]:
        data = b"".join(self.stream(ino))
        pos, entries = 0, []
        while pos + 8 <= len(data):
            child, rec_len, name_len, ftype = struct.unpack_from("<IHBB", data, pos)
            if rec_len < 8:
                break
            if child and name_len:
                name = data[pos + 8: pos + 8 + name_len].decode("utf-8", "replace")
                if name not in (".", ".."):
                    entries.append((name, child, ftype == 2))
            pos += rec_len
        return entries

    def lookup(self, path: str) -> int | None:
        ino = 2
        for part in [p for p in path.split("/") if p]:
            match = next((c for n, c, _ in self.listdir(ino) if n == part), None)
            if match is None:
                return None
            ino = match
        return ino

    def walk_files(self, ino: int, prefix: str = "") -> Iterator[tuple[str, int]]:
        for name, child, is_dir in sorted(self.listdir(ino)):
            if is_dir:
                yield from self.walk_files(child, f"{prefix}{name}/")
            else:
                yield f"{prefix}{name}", child


# --------------------------------------------------------------------------- locating the game

def _find_vmdk_bases(f) -> list[int]:
    """Offsets of sparse VMDK disks: a bare .vmdk, or ones stored uncompressed inside a 7z (.npbk)."""
    head = f.read(64 * 1024 * 1024)
    bases, pos = [], head.find(b"KDMV")
    while pos != -1:
        if SparseVmdk.looks_valid(head[pos:pos + 80]):
            bases.append(pos)
        pos = head.find(b"KDMV", pos + 4)
    if not bases:
        if head[:6] == b"7z\xbc\xaf\x27\x1c":
            raise BackupError(
                "This NoxPlayer backup is compressed, so it cannot be read directly. Open it with 7-Zip, "
                "extract its '*-disk2.vmdk' file and use that file in place of the backup "
                "(in game/ on the PC, in the FF7FS folder on the headset)."
            )
        raise BackupError("No NoxPlayer virtual disk (sparse VMDK) found in this file.")
    return bases


def _partition_offsets(disk: SparseVmdk) -> list[int]:
    mbr = disk.read(0, SECTOR)
    offsets = [0]
    if mbr[510:512] == b"\x55\xaa":
        for i in range(4):
            entry = mbr[446 + 16 * i: 462 + 16 * i]
            ptype, (start, count) = entry[4], struct.unpack_from("<II", entry, 8)
            if ptype == 0xEE:  # protective MBR: read the GPT
                gpt = disk.read(SECTOR, SECTOR)
                if gpt[:8] == b"EFI PART":
                    lba, n, esz = struct.unpack_from("<QII", gpt, 72)
                    table = disk.read(lba * SECTOR, n * esz)
                    for k in range(n):
                        first = struct.unpack_from("<Q", table, k * esz + 32)[0]
                        if first:
                            offsets.append(first * SECTOR)
            elif ptype and count:
                offsets.append(start * SECTOR)
    return offsets


def _open_game_fs(f) -> tuple[Ext4, str]:
    """Find the ext4 /data partition that holds the installed game; return it and the app folder."""
    for base in _find_vmdk_bases(f):
        disk = SparseVmdk(f, base)
        for offset in _partition_offsets(disk):
            try:
                fs = Ext4(disk, offset)
                app = fs.lookup("/app")
            except BackupError:
                continue
            if app is None:
                continue
            names = [n for n, _, is_dir in fs.listdir(app) if is_dir and n.startswith(PACKAGE + "-")]
            if names:
                return fs, f"/app/{names[0]}"
    raise BackupError(f"FF7FS ({PACKAGE}) is not installed in this NoxPlayer backup.")


# --------------------------------------------------------------------------- conversion

def find_backup(game_dir: Path) -> Path | None:
    for pattern in BACKUP_PATTERNS:
        found = sorted(game_dir.glob(pattern))
        if found:
            return found[0]
    return None


class NoxBackup:
    """The game inside a NoxPlayer backup, opened read-only and checked (64-bit build, 3 splits, DLC).

        with NoxBackup(path) as nb:
            nb.write_xapk(out)          # the three splits as ff7fs-1.0.28.xapk, CRC-checked
            nb.copy_dlc(folder)         # folder/PersistentDownloadDir/..., resumable
    """

    def __init__(self, backup: Path):
        self.path = Path(backup)
        self._f = self.path.open("rb")
        try:
            self.fs, app_dir = _open_game_fs(self._f)
            app = self.fs.lookup(app_dir)
            self.installed = {n: c for n, c, is_dir in self.fs.listdir(app) if not is_dir}
            if "split_config.arm64_v8a.apk" not in self.installed:
                other = sorted(n for n in self.installed if n.startswith("split_config.") and "arm" in n)
                raise BackupError(
                    "The game in this backup is not the 64-bit (arm64-v8a) build"
                    + (f" (found {', '.join(other)})" if other else "")
                    + ". Back up a 64-bit NoxPlayer instance (Android 9) instead."
                )
            missing = [n for n in SPLITS if n not in self.installed]
            if missing:
                raise BackupError(f"The installed game is incomplete; missing {', '.join(missing)}.")
            dlc = self.fs.lookup(f"/data/{PACKAGE}/files/{DLC_DIR}")
            if dlc is None:
                raise BackupError(
                    "The DLC was never downloaded in this backup (no PersistentDownloadDir). "
                    "The 35 DLC paks are required."
                )
            self.dlc_files = list(self.fs.walk_files(dlc))
            paks = [rel for rel, _ in self.dlc_files if rel.lower().endswith(".pak")]
            if len(paks) != EXPECTED_PAKS:
                raise BackupError(f"Expected {EXPECTED_PAKS} DLC paks in the backup, found {len(paks)}.")
        except BaseException:
            self._f.close()
            raise

    def __enter__(self) -> "NoxBackup":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        self._f.close()

    @property
    def dlc_bytes(self) -> int:
        return sum(self.fs.size_of(c) for _, c in self.dlc_files)

    @staticmethod
    def splits_bytes() -> int:
        return sum(s for _, s, _ in SPLITS.values())

    def _write_member(self, ino: int, z: zipfile.ZipFile, name: str) -> zipfile.ZipInfo:
        info = zipfile.ZipInfo(name, date_time=FIXED_DATE)
        info.compress_type = zipfile.ZIP_STORED
        with z.open(info, "w", force_zip64=True) as w:
            for chunk in self.fs.stream(ino):
                w.write(chunk)
        return info

    def write_xapk(self, out: Path) -> Path:
        """The three installed splits -> out (ff7fs-1.0.28.xapk, official member names), each checked
        against the official v1.0.28 file. Written through out.part, so out is always complete."""
        out = Path(out)
        out.parent.mkdir(parents=True, exist_ok=True)
        part = out.with_name(out.name + ".part")
        try:
            with zipfile.ZipFile(part, "w", zipfile.ZIP_STORED, allowZip64=True) as xz:
                for installed_name, (member, size, crc) in SPLITS.items():
                    print(f"[nox_backup]   {installed_name} -> {member}", flush=True)
                    info = self._write_member(self.installed[installed_name], xz, member)
                    if info.file_size != size or info.CRC != crc:
                        raise BackupError(
                            f"{installed_name} is not the official v1.0.28 file "
                            f"({info.file_size:,} B, CRC {info.CRC:08x}; expected {size:,} B, CRC {crc:08x})."
                        )
            part.replace(out)
        finally:
            part.unlink(missing_ok=True)
        return out

    def write_dlc(self, z: zipfile.ZipFile) -> None:
        """PersistentDownloadDir/ into an open archive, under the same names as in the game archive."""
        for rel, ino in self.dlc_files:
            self._write_member(ino, z, f"{DLC_DIR}/{rel}")

    def copy_dlc(self, folder: Path, progress: Callable[[int, int], None] | None = None) -> dict:
        """PersistentDownloadDir/ into folder/PersistentDownloadDir/, the layout of the game archive.
        Files already there with the same size are kept, so an interrupted copy resumes."""
        top = Path(folder) / DLC_DIR
        total, done, kept = self.dlc_bytes, 0, 0
        for rel, ino in self.dlc_files:
            size = self.fs.size_of(ino)
            target = top / rel
            if target.is_file() and target.stat().st_size == size:
                kept += 1
                done += size
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            part = target.with_name(target.name + ".part")
            with part.open("wb") as w:
                for chunk in self.fs.stream(ino):
                    w.write(chunk)
                    done += len(chunk)
                    if progress is not None:
                        progress(done, total)
            part.replace(target)
        return {"files": len(self.dlc_files), "kept": kept, "bytes": total}


def convert_nox_backup(backup: Path, out_zip: Path) -> Path:
    """Build out_zip (35 DLC paks + ff7fs-1.0.28.xapk) from a NoxPlayer backup. Returns out_zip."""
    backup, out_zip = Path(backup), Path(out_zip)
    print(f"[nox_backup] Reading NoxPlayer backup {backup.name} (read-only)...", flush=True)
    with NoxBackup(backup) as nb:
        need = nb.dlc_bytes + 2 * nb.splits_bytes()
        out_zip.parent.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(out_zip.parent).free
        if free < need + 512 * 1024 * 1024:
            raise BackupError(f"Not enough free disk space in {out_zip.parent}: need ~{need / 2**30:.1f} GiB.")

        tmp_xapk = out_zip.with_name(out_zip.name + ".xapk.part")
        tmp_zip = out_zip.with_name(out_zip.name + ".part")
        try:
            # 1. The three installed splits -> ff7fs-1.0.28.xapk
            nb.write_xapk(tmp_xapk)
            # 2. DLC folder + the XAPK -> the single game archive
            with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_STORED, allowZip64=True) as z:
                nb.write_dlc(z)
                paks = sum(1 for rel, _ in nb.dlc_files if rel.lower().endswith(".pak"))
                print(f"[nox_backup]   {len(nb.dlc_files)} files from {DLC_DIR} ({paks} paks)", flush=True)
                z.write(tmp_xapk, XAPK_MEMBER, compress_type=zipfile.ZIP_STORED)
            tmp_zip.replace(out_zip)
        finally:
            tmp_xapk.unlink(missing_ok=True)
            tmp_zip.unlink(missing_ok=True)
    print(f"[nox_backup] Wrote {out_zip.name}. The backup is no longer needed and can be deleted.", flush=True)
    return out_zip


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("backup", nargs="?", type=Path, help="NoxPlayer .npbk (or extracted .vmdk); default: first in game/")
    ap.add_argument("--out", type=Path, default=ROOT / "game" / "ff7fs-1.0.28-dlc.zip")
    ap.add_argument("--force", action="store_true", help="overwrite an existing output archive")
    args = ap.parse_args()
    backup = args.backup or find_backup(ROOT / "game")
    if backup is None or not backup.is_file():
        print("No NoxPlayer backup (*.npbk or *.vmdk) found in game/.", file=sys.stderr)
        return 2
    if args.out.exists() and not args.force:
        print(f"{args.out} already exists (use --force to overwrite).", file=sys.stderr)
        return 2
    try:
        convert_nox_backup(backup, args.out)
    except BackupError as e:
        print(f"[nox_backup] {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
