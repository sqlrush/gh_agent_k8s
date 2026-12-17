"""回放 · 白名单取数(v1.7.1)的通用回答:GaussDB 写法转换、宽口径条目 / 本行样例 / 申请条目经回放后端执行。

额外条目(origin 不是 ours)由 mock 层带 entry 调 ReplayBackend.execute:没有专门投影器的,按正文认视图、取全量行、
在内存 SQLite 里执行替换参数后的正文。认不出数据来源 / 写操作 / 写法不认识的,抛 WlAnswerError(不是 ExecError,
mock 行方模式下回「执行失败」)。我方条目不带 entry,走原来的投影器,行为不变。
"""
import io
import pathlib
import re
import sys

import pytest
import yaml

AGENT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT))

from common.grmp.placeholder import ParamDef  # noqa: E402
from common.grmp.registry import Registry  # noqa: E402
from common.grmp.script import ScriptRecord  # noqa: E402
from common.grmp.settings import Settings  # noqa: E402
from grmp_middleware.grmp_mock import wl_entries  # noqa: E402
from grmp_middleware.grmp_mock.executor import ExecError  # noqa: E402
from grmp_middleware.grmp_mock.replay import wl_generic, wl_sql  # noqa: E402
from grmp_middleware.grmp_mock.replay.backend import ReplayBackend  # noqa: E402
from grmp_middleware.grmp_mock.replay.run import FixedClock, run_one  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State, WorldModel  # noqa: E402

ROOT = AGENT.parent
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
LCK3 = ROOT / "eval" / "harbor" / "scenarios" / "LCK-3"
SITE = BASE / "whitelist" / "site_samples.yaml"
ADHOC_DIR = AGENT / "scripts" / "registry" / "adhoc"
ANCHOR = 1_765_000_000.0
T = 10.0
FORBIDDEN = re.compile(r"\b(mock|scenario|test|demo)\b|剧本|题号|故障", re.I)
REG = Registry()

# 宽口径条目的几种代表写法(与 scripts/registry/adhoc/ 同款:全列、::text / ::bigint、to_char、GROUP BY、时间窗、业务库)
ADHOC = {
    "adhoc.activity": ("SELECT datid, datname, pid, sessionid, usename, application_name, client_addr, backend_start, "
                       "xact_start, query_start, waiting, state, query FROM pg_stat_activity "
                       "ORDER BY backend_start, pid LIMIT {{limit}}", "postgres"),
    "adhoc.user_tables": ("SELECT relid::bigint AS relid, schemaname::text AS schemaname, relname::text AS relname, "
                          "n_live_tup, n_dead_tup, to_char(last_autovacuum, 'YYYY-MM-DD HH24:MI:SS') AS last_autovacuum "
                          "FROM pg_stat_user_tables ORDER BY n_live_tup DESC, relid LIMIT {{limit}}", "appbusiness"),
    "adhoc.table_sizes": ("SELECT n.nspname::text AS schemaname, c.relname::text AS relname, c.relkind::text AS relkind, "
                          "c.reltuples::bigint AS reltuples, pg_total_relation_size(c.oid) AS total_bytes, "
                          "pg_relation_size(c.oid) AS table_bytes, pg_indexes_size(c.oid) AS index_bytes "
                          "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                          "WHERE c.relkind = 'r' AND c.oid >= 16384 "
                          "ORDER BY pg_total_relation_size(c.oid) DESC, c.oid LIMIT {{limit}}", "appbusiness"),
    "adhoc.session_memory": ("SELECT sessid, sesstype, sum(totalsize) AS total_size, count(*) AS context_count "
                             "FROM gs_session_memory_detail GROUP BY sessid, sesstype "
                             "ORDER BY sum(totalsize) DESC, sessid LIMIT {{limit}}", "postgres"),
    "adhoc.asp_window": ("SELECT sampleid, sample_time, sessionid, event, application_name, wait_status FROM gs_asp "
                         "WHERE sample_time >= CAST('{{begin_time}}' AS TIMESTAMP) "
                         "AND sample_time <= CAST('{{end_time}}' AS TIMESTAMP) "
                         "ORDER BY sample_time, sampleid, sessionid LIMIT {{limit}}", "postgres"),
    "adhoc.stmt_history_window": ("SELECT db_name, user_name, unique_query_id, start_time, finish_time, db_time, "
                                  "is_slow_sql FROM dbe_perf.statement_history "
                                  "WHERE start_time >= CAST('{{begin_time}}' AS TIMESTAMP) "
                                  "AND start_time <= CAST('{{end_time}}' AS TIMESTAMP) "
                                  "ORDER BY start_time, unique_query_id LIMIT {{limit}}", "postgres"),
}


@pytest.fixture(scope="module")
def world():
    model = WorldModel.load(LCK3, BASE, ref=FixedClock(ANCHOR, 0.0).local(0))
    backend = ReplayBackend(model, FixedClock(ANCHOR, T), latency=False, log=io.StringIO())
    return model, backend


def _st(world, inst="db-primary", db="postgres"):
    return State(world[0], inst, T, db, world[1].clock.local)


def _params(sql):
    return tuple(sorted(set(re.findall(r"\{\{(\w+)\}\}", sql))))


def _entry(name, sql, dbtype="postgres", origin="adhoc", types=None):
    types = types or {"limit": "INTEGER", "begin_time": "DateTime", "end_time": "DateTime"}
    rec = ScriptRecord(script_name=name, script_content=sql, id="8001", database_type=dbtype,
                       params=tuple(ParamDef(key=k, type=types.get(k, "String")) for k in _params(sql)))
    return wl_entries.WlEntry(record=rec, origin=origin)


def _values(world, entry, extra=None):
    st = _st(world)
    fmt = lambda t: st.local(t).strftime("%Y-%m-%d %H:%M:%S")      # noqa: E731
    base = {"limit": "50", "begin_time": fmt(T - 1800), "end_time": fmt(T), "threshold_seconds": "5",
            "db_name": "coredb", "schema": "batch"}
    vals = {p.key: base[p.key] for p in entry.record.params if p.key in base}
    vals.update(extra or {})
    if entry.record.database_type == "appbusiness":
        vals.setdefault("dbName", "coredb")
    return vals


def _run(world, entry, extra=None, inst="db-primary"):
    return world[1].execute(entry.record, _values(world, entry, extra), inst, Settings(), entry=entry)["data"]


def _select_names(sql):
    from common.grmp.stale import _select_items
    out = []
    for item in _select_items(sql) or []:
        m = re.search(r"\bas\s+(\w+)\s*$", item, re.I)
        out.append((m.group(1) if m else item.split(".")[-1]).lower())
    return out


# -- 写法转换 --------------------------------------------------------------------------------------

def test_translate_handles_the_common_gaussdb_forms():
    sql = ("SELECT extract(epoch from (now() - query_start))::bigint AS run_s, CAST('7' AS integer) AS n, "
           "E'x' AS e FROM pg_catalog.pg_stat_activity a WHERE now() - query_start > interval '30 second' "
           "AND usename ILIKE 'rpt%' AND datname IS DISTINCT FROM 'postgres' -- 注释\n FETCH FIRST 5 ROWS ONLY;")
    text, audit = wl_sql.translate(sql, "postgres", "dbmon_agent")
    assert audit is None
    assert "pg_cast(pg_extract('epoch'" in text and "pg_now()" in text and "30.0" in text
    assert "pg_catalog." not in text and "ILIKE" not in text.upper() and "LIKE 'rpt%'" in text
    assert "IS NOT" in text and "LIMIT 5" in text and "注释" not in text and not text.endswith(";")


def test_timestamp_literals_and_audit_call_are_rewritten():
    text, audit = wl_sql.translate("SELECT * FROM pg_query_audit('2026-12-16 09:00:00', '2026-12-16 10:00') "
                                   "WHERE time >= '2026-12-16 09:30'", "postgres", "u")
    assert audit == ("2026-12-16 09:00:00", "2026-12-16 10:00")
    assert "pg_query_audit WHERE" in text and "'2026-12-16 09:30'" not in text


def test_relations_skip_cte_names_and_strip_schemas():
    sql = ("WITH s AS (SELECT a.pid FROM pg_stat_activity a), w AS (SELECT t.sessionid FROM pg_thread_wait_status t) "
           "SELECT s.pid FROM s, pg_locks l LEFT JOIN w ON w.sessionid = s.pid")
    refs, ctes = wl_sql.relations(wl_sql.translate(sql, "postgres", "u")[0])
    assert ctes == ["s", "w"] and set(refs) - set(ctes) == {"pg_stat_activity", "pg_thread_wait_status", "pg_locks"}


@pytest.mark.parametrize("text,seconds", [("5 minutes", 300.0), ("30 second", 30.0), ("2 hours", 7200.0),
                                          ("1 day 2 hours", 93600.0), ("01:30:00", 5400.0)])
def test_interval_seconds(text, seconds):
    assert wl_sql.interval_seconds(text) == seconds


def test_size_pretty_follows_postgres_rounding():
    assert wl_generic.size_pretty(1000) == "1000 bytes"
    assert wl_generic.size_pretty(10 * 1024) == "10 kB"
    assert wl_generic.size_pretty(1608465252352) == "1498 GB"


# -- 宽口径条目 ------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", sorted(ADHOC))
def test_adhoc_forms_run_with_columns_from_the_select_list(world, name):
    sql, dbtype = ADHOC[name]
    data = _run(world, _entry(name, sql, dbtype))
    assert data, "%s 在 LCK-3 此刻应有行" % name
    assert list(data[0]) == _select_names(sql)
    assert all(isinstance(v, str) for row in data for v in row.values()), "取值一律是字符串"
    assert not any(FORBIDDEN.search(v) for row in data for v in row.values())


def test_adhoc_results_are_deterministic(world):
    e = _entry("adhoc.asp_window", *ADHOC["adhoc.asp_window"])
    assert _run(world, e) == _run(world, e)


def test_native_timestamps_render_like_the_driver_and_to_char_stays_text(world):
    data = _run(world, _entry("adhoc.activity", ADHOC["adhoc.activity"][0]))
    assert re.match(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(\.\d{6})?\+08:00$", data[0]["backend_start"])
    assert data[0]["waiting"] in ("t", "f")
    rows = _run(world, _entry("adhoc.user_tables", *ADHOC["adhoc.user_tables"]))
    assert all(r["last_autovacuum"] == "" or re.match(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$", r["last_autovacuum"])
               for r in rows)


def test_table_sizes_match_our_storage_script(world):
    rows = _run(world, _entry("adhoc.table_sizes", *ADHOC["adhoc.table_sizes"]))
    st = _st(world, db="coredb")
    t = st.model.catalog.table("%s.%s" % (rows[0]["schemaname"], rows[0]["relname"]))
    assert int(rows[0]["total_bytes"]) == int(t.total_bytes(st.t))
    assert [int(r["total_bytes"]) for r in rows] == sorted((int(r["total_bytes"]) for r in rows), reverse=True)


@pytest.mark.skipif(not ADHOC_DIR.is_dir(), reason="宽口径条目包还没放进登记目录")
@pytest.mark.parametrize("path", sorted(ADHOC_DIR.glob("*.yaml")) if ADHOC_DIR.is_dir() else [], ids=lambda p: p.stem)
def test_every_registered_adhoc_entry_runs_on_primary(world, path):
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    types = {p["key"]: p["type"] for p in doc.get("params") or []}
    entry = _entry(doc["name"], doc["sql"], doc.get("database_type", "postgres"), types=types)
    data = _run(world, entry)
    if data:
        assert list(data[0]) == _select_names(doc["sql"])


# -- 本行样例(site_samples)----------------------------------------------------------------------

SITE_ENTRIES = [e for e in wl_entries.load_group(SITE) if e.record.script_type == "SQL"] if SITE.is_file() else []


@pytest.mark.parametrize("entry", SITE_ENTRIES, ids=lambda e: e.id)
def test_site_samples_run(world, entry):
    data = _run(world, entry)
    cols = _select_names(entry.record.script_content)
    if data and cols:
        assert list(data[0]) == cols
    assert not any(FORBIDDEN.search(v) for row in data for v in row.values())


def test_duplicate_named_site_entries_answer_differently(world):
    by_id = {e.id: e for e in SITE_ENTRIES}
    info, size = _run(world, by_id["56"]), _run(world, by_id["57"])
    assert "datconnlimit" in info[0] and "size_bytes" in size[0]
    storage = {r["name"]: int(r["bytes"]) for r in
               run_one(world[1], "health.storage", {}, "db-primary", "coredb", REG)["data"] if r["kind"] == "database"}
    assert all(int(r["size_bytes"]) == storage[r["datname"]] for r in size)


def test_slow_sql_threshold_filters_by_runtime(world):
    by_id = {e.id: e for e in SITE_ENTRIES}
    low = _run(world, by_id["527"], {"threshold_seconds": "1"})
    high = _run(world, by_id["527"], {"threshold_seconds": "100000"})
    assert len(low) >= len(high) and all(int(r["run_seconds"]) > 1 for r in low)


# -- 申请条目与失败 -------------------------------------------------------------------------------

def test_ext_entry_from_a_proposal_is_answered(world):
    sql = ("SELECT datname, confl_snapshot, confl_lock FROM pg_stat_database_conflicts "
           "WHERE datname = '{{db_name}}' LIMIT {{limit}}")
    e = _entry("ext.standby_conflicts_3f9a2c", sql, origin="ext", types={"db_name": "String", "limit": "INTEGER"})
    data = _run(world, e, inst="db-standby1")
    assert [r["datname"] for r in data] == ["coredb"]


@pytest.mark.parametrize("sql,word", [
    ("SELECT relname FROM pg_stat_all_tables", 'relation "pg_stat_all_tables" does not exist'),
    ("SELECT no_such_col FROM pg_stat_activity", 'column "no_such_col" does not exist'),
    ("DELETE FROM pg_locks", ""),
    ("SELECT 1 FROM pg_stat_activity; ATTACH DATABASE ':memory:' AS x", ""),
])
def test_unanswerable_entries_fail_without_being_exec_errors(world, sql, word):
    with pytest.raises(wl_generic.WlAnswerError) as info:
        _run(world, _entry("ext.bad_000001", sql, origin="ext"))
    assert not isinstance(info.value, ExecError)
    assert word in str(info.value) and not FORBIDDEN.search(str(info.value))


def test_our_entries_keep_the_projector_path(world):
    rec = REG.find("perf.bgwriter")
    plain = world[1].execute(rec, {}, "db-primary", Settings())["data"]
    tagged = world[1].execute(rec, {}, "db-primary", Settings(), entry=wl_entries.base_entry(rec))["data"]
    assert plain == tagged and list(plain[0]) == list(run_one(world[1], "perf.bgwriter", {}, "db-primary", "coredb",
                                                                REG)["data"][0])


def test_standby_statement_history_is_refused_for_extra_entries_too(world):
    from grmp_middleware.grmp_mock.executor import HttpStatusError
    e = _entry("adhoc.stmt_history_window", *ADHOC["adhoc.stmt_history_window"])
    with pytest.raises(HttpStatusError):
        _run(world, e, inst="db-standby1")


def test_a_dedicated_projector_wins_over_the_generic_answer(world, monkeypatch):
    from grmp_middleware.grmp_mock.replay.projectors import wl_extra
    monkeypatch.setitem(wl_extra.WL_PROJECTORS, "site.fixed", lambda st, params: [{"n": 7}])
    rec = ScriptRecord(script_name="查看固定值", script_content="select n from pg_stat_activity", id="777")
    e = wl_entries.WlEntry(record=rec, origin="extra", projector="site.fixed")
    assert world[1].execute(rec, {}, "db-primary", Settings(), entry=e)["data"] == [{"n": "7"}]


def test_current_date_and_constants_need_no_view(world):
    rec = ScriptRecord(script_name="运维查询 0003", script_content="SELECT 3 AS item_no, current_date AS today", id="50004")
    data = world[1].execute(rec, {}, "db-primary", Settings(), entry=wl_entries.WlEntry(record=rec, origin="extra"))["data"]
    assert data == [{"item_no": "3", "today": _st(world).local(T).strftime("%Y-%m-%d")}]
