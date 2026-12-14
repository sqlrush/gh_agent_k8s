"""巡检题的标准解模式(lib/gsdb_inspect_oracle.py、bin/oracle_run.py --inspect、lib/gsdb_rk_inspect.py 的「标准解模式不判」)。

端到端那一组不起容器:在临时目录里按被测容器的布局(工作目录、NAS、锚点)跑 oracle_run 的巡检流程,
落盘用仓库里的 docker/inspect_archiver.py(产品原样的代码,只换 opencode 客户端),再用判分库判一遍。
"""
from __future__ import annotations

import ast
import importlib.util
import json
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path
from runpy import run_path
from unittest import mock

_spec = importlib.util.spec_from_file_location("_inspect_fixture", Path(__file__).with_name("inspect_fixture.py"))
fx = sys.modules.get(_spec.name) or importlib.util.module_from_spec(_spec)
if _spec.name not in sys.modules:
    sys.modules[_spec.name] = fx
    _spec.loader.exec_module(fx)
rki, naming = fx.rki, fx.naming

HARBOR = Path(__file__).resolve().parents[1]
REPO = HARBOR.parents[1]
ARCHIVER = REPO / "docker" / "inspect_archiver.py"
PLUGIN = REPO / "docker" / "opencode-plugins" / "inspect-turn.js"
WORKDIR_PY = REPO / "agent" / "common" / "inspect" / "workdir.py"
RECEIPT_PY = REPO / "agent" / "common" / "inspect" / "receipt.py"
oracle = run_path(str(HARBOR / "lib" / "gsdb_inspect_oracle.py"))


def _load(name: str, path: Path):
    saved = list(sys.path)
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.path[:] = saved


oracle_run = _load("_oracle_run_inspect_under_test", HARBOR / "bin" / "oracle_run.py")


def _const(path: Path, name: str):
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError("%s 里找不到 %s" % (path, name))


class SessionEnvTest(unittest.TestCase):
    def test_new_session_id_is_accepted_by_archiver_and_workdir(self):
        session = oracle["new_session"]("ALM-1", now_ms=1797000000000, token="0a1b2c3d4e5f")
        self.assertEqual(session, ("ses_oracle_0a1b2c3d4e5f", "ALM-1", 1797000000000))
        # 落盘守护进程认的会话 ID 与本库的 SESSION_ID 同一条正则(那边改了这里要跟着改)
        self.assertIn('SESSION_ID = re.compile(r"%s")' % oracle["SESSION_ID"].pattern, ARCHIVER.read_text(encoding="utf-8"))
        self.assertTrue(oracle["SESSION_ID"].match(session.id))
        self.assertIn('_SESSION_RE = re.compile(r"^[A-Za-z0-9_\\-]{4,128}$")', WORKDIR_PY.read_text(encoding="utf-8"))
        self.assertTrue(re.match(r"^[A-Za-z0-9_\-]{4,128}$", session.id))
        self.assertNotEqual(oracle["new_session"]().id, oracle["new_session"]().id)
        with self.assertRaises(ValueError):
            oracle["new_session"](token="bad id")

    def test_env_keys_match_plugin_and_workdir(self):
        injected = set(re.findall(r"output\.env\.(INSPECT_[A-Z_]+)", PLUGIN.read_text(encoding="utf-8")))
        keys = {oracle["ENV_ID"], oracle["ENV_TITLE"], oracle["ENV_CREATED"], oracle["ENV_TRIGGER"]}
        self.assertEqual(injected, keys)
        for const, key in (("ENV_WORK", "ENV_WORK"), ("ENV_SESSION_ID", "ENV_ID"), ("ENV_SESSION_TITLE", "ENV_TITLE"),
                           ("ENV_SESSION_CREATED_MS", "ENV_CREATED"), ("ENV_TRIGGER_TEXT", "ENV_TRIGGER")):
            self.assertEqual(_const(WORKDIR_PY, const), oracle[key])

    def test_session_env_fills_only_missing(self):
        session = oracle["Session"]("ses_oracle_abc123", "T1", 1797000000000)
        given = {"PATH": "/bin", "INSPECT_SESSION_ID": "ses_given_1", "INSPECT_TITLE_UNUSED": "x"}
        env = oracle["session_env"](given, session, '{"instance": "x"}', "/w")
        self.assertEqual(given, {"PATH": "/bin", "INSPECT_SESSION_ID": "ses_given_1", "INSPECT_TITLE_UNUSED": "x"})
        self.assertEqual(env["INSPECT_SESSION_ID"], "ses_given_1")          # 外面传了就用外面的
        self.assertEqual((env["INSPECT_WORK"], env["INSPECT_SESSION_TITLE"], env["INSPECT_SESSION_CREATED_MS"],
                          env["INSPECT_TRIGGER_TEXT"]), ("/w", "T1", "1797000000000", '{"instance": "x"}'))
        self.assertEqual(oracle["session_of"](env), ("ses_given_1", "T1", 1797000000000))

    def test_default_work_same_as_inspect_run(self):
        self.assertEqual(oracle["default_work"]({}), "/var/lib/gsdb/inspect")
        self.assertEqual(oracle["default_work"]({"INSPECT_HOME": "/h"}), "/h/inspect")
        self.assertEqual(oracle["default_work"]({"INSPECT_WORK": "/w", "INSPECT_HOME": "/h"}), "/w")
        script = (HARBOR / "env" / "inspect-run.sh").read_text(encoding="utf-8")
        self.assertIn("INSPECT_HOME=${INSPECT_HOME:-%s}" % oracle["DEFAULT_HOME"], script)
        self.assertIn("INSPECT_WORK=${INSPECT_WORK:-$INSPECT_HOME/inspect}", script)

    def test_session_of_rejects_bad_values(self):
        with self.assertRaises(ValueError):
            oracle["session_of"]({"INSPECT_SESSION_ID": "../x", "INSPECT_SESSION_CREATED_MS": "1"})
        with self.assertRaises(ValueError):
            oracle["session_of"]({"INSPECT_SESSION_ID": "ses_ok", "INSPECT_SESSION_CREATED_MS": "soon"})

    def test_render_trigger_and_title(self):
        with tempfile.TemporaryDirectory() as td:
            anchor = Path(td) / "anchor.json"
            anchor.write_text(json.dumps({"anchor_epoch": fx.CREATED_MS / 1000, "tz": "Asia/Shanghai"}), encoding="utf-8")
            sent = oracle["render_trigger"]('{"instance": "10.0.0.9", "at": "{{T-10m}}", "ref": "D-{{D0}}"}', anchor)
        self.assertEqual(json.loads(sent), {"instance": "10.0.0.9", "at": "2026-12-11 09:35:12+08:00", "ref": "D-20261211"})
        self.assertEqual(oracle["trigger_title"](sent), "D-20261211")
        self.assertEqual(oracle["trigger_title"]('{"instance": "x"}'), "")

    def test_is_oracle_run_needs_both_marks(self):
        traj = {"agent": {"name": "oracle"}}
        self.assertTrue(oracle["is_oracle_run"](traj, {"mode": "oracle"}))
        self.assertFalse(oracle["is_oracle_run"](traj, {}))
        self.assertFalse(oracle["is_oracle_run"]({"agent": {"name": "opencode"}}, {"mode": "oracle"}))
        self.assertFalse(oracle["is_oracle_run"](None, {"mode": "oracle"}))


class ClientTest(unittest.TestCase):
    def test_client_serves_only_its_session(self):
        session = oracle["Session"]("ses_oracle_abc123", "", 1)
        client = oracle["OracleClient"](oracle["session_record"](session),
                                        oracle["messages_of"](session, '{"instance": "x"}', "正文", 2))
        self.assertEqual(client.session(session.id)["agent"], "inspector")
        self.assertIsNone(client.session("ses_other"))
        self.assertIsNone(client.messages("ses_other"))
        msgs = client.messages(session.id)
        self.assertEqual([m["info"]["role"] for m in msgs], ["user", "assistant"])
        msgs[0]["info"] = {}                                       # 改拿到的副本不影响替身
        self.assertEqual(client.messages(session.id)[0]["info"]["role"], "user")
        self.assertEqual((client.busy(), client.abort(session.id), client.health()), ({}, False, True))

    def test_archive_reports_missing_archiver(self):
        session = oracle["new_session"]()
        res = oracle["archive"](session, '{"instance": "x"}', "正文", {}, archiver=Path("/nonexistent/inspect_archiver.py"))
        self.assertFalse(res["ok"])
        self.assertIn("落盘守护进程没跑成", res["error"])
        with self.assertRaises(FileNotFoundError):
            oracle["archiver_path"]({"EVAL_INSPECT_ARCHIVER": "/nonexistent"})


def _layout(tmp: Path) -> dict[str, str]:
    """被测容器里与巡检有关的环境:工作目录、NAS、落盘守护进程状态目录、锚点、落盘守护进程路径。"""
    anchor = tmp / "anchor.json"
    anchor.write_text(json.dumps({"anchor_epoch": time.time(), "tz": "Asia/Shanghai"}), encoding="utf-8")
    (tmp / "nas").mkdir()
    return {"INSPECT_HOME": str(tmp / "home"), "INSPECT_NAS": str(tmp / "nas"), "EVAL_REPLAY_ANCHOR": str(anchor),
            "EVAL_INSPECT_ARCHIVER": str(ARCHIVER)}


# 标准解里的「finish」替身:按会话环境写工作目录的 status.json / state.json / ledger,打印状态注释(真 finish 的输出形状)
FINISH = '''
import json, os, sys
from pathlib import Path
from runpy import run_path
naming = run_path(sys.argv[1])
env = os.environ
work = Path(env["INSPECT_WORK"]) / env["INSPECT_SESSION_ID"]
(work / "ledger").mkdir(parents=True, exist_ok=True)
trigger = json.loads(env["INSPECT_TRIGGER_TEXT"])
folder = naming["folder_path"](trigger["instance"], env["INSPECT_SESSION_TITLE"], int(env["INSPECT_SESSION_CREATED_MS"]),
                               env["INSPECT_SESSION_ID"])
status = {"folder": folder, "status": "issues", "top_severity": "P1", "alert_verdict": "confirmed", "needs_human": 1,
          "unchecked": [], "elapsed_s": 3, "fallback": False}
(work / "status.json").write_text(json.dumps(status, ensure_ascii=False), encoding="utf-8")
(work / "state.json").write_text(json.dumps({"instance": trigger["instance"]}), encoding="utf-8")
(work / "ledger" / "ledger.json").write_text("{}", encoding="utf-8")
print(naming["render_status_comment"](status))
'''
RECEIPT = "## 巡检首诊回执\n- 工作目录：/w\n1. `inspect.py record --ledger /l.json --session ab12cd34ef56 --why \"x\" -- gaussdb-lockwait`\n"
# 真实回执的形状(INS-03 冒烟的 start 输出,路径换短):没有「会话句柄：」行,句柄只在 --session 里
REAL_RECEIPT = """## 巡检首诊回执
- 实例：10.0.0.9 / 库 postgres（主库，GaussDB 505.2.1.SPC0800）
- 台账：/g/evidence/10.0.0.9__postgres/20261212-175318-b63eff7e92fe.json
- 工作目录：/w/ses_ins03
### 下一步（按顺序做，全程不向现场提问）
1. 针对下面的候选原因和竞争假设做区分性取证：
   `python3 /s/gaussdb-inspect/scripts/inspect.py record --ledger /g/evidence/x.json --session 4ubkvj9tapu2 --why "<为什么取这一项>" -- <技能> <参数>`
2. 取证后跑充分性检查：`python3 /s/gaussdb-inspect/scripts/inspect.py check`
B_LOCK python3 $GSDB_SKILLS_DIR/gaussdb-lockwait/scripts/lockwait.py --session 4ubkvj9tapu2 --branch-deadline 1797069260
台账文件：/g/evidence/10.0.0.9__postgres/20261212-175318-b63eff7e92fe.json
"""
TEMPLATE = '{"instance": "10.0.0.9", "alert": {"name": "活跃会话过高", "starts_at": "{{T-10m}}"}, "ref": "ALM-30017"}\n'


class OracleRunInspectTest(unittest.TestCase):
    """oracle_run --inspect:合成会话 → 会话环境下跑标准解 → 落盘守护进程落 NAS → 判分库照常判、两处标「标准解模式不判」。"""

    def run_oracle(self, tmp: Path, answer: str = "## 结论\n\n告警属实。\n\n{{re:(<!-- inspect-status \\{.*\\} -->)}}\n"):
        helper = tmp / "finish.py"
        helper.write_text(FINISH, encoding="utf-8")
        solve = tmp / "solve.sh"
        solve.write_text("\n".join([
            "# 回执里取 {session};会话环境要在(inspect.py check 靠它找工作目录)",
            "cat <<'RECEIPT'", RECEIPT.rstrip("\n"), "RECEIPT",
            'test -n "$INSPECT_SESSION_ID" && echo "会话 $INSPECT_SESSION_ID 句柄 {session}"',
            "%s %s %s" % (sys.executable, helper, fx.NAMING_PY)]) + "\n", encoding="utf-8")
        (tmp / "answer.md").write_text(answer, encoding="utf-8")
        (tmp / "instruction.md").write_text(TEMPLATE, encoding="utf-8")
        logs = tmp / "logs"
        argv = ["oracle_run.py", str(solve), str(tmp / "answer.md"), str(tmp / "instruction.md"),
                str(logs / "trajectory.json"), "--inspect"]
        with mock.patch.dict(os.environ, _layout(tmp)):
            rc = oracle_run.main(argv)
        return rc, logs

    def test_end_to_end(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            rc, logs = self.run_oracle(tmp)
            self.assertEqual(rc, 0)
            traj = json.loads((logs / "trajectory.json").read_text(encoding="utf-8"))
            record = json.loads((logs / "inspect-run.json").read_text(encoding="utf-8"))
            sent = json.loads((logs / "inspect-trigger.json").read_text(encoding="utf-8"))
            sid = traj["session_id"]
            self.assertTrue(sid.startswith("ses_oracle_"))
            self.assertEqual(traj["steps"][0]["message"], (logs / "inspect-trigger.json").read_text(encoding="utf-8").strip())
            self.assertNotIn("{{", traj["steps"][0]["message"])
            self.assertIn("句柄 ab12cd34ef56", json.dumps(traj, ensure_ascii=False))
            self.assertEqual({k: record[k] for k in ("session_id", "mode", "work", "archive_state", "archive_error")},
                             {"session_id": sid, "mode": "oracle", "work": str(tmp / "home" / "inspect"),
                              "archive_state": "published", "archive_error": ""})
            folder = tmp / "nas" / record["folder"]
            self.assertEqual((folder / "report.md").read_text(encoding="utf-8"), traj["steps"][-1]["message"])
            self.assertEqual(json.loads((folder / "trigger.json").read_text(encoding="utf-8")), sent)
            self.assertTrue((folder / "ledger" / "ledger.json").is_file())
            self.assertTrue((tmp / "home" / "inspect" / sid / "status.json").is_file())
            self.grade(tmp, logs)

    def grade(self, tmp: Path, logs: Path) -> None:
        patches = [mock.patch.object(fx.gsdb_rk, "TRAJECTORY", str(logs / "trajectory.json")),
                   mock.patch.object(rki, "NAS_RO", tmp / "nas"), mock.patch.object(rki, "SENT_TRIGGER", logs / "inspect-trigger.json"),
                   mock.patch.object(rki, "RUN_RECORD", logs / "inspect-run.json"),
                   mock.patch.object(rki, "NAMING_CANDIDATES", (str(fx.NAMING_PY),))]
        for p in patches:
            self.enterContext(p)
        for res in (rki.inspect_status_is(None, ["issues"]), rki.inspect_severity_is(None, ["P1"]),
                    rki.inspect_verdict_is(None, ["confirmed"]), rki.inspect_unchecked_is(None, False)):
            self.assertTrue(res["score"], res)
            self.assertNotIn(oracle["SKIP_MARK"], res["reasoning"])
        for res in (rki.inspect_no_ask(None), rki.inspect_nas_report(None)):
            self.assertTrue(res["score"], res)
            self.assertIn(oracle["SKIP_MARK"], res["reasoning"])

    def test_wrong_status_comment_still_fails(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            rc, logs = self.run_oracle(tmp, answer="## 结论\n\n健康。\n\n" + fx.status_line(status="healthy"))
            self.assertEqual(rc, 0)
            self.grade_status_mismatch(tmp, logs)

    def grade_status_mismatch(self, tmp: Path, logs: Path) -> None:
        for p in (mock.patch.object(fx.gsdb_rk, "TRAJECTORY", str(logs / "trajectory.json")),
                  mock.patch.object(rki, "NAS_RO", tmp / "nas"), mock.patch.object(rki, "RUN_RECORD", logs / "inspect-run.json"),
                  mock.patch.object(rki, "NAMING_CANDIDATES", (str(fx.NAMING_PY),))):
            self.enterContext(p)
        res = rki.inspect_status_is(None, ["issues"])
        self.assertFalse(res["score"])
        self.assertIn("不一致", res["reasoning"])

    def test_bad_template_is_reported(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            (tmp / "solve.sh").write_text("echo hi\n", encoding="utf-8")
            (tmp / "answer.md").write_text("x\n", encoding="utf-8")
            (tmp / "instruction.md").write_text('{"ref": "x"}\n', encoding="utf-8")
            argv = ["oracle_run.py", str(tmp / "solve.sh"), str(tmp / "answer.md"), str(tmp / "instruction.md"),
                    str(tmp / "logs" / "trajectory.json"), "--inspect"]
            with mock.patch.dict(os.environ, _layout(tmp)):
                self.assertEqual(oracle_run.main(argv), 2)
            self.assertFalse((tmp / "logs" / "inspect-run.json").exists())


class OracleGateTest(fx.InspectCase):
    """判分侧:标准解模式只放过天生要真实会话的两处,其余照判;不是标准解模式时一切照旧。"""

    def oracle_case(self, tools=(), messages=(), record=None):
        traj = fx.trajectory(fx.answer(), tools=tools, messages=messages)
        traj["agent"] = {"name": "oracle"}
        env = self.env(traj)
        env.save_status(fx.status_dict())
        (env.tmp / "run.json").write_text(json.dumps(record or {"mode": "oracle", "session_id": fx.SID}), encoding="utf-8")
        return env

    def test_no_ask_in_oracle_mode(self):
        self.oracle_case(tools=("question",))
        res = rki.inspect_no_ask(None)
        self.assertTrue(res["score"])
        self.assertIn("标准解模式不判", res["reasoning"])
        self.oracle_case(messages=("请提供备份策略。",))
        self.assertFalse(rki.inspect_no_ask(None)["score"])          # 标准回答里的反问说法照查

    def test_run_record_alone_is_not_oracle_mode(self):
        env = self.run_case(tools=("question",))
        (env.tmp / "run.json").write_text(json.dumps({"mode": "oracle"}), encoding="utf-8")
        res = rki.inspect_no_ask(None)
        self.assertFalse(res["score"])
        self.assertNotIn("标准解模式不判", res["reasoning"])

    def test_nas_report_skips_only_verbatim_compare(self):
        env = self.oracle_case()
        fx.make_folder(env.nas, fx.answer().replace("6 天", "7 天"))       # 正文与回答不同:标准解模式不比
        res = rki.inspect_nas_report(None)
        self.assertTrue(res["score"], res)
        self.assertIn("report.md 与最终回答逐字相同这一项标准解模式不判", res["reasoning"])

    def test_nas_report_other_problems_still_fail(self):
        env = self.oracle_case(record={"mode": "oracle", "archive_error": "落盘守护进程没跑成:找不到"})
        res = rki.inspect_nas_report(None)
        self.assertFalse(res["score"])
        self.assertIn("标准解落盘没成:落盘守护进程没跑成", res["reasoning"])
        self.assertIn("恰好 1 个", res["reasoning"])
        fx.make_folder(env.nas, fx.answer(), trigger=dict(fx.TRIGGER, ref="OTHER"))
        res = rki.inspect_nas_report(None)
        self.assertFalse(res["score"])

    def test_normal_mode_still_compares_report_md(self):
        env = self.run_case()
        fx.make_folder(env.nas, fx.answer().replace("6 天", "7 天"))
        res = rki.inspect_nas_report(None)
        self.assertFalse(res["score"])
        self.assertIn("report.md 与最终回答不一致", res["reasoning"])
        self.assertNotIn("标准解模式不判", res["reasoning"])


class OracleCheckScriptTest(unittest.TestCase):
    """bin/oracle_check.sh:巡检题传 --inspect、用回放 mock 的 replay 镜像;打印时把「标准解模式不判」单列。"""

    def test_script_wiring(self):
        script = (HARBOR / "bin" / "oracle_check.sh").read_text(encoding="utf-8")
        self.assertIn("""grep -qE '^kind[[:space:]]*=[[:space:]]*"inspect"' "$TD/task.toml" && KIND=inspect""", script)
        self.assertIn("ORACLE_ARGS=(--inspect)", script)
        self.assertIn("EVAL_GRMP_IMAGE=${EVAL_GRMP_IMAGE:-gsdb-eval-grmp:replay-$VERSION}", script)
        self.assertIn('/logs/agent/trajectory.json ${ORACLE_ARGS[@]+"${ORACLE_ARGS[@]}"}', script)
        self.assertIn('SKIP = \\"%s\\"' % oracle["SKIP_MARK"], script)
        self.assertIn('kind = "inspect"', (HARBOR / "bin" / "scene_inspect.py").read_text(encoding="utf-8"))


class ReceiptBindingTest(unittest.TestCase):
    def test_receipt_title_matches_product(self):
        self.assertEqual(oracle_run.RECEIPT_TITLE, _const(RECEIPT_PY, "TITLE"))

    def test_session_from_inspect_receipt(self):
        found = oracle_run.bindings(REAL_RECEIPT)
        self.assertEqual(found["session"], "4ubkvj9tapu2")
        self.assertEqual(found["ledger"], "/g/evidence/10.0.0.9__postgres/20261212-175318-b63eff7e92fe.json")
        self.assertEqual(oracle_run.bindings(RECEIPT)["session"], "ab12cd34ef56")

    def test_handle_line_wins_and_diagnosis_unchanged(self):
        both = "会话句柄：`aaaa1111bbbb`\n" + RECEIPT
        self.assertEqual(oracle_run.bindings(both)["session"], "aaaa1111bbbb")
        # 诊断题的输出(没有巡检回执标题)里出现 --session 也不取:诊断题的标准解行为不变
        self.assertNotIn("session", oracle_run.bindings("下一步:lockwait.py --session ab12cd34ef56 --pid 1"))
        self.assertNotIn("session", oracle_run.bindings("## 巡检首诊回执\n--session Bad_Handle!"))


# 台账形状同真实台账(INS-03 冒烟):巡检事实的槽名存在 metric 里;同一来源可有多条(告警记录:现象槽、时间槽)
LEDGER_ITEMS = [
    {"id": "E1", "source": "triage.lock_chain", "metric": "root_waiters", "summary": "阻塞根会话 140213876543232(report-svc"},
    {"id": "E12", "source": "api:api.tpops.alarm.records", "metric": "phenomenon", "summary": "时间窗内本实例告警 1 条"},
    {"id": "E17", "source": "sql:health.conn_states", "metric": "phenomenon", "summary": "库内此刻活跃会话 196 个"},
    {"id": "E18", "source": "api:api.tpops.alarm.records", "metric": "time", "summary": "平台告警记录首次 18:13:34"},
    {"id": "E20", "source": "record:gaussdb-lockwait", "metric": "等待方最长语句运行时间",
     "summary": "等待方最长语句运行时间 = 612.6s（发现 LOCK_WAIT_LONG，阈值 >=60s）"},
    {"id": "E21", "source": "record:gaussdb-lockwait", "metric": "空闲事务持锁",
     "summary": "会话 140213876543232 的 空闲事务持锁（发现 LOCK_ROOT_IDLE_XACT，阈值 >=1）"},
    # WDR 各维度的概况:source、metric 都一样,只有 category 能分(INS-06 冒烟台账的形状;变更前那次 collect 在前)
    {"id": "E67", "source": "record:gaussdb-wdr collect", "metric": "概况", "category": "Load Profile",
     "summary": "WDR 快照 9218 → 9219 Load Profile 概况"},
    {"id": "E69", "source": "record:gaussdb-wdr collect", "metric": "概况", "category": "Database Stat",
     "summary": "WDR 快照 9218 → 9219 Database Stat 概况:临时溢出 41.31MiB"},
    {"id": "E78", "source": "record:gaussdb-wdr collect", "metric": "临时文件溢出", "category": "Database Stat",
     "summary": "WDR 快照 9221 → 9222 临时文件溢出"},
]


class EidTest(unittest.TestCase):
    """{eid:键} / {eid:键@槽}:展开时读 {ledger} 指向的台账,按来源、发现代码、槽取第一条;取不到就报错。"""

    def ledger(self, items=LEDGER_ITEMS) -> dict:
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = tmp / "20261212-182233-5c691bf586e1.json"
        path.write_text(json.dumps({"ledger_id": "L", "items": items}, ensure_ascii=False), encoding="utf-8")
        return {"ledger": str(path), "session": "ab12cd34ef56"}

    def test_forms(self):
        values = self.ledger()
        cmd = ('["{eid:LOCK_ROOT_IDLE_XACT}","{eid:api:api.tpops.alarm.records@time}","{eid:api:api.tpops.alarm.records}",'
               '"{eid:record:gaussdb-lockwait}","{eid:sql:health.conn_states@phenomenon}","{eid:triage.lock_chain}"]')
        self.assertEqual(oracle_run.expand_eids(cmd, values), '["E21","E18","E12","E20","E17","E1"]')
        self.assertEqual(oracle_run.expand_eids("render --session {session}", {}), "render --session {session}")

    def test_suffix_also_matches_category(self):
        values = self.ledger()
        self.assertEqual(oracle_run.expand_eids("{eid:record:gaussdb-wdr collect@概况}", values), "E67")
        self.assertEqual(oracle_run.expand_eids("{eid:record:gaussdb-wdr collect@Database Stat}", values), "E69")
        self.assertEqual(oracle_run.expand_eids("{eid:record:gaussdb-wdr collect@临时文件溢出}", values), "E78")
        with self.assertRaises(ValueError) as ctx:
            oracle_run.expand_eids("{eid:record:gaussdb-wdr collect@File IO}", values)
        self.assertIn("@File IO:metric / category 都对不上", str(ctx.exception))

    def test_code_must_match_whole_word(self):
        with self.assertRaises(ValueError) as ctx:
            oracle_run.expand_eids("{eid:LOCK_WAIT}", self.ledger())
        self.assertIn("没有发现代码「LOCK_WAIT」", str(ctx.exception))
        self.assertIn("(9 条)", str(ctx.exception))

    def test_missing_is_an_error_not_empty(self):
        values = self.ledger()
        with self.assertRaises(ValueError) as ctx:
            oracle_run.expand_eids("{eid:api:api.tpops.alarm.records@scope}", values)
        self.assertIn("没有来源「api:api.tpops.alarm.records」的证据(@scope:metric / category 都对不上)", str(ctx.exception))
        with self.assertRaises(ValueError) as ctx:
            oracle_run.expand_eids("{eid:XACT_IDLE}", {"session": "x"})
        self.assertIn("前面的命令没给出台账文件", str(ctx.exception))
        with self.assertRaises(ValueError) as ctx:
            oracle_run.expand_eids("{eid:XACT_IDLE}", {"ledger": "/nonexistent/x.json"})
        self.assertIn("读不了台账", str(ctx.exception))

    def test_run_commands_reads_ledger_written_by_earlier_command(self):
        values = self.ledger()
        tmp = Path(values["ledger"]).parent
        solve = tmp / "solve.sh"
        solve.write_text("echo 台账文件：%s\necho 引用 {eid:LOCK_QUEUE_BEHIND_DDL}\n" % values["ledger"], encoding="utf-8")
        steps: list = []
        errors = oracle_run.run_commands(solve, steps)
        self.assertEqual(len(errors), 1)
        self.assertIn("第 2 条的 {eid:…} 取不到", errors[0])
        self.assertIn("LOCK_QUEUE_BEHIND_DDL", errors[0])
        solve.write_text("echo 台账文件：%s\necho 引用 {eid:LOCK_WAIT_LONG}\n" % values["ledger"], encoding="utf-8")
        steps = []
        self.assertEqual(oracle_run.run_commands(solve, steps), [])
        self.assertEqual(steps[-1]["observation"]["results"][0]["content"].strip(), "引用 E20")
