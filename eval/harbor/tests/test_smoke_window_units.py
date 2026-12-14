"""bin/smoke_window.py:首诊「评估：」行的时段与登记的故障时段核对(replay_smoke 的可选核对)。

    python3 -m unittest discover -s eval/harbor/tests -p 'test_*_units.py'
"""
from __future__ import annotations

import datetime as dt
import sys
import tempfile
import unittest
from pathlib import Path

HARBOR = Path(__file__).resolve().parents[1]
AGENT = HARBOR.parents[1] / "agent"
sys.path.insert(0, str(HARBOR / "bin"))

try:
    import smoke_window as sw
except ImportError:          # 没有 PyYAML 的环境
    sw = None

SHOWN_T = dt.datetime(2026, 12, 9, 15, 30, 0)        # 显示的 T(题面钟点 15:30)
NOW = SHOWN_T + dt.timedelta(seconds=40)
HEAD = "实例：GaussDB 505 主备 ｜ 评估：%s ~ %s ｜ 首诊耗时：3.2s\n"


@unittest.skipIf(sw is None, "没有 PyYAML")
class CheckTest(unittest.TestCase):
    def setUp(self):
        self.win = sw.Window(dt.datetime(2026, 12, 8, 15, 8), dt.datetime(2026, 12, 8, 15, 21))

    def test_overlapping_window_passes(self):
        out = HEAD % ("2026-12-08 15:00:00", "2026-12-08 15:30:00")
        self.assertEqual(sw.check(out, self.win, NOW), ((), ()))

    def test_minutes_only_and_partial_overlap_pass(self):
        out = HEAD % ("2026-12-08 15:20", "2026-12-08 16:20")
        self.assertEqual(sw.check(out, self.win, NOW), ((), ()))

    def test_shifted_window_fails(self):
        """容器时钟换算「昨天 15 点」差了几小时:整段落在故障时段之外。"""
        out = HEAD % ("2026-12-08 07:00:00", "2026-12-08 07:30:00")
        problems, notes = sw.check(out, self.win, NOW)
        self.assertEqual(len(problems), 1)
        self.assertIn("07:00:00", problems[0])
        self.assertIn("2026-12-08 15:08:00 ~ 2026-12-08 15:21:00", problems[0])
        self.assertEqual(notes, ())

    def test_now_is_the_command_moment(self):
        ongoing = sw.Window(SHOWN_T - dt.timedelta(minutes=40), None)
        self.assertEqual(sw.check(HEAD % ("now", "now"), ongoing, NOW), ((), ()))
        problems, _ = sw.check(HEAD % ("now", "now"), self.win, NOW)       # 昨天的故障,首诊却看此刻
        self.assertEqual(len(problems), 1)

    def test_snapshot_ids_are_noted_not_failed(self):
        problems, notes = sw.check(HEAD % ("1201", "1205"), self.win, NOW)
        self.assertEqual(problems, ())
        self.assertEqual(len(notes), 1)

    def test_no_eval_line_means_nothing(self):
        self.assertEqual(sw.check("别的技能的输出\n停止评估：CONTINUE — x\n", self.win, NOW), ((), ()))

    def test_every_eval_line_is_checked(self):
        out = HEAD % ("2026-12-08 15:00:00", "2026-12-08 15:30:00") + HEAD % ("2026-12-09 02:00:00", "2026-12-09 03:00:00")
        problems, _ = sw.check(out, self.win, NOW)
        self.assertEqual(len(problems), 1)


@unittest.skipIf(sw is None, "没有 PyYAML")
class RegistrationTest(unittest.TestCase):
    def _scene(self, d: Path, body: str, base: str = "question_clock: '10:00:00'\n") -> tuple[Path, Path]:
        scene, base_dir = d / "X-1", d / "_base"
        scene.mkdir()
        base_dir.mkdir()
        (scene / "world.yaml").write_text(body, encoding="utf-8")
        (base_dir / "world.yaml").write_text(base, encoding="utf-8")
        return scene, base_dir

    def test_registered_and_resolved_on_display_clock(self):
        with tempfile.TemporaryDirectory() as d:
            scene, base = self._scene(Path(d), "question_clock: '15:30:00'\n"
                                               "fault_window: {from: 'D-1 15:08:00', to: 'D-1 15:21:00'}\n")
            spec = sw.registered(scene)
            self.assertEqual(spec, ("D-1 15:08:00", "D-1 15:21:00"))
            win = sw.resolve(spec, sw.question_clock(scene, base), SHOWN_T, AGENT)
        self.assertEqual(win, sw.Window(dt.datetime(2026, 12, 8, 15, 8), dt.datetime(2026, 12, 8, 15, 21)))

    def test_missing_means_skip_and_clock_falls_back_to_base(self):
        with tempfile.TemporaryDirectory() as d:
            scene, base = self._scene(Path(d), "sqls: []\n")
            self.assertIsNone(sw.registered(scene))
            self.assertEqual(sw.question_clock(scene, base), "10:00:00")

    def test_relative_and_open_ended(self):
        win = sw.resolve(sw.from_cli("T-40m,"), None, SHOWN_T, AGENT)
        self.assertEqual(win, sw.Window(SHOWN_T - dt.timedelta(minutes=40), None))

    def test_bad_specs(self):
        with tempfile.TemporaryDirectory() as d:
            scene, _ = self._scene(Path(d), "fault_window: ['T-1h', 'T']\n")
            with self.assertRaises(sw.WindowError):
                sw.registered(scene)
        for text in ("T-40m", ",T", "a,b,c"):
            with self.subTest(text), self.assertRaises(sw.WindowError):
                sw.from_cli(text)
        for spec in (("T-1h", "T-2h"), ("昨天", None)):
            with self.subTest(spec), self.assertRaises(sw.WindowError):
                sw.resolve(spec, "10:00:00", SHOWN_T, AGENT)


if __name__ == "__main__":
    unittest.main()
