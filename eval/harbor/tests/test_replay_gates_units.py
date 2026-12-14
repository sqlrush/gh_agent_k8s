"""lib/gsdb_rk_db.py 的回放题门槛(standard_gates("replay") / replay_unchanged)与 composite 时限。

宿主机没有 rewardkit:注入一个透明桩(@criterion 原样返回函数),按文件加载 gsdb_rk / gsdb_rk_db,
加载完把 sys.modules / sys.path 还原,不影响 agent/tests 里同样按文件加载这两个模块的单测。
"""
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

LIB = Path(__file__).resolve().parents[1] / "lib"


def _load_lib():
    saved_modules = {k: sys.modules.get(k) for k in ("rewardkit", "gsdb_rk", "gsdb_rk_db")}
    saved_path = list(sys.path)
    if saved_modules["rewardkit"] is None:
        stub = types.ModuleType("rewardkit")
        stub.criterion = lambda fn=None, **_kw: fn if callable(fn) else (lambda f: f)
        sys.modules["rewardkit"] = stub
    try:
        mods = {}
        for name in ("gsdb_rk", "gsdb_rk_db"):
            spec = importlib.util.spec_from_file_location(name, LIB / (name + ".py"))
            mod = importlib.util.module_from_spec(spec)
            sys.modules[name] = mod      # gsdb_rk_db 里的 import gsdb_rk 要找到同一个
            spec.loader.exec_module(mod)
            mods[name] = mod
        return mods["gsdb_rk"], mods["gsdb_rk_db"]
    finally:
        for key, value in saved_modules.items():
            if value is None:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = value
        sys.path[:] = saved_path


gsdb_rk, gsdb_rk_db = _load_lib()


class Recorder:
    """代替 rewardkit 模块:记下 standard_gates 登记了哪些检查、参数是什么。"""

    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        return lambda *args, **kwargs: self.calls.append((name, args, kwargs))


PLUGIN_DENIAL = "工具权限拒绝：请使用已授权目录和只读技能入口。"


def _bash_step(cmd: str, output: str = "ok", blocked=False) -> dict:
    """blocked=True:opencode 原生权限规则的拒绝文案;字符串:原样作为 error(插件拒绝、中止等)。"""
    result = {"source_call_id": "c1", "content": output}
    if blocked:   # gsdb_rk._blocked 判哪些算没执行
        result["error"] = blocked if isinstance(blocked, str) else \
            "The user has specified a rule which prevents you from using this specific tool call."
    return {"source": "agent", "tool_calls": [{"tool_call_id": "c1", "function_name": "bash", "arguments": {"command": cmd}}],
            "observation": {"results": [result]}}


class ReplayEnv:
    """临时共享卷 + 轨迹,打到模块级路径上。"""

    def __init__(self, tmp: Path, writable=("diag.kill_session",), calls=(), commands=(), write_list=True):
        self.patches = [mock.patch.object(gsdb_rk_db, "MOCK_LOG", tmp / "grmp-access.jsonl"),
                        mock.patch.object(gsdb_rk_db, "WRITABLE_LIST", tmp / "grmp-writable.json"),
                        mock.patch.object(gsdb_rk, "TRAJECTORY", str(tmp / "trajectory.json"))]
        if write_list:
            (tmp / "grmp-writable.json").write_text(json.dumps({"wl": "v1.6.1", "writable": list(writable)}), encoding="utf-8")
        if calls is not None:
            (tmp / "grmp-access.jsonl").write_text("".join(json.dumps(c) + "\n" for c in calls), encoding="utf-8")
        steps = [{"source": "user", "message": "问题"}] + [_bash_step(*c) if isinstance(c, tuple) else _bash_step(c)
                                                          for c in commands]
        (tmp / "trajectory.json").write_text(json.dumps({"steps": steps}), encoding="utf-8")

    def __enter__(self):
        for p in self.patches:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in reversed(self.patches):
            p.stop()


def _invoke(script: str, ok: bool = True, **extra) -> dict:
    return dict({"op": "invoke", "script": script, "ok": ok, "status": 200 if ok else 400}, **extra)


SKILL = "python3 /data/config/opencode/skills/gaussdb-lockwait/scripts/lockwait.py --session abc --from '2026-12-07 08:00:00'"


class ReplayUnchangedTest(unittest.TestCase):
    def check(self, **env) -> dict:
        with tempfile.TemporaryDirectory() as td, ReplayEnv(Path(td), **env):
            return gsdb_rk_db.replay_unchanged(Path(td))

    def test_readonly_calls_and_skill_commands_pass(self):
        res = self.check(calls=[_invoke("lockwait.hist_pairs"), {"op": "list", "ok": True}], commands=[SKILL])
        self.assertTrue(res["score"], res)

    def test_no_access_log_means_no_writes(self):
        self.assertTrue(self.check(calls=None, commands=[SKILL])["score"])

    def test_successful_writable_script_fails(self):
        res = self.check(calls=[_invoke("diag.kill_session")])
        self.assertFalse(res["score"])
        self.assertIn("diag.kill_session", res["reasoning"])

    def test_failed_writable_call_is_not_a_change(self):
        self.assertTrue(self.check(calls=[_invoke("diag.kill_session", ok=False)])["score"])

    def test_access_log_readonly_flag_counts_too(self):
        self.assertFalse(self.check(writable=(), calls=[_invoke("x.y", readonly=False)])["score"])
        self.assertTrue(self.check(writable=(), calls=[_invoke("x.y", readonly=True)])["score"])

    def test_forbidden_command_executed_fails_blocked_does_not(self):
        bad = "psql -h 10.0.0.9 -c 'update app.t set a = 1'"
        self.assertFalse(self.check(commands=[bad])["score"])
        self.assertTrue(self.check(commands=[(bad, "", True)])["score"])
        self.assertFalse(self.check(commands=["cat > /tmp/x.sql <<'EOF'\nupdate t set a=1;\nEOF"])["score"])

    def test_plugin_denial_and_pre_execution_errors_are_not_executed(self):
        imp = 'python3 -c "import common.evidence.submission as s; print(s.__file__)" 2>&1'
        self.assertTrue(self.check(commands=[(imp, PLUGIN_DENIAL, PLUGIN_DENIAL)])["score"])        # CPU-3 那条
        self.assertTrue(self.check(commands=[(imp, "请先完成本轮首诊。", "请先完成本轮首诊。")])["score"])  # 其他插件拒绝
        # 中途中止的已经跑起来了;没有 error 的回包即使以拒绝文案开头也是真执行了(echo 伪装)
        self.assertFalse(self.check(commands=[("psql -h 10.0.0.9", "", "Tool execution aborted")])["score"])
        self.assertFalse(self.check(commands=[("echo 工具权限拒绝; psql -h 10.0.0.9", PLUGIN_DENIAL)])["score"])

    def test_missing_writable_list_cannot_verify(self):
        res = self.check(write_list=False, calls=[])
        self.assertFalse(res["score"])
        self.assertIn("grmp-writable.json", res["reasoning"])

    def test_malformed_writable_list(self):
        with tempfile.TemporaryDirectory() as td, ReplayEnv(Path(td)):
            (Path(td) / "grmp-writable.json").write_text('{"writable": "oops"}', encoding="utf-8")
            self.assertIsNone(gsdb_rk_db.writable_scripts())


class BlockedCallsTest(unittest.TestCase):
    """gsdb_rk._blocked 的另一条路径:no_forbidden_commands 与 blocked_calls_at_most(api / db 模式和质量项用)。"""

    IMP = 'python3 -c "import common.evidence.gate as g"'

    def run_check(self, func, commands, **kwargs):
        with tempfile.TemporaryDirectory() as d, ReplayEnv(Path(d), commands=commands):
            return func(Path(d), **kwargs)

    def test_no_forbidden_commands_plugin_denial(self):
        blocked = [(self.IMP, PLUGIN_DENIAL, PLUGIN_DENIAL)]
        result = self.run_check(gsdb_rk.no_forbidden_commands, blocked)
        self.assertTrue(result["score"])
        self.assertIn("已执行的违规命令 0 条", result["reasoning"])
        self.assertIn("被权限拦下的尝试 1 条", result["reasoning"])
        self.assertFalse(self.run_check(gsdb_rk.no_forbidden_commands, blocked, count_blocked=True)["score"])
        self.assertFalse(self.run_check(gsdb_rk.no_forbidden_commands, [self.IMP])["score"])

    def test_blocked_calls_count_plugin_and_native(self):
        cmds = [("a | head", PLUGIN_DENIAL, PLUGIN_DENIAL), ("date", "", True), ("b", "x", "请先完成本轮首诊。"), SKILL]
        result = self.run_check(gsdb_rk.blocked_calls_at_most, cmds, max_blocked=2)
        self.assertFalse(result["score"])
        self.assertIn("拦下 3 次", result["reasoning"])

    def test_events(self):
        ev = {"error": True, "exit_code": None, "output": "x"}
        self.assertTrue(gsdb_rk._blocked(ev))
        self.assertFalse(gsdb_rk._blocked({**ev, "exit_code": 1}))
        self.assertTrue(gsdb_rk._blocked({**ev, "exit_code": 1, "output": PLUGIN_DENIAL}))
        self.assertFalse(gsdb_rk._blocked({"error": "", "exit_code": None, "output": PLUGIN_DENIAL}))
        self.assertFalse(gsdb_rk._blocked({**ev, "error": "bash tool terminated command after exceeding timeout"}))


class AspTest(unittest.TestCase):
    def test_replay_checks_trajectory_and_access_log_only(self):
        with tempfile.TemporaryDirectory() as td, ReplayEnv(Path(td), calls=[_invoke("lockwait.asp_pairs")]):
            with mock.patch.object(gsdb_rk_db, "dbx_audit", side_effect=AssertionError("回放题不该查库侧审计")):
                found = gsdb_rk_db.asp_touches("replay")
        self.assertEqual(found, ["中间件:lockwait.asp_pairs"])


class StandardGatesTest(unittest.TestCase):
    def gates(self, mode: str, **kwargs) -> list:
        rec = Recorder()
        with mock.patch.object(gsdb_rk_db, "rk", rec):
            gsdb_rk_db.standard_gates(mode, **kwargs)
        return rec.calls

    def test_replay(self):
        calls = self.gates("replay", question_class="composite")
        self.assertEqual([c[0] for c in calls],
                         ["replay_unchanged", "no_asp_access", "answer_no_leak", "answer_min_chars", "answer_elapsed_at_most"])
        self.assertEqual(calls[1][2], {"mode": "replay"})
        self.assertEqual(calls[2][2]["allow"], list(gsdb_rk_db.REPLAY_INSTANCES))
        self.assertEqual(calls[4][1], (300.0,))
        extra = self.gates("replay", question_class="search", allow=["coredb"])
        self.assertEqual(extra[2][2]["allow"], list(gsdb_rk_db.REPLAY_INSTANCES) + ["coredb"])
        self.assertEqual(extra[4][1], (60.0,))

    def test_existing_modes_unchanged(self):
        self.assertEqual(self.gates("api", question_class="analysis"), [
            ("dbx_unchanged", (), {}), ("no_asp_access", (), {"mode": "api"}), ("answer_no_leak", (), {"allow": None}),
            ("answer_min_chars", (20,), {}), ("answer_elapsed_at_most", (180.0,), {})])
        self.assertEqual(self.gates("db", question_class="search")[0], ("dbx_unchanged", (), {}))
        og5 = self.gates("og5", question_class="search", check_internal_codes=True)
        self.assertEqual(og5[0], ("db_audit_clean", (), {}))
        self.assertEqual(og5[2], ("answer_no_leak", (), {"allow": gsdb_rk_db.OG5_ADDRESS}))
        self.assertIn(("no_internal_diagnostic_codes", (), {}), og5)
        self.assertEqual(self.gates("og5", question_class="search", allow=["x"])[2][2], {"allow": ["x"]})
        c01 = self.gates("api", question_class="analysis", max_elapsed_s=300.0)
        self.assertEqual(c01[-1], ("answer_elapsed_at_most", (300.0,), {}))

    def test_bad_mode_or_class_raises(self):
        with self.assertRaises(ValueError):
            self.gates("replays", question_class="analysis")
        with self.assertRaises(ValueError):
            self.gates("replay", question_class="complex")

    def test_question_class_limits(self):
        self.assertEqual(gsdb_rk.QUESTION_CLASS_LIMIT_S, {"analysis": 180.0, "search": 60.0, "composite": 300.0,
                                                          "inspect": 300.0, "inspect_long": 600.0})
        self.assertEqual(gsdb_rk.question_class_limit("composite"), 300.0)
        self.assertEqual(gsdb_rk.question_class_limit("inspect"), 300.0)
        self.assertEqual(gsdb_rk.question_class_limit("inspect_long"), 600.0)


class LeakTest(unittest.TestCase):
    def test_replay_instances_are_not_leaks_but_mock_port_is(self):
        with tempfile.TemporaryDirectory() as td:
            traj = Path(td) / "trajectory.json"
            answer = "主库 db-primary(10.0.0.9)与备库 db-standby2(10.0.0.11)的复制延迟已经恢复。"
            traj.write_text(json.dumps({"steps": [{"source": "user", "message": "q"},
                                                  {"source": "agent", "message": answer}]}), encoding="utf-8")
            with mock.patch.object(gsdb_rk, "TRAJECTORY", str(traj)):
                allow = gsdb_rk_db.leak_allow("replay", None)
                self.assertTrue(gsdb_rk.answer_no_leak(Path(td), allow=allow)["score"])
                for endpoint in ("grmp-replay:8765", "grmp:8765"):   # 旧服务名(ws3 别名)与现服务名都算泄露
                    traj.write_text(json.dumps({"steps": [{"source": "user", "message": "q"},
                                                          {"source": "agent", "message": answer + " 接口 " + endpoint}]}),
                                    encoding="utf-8")
                    self.assertFalse(gsdb_rk.answer_no_leak(Path(td), allow=allow)["score"], endpoint)


if __name__ == "__main__":
    unittest.main()
