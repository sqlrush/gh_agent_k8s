"""gsdb_rk.evidence_text:给评委的 evidence.md 每条工具输出的上限(EVIDENCE_OUTPUT_LIMIT)。

ws4 回归 LCK-3 的 lockwait 输出 17,606 字符,旧上限 12,000 把 report-svc、2420.7 秒截掉了,评委据此判 grounded=0(误伤)。
上限提到 24,000:这种长度的输出整段给评委;超过 24,000 的仍截断,并带「以下截断,原输出共 N 字符」标记。

    python3 -m unittest discover -s eval/harbor/tests -p 'test_*_units.py'
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_replay_gates_units import gsdb_rk  # noqa: E402  按文件加载、rewardkit 换桩

TAIL = "\n阻塞源 report-svc 空闲事务已持续 2420.7 秒"


def _output(total: int) -> str:
    """total 个字符的工具输出,末尾是只在最后出现的关键事实。"""
    return "x" * (total - len(TAIL)) + TAIL


def _traj(output: str) -> dict:
    call = {"tool_call_id": "c1", "function_name": "bash", "arguments": {"command": "lockwait.py --session s"}}
    result = {"source_call_id": "c1", "content": output, "extra": {"exit_code": 0}}
    return {"steps": [{"source": "user", "message": "问题"},
                      {"tool_calls": [call], "observation": {"results": [result]}}]}


class EvidenceLimitTest(unittest.TestCase):
    # 输出动辄上万字符:失败时只报是否包含,不把整段打出来
    def assertIn(self, member, container, msg=None):
        self.assertTrue(member in container, msg or "缺少:%s" % member[-60:])

    def assertNotIn(self, member, container, msg=None):
        self.assertFalse(member in container, msg or "不该有:%s" % member[-60:])

    def test_limit_is_24000(self):
        self.assertEqual(gsdb_rk.EVIDENCE_OUTPUT_LIMIT, 24000)

    def test_lck3_sized_output_is_not_truncated(self):
        text = gsdb_rk.evidence_text(_traj(_output(17606)))
        self.assertIn(TAIL, text)
        self.assertNotIn("以下截断", text)

    def test_exactly_at_limit_is_not_truncated(self):
        text = gsdb_rk.evidence_text(_traj(_output(24000)))
        self.assertIn(TAIL, text)
        self.assertNotIn("以下截断", text)

    def test_over_limit_is_truncated_with_marker(self):
        out = _output(30000)
        text = gsdb_rk.evidence_text(_traj(out))
        self.assertNotIn(TAIL, text)
        self.assertIn(out[:24000] + "\n…(以下截断,原输出共 30000 字符)", text)
        self.assertNotIn(out[:24001], text)

    def test_one_over_limit_is_truncated(self):
        text = gsdb_rk.evidence_text(_traj(_output(24001)))
        self.assertIn("…(以下截断,原输出共 24001 字符)", text)


if __name__ == "__main__":
    unittest.main()
