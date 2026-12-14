"""回放 · 计划家族:plans 条目的宽松匹配(model/sqlplan_loose)与自动规划的 INSERT … SELECT。

在临时世界(统一环境 + 一条过程内的汇总 INSERT,plans 写 match)里核对:
  - 换写法(只取 SELECT 部分、逗号连接 + WHERE、DATE '…' / to_date(…) 常量)仍出世界声明的计划,$n 换成送来的常量;
  - 送来的是 SELECT 时去掉顶上的 Insert,送来整条 INSERT 时保留;
  - 连接列不同、多 / 少条件、取不到 $n 的值时不认,走自动规划,计划里不留 $n;
  - 没有世界计划的 INSERT … SELECT 自动规划为 Insert + 查询部分的计划(不是 Insert + Result)。
"""
import pathlib
import sys
import textwrap

import pytest

AGENT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT))

from grmp_middleware.grmp_mock.replay.backend import ReplayBackend  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import sqlplan_loose  # noqa: E402
from grmp_middleware.grmp_mock.replay.run import FixedClock, run_one  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State, WorldModel  # noqa: E402

BASE = AGENT.parent / "eval" / "harbor" / "scenarios" / "_base"
ANCHOR = 1_765_000_000.0
SUM_SQL = 2711940385
WORLD = textwrap.dedent("""\
    question_clock: "09:30:00"
    tables:
      - name: acct.t_acct_daily
        rows: 0
        heap_bytes: 0
        columns: [[stat_date, date], [acct_no, varchar(32)], [txn_cnt, bigint], [txn_amt, "numeric(20,2)"]]
        created: D-30 10:00:00
    sqls:
      - id: 2711940385
        text: "INSERT INTO acct.t_acct_daily (stat_date, acct_no, txn_cnt, txn_amt) SELECT v_date, a.acct_no, count(*), sum(t.amount) FROM acct.t_account a JOIN acct.t_acct_txn t ON t.acct_no = a.acct_no AND trunc(t.txn_date) = v_date GROUP BY a.acct_no"
        app: batch-svc
        load: [{from: start, rate: 0, ms: 1000, rows: 1}]
    plans:
      - id: 2711940385
        match: {tables: [acct.t_account, acct.t_acct_txn]}
        variants:
          - name: nestloop
            text: |-
              Insert on t_acct_daily  (cost=900.00..990.00 rows=1000 width=50)
                ->  HashAggregate  (cost=900.00..990.00 rows=1000 width=50)
                      Group By Key: a.acct_no
                      ->  Nested Loop  (cost=0.57..880.00 rows=5000 width=24)
                            ->  Seq Scan on t_account a  (cost=0.00..23671.53 rows=1000 width=18)
                            ->  Index Scan using idx_acct_txn_acct_date on t_acct_txn t  (cost=0.57..1.83 rows=5 width=24)
                                  Index Cond: ((acct_no)::text = (a.acct_no)::text)
                                  Filter: (trunc(txn_date) = $1)
    """)
SELECT_PART = ("SELECT a.acct_no, count(*), sum(t.amount) FROM acct.t_account a JOIN acct.t_acct_txn t "
               "ON t.acct_no = a.acct_no AND trunc(t.txn_date) = DATE '2026-12-07' GROUP BY a.acct_no")


@pytest.fixture(scope="module")
def backend(tmp_path_factory):
    d = tmp_path_factory.mktemp("loose")
    (d / "world.yaml").write_text(WORLD, encoding="utf-8")
    model = WorldModel.load(d, BASE, ref=FixedClock(ANCHOR, 0.0).local(0))
    return ReplayBackend(model, FixedClock(ANCHOR, 10.0), latency=False)


def _plan(backend, sql):
    rows = run_one(backend, "sqltune.plan_text", {"sql": sql}, "db-primary", "coredb")["data"]
    return [r["QUERY PLAN"] for r in rows]


def test_select_part_gets_world_plan_without_insert(backend):
    lines = _plan(backend, SELECT_PART)
    assert lines[0].startswith("HashAggregate")
    assert any("Index Scan using idx_acct_txn_acct_date" in x for x in lines)
    assert any("Filter: (trunc(txn_date) = '2026-12-07')" in x for x in lines)
    assert not any("$1" in x or "Insert" in x for x in lines)


@pytest.mark.parametrize("sql, literal", [
    ("SELECT a.acct_no, count(*), sum(t.amount) FROM acct.t_account a, acct.t_acct_txn t WHERE a.acct_no = t.acct_no "
     "AND trunc(t.txn_date) = to_date('2026-12-07','yyyy-mm-dd') GROUP BY a.acct_no", "to_date('2026-12-07', 'yyyy-mm-dd')"),
    ("SELECT x.acct_no, count(*) FROM acct.t_acct_txn y JOIN acct.t_account x ON x.acct_no = y.acct_no "
     "WHERE trunc(y.txn_date) = '2026-12-06' GROUP BY x.acct_no", "'2026-12-06'"),
])
def test_rewritten_forms_still_match(backend, sql, literal):
    lines = _plan(backend, sql)
    assert any("Nested Loop" in x for x in lines)
    assert any(("= %s)" % literal) in x for x in lines), lines


def test_whole_insert_with_constant_keeps_insert(backend):
    sql = ("INSERT INTO acct.t_acct_daily (stat_date, acct_no, txn_cnt, txn_amt) SELECT DATE '2026-12-07', a.acct_no, "
           "count(*), sum(t.amount) FROM acct.t_account a JOIN acct.t_acct_txn t ON t.acct_no = a.acct_no "
           "AND trunc(t.txn_date) = DATE '2026-12-07' GROUP BY a.acct_no")
    lines = _plan(backend, sql)
    assert lines[0].startswith("Insert on t_acct_daily")
    assert any("Nested Loop" in x for x in lines)


@pytest.mark.parametrize("sql", [
    # 连接列不同
    "SELECT a.acct_no, count(*) FROM acct.t_account a JOIN acct.t_acct_txn t ON t.txn_id = a.acct_id "
    "AND trunc(t.txn_date) = DATE '2026-12-07' GROUP BY a.acct_no",
    # 少了日期条件(也就取不到 $1)
    "SELECT count(*) FROM acct.t_account a JOIN acct.t_acct_txn t ON t.acct_no = a.acct_no",
    # 多了一个条件
    "SELECT a.acct_no, count(*) FROM acct.t_account a JOIN acct.t_acct_txn t ON t.acct_no = a.acct_no "
    "AND trunc(t.txn_date) = DATE '2026-12-07' WHERE a.org_no = '0101' GROUP BY a.acct_no",
])
def test_different_statements_fall_back_to_auto(backend, sql):
    lines = _plan(backend, sql)
    assert not any("trunc(txn_date)" in x for x in lines)
    assert not any("$" in x for x in lines)


def test_find_reports_binds_and_rejects_other_tables(backend):
    st = State(backend.model, "db-primary", 10.0, "coredb", backend.clock.local)
    assert sqlplan_loose.find(st, SELECT_PART, "coredb") == (SUM_SQL, {"$1": "'2026-12-07'"})
    other = SELECT_PART.replace("acct.t_account a", "trade.t_order a")
    assert sqlplan_loose.find(st, other, "coredb") is None


def test_insert_select_auto_plans_query_part(backend):
    sql = ("INSERT INTO acct.t_acct_daily (stat_date, acct_no, txn_cnt) SELECT DATE '2026-12-07', acct_no, count(*) "
           "FROM acct.t_account GROUP BY acct_no")
    lines = _plan(backend, sql)
    assert lines[0].startswith("Insert on t_acct_daily")
    assert "HashAggregate" in lines[1] and any("Seq Scan on t_account" in x for x in lines)
    assert float(lines[0].split("..")[1].split()[0]) > 1000
