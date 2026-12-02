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

# Driver extension for the rev C 2.1" round screen (480x480) using its built-in video player plus the video overlay:
# a looping video is stored on the screen and decoded by the screen itself, the host only sends small incremental
# overlay updates on top of it. This module only adds to LcdCommRevC (port detection, commands, framing helpers); it
# does not change the behaviour of the existing driver. See res/docs/rev-c-video-face.md for protocol notes.
#
# Protocol credits: incremental overlay updates derive from PR #348 of mathoudebine/turing-smart-screen-python
# (gwendal-h), video overlay initialisation from maylton/turing-smart-screen-video-overlay (both GPL-3.0).

import hashlib
import itertools
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional, Tuple

import numpy as np
import serial

from library.lcd.lcd_comm_rev_c import LcdCommRevC, Command, SubRevision
from library.lcd.rev_c_errors import DeviceError, FatalError, StopRequested, UploadSizeError, VideoFaceError  # noqa: F401
from library.lcd.serialize import chunked
from library.log import logger

SIZE = 480

# The storage for videos on the screen (/root/video/) holds about 1.2 MB: larger uploads are silently truncated
MAX_VIDEO_BYTES = 1_100_000

SERIAL_OPEN_ATTEMPTS = 10
SERIAL_WRITE_TIMEOUT = 10  # seconds
HELLO_ATTEMPTS = 5
UPLOAD_WRITE_PACKETS = 128  # 250-byte packets per serial write during an upload (32 KB)

CMD_LIST, CMD_DELETE, CMD_UPLOAD, CMD_FILE_SIZE, CMD_PLAY = 0x65, 0x66, 0x6F, 0x6E, 0x78
CMD_INIT_OVERLAY = bytes((0xCA, 0xEF, 0x69, 0x00, 0x0E, 0x10))
CMD_OVERLAY_VISIBLE = bytes((0xD0, 0xEF, 0x69, 0x00))
TERMINATOR = b"\xef\x69"


@dataclass
class Status:
    need_resend: Optional[bool]  # None: empty or unparsable reply
    render_cnt: Optional[int]
    text: str

    @property
    def ok(self) -> bool:
        return self.need_resend is False


@dataclass
class UpdateResult:
    status: Status
    payload_bytes: int  # 0 when nothing changed
    seconds: float
    recovered: bool  # the overlay had to be re-initialised


def pad250(data: bytes, fill: int = 0x00) -> bytes:
    """Every write to the screen is a multiple of 250 bytes."""
    data = bytes(data)
    return data + bytes([fill]) * (-len(data) % 250)


def chunk_stream(data: bytes) -> bytes:
    """The screen takes 249 data bytes from each 250-byte packet; the 250th byte is a separator."""
    return b"\x00".join(chunked(bytes(data), 249))


def to_native(rgba: np.ndarray, reverse: bool) -> np.ndarray:
    """Rotate an upright image into the screen's native frame: DISPLAY_REVERSE true -> np.rot90 k=3 (confirmed upright
    on the device), false -> k=1 (derived by adding 180 degrees, not verified on a device)."""
    return np.ascontiguousarray(np.rot90(rgba, 3 if reverse else 1))


def runs(mask_row: np.ndarray, min_gap: int = 1) -> List[Tuple[int, int]]:
    """[(start, end)] of the True runs in a 1-D mask; runs separated by less than min_gap pixels are merged."""
    xs = np.flatnonzero(mask_row)
    if xs.size == 0:
        return []
    br = np.flatnonzero(np.diff(xs) > min_gap)
    return list(zip(xs[np.concatenate(([0], br + 1))].tolist(), (xs[np.concatenate((br, [xs.size - 1]))] + 1).tolist()))


def visible_list(alpha: np.ndarray) -> bytes:
    """Runs `pos(3)=y*480+x, len(2)` of all the pixels with alpha > 0 (native frame)."""
    out = bytearray()
    for y in np.flatnonzero((alpha > 0).any(axis=1)):
        for s, e in runs(alpha[y] > 0):
            out += int(y * SIZE + s).to_bytes(3, "big") + int(e - s).to_bytes(2, "big")
    return bytes(out)


def compress_px(rgba_row: np.ndarray) -> bytes:
    """3 bytes per pixel: B&0xFC | a4>>2, G&0xFC | a4&3, R with a4 = alpha>>4."""
    r, g, b, a = (rgba_row[:, i].astype(np.uint16) for i in range(4))
    a4 = a >> 4
    return np.stack([(b & 0xFC) | (a4 >> 2), (g & 0xFC) | (a4 & 3), r], axis=1).astype(np.uint8).tobytes()


def frame_overlay_update(raw: bytes, count: int, visible_size: int) -> Tuple[bytes, bytes]:
    """(header, body) of one overlay update (UPDATE_BITMAP with the extra visible_size field). Each part must be
    zero-padded to a multiple of 250 bytes when written. Same framing as LcdCommRevC._generate_update_image: the
    terminator is part of the 249-byte chunked data stream."""
    header = (bytes(Command.UPDATE_BITMAP.value) + (len(raw) + 2).to_bytes(3, "big") + bytes(3)
              + count.to_bytes(4, "big") + visible_size.to_bytes(4, "big"))
    return header, chunk_stream(bytes(raw) + TERMINATOR)


def parse_status(text: str) -> Status:
    """'needReSend:0|renderCnt:123' -> Status; need_resend / render_cnt are None if not parseable."""
    m = re.search(r"needReSend:(\d)\|renderCnt:(\d+)", text)
    if not m:
        return Status(None, None, text)
    return Status(m.group(1) == "1", int(m.group(2)), text)


def parse_hello(reply: str) -> Optional[int]:
    """ROM version from a HELLO reply like 'chs_5inch.dev1_rom1.89'; None if the reply is not a valid ID."""
    if not reply.startswith("chs_"):
        return None
    try:
        return int(reply.split(".")[2])
    except (IndexError, ValueError):
        return 0  # valid ID but unknown ROM version


def check_video_size(size: int) -> None:
    """Refuse a video that cannot fit in the storage of the screen, before anything is deleted or written there."""
    if size > MAX_VIDEO_BYTES:
        raise FatalError(f"video is {size} bytes, more than the {MAX_VIDEO_BYTES} bytes the screen can store "
                         f"(/root/video/ holds about 1.2 MB)")


def remote_video_name(prefix: str, data: bytes) -> str:
    return f"{prefix}{hashlib.sha1(data).hexdigest()[:8]}.mp4"


class LcdCommRevCVideo(LcdCommRevC):
    """LcdCommRevC for the 2.1" model with video storage / playback and video overlay commands. Unlike the base
    driver it does not use the update queue (everything is sequential) and raises DeviceError instead of exiting
    when the serial link fails, so the caller can recover."""

    def __init__(self, com_port: str = "AUTO"):
        self._lock = threading.RLock()
        self.stop_requested = lambda: False  # type: Callable[[], bool]
        self.port = None  # type: Optional[str]
        LcdCommRevC.__init__(self, com_port, SIZE, SIZE, None)
        self.sub_revision = SubRevision.REV_2INCH
        self._prev = None  # last overlay image shown (native RGBA)
        self._count = 0  # overlay update count: restarts at 0 after each full overlay init
        self._video = None  # type: Optional[str]
        self._rc = None  # last renderCnt
        self._rc_since = time.monotonic()
        self.stats = dict(updates=0, failures=0, recoveries=0, replays=0)

    def check_stop(self):
        if self.stop_requested():
            raise StopRequested("stop requested")

    # ---- serial link
    def openSerial(self):
        last = "screen not found"
        for attempt in range(1, SERIAL_OPEN_ATTEMPTS + 1):
            port = self.com_port
            if port in (None, "", "AUTO"):
                # Wakes the screen up if needed and finds the awake interface (same detection as the base driver)
                port = self.auto_detect_com_port()
            if port:
                try:
                    self.lcd_serial = serial.Serial(port, 115200, timeout=1, rtscts=True,
                                                    write_timeout=SERIAL_WRITE_TIMEOUT)
                    self.port = port
                    logger.debug(f"Opened {port}")
                    return
                except (serial.SerialException, OSError) as e:
                    last = f"cannot open {port}: {e}"
            logger.warning(f"{last}, retrying ({attempt}/{SERIAL_OPEN_ATTEMPTS})")
            time.sleep(1)
        raise DeviceError(f"cannot open the screen's serial port after {SERIAL_OPEN_ATTEMPTS} attempts ({last})")

    def reconnect(self):
        """Close and reopen the serial port (the port is detected again on AUTO, it can change after a re-enumeration)."""
        with self._lock:
            self.close()
            self.openSerial()

    def close(self):
        try:
            if self.lcd_serial is not None:
                self.lcd_serial.close()
        except (serial.SerialException, OSError):
            pass
        self.lcd_serial = None

    def _write(self, data: bytes, fill: int = 0x00):
        if self.lcd_serial is None:
            raise DeviceError("serial port is closed")
        try:
            self.lcd_serial.write(pad250(data, fill))
        except (serial.SerialException, OSError) as e:  # includes SerialTimeoutException
            raise DeviceError(f"serial write failed: {e}") from e

    def _read(self, timeout: float = 1.0, settle: float = 0.03) -> bytes:
        """Read what the screen sends, until nothing more arrives for `settle` seconds (or `timeout`)."""
        end = time.monotonic() + timeout
        buf = bytearray()
        last = None
        try:
            while time.monotonic() < end:
                n = self.lcd_serial.in_waiting
                if n:
                    buf += self.lcd_serial.read(n)
                    last = time.monotonic()
                elif last and time.monotonic() - last > settle:
                    break
                else:
                    time.sleep(0.002)
        except (serial.SerialException, OSError, AttributeError) as e:
            raise DeviceError(f"serial read failed: {e}") from e
        return bytes(buf)

    def _flush_input(self):
        try:
            self.lcd_serial.reset_input_buffer()
        except (serial.SerialException, OSError, AttributeError) as e:
            raise DeviceError(f"serial error: {e}") from e

    @staticmethod
    def _txt(data: bytes) -> str:
        return data.replace(b"\x00", b"").decode("ascii", "replace")

    @staticmethod
    def _path_cmd(op: int, path: str) -> bytes:
        p = path.encode()
        return bytes((op, 0xEF, 0x69, 0)) + len(p).to_bytes(3, "big") + b"\x00\x00\x00" + p

    # ---- basic commands
    def hello(self, attempts: int = HELLO_ATTEMPTS) -> str:
        """Returns the ID of the screen (e.g. 'chs_5inch.dev1_rom1.89'). Raises DeviceError if it does not answer."""
        with self._lock:
            reply = ""
            for i in range(attempts):
                self._flush_input()
                self._write(bytes(Command.HELLO.value))
                reply = self._txt(self._read(1.0))
                rom = parse_hello(reply)
                if rom is not None:
                    self.rom_version = rom
                    return reply
                if i < attempts - 1:
                    time.sleep(1)
            raise DeviceError(f"no valid reply to HELLO after {attempts} attempts (last: {reply!r})")

    def set_brightness(self, percent: int):
        if not isinstance(percent, (int, float)) or isinstance(percent, bool) or not 0 <= percent <= 100:
            raise FatalError(f"BRIGHTNESS must be between 0 and 100, got {percent!r}")
        with self._lock:
            self._write(bytes(Command.SET_BRIGHTNESS.value) + bytes((int(percent / 100 * 255),)))

    def options(self, mode: int = 0, flip: int = 0, sleep: int = 0):
        with self._lock:
            self._write(bytes(Command.OPTIONS.value) + bytes((mode, 0, flip, sleep)))

    def stop_video(self):
        with self._lock:
            self._write(bytes(Command.STOP_VIDEO.value))

    def soft_reset(self):
        """Stop the video and media playback and discard pending replies (the screen is not rebooted)."""
        with self._lock:
            self.stop_video()
            self._write(bytes(Command.STOP_MEDIA.value))
            self._read(0.5)
            self._flush_input()

    # ---- files
    def list_dir(self, path: str) -> List[str]:
        """File names in a directory of the screen. Note: listing a missing directory creates it."""
        with self._lock:
            self._flush_input()
            self._write(self._path_cmd(CMD_LIST, path))
            text = self._txt(self._read(2.0))
        m = re.search(r"file:(.*)", text)
        return [f for f in (m.group(1).split("/") if m else []) if f]

    def file_size(self, path: str) -> int:
        with self._lock:
            self._flush_input()
            self._write(self._path_cmd(CMD_FILE_SIZE, path))
            text = self._txt(self._read(2.0))
        m = re.search(r"\d+", text)
        return int(m.group()) if m else 0

    def delete(self, path: str):
        with self._lock:
            self._write(self._path_cmd(CMD_DELETE, path))
            self._read(0.3)  # no reply expected

    def upload(self, local: Path, dest: str) -> float:
        """Upload a file (an existing file at `dest` is deleted first) and wait until the screen confirms it.
        Returns the transfer time in seconds. Raises DeviceError on a serial error and UploadSizeError if the screen does not store the whole file."""
        data = Path(local).read_bytes()
        check_video_size(len(data))
        with self._lock:
            if self.file_size(dest):
                self.delete(dest)
            t0 = time.monotonic()
            self._write(self._path_cmd(CMD_UPLOAD, dest) + len(data).to_bytes(4, "little"))
            packets = (chunk + bytes(250 - len(chunk)) for chunk in chunked(data, 249))
            try:
                while True:
                    self.check_stop()
                    piece = b"".join(itertools.islice(packets, UPLOAD_WRITE_PACKETS))
                    if not piece:
                        break
                    self.lcd_serial.write(piece)  # each write has its own timeout (SERIAL_WRITE_TIMEOUT)
                self.lcd_serial.flush()
            except (serial.SerialException, OSError, AttributeError) as e:
                raise DeviceError(f"serial write failed during upload: {e}") from e
            reply = b""
            end = time.monotonic() + 15
            while b"file_rev_done" not in reply.replace(b"\x00", b"") and time.monotonic() < end:
                reply += self._read(0.5)
            seconds = time.monotonic() - t0  # transfer + flash write, not the settling delays below
            time.sleep(0.5)  # img_show_<n> follows file_rev_done: make sure it does not leak into the next reply
            self._read(0.5)
            self._flush_input()
            if self.file_size(dest) != len(data):
                self.delete(dest)  # drop the truncated file
                raise UploadSizeError(f"upload of {dest} failed (screen storage full?): {self._txt(reply)!r}")
            return seconds

    def ensure_video(self, local: Path, remote_dir: str, prefix: str, log=logger.info) -> str:
        """Make sure the video is on the screen as <remote_dir><prefix><hash8>.mp4 and return that path.

        The size is checked before anything is deleted. Older <prefix>* videos are removed only when a new upload is
        needed (the storage only holds about one video), so a correct video already on the screen is never rewritten."""
        local = Path(local)
        data = local.read_bytes()
        check_video_size(len(data))
        name = remote_video_name(prefix, data)
        dest = remote_dir + name
        with self._lock:
            files = self.list_dir(remote_dir)
            stale = [f for f in files if f.startswith(prefix) and f != name]
            if self.file_size(dest) == len(data):
                log(f"{dest} already on the screen")
            else:
                # The storage only holds about one video: the old ones have to go before the new one is written
                for f in stale:
                    log(f"deleting {f} from the screen")
                    self.delete(remote_dir + f)
                stale = []
                log(f"uploading {local.name} ({len(data)} bytes) to {dest}")
                try:
                    seconds = self.upload(local, dest)
                except UploadSizeError as e:  # serial errors are not caught: the caller reconnects
                    log(f"upload failed ({e}), trying once more")
                    try:
                        seconds = self.upload(local, dest)
                    except UploadSizeError as e2:
                        raise FatalError(f"cannot store the video on the screen: {e2}. Free some space in "
                                         f"{remote_dir} or reset the screen. Not retrying, to avoid wearing out "
                                         f"its flash.", exit_code=3) from e2
                log(f"upload took {seconds:.1f} s")
            for f in stale:
                log(f"deleting {f} from the screen")
                self.delete(remote_dir + f)
        return dest

    def play(self, path: str) -> bool:
        """Start looping a stored video. The screen says success even for a missing file, so check the size first."""
        with self._lock:
            if not self.file_size(path):
                return False
            self._flush_input()
            self._write(self._path_cmd(CMD_PLAY, path))
            return "play_video_success" in self._txt(self._read(3.0))

    def start_video(self, path: str, settle: float = 1.0):
        """play() then wait for the player to start. Raises DeviceError if the screen cannot play the file."""
        with self._lock:
            if not self.play(path):
                raise DeviceError(f"could not play {path}")
            time.sleep(settle)
            self._video = path
            self._rc = None
            self._rc_since = time.monotonic()

    # ---- status
    def status(self) -> Status:
        with self._lock:
            self._flush_input()
            self._write(bytes(Command.QUERY_STATUS.value))
            try:
                raw = self.lcd_serial.read(1024)  # reply is always exactly 1024 bytes (1 s timeout if swallowed)
            except (serial.SerialException, OSError, AttributeError) as e:
                raise DeviceError(f"serial read failed: {e}") from e
            st = parse_status(self._txt(raw))
            if st.render_cnt is not None and st.render_cnt != self._rc:
                self._rc = st.render_cnt
                self._rc_since = time.monotonic()
            return st

    def render_stalled(self, timeout: float = 3.0) -> bool:
        """True if a video was started but renderCnt has not increased for `timeout` seconds."""
        return self._video is not None and time.monotonic() - self._rc_since > timeout

    # ---- overlay
    def init_overlay(self, native_rgba: np.ndarray) -> Status:
        """Full overlay init (bitmap + visibility map). Clears needReSend and restarts the update count at 0.
        Raises DeviceError if needReSend is still set afterwards."""
        with self._lock:
            self._write(bytes(Command.PRE_UPDATE_BITMAP.value))
            self._write(bytes(Command.START_DISPLAY_BITMAP.value), fill=0x2C)
            self._write(CMD_INIT_OVERLAY)
            self._write(chunk_stream(native_rgba[..., [2, 1, 0, 3]].tobytes()))
            self._read(2.0)  # seq_png_init_sucess
            vis = bytearray(visible_list(native_rgba[..., 3]))
            if not vis:  # at least one run is required
                vis = bytearray(5)
                vis[4] = 1
            vis += b"\x00" + TERMINATOR
            self._write(pad250(CMD_OVERLAY_VISIBLE + len(vis).to_bytes(3, "big")) + chunk_stream(bytes(vis)))
            self._read(0.2)
            self._prev = native_rgba.copy()
            self._count = 0
            st = self.status()
            if not st.ok:
                raise DeviceError(f"overlay init did not clear needReSend: {st.text!r}")
            return st

    def update_overlay(self, native_rgba: np.ndarray, min_gap: int = 3) -> UpdateResult:
        """Send only the changed pixels as an incremental overlay update. On a bad status the full overlay is
        re-initialised once; DeviceError is raised if that does not work either."""
        with self._lock:
            t0 = time.monotonic()
            cur = native_rgba
            changed = (cur != self._prev).any(axis=2)
            nbytes = 0
            if changed.any():
                rec = bytearray()
                for y in np.flatnonzero(changed.any(axis=1)):
                    for s, e in runs(changed[y], min_gap):
                        rec += (int(y * SIZE + s).to_bytes(3, "big") + int(e - s).to_bytes(2, "big")
                                + compress_px(cur[y, s:e]))
                vis = visible_list(cur[..., 3])
                header, body = frame_overlay_update(bytes(rec) + vis, self._count, len(vis))
                self._write(header)
                self._write(body)
                nbytes = len(rec) + len(vis)
                self.stats["updates"] += 1
            st = self.status()
            recovered = False
            if st.ok:
                if nbytes:
                    self._count += 1
                    self._prev = cur.copy()
            else:
                self.stats["failures"] += 1
                logger.warning(f"overlay status {st.text!r}, re-initialising overlay")
                st = self.init_overlay(cur)  # raises DeviceError if it does not clear the error
                recovered = True
                self.stats["recoveries"] += 1
            return UpdateResult(st, nbytes, time.monotonic() - t0, recovered)
