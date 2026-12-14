"""回放 · v1.7.0 新增白名单 SQL 的投影与主机运行态(replay/PLATFORM.md「库内新能力」)。

  - diag.asp_wait_series / diag.asp_sql_series:与 diag.asp_app_series 同一批 gs_asp 样本(model/history_asp):
    每分钟的采样时刻数相同、按等待事件 / 语句摊开的行数之和 = 按应用的行数之和;在 CPU 上的记 none,等锁的记锁类型;
    按语句的只取时段内采样最多的前 top 条,某分钟一条都没采到给 sql_id = 0 的一行;拐点模块(common/inspect/onset_series)
    能照真实解析读出序列;
  - diag.stmt_hist_series:statement_history 按开始时刻的分钟归桶,条数 / 慢语句数 / 耗时之和与执行历史逐条相加一致;
    备库上读 statement_history 回 400(与其余读它的脚本同一口径);
  - health.archive_status:归档正常时落后不到一个段、不报发现;
  - env.os_runtime:platform.metrics.host_extra(库外负荷)记进 BUSY / SYS / IOWAIT 与换页字节,与平台主机曲线同源,
    各计数只增不减;不影响库内时间模型。
"""
import datetime
import decimal
import pathlib
import sys

import pytest

_AGENT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_AGENT))
sys.path.insert(0, str(_AGENT / "skills" / "gaussdb-health" / "scripts"))

from common.grmp.registry import Registry  # noqa: E402
from common.inspect import onset_series  # noqa: E402
from grmp_middleware.grmp_mock.replay import timespec, world  # noqa: E402
from grmp_middleware.grmp_mock.replay.backend import BackendHttpError  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import env_host, host_extra  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import history_asp as ha  # noqa: E402
from grmp_middleware.grmp_mock.replay.projectors import load_all  # noqa: E402
from grmp_middleware.grmp_mock.replay.run import make_backend, run_one  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State, WorldModel  # noqa: E402

import archstatus  # noqa: E402

ROOT = _AGENT.parent
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
LCK3 = ROOT / "eval" / "harbor" / "scenarios" / "LCK-3"
ANCHOR = 1764900000.0
REG = Registry()
PROJ = load_all()
MB = 1024.0 * 1024.0
FMT = "%Y-%m-%d %H:%M:%S"


@pytest.fixture(scope="module")
def lck3():
    return make_backend(LCK3, BASE, 0.0, anchor=ANCHOR)


def _at(be, spec: str):
    be.clock._at = timespec.at(spec, be.model.doc.question_clock)  # noqa: SLF001 —— 同 run.py
    return be


def _st(be, inst: str = "db-primary", db: str = "postgres") -> State:
    return State(be.model, inst, be.clock.now(), db, be.clock.local, "")


def _window(be, a: str, b: str, **extra) -> dict:
    qc = be.model.doc.question_clock
    lo, hi = be.clock.local(timespec.at(a, qc)), be.clock.local(timespec.at(b, qc))
    return dict({"begin_time": lo.strftime(FMT), "end_time": hi.strftime(FMT), "limit": "2000"}, **extra)


def _scene(st, text: str) -> float:
    return st.scene_of(datetime.datetime.strptime(text, FMT))


class _Runner:
    """拐点模块要的取数器:按脚本名在回放后端上跑(与 GRMP 取回的一样是文字)。"""

    def __init__(self, be, inst="db-primary"):
        self.be, self.inst = be, inst

    def run(self, script, params=None):
        p = {k: str(v) for k, v in (params or {}).items()}
        return run_one(self.be, script, p, self.inst, "postgres", REG)["data"]


# -- diag.asp_wait_series ------------------------------------------------------------------

def test_wait_series_rows_add_up_to_the_app_series(lck3):
    be = _at(lck3, "T+10s")
    st = _st(be)
    p = _window(be, "T-15m", "T")
    rows = PROJ["diag.asp_wait_series"](st, p)
    a, b = _scene(st, p["begin_time"]), _scene(st, p["end_time"])
    by_app = {st.local(m).strftime(FMT): (pts, sum(apps.values())) for m, pts, apps in ha.minute_series(st, a, b, None)}
    by_wait = {}
    for r in rows:
        key = r["minute_ts"].strftime(FMT)
        pts, total = by_wait.get(key, (r["sample_points"], 0))
        assert pts == r["sample_points"]
        by_wait[key] = (pts, total + r["sample_rows"])
        assert isinstance(r["avg_active"], decimal.Decimal) and r["avg_active"].as_tuple().exponent == -2
        assert float(r["avg_active"]) == pytest.approx(r["sample_rows"] / r["sample_points"], abs=0.005)
    assert by_wait == by_app and by_wait


def test_wait_series_shows_the_lock_storm_and_cpu_as_none(lck3):
    be = _at(lck3, "T+10s")
    rows = PROJ["diag.asp_wait_series"](_st(be), _window(be, "T-15m", "T"))
    events = {r["wait_event"] for r in rows}
    assert "none" in events and "relation" in events
    after = [r for r in rows if r["wait_event"] == "relation" and r["minute_ts"].strftime("%H:%M") >= "09:51"]
    assert after and max(r["sample_rows"] / r["sample_points"] for r in after) > 100


def test_wait_series_order_and_limit(lck3):
    be = _at(lck3, "T+10s")
    rows = PROJ["diag.asp_wait_series"](_st(be), _window(be, "T-15m", "T"))
    keys = [(r["minute_ts"], -r["sample_rows"], r["wait_event"]) for r in rows]
    assert keys == sorted(keys)
    few = PROJ["diag.asp_wait_series"](_st(be), _window(be, "T-15m", "T", limit="5"))
    assert few == rows[:5]


def test_onset_module_parses_the_wire_rows(lck3):
    be = _at(lck3, "T+10s")
    p = _window(be, "T-30m", "T")
    got = onset_series.collect(_Runner(be), p["begin_time"], p["end_time"])
    keys = {s.key for s in got.series}
    assert "active_sessions" in keys
    assert "relation" in got.waits and got.sqls


def test_wait_series_on_a_standby_reads_the_primary_samples(lck3):
    be = _at(lck3, "T+10s")
    p = _window(be, "T-10m", "T")
    prim = run_one(be, "diag.asp_wait_series", p, "db-primary", "postgres", REG)["data"]
    stby = run_one(be, "diag.asp_wait_series", p, "db-standby1", "postgres", REG)["data"]
    assert prim == stby and prim


# -- diag.asp_sql_series -------------------------------------------------------------------

def test_sql_series_keeps_only_the_top_statements(lck3):
    be = _at(lck3, "T+10s")
    st = _st(be)
    rows = PROJ["diag.asp_sql_series"](st, _window(be, "T-15m", "T", top="3"))
    ids = {r["sql_id"] for r in rows if r["sql_id"] != 0}
    assert 1 <= len(ids) <= 3
    for r in rows:
        if r["sql_id"] == 0:
            assert r["sample_rows"] == 0 and r["query_sample"] == ""
        else:
            assert st.sql_by_id(r["sql_id"]) is not None and 0 < len(r["query_sample"]) <= 80
    waits = {r["minute_ts"]: r["sample_points"] for r in PROJ["diag.asp_wait_series"](st, _window(be, "T-15m", "T"))}
    assert {r["minute_ts"]: r["sample_points"] for r in rows} == waits
    keys = [(r["minute_ts"], -r["sample_rows"], r["sql_id"]) for r in rows]
    assert keys == sorted(keys)


def test_sql_series_top_is_by_samples_over_the_whole_window(lck3):
    be = _at(lck3, "T+10s")
    st = _st(be)
    wide = PROJ["diag.asp_sql_series"](st, _window(be, "T-15m", "T", top="50"))
    totals = {}
    for r in wide:
        if r["sql_id"]:
            totals[r["sql_id"]] = totals.get(r["sql_id"], 0) + r["sample_rows"]
    best = sorted(totals, key=lambda k: (-totals[k], k))[:2]
    two = PROJ["diag.asp_sql_series"](st, _window(be, "T-15m", "T", top="2"))
    assert {r["sql_id"] for r in two if r["sql_id"]} == set(best)


# -- diag.stmt_hist_series -----------------------------------------------------------------

def test_stmt_hist_series_buckets_statement_history_by_start_minute(lck3):
    be = _at(lck3, "T+10s")
    st = _st(be)
    p = _window(be, "T-2h", "T")
    rows = PROJ["diag.stmt_hist_series"](st, p)
    assert rows
    a, b = _scene(st, p["begin_time"]), _scene(st, p["end_time"])
    recs = [r for r in st.statement_history(a, st.t) if a <= r.start <= b]
    assert sum(r["stmt_cnt"] for r in rows) == len(recs)
    slow = sum(1 for r in recs if r.duration_ms >= 1000.0)
    assert sum(r["slow_cnt"] for r in rows) == slow
    total_us = sum(int(r.duration_ms * 1000) for r in recs)
    assert abs(sum(float(r["total_ms"]) for r in rows) - total_us / 1000.0) < 0.01 * len(rows) + 0.01
    mins = [r["minute_ts"] for r in rows]
    assert mins == sorted(mins) and len(set(mins)) == len(mins)
    for r in rows:
        assert abs(float(r["avg_ms"]) * r["stmt_cnt"] - float(r["total_ms"])) <= 0.01 * r["stmt_cnt"] + 0.01


def test_stmt_hist_series_wire_and_standby_error(lck3):
    be = _at(lck3, "T+10s")
    p = _window(be, "T-2h", "T")
    data = run_one(be, "diag.stmt_hist_series", p, "db-primary", "postgres", REG)["data"]
    assert data and all(len(r["minute_ts"]) == 19 and r["minute_ts"].endswith(":00") for r in data)
    assert all("." in r["avg_ms"] and len(r["avg_ms"].split(".")[1]) == 2 for r in data)
    with pytest.raises(BackendHttpError) as exc:
        run_one(be, "diag.stmt_hist_series", p, "db-standby1", "postgres", REG)
    assert exc.value.status == 400


# -- health.archive_status(归档正常)--------------------------------------------------------

def test_archive_status_in_a_healthy_world(lck3):
    be = _at(lck3, "T+10s")
    rows = run_one(be, "health.archive_status", {}, "db-primary", "postgres", REG)["data"]
    assert len(rows) == 1
    r = rows[0]
    assert r["force_recycle_warn"] == "0" and 0 <= int(r["lag_bytes"]) < 16 * MB
    assert r["archive_node"] == "dn_6001"
    assert not [f for c in archstatus.check_rows(rows) for f in archstatus.findings_of(c)]


# -- env.os_runtime 带上库外负荷 ------------------------------------------------------------

def _os(st) -> dict:
    return {r["name"]: float(r["value"]) for r in PROJ["env.os_runtime"](st, {})}


@pytest.fixture(scope="module")
def busy(lck3):
    raw = dict(lck3.model.doc.raw)
    plat = dict(raw.get("platform") or {})
    plat["metrics"] = dict(plat.get("metrics") or {},
                           host_extra=[{"node": "dn_6001", "from": "T-1h", "cpu_pct": 40, "read_mbps": 420}])
    return WorldModel(world.compile_doc(dict(raw, platform=plat)))


def test_os_runtime_includes_host_extra_load(lck3, busy):
    t0, t1 = -600.0, 0.0
    plain = [_os(State(lck3.model, "db-primary", t, "postgres", lck3.clock.local)) for t in (t0, t1)]
    extra = [_os(State(busy, "db-primary", t, "postgres", lck3.clock.local)) for t in (t0, t1)]
    cores = plain[0]["NUM_CPUS"]
    d_busy = (extra[1]["BUSY_TIME"] - extra[0]["BUSY_TIME"]) - (plain[1]["BUSY_TIME"] - plain[0]["BUSY_TIME"])
    want = 0.40 * cores * 600.0 * env_host.CS
    assert want * 0.8 <= d_busy <= want * 1.2
    d_sys = (extra[1]["SYS_TIME"] - extra[0]["SYS_TIME"]) - (plain[1]["SYS_TIME"] - plain[0]["SYS_TIME"])
    assert d_sys == pytest.approx(d_busy * host_extra.EXTRA_SYS_SHARE, rel=0.25)
    d_in = (extra[1]["VM_PAGE_IN_BYTES"] - extra[0]["VM_PAGE_IN_BYTES"]) - \
        (plain[1]["VM_PAGE_IN_BYTES"] - plain[0]["VM_PAGE_IN_BYTES"])
    assert d_in == pytest.approx(420.0 * MB * 600.0, rel=1e-6)
    assert extra[1]["LOAD"] > plain[1]["LOAD"] + 0.3 * cores


def test_os_runtime_with_host_extra_stays_monotonic(busy, lck3):
    prev = None
    for t in (-4000.0, -3600.0, -3590.0, -1800.0, -10.0, 0.0, 90.0):
        cur = _os(State(busy, "db-primary", t, "postgres", lck3.clock.local))
        if prev is not None:
            for k in ("BUSY_TIME", "USER_TIME", "SYS_TIME", "IOWAIT_TIME", "IDLE_TIME", "VM_PAGE_IN_BYTES"):
                assert cur[k] >= prev[k], (k, t)
        prev = cur


def test_host_extra_does_not_touch_the_db_time_model(busy, lck3):
    a = State(lck3.model, "db-primary", 0.0, "postgres", lck3.clock.local).time_model()
    b = State(busy, "db-primary", 0.0, "postgres", lck3.clock.local).time_model()
    assert a == b
    other = [_os(State(m, "db-standby1", 0.0, "postgres", lck3.clock.local)) for m in (lck3.model, busy)]
    assert other[0]["BUSY_TIME"] == other[1]["BUSY_TIME"]
