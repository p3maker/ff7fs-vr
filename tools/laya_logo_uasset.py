"""Build native UE 4.25 PF_B8G8R8A8 UTexture2D assets for the animated red Laya HUD mark.

Uses `T_EffectTransitionFlashWave2` (a single-mip `PF_B8G8R8A8` `TEXTUREGROUP_UI` `NeverStream`
UTexture2D inside the user's own v1.0.28 XAPK) as a clean binary container template, renames
the package to same-length authorial names, updates the 9 dimension/size fields, and writes
analytical SDF anti-aliased 128x128 BGRA pixels.

Logo mark geometry derived from:
  https://github.com/NandhaKishorM/laya/blob/main/assets/logo-mark.svg (Apache License 2.0)
Recolored crimson red for the discrete rotating bottom-right active-Laya HUD badge.
"""
from __future__ import annotations

import math
import struct

TEMPLATE_BASE = "Game/Content/2dAsset/Effect/Texture/Battle/EffectTransitionFlash/T_EffectTransitionFlashWave2"
TEMPLATE_NAME = b"T_EffectTransitionFlashWave2"  # 28 bytes

MARK_NAME = b"T_Ff7fsLayaMarkRed0000000001"  # 28 bytes (exact length match)
GLOW_NAME = b"T_Ff7fsLayaGlowRed0000000001"  # 28 bytes (exact length match)

OUT_DIR = "Game/Content/2dAsset/Effect/Texture/Battle/EffectTransitionFlash/"

# Exact SVG geometry from NandhaKishorM/laya/assets/logo-mark.svg (viewBox 0 0 64 64)
_ARC_X1, _ARC_Y1 = 22.141, 13.458
_ARC_X2, _ARC_Y2 = 42.500, 50.187
_ARC_R = 21.0
_MX, _MY = (_ARC_X1 + _ARC_X2) / 2.0, (_ARC_Y1 + _ARC_Y2) / 2.0
_DX, _DY = (_ARC_X2 - _ARC_X1) / 2.0, (_ARC_Y2 - _ARC_Y1) / 2.0
_D = math.hypot(_DX, _DY)
_H = math.sqrt(max(0.0, _ARC_R * _ARC_R - _D * _D))
_CA = (_MX + _H * (-_DY / _D), _MY + _H * (_DX / _D))
_CB = (_MX - _H * (-_DY / _D), _MY - _H * (_DX / _D))
_ARC_CX, _ARC_CY = _CA if math.hypot(_CA[0] - 32.0, _CA[1] - 32.0) < math.hypot(_CB[0] - 32.0, _CB[1] - 32.0) else _CB
_ARC_A1 = math.atan2(_ARC_Y1 - _ARC_CY, _ARC_X1 - _ARC_CX)
_ARC_A2 = math.atan2(_ARC_Y2 - _ARC_CY, _ARC_X2 - _ARC_CX)
_ARC_SWEEP = (_ARC_A1 - _ARC_A2) % (2.0 * math.pi)

_CIRCLES = (
    (48.213, 42.609, 2.782, 0.977),
    (49.456, 33.958, 2.527, 0.939),
    (46.696, 26.535, 2.291, 0.893),
    (41.336, 21.918, 2.067, 0.839),
    (35.242, 20.694, 1.852, 0.780),
    (30.173, 22.422, 1.642, 0.716),
    (27.294, 25.889, 1.438, 0.648),
    (26.902, 29.558, 1.239, 0.576),
    (28.430, 32.075, 1.043, 0.500),
    (30.702, 32.690, 0.850, 0.420),
    (32.000, 32.000, 2.350, 1.000),
)


def _dist_to_arc(px: float, py: float) -> float:
    ang = math.atan2(py - _ARC_CY, px - _ARC_CX)
    delta = (_ARC_A1 - ang) % (2.0 * math.pi)
    if delta <= _ARC_SWEEP:
        d_curve = abs(math.hypot(px - _ARC_CX, py - _ARC_CY) - _ARC_R)
    else:
        d_curve = min(math.hypot(px - _ARC_X1, py - _ARC_Y1), math.hypot(px - _ARC_X2, py - _ARC_Y2))
    return d_curve - 2.5


def render_laya_mark_bgra(size: int = 128) -> bytes:
    """Render 128x128 anti-aliased tintable white Laya mark in UE4 PF_B8G8R8A8 (BGRA) byte order.

    Rendered in neutral white so UMG SetColorAndOpacity can smoothly transition between
    cool gray (idle spinning) and vibrant crimson red (active neural decision pulse).
    """
    aa = 64.0 / size
    buf = bytearray(size * size * 4)
    for y in range(size):
        py = (y + 0.5) * 64.0 / size
        row = y * size * 4
        for x in range(size):
            px = (x + 0.5) * 64.0 / size
            da = _dist_to_arc(px, py)
            alpha = max(0.0, min(1.0, 0.5 - da / (aa * 1.15)))
            for cx, cy, cr, op in _CIRCLES:
                dc = math.hypot(px - cx, py - cy) - cr
                cov = max(0.0, min(1.0, 0.5 - dc / (aa * 1.15))) * op
                if cov > 0.0:
                    alpha = cov + alpha * (1.0 - cov)
            if alpha > 0.0:
                r_norm = min(1.0, math.hypot(px - 32.0, py - 32.0) / 26.0)
                lum = int(round(255 * (1.0 - r_norm) + 232 * r_norm))
                aa_b = int(round(max(0.0, min(1.0, alpha)) * 255))
                idx = row + x * 4
                buf[idx] = lum
                buf[idx + 1] = lum
                buf[idx + 2] = lum
                buf[idx + 3] = aa_b
    return bytes(buf)


def render_laya_glow_bgra(size: int = 128) -> bytes:
    """Render 128x128 soft tintable white radial aura in UE4 PF_B8G8R8A8 (BGRA) byte order."""
    buf = bytearray(size * size * 4)
    for y in range(size):
        ny = (y + 0.5) / size * 2.0 - 1.0
        row = y * size * 4
        for x in range(size):
            nx = (x + 0.5) / size * 2.0 - 1.0
            r = math.hypot(nx, ny)
            if r < 1.0:
                falloff = math.exp(-3.2 * r * r) * max(0.0, 1.0 - r * r)
                aa_b = int(round(min(1.0, falloff * 0.85) * 255))
                idx = row + x * 4
                buf[idx] = 255     # B
                buf[idx + 1] = 255 # G
                buf[idx + 2] = 255 # R
                buf[idx + 3] = aa_b
    return bytes(buf)


def _clone_bgra_uasset(
    tmpl_ua: bytes,
    tmpl_ue: bytes,
    new_name: bytes,
    width: int,
    height: int,
    bgra_pixels: bytes,
) -> tuple[bytes, bytes]:
    assert len(new_name) == len(TEMPLATE_NAME), "Asset name must preserve exact byte length"
    assert len(bgra_pixels) == width * height * 4

    pf_off = tmpl_ue.find(b"PF_B8G8R8A8\x00")
    assert pf_off > 16, "Template is not PF_B8G8R8A8"
    old_w, old_h, _ns = struct.unpack_from("<iii", tmpl_ue, pf_off - 16)
    first_mip, num_mips = struct.unpack_from("<ii", tmpl_ue, pf_off + 12)
    assert first_mip == 0 and num_mips == 1, f"Expected single-mip template, got {num_mips}"

    mip_hdr = pf_off + 20
    _cooked, _flags, old_elem, old_disk, _bulk_off = struct.unpack_from("<iIiiq", tmpl_ue, mip_hdr)
    assert old_elem == old_disk == old_w * old_h * 4
    data_start = mip_hdr + 24
    data_end = data_start + old_disk
    mw, mh = struct.unpack_from("<ii", tmpl_ue, data_end)
    assert (mw, mh) == (old_w, old_h)

    ue_prefix = bytearray(tmpl_ue[:data_start])
    ue_suffix = bytearray(tmpl_ue[data_end:])

    old_pair = struct.pack("<ii", old_w, old_h)
    new_pair = struct.pack("<ii", width, height)
    pair_pos = ue_prefix.find(old_pair, 0, pf_off - 16)
    assert pair_pos != -1, "ImportedSize IntPoint not found"
    ue_prefix[pair_pos:pair_pos + 8] = new_pair

    struct.pack_into("<ii", ue_prefix, pf_off - 16, width, height)
    new_nbytes = len(bgra_pixels)
    struct.pack_into("<iiq", ue_prefix, mip_hdr + 8, new_nbytes, new_nbytes, len(tmpl_ua) + data_start)
    struct.pack_into("<ii", ue_suffix, 0, width, height)

    new_ue = bytes(ue_prefix) + bgra_pixels + bytes(ue_suffix)

    assert tmpl_ua.count(TEMPLATE_NAME) == 2
    ua = bytearray(tmpl_ua.replace(TEMPLATE_NAME, new_name))

    old_ue_m4 = struct.pack("<I", len(tmpl_ue) - 4)
    new_ue_m4 = struct.pack("<I", len(new_ue) - 4)
    idx_serial = ua.find(old_ue_m4)
    assert idx_serial != -1 and ua.count(old_ue_m4) == 1
    ua[idx_serial:idx_serial + 4] = new_ue_m4

    old_tot_m4 = struct.pack("<I", len(tmpl_ua) + len(tmpl_ue) - 4)
    new_tot_m4 = struct.pack("<I", len(ua) + len(new_ue) - 4)
    idx_total = ua.find(old_tot_m4)
    assert idx_total != -1 and ua.count(old_tot_m4) == 1
    ua[idx_total:idx_total + 4] = new_tot_m4

    return bytes(ua), new_ue


def build_laya_logo_uassets(obb_pak) -> dict[str, bytes]:
    """Return pak entry dict for both native UE4.25 red Laya UTexture2D assets."""
    tmpl_ua = obb_pak.read(TEMPLATE_BASE + ".uasset")
    tmpl_ue = obb_pak.read(TEMPLATE_BASE + ".uexp")

    mark_ua, mark_ue = _clone_bgra_uasset(
        tmpl_ua, tmpl_ue, MARK_NAME, 128, 128, render_laya_mark_bgra(128)
    )
    glow_ua, glow_ue = _clone_bgra_uasset(
        tmpl_ua, tmpl_ue, GLOW_NAME, 128, 128, render_laya_glow_bgra(128)
    )
    m_str = MARK_NAME.decode("ascii")
    g_str = GLOW_NAME.decode("ascii")
    return {
        f"{OUT_DIR}{m_str}.uasset": mark_ua,
        f"{OUT_DIR}{m_str}.uexp": mark_ue,
        f"{OUT_DIR}{g_str}.uasset": glow_ua,
        f"{OUT_DIR}{g_str}.uexp": glow_ue,
    }
