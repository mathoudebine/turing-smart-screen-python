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

# Sensor sampling for the rev C video face, through the project's sensor layer (library/sensors) as selected by
# HW_SENSORS in config.yaml, so Nvidia / AMD / Intel (Python libraries) and LibreHardwareMonitor (Windows) all work.

import math
import platform
import threading
import time
from collections import deque
from typing import Any, Callable, Dict, List, Optional

from library.lcd.lcd_comm_rev_c_video import FatalError
from library.log import logger
from library.video_face.render import N_BARS, Value


def select_sensors(hw_sensors: str) -> Any:
    """The sensors module for a HW_SENSORS value, same selection as library/stats.py (imported only when needed,
    because the LibreHardwareMonitor one only exists on Windows)."""
    hw_sensors = str(hw_sensors).upper()
    if hw_sensors == "AUTO":
        hw_sensors = "LHM" if platform.system() == "Windows" else "PYTHON"
    if hw_sensors == "PYTHON":
        import library.sensors.sensors_python as sensors
    elif hw_sensors == "LHM":
        if platform.system() != "Windows":
            raise FatalError("HW_SENSORS: LHM (LibreHardwareMonitor) is only available on Windows")
        import library.sensors.sensors_librehardwaremonitor as sensors
    elif hw_sensors == "STUB":
        import library.sensors.sensors_stub_random as sensors
    elif hw_sensors == "STATIC":
        import library.sensors.sensors_stub_static as sensors
    else:
        raise FatalError(f"Unsupported HW_SENSORS value in config.yaml: {hw_sensors!r}")
    return sensors


class Sampler(threading.Thread):
    """Samples the rows (CPU / GPU / RAM) every `period` seconds into fixed-length histories. A value that cannot be
    read is None ("N/A"); the reason is logged once, not at every sample."""

    def __init__(self, rows: List[str], period: float, sensors: Any):
        super().__init__(daemon=True)
        self.rows = list(rows)
        self.period = period
        self.sensors = sensors
        self.lock = threading.Lock()
        self.hist = [deque(maxlen=N_BARS) for _ in self.rows]
        self.stop_evt = threading.Event()
        self.first_sample = threading.Event()
        self._warned = set()
        self._gpu_available = None  # type: Optional[bool]
        self._readers = {"CPU": self._cpu, "GPU": self._gpu, "RAM": self._ram}  # type: Dict[str, Callable[[], Value]]
        if "CPU" in self.rows:
            self._safe("CPU", lambda: self.sensors.Cpu.percentage(interval=None))  # the first reading is meaningless

    def _warn_once(self, key: str, message: str):
        if key not in self._warned:
            self._warned.add(key)
            logger.warning(message)

    def _safe(self, name: str, fn: Callable[[], float]) -> Value:
        try:
            v = float(fn())
        except Exception as e:
            self._warn_once(name, f"{name} sensor error, showing N/A: {e}")
            return None
        return None if math.isnan(v) else v

    def _cpu(self) -> Value:
        return self._safe("CPU", lambda: self.sensors.Cpu.percentage(interval=None))

    def _ram(self) -> Value:
        return self._safe("RAM", self.sensors.Memory.virtual_percent)

    def _gpu(self) -> Value:
        if self._gpu_available is None:
            try:
                self._gpu_available = bool(self.sensors.Gpu.is_available())
            except Exception as e:
                logger.warning(f"GPU detection failed: {e}")
                self._gpu_available = False
            if not self._gpu_available:
                logger.warning("No supported GPU found with the selected HW_SENSORS: the GPU row shows N/A")
        if not self._gpu_available:
            return None
        return self._safe("GPU", lambda: self.sensors.Gpu.stats()[0])

    def sample(self) -> List[Value]:
        return [self._readers[r]() for r in self.rows]

    def run(self):
        nxt = time.monotonic()
        while not self.stop_evt.is_set():
            vals = self.sample()
            with self.lock:
                for h, v in zip(self.hist, vals):
                    h.append(v)
            self.first_sample.set()
            nxt += self.period
            now = time.monotonic()
            if nxt < now:
                nxt = now + self.period
            self.stop_evt.wait(max(0, nxt - now))

    def snapshot(self) -> List[List[Value]]:
        with self.lock:
            return [list(h) for h in self.hist]

    def stop(self):
        self.stop_evt.set()
