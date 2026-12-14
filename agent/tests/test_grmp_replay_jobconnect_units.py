"""回放 · 定时作业的连接方式(jobs[].connect,replay/model/actors.py 的 Job.pid_of 等):
connect: per_run 每次运行是一条新连接 —— 线程号、轻量线程号、端口按运行序号变,backend_start 比 CALL 早零点几秒;
会话只在运行期间存在,pg_stat_activity、gs_asp 样本、锁、长事务各视图口径一致;执行记录记的是当次的线程号。
不写 connect 的作业仍是一条长连接,行为不变。"""
import pathlib
import sys
import time

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from grmp_middleware.grmp_mock.replay.clock import SceneClock  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import actors as actors_mod  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import realtime_asp, realtime_locks  # noqa: E402
from grmp_middleware.grmp_mock.replay.model.session_types import thread_id  # noqa: E402
from grmp_middleware.grmp_mock.replay.projectors import health_core  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State, WorldModel  # noqa: E402
from grmp_middleware.grmp_mock.replay.world import WorldError  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
APP = "sched-svc"
CRON_CALL, KEEP_SQL, EOD_CALL, EOD_A, EOD_B = 3900000011, 3900000012, 3900000013, 3900000014, 3900000015
KEEP_PID = 140219999993088
INST = "db-primary"

WORLD = """
params:
  instr_unique_sql_track_type: all
sqls:
  - {id: 3900000011, text: "CALL sched.p_jc_hourly()", app: sched-svc, kind: call, load: [{from: start, rate: 0, ms: 20000}]}
  - {id: 3900000012, text: "SELECT max(batch_id) FROM batch.t_batch_ctl", app: sched-svc,
     load: [{from: start, rate: 0, ms: 30000, rows: 1}]}
  - {id: 3900000013, text: "CALL sched.p_jc_daily()", app: sched-svc, kind: call, load: [{from: start, rate: 0, ms: 120000}]}
  - {id: 3900000014, text: "UPDATE batch.t_batch_ctl SET status = '2' WHERE batch_date = $1", app: sched-svc,
     load: [{from: start, rate: 0, ms: 50000, cpu_ms: 30000, io_ms: 20000}]}
  - {id: 3900000015, text: "SELECT count(*) FROM batch.t_batch_ctl WHERE status = $1", app: sched-svc,
     load: [{from: start, rate: 0, ms: 70000, cpu_ms: 10000, io_ms: 60000}]}
jobs:
  - {id: cron, app: sched-svc, client: 10.31.18.99, sql: 3900000011, first: T-5h30m, every: 1h, durations: [20, 24],
     wait: {mix: {cpu: 0.6, DataFileRead: 0.4}}, connect: per_run}
  - {id: keep, pid: 140219999993088, app: sched-svc, sql: 3900000012, first: T-5h10m, every: 1h, durations: [30]}
  - id: eod
    app: sched-svc
    sql: 3900000013
    first: T-3d2h
    every: 1d
    connect: per_run
    body: [{sql: 3900000014, dur: 50}, {sql: 3900000015, dur: 70}]
"""


@pytest.fixture(scope="module")
def model(tmp_path_factory):
    d = tmp_path_factory.mktemp("jobconnect")
    (d / "world.yaml").write_text("question_clock: '10:00:00'\n" + WORLD, encoding="utf-8")
    return WorldModel.load(d, BASE)


def _state(m, t):
    return State(m, INST, t, "coredb", SceneClock(time.time()).local)


def _job(m, jid):
    return next(j for j in m.actors.jobs if j.id == jid)


def _mine(views, jid):
    return [v for v in views if (v.tags or {}).get("job") == jid]


def _runs(m, jid, a=-3 * 3600.0, b=0.0):
    return _job(m, jid).runs_between(a, b)


def test_each_run_is_a_new_connection(model):
    job = _job(model, "cron")
    seen = []
    for i, s, _e in _runs(model, "cron"):
        views = _mine(_state(model, s + 5).sessions, "cron")
        assert len(views) == 1
        v = views[0]
        assert (v.pid, v.lwtid, v.client_port) == (job.pid_of(i), job.lwtid_of(i), job.port_of(i))
        assert v.pid >= 0x7F0000000000 and v.pid & 0xFFF == 0x700 and v.pid != thread_id("job", "cron")
        assert 0.15 <= s - v.backend_start <= 0.45 and v.query_start == s and v.client_addr == "10.31.18.99"
        seen.append((v.pid, v.client_port, round(s - v.backend_start, 6)))
    assert len(seen) == 3
    assert len({x[0] for x in seen}) == len({x[1] for x in seen}) == len(seen)        # 每次线程号、端口都不同
    assert len({x[2] for x in seen}) > 1                                               # 建连提前量有抖动


def _present(model, t, pid):
    """t 时刻各视图里有没有这条作业会话:pg_stat_activity、gs_asp 快路径、锁图候选、pg_locks、长事务。"""
    st = _state(model, t)
    return {
        "activity": bool(_mine(st.sessions, "cron")),
        "asp_view": bool(_mine(st.active_sessions_at(t), "cron")),
        "asp_count": realtime_asp.asp_counts(st, t).get(APP, 0) == 1,
        "lock_graph": bool(_mine(model.activity.lock_relevant_at(INST, t), "cron")),
        "pg_locks": any((r.session.tags or {}).get("job") == "cron" for r in realtime_locks.pg_locks(st)),
        "long_xact": any(r["pid"] == pid for r in health_core.long_xact(st, {"limit": 1000})),
    }


def test_session_exists_only_while_running_in_every_view(model):
    job = _job(model, "cron")
    i, s, e = _runs(model, "cron")[-1]
    pid = job.pid_of(i)
    assert all(_present(model, s + 5, pid).values()), _present(model, s + 5, pid)
    for t in (s - 0.1, e + 1, s + 1800, 0.0):                                          # 刚连上还没发 CALL、跑完、两次之间
        got = _present(model, t, pid)
        assert not any(got.values()), (t - s, got)


def test_asp_session_samples_follow_each_run(model):
    job = _job(model, "cron")
    runs = _runs(model, "cron")[-2:]
    times = [s + k * 2.0 for _i, s, e in runs for k in range(-5, int((e - s) / 2) + 6)] + [runs[0][2] + 900.0]
    st = _state(model, 0.0)
    for t in times:
        inside = any(s <= t < e for _i, s, e in runs)
        assert (realtime_asp.asp_counts(st, t).get(APP, 0) == 1) is inside
    scan = realtime_asp.SessionScan(st, times)
    for i, s, e in runs:
        view = _mine(_state(model, s + 5).sessions, "cron")[0]
        out = scan.report([view])
        assert len(out) == 1 and out[0].view.pid == job.pid_of(i)
        assert s <= out[0].last < e and out[0].samples == sum(1 for t in times if s <= t < e)


def test_records_carry_the_pid_of_that_run(model):
    st = _state(model, 0.0)
    cron = _job(model, "cron")
    recs = sorted((r for r in st.executions(-5.5 * 3600 - 1, 0.0) if r.sql_id == CRON_CALL), key=lambda r: r.start)
    pids = [cron.pid_of(i) for i, s, _e in cron.runs_between(-5.5 * 3600 - 1, 0.0) if s < 0.0]
    assert len(recs) == 6 and [r.pid for r in recs] == pids and len(set(pids)) == 6
    eod = _job(model, "eod")
    by_run = {}
    for r in st.executions(-3.2 * 86400, 0.0):
        if r.sql_id in (EOD_CALL, EOD_A, EOD_B):
            by_run.setdefault(round(r.finish // 86400), set()).add(r.pid)
    assert all(len(p) == 1 for p in by_run.values())                                  # 外壳和内层同一个会话
    run_pids = {eod.pid_of(i) for i, _s, _e in eod.runs_between(-3.2 * 86400, 0.0)}
    assert set().union(*by_run.values()) <= run_pids and len(by_run) == 4                 # 3 天前起每天一次,含今天


def test_persistent_job_keeps_one_connection(model):
    job = _job(model, "keep")
    assert not job.per_run and {job.pid_of(i) for i in range(5)} == {KEEP_PID}
    i, s, _e = _runs(model, "keep")[-1]
    for t in (s + 5, s + 600):                                                          # 运行中、两次之间(空闲)
        v = _mine(_state(model, t).sessions, "keep")
        assert len(v) == 1 and (v[0].pid, v[0].client_port, v[0].backend_start) == (KEEP_PID, job.port, job.backend_start)
    assert {r.pid for r in _state(model, 0.0).executions(-5 * 3600, 0.0) if r.sql_id == KEEP_SQL} == {KEEP_PID}


@pytest.mark.parametrize("spec", [
    {"connect": "sometimes"},
    {"connect": "per_run", "pid": 140219999994112},                # 每次是新连接,不能写死线程号
    {"connect": "per_run", "port": 41234},
    {"connect": "per_run", "backend_start": "T-1h"},
])
def test_bad_connect_spec_is_rejected(spec):
    with pytest.raises(WorldError):
        actors_mod._connect_mode(spec, "x")                                             # noqa: SLF001


def test_connect_mode_values():
    assert actors_mod._connect_mode({}, "x") is False                                   # noqa: SLF001
    assert actors_mod._connect_mode({"connect": "per_run"}, "x") is True                # noqa: SLF001
    assert actors_mod._connect_mode({"connect": "persistent", "pid": 1}, "x") is False  # noqa: SLF001
