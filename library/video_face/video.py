# SPDX-License-Identifier: GPL-3.0-or-later
#
# turing-smart-screen-python - a Python system monitor and library for USB-C displays like Turing Smart Screen or XuanFang
# https://github.com/mathoudebine/turing-smart-screen-python/
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

# Procedural animated background of the rev C video face (dark navy background + flame ring + sparkles, no UI) and its
# encoding for the built-in video player of the screen. The video is 480x480, 30 fps, 240 frames (8 s). The ring uses
# integer wave cycles per loop and the sparkles are periodic over the loop, so the seam is invisible.
#
# The file is pre-rotated with ffmpeg because the screen plays videos in its native orientation:
#   DISPLAY_REVERSE: true  -> transpose=1 (90 deg clockwise; confirmed upright on a device)
#   DISPLAY_REVERSE: false -> transpose=2 (90 deg counter-clockwise = the above + 180 deg; derived, not verified)

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Iterator, Optional

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from library.lcd.lcd_comm_rev_c_video import MAX_VIDEO_BYTES, FatalError
from library.log import logger

SIZE = 480
CENTER = SIZE / 2
SS = 2  # supersampling for strand drawing

FPS = 30
LOOP_FRAMES = 240
VIDEO_VERSION = 2
N_SPARKLES = 40
# The screen only stores about 1.2 MB: the video is re-encoded at a higher CRF until it fits MAX_VIDEO_BYTES
CRF_LADDER = (25, 27, 29, 31, 33)

# (colour, base radius offset, line width at 1x) -- sampled from the theme 26 ring
STRANDS = [
    ((70, 190, 240), -2, 1.6),
    ((20, 130, 215), 6, 1.6),
    ((120, 215, 255), -10, 1.2),
    ((10, 90, 190), 12, 2.0),
    ((40, 160, 230), -6, 1.4),
    ((150, 225, 255), 2, 1.0),
    ((15, 110, 200), -14, 1.8),
]
R0 = 214.0


def build_background() -> np.ndarray:
    """Dark navy radial gradient with a faint, static dot texture. Returns HxWx3 uint8."""
    yy, xx = np.mgrid[0:SIZE, 0:SIZE].astype(np.float32)
    d = np.hypot(xx - CENTER + 0.5, yy - CENTER + 0.5) / (SIZE / 2)
    t = np.clip(d, 0, 1.2)
    centre = np.array([12, 18, 62], np.float32)
    edge = np.array([6, 7, 34], np.float32)
    bg = centre + (edge - centre) * (t[..., None] ** 1.5)
    bg[d > 1.0] = edge

    rng = np.random.default_rng(26)
    n = 900
    ang = rng.uniform(0, 2 * np.pi, n)
    rad = np.sqrt(rng.uniform(0, 1, n)) * (R0 - 22)
    px = np.clip((CENTER + rad * np.cos(ang)).astype(int), 0, SIZE - 1)
    py = np.clip((CENTER + rad * np.sin(ang)).astype(int), 0, SIZE - 1)
    boost = rng.uniform(8, 26, n)[:, None] * np.array([0.35, 0.8, 1.0], np.float32)
    bg[py, px] += boost
    return np.clip(bg, 0, 255).astype(np.uint8)


def build_background() -> np.ndarray:
    """Dark navy radial gradient with a faint, static dot texture. Returns HxWx3 uint8."""
    yy, xx = np.mgrid[0:SIZE, 0:SIZE].astype(np.float32)
    d = np.hypot(xx - CENTER + 0.5, yy - CENTER + 0.5) / (SIZE / 2)
    t = np.clip(d, 0, 1.2)
    centre = np.array([12, 18, 62], np.float32)
    edge = np.array([6, 7, 34], np.float32)
    bg = centre + (edge - centre) * (t[..., None] ** 1.5)
    bg[d > 1.0] = edge

    rng = np.random.default_rng(26)
    n = 900
    ang = rng.uniform(0, 2 * np.pi, n)
    rad = np.sqrt(rng.uniform(0, 1, n)) * (R0 - 22)
    px = np.clip((CENTER + rad * np.cos(ang)).astype(int), 0, SIZE - 1)
    py = np.clip((CENTER + rad * np.sin(ang)).astype(int), 0, SIZE - 1)
    boost = rng.uniform(8, 26, n)[:, None] * np.array([0.35, 0.8, 1.0], np.float32)
    bg[py, px] += boost
    return np.clip(bg, 0, 255).astype(np.uint8)


def _strand_points(base, amps, ks, phis, ns, t, scale, period):
    th = np.linspace(0, 2 * np.pi, 720, endpoint=True)
    r = np.full_like(th, base)
    for a, k, ph, n in zip(amps, ks, phis, ns):
        r += a * np.sin(k * th + ph + 2 * np.pi * n * t / period)
    c = CENTER * scale
    return [(c + rr * scale * np.cos(tt), c + rr * scale * np.sin(tt)) for rr, tt in zip(r, th)]


def _strand_params():
    """Per-strand (base radius, amplitudes, lobe counts, phases, integer cycles per loop). Integer cycles per loop keep
    the loop seamless."""
    rng = np.random.default_rng(11)
    params = []
    for _color, off, _w in STRANDS:
        ks = list(rng.choice([2, 3, 4, 5, 6, 7], size=3, replace=False)) + [int(rng.choice([9, 11, 13]))]
        amps = [rng.uniform(4.5, 9.0) / (1 + 0.1 * k) for k in ks[:3]] + [rng.uniform(1.2, 2.4)]
        phis = rng.uniform(0, 2 * np.pi, 4)
        ns = [int(rng.choice([-1, 1]) * rng.integers(3, 8)) for _ in ks[:3]] + [int(rng.choice([-1, 1]) * rng.integers(10, 21))]
        params.append((R0 + off, amps, ks, phis, ns))
    return params


def render_ring_frame(f: int, params, period: int) -> np.ndarray:
    """One additive RGB ring frame (HxWx3 uint8) for loop position f of `period` frames."""
    layer = Image.new("RGB", (SIZE * SS, SIZE * SS), (0, 0, 0))
    draw = ImageDraw.Draw(layer)
    for (color, _off, w), (base, amps, ks, phis, ns) in zip(STRANDS, params):
        pts = _strand_points(base, amps, ks, phis, ns, f, SS, period)
        draw.line(pts, fill=color, width=max(1, round(w * SS)), joint="curve")
    sharp = layer.resize((SIZE, SIZE), Image.LANCZOS)
    glow = sharp.filter(ImageFilter.GaussianBlur(5))
    wide = sharp.filter(ImageFilter.GaussianBlur(1.0))
    out = (np.asarray(sharp, np.float32) * 0.85 + np.asarray(wide, np.float32) * 0.5
           + np.asarray(glow, np.float32) * 2.2)
    return np.clip(out, 0, 255).astype(np.uint8)


def iter_ring_frames(n_frames: int):
    """Yield n_frames seamlessly looping ring frames one by one (low memory)."""
    params = _strand_params()
    for f in range(n_frames):
        yield render_ring_frame(f, params, n_frames)


class LoopSparkles:
    """Deterministic twinkling particles that repeat exactly every loop. Sparkle i twinkles m_i times per loop
    (period = loop / m_i) and takes a new, precomputed position on each twinkle."""

    def __init__(self, n=N_SPARKLES, seed=5):
        rng = np.random.default_rng(seed)
        self.m = rng.integers(2, 6, n)  # twinkles per loop -> period 1.6 .. 4 s
        self.phase = rng.uniform(0, 1, n)
        self.peak = rng.uniform(0.5, 0.95, n)
        self.pos = []
        for m in self.m:
            r = np.sqrt(rng.uniform(0.02, 1.0, m)) * 205
            a = rng.uniform(0, 2 * np.pi, m)
            xs = (CENTER + r * np.cos(a)).astype(int)
            ys = (CENTER + r * np.sin(a)).astype(int)
            self.pos.append(list(zip(xs.tolist(), ys.tolist())))
        yy, xx = np.mgrid[-4:5, -4:5]
        d2 = xx ** 2 + yy ** 2
        self.sprite = np.clip(np.exp(-d2 / 6.0) * 0.5 + (d2 <= 1) * 1.0, 0, 1).astype(np.float32)
        self.color = np.array([150, 205, 255], np.float32)

    def draw(self, frame: np.ndarray, f: int):
        """Add sparkles for loop frame f (0..LOOP_FRAMES-1) to an int16 HxWx3 frame."""
        for i in range(len(self.m)):
            u = f / LOOP_FRAMES * self.m[i] + self.phase[i]
            cyc = int(u)
            ph = u - cyc
            b = np.sin(np.pi * ph) ** 2 * self.peak[i]
            if b < 0.02:
                continue
            x, y = self.pos[i][cyc % self.m[i]]
            frame[y - 4:y + 5, x - 4:x + 5] += (self.sprite[..., None] * self.color * b).astype(np.int16)


def iter_loop_frames():
    """Yield the LOOP_FRAMES upright RGB uint8 frames of the background loop."""
    bg = build_background().astype(np.int16)
    sparkles = LoopSparkles()
    for f, ring in enumerate(iter_ring_frames(LOOP_FRAMES)):
        frame = np.minimum(bg + ring, 255).astype(np.int16)  # ring is additive
        sparkles.draw(frame, f)
        yield np.clip(frame, 0, 255).astype(np.uint8)


def rotation_filter(reverse: bool) -> str:
    return "transpose=1" if reverse else "transpose=2"


def user_cache_dir() -> Path:
    """Per-user cache directory of the generated assets (not the source tree)."""
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches"
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "turing-smart-screen-python"


def cache_path(reverse: bool, cache_dir: Optional[Path] = None) -> Path:
    return (cache_dir or user_cache_dir()) / f"video_face_v{VIDEO_VERSION}_{'rev' if reverse else 'norev'}.mp4"


def require_ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if not exe:
        raise FatalError("ffmpeg was not found on the PATH. It is needed once to build the video of the screen "
                         "(libx264 required): install it (e.g. 'apt install ffmpeg', 'brew install ffmpeg', "
                         "'winget install ffmpeg') and run again.")
    return exe


def encode(frames: Iterator[np.ndarray], out: Path, reverse: bool, crf: int, rotate: bool = True, fps: int = FPS):
    """Pipe upright RGB frames into ffmpeg (libx264, yuv420p, +faststart)."""
    vf = (rotation_filter(reverse) + "," if rotate else "") + "format=yuv420p"
    cmd = [require_ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{SIZE}x{SIZE}", "-r", str(fps), "-i", "-", "-vf", vf, "-c:v", "libx264", "-profile:v", "main",
           "-pix_fmt", "yuv420p", "-crf", str(crf), "-preset", "slow", "-g", str(fps), "-an",
           "-movflags", "+faststart", "-f", "mp4", str(out)]
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as e:
        raise FatalError(f"cannot run ffmpeg: {e}") from e
    try:
        try:
            for fr in frames:
                proc.stdin.write(np.ascontiguousarray(fr).tobytes())
        except BrokenPipeError:
            pass  # ffmpeg exited early: its error output is reported below
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass
        err = proc.stderr.read().decode(errors="replace").strip()
        if proc.wait() != 0:
            raise FatalError(f"ffmpeg failed: {err or 'no error output'}")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        proc.stderr.close()


def build_video(out: Path, reverse: bool) -> Path:
    """Encode the loop into `out` (atomically), re-encoding at a higher CRF until it fits the storage of the
    screen. Leaves no partial file behind. Raises FatalError if it cannot be made small enough."""
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp.mp4")
    try:
        for crf in CRF_LADDER:
            logger.info(f"Encoding the video face loop (CRF {crf})...")
            encode(iter_loop_frames(), tmp, reverse, crf)
            size = tmp.stat().st_size
            if size <= MAX_VIDEO_BYTES:
                tmp.replace(out)
                return out
            logger.warning(f"video is {size} bytes, more than {MAX_VIDEO_BYTES}: trying a higher CRF")
        raise FatalError(f"cannot encode the video within {MAX_VIDEO_BYTES} bytes (the screen stores about 1.2 MB)")
    finally:
        if tmp.exists():
            tmp.unlink()


def ensure_video(reverse: bool, rebuild: bool = False, out: Optional[Path] = None) -> Path:
    """Path of the encoded loop, built if missing, if too large for the screen, or if `rebuild` is set."""
    out = Path(out) if out else cache_path(reverse)
    if not rebuild and out.exists() and 0 < out.stat().st_size <= MAX_VIDEO_BYTES:
        return out
    return build_video(out, reverse)
