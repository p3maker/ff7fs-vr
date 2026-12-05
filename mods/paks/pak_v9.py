"""UE 4.25 Pak v9 reader and unencrypted Pak v9 writer.

Zero cryptographic keys are stored in this module; encrypted paks accept `key`
passed in memory from `bootstrap.extract_keys`.
"""
from __future__ import annotations

import ctypes
import hashlib
import os
import struct
import zlib
from pathlib import Path
from typing import BinaryIO

try:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
except ImportError:  # CPython for Android: no cryptography wheel; OpenSSL through ctypes instead
    Cipher = None

ROOT = Path(__file__).resolve().parents[2]

_openssl = None


def _openssl_lib():
    """AES backend when `cryptography` is missing: the OpenSSL libcrypto that ships with CPython
    (libcrypto_python.so in CPython for Android)."""
    global _openssl
    if _openssl is None:
        import ctypes.util
        names = ["libcrypto_python.so", ctypes.util.find_library("crypto"), "libcrypto.so.3", "libcrypto.so",
                 "libcrypto-3-x64", "libcrypto-3"]
        for name in filter(None, names):
            try:
                lib = ctypes.CDLL(name)
                break
            except OSError:
                continue
        else:
            raise RuntimeError("AES needs the `cryptography` package or an OpenSSL libcrypto")
        vp, cp, ip = ctypes.c_void_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_int)
        for name in ("EVP_CIPHER_CTX_new", "EVP_aes_128_ecb", "EVP_aes_192_ecb", "EVP_aes_256_ecb"):
            getattr(lib, name).restype = vp
        lib.EVP_CIPHER_CTX_free.argtypes = [vp]
        lib.EVP_CIPHER_CTX_set_padding.argtypes = [vp, ctypes.c_int]
        lib.EVP_CipherInit_ex.argtypes = [vp, vp, vp, cp, cp, ctypes.c_int]
        lib.EVP_CipherUpdate.argtypes = [vp, cp, ip, cp, ctypes.c_int]
        lib.EVP_CipherFinal_ex.argtypes = [vp, cp, ip]
        _openssl = lib
    return _openssl


def _openssl_aes_ecb(data: bytes, key: bytes, encrypt: bool) -> bytes:
    lib = _openssl_lib()
    cipher = {16: lib.EVP_aes_128_ecb, 24: lib.EVP_aes_192_ecb, 32: lib.EVP_aes_256_ecb}.get(len(key))
    if cipher is None or len(data) % 16:
        raise ValueError("AES-ECB needs a 16/24/32-byte key and whole 16-byte blocks")
    ctx = lib.EVP_CIPHER_CTX_new()
    try:
        out = ctypes.create_string_buffer(len(data) + 16)
        n, m = ctypes.c_int(0), ctypes.c_int(0)
        ok = (lib.EVP_CipherInit_ex(ctx, cipher(), None, bytes(key), None, int(encrypt)) == 1
              and lib.EVP_CIPHER_CTX_set_padding(ctx, 0) == 1
              and lib.EVP_CipherUpdate(ctx, out, ctypes.byref(n), bytes(data), len(data)) == 1
              and lib.EVP_CipherFinal_ex(ctx, ctypes.cast(ctypes.byref(out, n.value), ctypes.c_char_p),
                                         ctypes.byref(m)) == 1)
        if not ok:
            raise ValueError("OpenSSL AES-ECB failed")
        return out.raw[: n.value + m.value]
    finally:
        lib.EVP_CIPHER_CTX_free(ctx)


def aes_ecb_decrypt(data: bytes, key: bytes) -> bytes:
    if Cipher is None:
        return _openssl_aes_ecb(data, key, False)
    dec = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
    return dec.update(data) + dec.finalize()


def aes_ecb_encrypt(data: bytes, key: bytes) -> bytes:
    if Cipher is None:
        return _openssl_aes_ecb(data, key, True)
    enc = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return enc.update(data) + enc.finalize()


def _find_oodle_dll() -> Path | None:
    env_dll = os.environ.get("FF7FS_OODLE_DLL")
    if env_dll:
        p = Path(env_dll)
        if p.is_file():
            return p
    candidates = [
        ROOT / "runtime" / "tools" / "oodle-data-shared.dll",
        ROOT / "runtime" / "tools" / "oo2core_9_win64.dll",
        ROOT / "runtime" / "tools" / "oo2core_8_win64.dll",
    ]
    for c in candidates:
        if c.is_file():
            return c
    return None


def _load_ooz_lib():
    """The open-source ooz decompressor (GPL-3.0) built as a shared library exporting
    `int ooz_decompress(src, src_len, dst, dst_len)`: FF7FS_OOZ_LIB, or libooz.so on the library
    path (the Quest builds it with the NDK). Byte-identical to Oodle on every block of the 1.0.28 paks."""
    names = [os.environ.get("FF7FS_OOZ_LIB"), "libooz.so"]
    for name in filter(None, names):
        try:
            lib = ctypes.CDLL(name)
        except OSError:
            continue
        lib.ooz_decompress.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t]
        lib.ooz_decompress.restype = ctypes.c_int
        return lib
    return None


class _OodleDecompressor:
    def __init__(self) -> None:
        self._dll = None
        self._ooz = None
        self._pyooz = None

    def decompress(self, data: bytes, raw_size: int) -> bytes:
        if self._ooz is not None:
            output = ctypes.create_string_buffer(raw_size + 64)  # ooz may write up to 64 bytes past the end
            n = self._ooz.ooz_decompress(data, len(data), output, raw_size)
            if n != raw_size:
                raise RuntimeError(f"ooz_decompress failed: got {n}, expected {raw_size}")
            return output.raw[:raw_size]
        if self._dll is None and self._pyooz is None:
            dll_path = _find_oodle_dll()
            if dll_path is None:
                self._ooz = _load_ooz_lib()
                if self._ooz is not None:
                    return self.decompress(data, raw_size)
            if dll_path is not None:
                dll = ctypes.CDLL(str(dll_path))
                fn = dll.OodleLZ_Decompress
                fn.argtypes = [
                    ctypes.c_void_p, ctypes.c_ssize_t,
                    ctypes.c_void_p, ctypes.c_ssize_t,
                    ctypes.c_int, ctypes.c_int, ctypes.c_int,
                    ctypes.c_void_p, ctypes.c_ssize_t,
                    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                    ctypes.c_ssize_t, ctypes.c_int,
                ]
                fn.restype = ctypes.c_ssize_t
                self._dll = dll
            else:
                try:
                    import ooz  # type: ignore
                    self._pyooz = ooz
                except ImportError as exc:
                    raise RuntimeError(
                        "Oodle decompression required, but no Oodle library was found. "
                        "Run `python bootstrap/fetch_runtime.py` or set FF7FS_OODLE_DLL."
                    ) from exc

        if self._dll is not None:
            output = ctypes.create_string_buffer(raw_size)
            n = self._dll.OodleLZ_Decompress(
                data, len(data), output, raw_size,
                1, 0, 0, None, 0, None, None, None, 0, 3,
            )
            if n != raw_size:
                raise RuntimeError(f"OodleLZ_Decompress failed: got {n}, expected {raw_size}")
            return output.raw

        out = self._pyooz.decompress(data, raw_size)
        if len(out) != raw_size:
            raise RuntimeError(f"ooz.decompress failed: got {len(out)}, expected {raw_size}")
        return out


_OODLE = _OodleDecompressor()


class Pak:
    """UE 4.25 Pak v9 reader supporting file paths or seekable stream windows."""

    def __init__(self, source: str | Path | BinaryIO, key: bytes | None = None, name: str = "<stream>"):
        self.key = key
        self._owns_stream = False
        if isinstance(source, (str, Path)):
            self.path = Path(source)
            self.f: BinaryIO = self.path.open("rb")
            self._owns_stream = True
        else:
            self.path = Path(name)
            self.f = source

        self.f.seek(-222, 2)
        footer = self.f.read(222)
        if len(footer) != 222 or footer[17:21] != bytes.fromhex("e1126f5a"):
            raise ValueError(f"Not a UE4 Pak v9 archive: {self.path}")
        version = struct.unpack_from("<I", footer, 21)[0]
        if version != 9:
            raise ValueError(f"Unsupported Pak version {version} (expected 9): {self.path}")

        offset, size = struct.unpack_from("<QQ", footer, 25)
        self.f.seek(offset)
        data = self.f.read(size)
        if footer[16]:
            if self.key is None:
                raise ValueError(f"Encrypted Pak index requires AES key: {self.path}")
            data = aes_ecb_decrypt(data, self.key)

        index_sha1 = footer[41:61]
        if not any(
            hashlib.sha1(data[: len(data) - p] if p else data).digest() == index_sha1
            for p in range(16)
        ):
            raise ValueError(f"Pak index SHA-1 mismatch (wrong key or corrupt pak): {self.path}")

        self.methods = ["None"] + [
            footer[62 + i * 32 : 94 + i * 32].split(b"\x00")[0].decode("ascii", errors="replace")
            for i in range(5)
        ]
        self.entries: dict[str, dict] = {}
        p = 0

        def read_fstring() -> str:
            nonlocal p
            n = struct.unpack_from("<i", data, p)[0]
            p += 4
            if n >= 0:
                s = data[p : p + n].rstrip(b"\x00").decode("utf-8")
                p += n
            else:
                s = data[p : p - n * 2].decode("utf-16le").rstrip("\x00")
                p -= n * 2
            return s

        self.mount = read_fstring()
        count = struct.unpack_from("<I", data, p)[0]
        p += 4
        for _ in range(count):
            entry_name = read_fstring()
            e_off, e_size, e_raw, e_method = struct.unpack_from("<QQQI", data, p)
            p += 28
            e_sha1 = data[p : p + 20].hex()
            p += 20
            blocks = []
            if e_method:
                bcount = struct.unpack_from("<I", data, p)[0]
                p += 4
                for _ in range(bcount):
                    blocks.append(struct.unpack_from("<QQ", data, p))
                    p += 16
            flags, blocksize = struct.unpack_from("<BI", data, p)
            p += 5
            self.entries[entry_name] = {
                "offset": e_off,
                "size": e_size,
                "rawsize": e_raw,
                "method": e_method,
                "flags": flags,
                "blocksize": blocksize,
                "blocks": blocks,
                "sha1": e_sha1,
            }

    def close(self) -> None:
        if self._owns_stream and self.f:
            self.f.close()

    def __enter__(self) -> "Pak":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def read(self, name: str) -> bytes:
        e = self.entries[name]
        pieces: list[bytes] = []
        stored: list[bytes] = []
        blocks = e["blocks"] or [(53, 53 + e["size"])]
        for start, end in blocks:
            size = end - start
            self.f.seek(e["offset"] + start)
            encrypted = bool(e["flags"] & 1)
            raw_block = self.f.read((size + 15) & ~15 if encrypted else size)
            stored.append(raw_block)
            b = raw_block
            if encrypted:
                if self.key is None:
                    raise ValueError(f"Encrypted Pak entry requires AES key: {name}")
                b = aes_ecb_decrypt(b, self.key)[:size]
            method = self.methods[e["method"]]
            if method == "Oodle":
                expected_len = min(e["blocksize"], e["rawsize"] - sum(len(x) for x in pieces))
                b = _OODLE.decompress(b, expected_len)
            elif method == "Zlib":
                b = zlib.decompress(b)
            elif method != "None":
                raise ValueError(f"Unsupported compression method {method!r} in {name}")
            pieces.append(b)
        result = b"".join(pieces)
        if len(result) != e["rawsize"]:
            raise ValueError(f"Entry size mismatch for {name}: {len(result)} != {e['rawsize']}")
        if hashlib.sha1(b"".join(stored)).hexdigest() != e["sha1"]:
            raise ValueError(f"Entry SHA-1 mismatch for {name}")
        return result


def write_fstring(s: str) -> bytes:
    b = s.encode("utf-8") + b"\x00"
    return struct.pack("<i", len(b)) + b


def build_unencrypted_pak_v9(mount_point: str, files: dict[str, bytes], out_path: Path) -> None:
    """Write a standard unencrypted, uncompressed UE 4.25 Pak v9 archive."""
    index_entries = []
    out_chunks = []
    cur_offset = 0

    for name in sorted(files.keys()):
        data = files[name]
        sz = len(data)
        sha1 = hashlib.sha1(data).digest()
        entry_hdr = struct.pack("<QQQI", 0, sz, sz, 0) + sha1 + struct.pack("<BI", 0, 0)
        out_chunks.append(entry_hdr)
        out_chunks.append(data)
        index_entries.append((name, cur_offset, sz, sha1))
        cur_offset += 53 + sz

    idx_parts = [write_fstring(mount_point), struct.pack("<I", len(index_entries))]
    for name, off, sz, sha1 in index_entries:
        idx_parts.append(write_fstring(name))
        idx_parts.append(struct.pack("<QQQI", off, sz, sz, 0))
        idx_parts.append(sha1)
        idx_parts.append(struct.pack("<BI", 0, 0))
    index_bytes = b"".join(idx_parts)
    index_sha1 = hashlib.sha1(index_bytes).digest()

    footer = (
        b"\x00" * 16
        + b"\x00"
        + bytes.fromhex("e1126f5a")
        + struct.pack("<IQQ", 9, cur_offset, len(index_bytes))
        + index_sha1
        + b"\x00"
        + b"\x00" * (5 * 32)
    )
    assert len(footer) == 222

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("wb") as f:
        for ch in out_chunks:
            f.write(ch)
        f.write(index_bytes)
        f.write(footer)
