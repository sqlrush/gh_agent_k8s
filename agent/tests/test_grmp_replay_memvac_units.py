"""回放后端 · memanalyze 与 vacuum 家族 24 条投影器:在 LCK-3(叠 _base)的 T+10s / T+100s 跑每一条,核对列、
内存账(进程 = 动态 + 共享 + 其他、动态 = 共享上下文 + 会话之和、上下文分项之和 = 会话内存)、累计单调、
xmin 与会话事务开始时刻一致、冻结年龄表级 / 库级同口径、autovacuum worker 处处可见;再把结果喂给
gaussdb-memanalyze 与 gaussdb-vacuum 的真实解析与判定(经 stale.Guard 核白名单对齐)。
另造一个世界(tmp 目录,叠 _base)走资源监控实时 / 历史 / 算子、两阶段事务、复制槽、防回卷 worker 这几条分支。"""
import contextlib
import datetime as _dt
import importlib
import pathlib
import sys

import pytest

_AGENT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_AGENT))

from common.grmp import routing, stale  # noqa: E402
from common.grmp.errors import QueryError  # noqa: E402
from common.grmp.params import to_param_value  # noqa: E402
from common.grmp.registry import Registry  # noqa: E402
from common.grmp.settings import Settings  # noqa: E402
from grmp_middleware.grmp_mock.replay import timespec  # noqa: E402
from grmp_middleware.grmp_mock.replay.backend import BackendHttpError  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import env_tablestats, memvac_autovac, memvac_ctx, memvac_mem  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import memvac_wlm, memvac_xid  # noqa: E402
from grmp_middleware.grmp_mock.replay.projectors import load_all  # noqa: E402
from grmp_middleware.grmp_mock.replay.run import make_backend, run_one  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State  # noqa: E402

ROOT = _AGENT.parent
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
LCK3 = ROOT / "eval" / "harbor" / "scenarios" / "LCK-3"
ANCHOR = 1764900000.0
MB = 1024 * 1024
A_PID = 140213876543232                       # LCK-3 的 A:09:20:05.31 开事务的报表会话
SCHEMAS = "'pg_catalog', 'public', 'dbe_perf'"
PARAMS = {
    "memanalyze.activity": {}, "memanalyze.gucs": {}, "memanalyze.instance": {},
    "memanalyze.cols_bare": {"relname": "gs_session_memory_detail", "schemas": SCHEMAS},
    "memanalyze.cols_qualified": {"schema": "dbe_perf", "relname": "session_memory"},
    "memanalyze.context": {"limit": "50"}, "memanalyze.session_ctx_top": {"per_session": "10", "limit": "50"},
    "memanalyze.session": {"limit": "50"}, "memanalyze.sql_mem_history": {"limit": "50"},
    "memanalyze.sql_sort_hash": {"limit": "50"}, "memanalyze.wlm_operator_hist": {"limit": "50"},
    "memanalyze.wlm_operator": {"limit": "50"}, "memanalyze.wlm_sql_hist": {"limit": "50"},
    "memanalyze.wlm_sql": {"limit": "50"}, "vacuum.autovac_settings": {}, "vacuum.autovac_workers": {},
    "vacuum.bloat_estimate": {"limit": "50"}, "vacuum.dead_tuples": {"limit": "50"}, "vacuum.freeze_age": {},
    "vacuum.kernel_info": {}, "vacuum.oldest_xmin": {}, "vacuum.table_freeze_age": {"limit": "500"},
    "vacuum.xid_lag": {}, "vacuum.xmin_holder": {"limit": "1000"},
}
NAMES = sorted(PARAMS)
BANNED = ("mock", "scenario", "剧本", "题号", "故障", "demo", "test")
REG = Registry()
PROJ = load_all()


def _backend(world: pathlib.Path):
    return make_backend(world, BASE, 0.0, anchor=ANCHOR)


def _at(be, spec: str):
    be.clock._at = timespec.at(spec, be.model.doc.question_clock)  # noqa: SLF001 —— 同 run.py:载入后才知道题面钟点
    return be


def _db(name: str) -> str:
    return "coredb" if REG.find(name).database_type == routing.APPBUSINESS else "postgres"


def _state(be, name: str, inst: str = "db-primary") -> State:
    return State(be.model, inst, be.clock.now(), _db(name), be.clock.local, "")


def raw(be, name: str, inst: str = "db-primary", **over):
    """投影器原样的行(Python 值)。"""
    return PROJ[name](_state(be, name, inst), {**PARAMS[name], **over})


def wire(be, name: str, inst: str = "db-primary", **over):
    """经回放后端渲染后的行(与 GRMP 取回的一样,全是文字)。"""
    return run_one(be, name, {**PARAMS[name], **over}, inst, "coredb", REG)["data"]


@pytest.fixture(scope="module")
def lck3():
    return _backend(LCK3)


# -- 每一条都能跑、列对得上、没有不该出现的字样 -------------------------------------------------

@pytest.mark.parametrize("at", ["T+10s", "T+100s"])
@pytest.mark.parametrize("name", NAMES)
def test_every_script_runs_and_columns_match(lck3, at, name):
    be = _at(lck3, at)
    rows = wire(be, name)
    cols = be.columns_for(REG.find(name))
    assert cols, name
    for r in rows:
        assert list(r) == cols, name
    for r in raw(be, name):
        assert set(r) == set(cols), name
    text = repr(rows).lower()
    assert not any(w in text for w in BANNED), name


@pytest.mark.parametrize("name", [n for n in NAMES if n != "memanalyze.sql_mem_history"])
def test_every_script_runs_on_standby(lck3, name):
    rows = wire(_at(lck3, "T+10s"), name, "db-standby1")
    if name == "vacuum.autovac_workers":
        assert rows == []                                   # 备库不跑 autovacuum


def test_never_empty_where_rows_are_expected(lck3):
    be = _at(lck3, "T+10s")
    for name in ("memanalyze.activity", "memanalyze.cols_bare", "memanalyze.cols_qualified", "memanalyze.context",
                 "memanalyze.gucs", "memanalyze.instance", "memanalyze.session_ctx_top", "memanalyze.session",
                 "memanalyze.sql_mem_history", "memanalyze.sql_sort_hash", "vacuum.autovac_settings",
                 "vacuum.bloat_estimate", "vacuum.dead_tuples", "vacuum.freeze_age", "vacuum.kernel_info",
                 "vacuum.oldest_xmin", "vacuum.table_freeze_age", "vacuum.xid_lag", "vacuum.xmin_holder"):
        assert raw(be, name), name
    assert len(raw(be, "memanalyze.gucs")) == 15 and len(raw(be, "vacuum.autovac_settings")) == 17
    assert len(raw(be, "memanalyze.instance")) == 24


# -- 内存账 ------------------------------------------------------------------------------

def _mem(rows) -> dict:
    return {r["memorytype"]: r["memorymbytes"] for r in rows}


def test_instance_ledger_sums_and_peak_monotonic(lck3):
    be = _at(lck3, "T+10s")
    st = _state(be, "memanalyze.instance")
    a = _mem(raw(be, "memanalyze.instance"))
    sessions = sum(v.mem_mb for v in st.sessions)
    assert a["dynamic_used_memory"] == round(st.im.mem("shared_ctx_mb", 0) + sessions)
    assert a["process_used_memory"] == a["dynamic_used_memory"] + a["shared_used_memory"] + a["other_used_memory"]
    assert a["dynamic_used_memory"] <= a["dynamic_peak_memory"] <= a["max_dynamic_memory"]
    assert a["dynamic_used_shrctx"] <= a["dynamic_peak_shrctx"] <= a["dynamic_peak_memory"]
    b = _mem(raw(_at(lck3, "T+100s"), "memanalyze.instance"))
    assert b["dynamic_peak_memory"] >= a["dynamic_peak_memory"]
    assert b["process_used_memory"] == b["dynamic_used_memory"] + b["shared_used_memory"] + b["other_used_memory"]


def test_session_rows_follow_session_views(lck3):
    be = _at(lck3, "T+10s")
    st = _state(be, "memanalyze.session")
    by_pid = {v.pid: v for v in st.sessions}
    rows = raw(be, "memanalyze.session", limit="5000")
    assert len(rows) == len(st.sessions)
    for r in rows:
        stamp, pid = r["sessid"].split(".")
        v = by_pid[int(pid)]
        assert int(stamp) == int(memvac_mem.epoch(st, v.backend_start))   # 会话建立时刻的 epoch 秒
        assert r["used_mem"] == round(v.mem_mb)
        assert r["init_mem"] <= r["used_mem"] <= r["peak_mem"]
    peaks = {r["sessid"]: r["peak_mem"] for r in rows}
    later = {r["sessid"]: r["peak_mem"] for r in raw(_at(lck3, "T+100s"), "memanalyze.session", limit="5000")}
    for sid, peak in peaks.items():
        if sid in later:
            assert later[sid] >= peak, sid


def test_contexts_add_up_to_session_memory(lck3):
    be = _at(lck3, "T+10s")
    st = _state(be, "memanalyze.context")
    mems = memvac_mem.session_mems(st)
    for m in mems[::7]:
        full = memvac_ctx.session_contexts(st, m, expand=True)
        flat = memvac_ctx.session_contexts(st, m, expand=False)
        assert sum(c.total for c in full) == sum(c.total for c in flat) == m.total_bytes
        assert sum(c.free for c in full) == sum(c.free for c in flat)
    totals = raw(be, "memanalyze.context", limit="1000")
    assert sum(r["totalsize"] for r in totals) == sum(m.total_bytes for m in mems)
    small = next(r for r in totals if r["contextname"] == "TempSmallContextGroup")
    assert small["usedsize"] < small["totalsize"] / 500                    # usedsize 记的是小上下文个数


def test_session_ctx_top_order_and_totals(lck3):
    be = _at(lck3, "T+10s")
    rows = raw(be, "memanalyze.session_ctx_top", per_session="3", limit="60")
    assert len(rows) == 60
    used = {r["sessid"]: r["used_mem"] for r in raw(be, "memanalyze.session", limit="5000")}
    seen, last_total = {}, None
    for r in rows:
        seen[r["sessid"]] = seen.get(r["sessid"], 0) + 1
        assert seen[r["sessid"]] <= 3
        assert last_total is None or r["sess_total"] <= last_total
        last_total = r["sess_total"]
        assert round(r["sess_total"] / MB) == used[r["sessid"]]


def test_activity_is_pg_stat_activity_of_all_sessions(lck3):
    be = _at(lck3, "T+10s")
    st = _state(be, "memanalyze.activity")
    rows = raw(be, "memanalyze.activity")
    assert {r["pid"] for r in rows} == {v.pid for v in st.sessions}
    a = next(r for r in rows if r["pid"] == A_PID)
    assert a["state"] == "idle in transaction" and a["unique_sql_id"] == 2840416633


# -- 语句内存 ------------------------------------------------------------------------------

def test_sort_hash_cumulative_and_statement_history(lck3):
    a = {r["unique_sql_id"]: r for r in raw(_at(lck3, "T+10s"), "memanalyze.sql_sort_hash", limit="1000")}
    b = {r["unique_sql_id"]: r for r in raw(_at(lck3, "T+100s"), "memanalyze.sql_sort_hash", limit="1000")}
    rpt = a["2731198806"]
    assert rpt["hash_mem_used"] == round(6144 * rpt["n_calls"]) and rpt["sort_spill_size"] == 0
    for k, r in a.items():
        for c in ("n_calls", "sort_count", "sort_mem_used", "hash_count", "hash_mem_used"):
            assert b[k][c] >= r[c], (k, c)
    hist = raw(_at(lck3, "T+10s"), "memanalyze.sql_mem_history")
    assert any(r["queryid"] == 2840416633 and 35000 < r["duration_ms"] < 36500 for r in hist)  # A 09:20:05–09:20:41
    assert all(r["used_memory"] > 0 for r in hist)


def test_wlm_views_follow_activity(lck3):
    be = _at(lck3, "T+10s")
    st = _state(be, "memanalyze.wlm_sql")
    live = raw(be, "memanalyze.wlm_sql")
    busy = {v.pid for v in st.sessions if v.active and v.kind not in ("background", "self") and v.sql_id
            and memvac_wlm.cost_of(st, v.sql_id, v.query_start) >= 100000}
    assert {r["queryid"] for r in live} == {memvac_wlm.queryid(st, v.pid, v.query_start)
                                            for v in st.sessions if v.pid in busy}
    assert not any(r["query"].startswith(("UPDATE trade.t_order", "SELECT order_id")) for r in live)  # 业务短语句不够代价
    for r in raw(be, "memanalyze.wlm_sql_hist"):
        assert r["duration"] >= 60000 and r["start_time"] >= st.local(st.t - 180 - r["duration"] / 1000.0)
    assert raw(be, "memanalyze.wlm_operator") == []                       # resource_track_level = query


# -- vacuum:xmin 与会话一致 ---------------------------------------------------------------

def test_oldest_xmin_is_session_a(lck3):
    be = _at(lck3, "T+10s")
    st = _state(be, "vacuum.xmin_holder")
    holders = raw(be, "vacuum.xmin_holder")
    first = holders[0]
    assert first["pid"] == str(A_PID) and first["is_oldest"] is True and first["background"] is False
    assert first["xact_age_s"] == pytest.approx(2404.69, abs=0.01)
    lag = raw(be, "vacuum.xid_lag")[0]
    assert lag["oldest_xmin"] == first["xmin"]
    a = st.session_by_pid(A_PID)
    assert int(first["xmin"]) == memvac_xid.xmin_at(st, a.xact_start)
    assert int(lag["next_xid"]) > int(lag["oldest_xmin"])
    assert sum(1 for h in holders if h["is_oldest"]) == 1
    xmins = [int(h["xmin"]) for h in holders]
    assert xmins == sorted(xmins)
    kern = {r["name"]: r["value"] for r in raw(be, "vacuum.kernel_info")}
    assert kern["oldest_xmin"] == lag["oldest_xmin"] and kern["next_xid"] == lag["next_xid"]
    ox = raw(be, "vacuum.oldest_xmin")
    assert ox[0]["source"] == "long_xact" and ox[0]["identifier"] == str(A_PID)
    assert ox[0]["xmin_age_s"] == pytest.approx(first["xact_age_s"])


def test_next_xid_advances_at_counter_rate(lck3):
    a = raw(_at(lck3, "T+10s"), "vacuum.xid_lag")[0]
    b = raw(_at(lck3, "T+100s"), "vacuum.xid_lag")[0]
    grown = int(b["next_xid"]) - int(a["next_xid"])
    assert 0.85 * 1830 * 90 < grown < 1.15 * 1830 * 90
    assert a["oldest_xmin"] == b["oldest_xmin"]                         # A 还没结束,水位不动


# -- vacuum:表统计与冻结年龄 -----------------------------------------------------------------

def test_dead_tuples_match_table_stat(lck3):
    be = _at(lck3, "T+10s")
    st = _state(be, "vacuum.dead_tuples")
    rows = raw(be, "vacuum.dead_tuples")
    assert [r["n_dead_tup"] for r in rows] == sorted((r["n_dead_tup"] for r in rows), reverse=True)
    for r in rows:
        table = st.model.catalog.table("%s.%s" % (r["schema"], r["table"]))
        s = st.table_stat(table.qualified)
        assert (r["n_live_tup"], r["n_dead_tup"], r["autovacuum_count"]) == (s.n_live_tup, s.n_dead_tup,
                                                                             s.autovacuum_count)
        assert r["reloptions"] == env_tablestats.reloptions(table) and r["autovac_enabled"] == 1
        if s.last_autovacuum is not None:
            assert r["last_autovacuum_age_s"] == pytest.approx(st.t - s.last_autovacuum)
    acct = next(r for r in rows if r["table"] == "t_account")
    assert acct["last_autovacuum_age_s"] == pytest.approx(9670.0)      # T-2h41m,此刻 T+10s


def test_freeze_ages_consistent_and_growing(lck3):
    be = _at(lck3, "T+10s")
    tf = raw(be, "vacuum.table_freeze_age")
    dbs = {r["datname"]: r["freeze_age"] for r in raw(be, "vacuum.freeze_age")}
    assert set(dbs) == {"postgres", "coredb", "template1"}               # template0 不允许连接
    assert dbs["coredb"] == max(r["freeze_age"] for r in tf)
    assert all(age < 0.6 * 4_000_000_000 for age in dbs.values())       # 统一环境:都在 60% 以下
    assert {r["schema_name"] for r in tf} >= {"pg_catalog", "acct", "trade"}
    later = {(r["schema_name"], r["table_name"]): r["freeze_age"] for r in raw(_at(lck3, "T+100s"),
                                                                            "vacuum.table_freeze_age")}
    for r in tf:
        assert later[(r["schema_name"], r["table_name"])] > r["freeze_age"]


def test_bloat_inputs_normal(lck3):
    rows = wire(_at(lck3, "T+10s"), "vacuum.bloat_estimate")
    with _skill("gaussdb-vacuum"):
        bloat = importlib.import_module("bloat")
        ests = [bloat.estimate(r) for r in rows]
        assert all(e.pct is not None and 0 <= e.pct < bloat.BLOAT_PCT_NOTICE for e in ests), ests
        assert bloat.judge(rows) == []


# -- autovacuum worker ----------------------------------------------------------------------

def _sweep_time(be) -> float:
    t = -3600.0
    while t < 0:
        if memvac_autovac.runs_at(be.model, "db-primary", t):
            return t
        t += 2.0
    raise AssertionError("一小时内没有 worker")


def test_autovac_worker_visible_everywhere(lck3):
    be = lck3
    t = _sweep_time(be)
    be.clock._at = t  # noqa: SLF001
    run = memvac_autovac.runs_at(be.model, "db-primary", t)[0]
    workers = raw(be, "vacuum.autovac_workers")
    assert [w["query"] for w in workers] == [run.query] and workers[0]["xact_age_s"] == pytest.approx(t - run.start)
    st = _state(be, "vacuum.autovac_workers")
    v = st.session_by_pid(workers[0]["pid"])
    assert v.app == "AutoVacWorker" and v.client_port < 0
    assert any(r.session.pid == v.pid and r.lock.mode == "ShareUpdateExclusiveLock" for r in st.locks._rows)  # noqa: SLF001
    act = [r for r in raw(be, "memanalyze.activity") if r["application_name"] == "AutoVacWorker"]
    assert [r["pid"] for r in act] == [v.pid]
    holder = next(h for h in raw(be, "vacuum.xmin_holder") if h["pid"] == str(v.pid))
    assert holder["background"] is True
    assert holder["is_oldest"] is False          # worker 的快照 xmin 只看事务号,A 这种只读长事务不会把它拉老
    assert not any(r["identifier"] == str(v.pid) for r in raw(be, "vacuum.oldest_xmin"))   # client_port 为空
    assert any(m.sesstype == "AutoVacWorker" for m in memvac_mem.session_mems(st))


def test_autovac_worker_extrapolated_daily_before_first_listed(lck3):
    """acct.t_account 只列了 T-2h41m 一次清理(T-2h40m 收集):前一天同一钟点也有一轮,与 tablestats.event_at 一致。"""
    be = lck3
    e = -(2 * 3600 + 41 * 60) - 86400.0
    seen = {}
    for t in (e - 1.0, e + 30.0, e + 61.0):
        be.clock._at = t  # noqa: SLF001
        seen[t] = [w["query"] for w in raw(be, "vacuum.autovac_workers") if "acct.t_account" in w["query"]]
        st = _state(be, "vacuum.dead_tuples")
        last = st.table_stat("acct.t_account").last_autovacuum
        assert last == (e if t > e else e - 86400.0)
    assert seen[e - 1.0] == seen[e + 30.0] == ["autovacuum: VACUUM ANALYZE acct.t_account"]
    assert seen[e + 61.0] == []                                          # 收集做完(T-2h40m 前一天)就退出
    run = next(r for r in memvac_autovac.runs_at(be.model, "db-primary", e - 1.0) if r.table == "acct.t_account")
    assert run.end == e + 60.0 and run.start < e - 600.0                 # 30GB 表本体 + 索引按 24MB/s 扫


# -- 真实技能吃一遍 --------------------------------------------------------------------------

_SKILL_MODS = {}


@contextlib.contextmanager
def _skill(subdir: str):
    """临时把某个技能的 scripts 放到最前、换上它自己的同名模块(各技能都有 thresholds / render / util)。"""
    path = _AGENT / "skills" / subdir / "scripts"
    names = {p.stem for p in path.glob("*.py")}
    saved = {n: sys.modules.pop(n) for n in list(sys.modules) if n in names}
    sys.modules.update(_SKILL_MODS.get(subdir, {}))
    sys.path.insert(0, str(path))
    try:
        yield
    finally:
        sys.path.remove(str(path))
        _SKILL_MODS[subdir] = {n: sys.modules.pop(n) for n in list(sys.modules) if n in names}
        sys.modules.update(saved)


class _Runner:
    """回放后端 → skill 的取数器形状(run(脚本, 参数) → 行;HTTP 报错 → QueryError)。"""

    def __init__(self, be, inst: str = "db-primary"):
        self.be, self.inst = be, inst

    def run(self, script, values=None):
        rec = REG.find(script)
        vals = {k: to_param_value(v) for k, v in (values or {}).items()}
        if rec.database_type == routing.APPBUSINESS and routing.PARAM not in vals:
            vals[routing.PARAM] = "coredb"
        try:
            return self.be.execute(rec, vals, self.inst, Settings())["data"]
        except BackendHttpError as exc:
            raise QueryError(str(exc)) from exc


def test_memanalyze_skill_on_lck3(lck3):
    guard = stale.Guard(_Runner(_at(lck3, "T+10s")))
    with _skill("gaussdb-memanalyze"):
        mem = importlib.import_module("memanalyze")
        snap = mem.run_snapshot(guard, "db-primary", 10)
        hist = mem.run_history(guard, "db-primary", 10)
        collectors = importlib.import_module("collectors")
        activity = collectors.activity_map(guard, mem._setup(guard)[0])  # noqa: SLF001
        rows = guard.run("memanalyze.session", {"limit": 50})
        joined = collectors.correlate_sessions(rows, activity)
    assert guard.found == []
    dims = {d.dimension[:2]: d for d in snap.dims}
    assert all(dims[k].available for k in ("L1", "L2", "L3", "L5", "L6")), [(k, d.note) for k, d in dims.items()]
    assert not {f.code for f in snap.findings} & {"MEM_DYNAMIC_HIGH", "MEM_SESSION_HOG"}
    assert all(j.usename for j in joined)                                 # sessid 尾号都对得上 pg_stat_activity
    assert {d.dimension[:2]: d.available for d in hist.dims}["L4"]


def test_memanalyze_history_window_on_mem4(monkeypatch):
    """按题面给的「多久之前」回看时段,三节证据要串得起来(只测机制,不认具体应用、SQL 号):
    集中建连的应用就是活跃会话冲高那一分钟的头号应用;时段内没有大内存语句;近一天排行里的大内存语句
    开始时刻都不在所问时段,一律降为关注并写明对不上。"""
    be = _at(_backend(ROOT / "eval" / "harbor" / "scenarios" / "MEM-4"), "T+10s")
    utc = _dt.datetime.fromtimestamp(be.clock.epoch(be.clock.now()), _dt.timezone.utc).replace(tzinfo=None)
    guard = stale.Guard(_Runner(be))
    with _skill("gaussdb-memanalyze"):
        mem = importlib.import_module("memanalyze")
        histwin = importlib.import_module("histwin")
        histsql = importlib.import_module("histsql")
        th = importlib.import_module("thresholds").default_thresholds()
        monkeypatch.setattr(mem.windata, "utc_now", lambda: utc)
        ev = mem.run_history(guard, "db-primary", 20, histwin.Request(around="77m-ago"))   # 题面「1 小时 17 分钟前」
    assert guard.found == []
    by_code = {}
    for f in ev.findings:
        by_code.setdefault(f.code, []).append(f)
    burst = by_code["MEM_CONN_BURST"]
    assert len(burst) == 1
    app, count = burst[0].value.split()[0], int(burst[0].value.split()[1])
    assert count >= th.conn_burst_min
    surge = by_code["MEM_WINDOW_ACTIVE_SURGE"]
    assert len(surge) == 1 and ("主要是 %s（" % app) in surge[0].evidence
    window_sql = next(d for d in ev.dims if d.dimension == histsql.DIM_SQL_WINDOW)
    assert window_sql.rows and not window_sql.findings and "没有大内存语句" in window_sql.note
    hogs = by_code.get("MEM_SQL_HOG", [])
    assert hogs and all(f.severity.name == "NOTICE" and "不在所问时段" in f.evidence for f in hogs)


def test_vacuum_skill_on_lck3(lck3):
    guard = stale.Guard(_Runner(_at(lck3, "T+10s")))
    with _skill("gaussdb-vacuum"):
        vac = importlib.import_module("vacuum")
        rep = vac.collect(guard, 50, vac.default_thresholds())
        text = vac.render_markdown(rep)
        tf = importlib.import_module("table_freeze")
        ranked = tf.ranked(rep.table_freeze)
    assert guard.found == []
    assert rep.oldest_xmin and "140213876543232" in rep.oldest_xmin[0]["identifier"]
    assert rep.freeze and ranked and not rep.freeze_note and not rep.table_freeze_note
    assert "VACUUM_XMIN_BLOCKED" in {f.code for f in rep.findings}
    assert "当前没有正在运行的 autovacuum" in text


# -- 另一个世界:资源监控、两阶段事务、复制槽、防回卷 worker ----------------------------------------

BRANCH_WORLD = """
question_clock: "10:00:00"
params:
  resource_track_level: operator
sqls:
  - id: 3900000001
    text: "SELECT a.org_no, count(*) FROM trade.t_order o JOIN acct.t_account a ON a.acct_id = o.order_id GROUP BY a.org_no ORDER BY 2 DESC"
    app: report-svc
    user: rpt_user
    tables: {trade.t_order: {seq_scan: 1, tup_returned: 120000000}}
sessions:
  - id: R1
    app: report-svc
    user: rpt_user
    client: 10.31.21.5
    backend_start: D0 09:40:00
    steps:
      - {at: D0 09:57:00, sql: 3900000001, end: D0 09:59:40, mem_mb: 420}
  - id: R2
    app: report-svc
    user: rpt_user
    client: 10.31.21.6
    backend_start: D0 09:40:00
    xact: {begin: D0 09:59:30}
    steps:
      - {at: D0 09:59:30, sql: 3900000001, mem_mb: 380}
memvac:
  autovacuum:
    workers:
      - {table: trade.t_order, start: D0 09:58:00, wraparound: true}
  xid:
    table_age: {trade.t_order: 3500000000}
replication:
  slots:                              # 与 health 家族同一批槽;catalog_xmin 比 09:30 的两阶段事务新
    - {name: logical_slot1, type: logical, database: coredb, inactive_since: D0 09:43:10, catalog_xmin: 11332000000}
health:
  prepared_xacts: [{gid: trf-xa-0001, at: D0 09:30:00, owner: trade_user, db: coredb}]
"""


@pytest.fixture(scope="module")
def branch(tmp_path_factory):
    d = tmp_path_factory.mktemp("memvac_branch")
    (d / "world.yaml").write_text(BRANCH_WORLD, encoding="utf-8")
    return _backend(d)


def test_wlm_realtime_history_and_operators(branch):
    be = _at(branch, "T+10s")
    live = [r for r in raw(be, "memanalyze.wlm_sql") if r["query"].startswith("SELECT a.org_no")]
    assert len(live) == 1 and live[0]["max_peak_memory"] >= 380 and live[0]["duration"] == pytest.approx(40000, abs=5)
    hist = [r for r in raw(be, "memanalyze.wlm_sql_hist") if r["query"].startswith("SELECT a.org_no")]
    assert len(hist) == 1 and hist[0]["duration"] == 160000 and hist[0]["max_peak_memory"] >= 420
    assert hist[0]["queryid"] != live[0]["queryid"] and hist[0]["query"].endswith("ORDER BY ? DESC")   # 常量归一成 ?
    ops = [o for o in raw(be, "memanalyze.wlm_operator") if o["queryid"] == live[0]["queryid"]]
    assert ops and {"Sort", "HashAggregate", "Seq Scan"} <= {
        o["plan_node_name"] for o in ops}
    assert raw(be, "memanalyze.wlm_operator_hist")
    later = raw(_at(branch, "T+200s"), "memanalyze.wlm_sql_hist")
    assert not any(r["query"].startswith("SELECT a.org_no") for r in later)  # 内存里的历史只留约 3 分钟


def test_executor_contexts_of_running_report(branch):
    be = _at(branch, "T+10s")
    rows = raw(be, "memanalyze.session_ctx_top", per_session="10", limit="10")
    names = {r["contextname"] for r in rows}
    assert rows[0]["sess_total"] == round(380 * MB) or rows[0]["sess_total"] > 300 * MB
    assert {"ExecutorState", "HashTableContext", "TupleSort main"} <= names
    with _skill("gaussdb-memanalyze"):
        opclass = importlib.import_module("opclass")
        kinds = {opclass.classify(r["contextname"], r["parent"]) for r in rows}
    assert len(kinds) >= 3


def test_prepared_slot_and_wraparound_worker(branch):
    be = _at(branch, "T+10s")
    st = _state(be, "vacuum.xid_lag")
    ox = raw(be, "vacuum.oldest_xmin")
    assert ox[0]["source"] == "replication_slot" and ox[0]["xmin_age_s"] is None    # NULLS FIRST
    assert [r["identifier"] for r in ox if r["source"] == "replication_slot"] == ["logical_slot1"]  # 物理槽无 xmin
    assert ox[0]["detail"] == "xmin= catalog_xmin=11332000000 active=false"
    prep = next(r for r in ox if r["source"] == "prepared_xact")
    assert prep["identifier"] == "trf-xa-0001" and prep["xmin_age_s"] == pytest.approx(1810.0)
    lag = raw(be, "vacuum.xid_lag")[0]
    p = memvac_xid.next_xid(st, st.t - 1810.0)
    assert int(lag["oldest_xmin"]) == p                                   # 两阶段事务占着全实例最老的事务号
    workers = raw(be, "vacuum.autovac_workers")
    assert workers[0]["query"] == "autovacuum: VACUUM trade.t_order (to prevent wraparound)"
    tf = raw(be, "vacuum.table_freeze_age")
    top = tf[0]
    assert (top["schema_name"], top["table_name"]) == ("trade", "t_order")
    assert top["freeze_age"] == 3_500_000_000                             # 快照 xmin 被两阶段事务压住,T 后不再涨
    coredb = next(r for r in raw(be, "vacuum.freeze_age") if r["datname"] == "coredb")
    assert coredb["freeze_age"] == top["freeze_age"]
    later = raw(_at(branch, "T+100s"), "vacuum.table_freeze_age")[0]
    assert later["freeze_age"] == top["freeze_age"]                       # 2PC 不结束,快照 xmin 不动


def test_resource_track_off_empties_wlm(tmp_path):
    text = BRANCH_WORLD.replace("  resource_track_level: operator", "  resource_track_level: operator\n"
                                                                     "  enable_resource_track: \"off\"")
    (tmp_path / "world.yaml").write_text(text, encoding="utf-8")
    be = _at(_backend(tmp_path), "T+10s")
    for name in ("memanalyze.wlm_sql", "memanalyze.wlm_sql_hist", "memanalyze.wlm_operator"):
        assert raw(be, name) == [], name


# -- 会话峰值:连接池槽只算真有负载的 SQL、批次曲线的历史最大、作业会话取运行时内存 -------------------------

PEAK_WORLD = """
question_clock: "10:00:00"
apps:
  night-svc:
    user: batch_user
    mem_mb: 5.5
    cohorts:
      - {name: main, count: 3}
      - {name: ondemand, count: [[D0 09:30:00, 0], [D0 09:30:01, 1]]}
  burst-svc:
    user: trade_user
    mem_mb: 5.5
    cohorts:
      - name: storm
        count: [[D0 09:58:00, 0], [D0 09:58:10, 4]]
        mem_mb: [[D0 09:58:00, 12.9], [D0 09:59:00, 12.9], [D0 09:59:20, 6.1]]
sqls:
  - id: 3900000077
    text: "SELECT acct_no, count(*) AS txn_cnt FROM acct.t_acct_txn WHERE txn_date = $1 GROUP BY acct_no"
    app: night-svc
    load: [{from: start, rate: 0, ms: 248000, mem_mb: 1187}]
  - id: 3900000078
    text: "UPDATE trade.t_position SET qty = qty + $1 WHERE acct_no = $2"
    app: night-svc
    load: [{from: start, rate: 0, ms: 20, mem_mb: 1}, {from: D0 08:00:00, rate: 0.5, mem_mb: 300},
           {from: D0 09:00:00, mem_mb: 40}]
jobs:
  - {id: night_sum, pid: 140521873409792, app: night-svc, sql: 3900000077, first: D-14 01:42:06, every: 1d,
     durations: {min: 236, max: 262}, mem_mb: 1192}
  - {id: noon_sum, pid: 140521873409800, app: night-svc, sql: 3900000077, backend_start: D0 09:00:00,
     first: D0 11:00:00, every: 1d, durations: [60], mem_mb: 900}
"""


@pytest.fixture(scope="module")
def peaks(tmp_path_factory):
    d = tmp_path_factory.mktemp("memvac_peaks")
    (d / "world.yaml").write_text(PEAK_WORLD, encoding="utf-8")
    be = _at(_backend(d), "T+10s")
    st = _state(be, "memanalyze.session")
    return be, st, memvac_mem.session_mems(st)


def test_pool_peak_ignores_job_only_sql(peaks):
    """只由作业跑(rate 恒为 0)的 1,187 MB 语句不进连接池槽的峰值;槽建立之前的负载分段也不算。"""
    _be, _st, mems = peaks
    pool = [m for m in mems if m.view.app == "night-svc" and m.view.kind == "pool"]
    assert len(pool) == 4
    for m in pool:
        old = m.view.key.split(":")[2] == "main"            # 长连接经历过 08:00–09:00 每次 300 MB 的那段
        assert (300 < m.peak_mb < 320) if old else (45 < m.peak_mb < 60), m.view.key
        assert m.peak_mb < 1024                             # 技能 session_hog 的 1 GB 线


def test_pool_peak_follows_cohort_curve(peaks):
    """风暴批次 09:58–09:59 每个 12.9 MB,此刻回落到 6.1 MB:峰值不低于 12.9。"""
    _be, _st, mems = peaks
    storm = [m for m in mems if m.view.app == "burst-svc"]
    assert len(storm) == 4
    for m in storm:
        assert m.mem_mb < 8 and m.peak_mb >= 12.9 and m.peak_mb > m.used_mb


def test_job_session_peak_is_run_mem(peaks):
    be, _st, mems = peaks
    jobs = {m.view.tags.get("job"): m for m in mems if m.view.kind == "job" and "job" in m.view.tags}
    assert jobs["night_sum"].used_mb == 5 and jobs["night_sum"].peak_mb == 1192     # 今天 01:42 跑过一次
    assert jobs["noon_sum"].peak_mb == round(5.0 * 1.3)                            # 还没跑过,按空闲内存兜底
    rows = {r["sessid"]: r for r in raw(be, "memanalyze.session", limit="1000")}
    assert rows[jobs["night_sum"].sessid]["peak_mem"] == 1192
    with _skill("gaussdb-memanalyze"):
        hog_mb = importlib.import_module("thresholds").default_thresholds().session_hog_mb
    hogs = [m for m in mems if m.peak_mb >= hog_mb]
    assert [m.view.tags.get("job") for m in hogs] == ["night_sum"]                 # 只有作业会话自己


# -- 动态峰值曲线按实例取 ----------------------------------------------------------------------------

def _peaks_by_inst(tmp_path, text: str) -> dict:
    (tmp_path / "world.yaml").write_text(text, encoding="utf-8")
    be = _at(_backend(tmp_path), "T+10s")
    out = {}
    for inst in ("db-primary", "db-standby1", "db-standby2"):
        rows = dict((r["memorytype"], r["memorymbytes"]) for r in raw(be, "memanalyze.instance", inst))
        out[inst] = rows["dynamic_peak_memory"]
        assert rows["dynamic_used_memory"] <= out[inst] <= rows["max_dynamic_memory"]
    return out


def test_dynamic_peak_curve_global_when_no_instance_override(tmp_path):
    text = 'question_clock: "10:00:00"\nmemory: {peak_mb: {step: [[T-3d, 140000], [T-1h, 150000]]}}\n'
    assert _peaks_by_inst(tmp_path, text) == {"db-primary": 150000, "db-standby1": 150000, "db-standby2": 150000}


def test_dynamic_peak_curve_per_instance(tmp_path):
    text = ('question_clock: "10:00:00"\nmemory: {peak_mb: {step: [[T-3d, 140000], [T-1h, 150000]]}}\n'
            'instances:\n  - {name: db-standby1, memory: {peak_mb: 131000}}\n')
    assert _peaks_by_inst(tmp_path, text) == {"db-primary": 150000, "db-standby1": 131000, "db-standby2": 150000}


# -- 清理轮次:按表给时长、与指定 worker 重叠的让位、不超过 autovacuum_max_workers ---------------------------

ROUNDS_WORLD = """
question_clock: "10:00:00"
params: {autovacuum_max_workers: "1"}
tables:
  - name: acct.t_account
    stats: {last_autovacuum: [T-2h, T-1h], last_autoanalyze: T-5h}
memvac:
  autovacuum:
    round_s: {acct.t_account: 10m}
    workers: [{table: acct.t_account, start: T-10m}]
"""


def test_round_s_overlap_and_max_workers(tmp_path):
    (tmp_path / "world.yaml").write_text(ROUNDS_WORLD, encoding="utf-8")
    model = _backend(tmp_path).model
    past = [r for r in memvac_autovac.runs_at(model, "db-primary", -3900.0) if r.table == "acct.t_account"]
    assert [(r.start, r.end, r.source, r.query) for r in past] == [(-4200.0, -3600.0, "stats", "autovacuum: VACUUM acct.t_account")]
    for t in range(-600, 1, 10):
        runs = memvac_autovac.runs_at(model, "db-primary", float(t))
        assert [(r.table, r.source) for r in runs] == [("acct.t_account", "world")], t   # 只剩 1 个名额,指定的优先
