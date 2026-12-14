"""lib/gsdb_rk_inspect.py:巡检题的零反问,以及 expect.*(状态以 status.json 为准、核对正文末行注释与之一致)。
落盘与兜底见 test_inspect_nas_units.py;夹具在 inspect_fixture.py。
"""
from __future__ import annotations

import ast
import importlib.util
import inspect as pyinspect
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_spec = importlib.util.spec_from_file_location("_inspect_fixture", Path(__file__).with_name("inspect_fixture.py"))
fx = sys.modules.get(_spec.name) or importlib.util.module_from_spec(_spec)
if _spec.name not in sys.modules:
    sys.modules[_spec.name] = fx
    _spec.loader.exec_module(fx)
rki, naming = fx.rki, fx.naming


class NoAskTest(fx.InspectCase):
    def test_pass(self):
        self.run_case(tools=("bash",))
        self.assertTrue(rki.inspect_no_ask(None)["score"])

    def test_question_tool_fails_even_if_answer_clean(self):
        self.run_case(tools=("question",))
        res = rki.inspect_no_ask(None)
        self.assertFalse(res["score"])
        self.assertIn("提问工具 1 次", res["reasoning"])

    def test_ask_phrases_fail(self):
        for text in ("请提供备份策略的变更单。", "需要我现在把该会话结束吗?", "请确认后告诉我是否继续。"):
            with self.subTest(text=text):
                self.run_case(messages=(text,), tools=("bash",))
                self.assertFalse(rki.inspect_no_ask(None)["score"])

    def test_missing_trajectory_fails(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(fx.gsdb_rk, "TRAJECTORY", str(tmp / "none.json")))
        self.assertFalse(rki.inspect_no_ask(None)["score"])


class ExpectTest(fx.InspectCase):
    def test_status_pass_and_fail(self):
        self.run_case(status="issues")
        self.assertTrue(rki.inspect_status_is(None, ["issues"])["score"])
        self.assertFalse(rki.inspect_status_is(None, ["healthy"])["score"])

    def test_severity_pass_fail_and_none(self):
        self.run_case(top_severity="P1")
        self.assertTrue(rki.inspect_severity_is(None, ["P1", "P2"])["score"])
        self.assertFalse(rki.inspect_severity_is(None, ["P0"])["score"])
        self.run_case(status="healthy", top_severity="none")
        self.assertTrue(rki.inspect_severity_is(None, ["none", "P2"])["score"])
        self.run_case(status="healthy", top_severity="")
        self.assertTrue(rki.inspect_severity_is(None, ["none"])["score"])

    def test_verdict_pass_and_fail(self):
        self.run_case(alert_verdict="recovered")
        self.assertTrue(rki.inspect_verdict_is(None, ["recovered"])["score"])
        res = rki.inspect_verdict_is(None, ["confirmed"])
        self.assertFalse(res["score"])
        self.assertIn("实际 recovered", res["reasoning"])

    def test_unchecked_nonempty(self):
        self.run_case(unchecked=["api.tpops.alarm.records", "mgmt"])
        self.assertTrue(rki.inspect_unchecked_is(None, True)["score"])
        self.assertFalse(rki.inspect_unchecked_is(None, False)["score"])
        self.run_case(unchecked=[])
        self.assertFalse(rki.inspect_unchecked_is(None, True)["score"])
        self.assertTrue(rki.inspect_unchecked_is(None, False)["score"])

    def test_comment_must_match_status_json(self):
        env = self.env(fx.trajectory(fx.answer(status="healthy", top_severity="none")))
        env.save_status(fx.status_dict(status="issues", top_severity="P1"))
        for res in (rki.inspect_status_is(None, ["issues"]), rki.inspect_severity_is(None, ["none"]),
                    rki.inspect_unchecked_is(None, False)):
            self.assertFalse(res["score"])
            self.assertIn("与 status.json 不一致:status、top_severity", res["reasoning"])

    def test_status_json_required(self):
        self.env(fx.trajectory(fx.answer()))
        res = rki.inspect_status_is(None, ["issues"])
        self.assertFalse(res["score"])
        self.assertIn("工作目录没有 status.json", res["reasoning"])

    def test_status_json_exactly_eight_keys(self):
        env = self.env(fx.trajectory(fx.answer()))
        env.save_status(dict(fx.status_dict(), role="primary"))
        res = rki.inspect_status_is(None, ["issues"])
        self.assertFalse(res["score"])
        self.assertIn("恰好是约定的 8 个键", res["reasoning"])
        self.assertIn("role", res["reasoning"])

    def test_work_dir_from_run_record(self):
        env = self.env(fx.trajectory(fx.answer()))
        other = env.tmp / "elsewhere"
        env.save_status(fx.status_dict(), root=other)
        self.assertFalse(rki.inspect_status_is(None, ["issues"])["score"])
        (env.tmp / "run.json").write_text(json.dumps({"session_id": fx.SID, "work": str(other)}), encoding="utf-8")
        self.assertTrue(rki.inspect_status_is(None, ["issues"])["score"])

    def test_no_status_comment_fails_every_expectation(self):
        env = self.env(fx.trajectory(fx.answer() + "\n\n多写了一行"))
        env.save_status(fx.status_dict())
        for res in (rki.inspect_status_is(None, ["issues"]), rki.inspect_severity_is(None, ["P1"]),
                    rki.inspect_verdict_is(None, ["n/a"]), rki.inspect_unchecked_is(None, False)):
            self.assertFalse(res["score"])
            self.assertIn("最终回答最后一行不是状态注释", res["reasoning"])

    def test_missing_field_in_comment(self):
        env = self.env(fx.trajectory("正文\n\n" + naming["render_status_comment"]({"folder": "x", "status": "issues"})))
        env.save_status(fx.status_dict())
        res = rki.inspect_status_is(None, ["issues"])
        self.assertFalse(res["score"])
        self.assertIn("缺字段", res["reasoning"])

    def test_naming_not_found_fails(self):
        self.run_case()
        with mock.patch.object(rki, "NAMING_CANDIDATES", ("/nonexistent/naming.py",)):
            self.assertFalse(rki.inspect_status_is(None, ["issues"])["score"])
            self.assertFalse(rki.inspect_nas_report(None)["score"])

    def test_session_id_falls_back_to_run_record(self):
        traj = fx.trajectory(fx.answer(), sid="unknown")
        self.assertEqual(rki.session_id_of(traj, Path("/nonexistent.json")), "")
        with tempfile.TemporaryDirectory() as td:
            record = Path(td) / "run.json"
            record.write_text(json.dumps({"session_id": fx.SID}), encoding="utf-8")
            self.assertEqual(rki.session_id_of(traj, record), fx.SID)


class ConsistencyTest(unittest.TestCase):
    def test_status_fields_match_status_py(self):
        """naming.STATUS_FIELDS(判分读的)与 status.py 的 KEYS(编排写的)同一组字段。"""
        tree = ast.parse((fx.NAMING_PY.parent / "status.py").read_text(encoding="utf-8"))
        keys = next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
                    and any(getattr(t, "id", "") == "KEYS" for t in n.targets))
        self.assertEqual(tuple(naming["STATUS_FIELDS"]), tuple(keys))
        self.assertEqual(len(keys), 8)

    def test_generated_gate_lines_bind_to_criteria(self):
        """bin/scene_inspect.gate_lines 生成的每一行都调得到这里的检查,参数个数对得上(rewardkit 调用时补 workspace)。"""
        spec = importlib.util.spec_from_file_location("_scene_inspect_for_gates", fx.HARBOR / "bin" / "scene_inspect.py")
        scene_inspect = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = scene_inspect      # dataclass 要按模块名找回自己
        spec.loader.exec_module(scene_inspect)
        expect = scene_inspect.Expect(("issues",), ("P1",), ("confirmed",), True)
        calls = [ast.parse(line).body[0].value for line in scene_inspect.gate_lines(expect) if line.startswith("rk.")]
        self.assertEqual(len(calls), 6)
        for call in calls:
            func = getattr(rki, call.func.attr)
            args = [ast.literal_eval(a) for a in call.args]
            pyinspect.signature(func).bind(None, *args)
            self.assertEqual([k.arg for k in call.keywords], ["name"])


if __name__ == "__main__":
    unittest.main()
