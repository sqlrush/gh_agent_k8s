"""bin/report.py 的评委费用:LiteLLM 给了 cost_usd 就用,没给(deepseek-v4-pro 这类)按单价表从 tokens 估算。"""
from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

HARBOR = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("_report_under_test", HARBOR / "bin" / "report.py")
report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(report)

# 12-08 SQL-3 用 deepseek-v4-pro 补评时 rewardkit 记的用量(没有 cost_usd)
DS_USAGE = {"input_tokens": 43257, "output_tokens": 20233, "reasoning_output_tokens": 18290, "total_tokens": 63490,
            "cache_read_input_tokens": 14336,
            "models": {"openai/deepseek-v4-pro": {"input_tokens": 43257, "output_tokens": 20233,
                                                  "reasoning_output_tokens": 18290, "total_tokens": 63490,
                                                  "cache_read_input_tokens": 14336}}}
GEMINI_USAGE = {"input_tokens": 43797, "cache_read_input_tokens": 37626, "output_tokens": 14099, "cost_usd": 0.2356,
                "models": {"gemini/gemini-4-neon": {"input_tokens": 43797, "output_tokens": 14099, "cost_usd": 0.2356}}}


def details(usage):
    return {"gates": {"score": 1.0, "criteria": []},
            "quality": {"components": [{"name": "checks", "detail": {"criteria": []}},
                                       {"name": "judge", "detail": {"criteria": [], "usage": usage}}]}}


class JudgeCostTest(unittest.TestCase):
    def test_deepseek_without_cost_is_priced_from_tokens(self):
        cost, estimated = report._judge_cost(details(DS_USAGE))
        price = report.JUDGE_PRICE_USD_PER_M["deepseek-v4-pro"]
        expect = (14336 * price["cache_hit"] + (43257 - 14336) * price["cache_miss"] + 20233 * price["output"]) / 1e6
        self.assertTrue(estimated)
        self.assertAlmostEqual(cost, expect, places=9)
        self.assertAlmostEqual(cost, 0.1189, places=3)               # 高峰价上限;非高峰实际约一半

    def test_reported_cost_wins_and_is_not_estimated(self):
        self.assertEqual(report._judge_cost(details(GEMINI_USAGE)), (0.2356, False))

    def test_unknown_model_without_cost_counts_zero(self):
        usage = {"input_tokens": 10, "output_tokens": 10, "models": {"openai/some-other": {"input_tokens": 10}}}
        self.assertEqual(report._judge_cost(details(usage)), (0.0, False))

    def test_no_judge_usage(self):
        self.assertEqual(report._judge_cost(details(None)), (0.0, False))
        self.assertEqual(report._judge_cost(None), (0.0, False))

    def test_usage_counted_once(self):
        both = {"quality": {"components": [{"name": "a", "detail": {"usage": DS_USAGE}},
                                           {"name": "b", "detail": {"usage": GEMINI_USAGE}}]}}
        cost, estimated = report._judge_cost(both)
        self.assertTrue(estimated)
        self.assertAlmostEqual(cost, report._judge_cost(details(DS_USAGE))[0] + 0.2356, places=9)


class TotalCostNoteTest(unittest.TestCase):
    def record(self, judge, estimated):
        return {"agent_cost_usd": 0.03, "judge_cost_usd": judge, "judge_cost_estimated": estimated}

    def test_note_only_when_estimated(self):
        plain = "\n".join(report._total_cost_md([self.record(0.2, False)], []))
        self.assertNotIn("估算", plain)
        noted = "\n".join(report._total_cost_md([self.record(0.12, True), self.record(0.2, False)], []))
        self.assertIn("1 个 trial 的评委费用是按 tokens 与单价表", noted)
        self.assertIn("deepseek-v4-pro", noted)
        self.assertIn("= **$0.38**", noted)                           # 智能体 0.06 + 评委 0.32


if __name__ == "__main__":
    unittest.main()
