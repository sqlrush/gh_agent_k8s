"""lib/gsdb_scene_time.py:回放题参考答案里的 {{T±…}} 时刻占位符按锚点渲染(纯标准库,unittest / pytest 都能跑)。

    python3 -m unittest discover -s eval/harbor/tests -p 'test_*_units.py'
"""
from __future__ import annotations

import contextlib
import datetime as dt
import io
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

HARBOR = Path(__file__).resolve().parents[1]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


st = _load("_scene_time_under_test", HARBOR / "lib" / "gsdb_scene_time.py")
TZ = dt.timezone(dt.timedelta(hours=8))
# 锚点:2026-12-07 09:20:05.700(东八区),秒以下截掉
ANCHOR = dt.datetime(2026, 12, 7, 9, 20, 5, 700000, tzinfo=TZ)


def _anchor_file(tmp: Path, moment: dt.datetime = ANCHOR, **extra) -> Path:
    path = tmp / "replay-anchor.json"
    payload = {"anchor_epoch": moment.timestamp(), "anchor_local": moment.strftime("%Y-%m-%d %H:%M:%S"),
               "tz": "Asia/Shanghai"}
    payload.update(extra)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


class OffsetTest(unittest.TestCase):
    def test_offsets(self):
        cases = {"{{T}}": 0, "{{T-40m}}": -2400, "{{T+5m}}": 300, "{{T-8h29m53s}}": -(8 * 3600 + 29 * 60 + 53),
                 "{{T-1d2h}}": -(86400 + 7200), "{{ T - 90s }}": -90, "{{T+2d}}": 172800}
        for token, want in cases.items():
            with self.subTest(token=token):
                self.assertEqual(st.offset_seconds(token), want)

    def test_bad_tokens_are_reported(self):
        for token in ("{{T-}}", "{{T-1.5h}}", "{{T-5x}}", "{{T 40m}}", "{{T-30s2m}}", "{{T-40M}}"):
            with self.subTest(token=token):
                with self.assertRaises(st.SceneTimeError):
                    st.offset_seconds(token)
                self.assertEqual(len(st.check("参考 %s 之后" % token)), 1)

    def test_other_braces_are_not_placeholders(self):
        text = "会话 {{re:会话 (\\d+)}} 与 {{Total}} 不是时刻占位符"
        self.assertEqual(st.placeholders(text), [])
        self.assertEqual(st.check(text), [])


class RenderTest(unittest.TestCase):
    def test_same_day_hms_and_cross_day_with_date(self):
        text = "{{T-40m}} 开始,{{T+5m}} 结束;前一天 {{T-9h30m}};T 是 {{T}}"
        self.assertEqual(st.render(text, ANCHOR), "08:40:05 开始,09:25:05 结束;前一天 12-06 23:50:05;T 是 09:20:05")

    def test_cross_midnight_forward(self):
        late = dt.datetime(2026, 12, 7, 23, 50, 0, tzinfo=TZ)
        self.assertEqual(st.render("{{T+20m}}", late), "12-08 00:10:00")

    def test_render_refuses_any_bad_token(self):
        with self.assertRaises(st.SceneTimeError):
            st.render("{{T-40m}} 与 {{T-5x}}", ANCHOR)

    def test_anchor_in_other_timezone_is_rendered_in_shanghai(self):
        utc_anchor = ANCHOR.astimezone(dt.timezone.utc)
        self.assertEqual(st.render("{{T}}", utc_anchor), "09:20:05")


class FileTest(unittest.TestCase):
    def test_render_file_with_anchor(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            src, dst = tmp / "reference.md", tmp / "out" / "reference.md"
            src.write_text("## 必须做到\n1. {{T-8h29m53s}} 那半小时\n", encoding="utf-8")
            self.assertEqual(st.render_file(src, dst, _anchor_file(tmp)), 1)
            self.assertEqual(dst.read_text(encoding="utf-8"), "## 必须做到\n1. 00:50:12 那半小时\n")

    def test_no_placeholder_copies_without_anchor(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            src, dst = tmp / "reference.md", tmp / "copy.md"
            src.write_text("诊断题的参考答案,没有占位符\n", encoding="utf-8")
            self.assertEqual(st.render_file(src, dst, tmp / "missing.json"), 0)
            self.assertEqual(dst.read_text(encoding="utf-8"), src.read_text(encoding="utf-8"))

    def test_placeholder_without_anchor_fails(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            src = tmp / "reference.md"
            src.write_text("{{T-40m}}\n", encoding="utf-8")
            with self.assertRaises(st.SceneTimeError):
                st.render_file(src, tmp / "out.md", tmp / "missing.json")
            self.assertFalse((tmp / "out.md").exists())

    def test_bad_anchor_files(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            for body in ("not json", "[]", '{"anchor_epoch": "x"}', "{}"):
                (tmp / "a.json").write_text(body, encoding="utf-8")
                with self.subTest(body=body), self.assertRaises(st.SceneTimeError):
                    st.load_anchor(tmp / "a.json")
            with self.assertRaises(st.SceneTimeError):
                st.load_anchor(_anchor_file(tmp, tz="UTC"))

    def test_cli(self):
        with tempfile.TemporaryDirectory() as td, contextlib.redirect_stderr(io.StringIO()):
            tmp = Path(td)
            src, dst, anchor = tmp / "r.md", tmp / "o.md", _anchor_file(tmp)
            src.write_text("{{T-40m}}", encoding="utf-8")
            self.assertEqual(st.main([str(src), str(dst), "--anchor", str(anchor)]), 0)
            self.assertEqual(dst.read_text(encoding="utf-8"), "08:40:05")
            self.assertEqual(st.main([str(src), str(dst), "--anchor", str(tmp / "missing.json")]), 1)
            self.assertEqual(st.main([str(src)]), 2)
            self.assertEqual(st.main([str(src), str(dst), "--anchor"]), 2)
            self.assertEqual(st.main(["--check", str(src)]), 0)
            src.write_text("{{T-1.5h}}", encoding="utf-8")
            self.assertEqual(st.main(["--check", str(src)]), 1)


class AlignedClockTest(unittest.TestCase):
    """2026-12-09 起 mock 把显示钟点对齐题面钟点:anchor_epoch 是显示的 T,另记真实时刻与偏移。"""

    REAL = dt.datetime(2026, 12, 9, 22, 18, 25, tzinfo=TZ)
    OFFSET = -47700.0                                   # −13 小时 15 分:显示的 T = 09:03:25

    def _aligned(self, tmp: Path) -> Path:
        shown = self.REAL + dt.timedelta(seconds=self.OFFSET)
        return _anchor_file(tmp, shown, real_epoch=self.REAL.timestamp(), display_offset_s=self.OFFSET,
                            question_clock="09:00:00")

    def test_reference_is_rendered_in_the_shown_clock(self):
        with tempfile.TemporaryDirectory() as td:
            anchor = st.load_anchor(self._aligned(Path(td)))
            self.assertEqual(st.render("约 {{T-1h48m}} 开始,{{T-11h29m56s}} 那次", anchor),
                             "约 07:15:25 开始,12-08 21:33:29 那次")   # 不再因为半夜跑而跨日

    def test_display_now(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            now = st.display_now(self._aligned(tmp), now_epoch=self.REAL.timestamp() + 90)
            self.assertEqual(now.strftime("%Y-%m-%d %H:%M:%S"), "2026-12-09 09:04:55")
            old = st.display_now(_anchor_file(tmp), now_epoch=ANCHOR.timestamp())     # 旧锚点:偏移 0
            self.assertEqual(old, ANCHOR)
            self.assertIsNone(st.display_now(tmp / "missing.json"))

    def test_dates_in_commands_follow_the_shown_clock(self):
        with tempfile.TemporaryDirectory() as td:
            now = st.display_now(self._aligned(Path(td)), now_epoch=self.REAL.timestamp())
            cmd = "lockwait.py --from \"$(date -d '-15 min' '+%Y-%m-%d %H:%M')\""
            self.assertEqual(st.expand_dates(cmd, now), 'lockwait.py --from "2026-12-09 08:48"')
            with self.assertRaises(st.SceneTimeError):
                st.expand_dates("x=`date -d '-1 hour' +%F`", now)


class OracleRunDatesTest(unittest.TestCase):
    """bin/oracle_run.py 在被测容器里按锚点展开 $(date …);没有锚点文件(非回放题)原样交给 bash。"""

    def test_expand_with_and_without_anchor(self):
        oracle = _load("_oracle_run_under_test", HARBOR / "bin" / "oracle_run.py")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cmd = "x --from \"$(date -d '-15 min' '+%Y-%m-%d')\""
            self.assertEqual(oracle.expand_scene_dates(cmd, tmp / "missing.json"), cmd)
            out = oracle.expand_scene_dates(cmd, _anchor_file(tmp, ANCHOR, display_offset_s=-86400.0 * 400))
            self.assertRegex(out, r'^x --from "\d{4}-\d{2}-\d{2}"$')
            self.assertNotIn(dt.date.today().isoformat(), out)          # 按显示钟点(400 天前),不是容器的今天
            self.assertEqual(oracle.expand_scene_dates("python3 x.py --session s"), "python3 x.py --session s")


if __name__ == "__main__":
    unittest.main()
