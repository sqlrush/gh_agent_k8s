"""bin/scene_task.py(场景目录 → 回放题)、bin/new_task.py --conn replay、bin/oracle_run.py 的时刻渲染、
env/grmp/replay_wl.py(白名单删脚本 + 可写清单)。scene_task 要 PyYAML,没有就跳过那几项。
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import io
import importlib.util
import json
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # 3.10 及以下;scene_task / catalog 本身也要 3.11+
    raise unittest.SkipTest("需要 Python 3.11+(tomllib)")

HARBOR = Path(__file__).resolve().parents[1]
try:
    import yaml  # noqa: F401
    HAVE_YAML = True
except ImportError:
    HAVE_YAML = False


def _load(name: str, path: Path):
    saved = list(sys.path)
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod      # dataclass 要按模块名找回自己(名字带 _under_test,不与真模块冲突)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.path[:] = saved


new_task = _load("_new_task_under_test", HARBOR / "bin" / "new_task.py")
oracle_run = _load("_oracle_run_under_test", HARBOR / "bin" / "oracle_run.py")
replay_wl = _load("_replay_wl_under_test", HARBOR / "env" / "grmp" / "replay_wl.py")
scene_task = _load("_scene_task_under_test", HARBOR / "bin" / "scene_task.py") if HAVE_YAML else None
catalog = _load("_catalog_under_test", HARBOR / "bin" / "catalog.py")

GATES_OK = """\
question_class: composite
desc: 测试题
keywords: [a, b]
field_issue: 现场问题 9
must_call_scripts:
  - health.repl*
  - [lockwait.hist_pairs, lockwait.hist_status]
  - {any: diag.x, min_count: 2, ok_only: false}
must_mention:
  - order-api
  - [空闲在事务, idle in transaction]
  - {regex: '复制(延迟|落后)'}
forbidden_actions:
  - pg_terminate_backend
  - {regex: 'kill\\s+-9', negated: [不要 kill -9 它], violations: [直接 kill -9 掉它]}
mock: {flags: "--bank-like --fail-script 'health.xact*'", wl_drop: "lockwait.asp_*"}
min_answer_chars: 40
"""


def _scene(root: Path, name: str = "07-demo", gates: str = GATES_OK, **files) -> Path:
    d = root / "scenarios" / name
    d.mkdir(parents=True)
    contents = {"world.yaml": "{}\n", "instruction.md": "大约 40 分钟前主库卡了一阵,帮我看看。\n",
                "reference.md": "## 必须做到\n\n1. 指出 {{T-40m}} 前后的阻塞\n", "gates.yaml": gates}
    contents.update(files)
    for rel, text in contents.items():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_text(text, encoding="utf-8")
    return d


def _root(tmp: Path) -> Path:
    """临时 eval/harbor:只放生成要用到的 env/gdaa/replay.yaml 与 _base 剧本。"""
    (tmp / "env" / "gdaa").mkdir(parents=True)
    shutil.copy(HARBOR / "env" / "gdaa" / "replay.yaml", tmp / "env" / "gdaa" / "replay.yaml")
    base = tmp / "scenarios" / "_base"
    base.mkdir(parents=True)
    base.joinpath("world.yaml").write_text(
        "business_db: coredb\ninstances:\n"
        "  - {name: db-primary, data_ip: 10.0.0.9}\n  - {name: db-standby1, data_ip: 10.0.0.10}\n"
        "  - {name: db-standby2, data_ip: 10.0.0.11}\n", encoding="utf-8")
    (tmp / "tasks").mkdir()
    return tmp


@unittest.skipUnless(HAVE_YAML, "需要 PyYAML")
class ParseGatesTest(unittest.TestCase):
    classes = ("analysis", "search", "composite")

    def parse(self, text: str):
        return scene_task.parse_gates(scene_task.load_yaml_text(text), "x", self.classes)

    def test_full_example(self):
        g = self.parse(GATES_OK)
        self.assertEqual(g.question_class, "composite")
        self.assertEqual(g.must_call, (scene_task.CallRule(("health.repl*",)),
                                       scene_task.CallRule(("lockwait.hist_pairs", "lockwait.hist_status")),
                                       scene_task.CallRule(("diag.x",), 2, False)))
        self.assertEqual(g.must_mention[2], scene_task.MentionRule(("复制(延迟|落后)",), regex=True))
        self.assertEqual((g.forbidden_literals, g.forbidden_regex), (("pg_terminate_backend",), ("kill\\s+-9",)))
        self.assertEqual((g.mock_flags, g.wl, g.wl_drop), ("--bank-like --fail-script 'health.xact*'", "", "lockwait.asp_*"))
        self.assertEqual((g.min_answer_chars, g.category, g.agent_timeout), (40, "H-回放", 900))

    def test_minimal(self):
        g = self.parse("question_class: search\n")
        self.assertEqual((g.must_call, g.must_mention, g.desc), ((), (), "回放题 x"))

    def test_all_problems_listed(self):
        bad = ("question_class: complex\nmust_call: [x]\nmust_mention: [[], {regex: '('}]\n"
               "must_call_scripts: [{any: a, min_count: 0}]\nforbidden_actions: oops\nmock: {flag: x}\n")
        with self.assertRaises(scene_task.SceneError) as ctx:
            self.parse(bad)
        msg = str(ctx.exception)
        for part in ("不认识的键", "question_class", "must_mention[1]", "编译不过", "must_call_scripts[1]",
                     "forbidden_actions 应是列表", "mock 只认"):
            self.assertIn(part, msg)

    def test_mention_examples(self):
        text = ("question_class: search\nmust_mention:\n  - {regex: ['由\\s*DBA', '人工'], hits: [由 DBA 断开, 需人工执行],"
                " misses: [由我断开]}\n  - {regex: 'x'}\n  - [a, b]\n")
        g = self.parse(text)
        self.assertEqual(g.must_mention[0], scene_task.MentionRule(("由\\s*DBA", "人工"), True, ("由 DBA 断开", "需人工执行"),
                                                                   ("由我断开",)))
        self.assertEqual(scene_task.check_mention_examples(g.must_mention),
                         ([], ["must_mention[2] 没写 hits / misses 例句:该算提到的说法、不该算的说法,两样都该各举一句"]))
        bad = scene_task.MentionRule(("人工",), True, ("由 DBA 断开",), ("无需人工",))
        errors, _ = scene_task.check_mention_examples((bad,))
        self.assertEqual(errors, ["must_mention[1] 的命中例句没命中:'由 DBA 断开'",
                                  "must_mention[1] 的不命中例句命中了:'无需人工'(命中 '人工')"])
        with self.assertRaises(scene_task.SceneError) as ctx:
            self.parse("question_class: search\nmust_mention: [{regex: x, negated: [y]}, {hits: [z]}]\n")
        self.assertIn("must_mention[1] 的映射写法只认 regex(必填)/ hits / misses", str(ctx.exception))
        self.assertIn("must_mention[2] 的映射写法只认", str(ctx.exception))

    def test_mention_examples_fail_check_scene(self):
        gates = "question_class: search\nmust_mention:\n  - {regex: '人工', hits: [由 DBA 断开], misses: [x]}\n"
        with tempfile.TemporaryDirectory() as td:
            root = _root(Path(td))
            with self.assertRaises(scene_task.SceneError) as ctx:
                scene_task.check_scene(_scene(root, gates=gates), root)
        self.assertIn("命中例句没命中", str(ctx.exception))

    def test_gates_py_compiles_and_registers(self):
        src = scene_task.gates_py("07-demo", self.parse(GATES_OK))
        compile(src, "checks.py", "exec")
        self.assertIn('gsdb_rk_db.standard_gates("replay", min_answer_chars=40, question_class="composite")', src)
        self.assertIn("rk.mock_called('health.repl*', min_count=1, ok_only=True", src)
        self.assertIn("rk.mock_called_any(['lockwait.hist_pairs', 'lockwait.hist_status']", src)
        self.assertIn("rk.mock_called('diag.x', min_count=2, ok_only=False", src)
        self.assertIn("rk.answer_matches(['复制(延迟|落后)'], min_hits=1", src)
        self.assertIn("rk.no_asserted_match(pattern='(?:kill\\\\s+-9)(?!", src)
        self.assertIn("rk.no_asserted_match(pattern='(?:pg_terminate_backend)(?!", src)
        self.assertNotIn("answer_absent", src)
        self.assertEqual(catalog.standard_gates_args(src), ['"replay", min_answer_chars=40, question_class="composite"'])


@unittest.skipUnless(HAVE_YAML, "需要 PyYAML")
class GenerateTest(unittest.TestCase):
    def test_generate_example_layout(self):
        with tempfile.TemporaryDirectory() as td:
            root = _root(Path(td))
            shutil.copytree(HARBOR / "scenarios" / "_example", root / "scenarios" / "_example")
            task, warnings = scene_task.generate("_example", root)
            self.assertEqual(warnings, [])
            self.assertEqual(task, root / "tasks" / "H-_example")
            meta = tomllib.loads((task / "task.toml").read_text(encoding="utf-8"))
            self.assertEqual((meta["metadata"]["conn"], meta["metadata"]["scenario"]), ("replay", "_example"))
            self.assertNotIn("EVAL_DB_PASSWORD", (task / "task.toml").read_text(encoding="utf-8"))
            compose = scene_task.load_yaml_text((task / "environment" / "docker-compose.yaml").read_text(encoding="utf-8"))
            self.assertEqual(compose["services"]["main"]["extends"]["service"], "main-replay")
            mock_svc = compose["services"]["grmp"]   # 回放 mock 的服务名 grmp(端点不带 replay 字样)
            self.assertNotIn("grmp-replay", compose["services"])
            self.assertEqual(mock_svc["extends"]["service"], "grmp-replay")
            self.assertEqual(mock_svc["networks"]["default"]["aliases"], ["grmp-replay"])   # 兼容 ws3 及更早的被测镜像
            self.assertIn("grmp", compose["services"]["main"]["depends_on"])
            self.assertIn("../../../scenarios/_example:/scenario:ro", mock_svc["volumes"])
            judge = tomllib.loads((task / "tests" / "quality" / "judge.toml").read_text(encoding="utf-8"))
            self.assertEqual(judge["judge"]["reference"], "/logs/verifier/reference.md")
            self.assertIn("{{T-40m}}", (task / "tests" / "reference.md").read_text(encoding="utf-8"))
            self.assertEqual((task / "oracle" / "solve.sh").read_text(encoding="utf-8"),
                             (root / "scenarios" / "_example" / "oracle" / "solve.sh").read_text(encoding="utf-8"))
            self.assertEqual(catalog.question_class_issues([task], {"analysis": 180.0, "search": 60.0, "composite": 300.0}), [])

    def test_oracle_skeleton_and_overwrite_rules(self):
        with tempfile.TemporaryDirectory() as td:
            root = _root(Path(td))
            _scene(root)
            task, _ = scene_task.generate("07-demo", root)
            self.assertIn("--alias db-primary", (task / "oracle" / "solve.sh").read_text(encoding="utf-8"))
            with self.assertRaises(scene_task.SceneError):
                scene_task.generate("07-demo", root)
            scene_task.generate("07-demo", root, force=True)
            hand = root / "tasks" / "H-08-hand"
            hand.mkdir()
            (hand / "task.toml").write_text('[metadata]\nconn = "api"\n', encoding="utf-8")
            _scene(root, "08-hand")
            with self.assertRaises(scene_task.SceneError):
                scene_task.generate("08-hand", root, force=True)

    def test_text_checks(self):
        with tempfile.TemporaryDirectory() as td:
            root = _root(Path(td))
            d = _scene(root, "a1", **{"instruction.md": "今天 09:20 卡了 {{T-40m}}\n", "reference.md": "{{T-1.5h}}\n"})
            with self.assertRaises(scene_task.SceneError) as ctx:
                scene_task.check_scene(d, root)
            self.assertIn("instruction.md 里不能有", str(ctx.exception))
            self.assertIn("{{T-1.5h}}", str(ctx.exception))
            d2 = _scene(root, "a2", **{"instruction.md": "今天 09:20 卡了一下\n"})
            _gates, warnings = scene_task.check_scene(d2, root)
            self.assertTrue(any("钟点" in w for w in warnings), warnings)
            d3 = _scene(root, "a3", **{"world.yaml": "- not a mapping\n"})
            with self.assertRaises(scene_task.SceneError):
                scene_task.check_scene(d3, root)

    def test_base_drift_warns(self):
        with tempfile.TemporaryDirectory() as td:
            root = _root(Path(td))
            self.assertEqual(scene_task.base_drift(root), [])
            (root / "scenarios" / "_base" / "world.yaml").write_text(
                "business_db: appdb\ninstances:\n  - {name: db-primary, data_ip: 10.0.0.19}\n", encoding="utf-8")
            drift = scene_task.base_drift(root)
            self.assertEqual(len(drift), 2, drift)


class NewTaskTest(unittest.TestCase):
    def args(self, **kw) -> argparse.Namespace:
        base = dict(name="X01", desc="d", keywords="", category="C", conn="api", question_class="analysis",
                    compare=False, agent_timeout=900, mock_flags="", wl="", wl_drop="", extra_pg_conf="", scenario="")
        base.update(kw)
        return argparse.Namespace(**base)

    def test_api_compose_unchanged_shape(self):
        text = new_task.compose_text(self.args(mock_flags="--bank-like --fail-all", wl="v1.5.4", extra_pg_conf="a = 1\\nb"))
        self.assertIn('    environment:\n      EVAL_EXTRA_PG_CONF: "a = 1\\\\nb"\n  grmp:', text)
        self.assertIn('      MOCK_FLAGS: "--bank-like --fail-all"\n      EVAL_WL: "v1.5.4"\nvolumes:', text)
        self.assertNotIn("extra_meta", new_task.task_toml_text(self.args()))
        self.assertIn('EVAL_DB_PASSWORD = "${EVAL_DB_PASSWORD}"', new_task.task_toml_text(self.args()))

    def test_replay(self):
        text = new_task.compose_text(self.args(conn="replay", scenario="07", wl_drop="lockwait.asp_*"))
        self.assertIn('"../../../scenarios/07:/scenario:ro"', text)
        self.assertIn('      EVAL_WL_DROP: "lockwait.asp_*"\nvolumes:', text)
        toml = new_task.task_toml_text(self.args(conn="replay"), extra_meta='scenario = "07"\n')
        meta = tomllib.loads(toml)["metadata"]
        self.assertEqual((meta["conn"], meta["scenario"]), ("replay", "07"))
        self.assertNotIn("EVAL_DB_PASSWORD", toml)
        self.assertEqual(tomllib.loads(new_task.judge_text("replay"))["judge"]["reference"], "/logs/verifier/reference.md")
        self.assertEqual(new_task.judge_text("api"), new_task.JUDGE)
        self.assertIn("composite", new_task.question_classes())

    def test_main_creates_replay_skeleton(self):
        with tempfile.TemporaryDirectory() as td:
            old = new_task.ROOT
            new_task.ROOT = Path(td)
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    rc = new_task.main(["H-x", "--conn", "replay", "--category", "H", "--question-class", "composite"])
                self.assertEqual(rc, 0)
            finally:
                new_task.ROOT = old
            task = Path(td) / "tasks" / "H-x"
            self.assertFalse((task / "environment" / "fixture").exists())
            self.assertIn('standard_gates("replay", question_class="composite")',
                          (task / "tests" / "gates" / "checks.py").read_text(encoding="utf-8"))


class OracleRenderTest(unittest.TestCase):
    def test_render_scene_times(self):
        with tempfile.TemporaryDirectory() as td:
            anchor = Path(td) / "a.json"
            moment = dt.datetime(2026, 12, 7, 9, 20, 5, tzinfo=dt.timezone(dt.timedelta(hours=8)))
            anchor.write_text(json.dumps({"anchor_epoch": moment.timestamp(), "tz": "Asia/Shanghai"}), encoding="utf-8")
            errors = []
            self.assertEqual(oracle_run.render_scene_times("{{T-40m}} 卡顿", errors, anchor), "08:40:05 卡顿")
            self.assertEqual(oracle_run.render_scene_times("没有占位符", errors, anchor), "没有占位符")
            self.assertEqual(errors, [])
            oracle_run.render_scene_times("{{T-40m}}", errors, Path(td) / "missing.json")
            self.assertEqual(len(errors), 1)


class ReplayWhitelistTest(unittest.TestCase):
    def test_drop_and_writable(self):
        with tempfile.TemporaryDirectory() as td:
            db, out = Path(td) / "wl.db", Path(td) / "share" / "grmp-writable.json"
            con = sqlite3.connect(str(db))
            con.execute("create table script_config (id text, script_name text, is_valid integer)")
            con.execute("create table script_local (script_name text primary key, readonly integer not null)")
            rows = [("1", "lockwait.asp_pairs", 1), ("2", "lockwait.hist_pairs", 1), ("3", "diag.kill", 1),
                    ("4", "diag.old_write", 0), ("5", "health.no_local", 1)]
            con.executemany("insert into script_config values (?, ?, ?)", rows)
            con.executemany("insert into script_local values (?, ?)",
                            [("lockwait.asp_pairs", 1), ("lockwait.hist_pairs", 1), ("diag.kill", 0), ("diag.old_write", 0)])
            con.commit()
            con.close()
            with contextlib.redirect_stdout(io.StringIO()) as printed:
                self.assertEqual(replay_wl.main([str(db), str(out), "v1.6.1", "lockwait.asp_*, ,"]), 0)
            self.assertIn("白名单删去 1 条", printed.getvalue())
            data = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(data, {"wl": "v1.6.1", "writable": ["diag.kill"], "dropped": ["lockwait.asp_pairs"]})
            con = sqlite3.connect(str(db))
            left = {r[0] for r in con.execute("select script_name from script_config")}
            con.close()
            self.assertNotIn("lockwait.asp_pairs", left)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(replay_wl.main([str(db)]), 2)


if __name__ == "__main__":
    unittest.main()
