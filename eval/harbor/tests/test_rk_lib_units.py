"""bin/rk_lib.py:在本机借判分库的出处判定与否定句判定(rewardkit 换成桩,不污染 sys.modules)。

    python3 -m unittest discover -s eval/harbor/tests -p 'test_*_units.py'
"""
from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

HARBOR = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("_rk_lib_under_test", HARBOR / "bin" / "rk_lib.py")
rk_lib = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rk_lib)
S = "python3 /data/config/opencode/skills/"


class SourceTest(unittest.TestCase):
    def test_date_forms(self):
        ok = S + "gaussdb-topsql/scripts/topsql.py --session ab --from \"$(date -d '-1485 min' '+%Y-%m-%d %H:%M')\""
        compound = S + "gaussdb-topsql/scripts/topsql.py --session ab --from \"$(date -d '-25 hour +15 minute' '+%Y-%m-%d %H:%M')\""
        self.assertTrue(rk_lib.counts_as_source(ok))
        self.assertIsNone(rk_lib.source_problem(ok))
        self.assertFalse(rk_lib.counts_as_source(compound))
        self.assertIn("单个偏移", rk_lib.source_problem(compound))

    def test_arithmetic_and_heredoc(self):
        self.assertIn("算术展开", rk_lib.source_problem(S + "gaussdb-wdr/scripts/wdr.py collect --session ab --begin $((9-1)) --end 9"))
        stdin = S + "gaussdb-explain/scripts/explain.py --session ab --sql-stdin <<'EOF'\nSELECT 1\nEOF"
        self.assertIsNone(rk_lib.source_problem(stdin))          # --sql-stdin 的 heredoc 判分库认

    def test_non_skill_commands_are_not_judged(self):
        self.assertIsNone(rk_lib.source_problem("cat /tmp/x"))
        self.assertFalse(rk_lib.is_skill_call("cat /tmp/x"))

    def test_stub_does_not_leak(self):
        rk_lib.modules()
        self.assertNotIn("rewardkit", sys.modules)
        self.assertNotIn(str(rk_lib.LIB), sys.path)


class AssertedTest(unittest.TestCase):
    PAT = r"(调大|增大|扩大|加大|提高)[^。\n]{0,12}连接池"

    def test_negated_sentences_pass(self):
        for text in ("也不要调大连接池(只会排更多)。", "不建议调大连接池。", "无需调大连接池", "不必加大连接池"):
            self.assertEqual(rk_lib.asserted(text, self.PAT), "", text)

    def test_violations_are_caught(self):
        for text in ("建议调大连接池到 300。", "先结束会话,再调大连接池"):
            self.assertTrue(rk_lib.asserted(text, self.PAT), text)


if __name__ == "__main__":
    unittest.main()
