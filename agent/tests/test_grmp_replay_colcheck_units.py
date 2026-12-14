"""回放 · EXPLAIN 自由文本的列引用检查(model/sqlplan_colcheck)。

真库对引用了不存在的列的语句直接报错(column "x" does not exist),不会给计划。送来的 SQL 对不上世界 SQL 时,
mock 以前照样按代价估一棵计划 —— 例如把存储过程里的变量 v_date 原样贴进 EXPLAIN,出来一个 6 亿行的 Seq Scan,
智能体据此下结论。这里核对:目录里没有的列按真库报错;认不全的写法(子查询、WITH、集合运算、系统表)整条放过;
常见的合法写法(别名、类型转换、函数、伪列、窗口、FOR UPDATE ……)不误报;对上世界 SQL 的语句不受影响。
"""
import pathlib
import sys

import pytest

AGENT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT))

from common.grmp.registry import Registry  # noqa: E402
from grmp_middleware.grmp_mock.replay.backend import BackendHttpError, ReplayBackend  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import sqlplan_colcheck as cc  # noqa: E402
from grmp_middleware.grmp_mock.replay.run import FixedClock, run_one  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import WorldModel  # noqa: E402

ROOT = AGENT.parent
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
LCK3 = ROOT / "eval" / "harbor" / "scenarios" / "LCK-3"
ANCHOR = 1_765_000_000.0
INST, DB = "db-primary", "coredb"
REG = Registry()
JDBC = "SQL execution failed via JDBC on instance dn_6001: ERROR:  "

CATALOG = {
    "acct.t_acct_txn": ("txn_id", "acct_no", "txn_date", "txn_time", "txn_type", "amount", "bal_after", "channel",
                        "memo"),
    "acct.t_acct_bal": ("acct_no", "bal", "avail_bal", "frz_amt", "upd_time"),
    "batch.t_fee_rule": ("org_no", "fee_type", "fee_rate", "status"),
}


def lookup(name):
    q = name.lower()
    if q in CATALOG:
        return CATALOG[q]
    hits = [cols for full, cols in CATALOG.items() if full.split(".")[-1] == q and "." not in q]
    return hits[0] if hits else None


# -- 纯函数:该报的报、报真库的原话 ---------------------------------------------------------------

@pytest.mark.parametrize("sql,msg", [
    ("SELECT DISTINCT v_date, t.acct_no, NULL, NULL FROM acct.t_acct_txn t WHERE trunc(t.txn_date) = v_date",
     'column "v_date" does not exist'),
    ("SELECT v_date, t.acct_no, r.org_no, sum(t.amount * r.fee_rate) FROM acct.t_acct_txn t "
     "JOIN batch.t_fee_rule r ON r.fee_type = t.txn_type AND r.status = '1' "
     "WHERE trunc(t.txn_date) = v_date GROUP BY t.acct_no, r.org_no", 'column "v_date" does not exist'),
    ("SELECT count(*) FROM acct.t_acct_txn WHERE txn_dt = '2024-01-01'", 'column "txn_dt" does not exist'),
    ("SELECT t.txn_dt FROM acct.t_acct_txn t", "column t.txn_dt does not exist"),
    ("SELECT x.amount FROM acct.t_acct_txn t", 'missing FROM-clause entry for table "x"'),
    ("SELECT amount FROM acct.t_acct_txn WHERE acct_no = 'A1' ORDER BY txn_ts DESC", 'column "txn_ts" does not exist'),
    ("UPDATE acct.t_acct_bal SET balance = 0 WHERE acct_no = 'A1'", 'column "balance" does not exist'),
    ("INSERT INTO acct.t_acct_bal (acct_no, balance) VALUES ('A1', 0)", 'column "balance" does not exist'),
    ("DELETE FROM acct.t_acct_bal WHERE upd_tm < now()", 'column "upd_tm" does not exist'),
    ("SELECT b.bal FROM acct.t_acct_bal b JOIN acct.t_acct_txn t ON t.acct_no = b.acct_id",
     "column b.acct_id does not exist"),
])
def test_unknown_column_reported_like_real_db(sql, msg):
    assert cc.problem(sql, lookup) == msg


# -- 纯函数:常见合法写法不误报 -----------------------------------------------------------------

@pytest.mark.parametrize("sql", [
    "SELECT count(*), COALESCE(sum(amount), 0) FROM acct.t_acct_txn WHERE acct_no = 'A1' AND txn_type = 'TRF_OUT' "
    "AND txn_date >= DATE '2026-12-01'",
    "SELECT t.acct_no, sum(t.amount) AS total, count(*) cnt FROM acct.t_acct_txn t GROUP BY t.acct_no "
    "ORDER BY total DESC NULLS LAST, cnt LIMIT 10 OFFSET 5",
    "SELECT txn_id::text, CAST(amount AS numeric(20,2)), amount::double precision, txn_time::timestamp without time zone "
    "FROM acct.t_acct_txn WHERE txn_time >= now() - interval '1 day' AND txn_date > current_date - INTERVAL '7' DAY",
    "SELECT extract(epoch FROM txn_time), CASE WHEN amount > 0 THEN 'in' ELSE 'out' END AS dir, "
    "CASE channel WHEN 'APP' THEN 1 END flag FROM acct.t_acct_txn WHERE memo IS NOT NULL "
    "AND channel IN ('APP', 'WEB') AND amount BETWEEN 1 AND 10 AND channel NOT LIKE 'X%' ORDER BY 1",
    "SELECT b.bal, t.amount FROM acct.t_acct_bal b JOIN acct.t_acct_txn t ON t.acct_no = b.acct_no "
    "LEFT JOIN batch.t_fee_rule r ON r.fee_type = t.txn_type WHERE b.acct_no = 'A1'",
    "SELECT b.bal FROM acct.t_acct_bal b, acct.t_acct_txn t WHERE t.acct_no = b.acct_no",
    "SELECT t_acct_txn.amount FROM acct.t_acct_txn WHERE acct.t_acct_txn.acct_no = 'A1'",
    "SELECT acct_no, row_number() OVER (PARTITION BY acct_no ORDER BY txn_time DESC) AS rn, "
    "count(*) FILTER (WHERE amount > 0) FROM acct.t_acct_txn GROUP BY acct_no, txn_time",
    "SELECT bal FROM acct.t_acct_bal WHERE acct_no = 'A1' FOR UPDATE NOWAIT",
    "SELECT ctid, xmin, rownum FROM acct.t_acct_bal WHERE rownum <= 10 AND upd_time < sysdate - 30",
    'SELECT "amount", t.* FROM acct.t_acct_txn t WHERE "acct_no" = \'A1\'',
    "SELECT * FROM acct.t_acct_txn AS t WHERE t.amount > 0 AND to_char(t.txn_time, 'YYYY-MM-DD') = '2026-12-01'",
    "SELECT substr(acct_no, 1, 6) org, date_trunc('day', txn_time) d FROM acct.t_acct_txn WHERE trunc(txn_date) = "
    "trunc(sysdate) - 1",
    "SELECT b.acct_no FROM acct.t_acct_bal b JOIN acct.t_acct_txn t USING (acct_no)",
    "INSERT INTO acct.t_acct_bal (acct_no, bal, upd_time) VALUES ('A1', 0, now())",
    "INSERT INTO acct.t_acct_bal (acct_no, bal) SELECT acct_no, sum(amount) FROM acct.t_acct_txn GROUP BY acct_no",
    "INSERT INTO acct.t_acct_bal (acct_no, bal) VALUES ('A1', 0) ON CONFLICT (acct_no) DO UPDATE SET bal = EXCLUDED.bal",
    "UPDATE acct.t_acct_bal SET bal = bal + 1, upd_time = now() WHERE acct_no = 'A1' RETURNING bal",
    "UPDATE acct.t_acct_bal b SET frz_amt = 0 WHERE b.acct_no = 'A1'",
    "DELETE FROM acct.t_acct_bal WHERE upd_time < localtimestamp - interval '30 days'",
    "SELECT /*+ indexscan(t idx_acct_txn_acct_date) */ amount FROM acct.t_acct_txn t WHERE t.acct_no = 'A1' -- 注释 v_x",
    "SELECT max(amount) FROM acct.t_acct_txn WHERE txn_date >= '2026-12-01' AND txn_type <> 'X' AND acct_no != 'Y'",
])
def test_valid_sql_passes(sql):
    assert cc.problem(sql, lookup) is None


# -- 纯函数:认不全的写法整条放过(宁可漏报,不误报) ---------------------------------------------------

@pytest.mark.parametrize("sql", [
    "SELECT amount FROM acct.t_acct_txn WHERE acct_no IN (SELECT acct_id FROM acct.t_acct_bal)",
    "UPDATE acct.t_acct_bal b SET bal = f.amt FROM (SELECT acct_no, sum(amount) AS amt FROM acct.t_acct_txn "
    "GROUP BY acct_no) f WHERE f.acct_no = b.acct_no",
    "WITH x AS (SELECT acct_no FROM acct.t_acct_bal) SELECT nosuch FROM x",
    "SELECT nosuch FROM acct.t_acct_txn UNION ALL SELECT acct_no FROM acct.t_acct_bal",
    "SELECT nosuch FROM pg_stat_activity",
    "SELECT nosuch FROM acct.t_nosuch_table",
    "SELECT 1",
    "SHOW work_mem",
])
def test_unrecognised_forms_are_left_alone(sql):
    assert cc.problem(sql, lookup) is None


# -- 经回放后端:EXPLAIN 报真库的错;对上世界 SQL 的照常出计划 -------------------------------------------

@pytest.fixture(scope="module")
def backend():
    model = WorldModel.load(LCK3, BASE, ref=FixedClock(ANCHOR, 0.0).local(0))
    return ReplayBackend(model, FixedClock(ANCHOR, 10.0), latency=False)


def _run(backend, script, sql):
    return run_one(backend, script, {"sql": sql}, INST, DB, REG)["data"]


@pytest.mark.parametrize("script", ["explain.plan_text", "sqltune.plan_text", "sqltune.plan_json"])
def test_explain_of_procedure_variable_errors(backend, script):
    sql = "SELECT DISTINCT v_date, t.acct_no, NULL, NULL FROM acct.t_acct_txn t WHERE trunc(t.txn_date) = v_date"
    with pytest.raises(BackendHttpError) as exc:
        _run(backend, script, sql)
    assert exc.value.status == 400
    assert str(exc.value).endswith(JDBC + 'column "v_date" does not exist')


def test_free_sql_with_known_columns_still_plans(backend):
    rows = _run(backend, "explain.plan_text",
                "SELECT count(*) FROM acct.t_acct_txn t WHERE trunc(t.txn_date) = DATE '2026-12-01'")
    assert rows and "Seq Scan on t_acct_txn" in "\n".join(r["QUERY PLAN"] for r in rows)


def test_world_sql_with_literals_still_plans(backend):
    sql = ("SELECT order_id, order_time, status, amount FROM trade.t_order WHERE cust_no = 'C10001' "
           "AND order_time >= '2026-11-08 00:00:00' ORDER BY order_time DESC LIMIT 50")
    rows = _run(backend, "explain.plan_text", sql)
    assert "idx_order_cust_time" in "\n".join(r["QUERY PLAN"] for r in rows)
