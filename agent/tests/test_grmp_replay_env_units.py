"""回放 · env / config / change / session 家族投影器。

在 LCK-3 世界(叠统一环境)的 T+10s 与 T+100s 逐条跑 17 条脚本:不抛异常、列与脚本定义一致、累计值单调、关键语义对;
身份字段与 health 家族一致、两条参数脚本(config.settings 与 env.fingerprint)同一口径;再把结果喂给技能侧真解析器
(env_profile 的指纹 / 参数层 / 版本层 / 主机 / 大表 / 应用连接、role_settings、变更追溯),确认解析不失败、白名单对得上。
另造几个小世界(临时目录,叠在 LCK-3 上)验证参数变更、DDL、作业状态这些剧本可写的事实。
"""
import hashlib
import io
import pathlib
import re
import sys
import types

import pytest
import yaml

AGENT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT))

from common import role_settings  # noqa: E402
from common.env_profile import apps as app_conns  # noqa: E402
from common.env_profile import parsers  # noqa: E402
from common.grmp.registry import Registry  # noqa: E402
from common.grmp.safe_call import SafeResult  # noqa: E402
from common.triage import changes  # noqa: E402
from grmp_middleware.grmp_mock.replay import world  # noqa: E402
from grmp_middleware.grmp_mock.replay.backend import BackendHttpError, ReplayBackend  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import env_host, history_inst  # noqa: E402
from grmp_middleware.grmp_mock.replay.run import FixedClock, run_one  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State, WorldModel  # noqa: E402

ROOT = AGENT.parent
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
LCK3 = ROOT / "eval" / "harbor" / "scenarios" / "LCK-3"
ANCHOR = 1_765_000_000.0
TIMES = (10.0, 100.0)
PRIMARY, STANDBY = "db-primary", "db-standby1"
REG = Registry()
FORBIDDEN = re.compile(r"\b(mock|scenario|test|demo)\b|剧本|题号|故障", re.I)
FP_EXCLUDED = {"application_name", "client_encoding", "DateStyle", "TimeZone", "lc_messages", "lc_monetary",
               "lc_numeric", "lc_time"}

SCRIPTS = {   # 脚本 → (参数, 所在库)
    "env.app_connections": ({"limit": "200"}, "postgres"), "env.fingerprint": ({}, "postgres"),
    "env.obs_coverage": ({}, "postgres"), "env.os_runtime": ({}, "postgres"),
    "env.scheduled_jobs": ({"limit": "50"}, "postgres"), "env.top_tables": ({"limit": "20"}, "coredb"),
    "env.version_probe": ({}, "postgres"), "env.wdr_coverage": ({}, "postgres"),
    "env.wdr_load_series": ({"begin_snap": "{b}", "end_snap": "{e}"}, "postgres"),
    "config.db_role_settings": ({}, "postgres"), "config.settings": ({}, "postgres"),
    "change.config_diff": ({"begin_snap": "{b}", "end_snap": "{e}"}, "postgres"),
    "change.recent_ddl": ({"hours": "24", "limit": "50"}, "coredb"),
    "change.recent_stats": ({"hours": "24", "limit": "50"}, "coredb"),
    "session.active_only": ({"active_only": "true", "limit": "50"}, "postgres"),
    "session.by_user": ({"username": "rpt_user"}, "postgres"),
    "session.top_by": ({"sort_col": "backend_start", "limit": "10"}, "postgres"),
}
MAY_BE_EMPTY = {"config.db_role_settings", "change.config_diff", "change.recent_ddl"}


class World:
    """一个世界、一个时刻、一个实例的回放后端 + 便捷取数。"""

    def __init__(self, model, t, inst=PRIMARY):
        self.t, self.inst = t, inst
        self.log = io.StringIO()
        self.backend = ReplayBackend(model, FixedClock(ANCHOR, t), latency=False, log=self.log)
        self.st = State(model, inst, t, "postgres", self.backend.clock.local)

    def fmt(self, t):
        return self.st.local(t).replace(microsecond=0).strftime("%Y-%m-%d %H:%M:%S")

    def params(self, script):
        raw, db = SCRIPTS[script]
        snaps = self.st.snapshots() if not self.st.is_standby else []
        b, e = (snaps[-25].id, snaps[-1].id) if len(snaps) > 25 else (0, 0)
        return {k: v.format(b=b, e=e) for k, v in raw.items()}, db

    def run(self, script, params=None, db=None):
        p, d = self.params(script) if script in SCRIPTS else ({}, "postgres")
        return run_one(self.backend, script, dict(params if params is not None else p), self.inst, db or d, REG)["data"]

    def safe(self, script, params=None):
        return SafeResult(script=script, ok=True, rows=tuple(self.run(script, params)))


def _model(scenario=LCK3):
    return WorldModel.load(scenario, BASE, ref=FixedClock(ANCHOR, 0.0).local(0))


def _derived(tmp_path, overlay):
    """在 LCK-3 上再叠一层,写进临时目录(不动仓库里的世界文件)。"""
    raw = yaml.safe_load((LCK3 / "world.yaml").read_text(encoding="utf-8"))
    path = tmp_path / "W"
    path.mkdir(exist_ok=True)
    (path / "world.yaml").write_text(yaml.safe_dump(world.merge(raw, overlay), allow_unicode=True), encoding="utf-8")
    return _model(path)


@pytest.fixture(scope="module")
def model():
    return _model()


@pytest.fixture(scope="module")
def worlds(model):
    return {t: World(model, t) for t in TIMES}


@pytest.fixture(scope="module")
def w10(worlds):
    return worlds[10.0]


@pytest.fixture(scope="module")
def sb10(model):
    return World(model, 10.0, STANDBY)


# -- 每条脚本:不抛异常、列一致、不出现不该有的字样 ------------------------------------------

@pytest.mark.parametrize("t", TIMES)
@pytest.mark.parametrize("script", sorted(SCRIPTS))
def test_script_runs_with_declared_columns(worlds, script, t):
    w = worlds[t]
    rows = w.run(script)
    cols = w.backend.columns_for(REG.find(script))
    assert rows or script in MAY_BE_EMPTY, "%s 在 T+%ds 回了空结果" % (script, t)
    assert all(list(r.keys()) == cols for r in rows)
    assert "投影列与脚本定义不一致" not in w.log.getvalue()
    text = " ".join(str(v) for r in rows for v in r.values())
    assert not FORBIDDEN.search(text)


@pytest.mark.parametrize("script", sorted(set(SCRIPTS) - {"env.obs_coverage", "env.version_probe"}))
def test_scripts_run_on_standby(sb10, script):
    rows = sb10.run(script)
    assert all(list(r.keys()) == sb10.backend.columns_for(REG.find(script)) for r in rows)


def test_obs_coverage_reads_unlogged_table_and_fails_on_standby(sb10):
    with pytest.raises(BackendHttpError) as exc:
        sb10.run("env.obs_coverage")
    assert exc.value.status == 400 and "unlogged" in str(exc.value)


# -- 身份:版本、启动时刻、统计重置处处一致;主备参数只差各自的节点名 ------------------------------

def test_identity_fields_agree_across_scripts(w10, sb10):
    fp = w10.run("env.fingerprint")[0]
    probe = {r["item"]: r["val"] for r in w10.run("env.version_probe")}
    st = w10.st
    assert fp["version"] == probe["version"] == st.model.identity.version
    assert fp["start_time"] == probe["start_time"] == w10.fmt(st.instance_start)
    assert fp["stats_reset"] == w10.fmt(st.stats_reset)
    assert (fp["in_recovery"], probe["in_recovery"]) == ("0", "0")
    assert probe["db_now"] == w10.fmt(st.t) and probe["timezone"] == "PRC"
    if w10.backend.has_projector("health.live_counters"):
        live = {r["item"]: r["value"] for r in w10.run("health.live_counters")}
        assert live["postmaster_start"] == fp["start_time"] and live["stats_reset"] == fp["stats_reset"]
    sfp = sb10.run("env.fingerprint")[0]
    assert sfp["in_recovery"] == "1" and sfp["version"] == fp["version"]
    # 非默认参数个数相同;md5 不同 —— 真库 pgxc_node_name 各实例写自己的节点名(reset_val ≠ boot_val 空串)
    assert sfp["nondefault_guc_cnt"] == fp["nondefault_guc_cnt"] and sfp["guc_md5"] != fp["guc_md5"]


def test_version_layer_and_fingerprint_parse(w10):
    fp = parsers.parse_fingerprint(w10.safe("env.fingerprint"))
    conn = types.SimpleNamespace(route_db="", database="postgres", compat="", lctn="", user="dbmon_agent")
    empty = SafeResult(script="env.account_privs", ok=False)
    layer = parsers.parse_version_layer(conn, fp, w10.safe("env.version_probe"), empty, w10.safe("config.settings"))
    assert layer.product == "GaussDB" and layer.major == "505.2" and layer.role == "primary"
    assert layer.db_timezone == "PRC" and layer.db_collate == "C" and layer.compat_mode == "A"
    assert layer.capabilities.get("rel:pg_catalog.pg_job") and layer.capabilities.get("func:gs_get_explain")
    assert not any(k.endswith(("last_seq_scan", "last_idx_scan")) for k in layer.capabilities)


# -- 参数:config.settings 完整、来源对;指纹与它同一口径 -------------------------------------

def _fp_from_settings(rows):
    nd = [r for r in rows if r["reset_val"] != r["boot_val"] and r["source"] not in ("client", "override")
          and r["name"] not in FP_EXCLUDED]
    guc = "|".join("%s=%s" % (r["name"], r["reset_val"]) for r in sorted(nd, key=lambda r: r["name"])) or "EMPTY"
    return nd, guc


def test_settings_complete_with_real_sources(w10):
    rows = w10.run("config.settings")
    by = {r["name"]: r for r in rows}
    assert len(rows) >= 750 and len(by) == len(rows) and [r["name"] for r in rows] == sorted(by)
    sb = by["shared_buffers"]
    assert (sb["setting"], sb["unit"], sb["source"], sb["context"]) == ("16777216", "8kB", "configuration file", "postmaster")
    assert by["work_mem"]["source"] == "configuration file" and by["port"]["setting"] == "8000"
    assert (by["statement_timeout"]["setting"], by["statement_timeout"]["reset_val"]) == ("60000", "0")
    assert by["statement_timeout"]["source"] == "session"
    assert by["application_name"]["setting"] == w10.st.model.identity.grmp_app
    assert by["sql_compatibility"]["setting"] == "A" and by["server_encoding"]["setting"] == "UTF8"
    assert by["autovacuum_naptime"]["boot_val"] == "600" and by["autovacuum_naptime"]["setting"] == "30"
    assert by["max_connections"]["setting"] == "1000"
    layer = parsers.build_param_layer(w10.safe("config.settings"))
    assert layer.groups["connection"]["max_connections"] == "1000"
    assert layer.groups["timeout"]["lockwait_timeout"] == "1200000ms"


def test_fingerprint_matches_settings_rule(w10):
    rows = w10.run("config.settings")
    nd, guc = _fp_from_settings(rows)
    fp = w10.run("env.fingerprint")[0]
    assert int(fp["nondefault_guc_cnt"]) == len(nd) > 50
    assert fp["guc_md5"] == hashlib.md5(("%s#EMPTY#EMPTY" % guc).encode()).hexdigest()


def test_param_changes_flow_through_settings_diff_overrides(tmp_path):
    m = _derived(tmp_path, {"param_changes": [
        {"at": "T-2h10m", "name": "work_mem", "value": "131072", "scope": "instance"},
        {"at": "T-3h", "name": "work_mem", "value": "2097152", "scope": "role", "role": "batch_user"},
        {"at": "T-50m", "name": "statement_timeout", "value": "30000", "scope": "database", "db": "postgres"}]})
    w, base = World(m, 10.0), World(_model(), 10.0)
    by = {r["name"]: r for r in w.run("config.settings")}
    assert (by["work_mem"]["setting"], by["work_mem"]["source"]) == ("131072", "configuration file")
    assert by["statement_timeout"]["reset_val"] == "30000" and by["statement_timeout"]["source"] == "session"
    snaps = w.st.snapshots()
    diff = w.run("change.config_diff", {"begin_snap": str(snaps[-4].id), "end_snap": str(snaps[-1].id)})
    assert [(d["param_name"], d["old_val"], d["new_val"]) for d in diff] == [("work_mem", "65536", "131072")]
    ovr = role_settings.parse(w.run("config.db_role_settings"))
    assert {(o.db, o.role, o.name, o.value) for o in ovr} == {("", "batch_user", "work_mem", "2097152"),
                                                            ("postgres", "", "statement_timeout", "30000")}
    assert w.run("env.fingerprint")[0]["guc_md5"] != base.run("env.fingerprint")[0]["guc_md5"]


# -- 主机运行态:累计只增、各项之和 = 核数 × 开机时长 ------------------------------------------

def test_os_runtime_parts_sum_and_monotonic(worlds):
    vals = {t: {r["name"]: float(r["value"]) for r in w.run("env.os_runtime")} for t, w in worlds.items()}
    for t, v in vals.items():
        st = worlds[t].st
        up = (t - env_host.boot_time(st)) * 100.0 * v["NUM_CPUS"]
        assert v["BUSY_TIME"] + v["IDLE_TIME"] + v["IOWAIT_TIME"] == pytest.approx(up, rel=1e-6)
        assert v["BUSY_TIME"] >= v["USER_TIME"] + v["SYS_TIME"] + v["NICE_TIME"]
        assert v["AVG_BUSY_TIME"] == int(v["BUSY_TIME"] / v["NUM_CPUS"])
    for k in ("BUSY_TIME", "IDLE_TIME", "IOWAIT_TIME", "USER_TIME", "SYS_TIME", "VM_PAGE_IN_BYTES", "VM_PAGE_OUT_BYTES"):
        assert vals[100.0][k] > vals[10.0][k]
    parsed = parsers.parse_os_runtime(worlds[10.0].safe("env.os_runtime"))
    assert parsed["num_cpus"] == 64 and parsed["physical_memory_bytes"] == 549755813888 and parsed["load"] > 0


def test_cpu_times_monotonic_fine_grained(w10):
    st = w10.st
    prev = env_host.cpu_times(st, -600.0)
    for i in range(1, 61):
        cur = env_host.cpu_times(st, -600.0 + i * 10.0)
        for k in ("busy", "user", "sys", "iowait", "idle"):
            assert getattr(cur, k) >= getattr(prev, k), k
        prev = cur


# -- WDR:快照覆盖与走势(累计只增,与 wdr / health 家族同一口径)----------------------------------

def test_wdr_coverage_and_load_series_cumulative(w10, sb10):
    cov = w10.run("env.wdr_coverage")[0]
    assert sb10.run("env.wdr_coverage") == [cov]
    snaps = w10.st.snapshots()
    assert (int(cov["total_snaps"]), int(cov["min_snap_id"]), int(cov["max_snap_id"])) == (
        len(snaps), snaps[0].id, snaps[-1].id)
    assert int(cov["snaps_24h"]) == 24
    rows = w10.run("env.wdr_load_series")
    assert [int(r["snapshot_id"]) for r in rows] == [s.id for s in snaps[-25:]]
    keys = ("db_time", "cpu_time", "xact_commit", "blks_read", "blks_hit", "xact_rollback", "temp_bytes")
    for a, b in zip(rows, rows[1:]):
        assert all(int(b[k]) >= int(a[k]) for k in keys)
        assert int(b["db_time"]) >= int(b["cpu_time"]) - int(a["cpu_time"]) + int(a["db_time"]) - 10 ** 7
    last = snaps[-1]
    assert int(rows[-1]["xact_commit"]) == int(history_inst.db_totals(w10.st, last.t)["xact_commit"])
    if w10.backend.has_projector("health.snap_counters"):
        snap = {r["item"]: r["value"] for r in w10.run("health.snap_counters", {"snap": str(last.id)})}
        assert snap["db_time_us"] == rows[-1]["db_time"]


# -- 会话:应用连接、活跃会话、按用户、按列排序 ---------------------------------------------

@pytest.mark.parametrize("t", TIMES)
def test_app_connections_groups_and_time_columns(worlds, t):
    w = worlds[t]
    rows = w.run("env.app_connections")
    others = [v for v in w.st.sessions if v is not w.st.self_view]
    assert sum(int(r["conn_cnt"]) for r in rows) == len(others)
    a = next(v for v in w.st.sessions if v.tags.get("id") == "A")
    hit = [r for r in rows if r["app_name"] == a.app and r["state"] == "idle in transaction"]
    assert hit and int(hit[0]["max_xact_sec"]) == round(w.t - a.xact_start)
    assert int(hit[0]["oldest_conn_sec"]) >= int(hit[0]["newest_conn_sec"]) >= int(hit[0]["max_xact_sec"])
    apps = app_conns.parse_app_rows(rows)
    assert app_conns.time_columns_state(apps) == app_conns.TIME_OK


def test_session_scripts(w10):
    act = w10.run("session.active_only")
    assert act and all(r["state"] == "active" for r in act)
    a = next(v for v in w10.st.sessions if v.tags.get("id") == "A")
    mine = w10.run("session.by_user", {"username": a.user})
    assert str(a.pid) in {r["pid"] for r in mine} and {r["usename"] for r in mine} == {a.user}
    top = w10.run("session.top_by")
    assert [r["backend_start"] for r in top] == sorted((r["backend_start"] for r in top), reverse=True)
    with pytest.raises(BackendHttpError) as exc:
        w10.run("session.top_by", {"sort_col": "no_such_col", "limit": "5"})
    assert exc.value.status == 400


# -- 观测覆盖度 -----------------------------------------------------------------------------

def test_obs_coverage_rows(w10):
    rows = {r["src"]: r for r in w10.run("env.obs_coverage")}
    assert set(rows) == {"gs_asp", "statement_history", "stats_reset:coredb", "stats_reset:postgres"}
    asp = rows["gs_asp"]
    assert int(asp["row_cnt"]) > 1000 and asp["earliest"] < asp["latest"] <= w10.fmt(w10.st.t)
    for db in ("coredb", "postgres"):
        r = rows["stats_reset:%s" % db]
        assert int(r["row_cnt"]) == int(w10.st.db_stat(db)["numbackends"])
        assert r["earliest"] == w10.fmt(w10.st.stats_reset) and r["latest"] == w10.fmt(w10.st.instance_start)


# -- 表统计:与核心 table_stat 同一口径 ------------------------------------------------------

def test_top_tables_and_recent_stats_use_core_table_stat(w10, sb10):
    rows = w10.run("env.top_tables")
    assert [int(r["total_bytes"]) for r in rows] == sorted((int(r["total_bytes"]) for r in rows), reverse=True)
    for r in rows:
        s = w10.st.table_stat("%s.%s" % (r["schema_name"], r["table_name"]))
        assert (int(r["n_live_tup"]), int(r["n_dead_tup"]), int(r["est_rows"])) == (s.n_live_tup, s.n_dead_tup,
                                                                                      int(s.reltuples))
        assert int(r["total_bytes"]) > int(r["table_bytes"]) and r["reloptions"].startswith("orientation=row")
    tables = parsers.parse_top_tables(w10.safe("env.top_tables"))
    assert tables[0]["total_bytes"] == int(rows[0]["total_bytes"])
    stats = w10.run("change.recent_stats")
    since = w10.fmt(w10.st.t - 24 * 3600)
    lasts = [max(r[k] for k in ("last_analyze", "last_autoanalyze", "last_vacuum", "last_autovacuum")) for r in stats]
    assert stats and all(x >= since for x in lasts) and lasts == sorted(lasts, reverse=True)
    sb = sb10.run("env.top_tables")
    assert all((r["n_live_tup"], r["last_vac"], r["last_ana"]) == ("0", "", "") for r in sb)
    assert [r["est_rows"] for r in sb] == [r["est_rows"] for r in rows]
    assert sb10.run("change.recent_stats") == []


# -- 定时作业 ------------------------------------------------------------------------------

def test_default_scheduled_job(w10, sb10):
    rows = w10.run("env.scheduled_jobs")
    job = next(r for r in rows if r["job_name"] == "job_partition_maint")
    assert (job["job_status"], job["is_enabled"], job["interval_expr"], job["dbname"]) == ("s", "1", "sysdate + 1", "coredb")
    first = w10.st.model.doc.at("D0 03:30:00")
    assert job["last_start"] == w10.fmt(first) and job["next_run"] == w10.fmt(first + 86400)
    dur = w10.st.local(0).strptime(job["last_end"], "%Y-%m-%d %H:%M:%S") - \
        w10.st.local(0).strptime(job["last_start"], "%Y-%m-%d %H:%M:%S")
    assert 87 <= dur.total_seconds() <= 102
    assert sb10.run("env.scheduled_jobs") == rows


def test_job_running_then_failed(tmp_path):
    m = _derived(tmp_path, {"scheduled_jobs": [
        {"name": "job_partition_maint", "remove": True},
        {"name": "job_hist_purge", "user": "ops_admin", "db": "coredb", "what": "call ops.p_hist_purge();",
         "first": "T-1d", "every": "1d", "duration": "30s",
         "runs": [{"start": "T-20s", "end": "T+60s", "ok": False}, {"start": "T-1d", "end": "T-23h59m51s", "ok": False}]}]})
    run = World(m, 10.0).run("env.scheduled_jobs")
    assert len(run) == 1 and run[0]["job_status"] == "r" and run[0]["failure_count"] == "1"
    done = World(m, 100.0).run("env.scheduled_jobs")[0]
    assert done["job_status"] == "f" and done["failure_count"] == "2"
    assert done["last_end"] == World(m, 100.0).fmt(60.0)


def _job_views(w):
    return [v for v in w.st.sessions if v.key.startswith("pgjob:")]


def test_job_session_only_while_running(model):
    first = model.doc.at("D0 03:30:00")
    w = World(model, first + 30.0)
    views = _job_views(w)
    assert len(views) == 1
    v = views[0]
    assert (v.kind, v.app, v.user, v.db, v.state) == ("job", "JobWorker", "ops_admin", "coredb", "active")
    assert v.query == "call ops.p_partition_maint();" and v.xact_start == v.backend_start == first
    assert v.client_port == -1 and v.wait.event in ("", "DataFileRead") and "job" not in v.tags
    job = w.run("env.scheduled_jobs")[0]
    assert job["job_status"] == "r" and job["last_start"] < w.fmt(first)          # 上一次是昨天
    groups = [r for r in w.run("env.app_connections") if r["app_name"] == "JobWorker"]
    assert [(r["datname"], r["usename"], r["client_ip"], r["state"], r["conn_cnt"]) for r in groups] == [
        ("coredb", "ops_admin", "local", "active", "1")]
    assert int(groups[0]["max_xact_sec"]) == 30
    assert "JobWorker" in {r["application_name"] for r in w.run("session.active_only", {"active_only": "true",
                                                                                         "limit": "2000"})}
    assert not _job_views(World(model, first - 30.0)) and not _job_views(World(model, first + 200.0))
    assert not _job_views(World(model, first + 30.0, STANDBY))


def test_job_session_counted_in_health_session_totals(model):
    first = model.doc.at("D0 03:30:00")
    during, before = World(model, first + 30.0), World(model, first - 0.5)
    if not during.backend.has_projector("health.overview"):
        pytest.skip("health 家族还没有 overview 投影器")
    for w in (during, before):
        n = int(w.run("health.overview")[0]["numbackends"])
        assert n == len(w.st.sessions) == sum(int(r["cnt"]) for r in w.run("health.conn_states"))
    assert len(_job_views(during)) == 1 and not _job_views(before)


def test_asp_counts_include_job_session_while_running(model):
    """作业运行窗口内,gs_asp 每个样本的行数(realtime 唯一口径)与此刻活跃会话逐点相等,含那条作业线程。"""
    from grmp_middleware.grmp_mock.replay.model import realtime_asp as ra
    first = model.doc.at("D0 03:30:00")
    st = World(model, 10.0).st
    times = st.asp_times(first - 30.0, first + 120.0)
    assert any("JobWorker" in ra.asp_counts(st, t) for t in times)
    for t in times:
        full = {}
        for v in st.active_sessions_at(t):
            if v.kind != "background":
                full[v.app] = full.get(v.app, 0) + 1
        assert ra.asp_counts(st, t) == full


# -- 对象变更(pg_object)与变更追溯 -----------------------------------------------------------

def test_recent_ddl_and_changes_report(tmp_path):
    m = _derived(tmp_path, {"tables": [{"name": "trade.t_order", "modified": ["T-1h"], "indexes": [
        {"name": "idx_order_upd_time", "cols": ["upd_time"], "created": "T-2h", "creator": "ops_admin"}]},
        {"name": "acct.t_account", "indexes": [
            {"name": "idx_account_org", "cols": ["org_no"], "created": "T-30h", "dropped": "T-3h"}]}]})
    w = World(m, 10.0)
    ddl = w.run("change.recent_ddl")
    names = [(r["object_type"], r["object_name"]) for r in ddl]
    assert names[:2] == [("r", "t_order"), ("i", "idx_order_upd_time")]
    assert ("i", "idx_account_org") not in names                   # 删掉的索引不留痕迹
    t_order, idx = ddl[0], ddl[1]
    assert t_order["mtime"] == w.fmt(-3600.0) and idx["ctime"] == idx["mtime"] == w.fmt(-7200.0)
    assert idx["creator"] == "ops_admin" and idx["is_primary"] == "0"
    res = {s: w.safe(s) for s in ("env.fingerprint", "change.recent_ddl", "change.recent_stats",
                                  "config.db_role_settings")}
    snaps = w.st.snapshots()
    res["change.config_diff"] = w.safe("change.config_diff", {"begin_snap": str(snaps[-2].id),
                                                               "end_snap": str(snaps[-1].id)})
    report = changes.build_changes_report(res, hours=24, db_timezone="PRC")
    assert report.start_time == w.fmt(w.st.instance_start) and not report.restarted_within_window
    assert {d.get("object_name") for d in report.ddl_items} >= {"t_order", "idx_order_upd_time"}
    assert report.stats_items


def test_table_idx_scan_drops_scans_of_dropped_index(tmp_path):
    """pg_stat_all_tables.idx_scan 只加此刻还在的索引:删掉的索引名下的次数从表级计数里消失。"""
    from grmp_middleware.grmp_mock.replay.model import sqlplan_usage
    m = _derived(tmp_path, {"tables": [{"name": "acct.t_account", "indexes": [
        {"name": "idx_account_org", "cols": ["org_no"], "created": "T-30h", "dropped": "T-3h"}]}],
        "sqls": [{"id": 1999000001, "text": "SELECT acct_no FROM acct.t_account WHERE org_no = $1", "app": "query-svc",
                  "tables": {"acct.t_account": {"idx_scan": 1, "tup_fetched": 3, "index": "idx_account_org"}},
                  "load": [{"from": "start", "rate": 5, "ms": 1.0, "cpu_ms": 0.5, "rows": 3}]}]})
    st = World(m, 10.0).st
    raw = st._raw_table_counters("acct.t_account", st.t)                                  # noqa: SLF001
    tc = st.table_counters("acct.t_account")
    gone = sqlplan_usage.index_scans(st, "idx_account_org", st.t)
    assert gone > 0 and tc["idx_scan"] == pytest.approx(raw["idx_scan"] - gone)
    assert tc["idx_tup_fetch"] == pytest.approx(raw["idx_tup_fetch"] * tc["idx_scan"] / raw["idx_scan"])
    tb = m.catalog.table("acct.t_account")
    live = sum(sqlplan_usage.index_scans(st, i.name, st.t) for i in tb.live_indexes(st.t))
    assert live == pytest.approx(tc["idx_scan"])                                           # 现存各索引之和 = 表级
    assert st.table_stat("acct.t_account").counters["idx_scan"] == pytest.approx(tc["idx_scan"])
    before = World(m, -4 * 3600.0).st                                                      # 删除之前:照常累计
    assert before.table_counters("acct.t_account")["idx_scan"] == pytest.approx(
        before._raw_table_counters("acct.t_account", before.t)["idx_scan"])               # noqa: SLF001
