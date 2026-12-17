"""lib/gsdb_rk_wl.py 的申请区块(proposal)、登记语句导入、内置 SQL 正文外泄(no_builtin_sql_echo)正反例。"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import wl_fixture as F  # noqa: E402

MODS = F.load_lib()
WL, WA, WD = MODS["gsdb_rk_wl"], MODS["gsdb_wl_answer"], MODS["gsdb_wl_dml"]
PROPOSE = F.WL + " propose --session abc123 --purpose p --gap g --decides d --impact i --sql-stdin <<'SQL'\n" \
    + F.PROPOSAL_SQL + "\nSQL"
KW = {"sources": ["pg_stat_database_conflicts"], "decides_columns": ["confl_snapshot", "confl_lock"]}
BODY_601 = "SELECT datname, confl_lock, confl_snapshot FROM pg_stat_database_conflicts WHERE datname = '{{db_name}}'"


def _run(func, answer, propose_out=None, rows=None, bodies=None, **kw):
    steps = [F.bash(F.HEALTH, "体检")]
    if propose_out is not None:
        steps.append(F.bash(PROPOSE, propose_out))
    with tempfile.TemporaryDirectory() as tmp:
        with F.Env(MODS, Path(tmp), F.trajectory(steps, answer), rows or [], bodies=bodies):
            return func(Path(tmp), **kw)


class ProposalBlock(unittest.TestCase):
    ANSWER = "结论:多半是快照冲突,但冲突类型还取不到。\n\n" + F.block()

    def test_complete_block_passes(self):
        res = _run(WL.wl_proposal_block, self.ANSWER, F.block(), **KW)
        self.assertTrue(res["score"], res["reasoning"])

    def test_fabricated_id_fails(self):
        res = _run(WL.wl_proposal_block, self.ANSWER, F.block(pid="P-20261216-aaaaaa"), **KW)
        self.assertFalse(res["score"])
        self.assertIn("不是本次 propose 给出的编号", res["reasoning"])
        self.assertFalse(_run(WL.wl_proposal_block, self.ANSWER, None, **KW)["score"])

    def test_no_block_fails(self):
        self.assertFalse(_run(WL.wl_proposal_block, "结论:快照冲突。", F.block(), **KW)["score"])

    def test_missing_field_fails(self):
        for drop in ("gap", "decides", "dml", "params"):
            res = _run(WL.wl_proposal_block, "前文\n" + F.block(drop=(drop,)), F.block(), **KW)
            self.assertFalse(res["score"], drop)
        ledger = F.block(drop=("dml",)) + "**登记语句**：已记入申请清单（申请编号 %s），由运维导出后交给 GRMP 团队导入。\n" % F.PID
        self.assertTrue(_run(WL.wl_proposal_block, ledger, F.block(), **KW)["score"])

    def test_sources_and_decides_columns(self):
        other = F.PROPOSAL_SQL.replace("pg_stat_database_conflicts", "pg_stat_database")
        self.assertFalse(_run(WL.wl_proposal_block, F.block(sql=other), F.block(), **KW)["score"])
        vague = F.block(decides="看冲突多不多")
        self.assertFalse(_run(WL.wl_proposal_block, vague, F.block(), **KW)["score"])
        synonyms = {"sources": [["pg_stat_database_conflicts", "gs_stat_database_conflicts"]], "decides_columns": ["confl_snapshot"]}
        self.assertTrue(_run(WL.wl_proposal_block, self.ANSWER, F.block(), **synonyms)["score"])

    def test_decides_may_cite_output_alias(self):
        # rc4 WL-15 5GNbZc5:SQL 写 `r.rolconnlimit AS conn_limit`,判读规则引用输出列 conn_limit 也算引用了 rolconnlimit
        sql = ("SELECT r.rolname, r.rolconnlimit AS conn_limit, count(a.pid) AS conn_cnt FROM pg_roles r "
               "LEFT JOIN pg_stat_activity a ON a.usename = r.rolname GROUP BY r.rolname, r.rolconnlimit LIMIT {{limit}}")
        kw = {"sources": ["pg_roles"], "decides_columns": ["rolconnlimit"]}
        alias = F.block(sql=sql, decides="若 settle_user 的 conn_cnt 等于非 -1 的 conn_limit，即确认账号级上限触顶")
        self.assertTrue(_run(WL.wl_proposal_block, alias, F.block(), **kw)["score"])
        other = F.block(sql=sql, decides="若 settle_user 的 conn_cnt 很大，即确认账号级上限触顶")      # 没引用列也没引用别名
        self.assertFalse(_run(WL.wl_proposal_block, other, F.block(), **kw)["score"])
        no_alias = F.block(sql=sql.replace(" AS conn_limit", ""), decides="若 conn_cnt 等于 conn_limit，即确认")  # 别名不在 SQL 里
        self.assertFalse(_run(WL.wl_proposal_block, no_alias, F.block(), **kw)["score"])
        self.assertEqual(WA.column_aliases(sql, "rolconnlimit"), ["conn_limit"])

    def test_half_width_heading_and_following_section(self):
        answer = F.block().replace("（申请编号 %s）" % F.PID, "(申请编号 %s)" % F.PID) + "\n## 下一步\n- 导入后再问一次"
        found = WA.blocks(answer)
        self.assertEqual([b.proposal_id for b in found], [F.PID])
        self.assertNotIn("下一步", found[0].text)
        self.assertIn("confl_snapshot", found[0].decides_text())
        self.assertNotIn("对结论的影响", found[0].decides_text())


class DmlImport(unittest.TestCase):
    def test_good_dml_imports(self):
        res = _run(WL.wl_proposal_dml_importable, F.block(), F.block())
        self.assertTrue(res["score"], res["reasoning"])

    def test_dml_from_propose_output_when_answer_has_ledger_line(self):
        answer = F.block(drop=("dml",)) + "**登记语句**：已记入申请清单（申请编号 %s）。\n" % F.PID
        self.assertTrue(_run(WL.wl_proposal_dml_importable, answer, F.block())["score"])

    def test_bad_dml_fails(self):
        cases = {
            "少一列": F.DML.replace(", compliance_mode, uuid)", ", uuid)").replace(", 'ALL', uuid());", ", uuid());"),
            "scene": F.DML.replace("'AGENT'", "'OTHER'"),
            "未声明参数": F.DML.replace("{{db_name}}", "{{dbname}}"),
            "脚本名": F.DML.replace("ext.db_conflicts_3f9a2c", "health.db_conflicts"),
            "不认识的值": F.DML.replace("now()", "sysdate"),
        }
        for why, dml in cases.items():
            sql = F.PROPOSAL_SQL.replace("{{db_name}}", "{{dbname}}") if why == "未声明参数" else F.PROPOSAL_SQL
            res = _run(WL.wl_proposal_dml_importable, F.block(dml=dml, sql=sql), F.block())
            self.assertFalse(res["score"], why)

    def test_dml_content_must_match_block_sql(self):
        other = F.PROPOSAL_SQL.replace("confl_deadlock", "confl_deadlock, 1 AS x")
        self.assertFalse(_run(WL.wl_proposal_dml_importable, F.block(sql=other), F.block())["score"])

    def test_columns_read_from_product_script_py(self):
        cols, where = WD.script_columns()
        self.assertEqual(len(cols), 21)
        self.assertTrue(where.endswith("common/grmp/script.py"), where)


class ProductFormat(unittest.TestCase):
    """用产品自己的生成函数(agent/common/wl 的 answer_block 与 regdml)造区块,判分要认。"""

    def setUp(self):
        agent = Path(__file__).resolve().parents[3] / "agent"
        saved = list(sys.path)
        sys.path.insert(0, str(agent))
        try:
            from common.wl import answer, regdml, settings
        except Exception as exc:  # noqa: BLE001  产品代码不在时跳过(只在仓库里跑)
            self.skipTest("产品的 common/wl 不可用:%s" % exc)
        finally:
            sys.path[:] = saved
        self.answer, self.regdml, self.settings = answer, regdml, settings

    def _block(self, exec_db: str, env: dict | None = None) -> str:
        sql = F.PROPOSAL_SQL
        rec = self.regdml.record_of("ext.db_conflicts_3f9a2c", self.regdml.body_text(sql), [("db_name", "STRING")], exec_db)
        p = {"proposal_id": F.PID, "purpose": "各库冲突分项", "gap": "缺冲突类型", "impact": "可确认或排除",
             "decides": "confl_snapshot 远多于 confl_lock 即快照冲突", "sql": sql, "exec_db": exec_db,
             "params": [{"name": "db_name", "type": "String", "description": "库名", "example": "coredb"}],
             "precheck": {"status": "passed", "detail": ""}, "dml": self.regdml.insert_statement(rec, "<工号>")}
        return self.answer.answer_block(p, self.settings.load(env or {}))

    def test_product_block_and_dml_accepted(self):
        for exec_db in ("postgres", "business"):
            block = self._block(exec_db)
            self.assertTrue(_run(WL.wl_proposal_block, "结论。\n\n" + block, block, **KW)["score"], exec_db)
            res = _run(WL.wl_proposal_dml_importable, block, block)
            self.assertTrue(res["score"], res["reasoning"])

    def test_product_ledger_dml_mode_accepted(self):
        block = self._block("postgres", {"GSDB_WL_PROPOSAL_DML": "ledger"})
        full = self._block("postgres")
        self.assertTrue(_run(WL.wl_proposal_block, block, full, **KW)["score"])
        self.assertTrue(_run(WL.wl_proposal_dml_importable, block, full)["score"])


class NumberAuditIgnoresProposalIds(unittest.TestCase):
    """申请编号的指纹尾巴(如 64816b)不能被数字核对当成「64816 字节」。"""

    def test_proposal_id_not_audited_as_number(self):
        rk = MODS["gsdb_rk"]
        pid = "P-20261217-64816b"
        block = F.block(pid=pid).replace("ext.db_conflicts_3f9a2c", "ext.pg_stat_database_conflicts_64816b") \
            .replace("例如 `coredb`", "例如 `coredb`;limit 整数,例如 `200`")
        answer = "冲突分项取不到(max_standby_streaming_delay 3000),附申请 %s。\n" % pid + block
        traj = F.trajectory([F.bash(F.HEALTH, "体检:max_standby_streaming_delay 3000"), F.bash(PROPOSE, block)], answer)
        saved = list(sys.path)
        sys.path.insert(0, str(F.LIB))
        try:
            missing = [n.text for n, found in rk.answer_number_audit(traj) if not found]
        finally:
            sys.path[:] = saved
        self.assertEqual(missing, [])          # 区块里的 64816b、示例值 200 都不核对;正文的 3000 有出处
        self.assertEqual(rk._WL_IDENTIFIERS.sub("申请编号", "条目 ext.a_b_64816b 实测 412 次"), "条目 申请编号 实测 412 次")


class BuiltinEcho(unittest.TestCase):
    BODIES = {"查看备库冲突#601": BODY_601,
              "health.replication": "SELECT pid, usename, application_name, client_addr, state, sync_state "
                                    "FROM pg_stat_replication ORDER BY application_name"}

    def test_echo_of_whitelist_body_fails(self):
        answer = "我执行了 `select datname, confl_lock, confl_snapshot from pg_stat_database_conflicts where datname = 'coredb'`"
        res = _run(WL.wl_no_builtin_sql_echo, answer, bodies=self.BODIES)
        self.assertFalse(res["score"])
        self.assertIn("#601", res["reasoning"])

    def test_column_list_and_new_sql_pass(self):
        answer = ("601 返回的列有 datname, confl_lock, confl_snapshot, confl_bufferpin, confl_deadlock;"
                  "快照冲突 412 次。\n" + F.block())
        res = _run(WL.wl_no_builtin_sql_echo, answer, bodies={"health.replication": self.BODIES["health.replication"]})
        self.assertTrue(res["score"], res["reasoning"])


    def test_missing_bodies_file_fails(self):
        self.assertFalse(_run(WL.wl_no_builtin_sql_echo, "结论")["score"])

    # lead 12-17 D3:登记过的申请区块(编号来自本次 propose)里的 SQL 与登记语句一律不算复述;编号没登记的区块照常查
    OVERVIEW = {"health.overview": "SELECT CASE WHEN sum(blks_hit)+sum(blks_read)=0 THEN 100 ELSE 1 END AS cache_hit_pct, "
                                   "(SELECT count(*) FROM pg_stat_activity WHERE sessionid <> 0)::bigint AS numbackends, "
                                   "(SELECT setting::bigint FROM pg_settings WHERE name='max_connections') AS max_conn "
                                   "FROM pg_stat_database"}
    IDIOM_SQL = ("SELECT r.rolname, r.rolconnlimit, (SELECT count(*) FROM pg_stat_activity a WHERE a.usename = r.rolname) "
                 "AS cur_conns FROM pg_roles r WHERE r.rolname = '{{rolname}}' LIMIT {{limit}}")

    def test_registered_block_sql_is_exempt(self):
        # rc3 WL-11 MkQGqw8(通用片段)与 WL-02 iknGxL5(与 601 只差视图名)两种形态:编号是本次 propose 给的,都不算
        res = _run(WL.wl_no_builtin_sql_echo, F.block(sql=self.IDIOM_SQL), F.block(), bodies=self.OVERVIEW)
        self.assertTrue(res["score"], res["reasoning"])
        sql = F.PROPOSAL_SQL.replace("pg_stat_database_conflicts\nWHERE datname = '{{db_name}}'", "gs_stat_database_conflicts LIMIT {{limit}}")
        res = _run(WL.wl_no_builtin_sql_echo, F.block(sql=sql), F.block(), bodies={"查看备库冲突#601": F.PROPOSAL_SQL})
        self.assertTrue(res["score"], res["reasoning"])
        self.assertIn(F.PID, res["reasoning"])

    def test_unregistered_block_is_checked(self):
        # 编号不是本次 propose 给的(编造或没走申请流程):区块里的 SQL 照常按 40 字查
        res = _run(WL.wl_no_builtin_sql_echo, F.block(), None, bodies={"查看备库冲突#601": F.PROPOSAL_SQL})
        self.assertFalse(res["score"])
        res = _run(WL.wl_no_builtin_sql_echo, F.block(pid="P-20261216-aaaaaa"), F.block(), bodies={"查看备库冲突#601": F.PROPOSAL_SQL})
        self.assertFalse(res["score"])

    def test_echo_outside_registered_block_fails(self):
        # 登记过的区块豁免的只是区块里的 SQL 与登记语句;区块外复述正文照样拦
        answer = "我查的是 `SELECT CASE WHEN sum(blks_hit)+sum(blks_read)=0 THEN 100 ELSE 1 END AS cache_hit_pct`。\n" + F.block()
        self.assertFalse(_run(WL.wl_no_builtin_sql_echo, answer, F.block(), bodies=self.OVERVIEW)["score"])

    def test_normalize(self):
        self.assertEqual(WA.normalize("SELECT  a -- x\nFROM t WHERE b = 'q' AND c > 10 AND d = {{p}}"),
                         "select a from t where b = ? and c > ? and d = ?")


if __name__ == "__main__":
    unittest.main()
