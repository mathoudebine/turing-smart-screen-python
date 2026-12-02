import unittest

import numpy as np

from library.lcd.lcd_comm_rev_c_video import (
    LcdCommRevCVideo, DeviceError, FatalError, MAX_VIDEO_BYTES, check_video_size, compress_px, frame_overlay_update,
    parse_hello, parse_status, remote_video_name, runs, to_native, visible_list, SIZE)

from .test_lcd_comm_rev_c_update_framing import device_parse


class FakeSerial:
    """Scripted serial port: records the writes, answers QUERY_STATUS (cf ef 69 ...) with the next scripted text."""

    def __init__(self, statuses=()):
        self.writes = []
        self.statuses = list(statuses)
        self.pending = b""
        self.in_waiting = 0
        self.write_timeout = 10

    def write(self, data):
        self.writes.append(bytes(data))
        if bytes(data)[:3] == bytes.fromhex("cfef69"):
            text = self.statuses.pop(0) if self.statuses else "needReSend:0|renderCnt:1"
            self.pending = text.encode().ljust(1024, b"\x00")

    def read(self, n=1):
        data, self.pending = self.pending[:n], self.pending[n:]
        return data

    def flush(self):
        pass

    def reset_input_buffer(self):
        self.pending = b""

    def close(self):
        pass


class TestableDriver(LcdCommRevCVideo):
    def __init__(self, statuses=()):
        self._fake = FakeSerial(statuses)
        super().__init__("AUTO")

    def openSerial(self):
        self.lcd_serial = self._fake

    def _read(self, timeout=1.0, settle=0.03):
        return b""  # the scripted replies only answer QUERY_STATUS: do not wait for the others


def overlay(value, size=SIZE):
    img = np.zeros((size, size, 4), np.uint8)
    img[10:14, 20:50] = (value, 2, 3, 255)
    return img


class TestPureHelpers(unittest.TestCase):
    def test_parse_status(self):
        st = parse_status("needReSend:0|renderCnt:123")
        self.assertTrue(st.ok)
        self.assertEqual((st.need_resend, st.render_cnt), (False, 123))
        st = parse_status("needReSend:1|renderCnt:5")
        self.assertFalse(st.ok)
        self.assertTrue(st.need_resend)
        for bad in ("", "garbage", "needReSend:0"):
            st = parse_status(bad)
            self.assertFalse(st.ok)
            self.assertIsNone(st.need_resend)
            self.assertIsNone(st.render_cnt)

    def test_parse_hello(self):
        self.assertEqual(parse_hello("chs_5inch.dev1_rom1.89"), 89)
        self.assertEqual(parse_hello("chs_5inch"), 0)
        self.assertIsNone(parse_hello(""))
        self.assertIsNone(parse_hello("xyz"))

    def test_size_guard(self):
        check_video_size(MAX_VIDEO_BYTES)
        with self.assertRaises(FatalError) as ctx:
            check_video_size(MAX_VIDEO_BYTES + 1)
        self.assertEqual(ctx.exception.exit_code, 2)

    def test_remote_name_depends_on_content(self):
        a, b = remote_video_name("p_", b"abc"), remote_video_name("p_", b"abd")
        self.assertTrue(a.startswith("p_") and a.endswith(".mp4"))
        self.assertNotEqual(a, b)
        self.assertEqual(a, remote_video_name("p_", b"abc"))

    def test_runs(self):
        mask = np.array([0, 1, 1, 0, 0, 1, 0, 0, 0, 1], bool)
        self.assertEqual(runs(mask), [(1, 3), (5, 6), (9, 10)])
        self.assertEqual(runs(mask, min_gap=3), [(1, 6), (9, 10)])  # gaps of 2 are merged
        self.assertEqual(runs(np.zeros(5, bool)), [])

    def test_visible_list(self):
        alpha = np.zeros((SIZE, SIZE), np.uint8)
        alpha[2, 3:6] = 1
        alpha[2, 10] = 255
        alpha[7, 0:2] = 9
        expected = ((2 * SIZE + 3).to_bytes(3, "big") + (3).to_bytes(2, "big")
                    + (2 * SIZE + 10).to_bytes(3, "big") + (1).to_bytes(2, "big")
                    + (7 * SIZE).to_bytes(3, "big") + (2).to_bytes(2, "big"))
        self.assertEqual(visible_list(alpha), expected)
        self.assertEqual(visible_list(np.zeros((SIZE, SIZE), np.uint8)), b"")

    def test_compress_px(self):
        row = np.array([[0x11, 0x22, 0x33, 0xF0], [0xFF, 0xFF, 0xFF, 0x00]], np.uint8)  # R, G, B, A
        a4 = 0xF0 >> 4
        self.assertEqual(compress_px(row), bytes((0x33 & 0xFC | a4 >> 2, 0x22 & 0xFC | a4 & 3, 0x11,
                                                  0xFC, 0xFC, 0xFF)))

    def test_to_native(self):
        img = np.arange(2 * 3 * 4, dtype=np.uint8).reshape(2, 3, 4)
        self.assertTrue(np.array_equal(to_native(img, True), np.rot90(img, 3)))
        self.assertTrue(np.array_equal(to_native(img, False), np.rot90(img, 1)))
        self.assertTrue(to_native(img, True).flags["C_CONTIGUOUS"])

    def test_overlay_update_framing(self):
        header, body = frame_overlay_update(b"x" * 10, 5, 7)
        self.assertEqual(header, bytes.fromhex("cc ef 69 00") + (12).to_bytes(3, "big") + bytes(3)
                         + (5).to_bytes(4, "big") + (7).to_bytes(4, "big"))
        for n in list(range(1, 600)) + [1991, 1992, 227000, 227001]:
            raw = bytes((i * 11 + 1) % 253 for i in range(n))
            _, body = frame_overlay_update(raw, 0, 0)
            self.assertEqual(device_parse(body, n + 2), raw + b"\xef\x69", n)


class TestDriver(unittest.TestCase):
    def test_set_brightness_validation(self):
        dev = TestableDriver()
        for bad in (-1, 101, None, "50", True):
            with self.assertRaises(FatalError):
                dev.set_brightness(bad)
        self.assertEqual(dev._fake.writes, [])
        dev.set_brightness(100)
        self.assertEqual(dev._fake.writes[0][10], 255)

    def test_ensure_video_refuses_oversized_file_before_any_write(self):
        import tempfile, pathlib
        dev = TestableDriver()
        with tempfile.TemporaryDirectory() as d:
            big = pathlib.Path(d) / "big.mp4"
            big.write_bytes(bytes(MAX_VIDEO_BYTES + 1))
            with self.assertRaises(FatalError):
                dev.ensure_video(big, "/root/video/", "p_")
        self.assertEqual(dev._fake.writes, [])  # nothing listed, deleted or uploaded

    def test_update_overlay_counts_and_recovers(self):
        dev = TestableDriver()
        dev.init_overlay(overlay(1))
        self.assertEqual(dev._count, 0)
        counts = []
        for v in (2, 3, 4):
            dev._fake.writes.clear()
            res = dev.update_overlay(overlay(v))
            self.assertTrue(res.status.ok and not res.recovered)
            counts.append(int.from_bytes(dev._fake.writes[0][10:14], "big"))
        self.assertEqual(counts, [0, 1, 2])
        # unchanged image: nothing sent but the status query
        dev._fake.writes.clear()
        res = dev.update_overlay(overlay(4))
        self.assertEqual(res.payload_bytes, 0)
        self.assertEqual(len(dev._fake.writes), 1)

        # bad status: overlay re-initialised, count back to 0
        dev._fake.statuses = ["needReSend:1|renderCnt:9", "needReSend:0|renderCnt:10"]
        res = dev.update_overlay(overlay(5))
        self.assertTrue(res.recovered and res.status.ok)
        self.assertEqual(res.status.render_cnt, 10)
        self.assertEqual(dev._count, 0)
        self.assertEqual(dev.stats["recoveries"], 1)

    def test_update_overlay_raises_when_reinit_does_not_clear_error(self):
        dev = TestableDriver()
        dev.init_overlay(overlay(1))
        dev._fake.statuses = ["needReSend:1|renderCnt:9", "needReSend:1|renderCnt:9"]
        with self.assertRaises(DeviceError):
            dev.update_overlay(overlay(2))

    def test_empty_status_is_a_failure(self):
        dev = TestableDriver()
        dev.init_overlay(overlay(1))
        dev._fake.statuses = ["", ""]
        with self.assertRaises(DeviceError):
            dev.update_overlay(overlay(2))


if __name__ == "__main__":
    unittest.main()
