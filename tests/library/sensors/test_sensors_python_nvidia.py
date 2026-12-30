# SPDX-License-Identifier: GPL-3.0-or-later
import math
import types
import unittest
from unittest.mock import Mock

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
        self._initialized = sensors_python.GpuNvidia._nvml_initialized
        sensors_python.GpuNvidia._nvml_initialized = False

    def tearDown(self):
        sensors_python.pynvml = self._pynvml
        sensors_python.GpuNvidia._nvml_initialized = self._initialized

    def test_stats_are_averaged_across_gpus(self):
        gib = 1024 ** 3
        sensors_python.pynvml = FakeNvml([(1 * gib, 8 * gib, 10, 40), (3 * gib, 8 * gib, 30, 60)])

        load, memory_percentage, memory_used_mb, memory_total_mb, temperature = sensors_python.GpuNvidia.stats()

        self.assertAlmostEqual(load, 20.0)                    # mean of 10 % and 30 %
        self.assertAlmostEqual(memory_used_mb, 2048.0)       # mean of 1024 and 3072 MiB
        self.assertAlmostEqual(memory_total_mb, 8192.0)
        self.assertAlmostEqual(memory_percentage, 25.0)
        self.assertAlmostEqual(temperature, 50.0)

    def test_v2_excludes_reserved_memory_once(self):
        mib = 1024 ** 2
        fake = FakeNvml([(1296 * mib, 8192 * mib, 20, 50)])
        sensors_python.pynvml = fake
        fake.nvmlMemory_v2 = 2
        fake.nvmlDeviceGetMemoryInfo = Mock(return_value=types.SimpleNamespace(
            used=1024 * mib, reserved=272 * mib, total=8192 * mib))
        self.assertEqual(sensors_python.GpuNvidia.stats(), (20, 12.5, 1024, 8192, 50))
        fake.nvmlDeviceGetMemoryInfo.assert_called_once_with(0, version=2)

    def test_v1_fallback_only_for_unsupported_v2(self):
        class Error(Exception):
            def __init__(self, value):
                self.value = value

        fake = FakeNvml([(0, 1024 ** 3, 20, 50)])
        sensors_python.pynvml = fake
        fake.nvmlMemory_v2 = 2
        fake.NVMLError = Error
        fake.NVML_ERROR_FUNCTION_NOT_FOUND = 13
        fake.NVML_ERROR_NOT_SUPPORTED = 3
        fake.NVML_ERROR_ARGUMENT_VERSION_MISMATCH = 25
        for code in (13, 3, 25):
            fake.nvmlDeviceGetMemoryInfo = Mock(side_effect=[Error(code), types.SimpleNamespace(
                used=0, total=1024 ** 3)])
            self.assertEqual(sensors_python.GpuNvidia.stats(), (20, 0, 0, 1024, 50))
            fake.nvmlDeviceGetMemoryInfo.assert_called_with(0)
        fake.nvmlDeviceGetMemoryInfo = Mock(side_effect=Error(15))
        self.assertTrue(math.isnan(sensors_python.GpuNvidia.stats()[2]))
        fake.nvmlDeviceGetMemoryInfo.assert_called_once_with(0, version=2)

    def test_unavailable_handles_do_not_hide_other_gpus_or_stay_cached(self):
        gib = 1024 ** 3
        fake = FakeNvml([(gib, 8 * gib, 10, 40), (3 * gib, 8 * gib, 30, 60)])
        sensors_python.pynvml = fake
        fake.nvmlDeviceGetHandleByIndex = Mock(side_effect=[
            PermissionError(), 1, OSError(), OSError(), 0, 1])
        self.assertEqual(sensors_python.GpuNvidia.stats(), (30, 37.5, 3072, 8192, 60))
        self.assertTrue(all(math.isnan(v) for v in sensors_python.GpuNvidia.stats()))
        self.assertEqual(sensors_python.GpuNvidia.stats(), (20, 25, 2048, 8192, 50))
        self.assertEqual(fake.init_calls, 1)

    def test_retry_after_transient_init_count_or_empty_device_list(self):
        fake = FakeNvml([(0, 1024 ** 3, 0, 30)], init_error=OSError())
        sensors_python.pynvml = fake
        self.assertFalse(sensors_python.GpuNvidia.is_available())
        fake.init_error = None
        fake.nvmlDeviceGetCount = Mock(side_effect=[OSError(), 0, 1])
        self.assertFalse(sensors_python.GpuNvidia.is_available())
        self.assertFalse(sensors_python.GpuNvidia.is_available())
        self.assertTrue(sensors_python.GpuNvidia.is_available())
        self.assertEqual(fake.init_calls, 2)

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

        sensors_python.GpuNvidia._nvml_initialized = False
        sensors_python.pynvml = None
        self.assertFalse(sensors_python.GpuNvidia.is_available())
        self.assertTrue(all(math.isnan(value) for value in sensors_python.GpuNvidia.stats()))
