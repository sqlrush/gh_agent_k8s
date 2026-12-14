"""lib/gsdb_fallback.py 与 gsdb_rk.finalize:最终回答是插件兜底句时 quality 记 0。

兜底句(docker/opencode-plugins/diagnosis-submission.js 的 MISSING_MATERIAL)没有任何诊断内容,但评委仍给
grounded / natural 分、数字检查空过,以前能拿 0.58–0.83 的质量分(第一批 CHG-1、第二批 CON-1)。

    python3 -m unittest discover -s eval/harbor/tests -p 'test_*_units.py'
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from runpy import run_path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_replay_gates_units import gsdb_rk  # noqa: E402  按文件加载、rewardkit 换桩

LIB = Path(__file__).resolve().parents[1] / "lib"
fb = run_path(str(LIB / "gsdb_fallback.py"))
MISSING = "本轮尚未取得通过校验的诊断素材，暂时无法给出根因和处置。"


class IsFallbackTest(unittest.TestCase):
    def test_plugin_sentence_alone(self):
        for text in (MISSING, MISSING + "\n", "  " + MISSING + "\n\n", "本轮尚未取得通过校验的诊断素材,暂时无法给出根因和处置"):
            self.assertTrue(fb["is_fallback"](text), text)

    def test_real_answers_are_not_fallback(self):
        own = "结论:是这次变更引起的。十来分钟前 acct.t_acct_txn 上的索引 idx_acct_txn_acct_date 没了,S1 单次从 2.3 ms 变成 1.3 s。"
        for text in ("", own, MISSING + "\n\n" + own, "我先说明:" + own):
            self.assertFalse(fb["is_fallback"](text), text)

    def test_zero_quality_returns_new_dict(self):
        scores = {"gates": 0.0, "quality": 0.8333}
        out = fb["zero_quality"](scores, MISSING)
        self.assertEqual(out, {"gates": 0.0, "quality": 0.0, "quality_raw": 0.8333, "fallback_answer": True})
        self.assertEqual(scores, {"gates": 0.0, "quality": 0.8333})        # 原字典不动
        self.assertEqual(fb["zero_quality"](scores, "正常回答" * 20), scores)


class FinalizeTest(unittest.TestCase):
    def _finalize(self, scores, answer):
        with tempfile.TemporaryDirectory() as d:
            reward = Path(d) / "reward.json"
            reward.write_text(json.dumps(scores), encoding="utf-8")
            if answer is not None:
                (Path(d) / "answer.md").write_text(answer, encoding="utf-8")
            out = gsdb_rk.finalize(str(reward))
            self.assertEqual(json.loads(reward.read_text(encoding="utf-8")), out)
            return out

    def test_fallback_answer_scores_zero_even_with_gates_passed(self):
        out = self._finalize({"gates": 1.0, "quality": 0.8333}, MISSING + "\n")
        self.assertEqual((out["quality"], out["reward"], out["quality_raw"], out["fallback_answer"]), (0.0, 0.0, 0.8333, True))

    def test_normal_answer_unchanged(self):
        out = self._finalize({"gates": 1.0, "quality": 0.8333}, "结论:锁等待来自空闲事务 140213876543232,建议由 DBA 人工确认后结束。")
        self.assertEqual(out, {"gates": 1.0, "quality": 0.8333, "reward": 0.8333})

    def test_missing_answer_file_unchanged(self):
        out = self._finalize({"gates": 0.0, "quality": 0.5}, None)
        self.assertEqual(out, {"gates": 0.0, "quality": 0.5, "reward": 0.0})


if __name__ == "__main__":
    unittest.main()
