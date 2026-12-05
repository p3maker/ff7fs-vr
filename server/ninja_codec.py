"""Ninja binary transport codec for FF7: The First Soldier (v1.0.25/1.0.28).

Ported directly from the game's native libUE4.so transport layer:
  - SetSharedToken (0x035dac04): SHA-256 hex digest of (sharedSecurityKey + nativeSessionId)
  - Frame Encode/Decode (0x035db15c / 0x035db5a4): 24-byte scrambled header + ciphertext + 32-byte MAC trailer
  - Trailer MAC (0x035db884 / 0x035dbd30): 2-pass SHA-256 with 0x5c/0x36 pads + word-wise rotation
  - Cipher 0x021d4314 (AES-128-CBC): PRNG-derived IV & masked length prefix + 0xFF padding
"""

import hashlib
import os
import struct
from typing import Tuple

try:
    from Crypto.Cipher import AES as _PyCryptoAES
except ImportError:
    _PyCryptoAES = None

try:
    from cryptography.hazmat.primitives.ciphers import Cipher as _HazmatCipher, algorithms as _HazmatAlg, modes as _HazmatModes
except ImportError:
    _HazmatCipher = None

NINJA_MAGIC = 0xABBAABBA
NINJA_VERSION = 0x00000112

CIPHER_AES = 0x021D4314
CIPHER_NAMES = {
    0x021D4314: "AES-128-CBC",
    0x048A4DFE: "Blowfish",
    0x052E3A67: "Camellia/SEED",
    0x07FEDCA9: "CAST-128",
    0x0951FAD3: "IDEA",
    0x0A325482: "Twofish",
    0x0B46B571: "MISTY1",
    0x01E6AC1B: "SEED/Aria",
    0x08A723AB: "Serpent",
    0x03478CAF: "MARS",
}


def _u32(v: int) -> int:
    return v & 0xFFFFFFFF


def _bswap32(v: int) -> int:
    v &= 0xFFFFFFFF
    return (
        ((v & 0x000000FF) << 24)
        | ((v & 0x0000FF00) << 8)
        | ((v & 0x00FF0000) >> 8)
        | ((v & 0xFF000000) >> 24)
    )


def _ror32(v: int, n: int) -> int:
    v &= 0xFFFFFFFF
    n &= 31
    if n == 0:
        return v
    return ((v >> n) | (v << (32 - n))) & 0xFFFFFFFF


def _rol32(v: int, n: int) -> int:
    v &= 0xFFFFFFFF
    n &= 31
    if n == 0:
        return v
    return ((v << n) | (v >> (32 - n))) & 0xFFFFFFFF


class MT19937:
    """Exact port of Ninja's MT19937 (0x035ec8a4 / 0x035eca38)."""

    def __init__(self, seed: int = 0):
        self.mt = [0] * 624
        self.index = 624
        self.reseed(seed)

    def reseed(self, seed: int) -> None:
        mt = self.mt
        mt[0] = _u32(seed)
        for i in range(1, 624):
            prev = mt[i - 1]
            mt[i] = _u32(0x6C078965 * (prev ^ (prev >> 30)) + i)
        self.index = 624

    def _twist(self) -> None:
        mt = self.mt
        for i in range(624):
            y = (mt[i] & 0x80000000) | (mt[(i + 1) % 624] & 0x7FFFFFFF)
            mt[i] = mt[(i + 397) % 624] ^ (y >> 1) ^ (0x9908B0DF if (y & 1) else 0)
        self.index = 0

    def next(self) -> int:
        if self.index >= 624:
            self._twist()
        y = self.mt[self.index]
        self.index += 1
        y ^= (y >> 11)
        y ^= ((y << 7) & 0x9D2C5680)
        y ^= ((y << 15) & 0xEFC60000)
        y ^= (y >> 18)
        return _u32(y)


class XorShift128:
    """Exact port of Ninja's XorShift128 (0x035ecb80 / 0x035ecc20)."""

    def __init__(self, seed: int = 0):
        self.x = 0
        self.y = 0
        self.z = 0
        self.w = 0
        self.reseed(seed)

    def reseed(self, seed: int) -> None:
        s = _u32(seed)
        x = _u32((s ^ (s >> 30)) * 0x6C078965)
        y = _u32((x ^ (x >> 30)) * 0x6C078965 + 1)
        z = _u32((y ^ (y >> 30)) * 0x6C078965 + 2)
        w = _u32((z ^ (z >> 30)) * 0x6C078965 + 3)
        self.x, self.y, self.z, self.w = x, y, z, w

    def next(self) -> int:
        t = _u32(self.x ^ _u32(self.x << 11))
        self.x, self.y, self.z = self.y, self.z, self.w
        self.w = _u32(t ^ (t >> 8) ^ self.w ^ (self.w >> 19))
        return self.w


def _make_cipher_prng(cipher_id: int, cipher_seed: int):
    # base_ctor (0x035dc260): table @ 0x01c95248 = [0x014df018 (XorShift128), 0x026abc36 (MT19937)]
    if ((cipher_seed + cipher_id) & 1) == 0:
        return XorShift128(cipher_seed)
    return MT19937(cipher_seed)


def derive_shared_token(shared_security_key: str, native_session_id: str) -> str:
    """Port of StCryptLibrary::SetSharedToken (0x035dac04).

    Client calls StCryptLibrary.SetSharedToken(json.sharedSecurityKey .. json.nativeSessionId).
    Returns 64-character lowercase hex SHA-256 string.
    """
    raw = (shared_security_key + native_session_id).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


_openssl = None


def _openssl_lib():
    """Last-resort AES backend: the OpenSSL libcrypto that ships with CPython (e.g. CPython for Android,
    where pycryptodome/cryptography have no prebuilt wheels). Loaded only when neither package exists."""
    global _openssl
    if _openssl is None:
        import ctypes
        import ctypes.util
        names = ["libcrypto_python.so", ctypes.util.find_library("crypto"), "libcrypto.so.3", "libcrypto.so"]
        for name in filter(None, names):
            try:
                lib = ctypes.CDLL(name)
                break
            except OSError:
                continue
        else:
            raise RuntimeError("Install pycryptodome or cryptography for AES-128-CBC")
        vp, cp, ip = ctypes.c_void_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_int)
        lib.EVP_CIPHER_CTX_new.restype = vp
        lib.EVP_aes_128_cbc.restype = vp
        lib.EVP_CIPHER_CTX_free.argtypes = [vp]
        lib.EVP_CIPHER_CTX_set_padding.argtypes = [vp, ctypes.c_int]
        lib.EVP_CipherInit_ex.argtypes = [vp, vp, vp, cp, cp, ctypes.c_int]
        lib.EVP_CipherUpdate.argtypes = [vp, cp, ip, cp, ctypes.c_int]
        lib.EVP_CipherFinal_ex.argtypes = [vp, cp, ip]
        _openssl = lib
    return _openssl


def _openssl_aes_cbc(key16: bytes, iv16: bytes, data: bytes, encrypt: bool) -> bytes:
    import ctypes
    lib = _openssl_lib()
    if len(key16) != 16 or len(iv16) != 16 or len(data) % 16:
        raise ValueError("AES-128-CBC needs a 16-byte key/IV and whole 16-byte blocks")
    ctx = lib.EVP_CIPHER_CTX_new()
    try:
        out = ctypes.create_string_buffer(len(data) + 16)
        n, m = ctypes.c_int(0), ctypes.c_int(0)
        ok = (lib.EVP_CipherInit_ex(ctx, lib.EVP_aes_128_cbc(), None, bytes(key16), bytes(iv16), int(encrypt)) == 1
              and lib.EVP_CIPHER_CTX_set_padding(ctx, 0) == 1
              and lib.EVP_CipherUpdate(ctx, out, ctypes.byref(n), bytes(data), len(data)) == 1
              and lib.EVP_CipherFinal_ex(ctx, ctypes.cast(ctypes.byref(out, n.value), ctypes.c_char_p),
                                         ctypes.byref(m)) == 1)
        if not ok:
            raise ValueError("OpenSSL AES-128-CBC failed")
        return out.raw[: n.value + m.value]
    finally:
        lib.EVP_CIPHER_CTX_free(ctx)


def _aes_cbc_encrypt(key16: bytes, iv16: bytes, data: bytes) -> bytes:
    if _PyCryptoAES is not None:
        return _PyCryptoAES.new(key16, _PyCryptoAES.MODE_CBC, iv=iv16).encrypt(data)
    if _HazmatCipher is not None:
        enc = _HazmatCipher(_HazmatAlg.AES(key16), _HazmatModes.CBC(iv16)).encryptor()
        return enc.update(data) + enc.finalize()
    return _openssl_aes_cbc(key16, iv16, data, True)


def _aes_cbc_decrypt(key16: bytes, iv16: bytes, data: bytes) -> bytes:
    if _PyCryptoAES is not None:
        return _PyCryptoAES.new(key16, _PyCryptoAES.MODE_CBC, iv=iv16).decrypt(data)
    if _HazmatCipher is not None:
        dec = _HazmatCipher(_HazmatAlg.AES(key16), _HazmatModes.CBC(iv16)).decryptor()
        return dec.update(data) + dec.finalize()
    return _openssl_aes_cbc(key16, iv16, data, False)


def compute_trailer_mac(frame_without_trailer: bytes, shared_token: str) -> bytes:
    """Port of trailer sign/verify (0x035db884 / 0x035dbaa0 / 0x035dbd30)."""
    if shared_token:
        key32 = shared_token.encode("ascii")[:32].ljust(32, b"\x00")
    else:
        key32 = b"\x00" * 32

    pad_5c = bytes(b ^ 0x5C for b in key32)
    pad_36 = bytes(b ^ 0x36 for b in key32)

    inner = hashlib.sha256(pad_5c + frame_without_trailer).digest()
    mac = hashlib.sha256(pad_36 + inner).digest()

    first_byte = frame_without_trailer[0]
    r = first_byte & 0x1F
    words = struct.unpack(">8I", mac)
    if (first_byte & 1) == 0:
        rot_words = [_ror32(w, r) for w in words]
    else:
        rot_words = [_rol32(w, r) for w in words]
    return struct.pack(">8I", *rot_words)


def _encode_header(cipher_id: int, cipher_seed: int, salt: int = None) -> bytes:
    """Port of 24-byte header packing in 0x035db15c (little-endian host -> big-endian wire)."""
    mask = MT19937(cipher_seed).next()
    u1 = _bswap32(cipher_seed)
    u2 = _bswap32(cipher_id)
    u3 = _bswap32(mask)

    if salt is None:
        # Ensure (salt & 31) != 0 so ARM64 shift-by-32 edge cases can never occur
        salt = struct.unpack("<I", os.urandom(4))[0]
        if (salt & 0x1F) == 0:
            salt |= 1
    u4 = _u32(salt)

    s = u4 & 0x1F
    magic_wire = _bswap32(NINJA_MAGIC)
    ver_wire = _bswap32(NINJA_VERSION)

    ver_enc = _rol32(ver_wire ^ u4, s)
    magic_enc = _ror32(magic_wire ^ u4, s)

    b0 = u3 & 0xFF
    b1 = (u3 >> 8) & 0xFF
    b2 = (u3 >> 16) & 0xFF
    b3 = (u3 >> 24) & 0xFF

    hdr = bytearray(24)
    hdr[0] = u4 & 0xFF
    hdr[6] = (u4 >> 8) & 0xFF
    hdr[12] = (u4 >> 16) & 0xFF
    hdr[18] = (u4 >> 24) & 0xFF

    hdr[1] = ver_enc & 0xFF
    hdr[7] = (ver_enc >> 8) & 0xFF
    hdr[13] = (ver_enc >> 16) & 0xFF
    hdr[19] = (ver_enc >> 24) & 0xFF

    hdr[5] = magic_enc & 0xFF
    hdr[11] = (magic_enc >> 8) & 0xFF
    hdr[17] = (magic_enc >> 16) & 0xFF
    hdr[23] = (magic_enc >> 24) & 0xFF

    hdr[8] = (~b0) & 0xFF
    hdr[14] = (~b1) & 0xFF
    hdr[2] = (~b2) & 0xFF
    hdr[20] = (~b3) & 0xFF

    hdr[3] = b0 ^ (u2 & 0xFF)
    hdr[9] = b1 ^ ((u2 >> 8) & 0xFF)
    hdr[15] = b2 ^ ((u2 >> 16) & 0xFF)
    hdr[21] = b3 ^ ((u2 >> 24) & 0xFF)

    hdr[4] = b3 ^ (u1 & 0xFF)
    hdr[10] = b2 ^ ((u1 >> 8) & 0xFF)
    hdr[16] = b1 ^ ((u1 >> 16) & 0xFF)
    hdr[22] = b0 ^ ((u1 >> 24) & 0xFF)
    return bytes(hdr)


def parse_header(frame: bytes) -> dict:
    """Parse and validate Ninja 24-byte header (0x035db358 / 0x035db5a4)."""
    if len(frame) < 0x38:
        raise ValueError(f"Frame too short: {len(frame)}B (min 56B)")

    u4 = frame[0] | (frame[6] << 8) | (frame[12] << 16) | (frame[18] << 24)
    s = u4 & 0x1F

    magic_enc = frame[5] | (frame[11] << 8) | (frame[17] << 16) | (frame[23] << 24)
    magic = _bswap32(u4 ^ _rol32(magic_enc, s))

    ver_enc = frame[1] | (frame[7] << 8) | (frame[13] << 16) | (frame[19] << 24)
    version = _bswap32(u4 ^ _ror32(ver_enc, s))

    u2 = (
        ((frame[8] ^ frame[3] ^ 0xFF) & 0xFF)
        | (((frame[14] ^ frame[9] ^ 0xFF) & 0xFF) << 8)
        | (((frame[2] ^ frame[15] ^ 0xFF) & 0xFF) << 16)
        | (((frame[20] ^ frame[21] ^ 0xFF) & 0xFF) << 24)
    )
    cipher_id = _bswap32(u2)

    u1 = (
        ((frame[20] ^ frame[4] ^ 0xFF) & 0xFF)
        | (((frame[2] ^ frame[10] ^ 0xFF) & 0xFF) << 8)
        | (((frame[14] ^ frame[16] ^ 0xFF) & 0xFF) << 16)
        | (((frame[8] ^ frame[22] ^ 0xFF) & 0xFF) << 24)
    )
    cipher_seed = _bswap32(u1)

    return {
        "magic": magic,
        "magic_ok": magic == NINJA_MAGIC,
        "version": version,
        "version_ok": version == NINJA_VERSION,
        "cipher_id": cipher_id,
        "cipher_name": CIPHER_NAMES.get(cipher_id, f"unknown_{cipher_id:#010x}"),
        "cipher_seed": cipher_seed,
        "salt": u4,
    }


def _aes_inner_encrypt(plaintext: bytes, shared_token: str, cipher_seed: int) -> bytes:
    """Port of 0x021d4314 Encrypt (0x035dc608)."""
    prng = _make_cipher_prng(CIPHER_AES, cipher_seed)
    prng.reseed(cipher_seed)
    skip = (prng.next() & 0xF) + 1
    for _ in range(skip):
        prng.next()

    iv = struct.pack("<4I", prng.next(), prng.next(), prng.next(), prng.next())
    len_mask = prng.next()
    len_hdr = struct.pack(">I", len(plaintext) ^ len_mask)

    padded_len = (len(plaintext) + 15) & ~15
    if padded_len == 0:
        padded_len = 16
    pad_n = padded_len - len(plaintext)
    padded = plaintext + (b"\xFF" * pad_n)

    key16 = shared_token.encode("ascii")[:16].ljust(16, b"\x00")
    ct = _aes_cbc_encrypt(key16, iv, padded)
    return len_hdr + ct


def _aes_inner_decrypt(inner: bytes, shared_token: str, cipher_seed: int) -> bytes:
    """Port of 0x021d4314 Decrypt (0x035dc824)."""
    if len(inner) < 20 or ((len(inner) - 4) & 0xF) != 0:
        raise ValueError(f"Invalid AES inner length: {len(inner)}")

    prng = _make_cipher_prng(CIPHER_AES, cipher_seed)
    prng.reseed(cipher_seed)
    skip = (prng.next() & 0xF) + 1
    for _ in range(skip):
        prng.next()

    iv = struct.pack("<4I", prng.next(), prng.next(), prng.next(), prng.next())
    len_mask = prng.next()
    plain_len = struct.unpack(">I", inner[:4])[0] ^ len_mask

    key16 = shared_token.encode("ascii")[:16].ljust(16, b"\x00")
    padded = _aes_cbc_decrypt(key16, iv, inner[4:])
    if plain_len > len(padded):
        raise ValueError(f"Decoded length {plain_len} exceeds ciphertext buffer {len(padded)}")
    return padded[:plain_len]


def ninja_encrypt(plaintext: bytes, shared_token: str, cipher_seed: int = None, salt: int = None) -> bytes:
    """Encrypt plaintext bytes into a full Ninja binary frame using AES-128-CBC (0x021d4314)."""
    if not plaintext:
        raise ValueError("Ninja cannot encrypt empty plaintext")
    if cipher_seed is None:
        cipher_seed = struct.unpack("<I", os.urandom(4))[0]
    cipher_seed = _u32(cipher_seed)

    inner = _aes_inner_encrypt(plaintext, shared_token, cipher_seed)
    hdr = _encode_header(CIPHER_AES, cipher_seed, salt=salt)
    body = hdr + inner
    mac = compute_trailer_mac(body, shared_token)
    return body + mac


def ninja_verify_and_decrypt(frame: bytes, shared_token: str) -> Tuple[dict, bytes]:
    """Validate Ninja header + trailer MAC; decrypt inner payload if cipher is supported.

    Returns (meta_dict, plaintext_or_None).
    """
    meta = parse_header(frame)
    if not meta["magic_ok"]:
        raise ValueError(f"Bad Ninja magic: {meta['magic']:#010x}")
    if not meta["version_ok"]:
        raise ValueError(f"Bad Ninja version: {meta['version']:#010x}")

    expected_mac = compute_trailer_mac(frame[:-32], shared_token)
    actual_mac = frame[-32:]
    meta["mac_ok"] = (expected_mac == actual_mac)

    inner = frame[24:-32]
    if meta["cipher_id"] == CIPHER_AES:
        pt = _aes_inner_decrypt(inner, shared_token, meta["cipher_seed"])
        return meta, pt
    return meta, None


if __name__ == "__main__":
    # Self-test with both XorShift128 (even seed+id) and MT19937 (odd seed+id)
    # and both even/odd salt[0] (trailer rotation directions) and multiple payload lengths.
    tok = derive_shared_token("dGVzdF9zZWN1cml0eV9rZXk=", "session_100001")
    assert len(tok) == 64 and tok == tok.lower(), f"Bad token: {tok}"
    for seed in (0x12345678, 0x12345679, 0x00000001, 0xFFFFFFFF):
        for salt in (0x10203042, 0x10203043, 0xABCDEF05, 0xABCDEF06):
            for msg in (b"\x81\xa4test\x01", b"A" * 16, b"B" * 17, b"C" * 31, b"D" * 32, b"E" * 255):
                frame = ninja_encrypt(msg, tok, cipher_seed=seed, salt=salt)
                meta, dec = ninja_verify_and_decrypt(frame, tok)
                assert meta["magic_ok"] and meta["version_ok"] and meta["mac_ok"], f"Meta failed: {meta}"
                assert dec == msg, f"Mismatch for seed={seed:#x} salt={salt:#x} len={len(msg)}"
    print(f"ALL NINJA SELF-TESTS PASSED! (token={tok[:16]}...)")
