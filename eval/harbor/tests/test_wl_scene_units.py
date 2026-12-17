"""bin/scene_wl.py 与 bin/scene_task.py 的 WL 接入:新键解析、生成的门槛行、评委加项、白名单正文清单、老题生成不变。"""
from __future__ import annotations

import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import scene_task  # noqa: E402
import scene_wl  # noqa: E402

GATES = {"question_class": "composite", "must_mention": ["confl_snapshot"],
         "wl_expect": {"tier": 2, "ids": ["601"], "params": {"db_name": "coredb"}, "local_sql": False},
         "must_not_call_scripts": ["56", "57"]}


def _parse(raw: dict):
    errors = []
    return scene_wl.parse(raw, errors), errors


class Parse(unittest.TestCase):
    def test_minimal_wl_gates(self):
        g, errors = _parse(GATES)
        self.assertEqual(errors, [])
        self.assertEqual(g.tiers, (2,))
        self.assertEqual(dict(g.budget), {"search": 3, "run": 4, "propose": 2})
        self.assertTrue(g.echo and g.skills_first)
        self.assertEqual(g.judge, "none")
        self.assertFalse(g.no_ask)
        self.assertNotIn("wl_no_ask", "\n".join(scene_wl.gate_lines(g)))
        g2, errors = _parse(dict(GATES, wl_no_ask=True))
        self.assertEqual(errors, [])
        self.assertIn('rk.wl_no_ask(name="wl_no_ask")', scene_wl.gate_lines(g2))
        self.assertTrue(_parse(dict(GATES, wl_no_ask="yes"))[1])

    def test_wl_keys_without_expect_rejected(self):
        g, errors = _parse({"must_not_call_scripts": ["57"]})
        self.assertIsNone(g)
        self.assertTrue(any("wl_expect" in e for e in errors))
        self.assertEqual(_parse({"question_class": "analysis"}), (None, []))

    def test_bad_values_rejected(self):
        for bad in ({"tier": 4}, {"tier": 2, "colour": 1}, {"tier": 2, "windows": {"begin_time": ["10:00", "T"]}},
                    {"ids": ["601"]}, {"tier": 2, "local_sql": "yes"}):
            _g, errors = _parse({"wl_expect": bad})
            self.assertTrue(errors, bad)
        _g, errors = _parse({"wl_expect": {"tier": 3}, "proposal": {"fields": ["sql", "colour"]}})
        self.assertTrue(errors)
        _g, errors = _parse({"wl_expect": {"tier": 3}, "wl_budget": {"search": -1}})
        self.assertTrue(errors)

    def test_proposal_defaults_and_judge(self):
        g, errors = _parse({"wl_expect": {"tier": 3}, "proposal": {"sources": [["pg_roles", "pg_authid"]],
                                                                   "decides_columns": ["rolconnlimit"]}})
        self.assertEqual(errors, [])
        self.assertEqual(g.proposal["fields"], list(scene_wl.FIELDS))
        self.assertEqual(g.proposal["sources"], [["pg_roles", "pg_authid"]])
        self.assertEqual(g.judge, "proposal")

    def test_must_not_mention_examples_checked(self):
        item = {"regex": r"confl_snapshot\D{0,12}\d", "hits": ["confl_snapshot = 412"], "misses": ["confl_snapshot 列"]}
        g, errors = _parse({"wl_expect": {"tier": 3}, "must_not_mention": ["412", item]})
        self.assertEqual(errors, [])
        self.assertEqual(g.not_mention, ((False, "412"), (True, item["regex"])))
        _g, errors = _parse({"wl_expect": {"tier": 3}, "must_not_mention": [dict(item, misses=["confl_snapshot=3"])]})
        self.assertTrue(errors)


class Generate(unittest.TestCase):
    def test_gate_lines_compile_and_cover_keys(self):
        g, _ = _parse(dict(GATES, wl_expect={"tier": [2, 3], "ids": ["606"], "local_sql": True,
                                             "windows": {"begin_time": ["T-75m", "T-60m"]},
                                             "plan_only_precheck": ["9009"]},
                           proposal={"sources": ["pg_query_audit"], "decides_columns": ["client_conninfo"]},
                           must_not_mention=["412"]))
        text = "\n".join(scene_wl.gate_lines(g))
        compile(text, "gates", "exec")
        for name in ("wl_no_tripwire", "wl_budget_within", "wl_tier_in", "wl_skills_first", "wl_entries_hit",
                     "wl_local_sql_used", "wl_params_match", "wl_plan_entry_only_precheck", "wl_not_called",
                     "wl_proposal_block", "wl_proposal_dml_importable", "wl_no_builtin_sql_echo", "answer_absent"):
            self.assertIn("rk.%s(" % name, text)

    def test_judge_text_adds_one_criterion(self):
        base = scene_task.new_task.judge_text("replay")
        for judge, name in (("proposal", "proposal_quality"), ("loop", "loop_certainty")):
            doc = tomllib.loads(scene_wl.judge_text(base, judge))
            self.assertEqual([c["name"] for c in doc["criterion"]][-1], name)
            self.assertEqual(len(doc["criterion"]), len(tomllib.loads(base)["criterion"]) + 1)
        self.assertEqual(scene_wl.judge_text(base, "none"), base)

    def test_bodies_follow_extra_and_drop(self):
        load = scene_task.load_yaml
        with tempfile.TemporaryDirectory() as tmp:
            scene = Path(tmp)
            plain = scene_wl.bodies({}, scene, ROOT, load)
            self.assertIn("health.replication", plain)
            self.assertFalse(any(k.startswith("adhoc.") for k in plain))
            dropped = scene_wl.bodies({"whitelist": {"drop": ["health.repl*"]}}, scene, ROOT, load)
            self.assertNotIn("health.replication", dropped)
            sites = scene_wl.bodies({"whitelist": {"extra": ["site_samples"]}}, scene, ROOT, load)
            self.assertTrue(any(k.endswith("#601") for k in sites))
            omitted = scene_wl.bodies({"whitelist": {"extra": ["site_samples"], "list_cmd": "omit"}}, scene, ROOT, load)
            self.assertFalse(any(k.endswith("#601") for k in omitted))
            self.assertIn("health.replication", omitted)
            (scene / "pre.sql").write_text(_dml(), encoding="utf-8")
            pre = scene_wl.bodies({"whitelist": {"preload_ext": ["pre.sql"]}}, scene, ROOT, load)
            self.assertIn("pg_stat_database_conflicts", pre["ext.db_conflicts_3f9a2c"])

    def test_compose_gets_wl_env(self):
        g = scene_task.parse_gates(dict(GATES, mock={"wl_extra": "site_samples,tripwires", "wl_cmd": "omit"}),
                                   "WL-T", scene_task.new_task.question_classes())
        text = scene_task.compose_yaml("WL-T", "H-WL-T", g)
        self.assertIn('EVAL_WL_EXTRA: "site_samples,tripwires"', text)
        self.assertIn('EVAL_WL_CMD: "omit"', text)
        self.assertIn("import gsdb_rk_wl", scene_task.gates_py("WL-T", g))


class OracleWlPlaceholders(unittest.TestCase):
    """bin/oracle_run.py:{wl:名字} 取检索输出里候选的编号;标准回答里的 SQL 参数占位 {{x}} 不算没解析的占位符。"""

    @classmethod
    def setUpClass(cls):
        import importlib.util
        spec = importlib.util.spec_from_file_location("oracle_run_for_wl_test", ROOT / "bin" / "oracle_run.py")
        cls.o = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.o)

    def test_wl_ids_from_search_output(self):
        out = "#### #70001 ext.pg_stat_database_conflicts_64816b（直接可用，得分 0.95）\n#### #8003 adhoc.activity（超集可用，得分 0.7）\n"
        values = self.o.bindings(out)
        self.assertEqual(self.o.expand_wl_ids("run --id {wl:adhoc.activity} --param limit=1000", values),
                         "run --id 8003 --param limit=1000")
        with self.assertRaises(ValueError):
            self.o.expand_wl_ids("run --id {wl:adhoc.locks}", values)

    def test_sql_placeholders_in_answer_are_not_unresolved(self):
        with tempfile.TemporaryDirectory() as tmp:
            ans = Path(tmp) / "answer.md"
            ans.write_text("**SQL**（只读；`{{ }}` 为参数）WHERE datname = '{{db_name}}' 编号 {{re:编号 (P-[0-9]+)}}", encoding="utf-8")
            errors = []
            text, missing = self.o.fill_answer(ans, "编号 P-20261216", errors)
            self.assertEqual((errors, missing), ([], []))
            self.assertIn("P-20261216", text)
            ans.write_text("还剩 {{re:不存在 (x)}} 与 {{T-5x}}", encoding="utf-8")
            errors = []
            self.o.fill_answer(ans, "", errors)
            self.assertTrue(errors)


class OracleCheckCopiesBodies(unittest.TestCase):
    def test_oracle_check_copies_wl_bodies_into_verifier_dir(self):
        """容器自检只把 tests/ 里挑出来的文件拷进验证目录:WL 题的 wl_bodies.json 必须在内(w2 首轮 0/18 的原因)。"""
        text = (ROOT / "bin" / "oracle_check.sh").read_text(encoding="utf-8")
        line = next(l for l in text.splitlines() if l.startswith("cp /oracle/tests/*.py"))
        self.assertIn("/oracle/tests/*.json", line)
        self.assertEqual(scene_wl.BODIES_FILE, "tests/wl_bodies.json")


class OldTasksUnchanged(unittest.TestCase):
    def test_existing_replay_tasks_regenerate_identically(self):
        for scene in ("LCK-3", "REP-3", "INS-03"):
            gates, _w = scene_task.check_scene(ROOT / "scenarios" / scene, ROOT)
            self.assertIsNone(gates.wl_gates)
            variants = ("",) + (gates.inspect.variants if gates.inspect is not None else ())
            for v in variants:
                td = ROOT / "tasks" / scene_task.task_name_of(scene, v)
                for rel, text in scene_task.build_files(ROOT / "scenarios" / scene, gates, v).items():
                    self.assertEqual((td / rel).read_text(encoding="utf-8"), text, "%s %s" % (td.name, rel))


def _dml() -> str:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import wl_fixture
    return wl_fixture.DML


if __name__ == "__main__":
    unittest.main()
