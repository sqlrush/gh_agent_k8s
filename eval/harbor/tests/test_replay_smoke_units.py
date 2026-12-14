"""bin/replay_smoke.py 的纯函数:date -d 展开、技能路径改写、占位符、步骤拆分、异常字样、访问日志汇总(只用标准库)。

    python3 -m unittest discover -s eval/harbor/tests -p 'test_*_units.py'
"""
from __future__ import annotations

import ast
import datetime as dt
import importlib.util
import json
import sys
import unittest
from pathlib import Path

HARBOR = Path(__file__).resolve().parents[1]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod          # dataclass 要能按模块名找到自己
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop(name, None)
    return mod


smoke = _load("_replay_smoke_under_test", HARBOR / "bin" / "replay_smoke.py")
NOW = dt.datetime(2026, 12, 8, 10, 0, 7, tzinfo=smoke.SHANGHAI)


class RelativeSecondsTest(unittest.TestCase):
    def test_supported_forms(self):
        cases = {"-25 hour": -90000, "-24 hours": -86400, "-50 min": -3000, "50 minutes ago": -3000,
                 "-15 minute": -900, "+5 min": 300, "-1 day -2 hours": -93600, "yesterday": -86400,
                 "now": 0, " -90 sec ": -90, "2 weeks ago": -1209600, "-1 hour ago": 3600}
        for spec, want in cases.items():
            with self.subTest(spec=spec):
                self.assertEqual(smoke.relative_seconds(spec), want)

    def test_unsupported_forms(self):
        for spec in ("2026-12-07 09:00", "-25 hourz", "last monday", "", "-1 day junk"):
            with self.subTest(spec=spec), self.assertRaises(smoke.SmokeError):
                smoke.relative_seconds(spec)


class ExpandDatesTest(unittest.TestCase):
    def test_oracle_style(self):
        cmd = ("topsql.py --from \"$(date -d '-25 hour' '+%Y-%m-%d %H:%M')\" "
               "--to \"$(date -d '-24 hour' '+%Y-%m-%d %H:%M')\"")
        self.assertEqual(smoke.expand_dates(cmd, NOW),
                         'topsql.py --from "2026-12-07 09:00" --to "2026-12-07 10:00"')

    def test_other_spellings(self):
        self.assertEqual(smoke.expand_dates("$(date '+%H:%M:%S')", NOW), "10:00:07")
        self.assertEqual(smoke.expand_dates("$(date --date='-50 min' +%H:%M)", NOW), "09:10")
        self.assertEqual(smoke.expand_dates("$(date -d'-1 day' +%F)", NOW), "2026-12-07")

    def test_leftover_or_bad_date_is_an_error(self):
        for cmd in ("$(date -u -d '-1 hour' +%F)", "$(date -d '-1 hour')", "x=`date -d '-1 hour' +%F`"):
            with self.subTest(cmd=cmd), self.assertRaises(smoke.SmokeError):
                smoke.expand_dates(cmd, NOW)

    def test_no_date_is_unchanged(self):
        cmd = "python3 x.py --session {session} --format json"
        self.assertEqual(smoke.expand_dates(cmd, NOW), cmd)


class RewriteTest(unittest.TestCase):
    def test_localize_skill_paths(self):
        skills = Path("/repo/agent/skills")
        cmd = ("python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py && "
               "python3 ~/.config/opencode/skills/a/b.py; python3 /root/.config/opencode/skills/c/d.py "
               "$GSDB_SKILLS_DIR/e/f.py")
        self.assertEqual(smoke.localize(cmd, skills),
                         "python3 /repo/agent/skills/gaussdb-login/scripts/login.py && "
                         "python3 /repo/agent/skills/a/b.py; python3 /repo/agent/skills/c/d.py "
                         "$GSDB_SKILLS_DIR/e/f.py")

    def test_fill_quotes_and_reports_missing(self):
        self.assertEqual(smoke.fill("x --session {session} --begin {begin_snap} {other}",
                                    {"session": "abc123", "begin_snap": "9221"}),
                         "x --session abc123 --begin 9221 {other}")
        self.assertEqual(smoke.fill("--ledger {ledger}", {"ledger": "/a b/c.json"}), "--ledger '/a b/c.json'")
        with self.assertRaises(smoke.SmokeError) as ctx:
            smoke.fill("--begin {begin_snap} --end {end_snap}", {})
        self.assertIn("begin_snap", str(ctx.exception))


class EidFillTest(unittest.TestCase):
    def test_fill_expands_eid_from_ledger(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "l.json"
            path.write_text(json.dumps({"items": [{"id": "E3", "source": "sql:health.conn_states", "metric": "time",
                                                   "summary": "x"}]}), encoding="utf-8")
            values = {"ledger": str(path), "session": "ab12cd34"}
            self.assertEqual(smoke.fill("render --session {session} '[\"{eid:sql:health.conn_states@time}\"]'", values),
                             "render --session ab12cd34 '[\"E3\"]'")
            with self.assertRaises(smoke.SmokeError) as ctx:
                smoke.fill("echo {eid:XACT_IDLE}", values)
            self.assertIn("{eid:…} 取不到", str(ctx.exception))


class PlanTest(unittest.TestCase):
    def test_login_prepended_when_missing(self):
        steps = smoke.plan(["python3 x/lockwait.py --session {session}"])
        self.assertEqual([s.label for s in steps], ["01", "02"])
        self.assertIn(smoke.LOGIN_SCRIPT, steps[0].cmd)

    def test_fanout_and_expect_exit(self):
        raw = [smoke.LOGIN, "EXPECT_EXIT 2", "python3 a.py", "FANOUT: python3 b.py ||| python3 c.py", "python3 d.py"]
        steps = smoke.plan(raw)
        self.assertEqual([(s.label, s.cmd, s.expect) for s in steps],
                         [("01", smoke.LOGIN, 0), ("02", "python3 a.py", 2), ("03.1", "python3 b.py", 0),
                          ("03.2", "python3 c.py", 0), ("04", "python3 d.py", 0)])

    def test_no_login_prepended_before_inspect_start(self):
        start = "python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py start --stdin <<'T'\n{}\nT"
        steps = smoke.plan([start, "python3 x/inspect.py record --session {session} --ledger {ledger} -- gaussdb-lockwait"])
        self.assertEqual([s.label for s in steps], ["01", "02"])
        self.assertNotIn(smoke.LOGIN_SCRIPT, steps[0].cmd)
        # 只有追加命令、没跑 start 时照旧补 login
        self.assertIn(smoke.LOGIN_SCRIPT, smoke.plan(["python3 x/inspect.py check"])[0].cmd)

    def test_oracle_run_parser_is_shared(self):
        self.assertTrue(callable(smoke.oracle_run.commands) and callable(smoke.oracle_run.bindings))
        found = smoke.oracle_run.bindings("**会话句柄：`ab12cd34ef56`**\n建议窗口：`--begin 9221 --end 9222`")
        self.assertEqual((found["session"], found["begin_snap"], found["end_snap"]), ("ab12cd34ef56", "9221", "9222"))


class ScanTest(unittest.TestCase):
    def test_skill_self_reports(self):
        text = ("## 白名单没对齐\n- 降级（不可用）的维度：WAL（原因见「无法查询的部分」）\n"
                "warning: statement_history 不可用，降级到 dbe_perf.statement（归一化文本）\n"
                "Traceback (most recent call last):\n## 本次未采集到的维度\n\n- **gaussdb-vacuum**：超时\n")
        found, notes = smoke.scan(text)
        self.assertEqual(set(found), {"Python 异常栈", "白名单没对齐", "降级的维度", "无法查询的部分",
                                      "statement_history 降级", "未采集到的维度"})
        self.assertEqual(notes, ())

    def test_clean_health_sections_are_not_flagged(self):
        text = ("## 本次未采集到的维度\n\n无：本次纳入的子 skill（gaussdb-lockwait）全部采集成功。\n\n"
                "## Collection Notes\n\n- 全部维度采集成功。\n")
        self.assertEqual(smoke.scan(text), ((), ()))

    def test_side_anomalies(self):
        self.assertEqual(smoke.side_anomalies((), ()), ())
        self.assertEqual(smoke.side_anomalies(("a(400)",), ("[REPLAY] x",)), ("中间件调用失败 1 次", "mock 告警 1 行"))


# 时段体检终点在过去时的真实输出(MEM-4 回放,health.py --from 85m-ago --to 70m-ago,节选)
_INSTANT_LINES = (
    "- 连接(1 项):这段时间当时没有采集，回看不了：连接数与线程池用量是此刻的状态，空闲连接内核不留历史"
    "（活跃会话按应用的走势见「Window Active Sessions by App」）。要看这一项，只能在出问题的当时巡检。\n"
    "- 长事务与空闲事务(1 项):这段时间当时没有采集，回看不了：长事务与空闲事务是此刻的状态，快照里没有事务开始时间。"
    "要看这一项，只能在出问题的当时巡检。\n"
    "- 复制(1 项):这段时间当时没有采集，回看不了：复制延迟是此刻的状态。要看这一项，只能在出问题的当时巡检。\n"
)
_INSTANT_DIM_LIST = "Connections、Long & Idle Transactions、Dead Tuples & Bloat、Replication / Standby、Storage Usage"


def _health_past(extra_lines: str = "", extra_dims: str = "") -> str:
    return ("## 本次未采集到的维度\n\n回看过去的时段：……膨胀这类子 skill 只能看此刻，本次没有运行 —— 对应的维度标了"
            "「回看不了」，原因见下面「无法查询的部分」；等待分布见「Window Waits」。\n\n"
            "## Connections\n\n> 回看不了（原因见「无法查询的部分」）\n\n"
            "## 无法查询的部分\n\n" + _INSTANT_LINES + extra_lines + "\n"
            "## Deterministic Findings\n\n| 严重度 | 维度 |\n|---|---|\n\n"
            "## Collection Notes\n\n- 降级（不可用）的维度：" + _INSTANT_DIM_LIST + extra_dims
            + "（原因见「无法查询的部分」）\n")


class BlindDimensionTest(unittest.TestCase):
    """「降级的维度 / 无法查询的部分」:本来就回看不了的维度放行(记提示),本该能查的照算异常。"""
    HEALTH_KIND = "时段体检的瞬时维度回看不了"

    def test_health_past_window_instant_dims_are_notes(self):
        self.assertEqual(smoke.scan(_health_past()), ((), (self.HEALTH_KIND,)))

    def test_memanalyze_history_realtime_views_are_notes(self):
        text = ("- 采不到：实例内存、内存上下文、会话（原因见「无法查询的部分」）\n\n"
                "## 无法查询的部分\n\n- 实例内存、内存上下文、会话(3 项):实时视图，冲高过去后不保留当时的数据，"
                "history 模式回看不了。\n")
        self.assertEqual(smoke.scan(text), ((), ("内存分析 history 模式的实时视图回看不了",)))

    def test_lock_dim_that_should_look_back_is_still_flagged(self):
        # 锁维本该从落表的 gs_asp 回看:技能也写「回看不了」,但原因不是瞬时维度 → 照算异常
        lock = "- 锁阻塞(1 项):数据库当前没开活跃会话采样（enable_asp=off），这段时间没有落表样本，锁阻塞回看不了。\n"
        found, notes = smoke.scan(_health_past(lock, "、Transaction Locks & Blocking Chains"))
        self.assertEqual((found, notes), (("降级的维度", "无法查询的部分"), ()))

    def test_middleware_failure_is_still_flagged(self):
        failed = "- 等待事件(1 项):agent诊断脚本执行失败，这一项无法查询。\n"
        found, _ = smoke.scan(_health_past(failed, "、Window Waits"))
        self.assertEqual(found, ("降级的维度", "无法查询的部分", "中间件执行失败"))

    def test_reference_without_section_or_other_dims_is_flagged(self):
        self.assertEqual(smoke.scan("> 回看不了（原因见「无法查询的部分」）\n")[0], ("无法查询的部分",))
        self.assertEqual(smoke.scan("- 降级（不可用）的维度：Top SQL（原因见「无法查询的部分」）\n")[0],
                         ("降级的维度", "无法查询的部分"))
        self.assertEqual(smoke.scan("## 无法查询的部分\n\n## Collection Notes\n")[0], ("无法查询的部分",))


class BlindSourceTest(unittest.TestCase):
    """放行的原因原文与维度名对着技能源码核对:技能改了文案,这里先失败,免得放行条件悄悄失效。"""
    SCRIPTS = smoke.SKILLS

    def _assigned(self, path: Path, name: str):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        node = next(n for n in tree.body if isinstance(n, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == name for t in n.targets))
        return ast.literal_eval(node.value)

    def test_instant_dims_match_health_window(self):
        window = self.SCRIPTS / "gaussdb-health" / "scripts" / "window.py"
        self.assertEqual({name for name, _why in self._assigned(window, "_INSTANT")}, smoke.INSTANT_DIMS)
        self.assertIn(smoke.EXPECTED_BLIND[0][1], window.read_text(encoding="utf-8"))

    def test_memanalyze_history_note(self):
        mem = self.SCRIPTS / "gaussdb-memanalyze" / "scripts" / "memanalyze.py"
        self.assertEqual(self._assigned(mem, "_HIST_NOTE"), smoke.EXPECTED_BLIND[1][1])

    def test_section_and_notes_wording(self):
        report = (self.SCRIPTS / "gaussdb-health" / "scripts" / "report.py").read_text(encoding="utf-8")
        limits = (smoke.AGENT / "common" / "limits.py").read_text(encoding="utf-8")
        self.assertIn('"- 降级（不可用）的维度：%s%s"', report)
        self.assertIn(r'"\n## 无法查询的部分\n\n"', limits)


class CallSummaryTest(unittest.TestCase):
    def test_counts_and_failures(self):
        lines = "\n".join(json.dumps(e, ensure_ascii=False) for e in (
            {"op": "list", "script": None, "status": 200, "ok": True},
            {"op": "invoke", "script": "lockwait.pairs", "status": 200, "ok": True},
            {"op": "invoke", "script": "wdr.top_sql", "status": 400, "ok": False, "msg": "agent诊断脚本执行失败"},
        )) + "\n半行"
        calls, failed = smoke.summarize_calls(lines)
        self.assertEqual(calls, 3)
        self.assertEqual(failed, ("wdr.top_sql(400): agent诊断脚本执行失败",))


class SourceNotesTest(unittest.TestCase):
    """判分时输出算不算数字出处:不算的记提示(不算失败),写法与判分库 _script_head 一致。"""
    S = "python3 /data/config/opencode/skills/"

    def test_unrecognized_forms_get_a_note(self):
        minute = self.S + "gaussdb-lockwait/scripts/lockwait.py --session ab --from \"$(date -d '-15 minute' '+%Y-%m-%d %H:%M')\""
        arith = self.S + "gaussdb-wdr/scripts/wdr.py collect --session ab --begin $((20617-1)) --end 20617"
        self.assertIn("date 写法", smoke.source_notes(minute)[0])
        self.assertIn("算术展开", smoke.source_notes(arith)[0])

    def test_accepted_forms_have_no_note(self):
        for cmd in (self.S + "gaussdb-lockwait/scripts/lockwait.py --session ab --from \"$(date -d '-15 min' '+%Y-%m-%d %H:%M')\"",
                    self.S + "gaussdb-wdr/scripts/wdr.py collect --session ab --begin 20616 --end 20617",
                    self.S + "gaussdb-health/scripts/health.py --session ab --from 85m-ago",
                    "echo 不是技能调用,判分本来就不看"):
            self.assertEqual(smoke.source_notes(cmd), (), cmd)


class InspectSmokeTest(unittest.TestCase):
    """巡检题(bin/smoke_inspect.py):会话环境、INSPECT_WORK、L0 变体、标准解目录。"""
    TRIGGER = '{"instance": "10.0.0.9", "alert": {"name": "x", "starts_at": "{{T-10m}}"}, "ref": "ALM-1"}\n'

    def scene(self, root: Path, **files) -> Path:
        scene = root / "INS-X"
        scene.mkdir()
        for rel, text in {"world.yaml": "{}\n", "trigger.json": self.TRIGGER, **files}.items():
            (scene / rel).parent.mkdir(parents=True, exist_ok=True)
            (scene / rel).write_text(text, encoding="utf-8")
        anchor = root / "anchor.json"
        anchor.write_text(json.dumps({"anchor_epoch": NOW.timestamp(), "tz": "Asia/Shanghai"}), encoding="utf-8")
        return scene

    def test_prepare_injects_session_env_and_fresh_work(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            scene = self.scene(root)
            stale = root / "inspect-work" / ".locks" / "old.json"
            stale.parent.mkdir(parents=True)
            stale.write_text("{}", encoding="utf-8")
            env, line = smoke.smoke_inspect.prepare({"PATH": "/bin"}, root, scene, "", root / "anchor.json")
            self.assertFalse(stale.exists())                    # 自己的工作目录每次清空:上次的租约不会让这次 busy
            self.assertEqual(env["INSPECT_WORK"], str(root / "inspect-work"))
            self.assertRegex(env["INSPECT_SESSION_ID"], r"^ses_oracle_[0-9a-f]{12}$")
            self.assertEqual(env["INSPECT_SESSION_TITLE"], "ALM-1")
            self.assertEqual(json.loads(env["INSPECT_TRIGGER_TEXT"])["alert"]["starts_at"], "2026-12-08 09:50:07+08:00")
            self.assertIn(env["INSPECT_SESSION_ID"], line)
            summary = smoke.inspect_summary(env)
            self.assertEqual((summary["session_id"], summary["title"], summary["work"]),
                             (env["INSPECT_SESSION_ID"], "ALM-1", str(root / "inspect-work")))
            self.assertIsNone(smoke.inspect_summary({"PATH": "/bin"}))
            l0, _ = smoke.smoke_inspect.prepare({}, root, scene, "L0", root / "anchor.json")
            self.assertEqual(json.loads(l0["INSPECT_TRIGGER_TEXT"]), {"instance": "10.0.0.9"})
            self.assertEqual(l0["INSPECT_SESSION_TITLE"], "")

    def test_outside_values_win_and_outside_work_is_kept(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            scene = self.scene(root)
            keep = root / "mine" / "keep.txt"
            keep.parent.mkdir()
            keep.write_text("x", encoding="utf-8")
            given = {"INSPECT_WORK": str(keep.parent), "INSPECT_SESSION_ID": "ses_given_1"}
            env, line = smoke.smoke_inspect.prepare(given, root, scene, "", root / "anchor.json")
            self.assertTrue(keep.exists())
            self.assertEqual((env["INSPECT_WORK"], env["INSPECT_SESSION_ID"]), (str(keep.parent), "ses_given_1"))
            self.assertIn("外面传的", line)
            self.assertFalse((root / "inspect-work").exists())

    def test_variant_and_oracle_dir(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            scene = self.scene(root, **{"oracle/solve.sh": "x\n", "oracle/answer.md": "x\n"})
            solve, note = smoke.smoke_inspect.oracle_solve(scene, "L0")
            self.assertEqual(solve, scene / "oracle" / "solve.sh")
            self.assertIn("没有 oracle-L0/", note)
            for name in ("solve.sh", "answer.md"):
                (scene / "oracle-L0").mkdir(exist_ok=True)
                (scene / "oracle-L0" / name).write_text("x\n", encoding="utf-8")
            self.assertEqual(smoke.smoke_inspect.oracle_solve(scene, "L0"), (scene / "oracle-L0" / "solve.sh", ""))
            self.assertEqual(smoke.smoke_inspect.oracle_solve(scene), (scene / "oracle" / "solve.sh", ""))
            self.assertEqual(smoke.smoke_inspect.variant_problem(scene, "L0"), "")
            (scene / "trigger.json").unlink()
            self.assertIn("只给巡检题", smoke.smoke_inspect.variant_problem(scene, "L0"))
            self.assertEqual(smoke.inspect_env({"A": "1"}, root, scene, ""), {"A": "1"})     # 诊断题原样返回
        self.assertEqual(smoke.parse_args(["INS-03", "--variant", "L0"]).variant, "L0")
        self.assertEqual(smoke.parse_args(["INS-03"]).variant, "")


if __name__ == "__main__":
    unittest.main()
