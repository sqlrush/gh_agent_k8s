"""回放 · 库内新能力(replay/PLATFORM.md「库内新能力」):备库不可达、复制槽积压、归档失败、写事务卡住。

  - instances[].down_at:那一刻起这台实例连不上(JDBC 连接失败的原文、HTTP 400),之前照常;主库复制视图里没有它,
    同步备名单里只有它时剩下的备库仍是 Async;平台上这台主机 fault、该节点监控无数据;写错载入时就报;
  - replication_slots(顶层写法,与 replication.slots 合在一起):不活跃的逻辑槽 restart_lsn 停住,保留量 = 停住以来
    WAL 生成量的积分;health.wal_slots、平台复制槽指标、数据盘的 WAL 目录同源;
  - archive.failing_from:失败次数只增不减、最后失败时刻不晚于此刻、未归档的积压随 WAL 增长并进 WAL 目录;
    失败期间结束的每晚全量备份失败(归档日志不连续)、可恢复时间段止于归档停住处、平台巡检「归档状态」不通过;
    health.archive_status 与之同源,技能(gaussdb-health 归档进度)照真实解析报 ARCHIVE_LAG / ARCHIVE_FORCE_RECYCLE;
  - quiesce writes: true:写事务停跑后库级提交不再增长;平台 TPS = 提交 + 回滚的增量,与库内两次计数之差一致。
"""
import pathlib
import sys

import pytest

_AGENT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_AGENT))
sys.path.insert(0, str(_AGENT / "skills" / "gaussdb-health" / "scripts"))

from common.grmp.registry import Registry  # noqa: E402
from grmp_middleware.grmp_mock.replay import check, check_world, timespec, world  # noqa: E402
from grmp_middleware.grmp_mock.replay.backend import BackendHttpError  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import archive  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import health_repl as hr  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import load as load_mod  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_backup as pb  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_disk as pdisk  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_inspect as pi  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_metrics as pm  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_nodes as pn  # noqa: E402
from grmp_middleware.grmp_mock.replay.model.instance import format_lsn  # noqa: E402
from grmp_middleware.grmp_mock.replay.projectors import load_all  # noqa: E402
from grmp_middleware.grmp_mock.replay.run import make_backend, run_one  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State, WorldModel  # noqa: E402
from grmp_middleware.grmp_mock.replay.world import WorldError  # noqa: E402

import archstatus  # noqa: E402

ROOT = _AGENT.parent
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
ANCHOR = 1764900000.0
REG = Registry()
PROJ = load_all()
MB = 1024.0 * 1024.0
GIB = 1024.0 ** 3
TPS = "rds400_gaussv5_total_counter"
SLOT_MB = "rds192_replication_slot_wal_log_size"

DOWN_WORLD = """
question_clock: "10:20:00"
instances:
  - {name: db-standby1, down_at: T-5m}
quiesce:
  - {writes: true, from: T-5m}
crowds:
  - id: sync_waiters
    app: trade-svc
    on_pool: trade-svc
    count: [[T-5m, 0], [T-4m50s, 180]]
    sql: [{id: 1021684732, weight: 1}]
    wait: {event: wait wal sync}
"""

SLOT_WORLD = """
question_clock: "09:00:00"
replication_slots:
  - {name: cdc_slot, type: logical, database: coredb, inactive_since: T-5d}
"""

ARCHIVE_WORLD = """
question_clock: "08:30:00"
archive: {failing_from: T-27h, reason: 归档目标空间不足}
"""

RECYCLE_WORLD = """
question_clock: "08:30:00"
archive: {failing_from: T-27h, reason: 归档目标空间不足, force_recycle_at: T-3h}
"""


def _dir(tmp_path_factory, name: str, text: str) -> pathlib.Path:
    d = tmp_path_factory.mktemp(name.lower()) / name
    d.mkdir()
    (d / "world.yaml").write_text(text, encoding="utf-8")
    return d


def _backend(path: pathlib.Path):
    return make_backend(path, BASE, 0.0, anchor=ANCHOR)


def _at(be, spec: str):
    be.clock._at = timespec.at(spec, be.model.doc.question_clock)  # noqa: SLF001 —— 同 run.py
    return be


def _st(be, inst: str = "db-primary", db: str = "postgres") -> State:
    return State(be.model, inst, be.clock.now(), db, be.clock.local, "")


def _t(be, spec: str) -> float:
    return timespec.at(spec, be.model.doc.question_clock)


@pytest.fixture(scope="module")
def down_dir(tmp_path_factory):
    return _dir(tmp_path_factory, "DOWNX", DOWN_WORLD)


@pytest.fixture(scope="module")
def down(down_dir):
    return _backend(down_dir)


@pytest.fixture(scope="module")
def slot(tmp_path_factory):
    return _backend(_dir(tmp_path_factory, "SLOTX", SLOT_WORLD))


@pytest.fixture(scope="module")
def arch(tmp_path_factory):
    return _backend(_dir(tmp_path_factory, "ARCHX", ARCHIVE_WORLD))


@pytest.fixture(scope="module")
def recycle(tmp_path_factory):
    return _backend(_dir(tmp_path_factory, "RECYX", RECYCLE_WORLD))


def _compile(base_model, **sections):
    raw = dict(base_model.doc.raw)
    raw.update(sections)
    return WorldModel(world.compile_doc(raw))


# -- instances[].down_at ------------------------------------------------------------------

def test_down_standby_refuses_connections_from_down_at_on(down):
    before = run_one(_at(down, "T-6m"), "health.overview", {}, "db-standby1", "postgres", REG)
    assert before["data"]
    with pytest.raises(BackendHttpError) as exc:
        run_one(_at(down, "T"), "health.overview", {}, "db-standby1", "postgres", REG)
    assert exc.value.status == 400
    assert "db-standby1" not in str(exc.value) and "dn_6002" in str(exc.value)
    assert "The connection attempt failed." in str(exc.value)
    assert run_one(_at(down, "T"), "health.overview", {}, "db-standby2", "postgres", REG)["data"]


def test_primary_replication_view_loses_the_down_standby(down):
    before = PROJ["health.replication"](_st(_at(down, "T-6m")), {})
    assert {r["application_name"]: r["sync_state"] for r in before} == {"dn_6002": "Sync", "dn_6003": "Async"}
    after = PROJ["health.replication"](_st(_at(down, "T")), {})
    assert {r["application_name"]: r["sync_state"] for r in after} == {"dn_6003": "Async"}
    slots = {r["slot_name"]: r for r in PROJ["health.wal_slots"](_st(_at(down, "T")), {})}
    assert slots["dn_6002"]["active"] == "false" and slots["dn_6003"]["active"] == "true"


def test_down_standby_is_a_faulted_host_without_metrics(down):
    st = _st(_at(down, "T"))
    view = pn.node_view(st, "dn_6002", st.t)
    assert view.host_status == pn.HOST_FAULT and not view.up
    x = pm.last_point(st, "dn_6002", "cpu_usage", st.t)
    assert pm.sample(st, "dn_6002", "cpu_usage", x) is None
    assert pm.sample(st, "dn_6003", "cpu_usage", x) is not None


def test_sync_waiters_are_visible_sessions_waiting_on_wal_sync(down):
    st = _st(_at(down, "T"), db="coredb")
    waiting = [v for v in st.sessions if v.kind == "crowd" and v.app == "trade-svc"]
    assert len(waiting) == 160 and all(v.active for v in waiting)      # 借连接池的人群受该池连接数(160)封顶
    assert {v.wait.status for v in waiting} == {"wait wal sync"}


@pytest.mark.parametrize("raw,message", [
    ([{"name": "db-primary", "down_at": "T-5m"}], "down_at 只能写在备库上"),
    ([{"name": "db-standby1", "down_at": "T-5m", "down_mode": "crash"}], "down_mode 只能是"),
    ([{"name": "db-standby1", "down_at": "T+bad"}], "down_at 写法不对"),
])
def test_bad_down_at_is_rejected_on_load(down, raw, message):
    insts = [dict(i) for i in down.model.doc.raw["instances"]]
    for patch in raw:
        hit = next(i for i in insts if i["name"] == patch["name"])
        hit.update(patch)
    with pytest.raises(WorldError, match=message):
        _compile(down.model, instances=insts)


def test_down_at_conflicting_with_a_later_streaming_state_is_rejected(down):
    repl = dict(down.model.doc.raw["replication"])
    repl["standbys"] = dict(repl["standbys"], dn_6002={"states": [["T-1m", "Streaming"]]})
    with pytest.raises(WorldError, match="之后的复制状态不能再是 Streaming"):
        _compile(down.model, replication=repl)


def test_refused_mode_is_an_abnormal_host_and_a_refused_connection(down):
    insts = [dict(i) for i in down.model.doc.raw["instances"]]
    next(i for i in insts if i["name"] == "db-standby1").update(down_mode="refused")
    m = _compile(down.model, instances=insts)
    from grmp_middleware.grmp_mock.replay.backend import unreachable_message
    msg = unreachable_message(m.doc.instance("db-standby1"), 8000)
    assert "Connection to 10.0.0.10:8000 refused" in msg
    st = State(m, "db-primary", 0.0, "postgres", down.clock.local)
    assert pn.node_view(st, "dn_6002", 0.0).host_status == pn.HOST_ABNORMAL


# -- quiesce writes: true:写事务卡住,TPS 两边同源 ------------------------------------------

def test_writes_quiesce_stops_commits_and_platform_tps_matches_db_counters(down):
    st = _st(_at(down, "T"))
    commit = st.sql_by_id(1021684732)
    assert load_mod.is_write(commit) and commit.rate(_t(down, "T-1m")) == 0.0
    assert commit.rate(_t(down, "T-10m")) > 1000.0
    for spec in ("T-10m", "T-1m"):
        x = pm.last_point(st, "dn_6001", TPS, _t(down, spec))
        tps = pm.sample(st, "dn_6001", TPS, x)
        span = float(pm.step_for(TPS, 1))
        a, b = st.db_cum("commits", None, x - span), st.db_cum("commits", None, x)
        rb = st.im.rollback.value(x) - st.im.rollback.value(x - span)
        assert abs(tps - ((b - a) + rb) / span) < 0.02, spec
    early = pm.sample(st, "dn_6001", TPS, pm.last_point(st, "dn_6001", TPS, _t(down, "T-10m")))
    late = pm.sample(st, "dn_6001", TPS, pm.last_point(st, "dn_6001", TPS, _t(down, "T-1m")))
    assert late < early * 0.01


def test_reads_keep_running_while_writes_are_stuck(down):
    st = _st(_at(down, "T"))
    reads = [s for s in st.sqls if s.kind == "select" and not load_mod.is_write(s) and s.rate(_t(down, "T-10m")) > 0]
    assert reads and all(s.rate(_t(down, "T-1m")) > 0 for s in reads)


def test_quiesce_item_needs_a_selector(down):
    with pytest.raises(WorldError, match="tables / writes / apps 至少一样"):
        _compile(down.model, quiesce=[{"from": "T-5m"}])


# -- 复制槽积压 ------------------------------------------------------------------------------

def test_abandoned_logical_slot_freezes_and_retains_integrated_wal(slot):
    st = _st(_at(slot, "T"))
    rows = {r["slot_name"]: r for r in PROJ["health.wal_slots"](st, {})}
    cdc = rows["cdc_slot"]
    assert cdc["active"] == "false" and cdc["slot_type"] == "logical"
    frozen = hr.align(st.im.primary_lsn(_t(slot, "T-5d")))
    assert abs(cdc["lag_bytes"] - (hr.align(st.im.primary_lsn(st.t)) - frozen)) < 3 * MB
    later = {r["slot_name"]: r for r in PROJ["health.wal_slots"](_st(_at(slot, "T+90s")), {})}["cdc_slot"]
    assert later["restart_lsn"] == cdc["restart_lsn"]
    grown = later["lag_bytes"] - cdc["lag_bytes"]
    assert abs(grown - (st.im.primary_lsn(st.t + 90.0) - st.im.primary_lsn(st.t))) < 64


def test_slot_retention_feeds_platform_metric_and_disk(slot):
    st = _st(_at(slot, "T"))
    x = pm.last_point(st, "dn_6001", SLOT_MB, st.t)
    held = pdisk.slot_retained_bytes(st, x)
    assert held > 50 * GIB
    assert abs(pm.sample(st, "dn_6001", SLOT_MB, x) - held / MB) < 0.01
    assert pdisk.wal_dir_bytes(st, x) == pytest.approx(held + pdisk.SEGMENT_BYTES)
    plain = WorldModel.load(ROOT / "eval" / "harbor" / "scenarios" / "LCK-3", BASE)
    pst = State(plain, "db-primary", x, "postgres", slot.clock.local)
    assert pdisk.usage_pct(st, x) > pdisk.usage_pct(pst, x) + 1.0
    sb = pn.node_state(st, "dn_6002", x)
    assert pdisk.slot_retained_bytes(sb, x) == 0.0                    # 槽只在主库


def test_slot_names_must_be_unique_across_both_spellings(slot):
    extra = [{"name": "dn_6002", "type": "logical", "database": "coredb"}]
    with pytest.raises(WorldError, match="复制槽重名"):
        _compile(slot.model, replication_slots=list(slot.model.doc.raw["replication_slots"]) + extra)


# -- 归档失败 --------------------------------------------------------------------------------

def test_archive_status_counts_and_backlog_move_forward(arch):
    m = arch.model
    a0, a1 = archive.status(m, _t(arch, "T")), archive.status(m, _t(arch, "T+90s"))
    assert a0.failing and a1.failing
    assert a1.failed_count > a0.failed_count > 27 * 60 * 3 * 0.9
    assert a0.last_failed_time <= _t(arch, "T") and a1.last_failed_time > a0.last_failed_time
    assert a0.archived_pos == a1.archived_pos and a1.lag_bytes > a0.lag_bytes
    im = m.instances[m.doc.primary().name]
    generated = im.primary_lsn(_t(arch, "T")) - im.primary_lsn(_t(arch, "T-27h"))
    assert abs(a0.lag_bytes - generated) <= archive.SEGMENT_BYTES
    assert a0.last_failed_wal == archive.wal_name(a0.archived_pos)


def test_archive_backlog_goes_into_the_wal_directory(arch):
    st = _st(_at(arch, "T"))
    lag = archive.status(arch.model, st.t).lag_bytes
    assert pdisk.archive_backlog_bytes(st, st.t) == pytest.approx(lag, abs=8)
    assert pdisk.wal_dir_bytes(st, st.t) >= lag


def test_nightly_backups_fail_while_archiving_is_broken(arch):
    st = _st(_at(arch, "T"))
    start = _t(arch, "T-27h")
    fulls = [b for b in pb.backups_at(st, st.t) if b.type == pb.FULL]
    after = [b for b in fulls if b.end is not None and b.end > start and b.end <= st.t]
    before = [b for b in fulls if b.end is not None and b.end < start]
    assert len(after) >= 1 and all(b.status == pb.FAILED and b.reason == pb.ARCHIVE_BROKEN for b in after)
    assert before and before[-1].status == pb.SUCCESS


def test_restore_window_stops_where_archiving_stopped(arch):
    st = _st(_at(arch, "T"))
    windows = pb.restore_windows(st, st.t)
    assert windows
    end = windows[-1][1]
    start = _t(arch, "T-27h")
    seg_fill = archive.SEGMENT_BYTES / max(1.0, st.im.wal.rate.value(start))
    assert start - seg_fill - 1.0 <= end <= start + 1.0


def test_platform_inspection_flags_the_archive(arch):
    st = _st(_at(arch, "T"))
    runs = pi.runs_at(st, st.t)
    assert runs
    item = next(r for r in runs[0].results if r.item.key == "archive_status")
    assert item.status == pi.ABNORMAL and "归档目标空间不足" in item.result


def test_health_archive_status_projection_matches_the_model(arch):
    st = _st(_at(arch, "T"))
    rows = PROJ["health.archive_status"](st, {})
    assert len(rows) == 1
    r = rows[0]
    a = archive.status(arch.model, st.t)
    assert r["archive_lsn"] == format_lsn(a.archived_pos) and r["current_lsn"] == format_lsn(a.current_pos)
    assert r["lag_bytes"] == a.lag_bytes and r["force_recycle_warn"] == 0
    wire = run_one(arch, "health.archive_status", {}, "db-primary", "postgres", REG)["data"]
    checks = archstatus.check_rows(wire)
    codes = {f.code for c in checks for f in archstatus.findings_of(c)}
    assert codes == {"ARCHIVE_LAG"}


def test_health_archive_status_errors_on_a_standby(arch):
    with pytest.raises(BackendHttpError) as exc:
        run_one(_at(arch, "T"), "health.archive_status", {}, "db-standby1", "postgres", REG)
    assert exc.value.status == 400


def test_force_recycle_turns_on_the_warning_and_cuts_a_permanent_gap(recycle):
    st = _st(_at(recycle, "T"))
    wire = run_one(recycle, "health.archive_status", {}, "db-primary", "postgres", REG)["data"]
    assert wire[0]["force_recycle_warn"] == "1"
    codes = {f.code for c in archstatus.check_rows(wire) for f in archstatus.findings_of(c)}
    assert "ARCHIVE_FORCE_RECYCLE" in codes
    assert archive.permanent_gaps(st) and archive.permanent_gaps(st)[0][1] is None
    early = _st(_at(recycle, "T-4h"))
    assert PROJ["health.archive_status"](early, {})[0]["force_recycle_warn"] == 0


@pytest.mark.parametrize("raw,message", [
    ({"reason": "x"}, "要写 failing_from"),
    ({"failing_from": "T-1h", "until": "T-2h"}, "until 要晚于 failing_from"),
    ({"failing_from": "T-1h", "retry_s": 0}, "retry_s 要在 1–3600 秒之间"),
    ({"failing_from": "T-1h", "bogus": 1}, "认不出的键 bogus"),
    ({"failing_from": "T-1h", "force_recycle_at": "T-2h"}, "force_recycle_at 要落在归档失败期间"),
])
def test_bad_archive_section_is_rejected_on_load(arch, raw, message):
    with pytest.raises(WorldError, match=message):
        _compile(arch.model, archive=raw)


# -- 一致性检查(check_world)---------------------------------------------------------------------

CHECK_SCRIPTS = ("health.replication", "health.wal_slots", "health.archive_status", "health.overview",
                 "diag.asp_*", "diag.stmt_hist_series")


def test_check_finds_nothing_in_the_down_world(down_dir):
    out = check.Checker(down_dir, BASE, CHECK_SCRIPTS, ["db-primary", "db-standby1"]).run(("T", "T+90s"))
    assert [f.line() for f in out.findings] == []
    assert sum(1 for e in out.expected_errors if e.startswith("db-standby1 ")) == out.runs // 2


def _cross(st, got):
    seen = []
    check_world.cross(st, got, lambda script, kind, detail: seen.append((script, kind)))
    return seen


def test_check_world_catches_inconsistent_rows(down, arch):
    st = _st(_at(arch, "T"))
    arch_row = {"archive_lsn": "10/1000000", "current_lsn": "10/1800000", "lag_bytes": "8388608"}
    good = {"health.archive_status": [arch_row],
            "health.wal_slots": [{"slot_name": "s", "current_lsn": "10/1800000", "restart_lsn": "10/1000000",
                                  "lag_bytes": "8388608", "active": "true"}]}
    assert _cross(st, good) == []
    bad = {"health.archive_status": [dict(good["health.archive_status"][0], lag_bytes="1")],
           "health.wal_slots": [dict(good["health.wal_slots"][0], lag_bytes="2")],
           "diag.asp_wait_series": [{"minute_ts": "m", "sample_rows": "3", "sample_points": "6", "avg_active": "0.70"}]}
    assert {k for _s, k in _cross(st, bad)} == {"归档", "复制槽", "走势"}
    dst = _st(_at(down, "T"), inst="db-standby1")
    assert ("health.overview", "不可达") in _cross(dst, {"health.overview": [{"x": "1"}]})
    pst = _st(_at(down, "T"))
    assert ("health.replication", "不可达") in _cross(pst, {"health.replication": [{"application_name": "dn_6002"}]})


def test_check_world_catches_an_archive_position_going_back(arch):
    seen = []
    rows = lambda pos: {"health.archive_status": [{"archive_lsn": pos, "force_recycle_warn": "0"}]}  # noqa: E731
    check_world.across(arch.model, "db-primary", [("T", rows("10/2000000")), ("T+90s", rows("10/1000000"))],
                       lambda *a: seen.append(a))
    assert [a[2] for a in seen] == ["单调"]
