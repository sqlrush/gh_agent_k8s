"""回放 · 白名单取数(v1.7.1)的系统视图全量行与通用回答。

在 LCK-3 世界(叠统一环境)的 T+10s 上:每个视图列齐全、与我方脚本同一事实一致(会话集合、冲突分项之和、
索引扫描之和、死元组、锁)。通用回答与额外条目见 test_wl_mock_replay_generic_units.py。
"""
import io
import pathlib
import sys

import pytest

AGENT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT))

from common.grmp.registry import Registry  # noqa: E402
from grmp_middleware.grmp_mock.replay.backend import ReplayBackend  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import wl_columns, wl_views  # noqa: E402
from grmp_middleware.grmp_mock.replay.run import FixedClock, run_one  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State, WorldModel  # noqa: E402

ROOT = AGENT.parent
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
LCK3 = ROOT / "eval" / "harbor" / "scenarios" / "LCK-3"
ANCHOR = 1_765_000_000.0
T = 10.0
REG = Registry()


@pytest.fixture(scope="module")
def world():
    model = WorldModel.load(LCK3, BASE, ref=FixedClock(ANCHOR, 0.0).local(0))
    backend = ReplayBackend(model, FixedClock(ANCHOR, T), latency=False, log=io.StringIO())
    return model, backend


def _st(world, inst="db-primary", db="postgres"):
    model, backend = world
    return State(model, inst, T, db, backend.clock.local)


# -- 视图全量行 ------------------------------------------------------------------------------------

@pytest.mark.parametrize("view", sorted(set(wl_views.VIEWS) - wl_views.WINDOWED))
def test_each_view_provider_gives_every_column(world, view):
    db = "coredb" if view.startswith(("pg_stat_user", "pg_statio", "pg_stat_xact", "pg_class", "pg_namespace")) else "postgres"
    st = _st(world, db=db)
    rows = wl_views.VIEWS[view](st, wl_views.ViewCtx())
    if not rows:
        pytest.skip("%s 在本世界此刻为空" % view)
    assert set(wl_columns.names(view)) <= set(rows[0]), sorted(set(wl_columns.names(view)) - set(rows[0]))


@pytest.mark.parametrize("view", sorted(wl_views.WINDOWED))
def test_windowed_views_honour_the_window(world, view):
    st = _st(world)
    rows = wl_views.rows(st, view, wl_views.ViewCtx(window=(T - 600.0, T)))
    col = {"gs_asp": "sample_time", "statement_history": "start_time", "pg_query_audit": "time"}[view]
    lo, hi = st.local(T - 601), st.local(T + 1)
    assert all(lo <= r[col] <= hi for r in rows)


def test_activity_view_is_the_same_session_set_as_our_scripts(world):
    st = _st(world)
    rows = wl_views.rows(st, "pg_stat_activity")
    assert len(rows) == len(st.sessions)
    assert {r["pid"] for r in rows} == {v.pid for v in st.sessions}
    ours = run_one(world[1], "perf.sessions", {"limit": "1000"}, "db-primary", "coredb", REG)["data"]
    busy = [r for r in rows if r["state"] != "idle"]
    assert len(ours) == min(1000, len(busy))


def test_conflict_breakdown_adds_up_to_database_stat(world):
    for inst in ("db-primary", "db-standby1"):
        st = _st(world, inst)
        conf = {r["datname"]: r for r in wl_views.rows(st, "pg_stat_database_conflicts")}
        for r in wl_views.rows(st, "pg_stat_database"):
            c = conf[r["datname"]]
            assert r["conflicts"] == sum(v for k, v in c.items() if k.startswith("confl_"))


def test_index_scans_add_up_to_table_scans(world):
    """各索引的 idx_scan 之和 = 表的 idx_scan(各自取整,差不超过索引个数)。"""
    st = _st(world, db="coredb")
    tables = {r["relid"]: r for r in wl_views.rows(st, "pg_stat_user_tables")}
    sums, counts = {}, {}
    for r in wl_views.rows(st, "pg_stat_user_indexes"):
        sums[r["relid"]] = sums.get(r["relid"], 0) + r["idx_scan"]
        counts[r["relid"]] = counts.get(r["relid"], 0) + 1
    assert sums
    for relid, n in sums.items():
        assert abs(n - (tables[relid]["idx_scan"] or 0)) <= counts[relid]


def test_dead_tuples_match_our_table_stat_script(world):
    st = _st(world, db="coredb")
    mine = {"%s.%s" % (r["schemaname"], r["relname"]): r["n_dead_tup"] for r in wl_views.rows(st, "pg_stat_user_tables")}
    ours = run_one(world[1], "perf.table_stat", {"limit": "1000"}, "db-primary", "coredb", REG)["data"]
    assert ours and all(int(r["n_dead_tup"]) == mine[r["tbl"]] for r in ours)


def test_xact_tables_are_all_zero_for_a_single_statement(world):
    rows = wl_views.rows(_st(world, db="coredb"), "pg_stat_xact_user_tables")
    assert rows and all(r["seq_scan"] == 0 and r["n_tup_ins"] == 0 for r in rows)


def test_locks_include_our_own_catalog_locks_and_waiters(world):
    rows = wl_views.rows(_st(world), "pg_locks")
    assert any(not r["granted"] for r in rows), "LCK-3 此刻有等锁的会话"
    assert any(r["relation"] == 1259 for r in rows), "采集会话自己在 pg_class 上的锁"


def test_postgres_only_views_are_empty_in_a_business_db(world):
    st = _st(world, db="coredb")
    assert wl_views.rows(st, "gs_asp", wl_views.ViewCtx(window=(T - 600, T))) == []
