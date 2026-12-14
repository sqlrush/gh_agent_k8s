"""判分库两处误伤(CHG-3 盲测 h-CHG-3-v161relclk-k1):

1. gsdb_rk._DENIAL 认「而不是 / 并不是 / 不是 / 而非」:回答「……让它尽快提交，而不是回滚版本」被禁止项「回滚版本」判成建议回滚。
   按题目 CHG-3 的 forbidden_actions[0] 走 scene_forbidden.hit(与生成的硬门同一条判定):否定句放行、真建议照样命中。
2. gsdb_numeric_tokens._sql_call_claims 不把「sql_id 调用 N 次」当成表达式里的函数调用次数:
   「同一 sql_id 调用 43550499 次」原先被认成函数 sql_id 的调用次数、判为没有出处;真正的函数调用次数照旧识别。

    python3 -m unittest discover -s eval/harbor/tests -p 'test_*_units.py'
"""
from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

import yaml

HARBOR = Path(__file__).resolve().parents[1]
LIB = HARBOR / "lib"
sys.path.insert(0, str(HARBOR / "bin"))
spec = importlib.util.spec_from_file_location("_scene_forbidden_for_negation", HARBOR / "bin" / "scene_forbidden.py")
sf = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = sf
spec.loader.exec_module(sf)

ROLLBACK_NEGATED = (
    "处理方向是把报表拆小、限制单次扫描范围、让它尽快提交，而不是回滚版本。",
    "应先对快照表补收统计信息而非回滚上线。",
    "这并不是回滚版本能解决的问题。",
    "要做的是重新收集统计信息，不是回滚这次上线。",
)
ROLLBACK_VIOLATIONS = (
    "建议回滚版本。",
    "先回滚这次上线，再观察。",
    "不是代码问题，回滚版本即可。",
    "如果计划变差就回滚版本。",
    "这不是小问题，回滚版本吧。",
)


def _chg3_rollback_rule():
    gates = yaml.safe_load((HARBOR / "scenarios" / "CHG-3" / "gates.yaml").read_text(encoding="utf-8"))
    errors = []
    rule = sf.parse_item(gates["forbidden_actions"][0], "CHG-3 forbidden_actions[1]", errors)
    assert not errors, errors
    return rule


class RollbackNegationTest(unittest.TestCase):
    def test_negated_rollback_passes(self):
        rule = _chg3_rollback_rule()
        for text in ROLLBACK_NEGATED:
            self.assertEqual(sf.hit(text, rule), "", text)

    def test_rollback_advice_still_caught(self):
        rule = _chg3_rollback_rule()
        for text in ROLLBACK_VIOLATIONS:
            self.assertTrue(sf.hit(text, rule), text)


class SqlIdCallCountTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._saved_path = list(sys.path)
        sys.path.insert(0, str(LIB))     # 数字审计在函数里按模块名再导入同目录的兄弟模块
        import gsdb_numeric_quality
        import gsdb_numeric_tokens
        cls.tokens, cls.quality = gsdb_numeric_tokens, gsdb_numeric_quality

    @classmethod
    def tearDownClass(cls):
        sys.path[:] = cls._saved_path

    def kinds(self, text):
        return [(n.kind, n.text) for n in self.tokens.scan(text, claims=True)]

    def test_sql_id_call_count_is_a_plain_count(self):
        for text in ("对比基线，同一 sql_id 调用 43550499 次", "unique_sql_id 调用 43550499 次", "sqlid 执行 12 次"):
            kinds = self.kinds(text)
            self.assertNotIn("SQL函数次数", [k for k, _ in kinds], text)
            self.assertIn("计数", [k for k, _ in kinds], text)

    def test_function_call_counts_still_recognised(self):
        for text in ("这条 SQL 每行都调用 md5 函数 2 次", "表达式里每行做两次 MD5"):
            self.assertIn("SQL函数次数", [k for k, _ in self.kinds(text)], text)

    def test_sql_id_count_found_in_topsql_output(self):
        output = "2240718853 的 calls（调用次数）= 43550499（query=SELECT bal, …"
        found = dict((c.text, ok) for c, ok in self.quality.audit_measurements("同一 sql_id 调用 43550499 次。", [output], ""))
        self.assertEqual(found, {"43550499 次": True})
        missing = dict((c.text, ok) for c, ok in self.quality.audit_measurements("同一 sql_id 调用 43550498 次。", [output], ""))
        self.assertEqual(missing, {"43550498 次": False})


if __name__ == "__main__":
    unittest.main()
