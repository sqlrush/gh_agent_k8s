"""回放后端 · health 家族 30 条投影器:在 LCK-3(叠 _base)的 T+10s / T+100s 跑每一条,核对列、累计单调、
跨脚本一致(同一批会话 / 位置 / 对象),再把结果喂给 gaussdb-health 的真实解析与判定(经 stale.Guard 核白名单对齐)。
另造一个复制场景的世界(tmp 目录,叠 _base),走复制槽、备库断开、回放停住、两阶段事务这几条分支。"""
import pathlib
import sys

import pytest

_AGENT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_AGENT))
sys.path.insert(0, str(_AGENT / "skills" / "gaussdb-health" / "scripts"))

from common.grmp import routing, stale  # noqa: E402
from common.grmp.errors import QueryError  # noqa: E402
from common.grmp.params import to_param_value  # noqa: E402
from common.grmp.registry import Registry  # noqa: E402
from common.grmp.settings import Settings  # noqa: E402
from grmp_middleware.grmp_mock.replay import timespec  # noqa: E402
from grmp_middleware.grmp_mock.replay.backend import BackendHttpError  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import history_inst  # noqa: E402
from grmp_middleware.grmp_mock.replay.projectors import load_all  # noqa: E402
from grmp_middleware.grmp_mock.replay.run import make_backend, run_one  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State  # noqa: E402

import health as health_skill  # noqa: E402
import replseg  # noqa: E402
import wal as wal_skill  # noqa: E402
import walslots  # noqa: E402
import window  # noqa: E402
from thresholds import default_thresholds  # noqa: E402

ROOT = _AGENT.parent
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
LCK3 = ROOT / "eval" / "harbor" / "scenarios" / "LCK-3"
ANCHOR = 1764900000.0
SYS_SCHEMAS = "('pg_catalog','information_schema','snapshot','dbe_perf','dbe_pldeveloper','cstore','pg_toast')"
NAMES = ("archive_mode bgwriter conn_concentration conn_states db_concurrency db_info invalid_index live_counters "
         "live_waits long_xact overview partitions prepared_xacts replication slow_sql snap_counters snap_waits "
         "stale_stats standby_replay stats_window storage sync_commit table_writes thread_pool unused_index wal_slots "
         "write_sessions write_sql xlog_by_session xlog_position").split()
PARAMS = {"long_xact": {"limit": "50"}, "slow_sql": {"threshold_ms": "500", "limit": "50"},
          "stale_stats": {"min_rows": "10000", "min_pages": "128", "schema_filter": SYS_SCHEMAS, "limit": "50"},
          "table_writes": {"limit": "50"}, "unused_index": {"min_bytes": "0", "schema_filter": SYS_SCHEMAS, "limit": "1000"},
          "write_sessions": {"limit": "50"}, "write_sql": {"limit": "1000"}, "xlog_by_session": {"limit": "50"}}
DB_INFO_COLS = {"encoding_name", "datname", "datdba", "encoding", "datcollate", "datctype", "datistemplate",
                "datallowconn", "datconnlimit", "datlastsysoid", "datfrozenxid", "dattablespace", "datcompatibility",
                "datacl", "datfrozenxid64", "datminmxid", "dattimezone", "dattype"}
REG = Registry()
PROJ = load_all()


def _backend(world: pathlib.Path):
    return make_backend(world, BASE, 0.0, anchor=ANCHOR)


def _at(be, spec: str):
    be.clock._at = timespec.at(spec, be.model.doc.question_clock)  # noqa: SLF001 —— 同 run.py:载入后才知道题面钟点
    return be


def _params(be, name: str) -> dict:
    p = dict(PARAMS.get(name, {}))
    if name in ("snap_counters", "snap_waits"):
        p["snap"] = str(_last_snap(be))
    return p


def _last_snap(be) -> int:
    st = _state(be, "db-primary", "postgres")
    return st.snapshots()[-1].id


def _db(name: str) -> str:
    return "coredb" if REG.find("health." + name).database_type == routing.APPBUSINESS else "postgres"


def _state(be, inst: str, db: str) -> State:
    return State(be.model, inst, be.clock.now(), db, be.clock.local, "")


def raw(be, name: str, inst: str = "db-primary"):
    """投影器原样的行(Python 值)。"""
    return PROJ["health." + name](_state(be, inst, _db(name)), _params(be, name))


def wire(be, name: str, inst: str = "db-primary"):
    """经回放后端渲染后的行(与 GRMP 取回的一样,全是文字)。"""
    return run_one(be, "health." + name, _params(be, name), inst, "coredb", REG)["data"]


def lsn(text: str) -> int:
    return wal_skill.lsn_bytes(text)


@pytest.fixture(scope="module")
def lck3():
    return _backend(LCK3)


# -- 每一条都能跑、列对得上 -------------------------------------------------------------

@pytest.mark.parametrize("at", ["T+10s", "T+100s"])
@pytest.mark.parametrize("inst", ["db-primary", "db-standby1"])
@pytest.mark.parametrize("name", NAMES)
def test_every_script_runs_and_columns_match(lck3, at, inst, name):
    be = _at(lck3, at)
    if name == "xlog_position" and inst != "db-primary":
        with pytest.raises(BackendHttpError) as exc:
            wire(be, name, inst)
        assert "recovery" in str(exc.value).lower()
        return
    wire(be, name, inst)
    rows = raw(be, name, inst)
    want = set(be.columns_for(REG.find("health." + name))) or DB_INFO_COLS
    for r in rows:
        assert set(r) == want, name
    banned = ("mock", "scenario", "剧本", "题号", "故障", "demo")
    text = repr(rows).lower()
    assert not any(w in text for w in banned), name


def test_never_empty_where_a_row_is_always_expected(lck3):
    be = _at(lck3, "T+10s")
    for name in ("overview", "conn_states", "live_counters", "live_waits", "stats_window", "bgwriter", "storage",
                 "sync_commit", "thread_pool", "db_info", "db_concurrency", "archive_mode", "replication", "wal_slots"):
        assert raw(be, name), name


# -- 累计量单调、窗口差 = 两次之差 --------------------------------------------------------

def _items(rows) -> dict:
    return {r["item"]: r["value"] for r in rows}


def test_live_counters_monotonic_and_snapshot_before_live(lck3):
    a = _items(raw(_at(lck3, "T+10s"), "live_counters"))
    snap = _items(raw(lck3, "snap_counters"))
    b = _items(raw(_at(lck3, "T+100s"), "live_counters"))
    for k in ("db_time_us", "cpu_time_us", "xact_commit", "xact_rollback", "deadlocks", "temp_bytes", "blks_read",
              "blks_hit", "ckpt_timed", "ckpt_req"):
        assert snap[k] <= a[k] <= b[k], k
    assert b["xact_commit"] > a["xact_commit"] and b["db_time_us"] > a["db_time_us"]
    assert snap["snap_at"] <= a["now"] < b["now"]
    assert a["stats_reset"] == b["stats_reset"] and a["postmaster_start"] <= a["stats_reset"]


def test_waits_monotonic_and_window_delta_shows_lock_waits(lck3):
    be = _at(lck3, "T+10s")
    snap_w = window._waits(wire(be, "snap_waits"))
    snap_c = window._kv(wire(be, "snap_counters"))
    a = {(r["wait_class"], r["event"]): (r["waits"], r["wait_us"]) for r in raw(be, "live_waits")}
    _at(be, "T+100s")
    b = {(r["wait_class"], r["event"]): (r["waits"], r["wait_us"]) for r in raw(be, "live_waits")}
    for k, (n, us) in a.items():
        assert b[k][0] >= n and b[k][1] >= us, k
    delta = window.subtract(snap_c, window._kv(wire(be, "live_counters")))
    assert not delta.reset and delta["db_time_us"] > 0
    by_class = window.wait_delta(snap_w, window._waits(wire(be, "live_waits")))
    assert by_class["LOCK_EVENT"]["wait_us"] > 0                 # 09:50 起 t_order 上一路排队等锁


def test_writes_monotonic_per_table_and_statement(lck3):
    be = _at(lck3, "T+10s")
    tw1 = {(r["schema"], r["table"], r["is_toast"]): r for r in raw(be, "table_writes")}
    ws1 = {r["unique_sql_id"]: r for r in raw(be, "write_sql")}
    _at(be, "T+100s")
    tw2 = {(r["schema"], r["table"], r["is_toast"]): r for r in raw(be, "table_writes")}
    ws2 = {r["unique_sql_id"]: r for r in raw(be, "write_sql")}
    for k, r in tw1.items():
        if k in tw2:
            for c in ("n_tup_ins", "n_tup_upd", "n_tup_del"):
                assert tw2[k][c] >= r[c], (k, c)
    for k, r in ws1.items():
        assert ws2[k]["calls"] >= r["calls"] and ws2[k]["rows_written"] >= r["rows_written"]
    win1 = raw(_at(be, "T+10s"), "stats_window")[0]["window_seconds"]
    win2 = raw(_at(be, "T+100s"), "stats_window")[0]["window_seconds"]
    assert win2 - win1 == pytest.approx(90.0, abs=1e-3)


def test_counters_match_perf_and_wdr_families(lck3):
    """累计计数器一律向下取整:health 与 perf(实时)、wdr(快照表)逐值相等。"""
    be = _at(lck3, "T+10s")
    st = _state(be, "db-primary", "postgres")
    perf = {r["event"]: r for r in PROJ["perf.wait_events"](st, {"limit": "1000"})}
    for r in raw(be, "live_waits"):
        assert (perf[r["event"]]["wait"], perf[r["event"]]["total_wait_time"]) == (r["waits"], r["wait_us"]), r
    snap = st.snapshots()[-1]
    totals = history_inst.db_totals(st, snap.t)
    got = _items(raw(be, "snap_counters"))
    assert {k: got[k] for k in totals} == totals
    by_class = {}
    for r in raw(be, "snap_waits"):
        cur = by_class.setdefault(r["wait_class"], [0, 0, 0])
        by_class[r["wait_class"]] = [cur[0] + r["waits"], cur[1] + r["wait_us"], cur[2] + 1]
    wdr = history_inst.wait_classes(st, snap.t)
    for cls, (n, us, k) in by_class.items():
        assert abs(wdr[cls][0] - n) <= k and abs(wdr[cls][1] - us) <= k, cls     # 类合计在 wdr 里是先加后取整


# -- 跨脚本一致 -----------------------------------------------------------------------

def test_session_counts_agree(lck3):
    be = _at(lck3, "T+10s")
    ov = raw(be, "overview")[0]
    states = raw(be, "conn_states")
    pool = _items(raw(be, "thread_pool"))
    assert ov["numbackends"] == sum(r["cnt"] for r in states) == pool["real_sessions"]
    assert pool["enable_thread_pool"] == "off"
    assert ov["in_recovery"] is False and raw(be, "overview", "db-standby1")[0]["in_recovery"] is True
    conc = raw(be, "conn_concentration")[0]
    active = next(r["cnt"] for r in states if r["state"] == "active")
    assert conc["c"] <= conc["total"] <= active


def test_long_xact_matches_overview_and_lock_chain(lck3):
    be = _at(lck3, "T+10s")
    rows = raw(be, "long_xact")
    first = rows[0]
    assert first["state"] == "idle in transaction" and first["usename"] == "rpt_user" and first["waiting"] is False
    assert raw(be, "overview")[0]["oldest_xact_s"] == round(first["xact_age_s"])
    alter = next(r for r in rows if r["query"].startswith("ALTER TABLE trade.t_order"))
    assert alter["waiting"] is True and alter["xact_age_s"] < first["xact_age_s"]
    assert [r["xact_age_s"] for r in rows] == sorted((r["xact_age_s"] for r in rows), reverse=True)
    writers = {r["pid"] for r in raw(be, "write_sessions")}
    assert writers <= {v.pid for v in _state(be, "db-primary", "postgres").sessions}


def test_replication_positions_consistent(lck3):
    be = _at(lck3, "T+10s")
    repl = raw(be, "replication")
    assert sorted(r["application_name"] for r in repl) == ["dn_6002", "dn_6003"]
    for r in repl:
        p, s, rc, w, f, rp = (lsn(r[k]) for k in ("primary_lsn", "sent_lsn", "received_lsn", "write_lsn",
                                                   "flush_lsn", "replay_lsn"))
        assert p >= s >= rc >= w >= f >= rp
        assert r["lag_bytes"] == s - rp == r["write_lag_bytes"] + r["flush_lag_bytes"] + r["replay_lag_bytes"]
        assert r["send_lag_bytes"] == p - s and r["net_lag_bytes"] == s - rc and r["client_addr"].endswith("/32")
    sync = {r["application_name"]: r["sync_state"] for r in repl}
    assert sync == {"dn_6002": "Sync", "dn_6003": "Async"}
    slots = {r["slot_name"]: r for r in raw(be, "wal_slots")}
    by_node = {r["application_name"]: r for r in repl}
    for node in ("dn_6002", "dn_6003"):
        assert slots[node]["restart_lsn"] == by_node[node]["flush_lsn"] and slots[node]["active"] == "true"
    sb = raw(be, "standby_replay", "db-standby1")[0]
    assert sb["is_standby"] == 1 and sb["receive_lsn"] == by_node["dn_6002"]["flush_lsn"]
    assert sb["replay_lsn"] == by_node["dn_6002"]["replay_lsn"] and sb["receiver_count"] == 1
    assert raw(be, "replication", "db-standby1") == [] and raw(be, "wal_slots", "db-standby1") == []


def test_xlog_position_moves_forward(lck3):
    a = raw(_at(lck3, "T+10s"), "xlog_position")[0]
    b = raw(_at(lck3, "T+100s"), "xlog_position")[0]
    assert lsn(b["lsn"]) > lsn(a["lsn"]) and b["at"] > a["at"] and len(a["at"]) == len("2025-01-01 00:00:00.000000")


def test_storage_and_index_totals(lck3):
    be = _at(lck3, "T+10s")
    st = _state(be, "db-primary", "coredb")
    rows = {(r["kind"], r["name"]): r["bytes"] for r in raw(be, "storage")}
    dbs = sum(v for (k, _n), v in rows.items() if k == "database")
    assert rows[("tablespace", "pg_default")] >= dbs and ("database", "template0") not in rows
    tables = st.model.catalog.tables_in("coredb")
    assert rows[("database", "coredb")] >= sum(t.total_bytes(st.t) for t in tables)
    idx = raw(be, "unused_index")
    for t in tables:
        mine = [r for r in idx if r["idx_name"].split(".", 1)[0] == t.schema and r["table_name"] == t.name]
        if mine:
            assert sum(r["idx_scan"] for r in mine) == pytest.approx(mine[0]["table_idx_scan"], abs=len(mine))
    assert raw(be, "invalid_index")[0]["cnt"] == 0


def test_stale_stats_primary_vs_standby(lck3):
    be = _at(lck3, "T+10s")
    prim = {r["tbl_name"]: r for r in raw(be, "stale_stats")}
    stby = {r["tbl_name"]: r for r in raw(be, "stale_stats", "db-standby1")}
    assert prim.keys() == stby.keys() and prim
    for name, r in prim.items():
        assert r["live_tuples"] > 0 and stby[name]["live_tuples"] == 0
        assert stby[name]["last_autoanalyze"] == "never" and stby[name]["frozen_pages"] == r["frozen_pages"]
        assert isinstance(r["frozen_pages"], float) and isinstance(r["cur_pages"], float)


# -- 喂给 gaussdb-health 的真实解析与判定 --------------------------------------------------

class _Runner:
    """回放后端 → skill 的取数器形状(run(脚本, 参数) → 行;HTTP 报错 → QueryError,与 GRMP 客户端一致)。"""

    def __init__(self, be, inst: str):
        self.be, self.inst = be, inst

    def run(self, script, values=None):
        rec = REG.find(script)
        vals = {k: to_param_value(v) for k, v in (values or {}).items()}
        if rec.database_type == routing.APPBUSINESS and routing.PARAM not in vals:
            vals[routing.PARAM] = "coredb"
        try:
            return self.be.execute(rec, vals, self.inst, Settings())["data"]
        except BackendHttpError as exc:
            raise QueryError(str(exc)) from exc


def _health(be, inst: str, monkeypatch):
    def advance(secs):
        be.clock._at += secs  # noqa: SLF001 —— WAL 采样的两次之间,场景时钟往前走

    monkeypatch.setattr(wal_skill, "_sleep", advance)
    guard = stale.Guard(_Runner(be, inst))
    ev = health_skill.run_health(guard, [], [], 10, default_thresholds())
    return guard, {d.dimension: d for d in ev.dims}, {f.code for f in ev.findings}


def test_skill_on_lck3_primary(lck3, monkeypatch):
    guard, dims, codes = _health(_at(lck3, "T+10s"), "db-primary", monkeypatch)
    assert guard.found == []
    assert all(d.available for d in dims.values()), [(k, d.note) for k, d in dims.items() if not d.available]
    assert {"XACT_IDLE", "XACT_LONG"} <= codes
    assert not codes & {"REPL_LAG", "WAL_SLOT_INACTIVE", "PREPARED_XACT", "STANDBY_NO_RECEIVER", "DEADLOCK"}


def test_skill_on_lck3_standby(lck3, monkeypatch):
    guard, dims, codes = _health(_at(lck3, "T+10s"), "db-standby1", monkeypatch)
    assert guard.found == []
    off = {k: d.note for k, d in dims.items() if not d.available}
    # v1.6.1 r2:备库上事先按 in_recovery 判断、不调 xlog_position,WAL 维写「备库不适用」,不再是降级的维度
    assert off == {}
    wal_dim = next(d for d in dims.values() if d.dimension == "WAL / Write Sources")
    assert wal_dim.headline.startswith("备库不适用") and "恢复中" in wal_dim.headline
    assert not codes & {"STANDBY_NO_RECEIVER", "REPL_LAG", "XACT_IDLE"}


def test_rows_parse_in_skill_helpers(lck3):
    be = _at(lck3, "T+10s")
    for r in wire(be, "replication"):
        seg = replseg.parse(r)
        assert seg is not None and seg.replay is not None and seg.net is not None
    view = replseg.parse_standby(wire(be, "standby_replay", "db-standby1")[0])
    assert view.receiver_running and view.gap is not None and view.upstream is not None
    assert replseg.is_standby_row(wire(be, "standby_replay", "db-standby1")[0])
    assert not replseg.is_standby_row(wire(be, "standby_replay")[0])
    th = default_thresholds()
    for r in wire(be, "wal_slots"):
        chk = walslots.check_slot(r, th)
        assert chk.active and chk.why_invalid == "" and 0 <= chk.lag < th.slot_lag_warn


# -- 复制场景的世界:备库断开、回放停住、复制槽、两阶段事务、线程池 ---------------------------------

_REP_WORLD = """
question_clock: "14:30:00"
params:
  enable_thread_pool: "on"
  thread_pool_attr: "512, 2, (nobind)"
replication:
  standbys:
    dn_6002:
      replay: [[T-30m, 352000], [T-20m, 2400000000], [T, 2600000000]]
      replay_stall: {from: T-20m, until: null}
    dn_6003:
      states: [[T-10m, down]]
  slots:
    - name: dw_sync_slot
      type: logical
      database: coredb
      inactive_since: D-3 15:20:13
    - {name: roach_tmp_full, type: physical, active: false}
health:
  prepared_xacts:
    - {gid: "T1024_7781", at: T-3h, end: null, owner: trade_user, db: coredb}
bgwriter:
  req_checkpoints: [T-2h, T-1h]
instances:
  - {name: db-standby2, params: {max_standby_streaming_delay: "-1"}}
"""


@pytest.fixture(scope="module")
def rep_world(tmp_path_factory):
    d = tmp_path_factory.mktemp("rep") / "REPX"
    d.mkdir()
    (d / "world.yaml").write_text(_REP_WORLD, encoding="utf-8")
    return _backend(d)


def test_rep_world_positions_and_slots(rep_world):
    be = _at(rep_world, "T+10s")
    repl = raw(be, "replication")
    assert [r["application_name"] for r in repl] == ["dn_6002"]           # dn_6003 断开,主库上没有它这一行
    slots = {r["slot_name"]: r for r in raw(be, "wal_slots")}
    assert slots["dn_6003"]["active"] == "false" and slots["roach_tmp_full"]["restart_lsn"] == ""
    assert slots["roach_tmp_full"]["lag_bytes"] is None and slots["dw_sync_slot"]["lag_bytes"] > 100 << 30
    sb2 = raw(be, "standby_replay", "db-standby2")[0]
    assert sb2["receiver_count"] == 0 and sb2["receiver_state"] is None and sb2["replay_delay_s"] >= 600
    assert sb2["receive_lsn"] == slots["dn_6003"]["restart_lsn"]
    assert sb2["max_standby_streaming_delay"] == "-1"                        # 本机参数,与全局不同
    sb1 = raw(be, "standby_replay", "db-standby1")[0]
    assert sb1["max_standby_streaming_delay"] == "3000"
    later = raw(_at(be, "T+100s"), "standby_replay", "db-standby1")[0]
    assert later["replay_lsn"] == sb1["replay_lsn"] and later["replay_delay_s"] > sb1["replay_delay_s"]
    assert raw(be, "prepared_xacts")[0]["cnt"] == 1
    assert _items(raw(be, "thread_pool"))["enable_thread_pool"] == "on"
    assert raw(be, "bgwriter")[0]["checkpoints_req"] >= 2


def test_skill_on_rep_world(rep_world, monkeypatch):
    _guard, _dims, codes = _health(_at(rep_world, "T+10s"), "db-primary", monkeypatch)
    assert {"REPL_LAG", "WAL_SLOT_INACTIVE", "PREPARED_XACT"} <= codes
    _guard, _dims, codes = _health(_at(rep_world, "T+10s"), "db-standby2", monkeypatch)
    assert "STANDBY_NO_RECEIVER" in codes
