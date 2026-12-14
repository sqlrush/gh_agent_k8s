"""回放 · 实时类家族投影器(lockwait / emergency / perf / waitevent / diag 实时部分)。

在 LCK-3 世界(叠统一环境)的 T+10s 与 T+100s 逐条跑:不抛异常、列与脚本定义一致、累计值单调、关键语义对;
再把一部分结果喂给技能侧真解析器(lockwait 的冲突过滤与锁队列补回、histchain、lock_chain、dbtime、time_model),
确认解析不失败、口径对得上。
"""
import importlib.util
import io
import math
import pathlib
import re
import sys

import pytest

AGENT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT))

from common import histchain  # noqa: E402
from common.grmp.registry import Registry  # noqa: E402
from common.triage import lock_chain, time_model  # noqa: E402
from grmp_middleware.grmp_mock.replay.backend import ReplayBackend  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import realtime_asp as ra  # noqa: E402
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

SCRIPTS = ("lockwait.pairs", "lockwait.chain", "lockwait.root_clues", "lockwait.hist_pairs", "lockwait.hist_sessions",
           "lockwait.hist_status", "emergency.snapshot_capture", "perf.bgwriter", "perf.db_stat", "perf.instance_time",
           "perf.locks", "perf.memory", "perf.sessions", "perf.table_stat", "perf.wait_events", "perf.wait_status",
           "waitevent.events", "waitevent.instance_time", "diag.xact_rollback_risk", "diag.table_impact")


def _load_skill(rel: str, name: str):
    spec = importlib.util.spec_from_file_location(name, AGENT / "skills" / rel)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod                     # dataclass 要按模块名找到自己
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def model():
    return WorldModel.load(LCK3, BASE, ref=FixedClock(ANCHOR, 0.0).local(0))


class World:
    """一个时刻的回放后端 + 便捷取数。"""

    def __init__(self, model, t):
        self.t = t
        self.log = io.StringIO()
        self.backend = ReplayBackend(model, FixedClock(ANCHOR, t), latency=False, log=self.log)
        self.st = State(model, INST, t, "postgres", self.backend.clock.local)
        self.a = self._explicit("A")
        self.b = self._explicit("B")

    def _explicit(self, ident):
        return next((v for v in self.st.sessions if v.tags.get("id") == ident), None)

    def fmt(self, t):
        return self.st.local(t).strftime("%Y-%m-%d %H:%M:%S")

    def window(self, span=3600.0):
        return {"begin_time": self.fmt(self.t - span), "end_time": self.fmt(self.t)}

    def run(self, script, params=None):
        return run_one(self.backend, script, dict(params or {}), INST, "coredb", REG)["data"]

    def default_params(self, script):
        snaps = self.st.snapshots()
        table = {"lockwait.pairs": {"limit": "200"}, "lockwait.root_clues": {"pid": str(self.a.pid), "limit": "50"},
                 "lockwait.hist_pairs": dict(self.window(), limit="500"),
                 "lockwait.hist_sessions": dict(self.window(), limit="1000"), "lockwait.hist_status": self.window(),
                 "emergency.snapshot_capture": {"limit": "300"}, "perf.locks": {"limit": "1000"},
                 "waitevent.events": {"b": str(snaps[-2].id), "e": str(snaps[-1].id), "top": "10"},
                 "waitevent.instance_time": {"b": str(snaps[-2].id), "e": str(snaps[-1].id)},
                 "diag.xact_rollback_risk": {"pid": str(self.a.pid)},
                 "diag.table_impact": {"names": "t_order,t_account"}}
        declared = {d.key for d in REG.find(script).params}
        return {k: v for k, v in table.get(script, {"limit": "50"}).items() if k in declared}


@pytest.fixture(scope="module")
def worlds(model):
    return {t: World(model, t) for t in TIMES}


@pytest.fixture(scope="module")
def w10(worlds):
    return worlds[10.0]


# -- 每条脚本:不抛异常、列一致、不出现不该有的字样 ------------------------------------------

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


# -- 此刻的锁:pairs / chain / root_clues / emergency / perf.locks / wait_status 同一张锁图 ---------

@pytest.mark.parametrize("t", TIMES)
def test_pairs_raw_all_point_to_root_and_skill_filters(worlds, t):
    w = worlds[t]
    lw = _load_skill("gaussdb-lockwait/scripts/lockwait.py", "skill_lockwait")
    pairs = w.run("lockwait.pairs", {"limit": "200"})
    assert len(pairs) == 161
    assert {p["holder_sessionid"] for p in pairs} == {str(w.a.sessionid)}
    assert len({p["locktag"] for p in pairs}) == 1 and pairs[0]["locktag"].endswith(":0")   # 表锁,类型号 0
    assert pairs[0]["waiter_sessionid"] == str(w.b.sessionid)                                # 等得最久的排最前
    kept = lw._filter_conflicting(pairs)
    assert [p["waiter_sessionid"] for p in kept] == [str(w.b.sessionid)]
    queued = lw._queued_behind(pairs, kept)
    assert len(queued) == 160 and {q["holder_sessionid"] for q in queued} == {str(w.b.sessionid)}


@pytest.mark.parametrize("t", TIMES)
def test_chain_two_levels_and_skill_root(worlds, t):
    w = worlds[t]
    chain = w.run("lockwait.chain")
    edges = {r["sessionid"]: r["block_sessionid"] for r in chain}
    assert edges.pop(str(w.b.sessionid)) == str(w.a.sessionid)
    assert len(edges) == 160 and set(edges.values()) == {str(w.b.sessionid)}
    summary = lock_chain.analyze_lock_chain(chain, pair_rows=w.run("lockwait.pairs", {"limit": "200"}))
    assert summary.total_waiters == 161 and not summary.has_cycle
    root = summary.root_sessions[0]
    assert root["sessionid"] == str(w.a.sessionid) and root["waiters"] == 161
    assert root["state"] == "idle in transaction" and root["app_name"] == w.a.app


def test_root_clues_give_app_xact_start_and_last_statement(w10):
    rows = w10.run("lockwait.root_clues", {"pid": str(w10.a.pid), "limit": "50"})
    head, hist = rows[0], rows[1:]
    assert head["row_kind"] == "session" and head["app_name"] == w10.a.app
    assert head["ts_start"] == w10.fmt(w10.a.xact_start)
    assert hist and hist[0]["row_kind"] == "hist_sql" and hist[0]["state"] == "slow"
    assert "?" in hist[0]["detail"] and hist[0]["detail"].lower().startswith("select count(*) from trade.t_order")
    assert w10.run("lockwait.root_clues", {"pid": "1", "limit": "50"}) == []


@pytest.mark.parametrize("t", TIMES)
def test_xact_rollback_risk_counts(worlds, t):
    w = worlds[t]
    a = w.run("diag.xact_rollback_risk", {"pid": str(w.a.pid)})[0]
    assert (a["held_locks"], a["write_locks"], a["direct_waiters"]) == ("4", "1", "1")   # 表 + 两个索引 + 虚拟事务号
    b = w.run("diag.xact_rollback_risk", {"pid": str(w.b.sessionid)})[0]
    assert (b["held_locks"], b["write_locks"], b["direct_waiters"]) == ("1", "1", "160")
    assert int(a["xact_sec"]) == round(w.t - w.a.xact_start)


def test_realtime_views_share_one_lock_graph(w10):
    chain = {(r["sessionid"], r["block_sessionid"]) for r in w10.run("lockwait.chain")}
    status = {(r["sessionid"], r["block_sessionid"]) for r in w10.run("perf.wait_status", {"limit": "2000"})
              if r["block_sessionid"]}
    snap = w10.run("emergency.snapshot_capture", {"limit": "300"})
    emerg = {(r["sessionid"], r["block_sessionid"]) for r in snap if r["block_sessionid"] != "0"}
    assert chain == status == emerg
    locks = w10.run("perf.locks", {"limit": "1000"})
    waiting = [r for r in locks if r["granted"] == "0"]
    assert len(waiting) == 161 and locks[:161] == waiting                    # 未授予的排最前
    mine = [r for r in locks if r["sessionid"] == str(w10.a.sessionid)]
    assert any(r["relname"] == "t_order" and r["mode"] == "AccessShareLock" and r["granted"] == "1" for r in mine)
    sessions = {r["sessionid"]: r for r in w10.run("perf.sessions", {"limit": "1000"})}
    assert sessions[str(w10.b.sessionid)]["waiting"] == "t"
    assert sessions[str(w10.a.sessionid)]["waiting"] == "f"
    assert sessions[str(w10.a.sessionid)]["state"] == "idle in transaction"


def test_emergency_snapshot_feeds_lock_counts(w10):
    rows = w10.run("emergency.snapshot_capture", {"limit": "300"})
    active, waiting = time_model.snapshot_lock_counts(rows, 300, root=str(w10.a.sessionid))
    assert waiting == 161 and active >= 161
    assert time_model.snapshot_lock_counts(w10.run("emergency.snapshot_capture", {"limit": "50"}), 50) == (None, None)


# -- 时段回看(gs_asp)-----------------------------------------------------------------

def test_asp_counts_equal_full_enumeration(w10):
    st = w10.st
    times = st.asp_times(w10.t - 3600, w10.t)
    doc = st.model.doc
    jobs = [t for t in st.asp_times(doc.at("D0 03:25:00"), doc.at("D0 03:45:00")) if ra.extra_active(st, t)]
    assert jobs                                     # 03:30 库内作业窗口(SESSION_SOURCES 补的会话)确实覆盖到
    for t in times[::37] + times[-5:] + jobs:
        full = {}
        for v in st.active_sessions_at(t):
            if v.kind != "background":
                full[v.app] = full.get(v.app, 0) + 1
        assert ra.asp_counts(st, t) == full


def test_asp_lock_graph_from_core_keeps_idle_holder(w10):
    """时段回看用核心 st.lock_graph_at:事务内空闲的 A 不进样本,但仍在锁图里挡住 B;每个等锁样本行都有阻塞者。"""
    st = w10.st
    times = [t for t in st.asp_times(w10.t - 3600, w10.t) if ra.has_waiters(st, t)]
    assert times
    for t in times[::9] + times[-2:]:
        rows = ra.pair_rows_at(st, t)
        edges = {(r.view.key, r.blocker.key) for r in rows}
        assert (w10.b.key, w10.a.key) in edges
        assert all(r.view.active and r.view.kind != "background" for r in rows)       # 只采活跃的前台会话
        assert len(rows) == len({r.view.key for r in rows})                              # 一个等待者一行
        assert sum(ra.asp_counts(st, t).values()) >= len(rows)                           # 等锁行是样本行的一部分


def test_hist_status_samples_match_window(w10):
    rows = w10.run("lockwait.hist_status", w10.window())
    status = histchain.parse_status(rows)
    times = w10.st.asp_times(w10.t - 3600, w10.t)
    assert status.enabled is True and status.step_s == 10.0 and status.flush_mode == "table"
    assert status.samples == ra.asp_total(w10.st, times) > 0
    assert status.table_first < status.table_last <= status.db_now


def test_hist_pairs_chain_back_to_root(w10):
    win = w10.window()
    pairs = histchain.parse_pairs(w10.run("lockwait.hist_pairs", dict(win, limit="500")))
    status = histchain.parse_status(w10.run("lockwait.hist_status", win))
    assert any(p.waiter == w10.b.sessionid and p.holder == w10.a.sessionid for p in pairs)
    assert all(p.samples > 0 and p.first <= p.last for p in pairs)
    chains = histchain.build_chains(pairs, status.step_s)
    longest = chains[0]
    assert longest.path[-2:] == (w10.b.sessionid, w10.a.sessionid) and len(longest.path) == 3
    assert all(c.path[-2:] == (w10.b.sessionid, w10.a.sessionid) for c in chains)       # 每条链都经 B 到根 A
    assert set(histchain.blocked_by_root(chains)) == {w10.a.sessionid}


def test_hist_sessions_last_sample_only(w10):
    win = w10.window()
    sessions = histchain.parse_sessions(w10.run("lockwait.hist_sessions", dict(win, limit="1000")))
    ids = [s.sessionid for s in sessions]
    assert len(ids) == len(set(ids)) and ids == sorted(ids)
    by = {s.sessionid: s for s in sessions}
    b = by[w10.b.sessionid]
    assert b.last_event == "relation" and b.state == "active"
    a = by.get(w10.a.sessionid)                     # 根会话只在执行那条查询时被采到(事务内空闲不进样本)
    assert a is not None and a.state == "active" and 0 < a.samples <= 4


# -- 累计值:单调、窗口 = 两个累计之差 -----------------------------------------------------------

def _by(rows, key):
    return {r[key]: r for r in rows}


def test_perf_counters_monotonic(worlds):
    early, late = worlds[10.0], worlds[100.0]
    b0, b1 = early.run("perf.bgwriter")[0], late.run("perf.bgwriter")[0]
    for k in ("checkpoints_timed", "checkpoints_req", "buffers_checkpoint", "buffers_clean", "buffers_backend",
              "buffers_alloc"):
        assert int(b1[k]) >= int(b0[k])
    d0, d1 = _by(early.run("perf.db_stat"), "datname"), _by(late.run("perf.db_stat"), "datname")
    for db, row in d0.items():
        for k in ("xact_commit", "xact_rollback", "blks_read", "blks_hit", "tup_returned", "tup_fetched"):
            assert int(d1[db][k]) >= int(row[k])
    t0, t1 = _by(early.run("perf.instance_time"), "stat_name"), _by(late.run("perf.instance_time"), "stat_name")
    assert len(t0) == 10 and all(int(t1[k]["value"]) >= int(v["value"]) for k, v in t0.items())
    e0, e1 = _by(early.run("perf.wait_events", {"limit": "500"}), "event"), \
        _by(late.run("perf.wait_events", {"limit": "500"}), "event")
    for ev, row in e0.items():
        assert int(e1[ev]["wait"]) >= int(row["wait"]) and int(e1[ev]["total_wait_time"]) >= int(row["total_wait_time"])


def test_instance_time_floors_like_snapshots(w10):
    """perf.instance_time 与快照表同口径:逐项向下取整。"""
    rows = {r["stat_name"]: int(r["value"]) for r in w10.run("perf.instance_time")}
    assert rows == {k: math.floor(v) for k, v in w10.st.time_model().items()}


def test_waitevent_window_is_snapshot_difference(worlds):
    w = worlds[10.0]
    dbtime = _load_skill("gaussdb-waitevent/scripts/dbtime.py", "skill_dbtime")
    snaps = w.st.snapshots()
    b, e = snaps[-2], snaps[-1]
    params = {"b": str(b.id), "e": str(e.id)}
    rows = w.run("waitevent.instance_time", params)
    cum = lambda t: {k: math.floor(v) for k, v in w.st.time_model(t).items()}
    c0, c1 = cum(b.t), cum(e.t)
    assert {r["stat_name"]: int(r["delta_us"]) for r in rows} == {k: c1[k] - c0[k] for k in c1}
    bd = dbtime.breakdown(rows)
    assert not bd.restarted and bd.db_time_us > 0
    events = w.run("waitevent.events", dict(params, top="50"))
    assert events and all(r["wait_class"] not in ("STATUS", "NONE") and int(r["wait_us"]) > 0 for r in events)
    assert [int(r["wait_us"]) for r in events] == sorted((int(r["wait_us"]) for r in events), reverse=True)
    assert worlds[100.0].run("waitevent.events", dict(params, top="50")) == events     # 快照落定后不再变
    assert w.run("waitevent.instance_time", {"b": "999999", "e": str(e.id)}) == []


# -- 表:diag.table_impact 与 perf.table_stat 同源 --------------------------------------------

def test_table_impact_matches_table_stat(w10):
    impact = _by(w10.run("diag.table_impact", {"names": "t_order,t_account"}), "table_name")
    stat = _by(w10.run("perf.table_stat", {"limit": "100"}), "tbl")
    order = impact["t_order"]
    assert order["schema_name"] == "trade" and order["n_dead_tup"] == stat["trade.t_order"]["n_dead_tup"]
    assert order["n_live_tup"] == stat["trade.t_order"]["n_live_tup"]
    assert int(order["total_bytes"]) >= int(order["heap_bytes"]) + int(order["idx_bytes"])
    assert int(order["index_cnt"]) == 2 and order["reloptions"].startswith("orientation=row")
    assert w10.run("diag.table_impact", {"names": " t_order"}) == []           # 不去空格、精确匹配


# -- 行锁世界(tuple + transactionid,LCK-1/2/4/5 那一类):锁标签、配对、阻塞边都能表达 ------------------

ROW_WORLD = """
question_clock: "10:00:00"
sessions:
  - id: X
    app: trade-svc
    user: trade_user
    client: 10.31.12.21
    backend_start: T-1h
    xact: {begin: T-300s}
    xid: 9874300001
    steps:
      - {at: T-300s, sql: 3418865390, end: T-299.9s}
    locks:
      - {relation: acct.t_account, mode: RowExclusiveLock, at: T-300s}
  - id: Y
    app: trade-svc
    user: trade_user
    client: 10.31.12.22
    backend_start: T-1h
    xact: {begin: T-200s}
    xid: 9874300002
    steps:
      - {at: T-200s, sql: 3418865390, wait: {lock: {xid_of: "explicit:X", mode: ShareLock}}}
    locks:
      - {relation: acct.t_account, mode: RowExclusiveLock, at: T-200s}
      - {tuple: acct.t_account, row: "(4021,7)", mode: ExclusiveLock, at: T-200s}
  - id: Z
    app: trade-svc
    user: trade_user
    client: 10.31.12.23
    backend_start: T-1h
    xact: {begin: T-100s}
    steps:
      - {at: T-100s, sql: 3418865390, wait: {lock: {tuple: acct.t_account, row: "(4021,7)", mode: ExclusiveLock}}}
    locks:
      - {relation: acct.t_account, mode: RowExclusiveLock, at: T-100s}
"""


@pytest.fixture(scope="module")
def row_world(tmp_path_factory):
    d = tmp_path_factory.mktemp("rowlock")
    (d / "world.yaml").write_text(ROW_WORLD, encoding="utf-8")
    return World(WorldModel.load(d, BASE, ref=FixedClock(ANCHOR, 0.0).local(0)), 10.0)


def test_row_lock_world_tags_pairs_and_chain(row_world):
    w = row_world
    x, y, z = (w._explicit(i) for i in ("X", "Y", "Z"))
    pairs = w.run("lockwait.pairs", {"limit": "200"})
    by_type = {p["locktype"]: p for p in pairs}
    assert by_type["transactionid"]["waiter_sessionid"] == str(y.sessionid)
    assert by_type["transactionid"]["holder_sessionid"] == str(x.sessionid)
    assert by_type["transactionid"]["locktag"].endswith(":6")
    assert by_type["tuple"]["waiter_sessionid"] == str(z.sessionid)
    assert by_type["tuple"]["holder_sessionid"] == str(y.sessionid)
    tag = by_type["tuple"]["locktag"].split(":")
    assert tag[-1] == "5" and int(tag[2], 16) == 4021 and int(tag[3], 16) == 7
    edges = {(r["sessionid"], r["block_sessionid"]) for r in w.run("lockwait.chain")}
    assert edges == {(str(y.sessionid), str(x.sessionid)), (str(z.sessionid), str(y.sessionid))}
    risk = w.run("diag.xact_rollback_risk", {"pid": str(x.pid)})[0]
    assert risk["direct_waiters"] == "1" and int(risk["write_locks"]) >= 3       # 表 + 索引 + 事务号 + 虚拟事务号
    assert risk["state"] == "idle in transaction" and risk["query_sample"].startswith("UPDATE acct.t_account")


# -- 内存:perf.memory 与 gs_total_memory_detail 同一本账(model/memvac_mem.py,04-MEM 口径) -------------------

def test_perf_memory_follows_memory_ledger(worlds):
    for w in worlds.values():
        mem = {r["memorytype"]: int(r["memorymbytes"]) for r in w.run("perf.memory", {"limit": "100"})}
        assert len(mem) == 24
        assert mem["process_used_memory"] == mem["dynamic_used_memory"] + mem["shared_used_memory"] + mem["other_used_memory"]
        assert mem["dynamic_peak_memory"] >= mem["dynamic_used_memory"] >= mem["dynamic_used_shrctx"]
    early, late = (worlds[t] for t in TIMES)
    peak = lambda w: next(int(r["memorymbytes"]) for r in w.run("perf.memory", {"limit": "100"})
                          if r["memorytype"] == "dynamic_peak_memory")
    assert peak(late) >= peak(early)                                                  # 峰值单调不减


# -- gs_asp 行数 × 落表间隔 ≈ DB time(每个样本行数 = 那一刻的活跃会话数)-----------------------------------

def test_asp_rows_times_step_match_db_time(tmp_path):
    (tmp_path / "world.yaml").write_text("question_clock: '10:00:00'\n", encoding="utf-8")
    model = WorldModel.load(tmp_path, BASE, ref=FixedClock(ANCHOR, 0.0).local(0))
    st = State(model, INST, 0.0, "coredb", FixedClock(ANCHOR, 0.0).local)
    step = st.retention.asp_interval
    for a, b in ((-7200.0, -3600.0), (-14 * 3600.0, -13 * 3600.0)):
        rows = ra.asp_total(st, st.asp_times(a, b))
        db_s = (st.time_model(b)["DB_TIME"] - st.time_model(a)["DB_TIME"]) / 1e6
        assert rows * step == pytest.approx(db_s, rel=0.05)
