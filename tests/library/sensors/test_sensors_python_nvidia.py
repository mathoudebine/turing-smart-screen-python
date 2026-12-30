# SPDX-License-Identifier: GPL-3.0-or-later
import math
import types
import unittest

from library.sensors import sensors_python


class FakeNvml:
    """Minimal stand-in for the pynvml device API."""

    NVML_TEMPERATURE_GPU = 0

    def __init__(self, devices, init_error=None):
        self.devices = devices        # list of (used_bytes, total_bytes, gpu_load_%, temperature_c)
        self.init_error = init_error
        self.init_calls = 0

    def nvmlInit(self):
        self.init_calls += 1
        if self.init_error:
            raise self.init_error

    def nvmlDeviceGetCount(self):
        return len(self.devices)

    def nvmlDeviceGetHandleByIndex(self, index):
        return index

    def nvmlDeviceGetMemoryInfo(self, device):
        used, total, _, _ = self.devices[device]
        return types.SimpleNamespace(used=used, total=total)

    def nvmlDeviceGetUtilizationRates(self, device):
        return types.SimpleNamespace(gpu=self.devices[device][2])

    def nvmlDeviceGetTemperature(self, device, sensor):
        return self.devices[device][3]


class TestGpuNvidia(unittest.TestCase):
    def setUp(self):
        self._pynvml = sensors_python.pynvml
        sensors_python.GpuNvidia._nvml_devices = None

    def tearDown(self):
        sensors_python.pynvml = self._pynvml
        sensors_python.GpuNvidia._nvml_devices = None

    def test_stats_are_averaged_across_gpus(self):
        gib = 1024 ** 3
        sensors_python.pynvml = FakeNvml([(1 * gib, 8 * gib, 10, 40), (3 * gib, 8 * gib, 30, 60)])

        load, memory_percentage, memory_used_mb, memory_total_mb, temperature = sensors_python.GpuNvidia.stats()

        self.assertAlmostEqual(load, 20.0)                    # mean of 10 % and 30 %
        self.assertAlmostEqual(memory_used_mb, 2048.0)       # mean of 1024 and 3072 MiB
        self.assertAlmostEqual(memory_total_mb, 8192.0)
        self.assertAlmostEqual(memory_percentage, 25.0)
        self.assertAlmostEqual(temperature, 50.0)

    def test_nvml_is_initialized_once(self):
        fake = FakeNvml([(0, 1024 ** 3, 0, 30)])
        sensors_python.pynvml = fake

        self.assertTrue(sensors_python.GpuNvidia.is_available())
        sensors_python.GpuNvidia.stats()
        sensors_python.GpuNvidia.stats()
        self.assertEqual(fake.init_calls, 1)

    def test_missing_nvml_or_driver_gives_nan_and_unavailable(self):
        sensors_python.pynvml = FakeNvml([], init_error=OSError("no NVIDIA driver"))
        self.assertFalse(sensors_python.GpuNvidia.is_available())
        self.assertTrue(all(math.isnan(value) for value in sensors_python.GpuNvidia.stats()))

        sensors_python.GpuNvidia._nvml_devices = None
        sensors_python.pynvml = None
        self.assertFalse(sensors_python.GpuNvidia.is_available())
        self.assertTrue(all(math.isnan(value) for value in sensors_python.GpuNvidia.stats()))
