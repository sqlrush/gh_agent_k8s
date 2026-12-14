"""回放 · 接力等锁(relays,replay/model/relay.py):两个明确会话按批轮流持有同一行锁 —— 任一时刻恰好一方在等、
方向每批翻一次、事务按批开始;引子、独跑、死锁顺延;死锁那几次只进执行历史;
过程外壳步骤(shell: true)与嵌在别的语句里执行的 SQL(nested_in)在库级汇总里不重复计;不写 relays 的世界不变。"""
import pathlib
import sys
import time

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from grmp_middleware.grmp_mock.replay.clock import SceneClock  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import aggregates, job_body, realtime_asp, relay  # noqa: E402
from grmp_middleware.grmp_mock.replay.model.locks import LockGraph, rows_for  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State, WorldModel  # noqa: E402
from grmp_middleware.grmp_mock.replay.world import WorldError  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
CALL, INS, NEXT, UPD = 3910000001, 3910000002, 3910000003, 3910000004
PID_A, PID_B = 140219999992064, 140219999993088
T0, E, PRE = -2099.5, 0.5, 0.001
DL_START, DL_ERR, STALL = -1201.5, -1200.499, 0.7

WORLD = """
params:
  instr_unique_sql_track_type: all
sqls:
  - {id: 3910000001, text: "CALL batch.p_rl_sync('2026-12-08')", app: batch-svc, kind: call,
     load: [{from: start, rate: 0, ms: 1}]}
  - {id: 3910000002, text: "INSERT INTO batch.t_rl_log (k, seq) VALUES ($1, batch.f_rl_next($2))", app: rl-proc,
     user: batch_user, db: coredb, diurnal: false,
     load: [{from: start, rate: 0, ms: 1}, {from: T-30m, rate: 100, ms: 1.1, cpu_ms: 0.2, lock_ms: 0.9}]}
  - {id: 3910000003, text: "UPDATE batch.t_rl_ctl SET cur_val = cur_val + 1 WHERE name = $1 RETURNING cur_val",
     app: rl-proc, user: batch_user, db: coredb, diurnal: false, NESTED
     load: [{from: start, rate: 0, ms: 1}, {from: T-30m, rate: 100, ms: 1.0, cpu_ms: 0.1, lock_ms: 0.9}]}
  - {id: 3910000004, text: "UPDATE batch.t_rl_pos SET qty = $1 WHERE k = $2", app: rl-proc, user: batch_user,
     db: coredb, diurnal: false, load: [{from: start, rate: 0, ms: 0.2}]}
sessions:
  - {id: RA, pid: 140219999992064, app: batch-svc, user: batch_user, client: 10.31.18.77, backend_start: T-40m,
     end: T+20m, steps: [{at: T-40m, sql: 3910000001, end: T+20m, SHELL}]}
  - {id: RB, pid: 140219999993088, app: batch-svc, user: batch_user, client: 10.31.18.77, backend_start: T-35m,
     end: T+25m, steps: [{at: T-35m, sql: 3910000001, end: T+25m, SHELL}]}
relays:
  - id: rl
    sessions: [RA, RB]
    from: T-34m59.5s
    until: T+20m
    first: RB
    batch_s: 0.5
    pre_s: 0.001
    solo_s: 0.5
    wait_sql: 3910000003
    busy_sql: {3910000004: 1, 3910000001: 1}
    row: {tuple: batch.t_rl_ctl, row: "(0,3)"}
    holds: [{relation: batch.t_rl_pos, mode: RowExclusiveLock}]
    xid: {at: T-1h, base: 9881000000, per_s: 1000}
    deadlocks:
      - {at: T-20m, victim: RA, stall: 0.7, holder_sql: 3910000004, victim_sql: [3910000002, 3910000003]}
"""


def _load(tmp_path_factory, name, shell=True, nested=True, relays=True):
    text = WORLD.replace("SHELL", "shell: true" if shell else "state: ''").replace(
        "NESTED", "nested_in: 3910000002," if nested else "")
    if not relays:
        text = text.split("relays:")[0]
    d = tmp_path_factory.mktemp(name)
    (d / "world.yaml").write_text("question_clock: '10:00:00'\n" + text, encoding="utf-8")
    return WorldModel.load(d, BASE)


@pytest.fixture(scope="module")
def model(tmp_path_factory):
    return _load(tmp_path_factory, "relay")


def _state(m, t):
    return State(m, "db-primary", t, "coredb", SceneClock(time.time()).local)


def _views(m, t):
    vs = {v.pid: v for v in m.activity.at("db-primary", t) if v.pid in (PID_A, PID_B)}
    return vs.get(PID_A), vs.get(PID_B)


def _graph(m, t):
    return LockGraph(rows_for(m.activity.at("db-primary", t), m.sql_kinds))


# -- 轮流 ----------------------------------------------------------------------

def test_exactly_one_waits_on_the_others_transaction(model):
    a, b = _views(model, -1800.25)                       # 第 598 批(偶数):B 持有,A 在等
    assert b.lock_wait is None and b.wait.on_cpu and b.state == "active"
    assert a.lock_wait is not None and a.lock_wait.locktype == "transactionid"
    assert (a.lock_wait.mode, a.lock_wait.xid_of) == ("ShareLock", "explicit:RB")
    assert a.sql_id == NEXT and a.wait.event == "transactionid" and a.wait_start == pytest.approx(-1800.5 + PRE)
    assert a.query == b.query == model.sql_text(CALL)
    assert a.query_start == -2400.0 and b.query_start == -2100.0       # CALL 的开始不变
    g = _graph(model, -1800.25)
    waiter = next(w for w in g.waiting() if w.session.pid == PID_A)
    assert g.blocker(waiter).session.pid == PID_B
    assert any(h.lock.locktype == "tuple" and h.lock.relation == "batch.t_rl_ctl" for h in g.rows
               if h.granted and h.session.pid == PID_A)


def test_direction_flips_every_batch(model):
    a, b = _views(model, -1799.75)                       # 第 599 批:A 持有,B 在等
    assert a.lock_wait is None and b.lock_wait.xid_of == "explicit:RA"
    flips = [(_views(model, -1800.25 + 0.5 * i)[0].lock_wait is None) for i in range(6)]
    assert flips == [False, True, False, True, False, True]


def test_each_batch_is_a_short_transaction_with_its_own_xid(model):
    a, b = _views(model, -1800.25)
    assert a.xact_start == pytest.approx(-1800.5) and b.xact_start == pytest.approx(-1801.0)
    assert a.xid != b.xid
    a2, b2 = _views(model, -1799.75)
    assert a2.xact_start == pytest.approx(-1800.5) and a2.xid == a.xid      # 拿到锁后接着跑同一批
    assert b2.xact_start == pytest.approx(-1800.0) and b2.xid > b.xid
    held = {(h.locktype, h.xid_of) for h in b.held}
    assert ("transactionid", "explicit:RB") in held and ("relation", "") in held


def test_lead_in_solo_and_after_until(model):
    a, b = _views(model, -2099.8)                        # 引子:B 刚开跑就等 A 那一批提交
    assert b.lock_wait.xid_of == "explicit:RA" and b.wait_start == pytest.approx(-2100 + PRE)
    assert b.xact_start == -2100.0 and a.lock_wait is None and a.xact_start == pytest.approx(-2100.0)
    a, b = _views(model, -2300.2)                        # B 还没来:A 独跑,一批 0.5 秒
    assert b is None and a.lock_wait is None and a.xact_start == pytest.approx(-2300.5)
    a, b = _views(model, 1300.3)                         # A 跑完断开,B 独跑
    assert a is None and b.lock_wait is None and b.xact_start == pytest.approx(1300.0)


# -- 死锁 ----------------------------------------------------------------------

def test_deadlock_period_both_wait_then_victim_redoes(model):
    rel = model.actors.relays[0]
    assert [(d.k, d.victim) for d in rel.deadlocks] == [(1796, "RA")]
    assert rel.deadlocks[0].error_at == pytest.approx(DL_ERR)
    a, b = _views(model, -1200.8)
    assert a.lock_wait.xid_of == "explicit:RB" and b.lock_wait.xid_of == "explicit:RA" and b.sql_id == UPD
    assert b.wait_start == pytest.approx(DL_ERR - STALL)
    a, b = _views(model, -1200.45)                       # 报错回滚、重做第一行后照样排队
    assert b.lock_wait is None and a.lock_wait.xid_of == "explicit:RB"
    assert a.wait_start == pytest.approx(DL_ERR + relay.ERROR_TAIL_S + PRE)


def test_batches_after_a_deadlock_shift_by_the_stall(model):
    rel = model.actors.relays[0]
    assert rel.start_of(1797) == pytest.approx(DL_START + E + STALL)
    assert rel.index_at(-1000.25) == 2197
    a, b = _views(model, -1000.25)
    assert a.lock_wait is None and b.wait_start == pytest.approx(-1000.3 + PRE)


def test_deadlock_victim_statements_only_in_history(model):
    st = _state(model, 0.0)
    hist = [r for r in st.statement_history(-1300.0, 0.0) if r.pid == PID_A]
    assert sorted(r.sql_id for r in hist) == [INS, NEXT]
    for r in hist:
        assert r.extra.get("error") == "deadlock detected" and r.duration_ms >= 1000.0
        assert r.lock_ms == pytest.approx(r.duration_ms) and r.finish == pytest.approx(DL_ERR, abs=1e-3)
    assert not [r for r in st.executions(-2400.0, 0.0) if r.sql_id in (INS, NEXT)]


def test_asp_samples_see_both_directions(model):
    st = _state(model, 0.0)
    rows = realtime_asp.pair_rows(st, [-1800.25, -1799.75, -1799.25])
    dirs = {(r.view.pid, r.blocker.pid) for r in rows}
    assert dirs == {(PID_A, PID_B), (PID_B, PID_A)}
    assert all(r.lock.locktype == "transactionid" for r in rows)


# -- 外壳步骤与嵌套语句 ------------------------------------------------------------

def test_shell_steps_do_not_add_active_time(model, tmp_path_factory):
    plain = _load(tmp_path_factory, "relay-noshell", shell=False)
    with_shell = aggregates._active_seconds(model.actors, "db-primary", -2400.0, 0.0)
    without = aggregates._active_seconds(plain.actors, "db-primary", -2400.0, 0.0)
    assert without[0] - with_shell[0] == pytest.approx(2400.0 + 2100.0)
    st = _state(model, 1300.0)
    shells = [r for r in st.executions(-2400.0, 1300.0) if r.sql_id == CALL and r.pid == PID_A]
    assert len(shells) == 1 and shells[0].extra.get("shell") is True
    assert st._exec_sum("ms", -2400.0, 1300.0, sql_id=CALL) >= 3600_000.0     # 语句级照算
    others = sum(r.duration_ms for r in st.executions(-2400.0, 1300.0)
                 if r.pid not in (PID_A, PID_B) and not job_body.is_shell(r))
    assert st._exec_sum("ms", -2400.0, 1300.0) == pytest.approx(others)        # 库级跳过外壳


def test_shell_step_waits_are_not_counted(tmp_path_factory):
    mixed = _load(tmp_path_factory, "relay-shellmix", nested=False)
    d = tmp_path_factory.mktemp("relay-shellmix2")
    text = WORLD.replace("SHELL", "shell: true, wait: {mix: {cpu: 0.5, DataFileRead: 0.5}}").replace("NESTED", "")
    (d / "world.yaml").write_text("question_clock: '10:00:00'\n" + text, encoding="utf-8")
    with_mix = WorldModel.load(d, BASE)
    w = lambda m: aggregates.wait_totals(m.workload, m.actors, "db-primary", {}, -2400.0, 0.0)  # noqa: E731
    assert w(with_mix).get("DataFileRead") == w(mixed).get("DataFileRead")


def test_nested_sql_is_not_double_counted_in_waits_and_time_model(model, tmp_path_factory):
    flat = _load(tmp_path_factory, "relay-flat", nested=False)
    a, b = -1800.0, 0.0
    lock = lambda m: aggregates.wait_totals(m.workload, m.actors, "db-primary", {}, a, b)["transactionid"].time_us  # noqa: E731
    assert lock(flat) - lock(model) == pytest.approx(100 * 1800 * 0.9 * 1000.0, rel=1e-3)
    db = lambda m: aggregates.time_model(m.workload, m.actors, "db-primary", a, b)["DB_TIME"]  # noqa: E731
    assert db(flat) - db(model) == pytest.approx(100 * 1800 * 1.0 * 1000.0, rel=1e-3)
    st = _state(model, 0.0)
    assert st.sql_window(st.sql_by_id(NEXT), "lock_ms", a, b) == pytest.approx(100 * 1800 * 0.9, rel=0.1)   # 语句级照算


# -- 不写 relays 不变;写错报错 ------------------------------------------------------

def test_world_without_relays_is_unchanged(tmp_path_factory):
    m = _load(tmp_path_factory, "relay-none", relays=False)
    assert m.actors.relays == ()
    a, b = _views(m, -1800.25)
    assert a.lock_wait is None and b.lock_wait is None and a.xact_start is None


@pytest.mark.parametrize("patch, needle", [
    (("sessions: [RA, RB]", "sessions: [RA, RX]"), "RX"),
    (("sessions: [RA, RB]", "sessions: [RA, RA]"), "两个不同"),
    (("first: RB", "first: RC"), "first"),
    (("stall: 0.7", "stall: 1.5"), "stall"),
    (("victim: RA", "victim: RZ"), "victim"),
    (("batch_s: 0.5", "batch_s: 0"), "batch_s"),
    (("until: T+20m", "until: T-40m"), "until"),
    (("backend_start: T-40m,", "backend_start: T-40m, xid: 9881000001,"), "xact / xid"),
])
def test_bad_relay_is_rejected(tmp_path_factory, patch, needle):
    d = tmp_path_factory.mktemp("relay-bad")
    text = WORLD.replace("SHELL", "shell: true").replace("NESTED", "").replace(*patch)
    (d / "world.yaml").write_text("question_clock: '10:00:00'\n" + text, encoding="utf-8")
    with pytest.raises(WorldError, match=needle):
        WorldModel.load(d, BASE)
