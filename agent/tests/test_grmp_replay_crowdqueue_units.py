"""回放引擎:人群排在同一行上(wait 写 tuple 锁 + behind)—— 队首持这一行的 tuple 锁、等持有方的事务号,其余等队首的 tuple 锁。"""
import pathlib
import sys
import time

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from grmp_middleware.grmp_mock.replay.clock import SceneClock  # noqa: E402
from grmp_middleware.grmp_mock.replay.projectors import lockwait  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State, WorldModel  # noqa: E402
from grmp_middleware.grmp_mock.replay.world import WorldError  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
HOLDER_PID = 140226718340864
ROW = "(41873,7)"

_WORLD = """
question_clock: '10:00:00'
sessions:
  - id: H
    pid: 140226718340864
    app: batch-svc
    backend_start: T-30m
    xact: {begin: T-18m50s}
    xid: 9881234567
    steps: [{at: T-18m50s, sql: 3418865390, end: T-18m49s}]
    locks: [{relation: acct.t_account, mode: RowExclusiveLock, at: T-18m50s}]
crowds:
  - id: q
    app: trade-svc
    on_pool: trade-svc
    count: [[T-18m49s, 0], [T-18m29s, 40], [T+1h, 40]]
    %s
    sql: [{id: 3418865390}]
    wait: %s
"""
_QUEUE = '{lock: {tuple: acct.t_account, row: "%s"}, behind: {xid_of: "explicit:H"}}' % ROW


def _model(tmp_path, cycle="cycle: 60s", wait=_QUEUE):
    (tmp_path / "world.yaml").write_text(_WORLD % (cycle, wait), encoding="utf-8")
    return WorldModel.load(tmp_path, BASE)


def _state(model, t):
    return State(model, "db-primary", t, "coredb", SceneClock(time.time()).local)


def _members(st):
    return sorted((v for v in st.sessions if v.tags.get("crowd") == "q"), key=lambda v: (v.query_start, v.pid))


def _tuple_held(v):
    return [h for h in v.held if h.locktype == "tuple"]


def test_head_holds_tuple_and_waits_on_holder_xid(tmp_path):
    st = _state(_model(tmp_path), 0.0)
    views = _members(st)
    assert len(views) == 40
    head, rest = views[0], views[1:]
    assert head.lock_wait.locktype == "transactionid" and head.lock_wait.mode == "ShareLock"
    assert head.lock_wait.xid_of == "explicit:H"
    held = _tuple_held(head)
    assert len(held) == 1 and held[0].mode == "ExclusiveLock"
    assert (held[0].relation, held[0].xid_of) == ("acct.t_account", ROW)
    assert head.wait.event == "transactionid"
    for v in rest:                                           # 其余排在这一行的 tuple 锁上,手里没有 tuple 锁
        assert v.lock_wait.locktype == "tuple" and v.lock_wait.mode == "ExclusiveLock"
        assert (v.lock_wait.relation, v.lock_wait.xid_of) == ("acct.t_account", ROW)
        assert not _tuple_held(v)
        assert v.wait.event == "tuple"


def test_queue_blockers_chain_up_to_holder(tmp_path):
    st = _state(_model(tmp_path), 0.0)
    g = st.locks
    head = _members(st)[0]
    rows = {r.session.pid: r for r in g.waiting() if r.session.tags.get("crowd") == "q"}
    assert len(rows) == 40
    assert g.blocker(rows[head.pid]).pid == HOLDER_PID       # 队首被持有方挡着(事务号)
    holder_key = st.session_by_pid(HOLDER_PID).key
    assert g.blocked_count(holder_key) == 1                  # 直接挡着 1 个,其余都挂在队首后面
    assert g.blocked_count(head.key) >= 1
    for pid, r in rows.items():
        if pid != head.pid:
            assert g.blocker(r).session.tags.get("crowd") == "q"   # block_sessionid 是排在前面的人群成员
    roots = {g.root_of(r, limit=64).pid for r in rows.values()}
    assert roots == {HOLDER_PID}


def test_pairs_pair_tuple_waiters_with_head(tmp_path):
    st = _state(_model(tmp_path), 0.0)
    head = _members(st)[0]
    out = lockwait.pairs(st, {"limit": 500})
    by_holder = {}
    for r in out:
        by_holder.setdefault(r["holder_pid"], []).append(r)
    assert len(by_holder[head.pid]) == 39 and {r["locktype"] for r in by_holder[head.pid]} == {"tuple"}
    assert [r["waiter_pid"] for r in by_holder[HOLDER_PID]] == [head.pid]
    assert by_holder[HOLDER_PID][0]["locktype"] == "transactionid"
    assert out[0]["waiter_pid"] == head.pid                  # 队首等得最久,排第一


def test_head_rotates_with_cycle_and_is_deterministic(tmp_path):
    m = _model(tmp_path)
    heads = []
    for t in (0.0, 20.0, 40.0, 61.0):
        a, b = _members(_state(m, t)), _members(_state(m, t))
        assert [v.pid for v in a] == [v.pid for v in b]
        assert a[0].lock_wait.locktype == "transactionid"
        assert sum(1 for v in a if v.lock_wait.locktype == "transactionid") == 1
        heads.append(a[0].pid)
    assert len(set(heads)) > 1                               # 队首到点被取消,下一个顶上


def test_queue_without_cycle_head_is_first_arrival(tmp_path):
    st = _state(_model(tmp_path, cycle=""), 0.0)
    views = _members(st)
    first = min(views, key=lambda v: (v.query_start, v.pid))
    assert first.lock_wait.locktype == "transactionid"
    assert st.t - first.query_start >= 18 * 60 + 29


def _window_us(model, event):
    st = _state(model, 0.0)
    w0, w1 = st.wait_totals(-600.0).get(event), st.wait_totals(0.0).get(event)
    return (w1.time_us if w1 else 0.0) - (w0.time_us if w0 else 0.0)


def test_queue_wait_totals_split_tuple_and_xid(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    queue = _model(tmp_path / "a")
    plain = _model(tmp_path / "b", wait='{lock: {tuple: acct.t_account, row: "%s"}}' % ROW)
    assert _window_us(plain, "tuple") == pytest.approx(40 * 600 * 1e6, rel=0.02)   # 不写 behind:40 人都记在 tuple 上
    assert _window_us(queue, "tuple") == pytest.approx(39 * 600 * 1e6, rel=0.02)   # 写了:39 人在 tuple 上
    extra = _window_us(queue, "transactionid") - _window_us(plain, "transactionid")
    assert extra == pytest.approx(1 * 600 * 1e6, rel=0.02)                         # 队首那一份在事务号上


def test_behind_requires_tuple_lock(tmp_path):
    with pytest.raises(WorldError):
        _model(tmp_path, wait='{lock: {relation: acct.t_account}, behind: {xid_of: "explicit:H"}}')
    (tmp_path / "b").mkdir()
    with pytest.raises(WorldError):
        _model(tmp_path / "b", wait='{lock: {tuple: acct.t_account, row: "(1,1)"}, behind: {relation: acct.t_account}}')


def test_capped_integral_handles_crossing_and_jumps():
    from grmp_middleware.grmp_mock.replay.model.crowd_queue import capped_integral
    from grmp_middleware.grmp_mock.replay.series import Curve
    c = Curve(((0.0, 0.0), (10.0, 4.0), (20.0, 4.0), (20.0, 0.0)))
    assert capped_integral(c, 1.0, 0.0, 30.0) == pytest.approx(1.25 + 7.5 + 10.0)
    assert capped_integral(c, 1.0, 5.0, 15.0) == pytest.approx(10.0)
    assert capped_integral(Curve(((0.0, 0.5),), step=True), 1.0, 0.0, 8.0) == pytest.approx(4.0)
    assert capped_integral(c, 1.0, 3.0, 3.0) == 0.0
