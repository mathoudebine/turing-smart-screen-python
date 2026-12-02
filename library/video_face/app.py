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

# Rev C video face: runs the animated face on the 2.1" round rev C screen using the screen's NATIVE video player. The
# animated background (flame ring + sparkles, see video.py) loops on the screen by itself, and this program only draws
# the live CPU / GPU / RAM rows (labels, scrolling bar history, %) as small incremental video-overlay updates.
#
# Exit codes: 0 clean stop, 1 screen not reachable at startup, 2 configuration / unsupported screen / video problem,
# 3 the video could not be stored on the screen. Codes 2 and 3 will not fix themselves, so a service manager should
# not restart on them (they are reported with a clear message and nothing is rewritten on the screen).

import argparse
import signal
import sys
import threading
import time
from pathlib import Path
from typing import List, Optional

import numpy as np
from PIL import Image

from library.lcd.lcd_comm_rev_c_video import LcdCommRevCVideo, to_native
from library.lcd.rev_c_errors import DeviceError, FatalError, StopRequested
from library.log import logger
from library.video_face.render import N_BARS, UiLayer, blend
from library.video_face.sampler import Sampler, select_sensors
from library.video_face.settings import Settings, from_config
from library.video_face.video import FPS, ensure_video, encode, iter_loop_frames

STATS_PERIOD = 60.0
BACKOFF_MAX = 30.0
STABLE_AFTER = 60.0  # seconds without error before the backoff delay goes back to its minimum
TESTED_ROM = 89


def sweep_histories(t: float, seconds: float, n_rows: int, period: float) -> List[List[float]]:
    """Preview-only fake load: each row's newest value ramps 0 -> 100 % (rows with different curves) and the
    history holds the earlier part of the ramp, so every bar colour shows."""
    out = []
    for r in range(n_rows):
        hist = []
        for j in range(N_BARS):
            tt = t - (N_BARS - 1 - j) * period
            u = (tt + N_BARS * period) / (N_BARS * period + seconds)
            hist.append(100 * min(max(u, 0.0), 1.0) ** (1.0 + 0.4 * r))
        out.append(hist)
    return out


def preview(path: str, settings: Settings, seconds: float = 3.0):
    """Composite the video and the UI with a fake load into a GIF or MP4; the screen is not used."""
    ui = UiLayer(settings.rows, settings.colors)
    frames = []
    for i, fr in enumerate(iter_loop_frames()):
        if i >= int(seconds * FPS):
            break
        hist = sweep_histories(i / FPS, seconds, len(settings.rows), settings.sample_period)
        frames.append(blend(fr, ui.render(hist)))
    if path.lower().endswith(".mp4"):
        encode(iter(frames), Path(path), False, crf=18, rotate=False)
    else:
        ims = [Image.fromarray(f) for f in frames]
        ims[0].save(path, save_all=True, append_images=ims[1:], duration=int(1000 / FPS), loop=0)
    print(f"wrote {path} ({len(frames)} frames)")


def check_screen_config(config) -> bool:
    """Refuse anything but a 2.1" rev C screen (the hello reply of the 2.1" is 'chs_5inch', so the model comes from
    config.yaml). Returns DISPLAY_REVERSE."""
    disp = config.CONFIG_DATA["display"]
    if disp.get("REVISION") != "C":
        raise FatalError(f"video-face-rev-c.py only supports REVISION: C (2.1\" round screen), config.yaml has "
                         f"{disp.get('REVISION')!r}")
    size = config.THEME_DATA["display"].get("DISPLAY_SIZE")
    if size != '2.1"':
        raise FatalError(f"video-face-rev-c.py needs the 2.1\" (480x480) screen: select a 2.1\" theme (such as 26) "
                         f"in config.yaml, THEME has size {size!r}")
    return bool(disp.get("DISPLAY_REVERSE", False))


def install_signal_handlers(stop: threading.Event):
    for name in ("SIGTERM", "SIGINT"):
        sig = getattr(signal, name, None)
        if sig is not None:
            try:
                signal.signal(sig, lambda *_: stop.set())
            except (ValueError, OSError):  # not in the main thread / not supported
                pass


class Face:
    """The running face: brings the screen up and keeps the overlay updated, recovering from serial errors."""

    def __init__(self, config, settings: Settings, reverse: bool, video: Path, sampler: Sampler):
        self.config = config
        self.settings = settings
        self.reverse = reverse
        self.video = video
        self.sampler = sampler
        self.ui = UiLayer(settings.rows, settings.colors)
        self.dev = None  # type: Optional[LcdCommRevCVideo]

    def native(self) -> np.ndarray:
        return to_native(self.ui.render(self.sampler.snapshot()), self.reverse)

    def ensure_and_play(self) -> None:
        s = self.settings
        # The video file may have been removed from the cache since startup: rebuild it, size-checked
        self.video = ensure_video(self.reverse, out=self.video)
        dest = self.dev.ensure_video(self.video, s.remote_dir, s.remote_prefix, logger.info)
        self.dev.start_video(dest)  # waits for the player like at startup

    def bring_up(self, first: bool):
        """Hello, reset, brightness, video on the screen and playing, overlay initialised."""
        dev, disp = self.dev, self.config.CONFIG_DATA["display"]
        dev.check_stop()  # shutdown stays prompt: the stop flag is checked between the steps (and upload chunks)
        hello = dev.hello()
        dev.check_stop()
        logger.info(f"Screen: {hello} on {dev.port}")
        if dev.rom_version != TESTED_ROM:
            logger.warning(f"ROM version {dev.rom_version}: only ROM {TESTED_ROM} was tested with the video face")
        if not first or disp.get("RESET_ON_STARTUP", True):
            dev.soft_reset()  # the screen is not rebooted
        else:
            dev.stop_video()
        dev.check_stop()
        dev.set_brightness(disp.get("BRIGHTNESS", 50))
        dev.options(0, 0, 0)
        dev.check_stop()
        self.ensure_and_play()
        dev.check_stop()
        self.sampler.first_sample.wait(2 * self.settings.sample_period + 1)
        dev.check_stop()
        st = dev.init_overlay(self.native())
        logger.info(f"Overlay initialised: needReSend={st.need_resend} renderCnt={st.render_cnt}")

    def replay(self):
        """renderCnt stopped increasing: put the video back (re-uploading it if it is gone) and the overlay."""
        logger.warning("renderCnt is not increasing, restarting the video")
        self.dev.stats["replays"] += 1
        self.ensure_and_play()
        self.dev.init_overlay(self.native())

    def run(self, stop: threading.Event):
        s = self.settings
        self.dev = LcdCommRevCVideo(self.config.CONFIG_DATA["config"].get("COM_PORT", "AUTO"))
        self.dev.stop_requested = stop.is_set
        self.bring_up(first=True)

        connected = True
        backoff, last_error = 1.0, 0.0
        t_stats = time.monotonic()
        n0 = dict(self.dev.stats)
        rc_last, rc_gain, lat = None, 0, []
        nxt = time.monotonic() + s.sample_period
        while not stop.is_set():
            if not connected:
                if stop.wait(backoff):
                    break
                try:
                    self.dev.reconnect()
                    self.bring_up(first=False)
                except StopRequested:
                    break
                except DeviceError as e:
                    backoff = min(backoff * 2, BACKOFF_MAX)
                    last_error = time.monotonic()
                    logger.error(f"Cannot recover the screen: {e}. Next try in {backoff:.0f} s")
                    continue
                connected, rc_last = True, None
                self.dev.stats["recoveries"] += 1
                logger.info("Screen recovered")
                nxt = time.monotonic() + s.sample_period
            if stop.wait(max(0, nxt - time.monotonic())):
                break
            now = time.monotonic()
            nxt += s.sample_period
            if nxt < now:  # behind schedule (slow update, suspend...): do not accumulate lag
                nxt = now + s.sample_period
            try:
                res = self.dev.update_overlay(self.native())
                if res.payload_bytes:
                    lat.append(res.seconds)
                rc = res.status.render_cnt
                if rc is not None:
                    if rc_last is not None and rc >= rc_last:
                        rc_gain += rc - rc_last
                    rc_last = rc
                if self.dev.render_stalled():
                    self.replay()
                    rc_last = None
            except DeviceError as e:
                connected = False
                self.dev.stats["failures"] += 1
                last_error = time.monotonic()
                logger.error(f"Screen error: {e}. Reconnecting in {backoff:.0f} s")
                continue
            now = time.monotonic()
            if backoff > 1.0 and now - last_error > STABLE_AFTER:
                backoff = 1.0
            if now - t_stats >= STATS_PERIOD:
                st = {k: self.dev.stats[k] - n0[k] for k in n0}
                logger.info(f"video face: updates={st['updates']} failures={st['failures']} "
                            f"recoveries={st['recoveries']} replays={st['replays']} "
                            f"renderCnt={rc_gain / (now - t_stats):.1f}/s "
                            f"latency avg={1000 * np.mean(lat) if lat else 0:.0f} ms "
                            f"max={1000 * max(lat, default=0):.0f} ms")
                t_stats, n0, rc_gain, lat = now, dict(self.dev.stats), 0, []


def run_screen(config, settings: Settings):
    reverse = check_screen_config(config)
    video = ensure_video(reverse)  # builds it if needed (ffmpeg), before the screen is touched
    stop = threading.Event()
    install_signal_handlers(stop)
    sampler = None
    face = None
    try:
        sampler = Sampler(settings.rows, settings.sample_period,
                          select_sensors(config.CONFIG_DATA["config"].get("HW_SENSORS", "AUTO")))
        sampler.start()
        face = Face(config, settings, reverse, video, sampler)
        face.run(stop)
    finally:
        if sampler is not None:
            sampler.stop()
        if face is not None and face.dev is not None:
            face.dev.close()
        logger.info("video face stopped (the video keeps looping on the screen)")


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Animated video face for the 2.1\" round rev C screen")
    ap.add_argument("--preview", metavar="OUT.gif|OUT.mp4",
                    help="composite 3 s with a fake load into a GIF or MP4, the screen is not used")
    ap.add_argument("--rebuild-video", action="store_true", help="rebuild the cached loop video and exit")
    args = ap.parse_args(argv)

    from library import config  # loads config.yaml and the theme
    try:
        settings = from_config(config.VIDEO_FACE_DATA)
        if args.preview:
            preview(args.preview, settings)
        elif args.rebuild_video:
            reverse = bool(config.CONFIG_DATA["display"].get("DISPLAY_REVERSE", False))
            print(ensure_video(reverse, rebuild=True))
        else:
            run_screen(config, settings)
    except StopRequested:
        logger.info("stopped during startup")
        return 0
    except FatalError as e:
        logger.error(str(e))
        return e.exit_code
    except DeviceError as e:
        logger.error(f"Screen not reachable: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
