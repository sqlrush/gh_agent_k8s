"""数字核对(answer_numbers_in_tool_outputs)rc14 的几类修正:rc13 真模型作业里逐条核过的误判。每类都有该认的与不该认的:
编造的数、数对但单位不对的,照判没出处。

  共用单位        「6519624.1 / 1925287.9 ms」「1734.4/4096 GB」「706.87→6814.95 次/秒」前一个数同后一个数的单位
  率类字段        「磁盘使用率:40.82,阈值 80」值是百分数(只认「名:值」)
  括注隔开的每秒  「库内每秒事务数(提交 + 回滚,3 秒内的增量)12.0 个」
  机器注释        正文末行 <!-- inspect-status {…"elapsed_s":153…} --> 不受检
  题面给的钟点    报文 starts_at 的「2026-12-13 09:56:48」→ 回答写「09:56:48」
  倒推的起点      写了「约 / 前后」,同一份回包里「检查于 T」与「已持续 N 秒」相减,差 2 分钟以内
  巡检写作素材    「库外实测」等四节的「- [E21] …」行、跨多行的台账实测行(只对 inspect.py,diagnose.py 不变)
  无单位实测值    同一行有「14.5 GB」时「实测值=14889.0」按 1024 / 1000 换算对得上才配 MB(只对 inspect.py)
"""
from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path

LIB = Path(__file__).resolve().parents[1] / "lib"


def _load():
    saved, path = sys.modules.get("rewardkit"), list(sys.path)
    if saved is None:
        stub = types.ModuleType("rewardkit")
        stub.criterion = lambda fn=None, **_kw: fn if callable(fn) else (lambda f: f)
        sys.modules["rewardkit"] = stub
    sys.path.insert(0, str(LIB))
    try:
        import gsdb_numeric_quality as nq
        import gsdb_number_sources as ns
        from gsdb_numeric_tokens import scan
        return nq, ns, scan
    finally:
        sys.path[:] = path
        if saved is None:
            sys.modules.pop("rewardkit", None)


nq, ns, scan = _load()


def missing(answer: str, outputs: list[str], question: str = "") -> list[str]:
    sys.path.insert(0, str(LIB))
    try:
        return [c.text for c, found in nq.audit_measurements(answer, outputs, question) if not found]
    finally:
        sys.path.remove(str(LIB))


class SharedUnitTest(unittest.TestCase):
    def kinds(self, text):
        return [(f.kind, f.value) for f in scan(text, claims=True)]

    def test_tokens(self):
        self.assertEqual([k for k, _ in self.kinds("6519624.1 / 1925287.9 ms")], ["时间", "时间"])
        self.assertEqual([k for k, _ in self.kinds("1734.4/4096 GB")], ["字节", "字节"])
        self.assertEqual([k for k, _ in self.kinds("706.87→6814.95 次/秒")], ["计数/秒", "计数/秒"])
        self.assertEqual([k for k, _ in self.kinds("5.96→8.99")], ["数值", "数值"])          # 都没单位,不编单位
        self.assertEqual(len(self.kinds("12/13日")), 1)                                     # 月 / 日写法不拆成两段时长

    def test_audit(self):
        src = ["- E3：语句 3058812746：故障窗口与基线的累计耗时 6519624.1 / 1925287.9 ms，调用 50399 / 50401 次"]
        self.assertEqual(missing("故障窗口累计耗时 6519624.1ms、基线 1925287.9ms。", src), [])
        self.assertEqual(missing("故障窗口累计耗时 6519624.1 GB。", src), ["6519624.1 GB"])      # 单位不对
        self.assertEqual(missing("故障窗口累计耗时 6519625.1ms。", src), ["6519625.1ms"])        # 编造
        src2 = ["存储已用 1734.4 GB，共 4096.0 GB", "sys069_iops 由约 706.87次/秒 升到 6814.95次/秒"]
        self.assertEqual(missing("实例存储 1734.4/4096 GB;sys069_iops 706.87→6814.95 次/秒。", src2), [])
        self.assertEqual(missing("实例存储 1734.4/4096 MB。", src2), ["1734.4 MB", "4096 MB"])          # 单位不对:两个都不认


class RateAndPerSecondTest(unittest.TestCase):
    def test_rate_field(self):
        src = ["'result': '磁盘使用率:40.82,阈值 80。检查通过'"]
        self.assertEqual(missing("平台磁盘使用率 40.82%(阈值 80)正常。", src), [])
        self.assertEqual(missing("磁盘已用 40.82 GB。", src), ["40.82 GB"])                       # 单位不对
        self.assertEqual(missing("磁盘使用率 40.82%。", ["磁盘已用 40.82,阈值 80"]), ["40.82%"])      # 没有「率:」
        self.assertEqual(missing("磁盘使用率 41.82%。", src), ["41.82%"])

    def test_per_second_with_parenthetical(self):
        src = ["- 告警核实：属实,此刻仍越过阈值 500:库内每秒事务数(提交 + 回滚,3 秒内的增量)12.0 个"]
        self.assertEqual(missing("库内实测每秒事务数只有 12.0 个。", src), [])
        self.assertEqual(missing("库内实测每秒事务数只有 13.0 个。", src), ["13.0 个"])


class AnswerAndQuestionTest(unittest.TestCase):
    def test_status_comment_is_not_audited(self):
        status = '\n<!-- inspect-status {"status":"issues","elapsed_s":153,"fallback":false} -->'
        self.assertEqual(missing("结论见上。" + status, ["无关"]), [])
        self.assertEqual(missing("这次巡检用了 153 秒。" + status, ["无关"]), ["153 秒"])          # 正文里的照查

    def test_clock_from_trigger(self):
        q = '{"instance": "10.0.0.9", "alert": {"value": "168", "starts_at": "2026-12-13 09:56:48+08:00"}}'
        self.assertEqual(missing("告警自 09:56:48 起持续。", ["无关"], q), [])
        self.assertEqual(missing("告警自 09:56:49 起持续。", ["无关"], q), ["09:56:49"])


class InferredOnsetTest(unittest.TestCase):
    SRC = ["- [E1] 此刻（检查于 2026-12-13 10:07:17），阻塞根会话 140213876543232，事务已持续 2424.1 秒，持锁方已空闲 2377 秒"]

    def test_hits(self):
        self.assertEqual(missing("事务已持续约 2424 秒（约从 09:27 起）。", self.SRC), [])
        self.assertEqual(missing("这个事务 09:27 前后开始。", self.SRC), [])

    def test_misses(self):
        self.assertEqual(missing("事务从 09:27 起一直没提交。", self.SRC), ["09:27"])               # 没写「约」
        self.assertEqual(missing("事务约从 09:20 起。", self.SRC), ["09:20"])                       # 差 7 分钟
        self.assertEqual(missing("事务约从 09:27 起。", ["- [E1] 事务已持续 2424.1 秒"]), ["09:27"])  # 没有观测时刻


class SymptomSectionTest(unittest.TestCase):
    """rc14 H-INS-04-L0__qu3kZ7Q:证据门 rc14 在「待解释的现象」标题里写了取数时刻,行是台账的「- [E1] …」(asked.symptom_lines)。"""
    CMD = "python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py render --session s --judgment=-"
    BODY = "\n".join([
        "【证据门校验通过｜写作素材】结论状态：没有确证的根因",
        "### 待解释的现象（同次会话采样的读数，取数时刻 2026-12-14 10:43:36；这是那一刻的会话构成，只能写成此刻的状态；不单独当根因）",
        "- [E1] 本次前台采样：活跃会话 40 个，等锁会话 0 个",
        "",
        "以下提交原文未作为写作依据。回答里不要写这些内容。",
        '- "work_mem 调到 100 MiB 后验证"（所引来源未证实该表述）',
    ])

    def facts(self, script="inspect.py"):
        return str(ns._skill_output(script, ["render", "--session", "s"], self.BODY, self.CMD, ""))

    def test_heading_time_and_rows_count_for_inspect(self):
        facts = self.facts()
        self.assertIn("2026-12-14 10:43:36", facts)
        self.assertIn("活跃会话 40 个", facts)
        self.assertEqual(missing("此刻(10:43:36)前台采样活跃会话 40 个。", [facts]), [])

    def test_submitter_text_and_diagnose_unchanged(self):
        self.assertNotIn("100 MiB", self.facts())                     # 提交者自己写的,不给自己作证
        self.assertEqual(missing("验证时把 work_mem 调到 100 MiB。", [self.facts()]), ["100 MiB"])
        self.assertNotIn("10:43:36", self.facts("diagnose.py"))
        self.assertEqual(missing("此刻(10:43:37)前台采样活跃会话 40 个。", [self.facts()]), ["10:43:37"])


class InspectBriefTest(unittest.TestCase):
    CMD = "python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py render --session s --judgment=-"
    BODY = "\n".join([
        "【证据门校验通过｜写作素材】结论状态：潜在根因（共 1 个）",
        "### 潜在根因（按可能性排序，最多 3 个；白名单脚本取到的证据还不足以确证）",
        "1. 长语句占着大量内存",
        "  实测数据（请写入正文并讲清与基线/预期的对比及因果关系）：",
        "  - E7：会话 pid=1 此刻的运行态计划：Hash Join  (rows=3800 width=375)",
        "  ->  Hash  (rows=135681118 width=331)",
        "        Selected Partitions:  31..37。哈希量约 135681118 行 × 331 字节，远超 work_mem（64 MB）（采集时间（数据库时间）=2026-12-13 09:46:18）",
        "  还差什么才能确证（提交者）：再等 777 秒",
        "",
        "### 库外实测（管控接口，数字照抄并注明接口）",
        "- [E21] TPOPS 监控（api.tpops.monitor.metrics）：此刻 95.8%,期间峰值 96.5%(2026-12-13 09:53:40)",
        "",
        "### 正文禁提的无关、未采用或已排除项",
        "- 被排除的 888 秒",
    ])

    def test_inspect_render_accepts_fact_sections_and_multiline_rows(self):
        facts = str(ns._skill_output("inspect.py", ["render", "--session", "s"], self.BODY, self.CMD, ""))
        for want in ("331 字节", "64 MB", "rows=135681118", "96.5%", "09:53:40"):
            self.assertIn(want, facts)
        for unwanted in ("777", "888"):                       # 模型提交的、禁提的都不算
            self.assertNotIn(unwanted, facts)

    def test_multiline_row_needs_trailer(self):
        cut = self.BODY.replace("（采集时间（数据库时间）=2026-12-13 09:46:18）", "")
        facts = str(ns._skill_output("inspect.py", ["render", "--session", "s"], cut, self.CMD, ""))
        self.assertNotIn("331 字节", facts)

    def test_diagnose_render_unchanged(self):
        facts = str(ns._skill_output("diagnose.py", ["render", "--session", "s"], self.BODY, self.CMD, ""))
        for unwanted in ("331 字节", "96.5%"):
            self.assertNotIn(unwanted, facts)


class BareValueUnitTest(unittest.TestCase):
    """rc14 H-INS-10__J2dMKUu:素材「此刻占用内存 14.5 GB…(实测值=14889.0,…)」,回答写「实测 14889.0 MB」。"""
    CMD = "python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py render --session s --judgment=-"
    ROW = ("  - E5：会话 pid=1 已执行 1215 秒仍未结束，所在会话此刻占用内存 14.5 GB（峰值 14.5 GB，单会话大户门槛 1.0 GB），"
           "占动态内存已用 29.8 GB 的 48.9%%（实测值=%s，贡献占比=48.9%%，采集时间（数据库时间）=2026-12-14 09:44:02）")

    def body(self, row, submitted=""):
        return "\n".join([
            "【证据门校验通过｜写作素材】结论状态：潜在根因（共 1 个）",
            "### 潜在根因（按可能性排序，最多 3 个；白名单脚本取到的证据还不足以确证）",
            "1. 长语句占着大量内存",
            "  实测数据（请写入正文并讲清与基线/预期的对比及因果关系）：",
            row,
            "",
            "以下提交原文未作为写作依据。回答里不要写这些内容。",
            submitted or '- "按 30 GB 估算"（所引来源未证实该表述）',
        ])

    def facts(self, body, script="inspect.py"):
        return str(ns._skill_output(script, ["render", "--session", "s"], body, self.CMD, ""))

    def test_same_line_reading_gives_unit(self):
        facts = self.facts(self.body(self.ROW % "14889.0"))
        self.assertEqual(missing("此刻占用内存 14.5 GB(实测 14889.0 MB, 占 48.9%)。", [facts]), [])
        self.assertEqual(missing("实测 14889.0 MiB。", [facts]), [])

    def test_mismatch_and_wrong_unit_not_accepted(self):
        facts = self.facts(self.body(self.ROW % "20000.0"))            # 20000 MiB ≈ 19.5 GiB,与同行 14.5 GB 对不上
        self.assertEqual(missing("实测 20000.0 MB。", [facts]), ["20000.0 MB"])
        facts = self.facts(self.body(self.ROW % "14889.0"))
        self.assertEqual(missing("实测 14889.0 KB。", [facts]), ["14889.0 KB"])     # 配上的是 MB,不是 KB

    def test_reading_on_another_line_not_accepted(self):
        row = ("  - E5：所在会话此刻占用内存 14.5 GB\n"
               "  语句 SELECT 1（实测值=14889.0，采集时间（数据库时间）=2026-12-14 09:44:02）")
        facts = self.facts(self.body(row))
        self.assertEqual(missing("实测 14889.0 MB。", [facts]), ["14889.0 MB"])

    def test_submitter_text_not_accepted(self):
        submitted = '- "会话占用内存 14.5 GB（实测值=14889.0）"（所引来源未证实该表述）'
        facts = self.facts(self.body("  - E6：活跃会话 40 个（实测值=40，采集时间（数据库时间）=2026-12-14 09:44:02）",
                                     submitted))
        self.assertNotIn("14889.0 MB", facts)
        self.assertEqual(missing("实测 14889.0 MB。", [facts]), ["14889.0 MB"])

    def test_diagnose_unchanged(self):
        facts = self.facts(self.body(self.ROW % "14889.0"), "diagnose.py")
        self.assertEqual(missing("实测 14889.0 MB。", [facts]), ["14889.0 MB"])


if __name__ == "__main__":
    unittest.main()
