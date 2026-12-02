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

ROW_NAMES = ("CPU", "GPU", "RAM")

Color = Tuple[int, int, int]


@dataclass(frozen=True)
class BarColors:
    """Bar colour by level (%, the distance from the bar's centre line relative to the max bar height; the same
    function maps a level to a colour): solid `low` up to blue_until, blend to `mid` until yellow_from, solid `mid` until
    yellow_until, blend to `high` until red_from, solid `high` above."""
    low: Color
    mid: Color
    high: Color
    blue_until: float
    yellow_from: float
    yellow_until: float
    red_from: float

    def color(self, v: float) -> Color:
        def mix(c0: Color, c1: Color, v0: float, v1: float) -> Color:
            f = (v - v0) / (v1 - v0)
            return tuple(int(round(a + (b - a) * f)) for a, b in zip(c0, c1))

        if v <= self.blue_until:
            return self.low
        if v < self.yellow_from:
            return mix(self.low, self.mid, self.blue_until, self.yellow_from)
        if v <= self.yellow_until:
            return self.mid
        if v < self.red_from:
            return mix(self.mid, self.high, self.yellow_until, self.red_from)
        return self.high


@dataclass(frozen=True)
class Settings:
    rows: List[str]
    sample_period: float
    remote_dir: str
    remote_prefix: str
    colors: BarColors


def _color(data: Dict[str, Any], key: str) -> Color:
    v = data.get(key)
    if (not isinstance(v, (list, tuple)) or len(v) != 3
            or not all(isinstance(c, int) and not isinstance(c, bool) and 0 <= c <= 255 for c in v)):
        raise FatalError(f"video_face.{key} must be a list of 3 integers between 0 and 255, got {v!r}")
    return tuple(v)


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

    colors = BarColors(_color(data, "BAR_COLOR_LOW"), _color(data, "BAR_COLOR_MID"), _color(data, "BAR_COLOR_HIGH"),
                       _number(data, "BLUE_UNTIL", 0, 100), _number(data, "YELLOW_FROM", 0, 100),
                       _number(data, "YELLOW_UNTIL", 0, 100), _number(data, "RED_FROM", 0, 100))
    if not colors.blue_until <= colors.yellow_from <= colors.yellow_until <= colors.red_from:
        raise FatalError("video_face thresholds must satisfy BLUE_UNTIL <= YELLOW_FROM <= YELLOW_UNTIL <= RED_FROM")
    return Settings(rows, _number(data, "SAMPLE_PERIOD", 0.1, 60), remote_dir, prefix, colors)
