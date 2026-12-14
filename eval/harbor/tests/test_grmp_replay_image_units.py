"""env/grmp-replay-image:GRMP 回放 mock 交付镜像的上下文准备(pack.py)与入口(entry.py)。

    python3 -m unittest discover -s eval/harbor/tests -p 'test_*_units.py'

pack.py 要 PyYAML(没有就跳过那几条);entry.py 只用标准库(引擎在镜像里才导入)。
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HARBOR = Path(__file__).resolve().parents[1]
IMAGE = HARBOR / "env" / "grmp-replay-image"
SCEN = HARBOR / "scenarios"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


try:
    import yaml  # noqa: F401
    pack = _load("_pack_under_test", IMAGE / "pack.py")
except ImportError:          # 没有 PyYAML 的环境
    pack = None
entry = _load("_entry_under_test", IMAGE / "entry.py")


@unittest.skipIf(pack is None, "没有 PyYAML")
class StripCommentsTest(unittest.TestCase):
    def test_full_line_and_trailing_comments(self):
        text = "# 根因:报表会话不提交\na: 1   # 行尾\n\nb: [x, y]  # 又一个\n"
        self.assertEqual(pack.strip_comments(text), "a: 1\n\nb: [x, y]\n")

    def test_hash_inside_quotes_and_words_is_kept(self):
        text = "a: '#1 号'  # c\nb: \"x # y\"\nc: red#1\nd: it's # 注\n"
        self.assertEqual(pack.strip_comments(text), "a: '#1 号'\nb: \"x # y\"\nc: red#1\nd: it's\n")

    def test_block_scalar_kept_verbatim(self):
        text = "sql: |\n  select 1  # 不是注释\n  # 也不是\nnext: 2  # 是\n"
        self.assertEqual(pack.strip_comments(text), "sql: |\n  select 1  # 不是注释\n  # 也不是\nnext: 2\n")

    def test_templates_survive(self):
        text = "p: {{ym:-24}}  # 分区\nq: x_{{date:-1d}}\n"
        self.assertEqual(pack.strip_comments(text), "p: {{ym:-24}}\nq: x_{{date:-1d}}\n")

    def test_every_scenario_file_strips_to_the_same_yaml(self):
        """真剧本逐个去注释,解析结果不变、不剩注释(与构建时同一个核对)。"""
        files = sorted((SCEN / "_base").glob("*.yaml")) + [SCEN / t / "world.yaml" for t in pack.task_ids(HARBOR.parents[1])]
        for path in files:
            with self.subTest(path=path.relative_to(SCEN)):
                clean = pack.stripped_yaml(path)
                self.assertNotIn("\n#", "\n" + clean)

    def test_eval_only_keys_are_dropped(self):
        """fault_window 只给冒烟核对用,交付的剧本里不带;其余内容去注释前后一致。"""
        text = ("question_clock: '15:30:00'  # 题面\n"
                "fault_window: {from: 'D-1 15:08:00',\n"
                "               to: 'D-1 15:21:00'}   # 评测侧\n"
                "sqls:\n- {id: 1, text: 'SELECT 1'}\n")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "world.yaml")
            path.write_text(text, encoding="utf-8")
            clean = pack.stripped_yaml(path)
        self.assertEqual(clean, "question_clock: '15:30:00'\nsqls:\n- {id: 1, text: 'SELECT 1'}\n")
        block = "a: 1\nfault_window:\n  from: T-40m\n  to: T\nb: 2\n"
        self.assertEqual(pack.drop_top_keys(block, pack.EVAL_ONLY_KEYS), "a: 1\nb: 2\n")

    def test_scan_flags_dev_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "a.py").write_text("x = '/Users/someone/repo'\ny = 'oracle'\nz = 1\n", encoding="utf-8")
            bad, odd = pack.scan(Path(tmp))
        self.assertEqual(len(bad), 1)
        self.assertEqual(len(odd), 1)


@unittest.skipIf(pack is None, "没有 PyYAML")
class PackScenesTest(unittest.TestCase):
    """巡检题(v1.7.0):L0 变体与原题共用世界,题面是 trigger.json(没有 instruction.md)。"""

    def _tree(self, tmp: Path) -> Path:
        tasks, scen = tmp / "eval" / "harbor" / "tasks", tmp / "eval" / "harbor" / "scenarios"
        for name, scenario in (("H-LCK-3", "LCK-3"), ("H-INS-03", "INS-03"), ("H-INS-03-L0", "INS-03")):
            (tasks / name).mkdir(parents=True)
            (tasks / name / "task.toml").write_text(
                '[metadata]\nconn = "replay"\nscenario = "%s"\n' % scenario, encoding="utf-8")
        (scen / "_base").mkdir(parents=True)
        (scen / "_base" / "world.yaml").write_text("a: 1\n", encoding="utf-8")
        for sid in ("LCK-3", "INS-03"):
            (scen / sid).mkdir()
            (scen / sid / "world.yaml").write_text("b: 2  # 注释\n", encoding="utf-8")
        (scen / "LCK-3" / "instruction.md").write_text("锁等待怎么回事\n", encoding="utf-8")
        (scen / "INS-03" / "trigger.json").write_text('{"instance": "10.0.0.9", "ref": "ALM-1"}\n', encoding="utf-8")
        return tmp

    def test_l0_variant_maps_back_to_its_scenario(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(pack.task_ids(self._tree(Path(tmp))), ["INS-03", "LCK-3"])

    def test_inspect_scene_question_comes_from_trigger(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = self._tree(Path(tmp))
            out = Path(tmp) / "out"
            pack.pack_scenes(src, out, pack.task_ids(src))
            text = (out / "scenes" / "INS-03" / "question.md").read_text(encoding="utf-8")
            self.assertIn('"ref": "ALM-1"', text)
            self.assertIn("触发报文", text)
            self.assertEqual((out / "scenes" / "LCK-3" / "question.md").read_text(encoding="utf-8"), "锁等待怎么回事\n")

    def test_scene_without_any_question_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = self._tree(Path(tmp))
            (src / "eval" / "harbor" / "scenarios" / "INS-03" / "trigger.json").unlink()
            with self.assertRaises(pack.PackError):
                pack.pack_scenes(src, Path(tmp) / "out", ["INS-03"])


@unittest.skipIf(pack is None, "没有 PyYAML")
class PackWhitelistTest(unittest.TestCase):
    """交付白名单:scripts.sql 与 scripts-api.sql 一起进 <ctx>/wl/;缺 API 登记就失败(除非 --no-api)。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.src = Path(self.tmp.name, "src")
        (self.src / "docs" / "delivery").mkdir(parents=True)
        (self.src / pack.DELIVERY_DML).write_text("-- sql\n", encoding="utf-8")
        self.wl = Path(self.tmp.name, "ctx", "wl")

    def tearDown(self):
        self.tmp.cleanup()

    def test_both_files_are_packed(self):
        (self.src / pack.DELIVERY_API_DML).write_text("-- api\n", encoding="utf-8")
        digests = pack.pack_whitelist(self.src, self.wl, IMAGE)
        self.assertEqual(sorted(p.name for p in self.wl.iterdir()), ["scripts-api.sql", "scripts.sql", "wl_import.py"])
        self.assertEqual(len(digests), 2)

    def test_missing_api_dml_fails_with_hint(self):
        with self.assertRaisesRegex(pack.PackError, "scripts-api.sql.*--no-api"):
            pack.pack_whitelist(self.src, self.wl, IMAGE)

    def test_no_api_packs_sql_only(self):
        digests = pack.pack_whitelist(self.src, self.wl, IMAGE, with_api=False)
        self.assertEqual(sorted(p.name for p in self.wl.iterdir()), ["scripts.sql", "wl_import.py"])
        self.assertEqual(len(digests), 1)


class ImportWiringTest(unittest.TestCase):
    """两个镜像的白名单导入命令都带上 scripts-api.sql(先 SQL 后 API),构建脚本把它拷进上下文。"""

    def test_dockerfiles_pass_api_dml(self):
        for path, dml in ((IMAGE / "Dockerfile", "/tmp/wl/scripts-api.sql"),
                          (HARBOR / "env" / "grmp" / "Dockerfile", "/wl/src/$v/scripts-api.sql")):
            with self.subTest(path=path.relative_to(HARBOR)):
                text = path.read_text(encoding="utf-8")
                self.assertIn('api="--api-dml %s"' % dml, text)
                self.assertRegex(text, r"--dml \S+scripts\.sql \$api")

    def test_build_scripts_copy_api_dml(self):
        replay = (IMAGE / "build.sh").read_text(encoding="utf-8")
        self.assertIn("NO_API=(--no-api)", replay)
        env_build = (HARBOR / "env" / "build.sh").read_text(encoding="utf-8")
        self.assertIn('cp "$src/docs/delivery/scripts-api.sql" "$tmp/$wl/scripts-api.sql"', env_build)


    def test_run_sh_guards_inspect_whitelist(self):
        """巡检作业默认用 grmp-replay-dml 建的镜像,开跑前查白名单里有管控 API 条目。"""
        text = (HARBOR / "bin" / "run.sh").read_text(encoding="utf-8")
        self.assertIn("EVAL_GRMP_IMAGE=${EVAL_GRMP_IMAGE:-gsdb-eval-grmp:replay-$VERSION}", text)
        self.assertIn("upper(script_type) = '\"'\"'API'\"'\"'", text)


class EntryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        for tid in ("LCK-3", "CHG-1", "_base"):
            (root / "scenes" / tid).mkdir(parents=True)
        (root / "scenes" / "LCK-3" / "question.md").write_text("一条 ALTER 堵住了?\n\n用中文回答。\n", encoding="utf-8")
        (root / "scenes" / "CHG-1" / "question.md").write_text("上线后变慢\n", encoding="utf-8")
        self.root = root
        patches = [mock.patch.object(entry, "ROOT", root), mock.patch.object(entry, "SCENES", root / "scenes")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def test_ids_and_resolution(self):
        self.assertEqual(entry.scene_ids(), ["CHG-1", "LCK-3"])
        for arg in ("LCK-3", "lck-3", "H-LCK-3", " h-lck-3 "):
            self.assertEqual(entry.resolve_id(arg), "LCK-3")
        with self.assertRaises(entry.UsageError):
            entry.resolve_id("LCK-9")

    def test_list_and_show(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(entry.main(["list"]), 0)
            self.assertEqual(entry.main(["show", "lck-3"]), 0)
        out = buf.getvalue()
        self.assertIn("共 2 道题", out)
        self.assertIn("LCK-3  一条 ALTER 堵住了?", out)
        self.assertIn("用中文回答。", out)

    def test_bad_arguments_exit_2(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(entry.main(["LCK-3", "extra"]), 2)
            self.assertEqual(entry.main(["NOPE-1"]), 2)

    def test_run_settings_validation(self):
        with mock.patch.dict(os.environ, {"GRMP_PATH_PREFIX": "no-slash"}, clear=False):
            with self.assertRaises(entry.UsageError):
                entry.run_settings()
        with mock.patch.dict(os.environ, {"GRMP_SCENE_CLOCK": "later"}, clear=False):
            with self.assertRaises(entry.UsageError):
                entry.run_settings()
        env = {"GRMP_AUTH_TOKEN": "", "GRMP_PATH_PREFIX": "", "GRMP_PORT": "", "GRMP_SCENE_CLOCK": ""}
        with mock.patch.dict(os.environ, env, clear=False):
            cfg = entry.run_settings()
        self.assertEqual((cfg["prefix"], cfg["port"], cfg["clock"]), (entry.DEFAULT_PREFIX, 8080, "question"))
        self.assertFalse(cfg["token_given"])
        self.assertEqual(len(cfg["token"]), 32)

    def test_api_flags_from_environment(self):
        env = {"GRMP_PROJECT_ID": "ab" * 16, "GRMP_FAIL_API": "api.tpops.*, api.gaussdb.asp.*",
               "GRMP_FAIL_API_STATUS": "501", "GRMP_FAIL_API_MSG": "本环境未开通", "GRMP_API_LATENCY": "12",
               "GRMP_API_FIXTURES": "", "GRMP_FAIL_API_CODE": ""}
        with mock.patch.dict(os.environ, env, clear=False):
            flags = entry.api_flags()
        self.assertEqual(flags, ("--project-id", "ab" * 16, "--fail-api-status", "501", "--fail-api-msg", "本环境未开通",
                                 "--api-latency", "12", "--fail-api", "api.tpops.*", "--fail-api", "api.gaussdb.asp.*"))
        cfg = {"share": Path("/s"), "clock": "question", "port": 8080, "api_flags": flags}
        cmd = entry.mock_command("LCK-3", cfg, Path("/w/wl.db"))
        self.assertEqual(cmd[-len(flags):], list(flags))

    def test_api_flags_validation(self):
        blank = {k: "" for k, _ in entry.API_ENV_FLAGS}
        with mock.patch.dict(os.environ, dict(blank, GRMP_FAIL_API=""), clear=False):
            self.assertEqual(entry.api_flags(), ())
        for bad in ({"GRMP_FAIL_API_STATUS": "200"}, {"GRMP_FAIL_API_STATUS": "x"}, {"GRMP_API_LATENCY": "-1"}):
            with self.subTest(bad=bad), mock.patch.dict(os.environ, dict(blank, **bad), clear=False):
                with self.assertRaises(entry.UsageError):
                    entry.api_flags()

    def test_api_count_and_line(self):
        db = self.root / "wl.db"
        con = sqlite3.connect(str(db))
        con.executescript("CREATE TABLE script_config(script_name TEXT, script_type TEXT, is_valid INT);"
                          "INSERT INTO script_config VALUES ('a.read', 'SQL', 1), ('api.x', 'API', 1), ('api.y', 'API', 0);")
        con.commit()
        con.close()
        self.assertEqual(entry.api_count(db), 1)
        with mock.patch.object(entry, "WORK", self.root):
            self.assertTrue(entry.api_line({"api_flags": ()}).startswith("1 条"))
            con = sqlite3.connect(str(db))
            con.execute("DELETE FROM script_config WHERE script_type = 'API'")
            con.commit()
            con.close()
            self.assertIn("本环境未开通", entry.api_line({"api_flags": ()}))

    def test_alias_lines(self):
        items = [{"name": "db-primary", "data_ip": "10.0.0.9", "role": "primary"},
                 {"name": "db-standby1", "data_ip": "10.0.0.10", "role": "standby"},
                 {"name": "db-standby2", "data_ip": "10.0.0.11", "role": "standby"}]
        lines = [json.loads(x.strip()[2:]) for x in entry.alias_lines(items, "coredb")]
        self.assertEqual([x["note"] for x in lines], ["主库(默认实例)", "备库 1", "备库 2"])
        self.assertEqual({x["database"] for x in lines}, {"coredb"})

    def test_prepare_whitelist_drops_and_lists_writable(self):
        wl_dir = self.root / "wl"
        wl_dir.mkdir()
        con = sqlite3.connect(str(wl_dir / "v1.6.1.db"))
        con.executescript("CREATE TABLE script_config(script_name TEXT, is_valid INT);"
                          "CREATE TABLE script_local(script_name TEXT, readonly INT);"
                          "INSERT INTO script_config VALUES ('a.read', 1), ('b.write', 1), ('c.gone', 1);"
                          "INSERT INTO script_local VALUES ('b.write', 0), ('c.gone', 0);")
        con.commit()
        con.close()
        share, work = self.root / "share", self.root / "work"
        share.mkdir()
        work.mkdir()
        with mock.patch.dict(os.environ, {"GRMP_WL_DROP": "c.*"}, clear=False):
            wl, dropped = entry.prepare_whitelist(work, share)
        self.assertEqual(dropped, ["c.gone"])
        data = json.loads((share / "grmp-writable.json").read_text(encoding="utf-8"))
        self.assertEqual(data, {"wl": "v1.6.1", "writable": ["b.write"], "dropped": ["c.gone"]})
        self.assertTrue(wl.is_file())


if __name__ == "__main__":
    unittest.main()
