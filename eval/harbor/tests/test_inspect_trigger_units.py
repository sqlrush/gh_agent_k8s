"""lib/gsdb_inspect_trigger.py:巡检题触发报文的渲染、会话标题、会话 ID、等落盘。只用标准库,不依赖镜像。
env/inspect-run.sh 与 agents/inspect_opencode.py 见 test_inspect_run_units.py。
"""
from __future__ import annotations

import ast
import contextlib
import datetime as dt
import io
import json
import tempfile
import unittest
from pathlib import Path
from runpy import run_path

HARBOR = Path(__file__).resolve().parents[1]
REPO = HARBOR.parents[1]
INSPECT_PKG = REPO / "agent" / "common" / "inspect"
trig = run_path(str(HARBOR / "lib" / "gsdb_inspect_trigger.py"))
TZ8 = dt.timezone(dt.timedelta(hours=8))
ANCHOR = dt.datetime(2026, 12, 11, 9, 45, 12, tzinfo=TZ8)
Err = trig["TriggerTemplateError"]

TEMPLATE = ('{"instance": "10.0.0.9", "alert": {"name": "复制槽积压", "at": "{{T-10m}}"},'
            ' "window": {"start": "{{D0 06:00}}", "end": "{{T}}"}, "source": "调度平台", "ref": "DAILY-{{D0}}"}\n')


def _const(path: Path, name: str):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
                and any(getattr(t, "id", "") == name for t in n.targets))


class RenderTest(unittest.TestCase):
    def test_t_and_d_placeholders(self):
        obj = json.loads(trig["render"](TEMPLATE, ANCHOR))
        self.assertEqual(obj["alert"]["at"], "2026-12-11 09:35:12+08:00")
        self.assertEqual(obj["window"], {"start": "2026-12-11 06:00:00+08:00", "end": "2026-12-11 09:45:12+08:00"})
        self.assertEqual(obj["ref"], "DAILY-20261211")

    def test_offsets_and_cross_day(self):
        text = '{"instance": "x", "a": "{{D-1}}", "b": "{{D-2 16:12:40}}", "c": "{{T-10h}}", "d": "{{D+1 0:05}}"}'
        obj = json.loads(trig["render"](text, ANCHOR))
        self.assertEqual((obj["a"], obj["b"], obj["c"], obj["d"]),
                         ("20261210", "2026-12-09 16:12:40+08:00", "2026-12-10 23:45:12+08:00", "2026-12-12 00:05:00+08:00"))

    def test_anchor_in_utc_uses_shanghai_date(self):
        anchor = dt.datetime(2026, 12, 10, 17, 30, tzinfo=dt.timezone.utc)      # 东八区 12-11 01:30
        obj = json.loads(trig["render"]('{"instance": "x", "d": "{{D0}}", "t": "{{T}}"}', anchor))
        self.assertEqual((obj["d"], obj["t"]), ("20261211", "2026-12-11 01:30:00+08:00"))

    def test_moment_prefix_parses_like_product(self):
        """巡检编排按 [:19] 与 %Y-%m-%d %H:%M:%S 解析告警时刻(alertcheck.py / onset.py)。"""
        fmt = _const(INSPECT_PKG / "alertcheck.py", "_TS")
        at = json.loads(trig["render"](TEMPLATE, ANCHOR))["alert"]["at"]
        self.assertEqual(dt.datetime.strptime(at[:19], fmt), dt.datetime(2026, 12, 11, 9, 35, 12))

    def test_bad_placeholders(self):
        cases = {"{{T-1.5h}}": "时刻占位符", "{{D0 25:00}}": "钟点不对", "{{Dx}}": "认不出的占位符",
                 "{{X}}": "认不出的占位符", "半截 {{": "认不出的占位符", "{{D 1}}": "日期占位符"}
        for token, msg in cases.items():
            with self.subTest(token=token), self.assertRaises(Err) as ctx:
                trig["render"]('{"instance": "x", "a": "%s"}' % token, ANCHOR)
            self.assertIn(msg, str(ctx.exception))

    def test_instance_and_shape_required(self):
        for text, msg in (('{"ref": "a"}', "instance"), ('{"instance": "  "}', "instance"),
                          ('["x"]', "JSON 对象"), ("{not json", "合法的 JSON")):
            with self.subTest(text=text), self.assertRaises(Err) as ctx:
                trig["render"](text, ANCHOR)
            self.assertIn(msg, str(ctx.exception))

    def test_check_template(self):
        self.assertEqual(trig["check_template"](TEMPLATE), ([], []))
        errors, warnings = trig["check_template"]('{"instance": "x", "deadline": 300}')
        self.assertEqual(errors, [])
        self.assertIn("deadline", warnings[0])
        errors, _ = trig["check_template"]('{"instance": "x", "a": "{{T-1.5h}}"}')
        self.assertEqual(len(errors), 1)

    def test_l0_and_title(self):
        self.assertEqual(trig["l0_template"](TEMPLATE), '{"instance": "10.0.0.9"}\n')
        self.assertEqual(trig["session_title"]({"instance": "x", "ref": " DAILY-1 "}), "DAILY-1")
        self.assertEqual(trig["session_title"]({"instance": "x"}), "")
        self.assertEqual(trig["session_title"]({"instance": "x", "ref": 7}), "")


class SessionAndFolderTest(unittest.TestCase):
    def test_first_session_id(self):
        lines = ["not json", '{"type": "x"}', "[1]", '{"type": "step_start", "sessionID": "ses_abc123"}',
                 '{"sessionID": "ses_other"}']
        self.assertEqual(trig["first_session_id"](lines), "ses_abc123")
        self.assertEqual(trig["first_session_id"](["", "{}"]), "")

    def test_find_and_wait_folder(self):
        with tempfile.TemporaryDirectory() as td:
            nas = Path(td)
            self.assertEqual(trig["find_folder"](nas / "none", "ses_abc123"), "")
            (nas / ".staging" / "巡检_x_091500_abc123").mkdir(parents=True)        # 没发布的不算
            (nas / "misc" / "巡检_x_091500_abc123").mkdir(parents=True)            # 不是日期目录
            (nas / "2026-12-11" / "巡检_x_091500_zzz999").mkdir(parents=True)      # 别的会话
            self.assertEqual(trig["find_folder"](nas, "ses_abc123"), "")
            self.assertEqual(trig["wait_folder"](nas, "ses_abc123", 0), "")
            (nas / "2026-12-11" / "巡检_x_DAILY_094512_abc123").mkdir()
            self.assertEqual(trig["find_folder"](nas, "ses_abc123"), "2026-12-11/巡检_x_DAILY_094512_abc123")
            self.assertEqual(trig["find_folder"](nas, ""), "")

    def test_cli(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            (tmp / "anchor.json").write_text(json.dumps({"anchor_epoch": ANCHOR.timestamp(), "tz": "Asia/Shanghai"}))
            (tmp / "t.json").write_text(TEMPLATE, encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = trig["main"](["render", "--anchor", str(tmp / "anchor.json"), "--template", str(tmp / "t.json"),
                                   "--out", str(tmp / "sent.json")])
                rc_title = trig["main"](["title", str(tmp / "sent.json")])
            self.assertEqual((rc, rc_title, out.getvalue()), (0, 0, "DAILY-20261211\n"))
            self.assertIn("2026-12-11 09:35:12+08:00", (tmp / "sent.json").read_text(encoding="utf-8"))
            (tmp / "bad.json").write_text('{"instance": "x", "a": "{{T-1.5h}}"}', encoding="utf-8")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = trig["main"](["render", "--anchor", str(tmp / "anchor.json"), "--template", str(tmp / "bad.json"),
                                   "--out", str(tmp / "bad-out.json")])
                rc_anchor = trig["main"](["render", "--anchor", str(tmp / "none.json"), "--template",
                                          str(tmp / "t.json"), "--out", str(tmp / "x.json")])
            self.assertEqual((rc, rc_anchor), (1, 1))
            self.assertFalse((tmp / "bad-out.json").exists())
            self.assertIn("巡检触发报文", err.getvalue())


class ConsistencyTest(unittest.TestCase):
    def test_top_keys_match_product_trigger(self):
        self.assertEqual(tuple(trig["TOP_KEYS"]), tuple(_const(INSPECT_PKG / "trigger.py", "TOP_KEYS")))

    def test_session_tail_matches_naming(self):
        self.assertEqual(trig["SESSION_TAIL"], _const(INSPECT_PKG / "naming.py", "SESSION_TAIL"))


if __name__ == "__main__":
    unittest.main()
