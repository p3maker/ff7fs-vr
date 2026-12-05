"""Build build/mods/pakchunk9977_seasonart-Android_ASTC_P.pak (Season 1-4 atlases).

Client 1.0.28 only ships the FINAL SEASON (Season 5) header & sidebar button atlas
(`Game/Content/2dAsset/Localize/EN/UI/Atlas/BattlePass/Textures/T_Season` and its 4
PaperSprites). Meanwhile `CommonSeasonMenuView.lua` and `GlobalMenuView.lua` dynamically
load `BattlePass/Frame<S>/...` when the player switches to Seasons 1-4.

Build modes (no S1-S4 game textures are stored in Git):
  1. If the user placed optional older season XAPKs/paks in `game/optional/`
     (`1.0.05_SEASON1.xapk`, `1.0.13_SEASON2.xapk`, `1.0.20_SEASON3.xapk`,
      `1.0.25_SEASON4.xapk` or `pakchunk0-1025.pak`), extract the original ASTC assets.
  2. Otherwise, synthesize crisp 580x512 PF_B8G8R8A8 authorial season atlases matching
     the exact PaperSprite UV rectangles of the user's v1.0.28 `T_Season` template so
     switching Seasons 1-5 changes both the GlobalMenu Season Pass badge and the Season
     menu header banner seamlessly.
"""
from __future__ import annotations

import argparse
import struct
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bootstrap.extract_keys import find_xapk, get_keys  # noqa: E402
from mods.paks.nested_pak import open_obb_pak  # noqa: E402
from mods.paks.pak_v9 import Pak, build_unencrypted_pak_v9  # noqa: E402

ATLAS_DIR = "2dAsset/Localize/EN/UI/Atlas/BattlePass/"
SPRITE_NAMES = (
    "T_TextImageBattlePassTitle",
    "T_TextImageSeasonTitle",
    "T_ButtonGlobalMenuSeason1",
    "T_ButtonGlobalMenuSeason2",
)
OUT_PAK = ROOT / "build" / "mods" / "pakchunk9977_seasonart-Android_ASTC_P.pak"
OPTIONAL_DIR = ROOT / "game" / "optional"

OPTIONAL_PATTERNS = {
    1: ("*SEASON1*.xapk", "*1.0.05*.xapk"),
    2: ("*SEASON2*.xapk", "*1.0.13*.xapk"),
    3: ("*SEASON3*.xapk", "*1.0.20*.xapk"),
    4: ("*SEASON4*.xapk", "*1.0.25*.xapk", "*1025*.pak"),
}

# Authorial season themes matching exact UV boxes of 1.0.28 T_Season (580x512):
#   T_TextImageBattlePassTitle : (1, 1, 578, 127)
#   T_TextImageSeasonTitle     : (1, 130, 354, 105)
#   T_ButtonGlobalMenuSeason1  : (1, 237, 335, 57)
#   T_ButtonGlobalMenuSeason2  : (1, 296, 335, 57)
SEASON_THEMES = {
    1: {
        "title": "SEASON 1",
        "subtitle": "Rise of Shinra",
        "accent": (24, 232, 178),      # Mako emerald
        "accent_dark": (18, 86, 76),
        "btn_left": (34, 72, 74),
        "btn_right": (56, 62, 68),
        "emblem": "shinra",
    },
    2: {
        "title": "SEASON 2",
        "subtitle": "Dominate the Sky",
        "accent": (196, 86, 255),      # Bahamut violet
        "accent_dark": (92, 34, 148),
        "btn_left": (66, 36, 98),
        "btn_right": (62, 54, 70),
        "emblem": "dragon",
    },
    3: {
        "title": "SEASON 3",
        "subtitle": "Highway Star",
        "accent": (255, 136, 40),      # Highway amber-orange
        "accent_dark": (132, 52, 22),
        "btn_left": (96, 42, 36),
        "btn_right": (64, 56, 54),
        "emblem": "highway",
    },
    4: {
        "title": "SEASON 4",
        "subtitle": "Feast at the Gold Saucer",
        "accent": (255, 208, 44),      # Gold Saucer gold
        "accent_dark": (130, 94, 16),
        "btn_left": (96, 78, 36),
        "btn_right": (66, 62, 52),
        "emblem": "saucer",
    },
}

_PS_RENDER_ATLAS = r"""
param(
    [string]$OutRaw,
    [string]$OutPng,
    [string]$Title,
    [string]$Subtitle,
    [int]$AR, [int]$AG, [int]$AB,
    [int]$DR, [int]$DG, [int]$DB,
    [int]$BLR, [int]$BLG, [int]$BLB,
    [int]$BRR, [int]$BRG, [int]$BRB,
    [string]$Emblem
)
Add-Type -AssemblyName System.Drawing
$W = 580; $H = 512
$bmp = New-Object System.Drawing.Bitmap($W, $H, [System.Drawing.Imaging.PixelFormat]::Format32bppArgb)
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
$g.TextRenderingHint = [System.Drawing.Text.TextRenderingHint]::AntiAliasGridFit
$g.Clear([System.Drawing.Color]::Transparent)

$accent = [System.Drawing.Color]::FromArgb(255, $AR, $AG, $AB)
$accentSoft = [System.Drawing.Color]::FromArgb(190, $AR, $AG, $AB)
$accentGlow = [System.Drawing.Color]::FromArgb(90, $AR, $AG, $AB)
$accentDark = [System.Drawing.Color]::FromArgb(255, $DR, $DG, $DB)
$white = [System.Drawing.Color]::FromArgb(255, 245, 250, 255)
$black = [System.Drawing.Color]::FromArgb(255, 10, 12, 16)

function Draw-Emblem([System.Drawing.Graphics]$gr, [float]$cx, [float]$cy, [float]$r, [string]$kind) {
    # Outer diamond shield
    $outer = [System.Drawing.PointF[]]@(
        (New-Object System.Drawing.PointF($cx, ($cy - $r))),
        (New-Object System.Drawing.PointF(($cx + $r * 0.92), $cy)),
        (New-Object System.Drawing.PointF($cx, ($cy + $r))),
        (New-Object System.Drawing.PointF(($cx - $r * 0.92), $cy))
    )
    $innerR = $r * 0.78
    $inner = [System.Drawing.PointF[]]@(
        (New-Object System.Drawing.PointF($cx, ($cy - $innerR))),
        (New-Object System.Drawing.PointF(($cx + $innerR * 0.92), $cy)),
        (New-Object System.Drawing.PointF($cx, ($cy + $innerR))),
        (New-Object System.Drawing.PointF(($cx - $innerR * 0.92), $cy))
    )
    $darkBrush = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(235, 16, 20, 28))
    $accBrush = New-Object System.Drawing.SolidBrush($accent)
    $accPen = New-Object System.Drawing.Pen($accent, [math]::Max(1.6, $r * 0.08))
    $thinPen = New-Object System.Drawing.Pen([System.Drawing.Color]::FromArgb(220, 255, 255, 255), [math]::Max(1.0, $r * 0.035))

    $gr.FillPolygon($darkBrush, $outer)
    $gr.DrawPolygon($accPen, $outer)
    $gr.DrawPolygon($thinPen, $inner)

    if ($kind -eq "shinra") {
        # Midgar reactor / tower skyline
        $gr.FillRectangle($accBrush, ($cx - $r*0.14), ($cy - $r*0.52), ($r*0.28), ($r*0.92))
        $gr.FillRectangle($accBrush, ($cx - $r*0.42), ($cy - $r*0.24), ($r*0.20), ($r*0.64))
        $gr.FillRectangle($accBrush, ($cx + $r*0.22), ($cy - $r*0.24), ($r*0.20), ($r*0.64))
        $gr.FillRectangle($accBrush, ($cx - $r*0.56), ($cy + $r*0.28), ($r*1.12), ($r*0.14))
    } elseif ($kind -eq "dragon") {
        # Twin angular wings + central crest
        $lw = [System.Drawing.PointF[]]@(
            (New-Object System.Drawing.PointF(($cx - $r*0.08), ($cy + $r*0.10))),
            (New-Object System.Drawing.PointF(($cx - $r*0.62), ($cy - $r*0.38))),
            (New-Object System.Drawing.PointF(($cx - $r*0.48), ($cy + $r*0.26)))
        )
        $rw = [System.Drawing.PointF[]]@(
            (New-Object System.Drawing.PointF(($cx + $r*0.08), ($cy + $r*0.10))),
            (New-Object System.Drawing.PointF(($cx + $r*0.62), ($cy - $r*0.38))),
            (New-Object System.Drawing.PointF(($cx + $r*0.48), ($cy + $r*0.26)))
        )
        $core = [System.Drawing.PointF[]]@(
            (New-Object System.Drawing.PointF($cx, ($cy - $r*0.56))),
            (New-Object System.Drawing.PointF(($cx + $r*0.18), ($cy + $r*0.05))),
            (New-Object System.Drawing.PointF($cx, ($cy + $r*0.56))),
            (New-Object System.Drawing.PointF(($cx - $r*0.18), ($cy + $r*0.05)))
        )
        $gr.FillPolygon($accBrush, $lw)
        $gr.FillPolygon($accBrush, $rw)
        $gr.FillPolygon($accBrush, $core)
    } elseif ($kind -eq "highway") {
        # Speed chevrons + 4-point star
        for ($i = 0; $i -lt 3; $i++) {
            $yy = $cy - $r*0.26 + $i * ($r*0.26)
            $p = New-Object System.Drawing.Pen($accent, [math]::Max(2.0, $r * 0.11))
            $gr.DrawLine($p, ($cx - $r*0.46), ($yy + $r*0.12), $cx, ($yy - $r*0.10))
            $gr.DrawLine($p, $cx, ($yy - $r*0.10), ($cx + $r*0.46), ($yy + $r*0.12))
            $p.Dispose()
        }
        $star = [System.Drawing.PointF[]]@(
            (New-Object System.Drawing.PointF($cx, ($cy - $r*0.56))),
            (New-Object System.Drawing.PointF(($cx + $r*0.12), ($cy - $r*0.34))),
            (New-Object System.Drawing.PointF($cx, ($cy - $r*0.22))),
            (New-Object System.Drawing.PointF(($cx - $r*0.12), ($cy - $r*0.34)))
        )
        $gr.FillPolygon($accBrush, $star)
    } else {
        # Gold Saucer 8-point crown star
        $pts = New-Object System.Collections.Generic.List[System.Drawing.PointF]
        for ($i = 0; $i -lt 16; $i++) {
            $ang = $i * [math]::PI / 8.0 - [math]::PI / 2.0
            $rad = if (($i % 2) -eq 0) { $r * 0.58 } else { $r * 0.25 }
            $pts.Add((New-Object System.Drawing.PointF(($cx + [math]::Cos($ang) * $rad), ($cy + [math]::Sin($ang) * $rad))))
        }
        $gr.FillPolygon($accBrush, $pts.ToArray())
        $gr.FillEllipse($darkBrush, ($cx - $r*0.16), ($cy - $r*0.16), ($r*0.32), ($r*0.32))
    }
    $darkBrush.Dispose(); $accBrush.Dispose(); $accPen.Dispose(); $thinPen.Dispose()
}

# --- 1. T_TextImageBattlePassTitle: (1, 1, 578, 127) ----------------------------------------
# Top subtitle pill shadow
$topPill = New-Object System.Drawing.RectangleF(24, 6, 530, 30)
$topPath = New-Object System.Drawing.Drawing2D.GraphicsPath
$topPath.AddEllipse($topPill)
$pgb = New-Object System.Drawing.Drawing2D.PathGradientBrush($topPath)
$pgb.CenterColor = [System.Drawing.Color]::FromArgb(200, 12, 16, 22)
$pgb.SurroundColors = @([System.Drawing.Color]::FromArgb(0, 12, 16, 22))
$g.FillPath($pgb, $topPath)
$pgb.Dispose(); $topPath.Dispose()

# Top text: SEASON N  Subtitle
$fTopSeason = New-Object System.Drawing.Font("Segoe UI", 13.5, [System.Drawing.FontStyle]::Bold, [System.Drawing.GraphicsUnit]::Pixel)
$fTopSub = New-Object System.Drawing.Font("Segoe UI", 13.5, [System.Drawing.FontStyle]::Regular, [System.Drawing.GraphicsUnit]::Pixel)
$sz1 = $g.MeasureString($Title, $fTopSeason)
$sz2 = $g.MeasureString($Subtitle, $fTopSub)
$totW = $sz1.Width + 14 + $sz2.Width
$tx = (580 - $totW) / 2.0
$bAcc = New-Object System.Drawing.SolidBrush($accent)
$bWhite = New-Object System.Drawing.SolidBrush($white)
$bBlack = New-Object System.Drawing.SolidBrush($black)
$g.DrawString($Title, $fTopSeason, $bAcc, $tx, 12)
$g.DrawString($Subtitle, $fTopSub, $bWhite, ($tx + $sz1.Width + 14), 12)

# Glowing SEASON PASS ribbon + scanlines
$ribRect = New-Object System.Drawing.Rectangle(74, 42, 432, 52)
$ribGrad = New-Object System.Drawing.Drawing2D.LinearGradientBrush($ribRect, $accent, $accentDark, 90.0)
$g.FillRectangle($ribGrad, $ribRect)
$ribGrad.Dispose()
# Side speed lines
for ($ly = 44; $ly -le 92; $ly += 4) {
    $lp = New-Object System.Drawing.Pen([System.Drawing.Color]::FromArgb(140, $AR, $AG, $AB), 1.5)
    $g.DrawLine($lp, 16, $ly, 74, $ly)
    $g.DrawLine($lp, 506, $ly, 564, $ly)
    $lp.Dispose()
}
$fBanner = New-Object System.Drawing.Font("Segoe UI", 34, [System.Drawing.FontStyle]::Regular, [System.Drawing.GraphicsUnit]::Pixel)
$sfCenter = New-Object System.Drawing.StringFormat
$sfCenter.Alignment = [System.Drawing.StringAlignment]::Center
$sfCenter.LineAlignment = [System.Drawing.StringAlignment]::Center
$g.DrawString("S E A S O N   P A S S", $fBanner, $bBlack, (New-Object System.Drawing.RectangleF(74, 43, 432, 52)), $sfCenter)

# Soft bottom shadow under ribbon
$shRect = New-Object System.Drawing.RectangleF(70, 96, 440, 26)
$shPath = New-Object System.Drawing.Drawing2D.GraphicsPath
$shPath.AddEllipse($shRect)
$shBrush = New-Object System.Drawing.Drawing2D.PathGradientBrush($shPath)
$shBrush.CenterColor = [System.Drawing.Color]::FromArgb(165, 0, 0, 0)
$shBrush.SurroundColors = @([System.Drawing.Color]::FromArgb(0, 0, 0, 0))
$g.FillPath($shBrush, $shPath)
$shBrush.Dispose(); $shPath.Dispose()

# --- 2. T_TextImageSeasonTitle: (1, 130, 354, 105) ------------------------------------------
Draw-Emblem $g 54 182 38 $Emblem
$fTitleBig = New-Object System.Drawing.Font("Segoe UI", 34, [System.Drawing.FontStyle]::Bold, [System.Drawing.GraphicsUnit]::Pixel)
$fSubBig = New-Object System.Drawing.Font("Segoe UI", 17, [System.Drawing.FontStyle]::Regular, [System.Drawing.GraphicsUnit]::Pixel)
$bShadow = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(180, 0, 0, 0))
$g.DrawString($Title, $fTitleBig, $bShadow, 108, 148)
$g.DrawString($Title, $fTitleBig, $bAcc, 106, 146)
$g.DrawString($Subtitle, $fSubBig, $bShadow, 110, 194)
$g.DrawString($Subtitle, $fSubBig, $bWhite, 108, 192)

# --- 3. T_ButtonGlobalMenuSeason1 (deselected): (1, 237, 335, 57) ---------------------------
$poly1 = [System.Drawing.PointF[]]@(
    (New-Object System.Drawing.PointF(1, 237)),
    (New-Object System.Drawing.PointF(268, 237)),
    (New-Object System.Drawing.PointF(324, 293)),
    (New-Object System.Drawing.PointF(1, 293))
)
$cBL = [System.Drawing.Color]::FromArgb(232, $BLR, $BLG, $BLB)
$cBR = [System.Drawing.Color]::FromArgb(228, $BRR, $BRG, $BRB)
$btn1Grad = New-Object System.Drawing.Drawing2D.LinearGradientBrush((New-Object System.Drawing.Rectangle(1, 237, 335, 57)), $cBL, $cBR, 0.0)
$g.FillPolygon($btn1Grad, $poly1)
$btn1Grad.Dispose()
$pTop = New-Object System.Drawing.Pen([System.Drawing.Color]::FromArgb(160, 220, 235, 245), 1.5)
$g.DrawLine($pTop, 1, 238, 268, 238)
$pTop.Dispose()
Draw-Emblem $g 114 265 21 $Emblem
$fBtnTitle = New-Object System.Drawing.Font("Segoe UI", 19, [System.Drawing.FontStyle]::Bold, [System.Drawing.GraphicsUnit]::Pixel)
$fBtnSub = New-Object System.Drawing.Font("Segoe UI", 11.5, [System.Drawing.FontStyle]::Bold, [System.Drawing.GraphicsUnit]::Pixel)
$g.DrawString($Title, $fBtnTitle, $bShadow, 149, 245)
$g.DrawString($Title, $fBtnTitle, $bWhite, 148, 244)
$pLine = New-Object System.Drawing.Pen([System.Drawing.Color]::FromArgb(120, $AR, $AG, $AB), 1.0)
$g.DrawLine($pLine, 148, 270, 270, 270)
$g.DrawString("SEASON PASS", $fBtnSub, $bWhite, 148, 273)

# --- 4. T_ButtonGlobalMenuSeason2 (selected): (1, 296, 335, 57) -----------------------------
$poly2 = [System.Drawing.PointF[]]@(
    (New-Object System.Drawing.PointF(1, 296)),
    (New-Object System.Drawing.PointF(268, 296)),
    (New-Object System.Drawing.PointF(324, 352)),
    (New-Object System.Drawing.PointF(1, 352))
)
$cSelL = [System.Drawing.Color]::FromArgb(245, 22, 68, 136)
$cSelR = [System.Drawing.Color]::FromArgb(242, 34, 98, 198)
$btn2Grad = New-Object System.Drawing.Drawing2D.LinearGradientBrush((New-Object System.Drawing.Rectangle(1, 296, 335, 57)), $cSelL, $cSelR, 0.0)
$g.FillPolygon($btn2Grad, $poly2)
$btn2Grad.Dispose()
$pBot = New-Object System.Drawing.Pen([System.Drawing.Color]::FromArgb(230, 56, 224, 255), 2.5)
$g.DrawLine($pBot, 1, 351, 323, 351)
$pBot.Dispose()
Draw-Emblem $g 114 324 21 $Emblem
$g.DrawString($Title, $fBtnTitle, $bShadow, 149, 304)
$g.DrawString($Title, $fBtnTitle, $bAcc, 148, 303)
$g.DrawLine($pLine, 148, 329, 270, 329)
$pLine.Dispose()
$g.DrawString("SEASON PASS", $fBtnSub, $bWhite, 148, 332)

if ($OutPng) { $bmp.Save($OutPng, [System.Drawing.Imaging.ImageFormat]::Png) }
$rect = New-Object System.Drawing.Rectangle(0, 0, $W, $H)
$bd = $bmp.LockBits($rect, [System.Drawing.Imaging.ImageLockMode]::ReadOnly, [System.Drawing.Imaging.PixelFormat]::Format32bppArgb)
$bytes = New-Object byte[] ($W * $H * 4)
[System.Runtime.InteropServices.Marshal]::Copy($bd.Scan0, $bytes, 0, $bytes.Length)
$bmp.UnlockBits($bd)
[IO.File]::WriteAllBytes($OutRaw, $bytes)

$bAcc.Dispose(); $bWhite.Dispose(); $bBlack.Dispose(); $bShadow.Dispose()
$fTopSeason.Dispose(); $fTopSub.Dispose(); $fBanner.Dispose(); $fTitleBig.Dispose(); $fSubBig.Dispose(); $fBtnTitle.Dispose(); $fBtnSub.Dispose()
$g.Dispose(); $bmp.Dispose()
"""


def _find_optional_season_source(season: int) -> Path | None:
    if not OPTIONAL_DIR.is_dir():
        return None
    for pat in OPTIONAL_PATTERNS.get(season, ()):
        hits = sorted(OPTIONAL_DIR.glob(pat))
        if hits:
            return hits[0]
    return None


# Draws one 580x512 atlas as BGRA bytes (straight alpha) from (season, SEASON_THEMES entry,
# preview PNG path or None). None = the PowerShell/System.Drawing script above (Windows). The
# Meta Quest prep app, which has no PowerShell, sets one that draws the same atlas with Android's Canvas.
SEASON_RENDERER: Callable[[int, dict, Path | None], bytes] | None = None


def _render_season_bgra(season: int, preview_png: Path | None = None) -> bytes:
    theme = SEASON_THEMES[season]
    if SEASON_RENDERER is not None:
        return SEASON_RENDERER(season, theme, preview_png)
    ar, ag, ab = theme["accent"]
    dr, dg, db = theme["accent_dark"]
    blr, blg, blb = theme["btn_left"]
    brr, brg, brb = theme["btn_right"]

    with tempfile.TemporaryDirectory(prefix=f"ff7fs_s{season}_") as tmp:
        ps_file = Path(tmp) / "render.ps1"
        raw_file = Path(tmp) / f"s{season}.bgra"
        ps_file.write_text(_PS_RENDER_ATLAS, encoding="ascii")
        cmd = [
            "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps_file),
            "-OutRaw", str(raw_file),
            "-OutPng", str(preview_png) if preview_png else "",
            "-Title", theme["title"],
            "-Subtitle", theme["subtitle"],
            "-AR", str(ar), "-AG", str(ag), "-AB", str(ab),
            "-DR", str(dr), "-DG", str(dg), "-DB", str(db),
            "-BLR", str(blr), "-BLG", str(blg), "-BLB", str(blb),
            "-BRR", str(brr), "-BRG", str(brg), "-BRB", str(brb),
            "-Emblem", theme["emblem"],
        ]
        subprocess.run(cmd, check=True)
        return raw_file.read_bytes()


def _convert_t_season_to_bgra(
    tmpl_ua: bytes,
    tmpl_ue: bytes,
    season: int,
    bgra_pixels: bytes,
    pf_bgra_hash: bytes | None = None,
) -> tuple[bytes, bytes]:
    """Convert 1.0.28 T_Season (single-mip 580x512 PF_ASTC_4x4) -> Texture<S>/T_Season PF_B8G8R8A8."""
    width, height = 580, 512
    assert len(bgra_pixels) == width * height * 4

    pf_astc = b"PF_ASTC_4x4\x00"
    pf_bgra = b"PF_B8G8R8A8\x00"
    assert len(pf_astc) == len(pf_bgra) == 12

    pf_off = tmpl_ue.find(pf_astc)
    assert pf_off > 16, "T_Season.uexp template missing PF_ASTC_4x4"
    old_w, old_h, _ns = struct.unpack_from("<iii", tmpl_ue, pf_off - 16)
    assert (old_w, old_h) == (width, height), f"Unexpected T_Season dims {old_w}x{old_h}"
    first_mip, num_mips = struct.unpack_from("<ii", tmpl_ue, pf_off + 12)
    assert first_mip == 0 and num_mips == 1

    mip_hdr = pf_off + 20
    _cooked, _flags, old_elem, old_disk, _boff = struct.unpack_from("<iIiiq", tmpl_ue, mip_hdr)
    data_start = mip_hdr + 24
    data_end = data_start + old_disk

    ue_prefix = bytearray(tmpl_ue[:data_start])
    ue_suffix = bytearray(tmpl_ue[data_end:])
    ue_prefix[pf_off : pf_off + 12] = pf_bgra
    new_nbytes = len(bgra_pixels)
    struct.pack_into("<iiq", ue_prefix, mip_hdr + 8, new_nbytes, new_nbytes, len(tmpl_ua) + data_start)
    new_ue = bytes(ue_prefix) + bgra_pixels + bytes(ue_suffix)

    # Patch uasset: rename /BattlePass/Textures/ -> /BattlePass/Texture<S>/, swap PF_ASTC_4x4 -> PF_B8G8R8A8, update sizes
    ua = bytearray(tmpl_ua)
    old_dir = b"/BattlePass/Textures/"
    new_dir = f"/BattlePass/Texture{season}/".encode("ascii")
    assert len(old_dir) == len(new_dir)
    ua = bytearray(bytes(ua).replace(old_dir, new_dir))

    p_pf = bytes(ua).find(pf_astc)
    assert p_pf >= 0
    ua[p_pf : p_pf + 12] = pf_bgra
    if pf_bgra_hash and len(pf_bgra_hash) == 4:
        ua[p_pf + 12 : p_pf + 16] = pf_bgra_hash

    old_ue_m4 = struct.pack("<q", len(tmpl_ue) - 4)
    new_ue_m4 = struct.pack("<q", len(new_ue) - 4)
    idx_serial = bytes(ua).find(old_ue_m4)
    assert idx_serial >= 0 and bytes(ua).count(old_ue_m4) == 1
    ua[idx_serial : idx_serial + 8] = new_ue_m4

    old_tot_m4 = struct.pack("<q", len(tmpl_ua) + len(tmpl_ue) - 4)
    new_tot_m4 = struct.pack("<q", len(ua) + len(new_ue) - 4)
    idx_total = bytes(ua).find(old_tot_m4)
    assert idx_total >= 0 and bytes(ua).count(old_tot_m4) == 1
    ua[idx_total : idx_total + 8] = new_tot_m4

    return bytes(ua), new_ue


def build_season_art_pak(
    out_pak: Path = OUT_PAK,
    xapk_path: Path | None = None,
    preview_dir: Path | None = None,
) -> Path:
    xapk = xapk_path or find_xapk()
    keys = get_keys(xapk)
    obb = open_obb_pak(xapk, key=keys.pak_key)

    tmpl_tex_ua = obb.read(f"Game/Content/{ATLAS_DIR}Textures/T_Season.uasset")
    tmpl_tex_ue = obb.read(f"Game/Content/{ATLAS_DIR}Textures/T_Season.uexp")

    # Grab exact official 4-byte FName hash for PF_B8G8R8A8 from T_EffectTransitionFlashWave2
    pf_bgra_hash = None
    try:
        ref_ua = obb.read("Game/Content/2dAsset/Effect/Texture/Battle/EffectTransitionFlash/T_EffectTransitionFlashWave2.uasset")
        p = ref_ua.find(b"PF_B8G8R8A8\x00")
        if p >= 0:
            pf_bgra_hash = ref_ua[p + 12 : p + 16]
    except Exception:
        pass

    files: dict[str, bytes] = {}
    modes = []

    for season in (1, 2, 3, 4):
        opt_src = _find_optional_season_source(season)
        renames = [
            (b"/BattlePass/Textures/", f"/BattlePass/Texture{season}/".encode("ascii")),
            (b"/BattlePass/Frames/", f"/BattlePass/Frame{season}/".encode("ascii")),
        ]
        if opt_src is not None:
            src_pak = Pak(opt_src, key=keys.pak_key) if opt_src.suffix.lower() == ".pak" else open_obb_pak(opt_src, key=keys.pak_key)
            for folder, name in [("Textures", "T_Season"), *[("Frames", s) for s in SPRITE_NAMES]]:
                for ext in (".uasset", ".uexp"):
                    data = src_pak.read(f"Game/Content/{ATLAS_DIR}{folder}/{name}{ext}")
                    if ext == ".uasset":
                        for old, new in renames:
                            data = data.replace(old, new)
                    files[f"Game/Content/{ATLAS_DIR}{folder[:-1]}{season}/{name}{ext}"] = data
            modes.append(f"S{season}=optional({opt_src.name})")
        else:
            prev_png = (preview_dir / f"season{season}_atlas.png") if preview_dir else None
            bgra = _render_season_bgra(season, preview_png=prev_png)
            t_ua, t_ue = _convert_t_season_to_bgra(tmpl_tex_ua, tmpl_tex_ue, season, bgra, pf_bgra_hash=pf_bgra_hash)
            files[f"Game/Content/{ATLAS_DIR}Texture{season}/T_Season.uasset"] = t_ua
            files[f"Game/Content/{ATLAS_DIR}Texture{season}/T_Season.uexp"] = t_ue

            # Clone the 4 PaperSprites from v1.0.28 and repoint them to Texture<S>/T_Season + Frame<S>/*
            for name in SPRITE_NAMES:
                for ext in (".uasset", ".uexp"):
                    data = obb.read(f"Game/Content/{ATLAS_DIR}Frames/{name}{ext}")
                    if ext == ".uasset":
                        for old, new in renames:
                            data = data.replace(old, new)
                    files[f"Game/Content/{ATLAS_DIR}Frame{season}/{name}{ext}"] = data
            modes.append(f"S{season}=procedural")

    out_pak.parent.mkdir(parents=True, exist_ok=True)
    build_unencrypted_pak_v9("../../../", files, out_pak)
    print(f"[build_season_art_pak] Wrote {out_pak} ({out_pak.stat().st_size:,} B, {len(files)} files) — {', '.join(modes)}", flush=True)
    return out_pak


def main() -> int:
    parser = argparse.ArgumentParser(description="Build pakchunk9977_seasonart-Android_ASTC_P.pak")
    parser.add_argument("--out", type=Path, default=OUT_PAK)
    parser.add_argument("--preview-dir", type=Path, default=None)
    args = parser.parse_args()
    build_season_art_pak(out_pak=args.out, preview_dir=args.preview_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
