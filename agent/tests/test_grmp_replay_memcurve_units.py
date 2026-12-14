"""回放 · 明确会话步骤的执行内存写成曲线(steps[].mem_mb 写折线 / 阶梯):会话内存随曲线走、峰值取步骤里到此刻
为止的最大值、执行部分照常按 memvac.sql_mem 拆上下文、动态峰值认曲线的拐点、执行历史记这次执行的峰值;
常数写法与不写 mem_mb 的行为不变;曲线写错在载入时报错。"""
import pathlib
import sys
import time

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from grmp_middleware.grmp_mock.replay.clock import SceneClock  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import memvac_ctx, memvac_mem  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State, WorldModel  # noqa: E402
from grmp_middleware.grmp_mock.replay.world import WorldError  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
JOIN, SORT, SHORT = 3920000001, 3920000002, 3920000003
PID_R, PID_K, PID_C = 140231999990016, 140231999991040, 140231999992064
MB = 1024 * 1024
R_BASE, R_FROM, R_TO, T_FROM, T_TO = 5.0, 65.0, 15640.0, -1200.0, 90.0

WORLD = """
question_clock: '10:00:00'
memory: {max_process_mb: 49152, max_dynamic_mb: 32742, max_shared_mb: 15617, shared_used_mb: 15208,
         shared_ctx_mb: 12350, other_used_mb: 1074}
sqls:
  - {id: 3920000001, text: "SELECT f.transfer_id, t.txn_id FROM trade.t_transfer f JOIN acct.t_acct_txn t ON t.acct_no = f.to_acct",
     app: report-svc, kind: select, diurnal: false, load: [{from: start, rate: 0, ms: 1}]}
  - {id: 3920000002, text: "SELECT branch_no, count(*) FROM rpt.t_mc_daily GROUP BY branch_no ORDER BY branch_no",
     app: batch-svc, kind: select, diurnal: false, load: [{from: start, rate: 0, ms: 1}]}
  - {id: 3920000003, text: "SELECT count(*) FROM rpt.t_mc_daily", app: report-svc, kind: select, diurnal: false,
     load: [{from: start, rate: 0, ms: 1}]}
sessions:
  - {id: R, pid: 140231999990016, app: report-svc, user: rpt_user, client: 10.18.6.99, backend_start: T-22m, mem_mb: 5.0,
     steps: [{at: T-20m, sql: 3920000001, end: T+10m, mem_mb: RCURVE}]}
  - {id: K, pid: 140231999991040, app: batch-svc, user: batch_user, client: 10.31.18.99, backend_start: T-30m, mem_mb: 5.0,
     steps: [{at: T-25m, sql: 3920000002, end: T-5m, mem_mb: 70}]}
  - {id: C, pid: 140231999992064, app: report-svc, user: rpt_user, client: 10.18.6.98, backend_start: T-16m, mem_mb: 5.0,
     steps: [{at: T-15m, sql: 3920000003, end: T-10m, mem_mb: {step: [[T-15m, 30], [T-12m, 90], [T-11m, 40]]}}]}
memvac:
  sql_mem:
    "3920000001":
      contexts:
        - {name: ExecutorState, parent: PortalHeapMemory, mb: 33.8}
        - {name: HashTableContext, parent: "HashJoin_{pid}", mb: 96.0}
        - {name: HashBatchContext, parent: HashTableContext, share: 1.0}
"""
RCURVE = "[[T-20m, 65], [T+1m30s, 15640]]"


def _load(tmp_path_factory, name, rcurve=RCURVE):
    d = tmp_path_factory.mktemp(name)
    (d / "world.yaml").write_text(WORLD.replace("RCURVE", rcurve), encoding="utf-8")
    return WorldModel.load(d, BASE)


@pytest.fixture(scope="module")
def model(tmp_path_factory):
    return _load(tmp_path_factory, "memcurve")


def _state(m, t):
    return State(m, "db-primary", t, "coredb", SceneClock(time.time()).local)


def _view(m, t, pid):
    return next((v for v in m.activity.at("db-primary", t) if v.pid == pid), None)


def _mem(m, t, pid):
    return next(s for s in memvac_mem.session_mems(_state(m, t)) if s.view.pid == pid)


def _r_at(t):
    return R_FROM + (R_TO - R_FROM) * (min(t, T_TO) - T_FROM) / (T_TO - T_FROM)


# -- 会话内存随曲线走 --------------------------------------------------------------

@pytest.mark.parametrize("t", [-1200.0, -900.0, -600.0, 0.0, 60.0])
def test_running_step_memory_follows_the_curve(model, t):
    v = _view(model, t, PID_R)
    assert v.state == "active" and v.sql_id == JOIN
    assert v.mem_mb == pytest.approx(_r_at(t))


def test_memory_stays_at_the_last_point_until_the_step_ends(model):
    assert _view(model, 300.0, PID_R).mem_mb == pytest.approx(R_TO)
    after = _view(model, 700.0, PID_R)
    assert after.state == "idle" and after.mem_mb == pytest.approx(R_BASE)
    before = _view(model, -1250.0, PID_R)
    assert before.state == "idle" and before.mem_mb == pytest.approx(R_BASE)


def test_growing_session_is_counted_in_the_dynamic_account(model):
    st = _state(model, 0.0)
    mems = memvac_mem.session_mems(st)
    r = next(s for s in mems if s.view.pid == PID_R)
    assert r.used_mb == round(_r_at(0.0)) and r.peak_mb == r.used_mb
    assert r.exec_mb == pytest.approx(_r_at(0.0) - R_BASE)
    assert memvac_mem.dynamic_used_mb(st) == pytest.approx(12350 + sum(s.mem_mb for s in mems))


# -- 峰值 ------------------------------------------------------------------------

def test_session_peak_is_the_curve_maximum_so_far(model):
    assert _mem(model, -600.0, PID_R).peak_mb == round(_r_at(-600.0))
    assert _mem(model, 300.0, PID_R).peak_mb == round(R_TO)
    ended = _mem(model, 700.0, PID_R)
    assert ended.used_mb == round(R_BASE) and ended.peak_mb == round(R_TO)


def test_step_curve_peak_only_counts_what_already_happened(model):
    c_early = _mem(model, -800.0, PID_C)            # T-13m20s:阶梯还在 30,后面的 90 还没到
    assert c_early.used_mb == 30 and c_early.peak_mb == 30
    c_mid = _mem(model, -630.0, PID_C)              # T-10m30s:已过 90 那一段,回到 40
    assert c_mid.used_mb == 40 and c_mid.peak_mb == 90


def test_dynamic_peak_remembers_the_plateau_after_the_session_finishes(model):
    st = _state(model, 900.0)
    assert memvac_mem.dynamic_used_mb(st) < 12350 + R_TO
    assert memvac_mem.dynamic_peak_mb(st) >= 12350 + R_TO


# -- 上下文 ----------------------------------------------------------------------

def test_execution_part_is_split_into_the_configured_contexts(model):
    st = _state(model, 0.0)
    r = next(s for s in memvac_mem.session_mems(st) if s.view.pid == PID_R)
    ctxs = memvac_ctx.session_contexts(st, r)
    assert sum(c.total for c in ctxs) == r.total_bytes
    by = {c.name: c for c in ctxs}
    assert by["HashTableContext"].total == round(96.0 * MB) and by["ExecutorState"].total == round(33.8 * MB)
    assert by["HashBatchContext"].total == r.exec_bytes - round(96.0 * MB) - round(33.8 * MB)


# -- 常数写法、执行历史 -------------------------------------------------------------

def test_constant_step_memory_is_unchanged(model):
    k = _mem(model, -600.0, PID_K)
    assert k.view.mem_mb == pytest.approx(70.0) and k.peak_mb == 70
    assert _view(model, -100.0, PID_K).mem_mb == pytest.approx(5.0)


def test_history_records_the_peak_of_a_finished_curve_step(model):
    st = _state(model, 0.0)
    recs = {r.pid: r for r in st.statement_history(-3600.0, 0.0) if r.pid in (PID_K, PID_C)}
    assert recs[PID_C].mem_mb == pytest.approx(90.0 - R_BASE)
    assert recs[PID_K].mem_mb == pytest.approx(70.0 - R_BASE)


@pytest.mark.parametrize("bad, needle", [
    ("[[T-20m, 65], [T-25m, 900]]", "mem_mb"),
    ("{step: oops}", "mem_mb"),
    ("[[T-20m]]", "mem_mb"),
])
def test_bad_memory_curve_is_rejected(tmp_path_factory, bad, needle):
    with pytest.raises(WorldError, match=needle):
        _load(tmp_path_factory, "memcurve-bad", rcurve=bad)
