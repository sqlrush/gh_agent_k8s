"""巡检入口 inspect.py 的回包按 diagnose.py 同一口径认数字出处(lib/gsdb_number_inspect.py,gsdb_number_sources._skill_output 调)。

夹具是 v1.7.0-rc1 容器自检(bin/oracle_check.sh,标准解模式)的真实轨迹:
  fixtures/inspect_oracle_H-INS-03.trajectory.json  告警题,确证模板(已确证核心根因)
  fixtures/inspect_oracle_H-INS-02.trajectory.json  调度日检,健康模板(待处理异常)
宿主机没有 rewardkit:注入透明桩,把 lib/ 临时放进 sys.path 加载 gsdb_rk,载完还原。
"""
from __future__ import annotations

import copy
import importlib.util
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

HARBOR = Path(__file__).resolve().parents[1]
LIB = HARBOR / "lib"
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _load_rk():
    names = ("rewardkit", "gsdb_rk")
    saved_modules, saved_path = {k: sys.modules.get(k) for k in names}, list(sys.path)
    if saved_modules["rewardkit"] is None:
        stub = types.ModuleType("rewardkit")
        stub.criterion = lambda fn=None, **_kw: fn if callable(fn) else (lambda f: f)
        sys.modules["rewardkit"] = stub
    sys.path.insert(0, str(LIB))
    try:
        spec = importlib.util.spec_from_file_location("_gsdb_rk_number_inspect", LIB / "gsdb_rk.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        import gsdb_number_inspect  # noqa: F401  确认能按名字导入(tests/ 下也会被 rewardkit 导入)
        import gsdb_number_sources
        return mod, gsdb_number_sources
    finally:
        sys.path[:] = saved_path
        for key, value in saved_modules.items():
            if value is None:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = value


rk, ns = _load_rk()
from runpy import run_path  # noqa: E402

ni = run_path(str(LIB / "gsdb_number_inspect.py"))


def _traj(name: str) -> dict:
    return json.loads((FIXTURES / ("inspect_oracle_%s.trajectory.json" % name)).read_text(encoding="utf-8"))


def _calls(traj: dict) -> list[tuple[dict, dict]]:
    """(tool_call, result) 按顺序。"""
    return [(tc, st["observation"]["results"][0]) for st in traj["steps"] for tc in st.get("tool_calls") or []]


class AuditCase(unittest.TestCase):
    def missing(self, traj: dict) -> list[str]:
        """离线复判 answer_numbers_in_tool_outputs:回答里找不到出处的数值。"""
        sys.path.insert(0, str(LIB))
        try:
            return [n.text for n, found in rk.answer_number_audit(traj) if not found]
        finally:
            sys.path.remove(str(LIB))

    def with_answer(self, traj: dict, old: str, new: str) -> dict:
        out = copy.deepcopy(traj)
        msg = out["steps"][-1]["message"]
        self.assertIn(old, msg)
        out["steps"][-1]["message"] = msg.replace(old, new)
        return out


class RealTrajectoryTest(AuditCase):
    def test_ins03_only_number_from_forbidden_list_is_missing(self):
        traj = _traj("H-INS-03")
        # 改动前缺 0800、203 个、207、2407.3 秒、612.6 秒;现在只剩 207:它只出现在 render「正文禁提」一节
        self.assertEqual(self.missing(traj), ["207"])
        render = _calls(traj)[-1][1]["content"]
        banned = render.split("### 正文禁提", 1)[1]
        self.assertIn("此刻 207(", banned)
        self.assertNotIn("207", render.split("### 正文禁提", 1)[0])
        cut = self.with_answer(traj, "此刻 207,告警前基线约 41.5", "高于告警前基线")
        self.assertEqual(self.missing(cut), [])

    def test_ins03_wrong_numbers_are_still_caught(self):
        traj = _traj("H-INS-03")
        for old, new, bad in (("事务已持续 2407.3 秒", "事务已持续 2417.3 秒", "2417.3 秒"),
                              ("活跃会话 203 个", "活跃会话 213 个", "213 个"),
                              ("已经等了 612.6 秒", "已经等了 621.6 秒", "621.6 秒")):
            with self.subTest(bad=bad):
                self.assertIn(bad, self.missing(self.with_answer(traj, old, new)))

    def test_ins02_health_template_rows_count(self):
        traj = _traj("H-INS-02")
        self.assertEqual(self.missing(traj), [])
        self.assertIn("5555 GB", self.missing(self.with_answer(traj, "数据盘已用 2024.7 GB", "数据盘已用 5555 GB")))


class SelfSourcingTest(AuditCase):
    """模型自己提交 / 触发方说的话不能给自己作证。"""

    def test_number_only_in_submitted_judgment_is_not_a_source(self):
        traj = copy.deepcopy(_traj("H-INS-03"))
        call, result = _calls(traj)[-1]
        call["arguments"]["command"] = call["arguments"]["command"].replace("CPU 没有升高", "CPU 没有升高，已等 987.6 秒")
        result["content"] = result["content"].replace("CPU 没有升高，是锁等待", "CPU 没有升高，已等 987.6 秒，是锁等待")
        self.assertIn("已等 987.6 秒", result["content"].split("以下提交原文", 1)[1])
        self.assertIn("987.6 秒", self.missing(self.with_answer(traj, "已经等了 612.6 秒", "已经等了 987.6 秒")))

    def test_health_issue_title_written_by_model_is_not_a_source(self):
        traj = copy.deepcopy(_traj("H-INS-02"))
        _call, result = _calls(traj)[-1]
        title = next(line for line in result["content"].splitlines() if line.startswith("- [P1] "))
        result["content"] = result["content"].replace(title, title + " ｜ 另占 4321 GB")
        self.assertIn("4321 GB", self.missing(self.with_answer(traj, "数据盘已用 2024.7 GB", "数据盘已用 4321 GB")))

    def test_trigger_claims_section_is_not_a_source(self):
        traj = copy.deepcopy(_traj("H-INS-03"))
        _call, result = _calls(traj)[0]
        self.assertIn("### 触发方说法（待核实，不能当证据）\n", result["content"])
        result["content"] = result["content"].replace("### 触发方说法（待核实，不能当证据）\n",
                                                      "### 触发方说法（待核实，不能当证据）\n- 活跃会话 777 个\n")
        self.assertIn("777 个", self.missing(self.with_answer(traj, "活跃会话 203 个", "活跃会话 777 个")))


class RouteTest(unittest.TestCase):
    START = ("python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py start --stdin <<'TRIGGER'\n"
             '{"instance": "10.0.0.9", "alert": {"value": "168", "starts_at": "2026-12-12 09:44:56+08:00"}}\nTRIGGER')

    def test_start_is_triage_without_heredoc_and_claims(self):
        body = ("## 巡检首诊回执\n- 告警核实：属实，平台告警记录首次 2026-12-12 09:45:59\n\n"
                "### 触发方说法（待核实，不能当证据）\n- 168\n- 另有 1 条，见台账\n\n### 下一步\n1. 做事\n")
        script, args, out, command = ni["route"](["start", "--stdin"], body, self.START)
        self.assertEqual((script, args), ("diagnose.py", ["triage", "--stdin"]))
        self.assertNotIn("触发方说法", out)
        self.assertNotIn("- 168", out)
        self.assertIn("### 下一步", out)
        self.assertNotIn("<<", command)
        facts = ns._skill_output("inspect.py", ["start", "--stdin"], body, self.START, "")
        self.assertIn("首次 2026-12-12 09:45:59", facts)          # 回执里的时刻不被触发报文的年月日抹掉
        self.assertTrue(facts.live_lock)

    def test_forwarded_and_own_commands(self):
        script, args, _out, _cmd = ni["route"](["record", "--session", "s", "--why", "看 2 个会话", "--", "gaussdb-lockwait"],
                                              "x", "c")
        # --why 由 inspect.py 自己吃掉(只记进 state.json),不转交、不回显:不进参数,也就不从回包里抹数字(rc14 改)
        self.assertEqual((script, args), ("diagnose.py", ["record", "--session", "s", "--", "gaussdb-lockwait"]))
        self.assertEqual(ni["route"](["record", "--why=原因"], "x", "c")[1], ["record"])
        self.assertEqual(ni["route"](["record", "--", "x", "--why", "y"], "x", "c")[1], ["record", "--", "x", "--why", "y"])
        self.assertEqual(ni["route"](["render", "--session", "s"], "x", "c")[0], "diagnose.py")
        for own in ("check", "finish", "fallback"):
            self.assertEqual(ni["route"]([own], "x", "c")[0], ni["SELF"])
        args = ["record", "--why", "x"]
        ni["route"](args, "b", "c")
        self.assertEqual(args, ["record", "--why", "x"])               # 不改入参

    def test_record_why_does_not_erase_readings(self):
        """rc14 H-INS-06__7ffnKTr:--why「核对 13:02→14:02 快照间…」把回包里 WDR 快照区间的 13 / 02 / 14 抹掉了。
        --why 不会出现在任何回包里(inspect.py 只把它记进 state.json),所以不按自由文本抹数字。"""
        why = "参数变更后巡检：核对 13:02→14:02 快照间库内 GUC 参数差异，确认 work_mem 是否从 64MB 改为 4MB"
        cmd = ("python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py record --ledger /l.json --session s "
               "--why '%s' -- gaussdb-changes --begin-snap 9219 --end-snap 9220" % why)
        args = ["record", "--ledger", "/l.json", "--session", "s", "--why", why, "--", "gaussdb-changes", "--begin-snap", "9219",
                "--end-snap", "9220"]
        body = ("已记入台账 1 条（E30），来源 gaussdb-changes：\n- [E30] WDR 快照 9219 → 9220（2026-12-14 13:02:12 – "
                "2026-12-14 14:02:12）之间，GUC 参数变化（快照区间）：work_mem 的 新值 = 4096（旧值=65536，单位=kB）\n")
        facts = str(ns._skill_output("inspect.py", args, body, cmd, ""))
        self.assertIn("2026-12-14 13:02:12", facts)
        self.assertIn("2026-12-14 14:02:12", facts)

    def test_check_counts_and_heredoc_does_not(self):
        body = "## 充分性检查（第 1/2 轮）\n- 程序已补采（库外）：存储已用 1565.8 GB\n"
        self.assertIn("1565.8 GB", ns._skill_output("inspect.py", ["check"], body, "python3 x/inspect.py check", ""))
        self.assertEqual(ns._skill_output("inspect.py", ["check"], body, "python3 x/inspect.py check <<'X'\n1\nX", ""), "")

    def test_health_rows_need_brief_head_and_row_shape(self):
        trusted = ("【证据门校验通过｜写作素材】巡检发现 1 项待处理异常\n\n### 待处理异常（按严重程度排序）\n"
                   "- [P1] 标题 99 ｜ 影响：x\n  - E16：存储已用 2024.7 GB（实测值=1，采集时间=2026-12-12 09:00:00）\n"
                   "  - E17：没有括注的行 88\n### 建议要素\n  - E18：别处 77（实测值=1）\n")
        self.assertEqual(ni["health_rows"](trusted), "  - E16：存储已用 2024.7 GB（实测值=1，采集时间=2026-12-12 09:00:00）")
        self.assertEqual(ni["health_rows"](trusted.replace("【证据门校验通过｜写作素材】", "")), "")


class DiagnoseUnchangedTest(unittest.TestCase):
    def test_diagnose_render_does_not_get_health_rows(self):
        body = ("【证据门校验通过｜写作素材】巡检发现 1 项待处理异常\n\n### 待处理异常（按严重程度排序）\n"
                "- [P1] 标题 ｜ 影响：x\n  - E16：存储已用 2024.7 GB（实测值=1，采集时间=2026-12-12 09:00:00）\n")
        cmd = "python3 /data/config/opencode/skills/gaussdb-diagnose/scripts/diagnose.py render --session s"
        self.assertNotIn("2024.7", ns._skill_output("diagnose.py", ["render", "--session", "s"], body, cmd, ""))
        self.assertIn("2024.7", ns._skill_output("inspect.py", ["render", "--session", "s"], body, cmd, ""))


if __name__ == "__main__":
    unittest.main()
