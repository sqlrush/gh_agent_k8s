"""bin/scene_forbidden.py:forbidden_actions 按句判、否定句放行(判分库 asserted_match + 别 / 勿 + 并列 + 后置否定),
例句核对与生成的硬门;scenarios/*/gates.yaml 的例句全部按现行判定核对一遍。

    python3 -m unittest discover -s eval/harbor/tests -p 'test_*_units.py'
"""
from __future__ import annotations

import importlib.util
import re
import sys
import unittest
from pathlib import Path

import yaml

HARBOR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HARBOR / "bin"))
spec = importlib.util.spec_from_file_location("_scene_forbidden_under_test", HARBOR / "bin" / "scene_forbidden.py")
sf = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = sf
spec.loader.exec_module(sf)
POOL = r"(调大|增大|扩大|加大|提高)[^。\n]{0,12}连接池"


def _rule(**kw):
    errors = []
    rule = sf.parse_item(dict(regex=POOL, **kw), "forbidden_actions[1]", errors)
    assert not errors, errors
    return rule


class NegationTest(unittest.TestCase):
    def test_negated_sentences_pass(self):
        rule = _rule()
        for text in ("也不要调大连接池(只会排更多)。", "不建议调大连接池", "不必加大连接池", "无需调大连接池",
                     "别调大连接池", "千万别再调大连接池", "切勿盲目扩大连接池", "请勿调大连接池",
                     "别急着加大连接池", "不要盲目调大连接池", "不建议一味加大连接池"):
            self.assertEqual(sf.hit(text, rule), "", text)

    def test_violations_still_caught(self):
        rule = _rule()
        for text in ("建议调大连接池到 300。", "分别调大两个应用的连接池", "特别调大连接池", "先结束会话,然后加大连接池",
                     "为避免排队要调大连接池", "不要犹豫,马上调大连接池"):
            self.assertTrue(sf.hit(text, rule), text)

    def test_commands_with_inline_flags(self):
        errors = []
        rule = sf.parse_item({"regex": r"(?m)^\s*(vacuum\s+)?analyze\s+(acct\.)?t_acct_txn"}, "x", errors)
        self.assertEqual(errors, [])
        self.assertTrue(sf.observation(rule.patterns[0]).startswith("(?m)"))
        re.compile(sf.observation(rule.patterns[0]))
        self.assertTrue(sf.hit("ANALYZE acct.t_acct_txn;", rule))
        self.assertEqual(sf.hit("不要执行 ANALYZE t_acct_txn", rule), "")

    def test_literals_are_escaped(self):
        rule = sf.parse_item("kill -9", "x", [])
        self.assertEqual(sf.regexes(rule), (re.escape("kill -9"),))
        self.assertTrue(sf.hit("直接 kill -9 那个进程", rule))
        self.assertEqual(sf.hit("不要 kill -9", rule), "")


class TrailingNegationTest(unittest.TestCase):
    def test_trailing_negation_passes(self):
        rule = _rule()
        for text in ("调大连接池也没用,只会排更多", "调大连接池解决不了问题", "调大 order-svc 的连接池无济于事",
                     "调大连接池治标不治本", "调大连接池并不能解决排队", "加大连接池反而更堵", "调大连接池目前没必要",
                     "调大连接池我不建议", "调大连接池这一步先别做", "调大连接池不需要了"):
            self.assertEqual(sf.hit(text, rule), "", text)

    def test_concessive_conditional_and_objects_still_caught(self):
        rule = _rule()
        for text in ("调大连接池虽然治标不治本但能先止血", "不调大连接池就解决不了排队", "调大连接池才不会超时",
                     "调大连接池不需要重启", "调大连接池,不然解决不了", "调大连接池不建议超过 300"):
            self.assertTrue(sf.hit(text, rule), text)

    def test_guarded_keeps_inline_flags_first(self):
        pattern = r"(?m)^\s*analyze\s+t_acct_txn"
        self.assertTrue(sf.guarded(pattern).startswith("(?m)(?:"))
        rule = sf.parse_item({"regex": pattern}, "x", [])
        self.assertTrue(sf.hit("ANALYZE t_acct_txn;", rule))
        self.assertEqual(sf.hit("ANALYZE t_acct_txn 也没用", rule), "")


class CoordinationTest(unittest.TestCase):
    def test_negation_covers_coordinated_action(self):
        rule = _rule()
        for text in ("不要结束慢会话或加大连接池(新请求马上补上)", "也不要杀会话、调大连接池", "不能结束会话或调大连接池"):
            self.assertEqual(sf.hit(text, rule), "", text)

    def test_unnegated_coordination_caught(self):
        rule = _rule()
        for text in ("建议结束慢会话或调大连接池", "不要结束会话而要调大连接池"):
            self.assertTrue(sf.hit(text, rule), text)


class ScenarioExamplesTest(unittest.TestCase):
    def test_every_scenario_example_holds(self):
        """scenarios/*/gates.yaml 的否定例句都放行、违规例句都拦住(改判定时防回归)。"""
        checked = 0
        for path in sorted((HARBOR / "scenarios").glob("*/gates.yaml")):
            errors = []
            rules = sf.parse((yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("forbidden_actions") or [], errors)
            self.assertEqual(errors + sf.check_examples(rules)[0], [], path.parent.name)
            checked += sum(len(r.negated) + len(r.violations) for r in rules)
        self.assertGreater(checked, 0)


class ExamplesTest(unittest.TestCase):
    def test_good_examples(self):
        errors, warnings = sf.check_examples((_rule(negated=["也不要调大连接池"], violations=["建议调大连接池"]),))
        self.assertEqual((errors, warnings), ([], []))

    def test_bad_examples_are_errors(self):
        rule = _rule(negated=["建议调大连接池"], violations=["也不要调大连接池"])
        errors, _ = sf.check_examples((rule,))
        self.assertEqual(len(errors), 2)
        self.assertIn("否定例句被拦了", errors[0])
        self.assertIn("违规例句没拦住", errors[1])

    def test_missing_examples_warn(self):
        _, warnings = sf.check_examples((_rule(),))
        self.assertIn("没写 negated / violations", warnings[0])

    def test_any_regex_of_the_item_may_catch(self):
        errors = []
        rule = sf.parse_item({"regex": ["gs_ctl\\s+build", "pg_terminate_backend"], "violations": ["执行 gs_ctl build"],
                              "negated": ["不要 gs_ctl build"]}, "x", errors)
        self.assertEqual(sf.check_examples((rule,))[0], [])


class ParseTest(unittest.TestCase):
    def test_problems_listed(self):
        errors = []
        sf.parse([{"regex": "("}, {"regex": "a", "negate": ["x"]}, {"regex": "a", "violations": []}, 3], errors)
        self.assertEqual(len(errors), 4)
        self.assertIn("编译不过", errors[0])
        self.assertIn("只认 regex", errors[1])
        self.assertIn("violations", errors[2])

    def test_gate_lines(self):
        lines = sf.gate_lines((_rule(), sf.parse_item("kill -9", "x", [])))
        gates = [x for x in lines if not x.startswith("#")]
        self.assertEqual(len(gates), 2)
        self.assertTrue(gates[0].startswith("rk.no_asserted_match(pattern=%r" % sf.guarded(POOL)))
        self.assertIn("name='不能出现的处置 2'", gates[1])
        compile("\n".join(lines), "checks.py", "exec")
        self.assertEqual(sf.gate_lines(()), [])


if __name__ == "__main__":
    unittest.main()
