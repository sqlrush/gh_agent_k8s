"""回放引擎:人群按周期轮换请求(应用超时取消、新请求补进)与长尾 shifts 的应用 / 增删改过滤。"""
import pathlib
import sys
import time

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from grmp_middleware.grmp_mock.replay.clock import SceneClock  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State, WorldModel  # noqa: E402
from grmp_middleware.grmp_mock.replay.world import WorldError  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"

_HOLDER = """
question_clock: '10:20:00'
sessions:
  - id: H
    pid: 140216014532608
    app: batch-svc
    backend_start: T-30m
    xact: {begin: T-20m}
    xid: 9881234567
    steps: [{at: T-19m50s, sql: 2240718853, end: T-19m49s}]
    locks: [{relation: acct.t_acct_bal, mode: RowExclusiveLock, at: T-20m}]
crowds:
  - id: w
    app: trade-svc
    on_pool: trade-svc
    count: [[T-15m, 0], [T-14m50s, 40], [T+1h, 40]]
    %s
    sql: [{id: 3418865390, weight: 1}]
    wait: {lock: {xid_of: "explicit:H", mode: ShareLock}}
"""


def _model(tmp_path, body):
    (tmp_path / "world.yaml").write_text(body, encoding="utf-8")
    return WorldModel.load(tmp_path, BASE)


def _state(model, t):
    return State(model, "db-primary", t, "coredb", SceneClock(time.time()).local)


def _members(st):
    return [v for v in st.sessions if v.tags.get("crowd") == "w"]


def test_crowd_without_cycle_keeps_waiting_since_arrival(tmp_path):
    st = _state(_model(tmp_path, _HOLDER % ""), 0.0)
    ages = [st.t - v.query_start for v in _members(st)]
    assert len(ages) == 40
    assert min(ages) >= 14 * 60 + 49                       # 都从 14 分 50 秒前一直等到现在


def test_crowd_cycle_restarts_requests_within_period(tmp_path):
    m = _model(tmp_path, _HOLDER % "cycle: 30s")
    st = _state(m, 0.0)
    views = _members(st)
    assert len(views) == 40
    ages = [st.t - v.query_start for v in views]
    assert all(0.0 <= a < 30.0 for a in ages)
    assert max(ages) > 25.0 and min(ages) < 5.0             # 相位错开,不是一起超时
    for v in views:                                          # 等锁起点、事务起点跟着这次请求走
        assert v.wait_start == pytest.approx(v.query_start)
        assert v.xact_start == pytest.approx(v.query_start)
        assert v.lock_wait is not None and v.lock_wait.since == pytest.approx(v.query_start)


def test_crowd_cycle_keeps_pool_identity_and_is_deterministic(tmp_path):
    m = _model(tmp_path, _HOLDER % "cycle: 30s")
    a = {v.pid: v.query_start for v in _members(_state(m, 0.0))}
    b = {v.pid: v.query_start for v in _members(_state(m, 0.0))}
    later = {v.pid: v.query_start for v in _members(_state(m, 45.0))}
    assert a == b
    assert set(later) == set(a)                              # 借的是同一批连接
    assert all(later[p] > a[p] for p in a)                   # 45 秒后每个成员都已换成新请求


def test_crowd_cycle_blockers_point_to_holder(tmp_path):
    st = _state(_model(tmp_path, _HOLDER % "cycle: 30s"), 0.0)
    holder = st.session_by_pid(140216014532608)
    assert st.locks.blocked_count(holder.key) == 40
    waiting = [r for r in st.locks.waiting() if r.session.tags.get("crowd") == "w"]
    assert len(waiting) == 40
    assert {st.locks.blocker(r).pid for r in waiting} == {140216014532608}


def test_crowd_cycle_rejects_non_positive(tmp_path):
    with pytest.raises(WorldError):
        _model(tmp_path, _HOLDER % "cycle: 0s")


_TAIL = """
question_clock: '10:20:00'
tail:
  shifts:
    - {from: T-10m, apps: [trade-svc, order-svc], dml: true, scale: {rate: 0.05}}
"""


def test_tail_shift_filters_by_app_and_dml(tmp_path):
    m = _model(tmp_path, _TAIL)
    st = _state(m, 0.0)
    tails = [s for s in m.workload.sqls if (getattr(s, "extra", None) or {}).get("tail")]
    assert tails
    dml = ("INSERT", "UPDATE", "DELETE")
    hit = [s for s in tails if s.app in ("trade-svc", "order-svc") and s.text.lstrip().upper().startswith(dml)]
    miss = [s for s in tails if s not in hit]
    assert hit and miss
    for s in hit:
        assert s.rate(st.t) == pytest.approx(s.rate(-3600.0) * 0.05, rel=1e-3, abs=1e-4)
    for s in miss:
        assert s.rate(st.t) == pytest.approx(s.rate(-3600.0), rel=1e-9)


def test_tail_shift_without_filter_scales_all(tmp_path):
    m = _model(tmp_path, _TAIL.replace("apps: [trade-svc, order-svc], dml: true, ", ""))
    st = _state(m, 0.0)
    tails = [s for s in m.workload.sqls if (getattr(s, "extra", None) or {}).get("tail")]
    assert all(s.rate(st.t) == pytest.approx(s.rate(-3600.0) * 0.05, rel=1e-3, abs=1e-4) for s in tails)


def _tails(model):
    return [s for s in model.workload.sqls if (getattr(s, "extra", None) or {}).get("tail")]


def test_tail_shift_ms_scales_whole_call_and_keeps_components(tmp_path):
    """scale 里写 ms:单次整体乘系数,多出来的记在「其余」(如排队等 CPU),各分项不变。"""
    m = _model(tmp_path, _TAIL.replace("apps: [trade-svc, order-svc], dml: true, scale: {rate: 0.05}",
                                       "scale: {ms: 1.2}"))
    st = _state(m, 0.0)
    tails = _tails(m)
    assert tails
    for s in tails:
        assert s.per_call(st.t, "ms") == pytest.approx(s.per_call(-3600.0, "ms") * 1.2, rel=1e-3)
        for comp in ("cpu_ms", "io_ms", "lock_ms", "lwlock_ms", "net_ms"):
            assert s.per_call(st.t, comp) == pytest.approx(s.per_call(-3600.0, comp), rel=1e-9, abs=1e-9)
        assert s.rate(st.t) == pytest.approx(s.rate(-3600.0), rel=1e-9)


def test_tail_shift_ms_with_component_adds_component_delta(tmp_path):
    m = _model(tmp_path, _TAIL.replace("apps: [trade-svc, order-svc], dml: true, scale: {rate: 0.05}",
                                       "scale: {ms: 1.1, lock_ms: 2.0}"))
    st = _state(m, 0.0)
    for s in _tails(m):
        base_ms, base_lock = s.per_call(-3600.0, "ms"), s.per_call(-3600.0, "lock_ms")
        assert s.per_call(st.t, "lock_ms") == pytest.approx(base_lock * 2.0, rel=1e-3, abs=1e-4)
        assert s.per_call(st.t, "ms") == pytest.approx(base_ms * 1.1 + base_lock, rel=1e-3, abs=2e-4)


def test_tail_shift_ms_rejects_non_positive(tmp_path):
    with pytest.raises(WorldError):
        _model(tmp_path, _TAIL.replace("apps: [trade-svc, order-svc], dml: true, scale: {rate: 0.05}",
                                       "scale: {ms: 0}"))


def _txid_wait(model, t):
    w = _state(model, t).wait_totals(t).get("transactionid")
    return (w.count, w.max_us) if w else (0.0, 0.0)


def test_crowd_cycle_counts_each_request_in_wait_totals(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    plain = _model(tmp_path / "a", _HOLDER % "")
    cyc = _model(tmp_path / "b", _HOLDER % "cycle: 30s")
    p0, p1 = _txid_wait(plain, -600.0), _txid_wait(plain, 0.0)
    c0, c1 = _txid_wait(cyc, -600.0), _txid_wait(cyc, 0.0)
    extra = (c1[0] - c0[0]) - (p1[0] - p0[0])
    assert extra == pytest.approx(40 * 600 / 30, rel=0.02)   # 40 人 × 10 分钟 ÷ 30 秒,每次重发记一次等待
    assert p1[1] >= 14 * 60 * 1e6                            # 不轮换:单次最长从到达一直等到现在
    assert c1[1] <= 30 * 1e6 + 1                             # 轮换:单次最长不超过一个周期


@pytest.mark.parametrize("anchor", [1796783845.6417558, 1765158000.123456, 1765158017.987654321, 1765158033.3,
                                    1765158040.642])
def test_asp_minute_label_is_the_samples_own_minute(anchor):
    """diag.asp_app_series 的 minute_ts(截到秒)要正好是样本所在那一分钟的 HH:MM:00,不能因锚点小数秒早一分钟。"""
    from types import SimpleNamespace
    from grmp_middleware.grmp_mock.replay.model.history_asp import minute_floor
    from grmp_middleware.grmp_mock.replay.projectors.wdr_common import sec
    st = SimpleNamespace(local=SceneClock(anchor, now_fn=lambda: anchor).local)
    for t in [-1102.0 + 10.0 * k for k in range(18)]:
        label = sec(st, minute_floor(st, t))
        loc = st.local(t)
        assert (label.hour, label.minute, label.second) == (loc.hour, loc.minute, 0), (t, label, loc)
