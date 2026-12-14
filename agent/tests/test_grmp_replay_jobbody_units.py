"""回放 · 带过程体的定时作业(jobs[].body,replay/model/job_body.py):内层记录首尾相接、CALL 时长 = 内层之和、
库级不重复计、运行中的会话显示 CALL 正文加内层 sql_id;不写 body 的作业行为不变。
connect: per_run(每次运行一条新连接)见 test_grmp_replay_jobconnect_units.py。"""
import pathlib
import sys
import time

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from grmp_middleware.grmp_mock.replay.clock import SceneClock  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import aggregates, job_body  # noqa: E402
from grmp_middleware.grmp_mock.replay.model.actors import Actors  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State, WorldModel  # noqa: E402
from grmp_middleware.grmp_mock.replay.world import WorldError  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
CALL, STEP_A, STEP_B, PLAIN = 3900000001, 3900000002, 3900000003, 3900000004
JOB_PID, PLAIN_PID = 140219999990016, 140219999991040
RUN = -3600.0                      # 今天这次(第 3 次)从 T-1h 起:A 100 秒,B 400 秒,共 500 秒

WORLD = """
params:
  instr_unique_sql_track_type: all
sqls:
  - {id: 3900000001, text: "CALL batch.p_jb_daily()", app: batch-svc, kind: call, load: [{from: start, rate: 0, ms: 300000}]}
  - id: 3900000002
    text: "UPDATE batch.t_batch_ctl SET status = '2' WHERE batch_date = $1"
    app: batch-svc
    load: [{from: start, rate: 0, ms: 100000, cpu_ms: 60000, io_ms: 40000, blks_read: 1000, blks_hit: 5000, rows: 10}]
  - id: 3900000003
    text: "SELECT count(*) FROM batch.t_batch_ctl WHERE status = $1"
    app: batch-svc
    load: [{from: start, rate: 0, ms: 200000, cpu_ms: 20000, io_ms: 180000, blks_read: 9000, blks_hit: 100, rows: 1}]
  - {id: 3900000004, text: "SELECT max(batch_id) FROM batch.t_batch_ctl", app: batch-svc,
     load: [{from: start, rate: 0, ms: 35000, rows: 1}]}
jobs:
  - id: jb
    pid: 140219999990016
    app: batch-svc
    sql: 3900000001
    first: T-3d1h
    every: 1d
    body:
      - {sql: 3900000002, dur: 100}
      - {sql: 3900000003, durations: [200, 400]}
  - {id: plain, pid: 140219999991040, app: batch-svc, sql: 3900000004, first: T-5h, every: 1h, durations: [30, 40],
     wait: {mix: {cpu: 0.5, DataFileRead: 0.5}}}
"""


@pytest.fixture(scope="module")
def model(tmp_path_factory):
    d = tmp_path_factory.mktemp("jobbody")
    (d / "world.yaml").write_text("question_clock: '10:00:00'\n" + WORLD, encoding="utf-8")
    return WorldModel.load(d, BASE)


def _state(m, t):
    return State(m, "db-primary", t, "coredb", SceneClock(time.time()).local)


def _job(m, jid):
    return next(j for j in m.actors.jobs if j.id == jid)


def _run_records(st, a=RUN - 1, b=RUN + 900):
    return sorted((r for r in st.executions(a, b) if r.pid == JOB_PID), key=lambda r: (r.start, -r.finish))


def test_body_records_are_contiguous_and_call_equals_body_sum(model):
    recs = _run_records(_state(model, 0.0))
    shell = [r for r in recs if job_body.is_shell(r)]
    inner = [r for r in recs if not job_body.is_shell(r)]
    assert len(shell) == 1 and [r.sql_id for r in inner] == [STEP_A, STEP_B]
    call = shell[0]
    assert call.sql_id == CALL and call.start == RUN and inner[0].start == call.start
    assert inner[0].finish == inner[1].start and inner[1].finish == call.finish            # 首尾相接,逐位相等
    assert call.duration_ms == pytest.approx(sum(r.duration_ms for r in inner)) == pytest.approx(500_000)
    assert all(r.extra.get(job_body.PARENT_KEY) == CALL for r in inner)
    for key in ("cpu_ms", "io_ms", "blks_read", "blks_hit"):                                 # 外壳的分项 = 内层之和
        assert getattr(call, key) == pytest.approx(sum(getattr(r, key) for r in inner))


def test_inner_record_scales_per_call_ratios_by_actual_duration(model):
    b = next(r for r in _run_records(_state(model, 0.0)) if r.sql_id == STEP_B)
    assert b.duration_ms == pytest.approx(400_000)                                          # 第 3 次取 durations[1]
    assert (b.cpu_ms, b.io_ms, b.blks_read, b.blks_hit) == pytest.approx((40_000, 360_000, 18_000, 200))
    assert b.rows == pytest.approx(1)


def test_statement_level_counts_both_layers(model):
    st = _state(model, 0.0)
    win = lambda sid: st.sql_window(st.sql_by_id(sid), "ms", RUN - 1, 0.0)                 # noqa: E731
    assert win(CALL) == pytest.approx(500_000)
    assert (win(STEP_A), win(STEP_B)) == pytest.approx((100_000, 400_000))
    hist = [r for r in st.statement_history(RUN - 1, 0.0) if r.pid == JOB_PID]
    assert sorted(r.sql_id for r in hist) == sorted([CALL, STEP_A, STEP_B])


def test_db_level_skips_the_shell(model):
    a, b = RUN - 1, RUN + 900
    st = _state(model, b)
    others = sum(r.duration_ms for r in st.executions(a, b) if r.pid != JOB_PID)
    others_blks = sum(r.blks_read for r in st.executions(a, b) if r.pid != JOB_PID)
    load_ms = sum(st.model.workload.cum(s, "ms", st.stats_reset, b) - st.model.workload.cum(s, "ms", st.stats_reset, a)
                  for s in st.sqls)
    db_ms = st.db_cum("ms", t=b) - st.db_cum("ms", t=a) - load_ms - others
    assert db_ms == pytest.approx(500_000, rel=1e-6)                                        # 不是 CALL + 内层 = 1,000,000
    load_blks = sum(st.model.workload.cum(s, "blks_read", st.stats_reset, b)
                    - st.model.workload.cum(s, "blks_read", st.stats_reset, a) for s in st.sqls)
    blks = st.db_cum("blks_read", t=b) - st.db_cum("blks_read", t=a) - load_blks - others_blks
    assert blks == pytest.approx(1000 + 18_000, rel=1e-6)


def test_time_model_counts_the_run_once_with_inner_cpu(model):
    job = _job(model, "jb")
    with_job = Actors(explicit=(), crowds=(), jobs=(job,), background=())
    empty = Actors(explicit=(), crowds=(), jobs=(), background=())
    a, b = RUN - 1, RUN + 900
    tm = aggregates.time_model(model.workload, with_job, "db-primary", a, b)
    tm0 = aggregates.time_model(model.workload, empty, "db-primary", a, b)
    assert tm["DB_TIME"] - tm0["DB_TIME"] == pytest.approx(500e6)
    assert tm["CPU_TIME"] - tm0["CPU_TIME"] == pytest.approx((60_000 + 40_000) * 1000.0)
    assert tm["DATA_IO_TIME"] - tm0["DATA_IO_TIME"] == pytest.approx((40_000 + 360_000) * 1000.0)
    half = aggregates.time_model(model.workload, with_job, "db-primary", a, RUN + 300)       # 进行中按已过的部分
    half0 = aggregates.time_model(model.workload, empty, "db-primary", a, RUN + 300)
    assert half["DB_TIME"] - half0["DB_TIME"] == pytest.approx(300e6)


def test_running_view_shows_call_text_with_inner_sql_id(model):
    def view(t):
        return next(v for v in _state(model, t).sessions if v.pid == JOB_PID)
    call_text = model.sql_text(CALL)
    v1, v2 = view(RUN + 50), view(RUN + 150)
    assert (v1.state, v1.query, v1.sql_id, v1.query_start) == ("active", call_text, STEP_A, RUN)
    assert (v2.state, v2.query, v2.sql_id, v2.query_start) == ("active", call_text, STEP_B, RUN)
    done = view(RUN + 600)
    assert (done.state, done.sql_id, done.query) == ("idle", CALL, call_text)
    assert any(v.pid == JOB_PID and v.sql_id == STEP_B for v in _state(model, RUN + 150).active_sessions_at(RUN + 150))


def test_job_without_body_is_unchanged(model):
    job = _job(model, "plain")
    assert job.body == ()
    assert [job.run(i)[1] - job.run(i)[0] for i in range(3)] == [30, 40, 30]
    st = _state(model, 0.0)
    recs = [r for r in st.executions(-5 * 3600 - 1, 0.0) if r.pid == PLAIN_PID]
    assert len(recs) == 5 and all(r.sql_id == PLAIN and dict(r.extra) == {} for r in recs)
    assert all(r.cpu_ms == pytest.approx(r.duration_ms * 0.5) for r in recs)               # 仍按作业的等待写法拆
    v = next(v for v in _state(model, -3600 + 10).sessions if v.pid == PLAIN_PID)
    assert (v.state, v.sql_id) == ("active", PLAIN)


@pytest.mark.parametrize("spec", [
    {"body": [{"sql": 1, "dur": 1}], "durations": [3]},           # 写了 body 又写 durations
    {"body": []},
    {"body": [{"sql": 1}]},                                       # 缺时长
    {"body": [{"sql": 1, "dur": 0}]},
    {"body": [{"sql": "x", "dur": 1}]},
])
def test_bad_body_is_rejected(spec):
    with pytest.raises(WorldError):
        job_body.parse(spec, "作业 x")


def test_spans_end_exactly_at_total():
    body = job_body.parse({"body": [{"sql": 1, "dur": 0.1}, {"sql": 2, "dur": 0.2}, {"sql": 3, "durations": [0.7, 1.3]}]}, "x")
    for i in range(2):
        sp = job_body.spans(body, i, 1234.5678)
        assert all(sp[k][2] == sp[k + 1][1] for k in range(len(sp) - 1))
        assert sp[-1][2] == 1234.5678 + job_body.total(body, i)
