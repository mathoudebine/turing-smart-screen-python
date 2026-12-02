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

# Rendering of the rev C video face UI: labels, scrolling bar history and percentage of each row, as a straight-alpha
# RGBA layer drawn directly over the video (no backing).

import math
from pathlib import Path
from typing import List, Optional, Sequence

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from library.lcd.lcd_comm_rev_c_video import SIZE
from library.video_face.settings import BarColors

FONT_DIR = Path(__file__).resolve().parent.parent.parent / "res" / "fonts" / "jetbrains-mono"
FONT_BOLD = str(FONT_DIR / "JetBrainsMono-Bold.ttf")
FONT_REG = str(FONT_DIR / "JetBrainsMono-Medium.ttf")

N_BARS = 26
BAR_W, BAR_GAP, BAR_H = 5, 2, 48
ROW_SPACING = 80
LABEL_X = 80
BARS_X = 140  # left edge of the bar strip
PCT_RIGHT = 404  # right edge of the percentage text
UNAVAILABLE_BAR = (90, 100, 115)  # bars of a sensor that is not available

Value = Optional[float]  # None: not available


def row_centres(n: int) -> List[int]:
    """Vertical centre of each row, evenly spaced around the middle of the screen (160 / 240 / 320 for 3 rows)."""
    return [round(SIZE / 2 + (i - (n - 1) / 2) * ROW_SPACING) for i in range(n)]


def clean(v: Value) -> Value:
    return None if v is None or (isinstance(v, float) and math.isnan(v)) else float(v)


def _text_layer(size, x, cy, text, font, color, anchor):
    """Anti-aliased text as straight-alpha RGBA (colour stays pure, only alpha carries the edge). The ink box is
    centred vertically on cy (anchor 'l' or 'r' sets the horizontal side)."""
    l, t, r, b = font.getbbox(text, anchor="l" + "s")
    y = cy - (t + b) / 2  # baseline such that the ink centre sits on cy
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).text((x, y), text, font=font, fill=255, anchor=anchor + "s")
    layer = Image.new("RGBA", size, color + (0,))
    layer.putalpha(mask)
    return layer


def gradient_strip(colors: BarColors) -> np.ndarray:
    """(BAR_H, 3) RGB column for a full-height bar: each pixel row is coloured by its level, the distance from the
    centre line as a % of the max half-height, so the strip is mirror symmetric. A bar is a centred slice of it."""
    half = BAR_H / 2
    levels = [abs(i + 0.5 - half) / half * 100 for i in range(BAR_H)]
    return np.array([colors.color(lv) for lv in levels], np.uint8)


class UiLayer:
    """Upright 480x480 straight-alpha RGBA overlay."""

    def __init__(self, rows: Sequence[str], colors: BarColors):
        self.rows = list(rows)
        self.centres = row_centres(len(self.rows))
        self.colors = colors
        self.strip = gradient_strip(colors)
        self.f_label = ImageFont.truetype(FONT_REG, 26)
        self.f_pct = ImageFont.truetype(FONT_BOLD, 30)

    def render(self, histories: Sequence[Sequence[Value]]) -> np.ndarray:
        bars = np.zeros((SIZE, SIZE, 4), np.uint8)
        text = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
        for label, cy, hist in zip(self.rows, self.centres, histories):
            vals = [clean(v) for v in hist]
            vals = [0.0] * (N_BARS - len(vals)) + vals  # newest on the right
            for k, v in enumerate(vals):
                x = BARS_X + k * (BAR_W + BAR_GAP)
                bh = 2 if v is None else max(2, round(BAR_H * min(max(v, 0), 100) / 100))
                top = cy - bh // 2  # symmetric around the row's centre line
                if v is None:
                    bars[top:top + bh, x:x + BAR_W] = UNAVAILABLE_BAR + (255,)
                else:  # centred slice of the vertical gradient: colour depends on the level, not on the value
                    s = BAR_H // 2 - bh // 2
                    bars[top:top + bh, x:x + BAR_W, :3] = self.strip[s:s + bh, None, :]
                    bars[top:top + bh, x:x + BAR_W, 3] = 255
            pct = "N/A" if vals[-1] is None else f"{round(vals[-1])}%"
            text = Image.alpha_composite(text, _text_layer((SIZE, SIZE), LABEL_X, cy, label, self.f_label,
                                                           (170, 200, 225), "l"))
            text = Image.alpha_composite(text, _text_layer((SIZE, SIZE), PCT_RIGHT, cy, pct, self.f_pct,
                                                           (255, 255, 255), "r"))
        return np.asarray(Image.alpha_composite(Image.fromarray(bars, "RGBA"), text))


def blend(frame_rgb: np.ndarray, rgba: np.ndarray) -> np.ndarray:
    a = rgba[..., 3:4].astype(np.float32) / 255.0
    return (frame_rgb * (1 - a) + rgba[..., :3] * a).astype(np.uint8)
