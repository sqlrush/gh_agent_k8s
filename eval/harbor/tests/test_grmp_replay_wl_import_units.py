"""env/grmp-replay-image/wl_import.py:交付白名单 DML(scripts.sql + scripts-api.sql)→ mock 白名单 sqlite。

    python3 -m unittest discover -s eval/harbor/tests -p 'test_*_units.py'

1. DML 解析:'' 还原、函数调用、NULL / 整数、非 AGENT 跳过、重名 / 不认识的写法 / 没闭合报错;
2. 两份 DML 拼接:先 SQL 后 API,API 那份混了 SQL、两份同名都报错;
3. 只读标记只读 SQL 脚本(产品的 sql_yaml_paths,跳过 api/;1.7.0 起 api/ 下的登记不是 SQL 脚本定义);
4. 真交付文件整份导入:条数、id 从 1 连续编号(API 接在 SQL 后面)、读回与 DML 逐字一致、API 条目能还原成登记且
   一律只读、只读标记取 registry、已有输出库不覆盖。
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

HARBOR = Path(__file__).resolve().parents[1]
REPO = HARBOR.parents[1]
AGENT = REPO / "agent"
IMAGE = HARBOR / "env" / "grmp-replay-image"
DML = REPO / "docs" / "delivery" / "scripts.sql"
API_DML = REPO / "docs" / "delivery" / "scripts-api.sql"
REGISTRY = AGENT / "scripts" / "registry"

_spec = importlib.util.spec_from_file_location("_wl_import_under_test", IMAGE / "wl_import.py")
wl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wl)

COLS = ("id, script_type, script_name, database_type, refered_appbusiness, kernel_version, region, deployment_form, "
        "execute_node_type, cluster_deployment_mode, script_content, parameter_config, scene, is_valid, create_user, "
        "create_time, last_modify_user, last_modify_time, is_asyn, \"extend\", compliance_mode, uuid")


def _insert(name: str, body: str, scene: str = "AGENT", tail: str = "now(), '9', NULL, 0, NULL, 'ALL', uuid()",
            kind: str = "SQL") -> str:
    return ("INSERT INTO grmp.script_config (%s) VALUES (grmp.script_config_seq.nextval, '%s', '%s', 'postgres', 1, "
            "'ALL', NULL, NULL, NULL, 'centralization', '%s', '[]', '%s', 1, '9', %s);\n"
            % (COLS, kind, name, body.replace("'", "''"), scene, tail))


class ParseTest(unittest.TestCase):
    def test_quotes_calls_and_scalars(self):
        text = _insert("a.one", "SELECT 'x' AS v, now() - stats_reset;\n") + _insert("a.two", "SELECT 1, (2);\n")
        rows = wl.parse_dml(text)
        self.assertEqual([r["script_name"] for r in rows], ["a.one", "a.two"])
        one = rows[0]
        self.assertEqual(one["script_content"], "SELECT 'x' AS v, now() - stats_reset;\n")
        self.assertEqual((one["id"], one["create_time"], one["uuid"]), (("@", "id"), ("@", "now"), ("@", None)))
        self.assertEqual((one["region"], one["is_valid"], one["refered_appbusiness"]), (None, 1, 1))

    def test_other_scenes_are_skipped(self):
        rows = wl.parse_dml(_insert("a.one", "SELECT 1") + _insert("b.other", "SELECT 2", scene="OPS"))
        self.assertEqual([r["script_name"] for r in rows], ["a.one"])

    def test_errors(self):
        bad = {
            "重名": _insert("a.one", "SELECT 1") + _insert("a.one", "SELECT 2"),
            "不认识的写法": _insert("a.one", "SELECT 1", tail="sysdate, '9', NULL, 0, NULL, 'ALL', uuid()"),
            "没闭合": _insert("a.one", "SELECT 1").replace("'ALL', uuid());", "'ALL"),
            "空": "-- nothing\n",
        }
        for why, text in bad.items():
            with self.subTest(why), self.assertRaises(wl.DmlError):
                wl.parse_dml(text)


class CombineTest(unittest.TestCase):
    def test_sql_first_then_api(self):
        sql = wl.parse_dml(_insert("a.one", "SELECT 1") + _insert("a.two", "SELECT 2"))
        api = wl.parse_dml(_insert("api.x.list", '{"kind":"api"}', kind="API"))
        rows = wl.combine(sql, api)
        self.assertEqual([r["script_name"] for r in rows], ["a.one", "a.two", "api.x.list"])
        self.assertEqual([wl.is_api_row(r) for r in rows], [False, False, True])

    def test_api_file_must_hold_only_api_rows(self):
        sql = wl.parse_dml(_insert("a.one", "SELECT 1"))
        with self.assertRaisesRegex(wl.DmlError, "不是 script_type='API'"):
            wl.combine(sql, wl.parse_dml(_insert("b.two", "SELECT 2")))

    def test_same_name_in_both_files(self):
        sql = wl.parse_dml(_insert("api.x.list", "SELECT 1"))
        with self.assertRaisesRegex(wl.DmlError, "两份 DML 里都有"):
            wl.combine(sql, wl.parse_dml(_insert("api.x.list", "{}", kind="API")))

    def test_sql_paths_fall_back_for_old_engines(self):
        self.assertIs(wl.sql_paths_of(object()), wl.legacy_sql_paths)
        marker = (lambda root: [])
        self.assertIs(wl.sql_paths_of(type("M", (), {"sql_yaml_paths": staticmethod(marker)})), marker)

    def test_row_problem_reports_api_that_cannot_be_restored(self):
        row = wl.parse_dml(_insert("api.x.list", "{}", kind="API"))[0]
        rec = type("R", (), {"script_type": "API", "script_content": "{}", "parameter_config": "[]",
                             "database_type": "postgres"})()

        def broken(_rec):
            raise ValueError("少了 path")
        self.assertIn("还原不成登记:少了 path", wl._row_problem(row, rec, broken))
        self.assertIsNone(wl._row_problem(row, rec, lambda _rec: None))
        self.assertIn("读回 None", wl._row_problem(row, None, None))


def _engine():
    sys.path.insert(0, str(AGENT))
    try:
        from common.grmp import script as sc
        from grmp_middleware.grmp_mock import store as store_mod
    except ImportError:          # 没有 PyYAML 等依赖的环境
        return None, None
    return sc, store_mod


@unittest.skipUnless(DML.is_file(), "仓库里没有交付白名单")
class RealDeliveryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sc, cls.store_mod = _engine()
        if cls.sc is None:
            raise unittest.SkipTest("引擎依赖不全")
        from common.grmp.registry import sql_yaml_paths
        cls.sql_paths = staticmethod(sql_yaml_paths)
        cls.rows = wl.parse_dml(DML.read_text(encoding="utf-8"))

    def _import(self, rows, check_api=None):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "v.db"
            flags = wl.readonly_flags(REGISTRY, self.sc, self.sql_paths)
            wl.write_store(db, rows, flags, self.store_mod, self.sc)
            self.assertEqual(wl.verify(db, rows, self.store_mod, check_api), [])
            con = sqlite3.connect(str(db))
            ids = dict((n, int(i)) for n, i in con.execute("SELECT script_name, id FROM script_config"))
            ro = dict(con.execute("SELECT script_name, readonly FROM script_local"))
            con.close()
        return flags, ids, ro

    def test_readonly_flags_skip_api_registrations(self):
        """1.7.0 起 registry 下有 api/(管控 API 登记,不是 SQL 脚本定义);只读标记只看 SQL 脚本。"""
        flags = wl.readonly_flags(REGISTRY, self.sc, self.sql_paths)
        self.assertTrue(flags)
        self.assertFalse([n for n in flags if n.startswith("api.")])

    def test_import_matches_delivery(self):
        flags, ids, ro = self._import(self.rows)
        self.assertEqual(sorted(ids.values()), list(range(1, len(self.rows) + 1)))
        self.assertEqual(ro, {r["script_name"]: 1 if flags.get(r["script_name"], True) else 0 for r in self.rows})
        self.assertEqual(len(self.rows), DML.read_text(encoding="utf-8").count("INSERT INTO grmp.script_config"))

    @unittest.skipUnless(API_DML.is_file(), "仓库里没有管控 API 登记 DML")
    def test_import_with_api_registrations(self):
        """先 SQL 后 API:API 的 id 接着 SQL 编号,全部只读,能还原成登记(mock 按它转发)。"""
        from common.grmp.api_entry import entry_from_record
        apis = wl.parse_dml(API_DML.read_text(encoding="utf-8"))
        rows = wl.combine(self.rows, apis)
        _flags, ids, ro = self._import(rows, entry_from_record)
        n_sql = len(self.rows)
        self.assertEqual(len(apis), API_DML.read_text(encoding="utf-8").count("INSERT INTO grmp.script_config"))
        self.assertEqual(sorted(ids[r["script_name"]] for r in apis), list(range(n_sql + 1, n_sql + len(apis) + 1)))
        self.assertEqual({ro[r["script_name"]] for r in apis}, {1})
        self.assertTrue(all(wl.is_api_row(r) and str(r["script_name"]).startswith("api.") for r in apis))

    def _main(self, args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = wl.main(args)
        return rc, out.getvalue()

    def test_main_refuses_existing_output(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "v.db"
            args = ["--engine", str(AGENT), "--dml", str(DML), "--db", str(db), "--registry", str(REGISTRY)]
            rc, out = self._main(args)
            self.assertEqual(rc, 0)
            self.assertIn("白名单:%d 条(SQL %d 条、管控 API 0 条" % (len(self.rows), len(self.rows)), out)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(wl.main(args), 2)

    @unittest.skipUnless(API_DML.is_file(), "仓库里没有管控 API 登记 DML")
    def test_main_with_api_dml(self):
        n_api = API_DML.read_text(encoding="utf-8").count("INSERT INTO grmp.script_config")
        with tempfile.TemporaryDirectory() as d:
            args = ["--engine", str(AGENT), "--dml", str(DML), "--api-dml", str(API_DML), "--db", str(Path(d) / "v.db"),
                    "--registry", str(REGISTRY)]
            rc, out = self._main(args)
        self.assertEqual(rc, 0)
        self.assertIn("白名单:%d 条(SQL %d 条、管控 API %d 条" % (len(self.rows) + n_api, len(self.rows), n_api), out)

    def test_main_rejects_swapped_files(self):
        """把 scripts.sql 当成 API 登记 DML 传:里面不是 API 条目,报错、不出库。"""
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "v.db"
            args = ["--engine", str(AGENT), "--dml", str(DML), "--api-dml", str(DML), "--db", str(db)]
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(wl.main(args), 1)
            self.assertFalse(db.exists())
        self.assertIn("不是 script_type='API'", err.getvalue())


if __name__ == "__main__":
    unittest.main()
