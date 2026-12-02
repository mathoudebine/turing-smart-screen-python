import math
import pathlib
import tempfile
import unittest
from unittest import mock

import numpy as np

from library.config import VIDEO_FACE_DEFAULT
from library.lcd.lcd_comm_rev_c_video import MAX_VIDEO_BYTES
from library.lcd.rev_c_errors import FatalError
from library.video_face import video
from library.video_face.render import UiLayer, clean, gradient_strip, row_centres
from library.video_face.sampler import Sampler, select_sensors
from library.video_face.settings import from_config

# Deliberately the documented defaults, so a change of the defaults is noticed by the tests
BLUE, CYAN, CREAM, PALE, GOLD, AMBER, ORANGE, RED = (
    (25, 160, 230), (110, 210, 240), (235, 245, 205), (255, 235, 90), (255, 210, 40), (255, 170, 30), (255, 120, 25),
    (255, 50, 40))


def settings(**overrides):
    return from_config({**VIDEO_FACE_DEFAULT, **overrides})


class TestBarColors(unittest.TestCase):
    def setUp(self):
        self.colors = settings().colors

    def test_stops(self):
        c = self.colors.color
        for v in (-5, 0, 10, 25):
            self.assertEqual(c(v), BLUE)  # blue until 25 %
        for v, col in ((35, CYAN), (42, CREAM), (50, PALE), (60, GOLD), (70, AMBER), (82, ORANGE), (94, RED), (100, RED),
                       (120, RED)):
            self.assertEqual(c(v), col)

    def test_midpoints(self):
        c = self.colors.color
        for v, (c0, c1) in ((30, (BLUE, CYAN)), (38.5, (CYAN, CREAM)), (46, (CREAM, PALE)), (55, (PALE, GOLD)),
                            (65, (GOLD, AMBER)), (76, (AMBER, ORANGE)), (88, (ORANGE, RED))):
            self.assertEqual(c(v), tuple(int(round((a + b) / 2)) for a, b in zip(c0, c1)))
        self.assertNotEqual(c(25.1), BLUE)
        self.assertNotEqual(c(93.9), RED)

    def test_no_muddy_band(self):
        """The blue to yellow transition stays bright: no level between 25 % and 60 % is darker than both endpoints."""
        luma = lambda col: 0.299 * col[0] + 0.587 * col[1] + 0.114 * col[2]
        low_value = min(max(BLUE), max(PALE))
        low_luma = min(luma(BLUE), luma(PALE))
        strip = gradient_strip(self.colors)
        levels = [abs(i + 0.5 - len(strip) / 2) / (len(strip) / 2) * 100 for i in range(len(strip))]
        band = [tuple(int(x) for x in p) for p, lv in zip(strip, levels) if 25 <= lv <= 60]
        self.assertGreater(len(band), 10)
        for col in band:
            self.assertGreaterEqual(max(col), low_value, col)
            self.assertGreaterEqual(luma(col), low_luma - 1, col)

    def test_custom_gradient(self):
        colors = settings(BAR_GRADIENT=[[0, [0, 0, 0]], [50.5, [100, 200, 50]], [100, [255, 255, 255]]]).colors
        self.assertEqual(colors.color(0), (0, 0, 0))
        self.assertEqual(colors.color(50.5), (100, 200, 50))
        self.assertEqual(colors.color(100), (255, 255, 255))


class TestSettings(unittest.TestCase):
    def test_defaults(self):
        s = settings()
        self.assertEqual(s.rows, ["CPU", "GPU", "RAM"])
        self.assertEqual(s.sample_period, 0.5)
        self.assertEqual(s.remote_dir, "/root/video/")

    def test_normalisation(self):
        s = settings(ROWS=["ram", "cpu"], REMOTE_DIR="/root/video")
        self.assertEqual(s.rows, ["RAM", "CPU"])
        self.assertEqual(s.remote_dir, "/root/video/")

    def test_invalid_values(self):
        for bad in (dict(ROWS=[]), dict(ROWS=["CPU", "CPU"]), dict(ROWS=["DISK"]), dict(SAMPLE_PERIOD=0),
                    dict(SAMPLE_PERIOD="fast"), dict(REMOTE_DIR="video"), dict(REMOTE_PREFIX=""),
                    dict(REMOTE_PREFIX="a/b"), dict(BAR_GRADIENT=None), dict(BAR_GRADIENT=[[0, [1, 2, 3]]]),
                    dict(BAR_GRADIENT=[[0, [1, 2]], [100, [1, 2, 3]]]),
                    dict(BAR_GRADIENT=[[0, [1, 2, 300]], [100, [1, 2, 3]]]),
                    dict(BAR_GRADIENT=[[0, [1, 2, 3]], [60, [1, 2, 3]], [50, [1, 2, 3]], [100, [1, 2, 3]]]),
                    dict(BAR_GRADIENT=[[10, [1, 2, 3]], [100, [1, 2, 3]]]),
                    dict(BAR_GRADIENT=[[0, [1, 2, 3]], [90, [1, 2, 3]]]),
                    dict(BAR_GRADIENT=[[0, [1, 2, 3]], [101, [1, 2, 3]]]),
                    dict(BAR_GRADIENT=[[0, [1, 2, 3]], [0, [1, 2, 3]], [100, [1, 2, 3]]]),
                    dict(BAR_GRADIENT=[0, 100])):
            with self.subTest(bad=bad), self.assertRaises(FatalError):
                settings(**bad)


    def test_legacy_keys_are_ignored_with_one_warning(self):
        import library.video_face.settings as mod
        mod._legacy_warned = False
        with self.assertLogs("root", "WARNING") as logs:
            s = settings(BAR_COLOR_LOW=[1, 2, 3], BLUE_UNTIL=10)
            settings(BLUE_UNTIL=10)  # only warned once
        self.assertEqual(len(logs.records), 1)
        self.assertIn("BAR_GRADIENT", logs.output[0])
        self.assertEqual(s.colors.color(0), BLUE)


class TestConfigGuard(unittest.TestCase):
    def test_non_mapping_video_face_section_is_ignored(self):
        import importlib
        import yaml
        import library.config as cfg
        real = yaml.safe_load

        def load(stream):
            data = real(stream)
            if isinstance(data, dict) and "config" in data and "display" in data:  # config.yaml
                data["video_face"] = self.bad
            return data

        try:
            for self.bad in ("oops", ["a"], 3, None, {"ROWS": ["CPU"]}):
                with self.subTest(bad=self.bad), mock.patch("yaml.safe_load", side_effect=load):
                    importlib.reload(cfg)  # must not raise
                    expected = dict(VIDEO_FACE_DEFAULT, **(self.bad if isinstance(self.bad, dict) else {}))
                    self.assertEqual(cfg.VIDEO_FACE_DATA, expected)
        finally:
            importlib.reload(cfg)


class TestRender(unittest.TestCase):
    def test_row_centres(self):
        self.assertEqual(row_centres(3), [160, 240, 320])
        self.assertEqual(row_centres(1), [240])
        self.assertEqual(row_centres(2), [200, 280])

    def test_clean(self):
        self.assertIsNone(clean(None))
        self.assertIsNone(clean(math.nan))
        self.assertEqual(clean(3), 3.0)

    def test_render_is_480_rgba_with_transparent_background(self):
        s = settings()
        ui = UiLayer(s.rows, s.colors)
        img = ui.render([[10.0, 60.0, 99.0], [None], [50.0] * 30])
        self.assertEqual(img.shape, (480, 480, 4))
        self.assertEqual(img[0, 0, 3], 0)  # no backing
        self.assertTrue((img[..., 3] > 0).any())
        # Row bars are centred on the row's centre line, the 100 % bar spans 48 px
        col = img[:, 140 + 25 * 7 + 1, 3]
        self.assertEqual(int((col[130:190] > 0).sum()), 48)

    def _bar(self, v):
        """RGB column of the newest bar of the first row (centre line y=160) for a single 3-row render."""
        s = settings()
        img = UiLayer(s.rows, s.colors).render([[v], [0.0], [0.0]])
        col = img[:, 140 + 25 * 7 + 1]
        ys = np.nonzero(col[130:190, 3])[0] + 130
        return col[ys[0]:ys[-1] + 1, :3]

    def test_bar_is_a_gradient_by_level(self):
        col = self._bar(80.0)
        self.assertEqual(len(col), 38)
        self.assertEqual(tuple(col[len(col) // 2]), BLUE)  # near the centre
        for tip in (col[0], col[-1]):  # level 80 %: between amber and orange, no red
            self.assertTrue(AMBER[1] > tip[1] > ORANGE[1], tip)
        self.assertFalse(any(tuple(p) == RED for p in col))
        self.assertFalse(any(p[1] < ORANGE[1] for p in col))

    def test_twenty_five_percent_bar_is_still_blue(self):
        self.assertTrue(all(tuple(p) == BLUE for p in self._bar(25.0)))

    def test_forty_percent_bar_has_bright_cyan_cream_tips(self):
        col = self._bar(40.0)
        self.assertEqual(tuple(col[len(col) // 2]), BLUE)
        for tip in (col[0], col[-1]):  # level 40 %: between cyan and cream
            self.assertTrue(CYAN[0] < tip[0] < CREAM[0], tip)
            self.assertTrue(CYAN[1] <= tip[1] <= CREAM[1], tip)
        # no channel dip: red and green never decrease from the centre to the tip
        half = col[len(col) // 2:]
        self.assertTrue(all(a[0] <= b[0] and a[1] <= b[1] for a, b in zip(half, half[1:])))
        self.assertTrue(all(p[1] >= BLUE[1] for p in col))

    def test_full_bar_has_red_tips(self):
        col = self._bar(100.0)
        self.assertEqual(len(col), 48)
        self.assertEqual(tuple(col[0]), RED)
        self.assertEqual(tuple(col[-1]), RED)
        self.assertEqual(tuple(col[24]), BLUE)

    def test_low_bar_is_all_blue_and_gradient_is_symmetric(self):
        col = self._bar(20.0)
        self.assertTrue(all(tuple(p) == BLUE for p in col))
        full = self._bar(100.0)
        self.assertEqual(full.tolist(), full[::-1].tolist())
        even = self._bar(80.0)
        self.assertEqual(even.tolist(), even[::-1].tolist())


class FakeSensors:
    class Cpu:
        @staticmethod
        def percentage(interval):
            return 12.5

    class Memory:
        @staticmethod
        def virtual_percent():
            return 40.0

    class Gpu:
        available = True
        load = 33.0

        @classmethod
        def is_available(cls):
            return cls.available

        @classmethod
        def stats(cls):
            if isinstance(cls.load, Exception):
                raise cls.load
            return cls.load, 0, 0, 0, 0


class TestSampler(unittest.TestCase):
    def make(self, gpu_available=True, gpu_load=33.0):
        sensors = type("S", (), dict(Cpu=FakeSensors.Cpu, Memory=FakeSensors.Memory,
                                     Gpu=type("G", (FakeSensors.Gpu,), dict(available=gpu_available, load=gpu_load))))
        return Sampler(["CPU", "GPU", "RAM"], 0.5, sensors)

    def test_values(self):
        self.assertEqual(self.make().sample(), [12.5, 33.0, 40.0])

    def test_gpu_unavailable_is_none_and_logged_once(self):
        s = self.make(gpu_available=False)
        with mock.patch("library.video_face.sampler.logger") as log:
            self.assertEqual(s.sample(), [12.5, None, 40.0])
            self.assertEqual(s.sample(), [12.5, None, 40.0])
        self.assertEqual(log.warning.call_count, 1)

    def test_nan_and_errors_are_none(self):
        self.assertEqual(self.make(gpu_load=math.nan).sample()[1], None)
        s = self.make(gpu_load=RuntimeError("boom"))
        with mock.patch("library.video_face.sampler.logger") as log:
            self.assertIsNone(s.sample()[1])
            self.assertIsNone(s.sample()[1])
        self.assertEqual(log.warning.call_count, 1)

    def test_history_is_bounded(self):
        s = self.make()
        for _ in range(40):
            for h, v in zip(s.hist, s.sample()):
                h.append(v)
        self.assertTrue(all(len(h) == 26 for h in s.snapshot()))

    def test_select_sensors(self):
        self.assertTrue(select_sensors("STATIC").__name__.endswith("sensors_stub_static"))
        self.assertTrue(select_sensors("stub").__name__.endswith("sensors_stub_random"))
        with self.assertRaises(FatalError):
            select_sensors("NOPE")


class TestVideo(unittest.TestCase):
    def test_cache_path_is_outside_the_source_tree(self):
        p = video.cache_path(True)
        self.assertNotIn(str(pathlib.Path(video.__file__).resolve().parent.parent.parent), str(p))
        self.assertEqual(p.name, f"video_face_v{video.VIDEO_VERSION}_rev.mp4")
        self.assertTrue(video.cache_path(False).name.endswith("_norev.mp4"))

    def test_user_cache_dir_platforms(self):
        with mock.patch.dict("os.environ", {"XDG_CACHE_HOME": "/xdg"}), mock.patch("os.name", "posix"), \
                mock.patch("sys.platform", "linux"):
            self.assertEqual(video.user_cache_dir(), pathlib.Path("/xdg/turing-smart-screen-python"))

    def test_ffmpeg_missing_is_a_clear_error(self):
        with mock.patch("shutil.which", return_value=None), self.assertRaises(FatalError) as ctx:
            video.require_ffmpeg()
        self.assertIn("ffmpeg", str(ctx.exception))

    def fake_encoder(self, sizes):
        calls = []

        def encode(frames, out, reverse, crf, **kwargs):
            calls.append(crf)
            out.write_bytes(bytes(sizes[min(len(calls), len(sizes)) - 1]))

        return encode, calls

    def test_build_video_reencodes_until_it_fits(self):
        enc, calls = self.fake_encoder([MAX_VIDEO_BYTES + 10, MAX_VIDEO_BYTES + 1, MAX_VIDEO_BYTES])
        with tempfile.TemporaryDirectory() as d, mock.patch.object(video, "encode", enc), \
                mock.patch.object(video, "iter_loop_frames", lambda: iter(())):
            out = pathlib.Path(d) / "sub" / "v.mp4"
            self.assertEqual(video.build_video(out, True), out)
            self.assertEqual(out.stat().st_size, MAX_VIDEO_BYTES)
            self.assertEqual(calls, list(video.CRF_LADDER[:3]))
            self.assertEqual([p.name for p in out.parent.iterdir()], ["v.mp4"])  # no .tmp.mp4 left

    def test_build_video_gives_up_without_leaving_files(self):
        enc, calls = self.fake_encoder([MAX_VIDEO_BYTES + 1])
        with tempfile.TemporaryDirectory() as d, mock.patch.object(video, "encode", enc), \
                mock.patch.object(video, "iter_loop_frames", lambda: iter(())):
            out = pathlib.Path(d) / "v.mp4"
            with self.assertRaises(FatalError):
                video.build_video(out, True)
            self.assertEqual(calls, list(video.CRF_LADDER))
            self.assertEqual(list(pathlib.Path(d).iterdir()), [])

    def test_encode_failure_removes_partial_file(self):
        def boom(frames, out, reverse, crf, **kwargs):
            out.write_bytes(b"partial")
            raise FatalError("ffmpeg failed")

        with tempfile.TemporaryDirectory() as d, mock.patch.object(video, "encode", boom), \
                mock.patch.object(video, "iter_loop_frames", lambda: iter(())):
            with self.assertRaises(FatalError):
                video.build_video(pathlib.Path(d) / "v.mp4", True)
            self.assertEqual(list(pathlib.Path(d).iterdir()), [])

    def test_ensure_video_reuses_a_fitting_cache_and_rebuilds_an_oversized_one(self):
        with tempfile.TemporaryDirectory() as d:
            out = pathlib.Path(d) / "v.mp4"
            out.write_bytes(b"x" * 100)
            with mock.patch.object(video, "build_video") as build:
                self.assertEqual(video.ensure_video(True, out=out), out)
                build.assert_not_called()
                out.write_bytes(bytes(MAX_VIDEO_BYTES + 1))
                video.ensure_video(True, out=out)
                build.assert_called_once()


if __name__ == "__main__":
    unittest.main()
