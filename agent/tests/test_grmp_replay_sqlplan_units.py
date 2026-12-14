"""回放 · 执行计划家族投影器(explain / sqltune / sqlfetch / sqlreview)。

在 LCK-3 世界(叠统一环境)的 T+10s 与 T+100s 逐条跑:不抛异常、列与脚本定义一致、不出现不该有的字样;
再核对跨脚本同一事实(会话、正文、计划三种格式同一棵树、累计值单调、目录行与核心 State 同源、
各索引扫描次数之和 = 表的 idx_scan),并把结果喂给技能侧真解析器(kernel_funcs、plantree、sqlfetch、
sqltrend、evidence、costconst、sqlreview.objects),确认解析不失败、口径对得上。
"""
import hashlib
import importlib
import io
import math
import pathlib
import re
import sys

import pytest

AGENT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT))

from common import kernel_funcs, plantree  # noqa: E402
from common.grmp.registry import Registry  # noqa: E402
from grmp_middleware.grmp_mock.replay.backend import BackendHttpError, ReplayBackend  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import history_stmt, sqlplan_usage  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import sqlplan_catalog as cat  # noqa: E402
from grmp_middleware.grmp_mock.replay.run import FixedClock, run_one  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State, WorldModel  # noqa: E402

ROOT = AGENT.parent
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
LCK3 = ROOT / "eval" / "harbor" / "scenarios" / "LCK-3"
ANCHOR = 1_765_000_000.0
TIMES = (10.0, 100.0)
INST, DB = "db-primary", "coredb"
REG = Registry()
FORBIDDEN = re.compile(r"\b(mock|scenario|test|demo)\b|剧本|题号|故障", re.I)
A_PID, B_PID = "140213876543232", "140213901234567"     # A:事务内空闲(报表查询);B:等表锁的 ALTER TABLE
REPORT_SQL, DDL_SQL, LOAD_SQL = "2840416633", "3950127716", "2240718853"
EXPLAIN_SQL = ("SELECT order_id, order_time, status, amount FROM trade.t_order WHERE cust_no = 'C10001' "
               "AND order_time >= '2026-11-08 00:00:00' ORDER BY order_time DESC LIMIT 50")
SCRIPTS = (
    "explain.active_pid", "explain.from_history", "explain.from_statement", "explain.kernel_funcs",
    "explain.plan_from_history", "explain.plan_text_analyze", "explain.plan_text", "explain.relation_schemas",
    "explain.runtime_plan_int4", "explain.runtime_plan", "explain.session_by_pid",
    "sqltune.column_stats", "sqltune.column_types", "sqltune.exec_history", "sqltune.from_history",
    "sqltune.from_statement", "sqltune.indexes", "sqltune.key_gucs", "sqltune.plan_json",
    "sqltune.plan_text_analyze", "sqltune.plan_text", "sqltune.plan_yaml", "sqltune.stat_now",
    "sqltune.stats_freshness", "sqltune.stat_trend", "sqltune.tables", "sqltune.version",
    "sqlfetch.from_history", "sqlfetch.from_statement",
    "sqlreview.from_history", "sqlreview.from_statement", "sqlreview.indexes", "sqlreview.tables",
    "sqlreview.top_sql")
PARAMS = {"sql_id": DDL_SQL, "sid": REPORT_SQL, "pid": A_PID, "names": "'t_order','t_account','t_transfer'",
          "tables": "'t_order','t_account'", "columns": "'cust_no','order_time','acct_id','create_time'",
          "sql": EXPLAIN_SQL, "days": "7", "limit": "10", "schema": "trade"}
OVERRIDES = {"explain.runtime_plan": {"pid": B_PID}, "explain.runtime_plan_int4": {"pid": "4242"}}
_ROOT_LINE = re.compile(r"^(\S.*?)  \(cost=([\d.]+)\.\.([\d.]+) rows=(\d+) width=(\d+)\)$")


def _load_skill(rel_dir: str, name: str):
    """按技能目录导入模块;同名的兄弟模块(render …)用完即从 sys.modules 移走,不串到别的技能。"""
    d = AGENT / "skills" / rel_dir
    local = {p.stem for p in d.glob("*.py")}
    saved = {k: sys.modules.pop(k) for k in list(sys.modules) if k in local}
    sys.path.insert(0, str(d))
    try:
        return importlib.import_module(name)
    finally:
        sys.path.remove(str(d))
        for k in local:
            sys.modules.pop(k, None)
        sys.modules.update(saved)


@pytest.fixture(scope="module")
def model():
    return WorldModel.load(LCK3, BASE, ref=FixedClock(ANCHOR, 0.0).local(0))


class World:
    """一个时刻的回放后端 + 便捷取数;run 也是技能侧 runner 的 run(script, values)。"""

    def __init__(self, model, t):
        self.t = t
        self.log = io.StringIO()
        self.backend = ReplayBackend(model, FixedClock(ANCHOR, t), latency=False, log=self.log)
        self.st = State(model, INST, t, DB, self.backend.clock.local)

    def run(self, script, params=None):
        values = {k: str(v) for k, v in dict(params or {}).items()}
        return run_one(self.backend, script, values, INST, DB, REG)["data"]

    def default_params(self, script):
        declared = {d.key for d in REG.find(script).params}
        params = dict(PARAMS, **OVERRIDES.get(script, {}))
        return {k: v for k, v in params.items() if k in declared}

    def load_pid(self):
        """此刻在跑 LOAD_SQL、没在等锁的一个会话。"""
        hits = [v for v in self.st.sessions if v.sql_id == int(LOAD_SQL) and v.state == "active" and v.lock_wait is None]
        return str(sorted(hits, key=lambda v: v.pid)[0].pid)


@pytest.fixture(scope="module")
def worlds(model):
    return {t: World(model, t) for t in TIMES}


@pytest.fixture(scope="module")
def w10(worlds):
    return worlds[10.0]


def _plan_lines(w, script, sql=EXPLAIN_SQL):
    return [r["QUERY PLAN"] for r in w.run(script, {"sql": sql})]


def _root_of(line):
    m = _ROOT_LINE.match(line)
    assert m, line
    return m.group(1), float(m.group(2)), float(m.group(3)), int(m.group(4)), int(m.group(5))


# -- 每条脚本:不抛异常、列一致、不出现不该有的字样 ------------------------------------------

def test_every_script_registered_with_projector(w10):
    names = set(REG.names())
    assert set(SCRIPTS) <= names
    assert all(s in w10.backend._projectors for s in SCRIPTS)


@pytest.mark.parametrize("t", TIMES)
@pytest.mark.parametrize("script", SCRIPTS)
def test_script_runs_with_declared_columns(worlds, script, t):
    w = worlds[t]
    rows = w.run(script, w.default_params(script))
    cols = w.backend.columns_for(REG.find(script))
    assert rows, "%s 在 T+%ds 回了空结果" % (script, t)
    assert all(list(r.keys()) == cols for r in rows)
    assert "%s 的投影列与脚本定义不一致" % script not in w.log.getvalue()
    text = " ".join(str(v) for r in rows for v in r.values())
    assert not FORBIDDEN.search(text)


# -- 会话与运行态计划 ------------------------------------------------------------------

def test_sessions_follow_core(w10):
    a = w10.run("explain.session_by_pid", {"pid": A_PID})
    assert len(a) == 1 and a[0]["state"] == "idle in transaction" and a[0]["unique_sql_id"] == REPORT_SQL
    assert a[0]["query"].startswith("SELECT count(*) FROM trade.t_order")
    assert w10.run("explain.session_by_pid", {"pid": "4242"}) == []
    b = w10.run("explain.active_pid", {"sql_id": DDL_SQL})
    assert [r["pid"] for r in b] == [B_PID] and b[0]["query"].startswith("ALTER TABLE trade.t_order")
    assert w10.run("explain.active_pid", {"sql_id": REPORT_SQL}) == []          # A 已不在执行


def test_runtime_plan_states(w10):
    assert w10.run("explain.runtime_plan", {"pid": B_PID}) == [{"plan": ""}]     # 等表锁:还没规划
    assert w10.run("explain.runtime_plan", {"pid": A_PID}) == [{"plan": ""}]     # 事务内空闲
    plan = w10.run("explain.runtime_plan", {"pid": w10.load_pid()})[0]["plan"]
    assert plan.startswith("Index Scan using pk_t_acct_bal on t_acct_bal") and "($1)::text" in plan
    with pytest.raises(BackendHttpError) as exc:
        w10.run("explain.runtime_plan_int4", {"pid": B_PID})
    assert exc.value.status == 400 and str(exc.value).endswith("ERROR:  integer out of range")


def test_kernel_funcs_via_skill(w10):
    kf = kernel_funcs.probe(w10)
    assert not kf.probe_error and kf.engine == kernel_funcs.ENGINE_GAUSSDB
    assert kf.explain_args == "bigint" and kf.kernel_info and kf.expected_but_missing == []
    assert kernel_funcs.missing_note(kf) == ""
    plan = kernel_funcs.runtime_plan(w10, w10.load_pid(), kf.explain_args)
    assert "pk_t_acct_bal" in plan
    with pytest.raises(kernel_funcs.NoRuntimePlan):
        kernel_funcs.runtime_plan(w10, B_PID, kf.explain_args)
    with pytest.raises(kernel_funcs.NoRuntimePlan):                            # (integer) 签名:超范围不调
        kernel_funcs.runtime_plan(w10, B_PID, "integer")
    assert kernel_funcs.session_by_pid(w10, A_PID).query.startswith("SELECT count(*)")
    assert kernel_funcs.active_session_for_sql(w10, DDL_SQL).pid == int(B_PID)


# -- 正文:四个家族同一份,与语句统计同源 -------------------------------------------------

def test_sql_text_same_everywhere(w10):
    hist = [w10.run(f + ".from_history", {"sid": REPORT_SQL}) for f in ("explain", "sqltune", "sqlfetch", "sqlreview")]
    stmt = [w10.run(f + ".from_statement", {"sid": REPORT_SQL}) for f in ("explain", "sqltune", "sqlfetch", "sqlreview")]
    assert all(h == hist[0] for h in hist) and all(s == stmt[0] for s in stmt)
    query = "SELECT count(*) FROM trade.t_order WHERE create_time >= ?"
    assert hist[0] == [{"schema_name": '"$user",public', "query": query}]
    assert stmt[0] == [{"query": query, "user_name": "rpt_user"}]
    assert w10.run("sqlfetch.from_history", {"sid": "1"}) == [] == w10.run("sqlfetch.from_statement", {"sid": "1"})
    fetch = _load_skill("gaussdb-sqlfetch/scripts", "sqlfetch")
    got = fetch.sql_fetch(w10, REPORT_SQL)
    assert (got.source, got.sql, got.placeholders, got.truncated) == ("statement_history", query, 1, False)
    review = _load_skill("gaussdb-sqlreview/scripts", "sqlfetch")
    assert review.sql_fetch(w10, REPORT_SQL).sql == query


# -- 估算计划:三种格式同一棵树、两条 ANALYZE false 脚本相同、真库报错 ---------------------------

def test_explain_formats_agree(w10):
    text = _plan_lines(w10, "sqltune.plan_text")
    assert text == _plan_lines(w10, "sqltune.plan_text_analyze") == _plan_lines(w10, "explain.plan_text")
    assert text == _plan_lines(w10, "explain.plan_text_analyze")
    label, startup, total, rows, width = _root_of(text[0])
    js = plantree.parse(w10.run("sqltune.plan_json", {"sql": EXPLAIN_SQL})[0]["QUERY PLAN"])
    ym = plantree.parse(w10.run("sqltune.plan_yaml", {"sql": EXPLAIN_SQL})[0]["QUERY PLAN"])
    for root in (js, ym):
        assert (root.node_type, root.startup_cost, root.total_cost, root.plan_rows, root.plan_width) == (
            label, startup, total, rows, width)
        assert plantree.node_count(root) == sum(1 for ln in text if "->" in ln) + 1
    scan = js.children[0]
    assert (scan.node_type, scan.index_name, scan.relation) == ("Index Scan", "idx_order_cust_time", "t_order")
    assert "Index Scan Backward using idx_order_cust_time on t_order" in text[1]
    evidence = _load_skill("gaussdb-sqltune/scripts", "evidence")
    assert plantree.parse(evidence.explain_json_via_script(w10, EXPLAIN_SQL)).total_cost == total


@pytest.mark.parametrize("sql,msg", [
    ("SELECT bal FROM acct.t_acct_bal WHERE acct_no = $1", "there is no parameter $1"),
    ("SELECT a FROM nosuch_t WHERE a = 1", 'relation "nosuch_t" does not exist on dn_6001'),
    # 写了 schema 的表,报错带 schema(真库按原写法报,不去 schema;未加引号的折成小写)
    ("SELECT a FROM crm.nosuch_t WHERE a = 1", 'relation "crm.nosuch_t" does not exist on dn_6001'),
    ("SELECT o.order_id FROM trade.t_order o JOIN CRM.NoSuch_T c ON c.cust_no = o.cust_no",
     'relation "crm.nosuch_t" does not exist on dn_6001'),
    ("", "syntax error at end of input")])
def test_explain_errors_like_real_db(w10, sql, msg):
    with pytest.raises(BackendHttpError) as exc:
        w10.run("sqltune.plan_text", {"sql": sql})
    assert exc.value.status == 400
    assert str(exc.value).endswith("SQL execution failed via JDBC on instance dn_6001: ERROR:  " + msg)


def test_group_estimate_scales_per_relation(w10):
    sql = ("SELECT t.channel, t.txn_type, count(*) AS txn_cnt FROM acct.t_acct_txn t "
           "WHERE t.txn_date = '2024-01-15' GROUP BY t.channel, t.txn_type")
    label, _s, _t, rows, _w = _root_of(_plan_lines(w10, "sqltune.plan_text", sql)[0])
    assert label == "HashAggregate" and 10 <= rows <= 200


# -- 执行历史与语句统计:计划同源、指纹按脚本口径、累计只增不减 -----------------------------------

def _sig(plan):
    return hashlib.md5(re.sub(r"[0-9]", "", re.sub(r"\((cost|actual)[^)]*\)", "", plan)).encode()).hexdigest()


def test_history_plan_and_exec_history(w10):
    rows = w10.run("explain.plan_from_history", {"sid": REPORT_SQL})
    assert len(rows) == 1
    rec = rows[0]
    plan = rec["query_plan"]
    assert plan.startswith("Datanode Name: dn_6001\nAggregate  (cost=") and plan.endswith("\n\n")
    assert "Seq Scan on t_order" in plan and "'***'" in plan and "rows=1 loops=1)" in plan.splitlines()[1]
    assert rec["db_name"] == DB and rec["query"] == "SELECT count(*) FROM trade.t_order WHERE create_time >= ?"
    now = w10.run("sqltune.stat_now", {"sid": REPORT_SQL})[0]
    assert float(rec["elapsed_ms"]) == float(rec["db_time_ms"]) == float(now["total_ms"]) and now["calls"] == "1"
    hist = w10.run("sqltune.exec_history", {"sid": REPORT_SQL, "days": "7"})
    assert [(h["runs"], h["plan_sig"], h["query_plan"]) for h in hist] == [("1", _sig(plan), plan)]
    assert float(hist[0]["avg_ms"]) == float(now["avg_ms"])
    sqltrend = _load_skill("gaussdb-sqltune/scripts", "sqltrend")
    rep = sqltrend.collect(w10, REPORT_SQL, 7)
    assert rep.stats.calls == 1 and len(rep.history) == 1 and rep.changes == () and not rep.plan_note
    assert sqltrend.plan_shape(plan)[0] == "Datanode Name: dn_"


@pytest.mark.parametrize("sid", [LOAD_SQL, REPORT_SQL])
def test_statement_counters_monotonic(worlds, sid):
    now = [worlds[t].run("sqltune.stat_now", {"sid": sid})[0] for t in TIMES]
    for key in ("calls", "total_ms", "cpu_ms", "io_ms", "returned_rows"):
        assert float(now[0][key]) <= float(now[1][key])
    for w, cur in zip(worlds.values(), now):
        trend = w.run("sqltune.stat_trend", {"sid": sid, "days": "7"})
        calls = [int(r["calls"]) for r in trend]
        total = [int(r["total_us"]) for r in trend]
        assert calls == sorted(calls) and total == sorted(total) and calls[-1] <= int(cur["calls"])
        assert [int(r["snapshot_id"]) for r in trend] == sorted(int(r["snapshot_id"]) for r in trend)
        sqltrend = _load_skill("gaussdb-sqltune/scripts", "sqltrend")
        assert sqltrend.hourly(trend)[1] == ()                                 # 没有「计数器清零」
        stats = sqltrend.parse_stats([cur])
        assert stats.min_ms <= stats.avg_ms <= stats.max_ms
        assert abs(stats.avg_ms - stats.total_ms / stats.calls) <= 0.05 + 1e-9


def test_stat_now_unknown_sql_is_one_null_row(w10):
    rows = w10.run("sqltune.stat_now", {"sid": "1"})
    assert len(rows) == 1 and rows[0]["calls"] in ("", "0", None)
    assert w10.run("sqltune.exec_history", {"sid": "1", "days": "7"}) == []
    assert w10.run("sqltune.stat_trend", {"sid": "1", "days": "7"}) == []


# -- 目录行:与核心 State 同源,技能侧解析得动 ---------------------------------------------

@pytest.mark.parametrize("nbytes,want", [(540672, "0.51562500000000000000"), (47538176, "45.3359375000000000"),
                                         (8241152, "7.8593750000000000")])
def test_size_mb_numeric_scale(nbytes, want):
    assert str(cat.mb_size(nbytes)) == want


def test_catalog_rows_follow_core(w10):
    st = w10.st
    names = ["t_order", "t_account", "t_transfer"]
    tables = {r["relname"]: r for r in w10.run("sqltune.tables", {"names": PARAMS["names"]})}
    fresh = {r["relname"]: r for r in w10.run("sqltune.stats_freshness", {"names": PARAMS["names"]})}
    assert set(tables) == set(fresh) == set(names)
    for tb in cat.tables_named(st, names):
        ts = st.table_stat(tb.qualified)
        assert tables[tb.name]["size_mb"] == str(cat.mb_size(tb.total_bytes(st.t)))
        assert int(tables[tb.name]["reltuples"]) == int(round(ts.reltuples))
        assert float(tables[tb.name]["relpages"]) == float(ts.relpages)
        assert int(fresh[tb.name]["n_live_tup"]) == int(ts.n_live_tup)
        assert int(fresh[tb.name]["autoanalyze_count"]) == int(ts.autoanalyze_count)
    idx = w10.run("sqltune.indexes", {"names": PARAMS["names"]})
    pk = next(r for r in idx if r["index_name"] == "pk_t_order")
    assert (pk["indisunique"], pk["indisprimary"]) == ("1", "1") and pk["index_def"].startswith("CREATE UNIQUE INDEX")
    types = {r["attname"]: r["type_name"] for r in w10.run("sqltune.column_types", {"tables": "'t_order'",
                                                                                     "columns": "'cust_no','order_time'"})}
    assert types == {"cust_no": "character varying", "order_time": "timestamp without time zone"}


def test_catalog_rows_via_skill_evidence(w10):
    evidence = _load_skill("gaussdb-sqltune/scripts", "evidence")
    names = ["t_order", "t_account"]
    tabs = evidence.collect_tables(w10, names)
    assert {t.name for t in tabs} == set(names)
    order = next(t for t in tabs if t.name == "t_order")
    nbytes = w10.st.model.catalog.require_table("trade.t_order").total_bytes(w10.t)
    assert order.size_mb == float(cat.mb_size(nbytes))
    assert evidence.collect_indexes(w10, names)
    cols = evidence.collect_column_stats(w10, names)
    assert cols and all(0.0 <= c.null_frac <= 1.0 and c.avg_width > 0 for c in cols)
    assert len(evidence.collect_stats_freshness(w10, names)) == 2
    assert len(evidence.collect_gucs(w10)) == 15


def test_key_gucs_and_cost_constants(w10):
    rows = w10.run("sqltune.key_gucs")
    names = [r["name"] for r in rows]
    assert len(rows) == 15 and names == sorted(names) and set(names) <= set(cat.KEY_GUCS)
    by = {r["name"]: r for r in rows}
    assert by["block_size"]["setting"] == "8192" and by["effective_cache_size"]["unit"] == "8kB"
    costconst = _load_skill("gaussdb-sqltune/scripts", "costconst")
    cc = costconst.from_gucs(rows)
    assert cc.random_page_cost == float(by["random_page_cost"]["setting"]) and cc.block_size == 8192


# -- sqlreview:目录、索引扫描次数(全库口径)、按总耗时排的语句 --------------------------------

def test_index_scans_add_up_to_table(worlds):
    for w in worlds.values():
        for tb in w.st.model.catalog.tables:
            live = tb.live_indexes(w.t)
            total = sum(sqlplan_usage.index_scans(w.st, i.name, w.t) for i in live)
            want = w.st.table_stat(tb.qualified, w.t).counters["idx_scan"]
            assert total == pytest.approx(want, rel=1e-9, abs=1e-6), tb.qualified
    a, b = worlds[TIMES[0]], worlds[TIMES[1]]
    for tb in a.st.model.catalog.tables:
        for i in tb.live_indexes(a.t):
            assert sqlplan_usage.index_scans(a.st, i.name, a.t) <= sqlplan_usage.index_scans(b.st, i.name, b.t) + 1e-6


def test_review_rows_follow_core(worlds):
    scans = []
    for w in worlds.values():
        idx = w.run("sqlreview.indexes", {"schema": "trade"})
        for r in idx:
            assert int(r["scans"]) == math.floor(sqlplan_usage.index_scans(w.st, r["name"], w.t) + 1e-6)
        scans.append({r["name"]: int(r["scans"]) for r in idx})
        tabs = w.run("sqlreview.tables", {"schema": "trade"})
        assert [r["table"] for r in tabs] == sorted(r["table"] for r in tabs)
        assert next(r for r in tabs if r["table"] == "t_order")["has_pk"] == "1"
    assert all(scans[0][k] <= scans[1][k] for k in scans[0])
    objects = _load_skill("gaussdb-sqlreview/scripts", "objects")
    facts = objects.collect_facts(worlds[TIMES[0]], "trade")
    assert not facts.notes and facts.tables and facts.indexes
    assert any(f.name == "pk_t_order" and f.is_primary for f in facts.indexes)


def test_top_sql_ordered_by_total_elapse(w10):
    rows = w10.run("sqlreview.top_sql", {"limit": "10"})
    ctr = [c for c in history_stmt.counters_at(w10.st) if c.get("calls") > 0 and c.query.strip()]
    ctr.sort(key=lambda c: (-c.get("elapsed_us"), c.sql_id, c.user))
    assert [(r["unique_sql_id"], r["query"]) for r in rows] == [(str(c.sql_id), c.query) for c in ctr[:10]]
