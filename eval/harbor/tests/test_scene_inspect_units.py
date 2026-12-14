"""巡检题的生成:场景目录 trigger.json → tasks/H-<题号>/ 与 H-<题号>-L0/(bin/scene_task.py + bin/scene_inspect.py)、
bin/new_task.py 的巡检 compose、bin/catalog.py 的巡检标注。scene_task 要 PyYAML,没有就跳过生成那几项。
"""
from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:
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
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.path[:] = saved


scene_inspect = _load("_scene_inspect_under_test", HARBOR / "bin" / "scene_inspect.py")
new_task = _load("_new_task_inspect_under_test", HARBOR / "bin" / "new_task.py")
catalog = _load("_catalog_inspect_under_test", HARBOR / "bin" / "catalog.py")
scene_task = _load("_scene_task_inspect_under_test", HARBOR / "bin" / "scene_task.py") if HAVE_YAML else None

TRIGGER = ('{"instance": "10.0.0.9", "db": "coredb", "alert": {"name": "复制槽积压", "at": "{{T-10m}}"}, "source": "调度平台",\n'
           ' "ref": "DAILY-{{D0}}", "window": {"start": "{{D0 06:00}}", "end": "{{T}}"}}\n')
GATES = """\
question_class: inspect
desc: 巡检测试题
must_call_scripts:
  - api.tpops.alarm.records
  - health.repl*
expect:
  status: [issues]
  top_severity: [P1, P2]
  alert_verdict: confirmed
  unchecked_nonempty: false
variants: [L0]
"""
REFERENCE = "## 必须做到\n\n1. 指出复制槽 cdc_slot 积压\n2. 告警核实为 confirmed\n"
INSPECT_PY = "python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py"
BASE_SOLVE = (INSPECT_PY + " start --stdin <<'TRIGGER'\n"
              '{"instance": "10.0.0.9", "alert": {"name": "复制槽积压", "at": "$(date -d \'-10 min\' \'+%Y-%m-%d %H:%M:%S+08:00\')"}}\n'
              "TRIGGER\n" + INSPECT_PY + " check\n")
L0_SOLVE = INSPECT_PY + " start --stdin <<'TRIGGER'\n" + '{"instance": "10.0.0.9"}\n' + "TRIGGER\n" + INSPECT_PY + " check\n"


def _root(tmp: Path) -> Path:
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


def _scene(root: Path, name: str = "INS-T1", **files) -> Path:
    d = root / "scenarios" / name
    d.mkdir(parents=True)
    contents = {"world.yaml": "{}\n", "trigger.json": TRIGGER, "reference.md": REFERENCE, "gates.yaml": GATES}
    contents.update(files)
    for rel, text in contents.items():
        if text is None:
            continue
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_text(text, encoding="utf-8")
    return d


def _meta(task: Path) -> dict:
    return tomllib.loads((task / "task.toml").read_text(encoding="utf-8"))["metadata"]


class ParseTest(unittest.TestCase):
    enums = {"status": ("healthy", "issues", "rejected", "busy", "failed"), "top_severity": ("P0", "P1", "P2", "none"),
             "alert_verdict": ("confirmed", "recovered", "not_reproduced", "metric_mismatch", "n/a")}

    def parse(self, raw: dict, qc: str = "inspect"):
        errors: list[str] = []
        return scene_inspect.parse(raw, qc, errors, self.enums), errors

    def test_enums_come_from_status_py(self):
        self.assertEqual(scene_inspect.status_enums(), self.enums)

    def test_full_and_string_forms(self):
        g, errors = self.parse({"expect": {"status": "issues", "top_severity": ["P1", "P2", "P1"],
                                           "alert_verdict": "confirmed", "unchecked_nonempty": True},
                                "variants": ["L0"]})
        self.assertEqual(errors, [])
        self.assertEqual(g.expect, scene_inspect.Expect(("issues",), ("P1", "P2"), ("confirmed",), True))
        self.assertEqual(g.variants, ("L0",))
        self.assertEqual(self.parse({}), (scene_inspect.InspectGates(), []))

    def test_problems_listed(self):
        bad = {"expect": {"status": ["ok"], "top_severity": [], "alert_verdict": 3, "unchecked_nonempty": "yes"},
               "variants": ["L1"]}
        _g, errors = self.parse(bad, qc="composite")
        text = "\n".join(errors)
        for msg in ("question_class 只能是", "expect.status 的取值 ['ok'] 不认识", "expect.top_severity 应是",
                    "expect.alert_verdict 应是", "unchecked_nonempty 应是 true / false", "variants 只认"):
            self.assertIn(msg, text)
        _g, errors = self.parse({"expect": {"level": "P1"}})
        self.assertIn("expect 只认", errors[0])

    def test_not_inspect_errors(self):
        self.assertEqual(scene_inspect.not_inspect_errors({}, "analysis"), [])
        errors = scene_inspect.not_inspect_errors({"expect": {}, "variants": ["L0"]}, "inspect_long")
        self.assertEqual(len(errors), 3)

    def test_check_trigger_deadline_and_clock(self):
        clock = scene_task.CLOCK_IN_TEXT if HAVE_YAML else __import__("re").compile(r"\b\d{1,2}:\d{2}\b")
        self.assertEqual(scene_inspect.check_trigger(TRIGGER, "inspect", clock), ([], []))
        errors, _ = scene_inspect.check_trigger('{"instance": "x", "deadline_s": 450}', "inspect", clock)
        self.assertIn("超过 question_class=inspect 的时限 300", errors[0])
        self.assertEqual(scene_inspect.check_trigger('{"instance": "x", "db": "coredb", "deadline_s": 450}', "inspect_long",
                                                     clock), ([], []))
        errors, _ = scene_inspect.check_trigger('{"instance": "x", "deadline_s": true}', "inspect", clock)
        self.assertIn("应是正数", errors[0])
        _e, warnings = scene_inspect.check_trigger('{"instance": "x"}', "inspect_long", clock)
        self.assertIn("没写 deadline_s", warnings[0])
        self.assertIn("没写 db:巡检按 postgres 库登录", warnings[1])
        errors, warnings = scene_inspect.check_trigger('{"instance": "x", "db": "coredb", "deadline_s": 30}', "inspect", clock)
        self.assertEqual((errors, warnings), ([], ["trigger.json 的 deadline_s=30 低于 60 秒:巡检按 60 秒执行"]))
        _e, warnings = scene_inspect.check_trigger('{"instance": "x", "text": "09:20 告警"}', "inspect", clock)
        self.assertTrue(any("写死的钟点" in w for w in warnings), warnings)

    def test_gate_lines_and_variant(self):
        expect = scene_inspect.Expect(("issues",), ("P1",), ("confirmed",), False)
        lines = scene_inspect.gate_lines(expect)
        self.assertIn('rk.inspect_no_ask(name="inspect_no_ask")', lines[1])
        self.assertIn('rk.inspect_nas_report(name="inspect_nas_report")', lines[2])
        self.assertIn("rk.inspect_status_is(['issues'], name=\"inspect_status\")", lines)
        self.assertIn("rk.inspect_severity_is(['P1'], name=\"inspect_top_severity\")", lines)
        self.assertIn("rk.inspect_verdict_is(['confirmed'], name=\"inspect_alert_verdict\")", lines)
        self.assertIn('rk.inspect_unchecked_is(False, name="inspect_unchecked")', lines)
        self.assertEqual(len(scene_inspect.gate_lines(scene_inspect.Expect())), 3)      # 只有默认两条 + 注释
        l0 = scene_inspect.variant_expect(expect, "L0")
        self.assertEqual((l0.alert_verdict, l0.status, l0.top_severity), (("n/a",), ("issues",), ("P1",)))


@unittest.skipUnless(HAVE_YAML, "需要 PyYAML")
class GenerateInspectTest(unittest.TestCase):
    def test_generates_base_and_l0(self):
        with tempfile.TemporaryDirectory() as td:
            root = _root(Path(td))
            _scene(root)
            dirs, warnings = scene_task.generate_all("INS-T1", root)
            self.assertEqual([d.name for d in dirs], ["H-INS-T1", "H-INS-T1-L0"])
            # 没有 oracle-L0/:L0 的标准解照搬 oracle/(这里两边都是骨架),生成时明确提醒
            self.assertEqual(warnings, [scene_inspect.VARIANT_ORACLE_MISSING.format(variant="L0", scene="INS-T1")])
            self.assertIn("H-INS-T1-L0 的标准解照搬 oracle/", warnings[0])
            base, l0 = dirs
            self.assertEqual((base / "instruction.md").read_text(encoding="utf-8"), TRIGGER)   # 占位符留给 inspect-run.sh
            self.assertEqual((l0 / "instruction.md").read_text(encoding="utf-8"), '{"instance": "10.0.0.9"}\n')
            self.assertEqual(_meta(base)["kind"], "inspect")
            self.assertNotIn("variant", _meta(base))
            self.assertEqual({k: _meta(l0)[k] for k in ("kind", "variant", "base_task", "scenario", "question_class")},
                             {"kind": "inspect", "variant": "L0", "base_task": "H-INS-T1", "scenario": "INS-T1",
                              "question_class": "inspect"})
            for task in dirs:
                self.check_compose(task)
            self.check_gates(base, "['confirmed']")
            self.check_gates(l0, "['n/a']")
            self.assertEqual((base / "tests" / "reference.md").read_text(encoding="utf-8"), REFERENCE)
            ref_l0 = (l0 / "tests" / "reference.md").read_text(encoding="utf-8")
            self.assertTrue(ref_l0.startswith("> 本题是 H-INS-T1 的 L0 变体"), ref_l0[:40])
            self.assertTrue(ref_l0.endswith(REFERENCE))
            self.assertEqual(catalog.question_class_issues(dirs, {"inspect": 300.0, "inspect_long": 600.0}), [])
            self.assertEqual(catalog.conn_label((l0 / "task.toml").read_text(encoding="utf-8")), catalog.INSPECT_LABEL)

    def check_compose(self, task: Path) -> None:
        compose = scene_task.load_yaml_text((task / "environment" / "docker-compose.yaml").read_text(encoding="utf-8"))
        self.assertEqual(compose["services"]["main"]["extends"]["service"], "main-inspect")
        self.assertEqual(compose["services"]["grmp"]["extends"]["service"], "grmp-replay")
        self.assertNotIn("networks", compose["services"]["grmp"])
        self.assertIn("../../../scenarios/INS-T1:/scenario:ro", compose["services"]["grmp"]["volumes"])
        self.assertEqual(set(compose["volumes"]), {"evalshare", "nas-inspect"})

    def check_gates(self, task: Path, verdict: str) -> None:
        src = (task / "tests" / "gates" / "checks.py").read_text(encoding="utf-8")
        compile(src, "checks.py", "exec")
        self.assertIn("import gsdb_rk_inspect", src)
        self.assertIn('gsdb_rk_db.standard_gates("replay", question_class="inspect")', src)
        self.assertIn('rk.inspect_no_ask(name="inspect_no_ask")', src)
        self.assertIn('rk.inspect_nas_report(name="inspect_nas_report")', src)
        self.assertIn('rk.inspect_verdict_is(%s, name="inspect_alert_verdict")' % verdict, src)
        self.assertIn('rk.inspect_unchecked_is(False, name="inspect_unchecked")', src)
        # must_call_scripts 里 API 与 SQL 脚本同一写法、同一个门槛函数
        self.assertIn("rk.mock_called('api.tpops.alarm.records', min_count=1, ok_only=True", src)
        self.assertIn("rk.mock_called('health.repl*', min_count=1, ok_only=True", src)

    def test_own_l0_reference_and_no_variants(self):
        with tempfile.TemporaryDirectory() as td:
            root = _root(Path(td))
            _scene(root, **{"reference-L0.md": "## 必须做到\n\n1. 只给实例也要查出积压\n"})
            _scene(root, "INS-T2", **{"gates.yaml": GATES.replace("variants: [L0]\n", "")})
            dirs, _ = scene_task.generate_all("INS-T1", root)
            self.assertEqual((dirs[1] / "tests" / "reference.md").read_text(encoding="utf-8"),
                             "## 必须做到\n\n1. 只给实例也要查出积压\n")
            dirs, _ = scene_task.generate_all("INS-T2", root)
            self.assertEqual([d.name for d in dirs], ["H-INS-T2"])

    def test_l0_uses_own_oracle_dir(self):
        with tempfile.TemporaryDirectory() as td:
            root = _root(Path(td))
            _scene(root, **{"oracle/solve.sh": BASE_SOLVE, "oracle/answer.md": "原题回答\n",
                            "oracle-L0/solve.sh": L0_SOLVE, "oracle-L0/answer.md": "L0 回答\n"})
            dirs, warnings = scene_task.generate_all("INS-T1", root)
            self.assertEqual(warnings, [])
            base, l0 = dirs
            self.assertEqual((base / "oracle" / "solve.sh").read_text(encoding="utf-8"), BASE_SOLVE)
            self.assertEqual((base / "oracle" / "answer.md").read_text(encoding="utf-8"), "原题回答\n")
            self.assertEqual((l0 / "oracle" / "solve.sh").read_text(encoding="utf-8"), L0_SOLVE)
            self.assertEqual((l0 / "oracle" / "answer.md").read_text(encoding="utf-8"), "L0 回答\n")

    def test_l0_falls_back_to_oracle_with_warning(self):
        with tempfile.TemporaryDirectory() as td:
            root = _root(Path(td))
            _scene(root, **{"oracle/solve.sh": BASE_SOLVE, "oracle/answer.md": "原题回答\n"})
            dirs, warnings = scene_task.generate_all("INS-T1", root)
            self.assertEqual((dirs[1] / "oracle" / "solve.sh").read_text(encoding="utf-8"), BASE_SOLVE)
            self.assertEqual(len(warnings), 1)
            self.assertIn("没有 oracle-L0/", warnings[0])

    def test_l0_oracle_problems(self):
        start = "python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py start --stdin <<'TRIGGER'\n%s\nTRIGGER\n"
        cases = {
            "半套": ({"oracle-L0/solve.sh": L0_SOLVE}, "要 solve.sh 与 answer.md 都有"),
            "带告警": ({"oracle-L0/solve.sh": start % '{"instance": "10.0.0.9", "alert": {"name": "x"}}',
                       "oracle-L0/answer.md": "x\n"}, "应只有"),
            "实例不同": ({"oracle-L0/solve.sh": start % '{"instance": "10.0.0.10"}', "oracle-L0/answer.md": "x\n"}, "应只有"),
            "不是 JSON": ({"oracle-L0/solve.sh": start % '{"instance": "$(hostname)"', "oracle-L0/answer.md": "x\n"},
                         "不是 JSON"),
            "回答占位符": ({"oracle-L0/solve.sh": L0_SOLVE, "oracle-L0/answer.md": "{{T-1.5h}} 起\n"}, "oracle-L0/answer.md"),
        }
        with tempfile.TemporaryDirectory() as td:
            root = _root(Path(td))
            for i, (label, (files, msg)) in enumerate(cases.items()):
                with self.subTest(label), self.assertRaises(scene_task.SceneError) as ctx:
                    scene_task.check_scene(_scene(root, "L%d" % i, **files), root)
                self.assertIn(msg, str(ctx.exception))

    def test_oracle_l0_without_variant_is_noted(self):
        with tempfile.TemporaryDirectory() as td:
            root = _root(Path(td))
            d = _scene(root, **{"gates.yaml": GATES.replace("variants: [L0]\n", ""),
                                "oracle-L0/solve.sh": L0_SOLVE, "oracle-L0/answer.md": "x\n"})
            _gates, warnings = scene_task.check_scene(d, root)
            self.assertEqual(warnings, ["有 oracle-L0/ 但 variants 没写 L0:不会用到"])

    def test_oracle_source(self):
        with tempfile.TemporaryDirectory() as td:
            d = _scene(_root(Path(td)), **{"oracle-L0/solve.sh": L0_SOLVE})
            self.assertEqual(scene_inspect.oracle_source(d, "L0").name, "oracle")        # 半套不算
            (d / "oracle-L0" / "answer.md").write_text("x\n", encoding="utf-8")
            self.assertEqual(scene_inspect.oracle_source(d, "L0").name, "oracle-L0")
            self.assertEqual(scene_inspect.oracle_source(d).name, "oracle")

    def test_nothing_written_when_variant_dir_blocked(self):
        with tempfile.TemporaryDirectory() as td:
            root = _root(Path(td))
            _scene(root)
            hand = root / "tasks" / "H-INS-T1-L0"
            hand.mkdir()
            (hand / "task.toml").write_text('[metadata]\nconn = "api"\n', encoding="utf-8")
            with self.assertRaises(scene_task.SceneError):
                scene_task.generate_all("INS-T1", root, force=True)
            self.assertFalse((root / "tasks" / "H-INS-T1").exists())

    def test_scene_errors(self):
        cases = {
            "两份题面": ({"instruction.md": "帮我看看\n"}, "恰好有一个"),
            "类别": ({"gates.yaml": GATES.replace("question_class: inspect", "question_class: composite")}, "只能是 inspect"),
            "取值": ({"gates.yaml": GATES.replace("[issues]", "[ok]")}, "不认识"),
            "变体": ({"gates.yaml": GATES.replace("[L0]", "[L1]")}, "variants 只认"),
            "缺实例": ({"trigger.json": '{"ref": "DAILY-{{D0}}"}\n'}, "instance"),
            "占位符": ({"trigger.json": '{"instance": "x", "at": "{{T-1.5h}}"}\n'}, "时刻占位符"),
            "时限": ({"trigger.json": '{"instance": "x", "deadline_s": 900}\n'}, "超过"),
        }
        with tempfile.TemporaryDirectory() as td:
            root = _root(Path(td))
            for i, (label, (files, msg)) in enumerate(cases.items()):
                with self.subTest(label), self.assertRaises(scene_task.SceneError) as ctx:
                    scene_task.check_scene(_scene(root, "E%d" % i, **files), root)
                self.assertIn(msg, str(ctx.exception))

    def test_diagnosis_scene_cannot_use_inspect_keys(self):
        with tempfile.TemporaryDirectory() as td:
            root = _root(Path(td))
            d = _scene(root, "D1", **{"trigger.json": None, "instruction.md": "大约 40 分钟前主库卡了\n",
                                      "gates.yaml": "question_class: search\nexpect: {status: issues}\n"})
            with self.assertRaises(scene_task.SceneError) as ctx:
                scene_task.check_scene(d, root)
            self.assertIn("expect 只有巡检题", str(ctx.exception))
            d2 = _scene(root, "D2", **{"trigger.json": None, "instruction.md": "大约 40 分钟前主库卡了\n",
                                       "gates.yaml": "question_class: inspect\n"})
            with self.assertRaises(scene_task.SceneError) as ctx:
                scene_task.check_scene(d2, root)
            self.assertIn("只给巡检题", str(ctx.exception))


class NewTaskInspectTest(unittest.TestCase):
    def args(self, **kw) -> argparse.Namespace:
        base = dict(name="H-X", conn="replay", scenario="X", mock_flags="", wl="", wl_drop="", extra_pg_conf="")
        base.update(kw)
        return argparse.Namespace(**base)

    def test_compose_switch(self):
        replay = new_task.compose_text(self.args())
        inspect = new_task.compose_text(self.args(inspect=True))
        self.assertIn("service: main-replay", replay)
        self.assertNotIn("nas-inspect", replay)
        self.assertIn("service: main-inspect", inspect)
        self.assertIn("  nas-inspect: {}\n", inspect)
        self.assertIn('"../../../scenarios/X:/scenario:ro"', inspect)

    def test_cli_does_not_offer_inspect_classes(self):
        """巡检类只由 scene_task 生成(要配巡检门槛与 compose),new_task 不给手建。"""
        self.assertTrue(set(new_task.INSPECT_ONLY) <= set(new_task.question_classes()))
        for qc in new_task.INSPECT_ONLY:
            with self.subTest(qc), self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                new_task.parse_args(["X", "--category", "C", "--question-class", qc])
        self.assertEqual(new_task.parse_args(["X", "--category", "C", "--question-class", "search"]).question_class, "search")


class ServicesTest(unittest.TestCase):
    @unittest.skipUnless(HAVE_YAML, "需要 PyYAML")
    def test_main_inspect_mounts_nas_twice(self):
        import yaml
        svc = yaml.safe_load((HARBOR / "env" / "compose" / "services.yaml").read_text(encoding="utf-8"))["services"]
        main = svc["main-inspect"]
        self.assertIn("nas-inspect:/nas/inspect", main["volumes"])
        self.assertIn("nas-inspect:/var/eval/nas-inspect:ro", main["volumes"])
        self.assertIn("evalshare:/var/eval/share:ro", main["volumes"])
        self.assertEqual(main["environment"]["EVAL_CONN_MODE"], "replay")


if __name__ == "__main__":
    unittest.main()
