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

# Settings of the rev C video face: validation of the optional "video_face" section of config.yaml (the defaults are
# in library/config.py).

from dataclasses import dataclass
from typing import Any, Dict, List, Tuple

from library.lcd.lcd_comm_rev_c_video import FatalError
from library.log import logger

ROW_NAMES = ("CPU", "GPU", "RAM")

Color = Tuple[int, int, int]


@dataclass(frozen=True)
class BarColors:
    """Bar colour by level (%, the distance from the bar's centre line relative to the max bar height): a multi-stop
    gradient, colours are linearly interpolated (sRGB) between the stops, sorted by level and covering 0..100."""
    stops: Tuple[Tuple[float, Color], ...]

    def color(self, v: float) -> Color:
        stops = self.stops
        if v <= stops[0][0]:
            return stops[0][1]
        for (v0, c0), (v1, c1) in zip(stops, stops[1:]):
            if v <= v1:
                f = (v - v0) / (v1 - v0)
                return tuple(int(round(a + (b - a) * f)) for a, b in zip(c0, c1))
        return stops[-1][1]


@dataclass(frozen=True)
class Settings:
    rows: List[str]
    sample_period: float
    remote_dir: str
    remote_prefix: str
    colors: BarColors


LEGACY_COLOR_KEYS = ("BAR_COLOR_LOW", "BAR_COLOR_MID", "BAR_COLOR_HIGH", "BLUE_UNTIL", "YELLOW_FROM",
                     "YELLOW_UNTIL", "RED_FROM")
_legacy_warned = False


def _gradient(data: Dict[str, Any]) -> BarColors:
    v = data.get("BAR_GRADIENT")
    err = "video_face.BAR_GRADIENT must be a list of [level %, [R, G, B]] stops"
    if not isinstance(v, (list, tuple)) or len(v) < 2:
        raise FatalError(f"{err} (at least 2), got {v!r}")
    stops = []
    for stop in v:
        if (not isinstance(stop, (list, tuple)) or len(stop) != 2 or not isinstance(stop[0], (int, float))
                or isinstance(stop[0], bool) or not isinstance(stop[1], (list, tuple))
                or len(stop[1]) != 3 or not all(isinstance(c, int) and not isinstance(c, bool) and 0 <= c <= 255
                                                for c in stop[1])):
            raise FatalError(f"{err} with 3 integers between 0 and 255 per colour, got stop {stop!r}")
        stops.append((float(stop[0]), tuple(stop[1])))
    levels = [lv for lv, _ in stops]
    if any(not 0 <= lv <= 100 for lv in levels):
        raise FatalError(f"video_face.BAR_GRADIENT levels must be between 0 and 100, got {levels!r}")
    if any(b <= a for a, b in zip(levels, levels[1:])):
        raise FatalError(f"video_face.BAR_GRADIENT levels must be strictly increasing, got {levels!r}")
    if levels[0] != 0 or levels[-1] != 100:
        raise FatalError(f"video_face.BAR_GRADIENT must start at level 0 and end at level 100, got {levels!r}")
    return BarColors(tuple(stops))


def _number(data: Dict[str, Any], key: str, low: float, high: float) -> float:
    v = data.get(key)
    if not isinstance(v, (int, float)) or isinstance(v, bool) or not low <= v <= high:
        raise FatalError(f"video_face.{key} must be a number between {low} and {high}, got {v!r}")
    return v


def from_config(data: Dict[str, Any]) -> Settings:
    """Validate the merged video_face configuration (defaults + config.yaml). Raises FatalError with a clear message."""
    rows = data.get("ROWS")
    if not isinstance(rows, (list, tuple)) or not rows:
        raise FatalError(f"video_face.ROWS must be a non-empty list among {', '.join(ROW_NAMES)}, got {rows!r}")
    rows = [str(r).upper() for r in rows]
    if any(r not in ROW_NAMES for r in rows) or len(set(rows)) != len(rows):
        raise FatalError(f"video_face.ROWS must list each of {', '.join(ROW_NAMES)} at most once, got {rows!r}")

    remote_dir = data.get("REMOTE_DIR")
    if not isinstance(remote_dir, str) or not remote_dir.startswith("/"):
        raise FatalError(f"video_face.REMOTE_DIR must be an absolute path of the screen, got {remote_dir!r}")
    if not remote_dir.endswith("/"):
        remote_dir += "/"
    prefix = data.get("REMOTE_PREFIX")
    if not isinstance(prefix, str) or not prefix or "/" in prefix:
        raise FatalError(f"video_face.REMOTE_PREFIX must be a non-empty file name prefix, got {prefix!r}")

    global _legacy_warned
    legacy = [k for k in LEGACY_COLOR_KEYS if k in data]
    if legacy and not _legacy_warned:
        _legacy_warned = True
        logger.warning(f"video_face: {', '.join(legacy)} are no longer used and are ignored, use BAR_GRADIENT instead")
    colors = _gradient(data)
    return Settings(rows, _number(data, "SAMPLE_PERIOD", 0.1, 60), remote_dir, prefix, colors)
