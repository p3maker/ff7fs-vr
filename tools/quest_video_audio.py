#!/usr/bin/env python3
"""Put the game audio recorded on the Quest back into a Quest video recording.

    python tools/quest_video_audio.py <video.mp4> [<video2.mp4> ...] [--serial S] [--no-3d]
    (or drag the videos onto "Quest Video Audio.bat")

Why: with settings.ini [VR] hide_vignette_in_recordings = true the comfort vignette is a
capture-excluded layer, and Horizon OS mutes the app in its own recording while such a layer is on
screen. With [VR] record_game_audio = true the VR module saves the game audio on the headset
(Android/data/<game>/files/ff7fs_recordings/game-audio-<time>.wav + .json, see
native_vr/ff7fs_openxr.cpp). This script:

  1. finds the game-audio WAV that covers the video (start time from the video file name,
     com.square_enix.android_googleplay.ff7fsww-YYYYMMDD-HHMMSS-N.mp4, and the WAV's .json);
  2. pulls it over adb;
  3. syncs it to the video by correlating it with the parts of the video's own (partly muted) audio
     track: 10 ms envelopes for the rough lag, then 8 kHz samples for the exact one;
  4. writes <video>-game-audio.mkv next to the video: the video stream copied as is, the full game
     audio as AAC, and, for a side-by-side stereo video, the stereo_mode=left_right tag YouTube reads
     to show it in 3D.

  5. for YouTube, also writes <video>-game-audio-vr180.mp4: the two eyes mapped into a 180-degree
     half-equirect left-right frame (5760x2880, 60 fps, HEVC) with Spherical Video V2 metadata, the
     format the YouTube app on Quest plays in 3D (it does not play plain side-by-side 3D). Each eye of
     the recording covers ~69 x 69 degrees (CAPTURE_FOV), so it shows as a window in front of you.

    --vr180-only <video>   make only the VR180 copy of a video that already has its sound
    --vr180-test           VR180 of 15 s only, to check it on YouTube first
    --no-vr180             skip the VR180 copy (it takes about 2.3x the video length)

At the end it offers to delete the game-audio files from the headset (asks first; nothing else is
touched). Needs ffmpeg/ffprobe on PATH (winget install Gyan.FFmpeg).
"""
from __future__ import annotations

import argparse
import array
import json
import math
import operator
import re
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "tools"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from quest_session import PKG, Quest  # noqa: E402

EXTERNAL_DIR = f"/sdcard/Android/data/{PKG}/files/ff7fs_recordings"
INTERNAL_DIR = "files/ff7fs/recordings"  # relative to the app dir, read through run-as
VIDEO_DIRS = ("/sdcard/Oculus/VideoShots", "/sdcard/Movies", "/sdcard/DCIM")
NAME_TIME = re.compile(r"-(\d{8})-(\d{6})(?:-\d+)?$")
RATE = 8000            # analysis sample rate
BLOCK = 80             # 10 ms envelope blocks at 8 kHz
SEARCH_S = 10.0        # rough lag search around the file-name estimate, seconds
WINDOW_S = 10.0        # envelope window length
FINE_S = 1.0           # sample-accurate window length
FINE_RANGE = 160       # +-20 ms around the rough lag, in 8 kHz samples


@dataclass
class Recording:
    name: str          # game-audio-YYYYMMDD-HHMMSS
    remote_dir: str
    internal: bool
    start: float       # epoch seconds
    sample_rate: int
    frame_bytes: int
    size: int

    @property
    def duration(self) -> float:
        return max(0, self.size - 44) / (self.sample_rate * self.frame_bytes)


def tool(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise SystemExit(f"[audio] {name} not found on PATH. Install FFmpeg (winget install Gyan.FFmpeg) "
                         "and open a new window.")
    return path


def probe(video: Path) -> tuple[float, int, int]:
    out = subprocess.run([tool("ffprobe"), "-v", "error", "-select_streams", "v:0",
                          "-show_entries", "stream=width,height:format=duration", "-of", "json", str(video)],
                         capture_output=True, text=True, check=True).stdout
    info = json.loads(out)
    stream = info["streams"][0]
    return float(info["format"]["duration"]), int(stream["width"]), int(stream["height"])


def video_start(video: Path, q: Quest) -> float:
    """Epoch seconds of the video's first frame.

    The Quest's copy of the file (still on the headset) ends when the recording stopped: its
    modification time minus the duration is accurate to a fraction of a second. Without it, the
    start second in the file name."""
    m = NAME_TIME.search(video.stem)
    if not m:
        raise SystemExit(f"[audio] {video.name}: no YYYYMMDD-HHMMSS in the file name (keep the Quest's name).")
    by_name = time.mktime(time.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S"))
    for folder in VIDEO_DIRS:
        out = q.run("shell", f"stat -c %Y.%y '{folder}/{video.name}' 2>/dev/null", capture=True, check=False).stdout
        mm = re.match(r"(\d+)\.\S+ \S+:(\d+(?:\.\d+)?)", (out or "").strip())
        if mm:
            sec = int(mm.group(1))
            frac = float(mm.group(2)) % 1.0
            vdur = probe(video)[0]
            start = sec + frac - vdur
            if abs(start - by_name) < 5:
                return start
    return by_name


def list_recordings(q: Quest) -> list[Recording]:
    recs: list[Recording] = []
    for internal, remote in ((False, EXTERNAL_DIR), (True, INTERNAL_DIR)):
        def sh(cmd: str) -> str:
            if internal:
                return q.run_as(cmd, capture=True, check=False).stdout or ""
            return q.run("shell", cmd, capture=True, check=False).stdout or ""
        for line in sh(f"ls {remote} 2>/dev/null").split():
            if not line.endswith(".json"):
                continue
            stem = line[:-5]
            try:
                meta = json.loads(sh(f"cat {remote}/{line}"))
                size = int(sh(f"stat -c %s {remote}/{stem}.wav").strip() or 0)
            except (ValueError, json.JSONDecodeError):
                continue
            frame = int(meta["channels"]) * int(meta["bits"]) // 8
            recs.append(Recording(stem, remote, internal, meta["start_epoch_ms"] / 1000.0,
                                  int(meta["sample_rate"]), frame, size))
    return recs


def pull(q: Quest, rec: Recording, dest: Path) -> Path:
    out = dest / f"{rec.name}.wav"
    if out.is_file() and out.stat().st_size == rec.size:
        return out
    print(f"[audio] Pulling {rec.name}.wav ({rec.size / 1e6:.0f} MB)...", flush=True)
    if rec.internal:
        with out.open("wb") as f:
            subprocess.run([q.adb, "-s", q.serial, "exec-out", f"run-as {PKG} cat {rec.remote_dir}/{rec.name}.wav"],
                           stdout=f, check=True)
    else:
        q.run("pull", f"{rec.remote_dir}/{rec.name}.wav", str(out), capture=True)
    # The headset rewrites the header every 2 s; fix the sizes from the real length.
    size = out.stat().st_size
    with out.open("r+b") as f:
        f.seek(4)
        f.write(struct.pack("<I", min(size - 8, 0xFFFFFFFF)))
        f.seek(40)
        f.write(struct.pack("<I", min(size - 44, 0xFFFFFFFF)))
    return out


def wav_rate(wav: Path) -> int:
    with wav.open("rb") as f:
        f.seek(24)
        return struct.unpack("<I", f.read(4))[0]


def decode(src: Path, start: float = 0.0, duration: float | None = None) -> array.array:
    cmd = [tool("ffmpeg"), "-v", "error", "-ss", f"{max(0.0, start):.3f}", "-i", str(src)]
    if duration is not None:
        cmd += ["-t", f"{duration:.3f}"]
    cmd += ["-vn", "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"]
    raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    a = array.array("h")
    a.frombytes(raw[: len(raw) // 2 * 2])
    return a


def envelope(a: array.array) -> list[float]:
    return [sum(map(abs, a[i:i + BLOCK])) / BLOCK for i in range(0, len(a) - BLOCK + 1, BLOCK)]


def best_lag(x: list[float], y: list[float], lo: int, hi: int, pearson: bool) -> tuple[float, int]:
    """Lag k in [lo, hi] maximizing the correlation of x with y[k:k+len(x)]."""
    n = len(x)
    lo, hi = max(0, lo), min(len(y) - n, hi)
    if n == 0 or hi < lo:
        return -1.0, lo
    mx = sum(x) / n if pearson else 0.0
    x0 = [v - mx for v in x]
    nx = math.sqrt(sum(v * v for v in x0)) or 1.0
    s1 = [0.0]
    s2 = [0.0]
    for v in y:
        s1.append(s1[-1] + v)
        s2.append(s2[-1] + v * v)
    best = (-2.0, lo)
    for k in range(lo, hi + 1):
        dot = sum(map(operator.mul, x0, y[k:k + n]))
        var = s2[k + n] - s2[k] - ((s1[k + n] - s1[k]) ** 2 / n if pearson else 0.0)
        c = dot / (nx * (math.sqrt(var) if var > 0 else 1.0))
        if c > best[0]:
            best = (c, k)
    return best


def find_offset(video: Path, vdur: float, wav: Path, rough: float) -> tuple[float, float]:
    """(a, b): WAV time = a + (1 + b) * video time. a from the audio match, b corrects clock drift.

    Falls back to the timestamps (a = rough, b = 0) when the video has no usable sound."""
    print("[audio] Syncing (comparing with the parts of the video that kept their sound)...", flush=True)
    vraw = decode(video)
    seg0 = max(0.0, rough - SEARCH_S)
    wraw = decode(wav, seg0, vdur + 2 * SEARCH_S)
    venv, wenv = envelope(vraw), envelope(wraw)

    def fallback(why: str) -> tuple[float, float]:
        print(f"[audio] WARNING: {why} Using the recording times instead; the sound may be off by a fraction "
              "of a second (record a few seconds standing still or in the lobby for an exact sync).", flush=True)
        return rough, 0.0

    win = int(WINDOW_S * 100)
    audible = [1 if v > 2.0 else 0 for v in venv]   # muted parts of a Quest recording are digital silence
    acc = [0]
    for a in audible:
        acc.append(acc[-1] + a)
    # Windows with at least 3 s of sound, the best one in each sixth of the video.
    candidates = []
    sixth = max(1, (len(venv) - win) // 6)
    for part in range(6):
        best = None
        for start in range(part * sixth, min((part + 1) * sixth, len(venv) - win + 1), 50):
            n = acc[start + win] - acc[start]
            if n >= 300 and (best is None or n > best[0]):
                best = (n, start)
        if best:
            candidates.append(best[1])
    if not candidates:
        return fallback("the video has no stretch of game sound to sync with (the vignette was on all the time?).")

    points: list[tuple[float, float]] = []   # (video time, offset)
    for vstart in candidates:
        center = int(round((rough - seg0) * 100)) + vstart
        corr, k = best_lag(venv[vstart:vstart + win], wenv, center - int(SEARCH_S * 100),
                           center + int(SEARCH_S * 100), pearson=True)
        if corr < 0.5:
            print(f"[audio]   window at {vstart / 100:7.1f} s: weak match ({corr:.2f}), skipped", flush=True)
            continue
        # sample-accurate: the loudest 1 s of video sound inside the window
        fb = int(FINE_S * 100)
        loud = max(range(vstart, vstart + win - fb + 1, 10), key=lambda s: sum(venv[s:s + fb]))
        fv = loud * BLOCK
        fn = int(FINE_S * RATE)
        fw = k * BLOCK + (fv - vstart * BLOCK)
        base = max(0, fw - FINE_RANGE)
        fcorr, fk = best_lag(list(vraw[fv:fv + fn]), list(wraw[base:fw + FINE_RANGE + fn]),
                             fw - FINE_RANGE - base, fw + FINE_RANGE - base, pearson=False)
        off = seg0 + (base + fk - fv) / RATE
        print(f"[audio]   at {fv / RATE:7.1f} s: offset {off:+.4f} s (match {corr:.2f} / {fcorr:.2f})", flush=True)
        points.append((fv / RATE, off))
    if not points:
        return fallback("the game audio did not match the video's sound.")

    a, b = statistics.median(o for _, o in points), 0.0
    span = max(t for t, _ in points) - min(t for t, _ in points)
    if len(points) >= 2 and span >= 60:
        # least squares: offset = a + b * t (the headset audio clock vs. the video's)
        n = len(points)
        mt = sum(t for t, _ in points) / n
        mo = sum(o for _, o in points) / n
        b = sum((t - mt) * (o - mo) for t, o in points) / sum((t - mt) ** 2 for t, _ in points)
        a = mo - b * mt
        worst = max(abs(o - (a + b * t)) for t, o in points)
        if worst > 0.04:
            a, b = statistics.median(o for _, o in points), 0.0
            print(f"[audio] WARNING: the sync points do not line up (up to {worst * 1000:.0f} ms apart; the game "
                  "paused or stalled during the video?). Using the median offset.", flush=True)
        elif abs(b * vdur) < 0.005:
            b = 0.0
        else:
            print(f"[audio] Clock drift {b * vdur * 1000:+.0f} ms over the video: corrected.", flush=True)
    return a, b


def video_codec(video: Path) -> str:
    return subprocess.run([tool("ffprobe"), "-v", "error", "-select_streams", "v:0", "-show_entries",
                           "stream=codec_name", "-of", "csv=p=0", str(video)],
                          capture_output=True, text=True, check=True).stdout.strip()


def sbs_video_args(video: Path) -> list[str]:
    """Tags for a Quest side-by-side recording, with the video stream still copied as is.

    The Quest stores each eye's square view (CAPTURE_FOV, ~69 x 69 degrees) stretched to the
    capture's per-eye size (1920x1080 in a 3840x1080 capture): the lobby screen, 2.22:1, shows as
    3.94:1, i.e. 16/9 too wide. A sample aspect ratio of 2H:W (9:16 there), in the codec headers and
    the container, shows each eye square again and the whole frame 2:1."""
    _, width, height = probe(video)
    g = math.gcd(2 * height, width)
    sar = f"{2 * height // g}/{width // g}"
    args = ["-metadata:s:v:0", "stereo_mode=left_right", "-aspect", "2:1"]
    bsf = {"hevc": "hevc_metadata", "h264": "h264_metadata"}.get(video_codec(video))
    if bsf:
        args += ["-bsf:v", f"{bsf}=sample_aspect_ratio={sar}"]
    return args


# ---------------------------------------------------------------------------- VR180

# Field of view of one eye in a Quest 3 "both eyes" recording, degrees (horizontal, vertical).
# Measured on 2026-12-08, not taken from a spec: the VR module's 2D lobby screen (2.20 m x 0.99 m,
# 2.15 m in front of the head, native_vr/ff7fs_openxr.cpp quadSize/quadPose) spans 1425 x 360 px of
# a 1920x1080 eye -> 2*atan(960/(712.5/tan(27.1))) = 69.2 and 2*atan(540/(180/tan(12.97))) = 69.3.
# Head position assumed at the origin, so expect a few percent of error; override with --fov.
CAPTURE_FOV = (69.2, 69.3)
VR180_SIZE = (5760, 2880)   # two 2880x2880 half-equirect eyes (~16 px/degree, like the capture)


def inject_vr180_metadata(path: Path) -> None:
    """Add Spherical Video V2 boxes to the video sample entry of an MP4 written without faststart:
    st3d (stereo left-right) + sv3d/svhd/proj/prhd/equi with the left and right quarter of the
    360-degree equirect cropped away (bounds 0x40000000 each = 180 x 180 degrees per eye).
    Spec: github.com/google/spatial-media docs/spherical-video-v2-rfc.md."""
    data = bytearray(path.read_bytes())

    def boxes(start: int, end: int):
        pos = start
        while pos + 8 <= end:
            size, kind = struct.unpack(">I4s", data[pos:pos + 8])
            if size == 1:
                size = struct.unpack(">Q", data[pos + 8:pos + 16])[0]
            elif size == 0:
                size = end - pos
            yield pos, size, kind.decode("latin-1")
            pos += size

    top = {kind: (pos, size) for pos, size, kind in boxes(0, len(data))}
    if "moov" not in top or "mdat" not in top or top["moov"][0] < top["mdat"][0]:
        raise SystemExit("[vr180] Unexpected MP4 layout (moov must follow mdat).")
    moov_pos, moov_size = top["moov"]

    def child(parent: tuple[int, int], name: str, header: int = 8) -> list[tuple[int, int]]:
        pos, size = parent
        return [(p, s) for p, s, k in boxes(pos + header, pos + size) if k == name]

    for trak in child((moov_pos, moov_size), "trak"):
        mdia = child(trak, "mdia")[0]
        hdlr = child(mdia, "hdlr")[0]
        if data[hdlr[0] + 16:hdlr[0] + 20] != b"vide":
            continue
        minf = child(mdia, "minf")[0]
        stbl = child(minf, "stbl")[0]
        stsd = child(stbl, "stsd")[0]
        entry_pos, entry_size, _ = next(boxes(stsd[0] + 16, stsd[0] + stsd[1]))
        # VisualSampleEntry: 8-byte header + 78 bytes of fields, then child boxes; insert right after
        # the codec configuration box (avcC/hvcC), before pasp/colr/btrt.
        insert_at = None
        for p, s, k in boxes(entry_pos + 86, entry_pos + entry_size):
            if k in ("avcC", "hvcC"):
                insert_at = p + s
        if insert_at is None:
            raise SystemExit("[vr180] No avcC/hvcC box in the video sample entry.")

        def box(kind: bytes, payload: bytes) -> bytes:
            return struct.pack(">I", 8 + len(payload)) + kind + payload

        st3d = box(b"st3d", b"\0\0\0\0" + bytes([2]))                      # left-right
        svhd = box(b"svhd", b"\0\0\0\0" + b"FF7FS quest_video_audio\0")
        prhd = box(b"prhd", b"\0\0\0\0" + struct.pack(">iii", 0, 0, 0))
        equi = box(b"equi", b"\0\0\0\0" + struct.pack(">IIII", 0, 0, 0x40000000, 0x40000000))
        sv3d = box(b"sv3d", svhd + box(b"proj", prhd + equi))
        extra = st3d + sv3d
        for pos, _ in [(moov_pos, moov_size), trak, mdia, minf, stbl, stsd, (entry_pos, entry_size)]:
            size = struct.unpack(">I", data[pos:pos + 4])[0]
            if size == 1:
                raise SystemExit("[vr180] 64-bit box sizes in moov are not supported.")
            data[pos:pos + 4] = struct.pack(">I", size + len(extra))
        data[insert_at:insert_at] = extra
        path.write_bytes(bytes(data))
        return
    raise SystemExit("[vr180] No video track found.")


def hevc_encoders() -> list[list[str]]:
    listed = subprocess.run([tool("ffmpeg"), "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
    found = []
    for name in ("hevc_amf", "hevc_nvenc", "hevc_qsv"):
        if re.search(rf"\s{name}\s", listed):
            found.append(["-c:v", name, "-b:v", "60M", "-maxrate", "80M"])
    found.append(["-c:v", "libx265", "-preset", "medium", "-crf", "20"])  # CPU fallback, slow
    return found


def make_vr180(src: Path, fov: tuple[float, float], clip: tuple[float, float] | None = None) -> Path:
    """Side-by-side Quest recording -> VR180 MP4 (half-equirect left-right + spherical metadata)."""
    out = src.with_name(f"{src.stem}-vr180{'-test' if clip else ''}.mp4")
    w, h = VR180_SIZE
    # alpha_mask + premultiply: black outside the recorded view (v360 alone left it grey).
    # The scale after v360 is a no-op resize; without it hevc_amf fails to open (error 5) on v360
    # frames wider than 4096 on this AMD driver, while the same size from other filters works.
    vf = (f"v360=input=flat:output=hequirect:in_stereo=sbs:out_stereo=sbs:ih_fov={fov[0]}:iv_fov={fov[1]}"
          f":w={w}:h={h}:interp=linear:alpha_mask=1,premultiply=inplace=1,format=yuv420p,scale={w}:{h},setsar=1")
    seek = ["-ss", f"{clip[0]:.3f}", "-t", f"{clip[1]:.3f}"] if clip else []
    vdur = clip[1] if clip else probe(src)[0]
    print(f"[vr180] Writing {out.name} ({w}x{h}, 60 fps; roughly {vdur * 2.3 / 60:.0f} min on this kind of PC)...",
          flush=True)
    for enc in hevc_encoders():
        cmd = [tool("ffmpeg"), "-y", "-v", "error", "-stats", *seek, "-i", str(src), "-map", "0:v:0", "-map", "0:a:0?",
               "-vf", vf, "-r", "60", *enc, "-tag:v", "hvc1", "-c:a", "aac", "-b:a", "256k", str(out)]
        if subprocess.run(cmd).returncode == 0:
            break
        print(f"[vr180] {enc[1]} failed, trying the next encoder...", flush=True)
    else:
        raise SystemExit("[vr180] No HEVC encoder worked.")
    inject_vr180_metadata(out)
    return out


def mux(video: Path, wav: Path, offset: float, drift: float, vdur: float, stereo: bool) -> Path:
    out = video.with_name(f"{video.stem}-game-audio.{'mkv' if stereo else 'mp4'}")
    cmd = [tool("ffmpeg"), "-y", "-v", "warning", "-stats", "-i", str(video)]
    # drift b: play the WAV (1 + b) times as fast (pitch change of a few ppm, inaudible)
    rate = f"asetrate=r={wav_rate(wav) * (1 + drift):.6f},aresample={wav_rate(wav)}," if drift else ""
    if offset >= 0:
        cmd += ["-ss", f"{offset:.4f}", "-i", str(wav)]
        af = rate + "apad"
    else:
        cmd += ["-i", str(wav)]
        af = rate + f"adelay={round(-offset * 1000 / (1 + drift))}:all=1,apad"
    cmd += ["-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-af", af, "-c:a", "aac", "-b:a", "256k",
            "-t", f"{vdur:.3f}"]
    if stereo:
        cmd += sbs_video_args(video)
    else:
        cmd += ["-movflags", "+faststart"]
    cmd.append(str(out))
    print(f"[audio] Writing {out.name}...", flush=True)
    subprocess.run(cmd, check=True)
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("videos", nargs="+", type=Path)
    parser.add_argument("--serial", help="adb serial of the headset (default: the only device)")
    parser.add_argument("--no-3d", action="store_true", help="do not tag the output as side-by-side 3D")
    parser.add_argument("--no-vr180", action="store_true", help="skip the VR180 copy for YouTube")
    parser.add_argument("--vr180-only", action="store_true",
                        help="the videos already have their sound: only make the VR180 copy (no headset needed)")
    parser.add_argument("--vr180-test", action="store_true",
                        help="VR180 of 15 s from the middle only, to check it on YouTube before a full conversion")
    parser.add_argument("--fov", type=float, nargs=2, default=CAPTURE_FOV, metavar=("H", "V"),
                        help=f"per-eye field of view of the recording in degrees (default {CAPTURE_FOV})")
    args = parser.parse_args()
    fov = (args.fov[0], args.fov[1])

    def vr180(src: Path) -> None:
        dur = probe(src)[0]
        clip = (max(0.0, dur / 2 - 7.5), min(15.0, dur)) if args.vr180_test else None
        out = make_vr180(src, fov, clip)
        print(f"[vr180] Done: {out} (upload this one to YouTube)", flush=True)

    if args.vr180_only:
        failures = 0
        for video in args.videos:
            print(f"\n[vr180] {video.name}", flush=True)
            try:
                vr180(video)
            except (SystemExit, subprocess.CalledProcessError) as exc:
                failures += 1
                print(exc if isinstance(exc, SystemExit) else f"[vr180] Command failed: {exc}", flush=True)
        return 1 if failures else 0

    q = Quest(args.serial)
    recs = list_recordings(q)
    if not recs:
        raise SystemExit("[audio] No game audio on the headset. Is settings.ini [VR] record_game_audio = true "
                         "deployed, and was the game played while recording?")
    used: set[str] = set()
    failures = 0
    with tempfile.TemporaryDirectory(prefix="ff7fs_quest_audio_") as tmp_str:
        tmp = Path(tmp_str)
        for video in args.videos:
            print(f"\n[audio] {video.name}", flush=True)
            try:
                vdur, width, height = probe(video)
                vstart = video_start(video, q)
                cover = [r for r in recs if r.start - 15 <= vstart + vdur and r.start + r.duration >= vstart]
                if not cover:
                    raise SystemExit("[audio] No game audio on the headset covers this video's time.")
                rec = max(cover, key=lambda r: min(r.start + r.duration, vstart + vdur) - max(r.start, vstart))
                wav = pull(q, rec, tmp)
                offset, drift = find_offset(video, vdur, wav, vstart - rec.start)
                stereo = not args.no_3d and width >= 2.5 * height
                out = mux(video, wav, offset, drift, vdur, stereo)
                used.add(rec.name)
                print(f"[audio] Done: {out}" + (" (tagged side-by-side 3D)" if stereo else ""), flush=True)
                if stereo and not args.no_vr180:
                    vr180(out)
            except (SystemExit, subprocess.CalledProcessError) as exc:
                failures += 1
                print(exc if isinstance(exc, SystemExit) else f"[audio] Command failed: {exc}", flush=True)

    if used and sys.stdin.isatty():
        names = sorted(used)
        size = sum(r.size for r in recs if r.name in names) / 1e6
        try:
            answer = input(f"\nDelete the game audio used here from the headset ({len(names)} file(s), "
                           f"{size:.0f} MB)? Only if you will not cut more videos from the same session. [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() in ("y", "yes", "s", "sim"):
            for r in recs:
                if r.name in names:
                    cmd = f"rm -f {r.remote_dir}/{r.name}.wav {r.remote_dir}/{r.name}.json"
                    (q.run_as(cmd, check=False) if r.internal else q.run("shell", cmd, check=False))
            print("[audio] Deleted.")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
