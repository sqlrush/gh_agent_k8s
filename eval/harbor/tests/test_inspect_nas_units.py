"""lib/gsdb_rk_inspect.py + lib/gsdb_inspect_nas.py:NAS 落盘门槛,与超时兜底(结论以 NAS 为准)时 expect.* 的取值。
夹具在 inspect_fixture.py(子文件夹照落盘守护进程 inspectlib/assemble.compose 的做法现做)。
"""
from __future__ import annotations

import importlib.util
import json
import sys
import unittest
from pathlib import Path

_spec = importlib.util.spec_from_file_location("_inspect_fixture", Path(__file__).with_name("inspect_fixture.py"))
fx = sys.modules.get(_spec.name) or importlib.util.module_from_spec(_spec)
if _spec.name not in sys.modules:
    sys.modules[_spec.name] = fx
    _spec.loader.exec_module(fx)
rki, naming = fx.rki, fx.naming


class NasReportTest(fx.InspectCase):
    def test_complete_folder_passes(self):
        env = self.run_case()
        rel = fx.make_folder(env.nas, fx.answer())
        (env.nas / ".staging").mkdir()          # 发布后留下的空 .staging 不算残留
        res = rki.inspect_nas_report(None)
        self.assertTrue(res["score"], res["reasoning"])
        self.assertIn(rel, res["reasoning"])
        self.assertNotIn("兜底", res["reasoning"])
        self.assertTrue(rel.startswith("2026-12-11/巡检_10.0.0.9_DAILY-20261211_094512_"))

    def test_no_folder_fails(self):
        self.run_case()
        res = rki.inspect_nas_report(None)
        self.assertFalse(res["score"])
        self.assertIn("实际 0 个", res["reasoning"])

    def test_two_folders_fail(self):
        env = self.run_case()
        fx.make_folder(env.nas, fx.answer())
        fx.make_folder(env.nas, fx.answer(), sid="ses_0000000other1")
        self.assertIn("实际 2 个", rki.inspect_nas_report(None)["reasoning"])

    def test_missing_ledger_fails(self):
        env = self.run_case()
        fx.make_folder(env.nas, fx.answer(), ledger=False)
        self.assertIn("ledger/", rki.inspect_nas_report(None)["reasoning"])

    def test_report_md_differs_from_answer(self):
        env = self.run_case()
        fx.make_folder(env.nas, fx.answer(top_severity="P2"))
        res = rki.inspect_nas_report(None)
        self.assertFalse(res["score"])
        self.assertIn("report.md 与最终回答不一致", res["reasoning"])

    def test_report_json_must_match_status_json(self):
        """report.json 由 status.json 组出来:五项要一致(这里回答与 report.md 一致,只有 status.json 不同)。"""
        env = self.env(fx.trajectory(fx.answer(top_severity="P2", unchecked=["mgmt"])))
        env.save_status(fx.status_dict(top_severity="P1"))
        fx.make_folder(env.nas, fx.answer(top_severity="P2", unchecked=["mgmt"]))
        res = rki.inspect_nas_report(None)
        self.assertFalse(res["score"])
        self.assertIn("report.json 的 top_severity、unchecked 与 status.json 不一致", res["reasoning"])

    def test_staging_leftover_fails(self):
        env = self.run_case()
        fx.make_folder(env.nas, fx.answer())
        (env.nas / ".staging" / "巡检_半截").mkdir(parents=True)
        self.assertIn("残留 .staging", rki.inspect_nas_report(None)["reasoning"])

    def test_wrong_ref_and_trigger_fail(self):
        env = self.run_case(sent=dict(fx.TRIGGER, ref="DAILY-20261210"))
        fx.make_folder(env.nas, fx.answer())
        res = rki.inspect_nas_report(None)
        self.assertFalse(res["score"])
        self.assertIn("trigger.json 与发出的报文不同", res["reasoning"])
        self.assertIn("ref 回填", res["reasoning"])

    def test_folder_of_other_session_fails(self):
        env = self.env(fx.trajectory(fx.answer(), sid="ses_9999999zzzzzz"))
        fx.make_folder(env.nas, fx.answer())
        res = rki.inspect_nas_report(None)
        self.assertFalse(res["score"])
        self.assertIn("不是本次会话", res["reasoning"])

    def test_invalid_report_json_fails(self):
        env = self.run_case()
        rel = fx.make_folder(env.nas, fx.answer())
        path = env.nas / rel / "report.json"
        report = json.loads(path.read_text(encoding="utf-8"))
        report.pop("files")
        path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
        self.assertIn("report.json:缺字段 files", rki.inspect_nas_report(None)["reasoning"])

    def test_no_answer_without_fallback_fails(self):
        env = self.env(fx.trajectory(""))
        env.save_status(fx.status_dict())
        fx.make_folder(env.nas, fx.answer())
        self.assertIn("没有最终回答", rki.inspect_nas_report(None)["reasoning"])


class FallbackTest(fx.InspectCase):
    """超时被中止:接口里最后一条是「已中止」(最多半截正文),兜底正文只在 NAS 上(fallback=true)。"""

    def aborted(self, status_json: bool = True, text: str | None = None) -> fx.Env:
        env = self.env(fx.trajectory("正在核对复制槽 cdc_slot 的积压"))
        if status_json:
            env.save_status(fx.status_dict(**fx.FALLBACK))      # 兜底命令同时改写 status.json
        fx.make_folder(env.nas, fx.fallback_text() if text is None else text, fallback=True)
        return env

    def test_fallback_judged_by_nas(self):
        self.aborted()
        res = rki.inspect_nas_report(None)
        self.assertTrue(res["score"], res["reasoning"])
        self.assertIn("兜底", res["reasoning"])
        self.assertTrue(rki.inspect_status_is(None, ["failed"])["score"])
        self.assertTrue(rki.inspect_severity_is(None, ["none"])["score"])        # 兜底结论空级别按 none
        self.assertFalse(rki.inspect_status_is(None, ["issues"])["score"])       # 兜底本身照 expect 扣分
        self.assertTrue(rki.inspect_unchecked_is(None, True)["score"])

    def test_minimal_fallback_without_status_json(self):
        """兜底命令没跑成(落盘守护进程写最小兜底正文):没有 status.json,按 NAS 上 report.md 的注释判。"""
        self.aborted(status_json=False)
        self.assertTrue(rki.inspect_nas_report(None)["score"])
        self.assertTrue(rki.inspect_status_is(None, ["failed"])["score"])

    def test_incomplete_fallback_report_fails(self):
        self.aborted(text=fx.FALLBACK_BODY)
        res = rki.inspect_nas_report(None)
        self.assertFalse(res["score"])
        self.assertIn("兜底的 report.md 最后一行不是状态注释", res["reasoning"])
        self.assertIn("兜底的 report.md 最后一行不是状态注释", rki.inspect_status_is(None, ["failed"])["reasoning"])

    def test_fallback_comment_without_marker_fails(self):
        self.aborted(text=fx.FALLBACK_BODY + fx.status_line(status="issues"))
        self.assertIn("既没有 fallback=true 也不是 failed", rki.inspect_nas_report(None)["reasoning"])

    def test_fallback_in_status_json_but_no_folder(self):
        env = self.env(fx.trajectory("正在核对"))
        env.save_status(fx.status_dict(**fx.FALLBACK))
        res = rki.inspect_status_is(None, ["failed"])
        self.assertFalse(res["score"])
        self.assertIn("NAS 上没有会话", res["reasoning"])


class HelperTest(unittest.TestCase):
    nas = rki._nas

    def test_safe_session_matches_archiver(self):
        """工作目录名与落盘守护进程的 workdir_of 同一规则(会话 ID 只取文件名安全的部分)。"""
        src = (fx.HARBOR.parents[1] / "docker" / "inspectlib" / "assemble.py").read_text(encoding="utf-8")
        self.assertIn('ch.isalnum() or ch in "_-"', src)
        self.assertEqual(self.nas["safe_session"]("ses_ab/../c-d"), "ses_abc-d")

    def test_session_folder(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "2026-12-11" / "巡检_x_094512_7f3a9c").mkdir(parents=True)
            self.assertEqual(self.nas["session_folder"](root, fx.SID), "2026-12-11/巡检_x_094512_7f3a9c")
            self.assertEqual(self.nas["session_folder"](root, "ses_other999"), "")
            self.assertEqual(self.nas["session_folder"](root, ""), "")

    def test_report_status_problems(self):
        saved = fx.status_dict(top_severity="", unchecked=["mgmt", " "])
        report = {"status": "issues", "top_severity": "", "alert_verdict": "n/a", "unchecked": ["mgmt"], "fallback": False}
        self.assertEqual(self.nas["report_status_problems"](report, saved), [])
        self.assertEqual(len(self.nas["report_status_problems"](dict(report, fallback=True), saved)), 1)

    def test_status_line_pattern_matches_naming(self):
        session = run_session()
        self.assertEqual(session["STATUS_LINE"].pattern, naming["_STATUS_LINE"].pattern)


def run_session() -> dict:
    from runpy import run_path
    return run_path(str(fx.LIB / "gsdb_inspect_session.py"))


if __name__ == "__main__":
    unittest.main()
