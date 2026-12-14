"""bin/regrade_offline.py(离线重判)的纯函数:判据默认命名、按截断名找原记录、reward 合成、新旧对照。
真跑一遍要作业目录与两套判分库,见 handoff;这里只核对口径与 rewardkit 的记录一致。"""
from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

_spec = importlib.util.spec_from_file_location("_regrade_offline", Path(__file__).resolve().parents[1] / "bin" / "regrade_offline.py")
rg = importlib.util.module_from_spec(_spec)
_saved = sys.modules.get("rewardkit")
_spec.loader.exec_module(rg)


def _row(name, value, weight=1.0, recomputed=True, old=None):
    return {"name": name, "value": value, "weight": weight, "recomputed": recomputed, "old": old, "reasoning": "x"}


class RegradeTest(unittest.TestCase):
    def test_default_name_like_rewardkit(self):
        self.assertEqual(rg.default_name("answer_min_chars", (20,), {}), "answer_min_chars:20")
        self.assertEqual(rg.default_name("no_asp_access", (), {"mode": "replay"}), "no_asp_access:replay")
        self.assertEqual(rg.default_name("replay_unchanged", (), {}), "replay_unchanged")

    def test_lookup_truncated_name(self):
        before = {"answer_no_leak:['10.0.0.9', '10.0.0.10', '10.0.0.11', 'db-primary": 1.0, "inspect_status": 0.0}
        self.assertEqual(rg.lookup(before, "answer_no_leak:['10.0.0.9', '10.0.0.10', '10.0.0.11', 'db-primary', 'x']"), 1.0)
        self.assertEqual(rg.lookup(before, "inspect_status"), 0.0)
        self.assertIsNone(rg.lookup(before, "inspect"))                     # 太短的前缀不算

    def test_reward_is_gates_times_weighted_quality(self):
        old = {"judge": {"score": 1.0, "weight": 2.0}, "checks": {"weight": 1.0}, "numbers": {"weight": 1.0}}
        res = rg.finish({"groups": {"gates": [_row("g", 1.0)], "checks": [_row("c", 1.0)], "numbers": [_row("n", 0.0)]}}, old)
        self.assertEqual((res["gates"], res["quality"], res["reward"]), (1.0, 0.75, 0.75))
        res = rg.finish({"groups": {"gates": [_row("g", 0.0)], "checks": [_row("c", 1.0)], "numbers": [_row("n", 1.0)]}}, old)
        self.assertEqual((res["gates"], res["reward"], res["failed_gates"]), (0.0, 0.0, ["g"]))

    def test_compare_marks_changes(self):
        def doc(numbers):
            row = {"trial": "H-X__a", "gates": 1.0, "numbers": numbers, "reward": 0.75 + numbers / 4}
            return {"trials": [row], "summary": rg.summary([row])}
        text = rg.compare(doc(0.0), doc(1.0))
        self.assertIn("| H-X__a | 过→过 | 不过→过 | 0.750→1.000 ← |", text)
        self.assertIn("新判分程序:门槛过 1 / 1,数字核对过 1", text)


class LibIsolationTest(unittest.TestCase):
    """checks.py 往 sys.path 插题目 tests/ 后,延迟 import 仍要取 --lib(rc14 重判:新判分程序实际用了题目里的旧副本)。"""

    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.lib, tests = root / "lib", root / "tasks" / "H-X" / "tests"
        for d, tag in ((self.lib, "lib"), (tests, "tests")):
            d.mkdir(parents=True)
            (d / "gsdb_probe_iso.py").write_text("WHERE = %r\n" % tag, encoding="utf-8")
        self.checks = tests / "checks.py"
        self.checks.write_text("import sys, pathlib\nsys.path.insert(0, str(pathlib.Path(__file__).parent))\n",
                               encoding="utf-8")
        self._path = list(sys.path)
        sys.path.insert(0, str(self.lib))

    def tearDown(self):
        sys.path[:] = self._path
        sys.modules.pop("gsdb_probe_iso", None)
        self._tmp.cleanup()

    def test_collect_restores_sys_path(self):
        rg.collect(self.checks, [])
        self.assertEqual(sys.path[0], str(self.lib))
        import gsdb_probe_iso
        self.assertEqual(gsdb_probe_iso.WHERE, "lib")
        self.assertEqual([m for m in rg.stray_modules(self.lib) if m.startswith("gsdb_probe_iso=")], [])

    def test_stray_module_reported(self):
        sys.path.insert(0, str(self.checks.parent))
        import gsdb_probe_iso
        self.assertEqual(gsdb_probe_iso.WHERE, "tests")
        self.assertTrue(any(m.startswith("gsdb_probe_iso=") for m in rg.stray_modules(self.lib)))


if __name__ == "__main__":
    unittest.main()
