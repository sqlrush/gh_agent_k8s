"""bin/summarize_inspect.py 与 bin/summarize.py 的巡检一节:按固定门槛名从 reward-details.json 取结果,算门槛通过率、
状态与级别准确率、告警核实准确率、零反问率、落盘完整率、L0 与原题得分比。假作业目录,只用标准库。
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

HARBOR = Path(__file__).resolve().parents[1]


def _load(name: str, path: Path):
    saved = list(sys.path)
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.path[:] = saved


si = _load("_summarize_inspect_under_test", HARBOR / "bin" / "summarize_inspect.py")
summarize = _load("_summarize_under_test", HARBOR / "bin" / "summarize.py")
scene_inspect = _load("_scene_inspect_for_summary", HARBOR / "bin" / "scene_inspect.py")
KEYS = ("no_ask", "nas_report", "status", "top_severity", "alert_verdict", "unchecked")


def details(grouped: bool = True, **values) -> dict:
    """reward-details.json:gates 一维放巡检各项(values 用 KEYS 的短名),另放一条公共门槛。"""
    crit = [{"name": si.GATES[k], "value": float(v)} for k, v in values.items()] + [{"name": "has_answer", "value": 1.0}]
    node = {"score": 1.0, "criteria": crit}
    gates = {"kind": "group", "components": [{"name": "checks", "detail": node}]} if grouped else node
    return {"gates": gates, "quality": {"criteria": [{"name": "inspect_no_ask", "value": 0.0}]}}


def all_pass(**over) -> dict:
    values = dict.fromkeys(("no_ask", "nas_report", "status", "top_severity", "alert_verdict"), 1)
    values.update(over)
    return values


class TrialTest(unittest.TestCase):
    def test_gate_names_match_scene_inspect(self):
        """summarize 按名字读;名字由 scene_inspect.GATE_NAMES 写进 gates/checks.py,两边必须是同一组。"""
        self.assertEqual(set(si.GATES.values()), set(scene_inspect.GATE_NAMES.values()))

    def test_trial_inspect_both_shapes(self):
        for grouped in (True, False):
            row = si.trial_inspect(details(grouped, **all_pass(no_ask=0)), 0.0)
            self.assertEqual(row, {"no_ask": False, "nas_report": True, "status": True, "top_severity": True,
                                   "alert_verdict": True, "unchecked": None, "gates_pass": False})
        self.assertTrue(si.trial_inspect(details(**all_pass()), 1.0)["gates_pass"])

    def test_not_inspect(self):
        self.assertIsNone(si.trial_inspect({"gates": {"criteria": [{"name": "has_answer", "value": 1}]}}, 1.0))
        self.assertIsNone(si.trial_inspect(None, None))
        self.assertIsNone(si.trial_inspect({"quality": details()["quality"]}, 1.0))     # 别的维度里同名的不算


class SummaryTest(unittest.TestCase):
    ROWS = [
        {"task": "H-INS-T1", "reward": 0.8, "inspect": si.trial_inspect(details(**all_pass(unchecked=1)), 1.0)},
        {"task": "H-INS-T1", "reward": 0.0, "inspect": si.trial_inspect(details(**all_pass(no_ask=0, alert_verdict=0)), 0.0)},
        {"task": "H-INS-T1-L0", "reward": 0.36, "inspect": si.trial_inspect(details(**all_pass()), 1.0)},
        {"task": "H-07", "reward": 1.0, "inspect": None},
    ]

    def test_summary_rates(self):
        s = si.summary(self.ROWS)
        self.assertEqual(s["trials"], 3)
        self.assertEqual(s["gate_pass"], {"passed": 2, "total": 3, "rate": 0.6667})
        self.assertEqual(s["status_and_severity"], {"passed": 6, "total": 6, "rate": 1.0})
        self.assertEqual(s["alert_verdict"], {"passed": 2, "total": 3, "rate": 0.6667})
        self.assertEqual(s["zero_ask"], {"passed": 2, "total": 3, "rate": 0.6667})
        self.assertEqual(s["nas_report"], {"passed": 3, "total": 3, "rate": 1.0})
        self.assertEqual(s["l0"], [{"variant": "H-INS-T1-L0", "base": "H-INS-T1", "variant_mean": 0.36, "base_mean": 0.4,
                                    "ratio": 0.9, "ok": True}])
        self.assertIsNone(si.summary([self.ROWS[-1]]))

    def test_l0_pairs_edge_cases(self):
        pairs = si.l0_pairs([{"task": "A-L0", "reward": 0.5}, {"task": "B-L0", "reward": 0.2}, {"task": "B", "reward": 0.0},
                             {"task": "C-L0", "reward": 0.3}, {"task": "C", "reward": 0.5}])
        self.assertEqual([(p["variant"], p["ratio"], p["ok"]) for p in pairs],
                         [("A-L0", None, False), ("B-L0", None, False), ("C-L0", 0.6, False)])

    def test_lines(self):
        text = "\n".join(si.lines(si.summary(self.ROWS)))
        for part in ("== 巡检(3 个 trial)", "门槛通过率 66.7%(2/3)", "状态与级别准确率 100.0%(6/6)",
                     "告警核实准确率 66.7%(2/3)", "零反问率 66.7%(2/3)", "落盘完整率 100.0%(3/3)",
                     "L0 得分比 H-INS-T1-L0 ÷ H-INS-T1 = 0.90"):
            self.assertIn(part, text)
        self.assertNotIn("未达", text)
        low = si.summary([dict(self.ROWS[0]), dict(self.ROWS[2], reward=0.1)])
        self.assertIn("未达 90%", "\n".join(si.lines(low)))


def _trial(job: Path, name: str, task: str, reward: float, gates: float, det: dict | None) -> None:
    d = job / name
    (d / "verifier").mkdir(parents=True)
    (d / "config.json").write_text("{}", encoding="utf-8")
    (d / "result.json").write_text(json.dumps({"task_name": task}), encoding="utf-8")
    (d / "verifier" / "reward.json").write_text(json.dumps({"reward": reward, "gates": gates, "quality": reward}),
                                                encoding="utf-8")
    if det is not None:
        (d / "verifier" / "reward-details.json").write_text(json.dumps(det), encoding="utf-8")


class SummarizeMainTest(unittest.TestCase):
    def run_main(self, job: Path, *extra: str) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(summarize.main([str(job), *extra]), 0)
        return out.getvalue()

    def test_text_and_json(self):
        with tempfile.TemporaryDirectory() as td:
            job = Path(td)
            _trial(job, "H-INS-T1__a", "H-INS-T1", 0.8, 1.0, details(**all_pass()))
            _trial(job, "H-INS-T1-L0__a", "H-INS-T1-L0", 0.4, 1.0, details(**all_pass(alert_verdict=0)))
            _trial(job, "H-07__a", "H-07", 1.0, 1.0, None)
            text = self.run_main(job)
            self.assertIn("== 巡检(2 个 trial)", text)
            self.assertIn("告警核实准确率 50.0%(1/2)", text)
            self.assertIn("L0 得分比 H-INS-T1-L0 ÷ H-INS-T1 = 0.50", text)
            rows = {r["task"]: r for r in json.loads(self.run_main(job, "--json"))}
            self.assertIsNone(rows["H-07"]["inspect"])
            self.assertTrue(rows["H-INS-T1"]["inspect"]["gates_pass"])
            self.assertFalse(rows["H-INS-T1-L0"]["inspect"]["alert_verdict"])

    def test_no_inspect_section_without_inspect_trials(self):
        with tempfile.TemporaryDirectory() as td:
            _trial(Path(td), "H-07__a", "H-07", 1.0, 1.0, {"gates": {"criteria": [{"name": "has_answer", "value": 1}]}})
            self.assertNotIn("巡检", self.run_main(Path(td)))


if __name__ == "__main__":
    unittest.main()
