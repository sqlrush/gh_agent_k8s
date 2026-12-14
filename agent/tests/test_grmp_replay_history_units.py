"""回放 · 历史类家族投影器(wdr / topsql / slowsql / diag 时段类)。

在 LCK-3 世界(叠统一环境)的 T+10s 与 T+100s 逐条跑:不抛异常、列与脚本定义一致、累计值单调、关键语义对;
跨脚本核对同一事实(快照差 = 各对象之和、wdr.top_sql = 快照语句差、wdr.waits = 等待走势之差、与核心 State 一致);
再把一部分结果喂给技能侧真解析器(topsql 的 delta / participant_counts、wdr 的 statement_rows / snaps、
health 的 asp_series、triage 的 compare),确认解析不失败、口径对得上。
"""
import importlib
import io
import json
import math
import pathlib
import re
import sys

import pytest

AGENT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT))

from common.grmp.registry import Registry  # noqa: E402
from common.triage import compare  # noqa: E402
from grmp_middleware.grmp_mock.replay import sqltext  # noqa: E402
from grmp_middleware.grmp_mock.replay.backend import BackendHttpError, ReplayBackend  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import history, history_inst, realtime_asp, realtime_stats, sqlplan_engine  # noqa: E402,E501
from grmp_middleware.grmp_mock.replay.projectors import diag_history  # noqa: E402
from grmp_middleware.grmp_mock.replay.projectors.wdr_common import SqlError  # noqa: E402
from grmp_middleware.grmp_mock.replay.run import FixedClock, run_one  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State, WorldModel  # noqa: E402

ROOT = AGENT.parent
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
LCK3 = ROOT / "eval" / "harbor" / "scenarios" / "LCK-3"
ANCHOR = 1_765_000_000.0
TIMES = (10.0, 100.0)
INST = "db-primary"
REG = Registry()
FORBIDDEN = re.compile(r"\b(mock|scenario|test|demo)\b|剧本|题号|故障", re.I)
REPORT_SQL = "2840416633"           # LCK-3 里那条 36 秒的报表查询(已执行完)
SCRIPTS = ("wdr.cache", "wdr.checkpoint", "wdr.db_stat", "wdr.db_summary", "wdr.file_io", "wdr.load_profile",
           "wdr.native_report", "wdr.node_name", "wdr.plan_in_window", "wdr.redo_io_live", "wdr.redo_io",
           "wdr.snapshots", "wdr.table_writes", "wdr.top_sql", "wdr.waits", "wdr.wdr_enabled", "wdr.window",
           "topsql.snap_statement", "topsql.top_sql", "slowsql.slow_sql", "diag.asp_app_series",
           "diag.sql_baseline_compare", "diag.sql_plan_drift", "diag.wdr_wait_series")
MAY_BE_EMPTY = {"diag.sql_plan_drift"}      # LCK-3 时段内没有计划跳变,空结果是对的(逻辑另有合成用例)


def _load_skill(rel_dir: str, name: str):
    """按技能目录导入模块;同名的兄弟模块(util / render …)用完即从 sys.modules 移走,不串到别的技能。"""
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
    """一个时刻的回放后端 + 便捷取数。窗口取最近三个快照(两小时),基线取前一天同一时段。"""

    def __init__(self, model, t):
        self.t = t
        self.log = io.StringIO()
        self.backend = ReplayBackend(model, FixedClock(ANCHOR, t), latency=False, log=self.log)
        self.st = State(model, INST, t, "postgres", self.backend.clock.local)
        snaps = self.st.snapshots()
        self.b, self.e = snaps[-3], snaps[-1]
        self.base_b, self.base_e = snaps[-27], snaps[-25]

    def fmt(self, t):
        return self.st.local(t).strftime("%Y-%m-%d %H:%M:%S")

    def run(self, script, params=None, inst=INST):
        return run_one(self.backend, script, dict(params or {}), inst, "coredb", REG)["data"]

    def win(self, **extra):
        return dict({"b": str(self.b.id), "e": str(self.e.id)}, **extra)

    def default_params(self, script):
        span = {"begin_time": self.fmt(self.t - 7200), "end_time": self.fmt(self.t)}
        table = {"wdr.native_report": {"begin": str(self.b.id), "end": str(self.e.id), "scope": "node", "node": "dn_6001"},
                 "wdr.window": {"begin": str(self.b.id), "end": str(self.e.id)},
                 "wdr.plan_in_window": dict(span, sid=REPORT_SQL), "wdr.snapshots": {"limit": "20"},
                 "topsql.top_sql": {"order": "total_elapse_time DESC", "limit": "50"},
                 "topsql.snap_statement": {"snap": str(self.e.id), "limit": "200"},
                 "slowsql.slow_sql": dict(span, threshold_ms="1000", limit="50"),
                 "diag.asp_app_series": {"begin_time": self.fmt(self.t - 600), "end_time": self.fmt(self.t),
                                         "datname": "", "limit": "1000"},
                 "diag.sql_baseline_compare": {"cur_b": str(self.b.id), "cur_e": str(self.e.id),
                                               "base_b": str(self.base_b.id), "base_e": str(self.base_e.id),
                                               "limit": "1000"},
                 "diag.sql_plan_drift": dict(span, limit="50"),
                 "diag.wdr_wait_series": {"begin_snap": str(self.b.id), "end_snap": str(self.e.id)}}
        params = table.get(script, self.win(top="1000"))
        declared = {d.key for d in REG.find(script).params}
        return {k: v for k, v in params.items() if k in declared}


@pytest.fixture(scope="module")
def worlds(model):
    return {t: World(model, t) for t in TIMES}


@pytest.fixture(scope="module")
def w10(worlds):
    return worlds[10.0]


def _ints(rows, key):
    return {r[key]: r for r in rows}


# -- 每条脚本:不抛异常、列一致、不出现不该有的字样 ------------------------------------------

@pytest.mark.parametrize("t", TIMES)
@pytest.mark.parametrize("script", SCRIPTS)
def test_script_runs_with_declared_columns(worlds, script, t):
    w = worlds[t]
    rows = w.run(script, w.default_params(script))
    cols = w.backend.columns_for(REG.find(script))
    assert rows or script in MAY_BE_EMPTY, "%s 在 T+%ds 回了空结果" % (script, t)
    assert all(list(r.keys()) == cols for r in rows)
    assert "%s 的投影列与脚本定义不一致" % script not in w.log.getvalue()
    text = " ".join(str(v) for r in rows for v in r.values())
    assert not FORBIDDEN.search(text)


# -- 快照与窗口 ------------------------------------------------------------------------

def test_snapshots_desc_and_window_minutes(w10):
    snaps = w10.run("wdr.snapshots", {"limit": "5"})
    ids = [int(r["snapshot_id"]) for r in snaps]
    assert len(ids) == 5 and ids == sorted(ids, reverse=True) and ids[0] - ids[-1] == 4
    assert all(r["start_ts"] <= r["end_ts"] and r["dur_min"] == "0" for r in snaps)
    win = w10.run("wdr.window", {"begin": str(w10.b.id), "end": str(w10.e.id)})[0]
    starts = {r["snapshot_id"]: r["start_ts"] for r in snaps}
    assert win["b_start"] == starts[str(w10.b.id)][:16] and win["e_start"] == starts[str(w10.e.id)][:16]
    assert win["dur"] == "120"
    assert w10.run("wdr.window", {"begin": "1", "end": str(w10.e.id)}) == []
    assert w10.run("wdr.node_name") == [{"pgxc_node_name": "dn_6001"}]
    assert w10.run("wdr.wdr_enabled") == [{"enable_wdr_snapshot": "on"}]


def test_checkpoint_and_redo_follow_core(w10):
    st, b, e = w10.st, w10.b, w10.e
    ck = w10.run("wdr.checkpoint", w10.win())[0]
    assert int(ck["checkpoints_timed"]) == int(st.bgwriter(e.t)["checkpoints_timed"] - st.bgwriter(b.t)["checkpoints_timed"]) == 8
    assert w10.run("wdr.checkpoint", {"b": "1", "e": str(e.id)}) == [{"checkpoints_timed": "0", "checkpoints_req": "0"}]
    redo = w10.run("wdr.redo_io", w10.win())[0]
    blocks = math.floor(st.im.wal.value(e.t) / 8192.0) - math.floor(st.im.wal.value(b.t) / 8192.0)
    assert abs(int(redo["blocks"]) - blocks) <= 1
    assert abs(int(redo["writes"]) - blocks / 3.5) <= 2


# -- 对象级增量:各部分之和 = 总数,与核心同源 ------------------------------------------------

def test_object_deltas_add_up(w10):
    st, b, e = w10.st, w10.b, w10.e
    n_tables = len(st.model.catalog.tables)
    db = w10.run("wdr.db_stat", w10.win())[0]
    assert w10.run("wdr.db_summary", w10.win())[0] == {k: db[k] for k in ("xact_commit", "blks_read", "blks_hit")}
    cache = w10.run("wdr.cache", w10.win(top="1000"))
    files = w10.run("wdr.file_io", w10.win(top="1000"))
    phys = sum(int(r["phys_read"]) for r in cache)
    blocks = [sum(c["heap_blks_read"] + c["idx_blks_read"] for c in (st.table_counters(tb.qualified, x.t)
                  for tb in st.model.catalog.tables)) for x in (b, e)]
    assert abs(phys - (blocks[1] - blocks[0])) <= n_tables                 # 与核心表计数器同源
    assert abs(phys - int(db["blks_read"])) <= n_tables                    # 库级 = 各表之和(只差逐表取整)
    assert abs(sum(int(r["reads"]) for r in files) - phys) <= 3 * n_tables
    assert [int(r["phys_read"]) for r in cache] == sorted((int(r["phys_read"]) for r in cache), reverse=True)
    writes = w10.run("wdr.table_writes", w10.win(top="1000"))
    heap = next(r for r in writes if r["table"] == "t_acct_txn" and r["is_toast"] == "f")
    tc = [st.table_counters("acct.t_acct_txn", x.t)["n_tup_ins"] for x in (b, e)]
    assert int(heap["ins"]) == math.floor(tc[1] + 1e-6) - math.floor(tc[0] + 1e-6) > 0
    msg = next(r for r in writes if r["table"] == "t_msg_log" and r["is_toast"] == "f")
    toast = next(r for r in writes if r["table"] == "t_msg_log" and r["is_toast"] == "t")
    assert abs(int(toast["ins"]) - (int(msg["ins"]) + int(msg["upd"])) * 0.38) <= 2   # health.toast_rows_per_insert


def test_waits_equal_wait_series_difference(w10):
    waits = {r["wait_class"]: int(r["wait_us"]) for r in w10.run("wdr.waits", w10.win(top="10"))}
    assert "STATUS" not in waits and set(waits) <= {"LOCK_EVENT", "LWLOCK_EVENT", "IO_EVENT"}
    series = w10.run("diag.wdr_wait_series", {"begin_snap": str(w10.b.id), "end_snap": str(w10.e.id)})
    points = {}
    for r in series:
        points.setdefault(r["wait_type"], {})[int(r["snapshot_id"])] = (int(r["total_wait_us"]), int(r["wait_cnt"]))
    assert set(points) == {"LOCK_EVENT", "LWLOCK_EVENT", "IO_EVENT", "STATUS"}
    for cls, by_snap in points.items():
        vals = [v for _k, v in sorted(by_snap.items())]
        assert all(b[0] <= a[0] and b[1] <= a[1] for b, a in zip(vals, vals[1:])), "%s 的累计倒退" % cls
        if cls in waits:
            assert waits[cls] == by_snap[w10.e.id][0] - by_snap[w10.b.id][0]
    agg = compare._agg_waits(series, (w10.b.id, w10.e.id))
    assert all(v is not None for v in agg.values())
    assert agg["LOCK_EVENT"] == pytest.approx(waits["LOCK_EVENT"] / 1000)


def test_wait_classes_floor_each_event_then_sum(w10):
    """快照表每个事件一行 bigint:逐事件向下取整再按类相加;wdr.waits 与 waitevent.events 按类加总逐项相等。"""
    for t in (w10.b.t, w10.e.t, w10.t):
        want = {c: [0, 0] for c in history_inst.WAIT_CLASSES}
        for ev, w in w10.st.wait_totals(t).items():
            cur = want.setdefault(realtime_stats.wait_class(ev), [0, 0])
            cur[0] += math.floor(w.count)
            cur[1] += math.floor(w.time_us)
        assert history_inst.wait_classes(w10.st, t) == {k: tuple(v) for k, v in want.items()}
    per_class = {}
    for r in w10.run("waitevent.events", w10.win(top="1000")):
        cur = per_class.setdefault(r["wait_class"], [0, 0])
        cur[0] += int(r["waits"])
        cur[1] += int(r["wait_us"])
    waits = {r["wait_class"]: [int(r["waits"]), int(r["wait_us"])] for r in w10.run("wdr.waits", w10.win(top="10"))}
    assert waits == per_class


# -- 语句:wdr.top_sql = 快照语句差 = 基线对比 = 技能解析 ---------------------------------------

def test_top_sql_pairs_with_snapshot_statements(w10):
    top = w10.run("wdr.top_sql", w10.win(top="1000"))
    snap = [_ints(w10.run("topsql.snap_statement", {"snap": str(x.id), "limit": "1000"}), "unique_sql_id")
            for x in (w10.b, w10.e)]
    measured = [r for r in top if r["window_status"] == "measured"]
    assert measured and all(r["window_status"] in ("measured", "end_only") for r in top)
    for r in measured:
        pb, pe = (json.loads(s[r["sid"]]["participant_counters"]) for s in snap)
        assert sum(x[2] for x in pe) - sum(x[2] for x in pb) == int(r["calls"])
        assert sum(x[3] for x in pe) - sum(x[3] for x in pb) == int(r["elapsed_us"])
    lp = w10.run("wdr.load_profile", w10.win())[0]
    assert int(lp["db_time_us"]) == sum(int(r["elapsed_us"]) for r in measured)
    wdr_topsql = _load_skill("gaussdb-wdr/scripts", "wdr_topsql")
    items, gaps = wdr_topsql.statement_rows(top)
    assert len(items) == len(top) and set(gaps) == {r["sid"] for r in top if r["window_status"] != "measured"}
    cmp_rows = w10.run("diag.sql_baseline_compare", w10.default_params("diag.sql_baseline_compare"))
    calls = {r["sid"]: r["calls"] for r in measured}
    assert cmp_rows and all(calls.get(r["sql_id"]) == r["cur_calls"] for r in cmp_rows)
    assert all(r["is_new_sql"] in ("0", "1", "") for r in cmp_rows)


def test_live_topsql_matches_core_and_skill_delta(w10):
    st = w10.st
    live = _ints(w10.run("topsql.top_sql", {"order": "total_elapse_time DESC", "limit": "1000"}), "unique_sql_id")
    sql = st.sql_by_id(3780251196)
    assert abs(int(live["3780251196"]["calls"]) - math.floor(st.sql_cum(sql, "calls"))) <= 1
    commit = live["1021684732"]
    assert commit["user_name"] == "" and len(json.loads(commit["participant_counters"])) > 1   # 多个账号共用
    delta = _load_skill("gaussdb-topsql/scripts", "delta")
    before = delta.from_rows("b", w10.run("topsql.snap_statement", {"snap": str(w10.e.id), "limit": "1000"}))
    after = delta.from_rows("a", list(live.values()))
    assert all(c.participants is not None for c in after.rows.values())
    res = delta.diff(before, after, w10.t - w10.e.t, by="time", limit=10)
    assert res.rows and not res.reset
    by_avg = w10.run("topsql.top_sql", {"order": "total_elapse_time/NULLIF(n_calls,0) DESC", "limit": "3"})
    assert float(by_avg[0]["avg_ms"]) >= float(by_avg[-1]["avg_ms"])
    with pytest.raises(SqlError):
        w10.run("topsql.top_sql", {"order": "no_such_col DESC", "limit": "3"})


def test_slow_sql_and_plan_in_window_agree(w10):
    span = {"begin_time": w10.fmt(w10.t - 7200), "end_time": w10.fmt(w10.t)}
    slow = _ints(w10.run("slowsql.slow_sql", {"begin_time": span["begin_time"], "threshold_ms": "1000", "limit": "50"}),
                 "unique_sql_id")
    assert all(float(r["avg_ms"]) > 1000 for r in slow.values())
    report = slow[REPORT_SQL]
    assert report["calls"] == "1" and "?" in report["query"]
    plan = w10.run("wdr.plan_in_window", dict(span, sid=REPORT_SQL))[0]
    assert plan["query_plan"].startswith("Datanode Name: dn_6001\n") and plan["query_plan"].endswith("\n\n")
    assert float(plan["db_time_ms"]) == pytest.approx(float(report["avg_ms"]), abs=0.1)
    rec = next(r for r in w10.st.statement_history(w10.t - 7200, w10.t) if r.sql_id == int(REPORT_SQL))
    assert plan["query_plan"] == sqlplan_engine.history_query_plan(w10.st, rec)     # 与 EXPLAIN 家族同源
    assert w10.run("wdr.plan_in_window", dict(span, sid="3950127716")) == []     # DDL 没有计划


# -- 单调:同一快照不随时间变;实时累计只增不减 -------------------------------------------------

def test_cumulative_monotonic_between_times(worlds):
    w1, w2 = worlds[10.0], worlds[100.0]
    snap_p = {"snap": str(w1.e.id), "limit": "1000"}
    assert w1.run("topsql.snap_statement", snap_p) == w2.run("topsql.snap_statement", snap_p)
    p = {"order": "total_elapse_time DESC", "limit": "1000"}
    a, b = (_ints(w.run("topsql.top_sql", p), "unique_sql_id") for w in (w1, w2))
    for sid, r in a.items():
        assert int(b[sid]["calls"]) >= int(r["calls"]) and float(b[sid]["total_sec"]) >= float(r["total_sec"])
    r1, r2 = (w.run("wdr.redo_io_live")[0] for w in (w1, w2))
    assert int(r2["blocks"]) > int(r1["blocks"]) and int(r2["writes"]) >= int(r1["writes"])


# -- 活跃会话走势 --------------------------------------------------------------------------

def test_asp_series_counts_and_skill_parse(w10):
    params = w10.default_params("diag.asp_app_series")
    rows = w10.run("diag.asp_app_series", params)
    asp_series = _load_skill("gaussdb-health/scripts", "asp_series")
    series = asp_series.parse(rows)
    assert series.minutes and all(0 < p <= 6 for p in series.points.values())
    a, b = w10.t - 600, w10.t
    total = sum(sum(realtime_asp.asp_counts(w10.st, t).values()) for t in w10.st.asp_times(a, b))
    assert sum(c.rows for c in series.cells) == total
    assert all(float(r["avg_active"]) == pytest.approx(int(r["sample_rows"]) / int(r["sample_points"]), abs=0.005)
               for r in rows)
    other = w10.run("diag.asp_app_series", dict(params, datname="no_such_db"))
    assert other and all(r["app_name"] == "" and r["sample_rows"] == "0" for r in other)


# -- 计划跳变的判断(合成记录)-------------------------------------------------------------

def test_plan_drift_flags_runtime_jump(w10):
    sql = w10.st.sql_by_id(3780251196)
    rec = lambda start, ms: history.StmtRecord(  # noqa: E731
        sql_id=sql.id, text=sql.text, app=sql.app, user=sql.user, db=sql.db, pid=1, client="", start=start,
        finish=start + ms / 1000.0, cpu_ms=ms * 0.5, io_ms=0.0, lock_ms=0.0, lwlock_ms=0.0, rows=20, blks_read=1,
        blks_hit=9, mem_mb=1.0, source="load")
    steady = [rec(w10.t - 600 + i, 40.0) for i in range(3)]
    assert diag_history._drift_row(w10.st, sql.id, steady) is None
    row = diag_history._drift_row(w10.st, sql.id, steady + [rec(w10.t - 100, 900.0)])
    assert row["exec_cnt"] == 4 and row["distinct_plans"] == 1 and row["max_ms"] == 900.0
    assert row["first_seen"] <= row["last_seen"]


# -- 备库、报错、原生报告、技能侧快照列表 ---------------------------------------------------------

def test_standby_reads_primary_snapshots(w10):
    sb = "db-standby1"
    assert w10.run("wdr.snapshots", {"limit": "5"}, inst=sb) == w10.run("wdr.snapshots", {"limit": "5"})
    assert w10.run("wdr.top_sql", w10.win(top="5"), inst=sb) == w10.run("wdr.top_sql", w10.win(top="5"))
    assert w10.run("wdr.redo_io_live", inst=sb) == [{"writes": "0", "blocks": "0"}]
    with pytest.raises(BackendHttpError):
        w10.run("wdr.plan_in_window", w10.default_params("wdr.plan_in_window"), inst=sb)


def test_native_report_numbers_and_errors(w10):
    html = w10.run("wdr.native_report", w10.default_params("wdr.native_report"))[0]["report_line"]
    commit = w10.run("wdr.db_stat", w10.win())[0]["xact_commit"]
    assert html.startswith("<html") and html.rstrip().endswith("</html>")
    assert ">%d<" % w10.b.id in html and ">Commit</td>" in html and ">%s</td>" % commit in html
    for bad in ({"begin": str(w10.e.id), "end": str(w10.b.id)}, {"begin": "1", "end": str(w10.e.id)},
                {"node": "dn_9999"}, {"scope": "everything"}):
        with pytest.raises(SqlError):
            w10.run("wdr.native_report", dict(w10.default_params("wdr.native_report"), **bad))


class _Runner:
    def __init__(self, world):
        self.world = world

    def run(self, name, params=None):
        return self.world.run(name, {k: str(v) for k, v in (params or {}).items()})


def test_skill_snaps_lists_and_suggests_window(w10):
    snaps = _load_skill("gaussdb-wdr/scripts", "snaps")
    text = snaps.snaps(_Runner(w10), 10)
    latest = w10.st.snapshots()[-1].id
    assert "enable_wdr_snapshot=on" in text and "--end %d" % latest in text


@pytest.mark.parametrize("raw,want", [
    ("SELECT * FROM t WHERE a = 'x''y' AND b = -1 AND c=$1 LIMIT 50", "SELECT * FROM t WHERE a = ? AND b = ? AND c=$1 LIMIT ?"),
    ("/* app */ update t set x = x-1 where id = 42", "/* app */ update t set x = x-? where id = ?"),
    ('select "col1", t1.c2 from t1 where d >= DATE \'2026-01-01\' and e = 1.5e3',
     'select "col1", t1.c2 from t1 where d >= DATE ? and e = ?'),
    ("  COMMIT ", "COMMIT"), ("CREATE DATABASE a ENCODING 'A'", "CREATE DATABASE a ENCODING 'A'")])
def test_sqltext_normalize(raw, want):
    assert sqltext.normalize(raw) == want


@pytest.mark.parametrize("raw", ["SELECT count(*) FROM trade.t_order WHERE create_time >= '2026-01-01'",
                                 "  update t set x = 1 where id = 42 ", "COMMIT", "VACUUM ANALYZE t_order"])
def test_sqltext_unique_sql_id_matches_health_formula(raw):
    from grmp_middleware.grmp_mock.replay import noise
    from grmp_middleware.grmp_mock.replay.model import health_stmt
    want = 1_000_000_000 + int(noise.unit("usql", sqltext.normalize(raw).strip()) * 3_200_000_000)
    assert sqltext.unique_sql_id(raw) == want == health_stmt.text_sql_id(raw)
    assert 1_000_000_000 <= want < 4_200_000_000


def test_minute_floor_is_one_key_per_minute_with_fractional_anchor():
    from types import SimpleNamespace
    from grmp_middleware.grmp_mock.replay.clock import SceneClock
    from grmp_middleware.grmp_mock.replay.model.history_asp import minute_floor
    for anchor in (1765158000.123456, 1765158017.987654321, 1765158033.3):
        st = SimpleNamespace(local=SceneClock(anchor, now_fn=lambda: anchor).local)
        start = minute_floor(st, 0.0)
        keys = {minute_floor(st, start + k * 10.0 + 0.37) for k in range(6)}  # 同一分钟里 6 个样本(采样带抖动)
        assert keys == {start}, keys
        assert minute_floor(st, start + 60.5) == pytest.approx(start + 60.0, abs=1e-3)   # 下一分钟是另一个键
