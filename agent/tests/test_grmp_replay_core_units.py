"""回放引擎核心:时刻写法、曲线积分、时间扭曲、连接槽、锁队列、世界叠加、基线数字。"""
import math
import pathlib
import sys
import time

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from grmp_middleware.grmp_mock.replay import noise, series, timespec, world  # noqa: E402
from grmp_middleware.grmp_mock.replay.clock import SceneClock  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import pools  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State, WorldModel  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
LCK3 = ROOT / "eval" / "harbor" / "scenarios" / "LCK-3"


@pytest.mark.parametrize("spec,want", [
    ("T", 0.0), ("T-40m", -2400.0), ("T+5m", 300.0), ("T-8h29m53s", -(8 * 3600 + 29 * 60 + 53)),
    ("T-1d2h", -93600.0), (-600, -600.0), ("-90s", -90.0)])
def test_timespec_offsets(spec, want):
    assert timespec.at(spec) == pytest.approx(want)


def test_timespec_clock_form_uses_question_clock():
    assert timespec.at("D0 09:20:05", "10:00:00") == pytest.approx(-(39 * 60 + 55))
    assert timespec.at("D-1 20:00:03", "10:00:00") == pytest.approx(-(14 * 3600 - 3))
    with pytest.raises(timespec.TimeSpecError):
        timespec.at("D0 09:20:05")
    with pytest.raises(timespec.TimeSpecError):
        timespec.at("T-4x")


def test_curve_value_and_integral():
    c = series.parse([[0, 0], [10, 100]])
    assert c.value(5) == pytest.approx(50)
    assert c.integral(0, 10) == pytest.approx(500)
    assert c.integral(10, 20) == pytest.approx(1000)        # 末端外延保持
    s = series.parse({"step": [[0, 1], [10, 3]]})
    assert s.value(9.99) == 1 and s.value(10) == 3
    assert s.integral(5, 15) == pytest.approx(5 * 1 + 5 * 3)


def test_warp_exact_on_hour_boundaries_and_monotonic():
    phase = -1800.0
    for k in range(-5, 5):
        b = phase + k * 3600
        assert noise.warp("x", b, phase) == pytest.approx(b, abs=1e-6)
    prev = noise.warp("x", -7200, phase)
    for i in range(1, 3000):
        cur = noise.warp("x", -7200 + i * 2.7, phase)
        assert cur > prev
        assert abs(cur - (-7200 + i * 2.7)) < 30
        prev = cur


def test_split_int_conserves_total():
    parts = noise.split_int(1000, [0.3, 0.3, 0.4], "k")
    assert sum(parts) == 1000 and all(p >= 0 for p in parts)


def test_rise_time_finds_last_upward_crossing():
    c = series.parse([[0, 10], [10, 10], [20, 30], [30, 30], [40, 5], [50, 25]])
    assert pools.rise_time(c, 5, 25) is None                  # 一直 ≥ 5
    assert pools.rise_time(c, 20, 25) == pytest.approx(15)    # 10→30 线性段里涨过 20
    assert math.isnan(pools.rise_time(c, 20, 42))             # 42 时已掉到 20 以下
    assert pools.rise_time(c, 20, 50) == pytest.approx(47.5)  # 重新涨上来的是新连接


def test_world_merge_entities_and_append():
    base = {"sqls": [{"id": 1, "text": "a", "load": [{"rate": 1}]}, {"id": 2, "text": "b"}], "x": {"y": 1}}
    over = {"sqls": [{"id": 1, "load+": [{"rate": 2}]}, {"id": 2, "remove": True}, {"id": 3, "text": "c"}], "x": {"z": 2}}
    out = world.merge(base, over)
    assert [s["id"] for s in out["sqls"]] == [1, 3]
    assert [l["rate"] for l in out["sqls"][0]["load"]] == [1, 2]
    assert out["x"] == {"y": 1, "z": 2}
    assert base["sqls"][1]["text"] == "b"                     # 不改输入


@pytest.fixture(scope="module")
def lck3():
    return WorldModel.load(LCK3, BASE)


def _state(model, t, db="coredb"):
    return State(model, "db-primary", t, db, SceneClock(time.time()).local)


def test_base_hour_db_time_matches_overview(tmp_path):
    (tmp_path / "world.yaml").write_text("question_clock: '10:00:00'\n", encoding="utf-8")
    st = _state(WorldModel.load(tmp_path, BASE), 0.0)
    db_time = sum(st.sql_window(s, "ms", -3600, 0) for s in st.sqls) / 1000
    cpu = sum(st.sql_window(s, "cpu_ms", -3600, 0) for s in st.sqls) / 1000
    assert db_time == pytest.approx(151630, rel=0.01)
    assert cpu == pytest.approx(76180, rel=0.01)
    active = sum(1 for v in st.sessions if v.active)
    assert 46 <= active <= 56


def test_counters_monotonic_between_calls(lck3):
    sql = lck3.workload.by_id(2240718853)
    vals = [_state(lck3, t).sql_cum(sql, "calls") for t in (0, 1.5, 30, 90, 91, 300)]
    assert vals == sorted(vals) and len(set(vals)) == len(vals)


def test_lck3_lock_chain(lck3):
    st = _state(lck3, 10.0)
    waiting = st.locks.waiting()
    assert len(waiting) == 161                                # 160 个业务会话 + B
    b_row = next(w for w in waiting if w.pid == 140213901234567)
    assert st.locks.blocker(b_row).pid == 140213876543232     # B 被 A 挡
    others = [w for w in waiting if w.pid != 140213901234567]
    assert all(st.locks.blocker(w).pid == 140213901234567 for w in others)   # 排在 B 后面
    assert all(st.locks.root_of(w).pid == 140213876543232 for w in others)
    assert st.locks.blocked_count("explicit:B") == 160
    a = st.session_by_pid(140213876543232)
    assert a.state == "idle in transaction" and st.t - a.xact_start == pytest.approx(2404.69, abs=0.1)


def test_lck3_noise_pair_only_in_its_window(lck3):
    during = _state(lck3, -298.0)                             # 09:55:02
    assert any(w.lock.locktype == "transactionid" for w in during.locks.waiting())
    after = _state(lck3, 10.0)
    assert not any(w.lock.locktype == "transactionid" for w in after.locks.waiting())


def test_lck3_pool_fills_with_new_connections(lck3):
    st = _state(lck3, 10.0)
    order = [v for v in st.sessions if v.app == "order-svc"]
    assert len(order) == 160 and all(v.waiting_lock for v in order)
    fresh = [v for v in order if v.backend_start >= -600.1]
    assert len(fresh) == 80                                   # 80 → 160 是 09:50 起新建的连接


def test_table_stat_unified(lck3):
    st = _state(lck3, 10.0)
    ts = st.table_stat("acct.t_acct_bal")
    tab = lck3.catalog.require_table("acct.t_acct_bal")
    assert ts.n_live_tup == round(tab.row_count(10.0))
    assert ts.last_autovacuum is not None and ts.last_autovacuum <= 10.0
    assert ts.reltuples > 0 and ts.relpages > 0
    assert ts.counters == st.table_counters("acct.t_acct_bal")
    assert st.table_stat("acct.t_acct_bal") is ts                       # 一次调用内缓存
    later = _state(lck3, 100.0).table_stat("acct.t_acct_bal")
    assert later.counters["idx_scan"] >= ts.counters["idx_scan"]
    sb = State(lck3, "db-standby1", 10.0, "coredb", SceneClock(time.time()).local) \
        if any(i.name == "db-standby1" for i in lck3.doc.instances) else None
    if sb is not None:
        sbs = sb.table_stat("acct.t_acct_bal")
        assert sbs.n_live_tup == 0 and sbs.last_autovacuum is None and sbs.reltuples == ts.reltuples


def _tmp_world(tmp_path, body):
    (tmp_path / "world.yaml").write_text("question_clock: '10:00:00'\n" + body, encoding="utf-8")
    return WorldModel.load(tmp_path, BASE)


def test_base_cache_hit_and_reads_match_overview(tmp_path):
    st = _state(_tmp_world(tmp_path, ""), 0.0)
    rd = sum(st.sql_window(s, "blks_read", -3600, 0) for s in st.sqls)
    hit = sum(st.sql_window(s, "blks_hit", -3600, 0) for s in st.sqls)
    io = sum(st.sql_window(s, "io_ms", -3600, 0) for s in st.sqls)
    assert rd == pytest.approx(18_046_210, rel=0.02)              # 09-IO 平时小时
    assert 99.3 <= 100 * hit / (hit + rd) <= 99.5
    assert io / rd == pytest.approx(0.401, rel=0.03)


def test_diurnal_night_lower_and_day_unchanged(tmp_path):
    st = _state(_tmp_world(tmp_path, ""), 0.0)
    day = sum(st.sql_window(s, "ms", -3600, 0) for s in st.sqls) / 1000
    night = sum(st.sql_window(s, "ms", -9 * 3600, -8 * 3600) for s in st.sqls) / 1000   # 01:00–02:00
    assert day == pytest.approx(151630, rel=0.01)
    assert night == pytest.approx(day * 0.14, rel=0.03)


def test_cycle_segments_average_and_restore(tmp_path):
    m = _tmp_world(tmp_path, """
sqls:
  - id: 1736620984
    load:
      - {from: start, rate: 50, ms: 5.8, cpu_ms: 4.0, io_ms: 0.58, blks_read: 1.5}
      - {from: T-2h, until: T-1h, every: 10m, phases: [{at: 0, ms: 80, io_ms: 70}, {at: 300s, ms: 40, io_ms: 30}]}
""")
    st = _state(m, 0.0)
    sql = st.sql_by_id(1736620984)
    calls = st.sql_window(sql, "calls", -7200, -3600)
    assert st.sql_window(sql, "ms", -7200, -3600) / calls == pytest.approx(60.0, rel=1e-3)
    assert sql.per_call(-1800, "ms") == pytest.approx(5.8)            # 周期结束回到原值


def test_wait_counts_monotonic_across_segment_change(tmp_path):
    m = _tmp_world(tmp_path, """
sqls:
  - id: 1736620984
    load:
      - {from: start, rate: 50, ms: 5.8, cpu_ms: 4.0, io_ms: 0.58, blks_read: 1.5}
      - {from: T-14h, ms: 61.3, cpu_ms: 4.01, io_ms: 55.69, blks_read: 75.03}
""")
    prev = None
    for t in (-15 * 3600, -14 * 3600 + 5, -3600, 0, 120):
        w = _state(m, t).wait_totals()["DataFileRead"]
        if prev is not None:
            assert w.count >= prev.count and w.time_us >= prev.time_us and w.max_us >= prev.max_us
        prev = w


def test_lck3_crowd_wait_count_is_arrivals(lck3):
    w10 = _state(lck3, 10.0).wait_totals()["relation"]
    w100 = _state(lck3, 100.0).wait_totals()["relation"]
    assert w10.count == pytest.approx(161, abs=1)                      # 160 个业务会话 + B
    assert w100.count >= w10.count and w100.time_us > w10.time_us


def test_job_runs_enter_statement_counters(tmp_path):
    m = _tmp_world(tmp_path, """
tables:
  - name: acct.t_bal_hist
    rows: 1000000
    heap_gb: 1
sqls:
  - id: 3307719264
    text: "SELECT org_no, count(*) FROM acct.t_bal_hist GROUP BY org_no"
    app: report-svc
    tables: {acct.t_bal_hist: {seq_scan: 1, tup_returned: 1000000}}
    load: [{from: start, rate: 0, blks_read: 1000, blks_hit: 10, rows: 12}]
jobs:
  - {id: dash, pid: 140217755210496, app: report-svc, sql: 3307719264, first: T-1h, every: 10m,
     durations: [100, 120], wait: {mix: {cpu: 0.3, DataFileRead: 0.7}}}
""")
    st = _state(m, 0.0)
    sql = st.sql_by_id(3307719264)
    assert st.sql_window(sql, "calls", -3600, -1) == pytest.approx(6)
    assert st.sql_window(sql, "ms", -3600, -1) == pytest.approx(660_000)
    assert st.table_counters("acct.t_bal_hist")["seq_scan"] == pytest.approx(6)
    assert st.table_counters("acct.t_bal_hist")["heap_blks_read"] == pytest.approx(6000)
    io = st.wait_totals()["DataFileRead"].time_us - _state(m, -3600).wait_totals()["DataFileRead"].time_us
    assert io >= 660 * 0.7 * 1e6 * 0.99                                 # 作业运行的读盘时间按重叠连续计入
    assert not [v for v in st.sessions if v.app == "report-svc" and v.sql_id == 3307719264 and v.kind == "pool"]


def test_lock_graph_at_history_includes_idle_holder(lck3):
    st = _state(lck3, 10.0)
    g = st.lock_graph_at(-300.0)                                        # 09:55:00 那一刻
    b_row = next(w for w in g.waiting() if w.pid == 140213901234567)
    assert g.blocker(b_row).pid == 140213876543232


def test_lock_graph_from_relevant_sessions_matches_full_build(lck3):
    """锁图只用在执行 / 事务内 / 持锁的会话建,等锁者与阻塞者和用全部会话建的完全相同;按 (实例, 时刻) 跨调用共用。"""
    from grmp_middleware.grmp_mock.replay.model.locks import LockGraph, rows_for
    for t in (-600.0, -300.0, -30.0, 5.0):
        st = _state(lck3, 10.0)
        g = st.lock_graph_at(t)
        full = LockGraph(rows_for(st.sessions_at(t), lck3.sql_kinds))
        edges = lambda gr: sorted((w.pid, w.lock.mode, (gr.blocker(w) or w).pid) for w in gr.waiting())
        assert edges(g) == edges(full)
        assert _state(lck3, 11.0).lock_graph_at(t) is g


def test_batch_blocker_matches_per_row_scan(lck3):
    """整图一次算出的 block_sessionid 与逐个等待者重排队列扫出来的完全相同(含同一时刻排队、多种模式混排)。"""
    from grmp_middleware.grmp_mock.replay.model.locks import LockGraph, LockRow
    from grmp_middleware.grmp_mock.replay.model.session_types import LockReq
    for t in (-590.0, -300.0, 5.0):
        g = _state(lck3, 10.0).lock_graph_at(t)
        assert all(g.blocker(w) is g._blocker_slow(w) for w in g.waiting())
    views = [v for v in _state(lck3, 10.0).sessions if v.kind == "pool"][:6]
    modes = ["AccessShareLock", "AccessExclusiveLock", "RowExclusiveLock", "AccessShareLock", "ShareLock", "AccessShareLock"]
    rows = [LockRow(views[0], LockReq("relation", "AccessShareLock", relation="x.t", since=0.0), True)]
    rows += [LockRow(v, LockReq("relation", m, relation="x.t", since=float(i // 2)), False)
             for i, (v, m) in enumerate(zip(views[1:], modes))]
    g = LockGraph(rows)
    assert all(g.blocker(w) is g._blocker_slow(w) for w in g.waiting())
    assert g.blocker(rows[-1]) is not None


def test_asp_offset_from_world(lck3):
    st = _state(lck3, 10.0)
    times = st.asp_times(-600.0, -560.0)
    assert [round(x - (-600.0), 3) for x in times] == [8.0, 18.0, 28.0, 38.0]


def test_tail_totals_cap_and_per_call_ranges(tmp_path):
    st = _state(_tmp_world(tmp_path, ""), 0.0)
    tail = [s for s in st.sqls if s.extra.get("tail")]
    assert len(tail) == 400
    hour = {k: sum(st.sql_window(s, k, -3600, 0) for s in tail) for k in ("calls", "ms", "cpu_ms", "lock_ms", "blks_read")}
    assert hour["ms"] / 1000 == pytest.approx(108164, rel=0.01)
    assert hour["cpu_ms"] / 1000 == pytest.approx(63467, rel=0.01)
    assert hour["lock_ms"] / 1000 == pytest.approx(11672, rel=0.01)
    assert hour["calls"] == pytest.approx(10525000, rel=0.01)
    assert max(st.sql_window(s, "ms", -3600, 0) for s in tail) / 1000 <= 900 * 1.01      # 单条不超过上限
    for s in tail:
        per = lambda k: s.per_call(0.0, k)
        assert sum(per(k) for k in ("cpu_ms", "io_ms", "lwlock_ms", "lock_ms", "net_ms")) <= per("ms") * 1.001
        assert per("ms") < 500, "长尾单次平均要远低于 1 秒(执行历史只留超过 1 秒的):%s" % s.text
        if s.kind == "select" and "LIMIT 1" not in s.text and "count(*)" not in s.text and "ORDER BY" not in s.text:
            assert per("ms") < 5.0                                       # 点查是毫秒级
        if s.kind == "select" and per("lock_ms") > 0:
            raise AssertionError("查询不该有行锁等待:%s" % s.text)


def test_quiesce_stops_sqls_on_blocked_table(lck3):
    st = _state(lck3, 10.0)
    on_order = [s for s in st.sqls if "trade.t_order" in s.tables]
    assert any(s.extra.get("tail") for s in on_order)
    assert all(s.rate(5.0) == 0 for s in on_order)
    assert any(s.rate(-1200.0) > 0 for s in on_order if s.extra.get("tail"))     # 09:40 还在跑
    busy = [v for v in st.sessions if v.kind == "pool" and v.sql_id and v.sql_id in {s.id for s in on_order}]
    assert not busy


def test_param_per_instance_and_standby_db_stat(tmp_path):
    m = _tmp_world(tmp_path, """
instances:
  - {name: db-standby2, params: {max_standby_streaming_delay: "-1"}}
""")
    standby = next(i.name for i in m.doc.instances if i.is_standby and i.name == "db-standby2")
    st_s = State(m, standby, 0.0, "coredb", SceneClock(time.time()).local)
    st_p = _state(m, 0.0)
    assert st_s.param("max_standby_streaming_delay") == "-1"
    assert st_p.param("max_standby_streaming_delay") != "-1"
    row = st_s.db_stat("coredb")
    assert row["xact_rollback"] == 0 and row["deadlocks"] == 0 and row["temp_files"] == 0
    assert st_p.db_stat("coredb")["conflicts"] == 0


def test_memory_per_instance_overlays_global_by_key(tmp_path):
    plain = _tmp_world(tmp_path, "")
    glob = dict(plain.doc.section("memory") or {})
    assert glob, "统一环境应给出 memory 一节"
    for name, im in plain.instances.items():                       # 不写 instances[].memory:与全局逐值一致
        assert im.memory == glob, name
        assert all(im.mem(k, -1.0) == float(v) for k, v in glob.items() if isinstance(v, (int, float)))
    m = _tmp_world(tmp_path, """
memory: {shared_ctx_mb: 12350, peak_mb: {step: [[T-3d, 16000], [T-1h, 32739]]}}
instances:
  - {name: db-standby1, memory: {shared_ctx_mb: 9600, peak_mb: 13107}}
""")
    glob = dict(m.doc.section("memory"))
    s1 = m.instances["db-standby1"].memory
    assert s1["shared_ctx_mb"] == 9600 and s1["peak_mb"] == 13107                  # 写了的键按本实例
    assert {k: v for k, v in s1.items() if k not in ("shared_ctx_mb", "peak_mb")} == \
        {k: v for k, v in glob.items() if k not in ("shared_ctx_mb", "peak_mb")}   # 没写的键照全局
    assert m.instances["db-standby1"].mem("shared_ctx_mb", 0) == 9600.0
    assert m.instances["db-primary"].memory == glob and m.instances["db-standby2"].memory == glob
    assert m.doc.section("memory")["shared_ctx_mb"] == 12350                       # 不改世界本身


def test_memory_per_instance_must_be_mapping(tmp_path):
    with pytest.raises(world.WorldError):
        _tmp_world(tmp_path, "instances:\n  - {name: db-standby1, memory: [1, 2]}\n")


def test_autoanalyze_backfills_daily_before_first_listed(lck3):
    st = _state(lck3, 0.0)
    first = st.table_stat("trade.t_order", 0.0).last_autoanalyze           # T-1h51m
    early = st.table_stat("trade.t_order", first - 3600.0)
    assert early.last_autoanalyze == pytest.approx(first - 86400.0)
    assert early.reltuples > 0


def test_pool_idle_times_are_skewed_like_a_real_pool(lck3):
    """连接池优先复用刚还回来的连接:多数空闲连接刚用过,少数冷门的空闲几十秒以上;活跃的多落在常用连接上。"""
    from grmp_middleware.grmp_mock.replay.model.activity import pool_hot
    st = _state(lck3, 10.0)
    app = next(a for a in lck3.activity._apps if a.name == "trade-svc")             # noqa: SLF001
    pool = [v for v in st.sessions if v.kind == "pool" and v.app == "trade-svc"]
    idle = sorted(st.t - v.state_change for v in pool if v.state == "idle")
    assert len(idle) > 20
    assert idle[len(idle) // 2] < 5.0                    # 一半以上几秒内刚用过
    assert idle[-1] > 30.0                                # 最冷的那条空闲了半分钟以上(不是全都 0 秒)
    hot = {(c, j): pool_hot(app, c, j) for c in [x.name for x in app.cohorts] for j in range(400)}
    picked = []
    for t in range(0, 600, 7):
        cands = lck3.activity._candidates(app, float(t), set())                     # noqa: SLF001
        picked += [hot[cands[i]] for i in lck3.activity.chosen(app, float(t), cands)]
    assert picked and sum(picked) / len(picked) > 2 * 0.2                            # 比均匀挑明显偏向常用连接
