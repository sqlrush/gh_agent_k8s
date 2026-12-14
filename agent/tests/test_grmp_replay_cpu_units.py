"""回放 · 主机忙核数与时间模型同一口径(state.cpu_busy_cores、model/aggregates.actor_cpu_*)。

人群(wait mix 的 cpu 份额)、明确会话的活跃步骤、作业(wait mix 的 cpu 份额)既记进时间模型的 CPU_TIME,
也记进主机忙核数:平台主机 CPU 曲线、env.os_runtime 的 BUSY_TIME 都看得到它们。两个入口共用 aggregates._active_seconds:
  - 时刻入口(actor_cpu_cores)= 同一函数在一个很短的区间上的平均;
  - 区间入口(actor_cpu_seconds)= 时刻入口对时间的积分 = 时间模型 CPU_TIME 里非 SQL 负载的那部分增量。
世界给了 host.cpu_pct 的,忙核数整条按它,人群 / 作业不另加。
"""
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from grmp_middleware.grmp_mock.replay import world  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import aggregates, env_host  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_metrics as pm  # noqa: E402
from grmp_middleware.grmp_mock.replay.run import FixedClock  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State, WorldModel  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
LCK3 = ROOT / "eval" / "harbor" / "scenarios" / "LCK-3"
ANCHOR = 1_765_000_000.0
CPU = "sys001_cpu_usage"
JOB = {"id": "burn", "app": "report-svc", "client": "10.31.21.11", "sql": 2731198806, "first": "T-30m", "every": "1d",
       "durations": [1200], "connect": "per_run", "wait": {"mix": {"cpu": 0.9, "DataFileRead": 0.1}}}
CROWD = {"id": "spin", "app": "query-svc", "count": [["T-20m", 0], ["T-19m59s", 20]], "wait": {"mix": {"cpu": 1.0}},
         "sql": [{"id": 2240718853, "weight": 1}]}
X = -900.0                     # T-15m:作业在跑(T-30m 起 20 分钟),人群 20 个全在 CPU 上
ACTOR_CORES = 0.9 + 20.0


@pytest.fixture(scope="module")
def plain():
    return WorldModel.load(LCK3, BASE)


@pytest.fixture(scope="module")
def busy(plain):
    raw = dict(plain.doc.raw)
    jobs = list(raw.get("jobs") or []) + [JOB]
    crowds = list(raw.get("crowds") or []) + [CROWD]
    return WorldModel(world.compile_doc(dict(raw, jobs=jobs, crowds=crowds)))


def _st(model, t=10.0, inst="db-primary"):
    return State(model, inst, t, "postgres", FixedClock(ANCHOR, t).local)


def test_busy_cores_include_jobs_crowds_and_sessions(plain, busy):
    st, base = _st(busy), _st(plain)
    assert st.actor_cpu_cores(X) - base.actor_cpu_cores(X) == pytest.approx(ACTOR_CORES, abs=1e-6)
    sql_only = st.im.cpu_busy_cores(X, st.sql_cpu_cores(X))
    assert st.cpu_busy_cores(X) == pytest.approx(sql_only + st.actor_cpu_cores(X))
    assert st.cpu_busy_cores(-60.0) - base.cpu_busy_cores(-60.0) == pytest.approx(20.0, abs=1e-6)   # 作业已结束


def test_instant_and_interval_entries_agree_with_the_time_model(busy):
    st = _st(busy)
    a, b = -1500.0, -300.0
    step = 5.0
    sampled = sum(st.actor_cpu_cores(a + (k + 0.5) * step) * step for k in range(int((b - a) / step)))
    exact = st.actor_cpu_seconds(a, b)
    assert sampled == pytest.approx(exact, rel=0.01)
    tm = lambda t: st.time_model(t)["CPU_TIME"]                                         # noqa: E731
    o = st.instance_start
    sql_ms = sum(busy.workload.cum(s, "cpu_ms", o, b) - busy.workload.cum(s, "cpu_ms", o, a)
                 for s in aggregates.top_level(busy.workload.on("db-primary")))
    assert (tm(b) - tm(a)) / 1e6 == pytest.approx(sql_ms / 1000.0 + exact, rel=1e-9)


def test_platform_cpu_curve_sees_the_jobs(plain, busy):
    x = pm.last_point(_st(busy), "dn_6001", CPU, X)
    diff = pm.sample(_st(busy), "dn_6001", CPU, x) - pm.sample(_st(plain), "dn_6001", CPU, x)
    assert diff == pytest.approx(ACTOR_CORES / 64 * 100.0, abs=1.0)
    assert pm.sample(_st(busy), "dn_6002", CPU, x) == pm.sample(_st(plain), "dn_6002", CPU, x)


def test_os_runtime_busy_time_sees_the_jobs(plain, busy):
    def busy_delta(model):
        return env_host.cpu_times(_st(model, X + 60.0), X + 60.0).busy - env_host.cpu_times(_st(model, X), X).busy
    extra = busy_delta(busy) - busy_delta(plain)
    want = ACTOR_CORES * 60.0 * env_host.CS
    assert want * 0.8 <= extra <= want * 1.2


def test_os_runtime_stays_monotonic_with_actor_cpu(busy):
    prev = None
    for t in (-2400.0, -1800.0, -1799.0, -1200.0, -1190.0, -600.0, -10.0, 0.0, 10.0):
        cur = env_host.cpu_times(_st(busy, t), t)
        if prev is not None:
            for k in ("busy", "user", "sys", "iowait", "idle"):
                assert getattr(cur, k) >= getattr(prev, k), (k, t)
        prev = cur


def test_given_cpu_pct_overrides_everything(busy):
    raw = dict(busy.doc.raw)
    host = dict(raw.get("host") or {}, cpu_pct=40)
    m = WorldModel(world.compile_doc(dict(raw, host=host)))
    st = _st(m)
    assert st.cpu_busy_cores(X) == pytest.approx(0.4 * 64)
    assert env_host.cpu_times(st, 10.0).busy > 0
