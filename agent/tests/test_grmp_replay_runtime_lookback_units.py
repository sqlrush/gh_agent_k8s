"""回放 · gs_get_explain 往回找还在跑的语句(projectors/explain.running_view)。

连接池按秒重挑在执行的槽位,一条 1 秒以上的语句在下一秒可能挑不到,运行态计划就成了 NULL。
修法只动 gs_get_explain 的投影:此刻没在执行的连接池连接,往回最多找 RUNTIME_LOOKBACK_S 秒,
最近一次在执行的语句按单次耗时算到现在还没跑完就给它的计划;会话列表不动。

1. 假 State 上逐条核对规则(此刻在执行、非连接池会话、已跑完、最近一次优先、上限 30 秒、不存在);
2. CHG-1 世界(S1 单次约 1.3 s):上一秒在执行、这一秒没挑到的连接,计划与上一秒相同,会话列表仍是空闲。
"""
import pathlib
import sys
from types import SimpleNamespace

import pytest

AGENT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT))

from common.grmp.registry import Registry  # noqa: E402
from grmp_middleware.grmp_mock.replay.backend import ReplayBackend  # noqa: E402
from grmp_middleware.grmp_mock.replay.projectors import explain  # noqa: E402
from grmp_middleware.grmp_mock.replay.run import FixedClock, run_one  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State, WorldModel  # noqa: E402

ROOT = AGENT.parent
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
CHG1 = ROOT / "eval" / "harbor" / "scenarios" / "CHG-1"
ANCHOR = 1_765_000_000.0
INST, DB = "db-primary", "coredb"
S1 = 1923380457
PID = 4242
NOW = 100.0


# -- 1. 假 State ---------------------------------------------------------------------------------

def _view(state="idle", kind="pool", sql_id=0, query_start=None, pid=PID):
    return SimpleNamespace(pid=pid, kind=kind, state=state, sql_id=sql_id, query_start=query_start)


class FakeState:
    """t 时刻的视图 now;history 是 {往回秒数: 视图};sqls 是 {sql_id: 单次毫秒}。记下查过哪些时刻。"""

    def __init__(self, now, history=None, sqls=None):
        self.t = NOW
        self._now = now
        self._history = dict(history or {})
        self._sqls = dict(sqls or {})
        self.asked = []

    def session_by_pid(self, pid):
        return self._now if self._now is not None and self._now.pid == pid else None

    def sessions_at(self, t):
        self.asked.append(t)
        v = self._history.get(round(self.t - t))
        return [v] if v is not None else []

    def sql_by_id(self, sql_id):
        ms = self._sqls.get(sql_id)
        return None if ms is None else SimpleNamespace(per_call=lambda t, key, ms=ms: ms if key == "ms" else 0.0)


def test_active_now_is_used_as_is():
    now = _view("active", sql_id=7, query_start=NOW - 0.1)
    st = FakeState(now, {1: _view("active", sql_id=8, query_start=NOW - 1.2)}, {7: 500.0, 8: 5000.0})
    assert explain.running_view(st, PID) is now
    assert st.asked == []


@pytest.mark.parametrize("kind", ["explicit", "crowd", "job", "background"])
def test_non_pool_sessions_do_not_look_back(kind):
    now = _view("idle in transaction", kind=kind, sql_id=7, query_start=NOW - 30)
    st = FakeState(now, {2: _view("active", kind=kind, sql_id=7, query_start=NOW - 3)}, {7: 60_000.0})
    assert explain.running_view(st, PID) is now
    assert st.asked == []


def test_pool_statement_still_running_is_returned():
    past = _view("active", sql_id=7, query_start=NOW - 3.5)
    st = FakeState(_view(), {3: past}, {7: 5000.0})
    assert explain.running_view(st, PID) is past
    assert st.asked == [NOW - 1, NOW - 2, NOW - 3]


def test_pool_statement_already_finished_keeps_idle_view():
    now = _view()
    st = FakeState(now, {2: _view("active", sql_id=7, query_start=NOW - 2.4)}, {7: 1000.0})
    assert explain.running_view(st, PID) is now


def test_only_the_most_recent_execution_counts():
    """最近一次已跑完,更早那条即便按耗时算没完,也不可能还在这条连接上跑。"""
    now = _view()
    history = {2: _view("active", sql_id=7, query_start=NOW - 2.2), 5: _view("active", sql_id=8, query_start=NOW - 5.1)}
    st = FakeState(now, history, {7: 100.0, 8: 60_000.0})
    assert explain.running_view(st, PID) is now
    assert st.asked == [NOW - 1, NOW - 2]


def test_lookback_is_capped():
    now = _view()
    cap = explain.RUNTIME_LOOKBACK_S
    st = FakeState(now, {cap + 1: _view("active", sql_id=7, query_start=NOW - cap - 1)}, {7: 600_000.0})
    assert explain.running_view(st, PID) is now
    assert len(st.asked) == cap and min(st.asked) == NOW - cap


def test_utility_or_unknown_statement_keeps_idle_view():
    now = _view()
    st = FakeState(now, {1: _view("active", sql_id=0, query_start=NOW - 1.1)}, {})
    assert explain.running_view(st, PID) is now
    st2 = FakeState(now, {1: _view("active", sql_id=9, query_start=NOW - 1.1)}, {})
    assert explain.running_view(st2, PID) is now


def test_unknown_pid_gives_none():
    st = FakeState(None)
    assert explain.running_view(st, PID) is None


# -- 2. CHG-1 世界 ---------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def model():
    return WorldModel.load(CHG1, BASE, ref=FixedClock(ANCHOR, 0.0).local(0))


def _state(model, t):
    backend = ReplayBackend(model, FixedClock(ANCHOR, t), latency=False)
    return backend, State(model, INST, t, DB, backend.clock.local)


def _carried_over(model):
    """找一个整秒 t1:某条连接在 t1 执行 S1、按单次耗时到 t1 + 1 还没跑完,而 t1 + 1 没被挑中。"""
    for t1 in range(10, 60):
        _, st1 = _state(model, float(t1))
        _, st2 = _state(model, float(t1 + 1))
        for v in st1.sessions:
            if v.kind != "pool" or v.state != "active" or v.sql_id != S1:
                continue
            later = st2.session_by_pid(v.pid)
            ends = v.query_start + st1.sql_by_id(S1).per_call(v.query_start, "ms") / 1000.0
            if later is not None and later.state != "active" and ends > t1 + 1:
                return t1, v
    return None, None


def _run(backend, script, pid):
    return run_one(backend, script, {"pid": str(pid)}, INST, DB, Registry())["data"]


def test_world_plan_survives_the_next_second(model):
    t1, v = _carried_over(model)
    assert t1 is not None, "CHG-1 里没找到跨秒的 S1 执行"
    b1, _ = _state(model, float(t1))
    b2, _ = _state(model, float(t1 + 1))
    plan1 = _run(b1, "explain.runtime_plan", v.pid)[0]["plan"]
    plan2 = _run(b2, "explain.runtime_plan", v.pid)[0]["plan"]
    assert plan1 and plan2 == plan1
    sess = _run(b2, "explain.session_by_pid", v.pid)
    assert sess and sess[0]["state"] != "active"                        # 会话列表不动


def test_world_idle_connection_stays_null(model):
    """很久没执行过的连接(往回 30 秒都没在执行)照旧给 NULL。"""
    _, st = _state(model, 30.0)
    backend, _ = _state(model, 30.0)
    for v in sorted(st.sessions, key=lambda x: x.pid):
        if v.kind != "pool" or v.state == "active":
            continue
        if explain._recent_active(st, v.pid) is None:
            assert _run(backend, "explain.runtime_plan", v.pid) == [{"plan": ""}]
            return
    pytest.skip("CHG-1 的 T+30s 没有 30 秒内都没执行过的连接")
