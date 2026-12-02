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
from library.video_face.render import UiLayer, clean, row_centres
from library.video_face.sampler import Sampler, select_sensors
from library.video_face.settings import from_config

# Deliberately the documented defaults, so a change of the defaults is noticed by the tests
LOW, MID, HIGH = (25, 160, 230), (255, 215, 40), (255, 50, 40)


def settings(**overrides):
    return from_config({**VIDEO_FACE_DEFAULT, **overrides})


class TestBarColors(unittest.TestCase):
    def setUp(self):
        self.colors = settings().colors

    def test_bands(self):
        c = self.colors.color
        for v in (-5, 0, 25, 50):
            self.assertEqual(c(v), LOW)  # 0-50: blue
        for v in (65, 70, 80):
            self.assertEqual(c(v), MID)  # 65-80: yellow
        for v in (95, 99, 100, 120):
            self.assertEqual(c(v), HIGH)  # 95-100: red

    def test_blends(self):
        c = self.colors.color
        mid_blue_yellow = c(57.5)  # halfway between 50 and 65
        self.assertEqual(mid_blue_yellow, tuple(int(round((a + b) / 2)) for a, b in zip(LOW, MID)))
        mid_yellow_red = c(87.5)  # halfway between 80 and 95
        self.assertEqual(mid_yellow_red, tuple(int(round((a + b) / 2)) for a, b in zip(MID, HIGH)))
        self.assertNotEqual(c(50.1), LOW)
        self.assertNotEqual(c(64.9), MID)

    def test_custom_thresholds(self):
        colors = settings(BLUE_UNTIL=10, YELLOW_FROM=10, YELLOW_UNTIL=20, RED_FROM=20).colors
        self.assertEqual(colors.color(10), LOW)
        self.assertEqual(colors.color(15), MID)
        self.assertEqual(colors.color(20), MID)
        self.assertEqual(colors.color(21), HIGH)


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
                    dict(REMOTE_PREFIX="a/b"), dict(BAR_COLOR_LOW=[1, 2]), dict(BAR_COLOR_MID=[1, 2, 300]),
                    dict(BLUE_UNTIL=70), dict(RED_FROM=101), dict(YELLOW_UNTIL=60)):
            with self.subTest(bad=bad), self.assertRaises(FatalError):
                settings(**bad)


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
        low, mid, high = (tuple(settings().colors.color(v)) for v in (0, 70, 100))
        col = self._bar(80.0)
        self.assertEqual(len(col), 38)
        self.assertEqual(tuple(col[len(col) // 2]), low)  # near the centre
        self.assertEqual(tuple(col[0]), mid)  # tips are yellow, level 80 %
        self.assertEqual(tuple(col[-1]), mid)
        self.assertFalse(any(tuple(p) == high for p in col))

    def test_full_bar_has_red_tips(self):
        col = self._bar(100.0)
        self.assertEqual(len(col), 48)
        high = tuple(settings().colors.color(100))
        self.assertEqual(tuple(col[0]), high)
        self.assertEqual(tuple(col[-1]), high)
        self.assertEqual(tuple(col[24]), tuple(settings().colors.color(0)))

    def test_low_bar_is_all_blue_and_gradient_is_symmetric(self):
        low = tuple(settings().colors.color(0))
        col = self._bar(30.0)
        self.assertTrue(all(tuple(p) == low for p in col))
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
