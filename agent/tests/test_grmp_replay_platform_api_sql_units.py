"""回放后端的管控 API 投影器:TopSql、慢 SQL、实时会话、表与锁(projectors/api_sql.py),
SQL Patch、计划绑定、SQL 限流(projectors/api_sqlctl.py)。

  - 各核心接口的形态:字段、类型、时间写法(TopSql 带毫秒的 Z 串、GaussDB 慢 SQL 详情 "+0000" 串、TPOPS 毫秒时间戳、
    GaussDB 微秒串 / TPOPS 毫秒串);
  - 分页真分页、时间窗真过滤;实例 ID 不对回 404 DBS.200002;参数不对回 400 DBS.280001;
  - 确定性:同一时刻调两次一样,调用方连在哪个实例上结果都一样;T、T+90s、T+300s 的通用参数都不报错;
  - 与库内事实一致:TopSql 与库内语句级累计同一批 unique_sql_id,慢 SQL 与执行历史同一批记录,
    实时会话数等于库内客户端会话数,表与锁的计数等于锁图;
  - 没有敏感字段、没有禁用字样。
"""
import json
import math
import pathlib
import re
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from common.grmp.api_entry import build_request, check_window, parse_values, sensitive_keys  # noqa: E402
from common.grmp.api_registry import ApiRegistry  # noqa: E402
from grmp_middleware.grmp_mock.api_platform import ApiPlatformError  # noqa: E402
from grmp_middleware.grmp_mock.replay import projectors  # noqa: E402
from grmp_middleware.grmp_mock.replay.backend import ReplayBackend  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import history_stmt, platform_ids, platform_sessions  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_nodes as pn  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_sql as ps  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_time as pt  # noqa: E402
from grmp_middleware.grmp_mock.replay.projectors import api_sql, api_sqlctl  # noqa: E402
from grmp_middleware.grmp_mock.replay.run import FixedClock, run_api  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State, WorldModel  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
LCK3 = ROOT / "eval" / "harbor" / "scenarios" / "LCK-3"
ANCHOR = 1_765_000_000.0
AT = 10.0
CHECK_TIMES = (AT, AT + 90.0, AT + 300.0)
HOUR = 3600.0
NAMES = sorted(set(api_sql.API_PROJECTORS) | set(api_sqlctl.API_PROJECTORS))
FORBIDDEN = re.compile(r"(?<![a-z])(mock|test|scenario)(?![a-z])|剧本|题号|LCK-3|_base", re.I)
ISO_MS_Z = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")
UTC_TEXT = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} \+0000$")
PERCENT = re.compile(r"^\d+\.\d{2}%$")
DIGITS = re.compile(r"^\d+$")
BAD_INSTANCE = "0" * 32 + "in14"
SPECIAL = {"name": "coredb", "page_size": "10", "job_id": "0" * 32}


# -- 夹具与调用 ------------------------------------------------------------------------

@pytest.fixture(scope="module")
def model():
    return WorldModel.load(LCK3, BASE)


@pytest.fixture(scope="module")
def registry():
    return ApiRegistry()


def _state(model, at=AT, inst="db-primary"):
    return State(model, inst, at, "postgres", FixedClock(ANCHOR, at).local)


def _backend(model, at=AT):
    return ReplayBackend(model, FixedClock(ANCHOR, at), latency=False, sleep=lambda s: None, log=sys.stderr)


def _raw(model, registry, name, values, at=AT, inst="db-primary"):
    """投影器的原始响应体(过滤前)。"""
    backend = _backend(model, at)
    entry = registry.find(name)
    typed = parse_values(entry, values)
    check_window(entry, typed)
    request = build_request(entry, typed, {"project_id": backend.project_id()})
    return backend.execute_api(entry, typed, request, inst)


def _api(model, registry, name, values, at=AT, inst="db-primary"):
    """经接口二同一套流程(过滤后)的 data。"""
    return run_api(_backend(model, at), name, values, inst, registry=registry)["data"]


def _ids(model):
    return platform_ids.ids_for(model)


def _primary(model):
    return next(n for n in _ids(model).nodes if n.role == platform_ids.ROLE_MASTER)


def _window_values(st, p, at):
    a, b = at - HOUR, at
    if p.key.endswith("_utc"):
        return pt.iso_ms_z(st, a if p.key.startswith("start") else b)
    when = a if p.key.startswith("start") else b
    return str(pt.epoch_ms(st, when)) if p.type == "EPOCH_MS" else pt.iso_z(st, when)


def generic(model, registry, api, at=AT, **override):
    """一致性检查的通用取值(只填必填参数),override 覆盖或追加(接口名参数不叫 name:name 是表与锁接口的参数)。"""
    st = _state(model, at)
    ids, primary = _ids(model), _primary(model)
    top = ps.top_sql(st, at - HOUR, at, pn.node_tuple(st))[0].sql_id
    base = {"instance_id": ids.instance_id, "body_instance_id": ids.instance_id, "node_id": primary.node_id,
            "node_ids": json.dumps([n.node_id for n in ids.nodes]), "component_id": primary.node_name,
            "threshold": "1", "sql_id": str(top), "limit": "10", "offset": "0"}
    base.update(SPECIAL)
    out = {}
    for p in registry.find(api).params:
        if p.required:
            out[p.key] = _window_values(st, p, at) if "time" in p.key else base[p.key]
    out.update(override)
    return out


def _err(exc):
    return exc.value.status, exc.value.code


# -- 登记与通用性质 ----------------------------------------------------------------------

def test_projectors_registered_and_in_registry(registry):
    table = projectors.load_all_api()
    for name in NAMES:
        assert name in table and registry.find(name).name == name
    assert len(NAMES) == 20


@pytest.mark.parametrize("name", NAMES)
def test_generic_params_at_check_times(model, registry, name):
    for at in CHECK_TIMES:
        data = _api(model, registry, name, generic(model, registry, name, at), at=at)
        assert isinstance(data, dict)


@pytest.mark.parametrize("name", NAMES)
def test_deterministic_and_conn_independent(model, registry, name):
    values = generic(model, registry, name)
    first = _raw(model, registry, name, values)
    assert _raw(model, registry, name, values) == first
    assert _raw(model, registry, name, values, inst="db-standby1") == first
    assert _raw(model, registry, name, values, inst="db-standby2") == first


@pytest.mark.parametrize("name", NAMES)
def test_no_sensitive_keys_or_forbidden_words(model, registry, name):
    raw = _raw(model, registry, name, generic(model, registry, name))
    assert sensitive_keys(raw) == []
    assert not FORBIDDEN.search(json.dumps(raw, ensure_ascii=False))


@pytest.mark.parametrize("name", NAMES)
def test_wrong_instance_is_404(model, registry, name):
    with pytest.raises(ApiPlatformError) as exc:
        _raw(model, registry, name, generic(model, registry, name, instance_id=BAD_INSTANCE))
    assert _err(exc) == (404, "DBS.200002")


# -- TopSql ---------------------------------------------------------------------------

TOP = "api.tpops.topsql.list"
TOP_FIELDS = {"unique_sql_id", "sql_template", "db_user_name", "calls", "db_time", "avg_elapse_time",
              "max_elapse_time", "cpu_time", "io_time", "cpu_percent", "io_percent", "returned_rows",
              "tuples_fetched", "hash_count", "hash_time", "net_recv_time", "net_send_time", "component_name", "time"}


def test_topsql_shape(model, registry):
    raw = _raw(model, registry, TOP, generic(model, registry, TOP, limit="5"))
    assert raw["limit"] == 5 and raw["offset"] == 1
    assert raw["total_page"] == math.ceil(raw["total_count"] / 5.0) and len(raw["rows"]) == 5
    for row in raw["rows"]:
        assert set(row) == TOP_FIELDS
        assert DIGITS.match(row["unique_sql_id"]) and ISO_MS_Z.match(row["time"])
        assert PERCENT.match(row["cpu_percent"]) and PERCENT.match(row["io_percent"])
        assert isinstance(row["calls"], int) and row["calls"] >= 1
        assert row["max_elapse_time"] >= row["avg_elapse_time"] - 0.01
        assert row["component_name"].startswith("dn_6001")
    times = [r["db_time"] for r in raw["rows"]]
    assert times == sorted(times, reverse=True)
    # 登记的 keep:文档响应表的 total_count、rows 与分页三项(limit、offset、total_page)
    assert set(_api(model, registry, TOP, generic(model, registry, TOP))) == {"total_count", "rows", "limit",
                                                                           "offset", "total_page"}


def test_topsql_paging_is_real(model, registry):
    ids = lambda rows: [r["unique_sql_id"] for r in rows]
    page = lambda n: _raw(model, registry, TOP, generic(model, registry, TOP, limit="4", offset=str(n)))["rows"]
    ten = _raw(model, registry, TOP, generic(model, registry, TOP, limit="8"))["rows"]
    assert ids(page(1)) + ids(page(2)) == ids(ten)
    assert not set(ids(page(1))) & set(ids(page(2)))
    for bad in ({"offset": "0"}, {"limit": "0"}, {"limit": "101"}):
        with pytest.raises(ApiPlatformError) as exc:
            _raw(model, registry, TOP, generic(model, registry, TOP, **bad))
        assert _err(exc) == (400, "DBS.280001")


def test_topsql_window_filters(model, registry):
    st = _state(model)
    full = _raw(model, registry, TOP, generic(model, registry, TOP, limit="100"))
    short = _raw(model, registry, TOP, generic(model, registry, TOP, limit="100",
                                                start_time=pt.iso_z(st, AT - 600), end_time=pt.iso_z(st, AT)))
    by_id = {r["unique_sql_id"]: r["calls"] for r in full["rows"]}
    top = short["rows"][0]
    assert top["calls"] < by_id[top["unique_sql_id"]]
    assert short["rows"][0]["time"] == full["rows"][0]["time"] == pt.iso_ms_z(st, AT)
    with pytest.raises(ApiPlatformError) as exc:
        _raw(model, registry, TOP, generic(model, registry, TOP, start_time="yesterday"))
    assert _err(exc) == (400, "DBS.280001")


def test_topsql_same_batch_as_library(model, registry):
    st = _state(model)
    raw = _raw(model, registry, TOP, generic(model, registry, TOP, limit="100"))
    lib = {c.sql_id for c in history_stmt.counters_at(st)}
    plat = ps.top_sql(st, AT - HOUR, AT, pn.node_tuple(st))
    assert raw["total_count"] == len(plat)
    assert [r["unique_sql_id"] for r in raw["rows"]] == [str(r.sql_id) for r in plat[:100]]
    assert {int(r["unique_sql_id"]) for r in raw["rows"]} <= lib


def test_topsql_filters(model, registry):
    rows = _raw(model, registry, TOP, generic(model, registry, TOP, limit="100", db_user_name="trade_user"))["rows"]
    assert rows and all("trade_user" in r["db_user_name"].split(",") for r in rows)
    rows = _raw(model, registry, TOP, generic(model, registry, TOP, limit="100", sql_template="acct.t_account"))["rows"]
    assert rows and all("acct.t_account" in r["sql_template"].lower() for r in rows)


# -- 慢 SQL ---------------------------------------------------------------------------

G_LIST, T_LIST = "api.gaussdb.slowsql.list", "api.tpops.slowsql.list"
G_DETAIL, T_DETAIL = "api.gaussdb.slowsql.detail", "api.tpops.slowsql.detail"


@pytest.mark.parametrize("name", ["api.gaussdb.slowsql.nodes", "api.tpops.slowsql.nodes"])
def test_slowsql_nodes(model, registry, name):
    nodes = _api(model, registry, name, generic(model, registry, name))["nodes"]
    ids = _ids(model)
    shown = [n.tpops_name if name.startswith("api.tpops.") else n.gauss_name for n in ids.nodes]
    assert [n["node_name"] for n in nodes] == shown
    assert {n["node_id"] for n in nodes} == {n.node_id for n in ids.nodes}
    assert nodes[0]["role"] == "master" and all(n["component_type"] == "DN" for n in nodes)
    assert all(n["instance_id"] == ids.instance_id for n in nodes)


def test_slowsql_list_shape_and_units(model, registry):
    g = _raw(model, registry, G_LIST, generic(model, registry, G_LIST))
    t = _raw(model, registry, T_LIST, generic(model, registry, T_LIST))
    assert g["total"] == len(g["slow_sql_infos"]) == t["total"] >= 1
    for a, b in zip(g["slow_sql_infos"], t["slow_sql_infos"]):
        assert a["sql_id"] == b["sql_id"] and DIGITS.match(a["avg_exec_time"]) and DIGITS.match(b["avg_exec_time"])
        assert abs(int(a["avg_exec_time"]) - int(b["avg_exec_time"]) * 1000) <= 1000      # 微秒 vs 毫秒
        assert 0.0 <= float(a["buffer_hit_ratio"]) <= 1.0 and 0.0 < float(a["sql_hit_ratio"]) <= 1.0
        assert "sql_hit_ratio" not in b
        assert int(a["avg_exec_time"]) >= 1_000_000                                         # 阈值 1 秒


def test_slowsql_same_batch_as_history(model, registry):
    st = _state(model)
    infos = _raw(model, registry, G_LIST, generic(model, registry, G_LIST))["slow_sql_infos"]
    hist = [r for r in st.statement_history(AT - HOUR, AT) if r.duration_ms >= 1000.0 and r.sql_id]
    assert {i["sql_id"] for i in infos} == {str(r.sql_id) for r in hist}
    assert sum(i["calls"] for i in infos) == len(hist)


def test_slowsql_threshold_and_window(model, registry):
    for bad in ("0", "100"):
        with pytest.raises(ApiPlatformError) as exc:
            _raw(model, registry, G_LIST, generic(model, registry, G_LIST, threshold=bad))
        assert _err(exc) == (400, "DBS.280001")
    loose = _raw(model, registry, G_LIST, generic(model, registry, G_LIST))["slow_sql_infos"]
    strict = _raw(model, registry, G_LIST, generic(model, registry, G_LIST, threshold="10"))["slow_sql_infos"]
    assert {i["sql_id"] for i in strict} < {i["sql_id"] for i in loose}
    st = _state(model)
    early = generic(model, registry, G_LIST, start_time=str(pt.epoch_ms(st, AT - HOUR)),
                    end_time=str(pt.epoch_ms(st, AT - HOUR + 60)))
    assert _raw(model, registry, G_LIST, early)["total"] == 0


def test_slowsql_body_instance_and_nodes(model, registry):
    with pytest.raises(ApiPlatformError) as exc:
        _raw(model, registry, G_LIST, generic(model, registry, G_LIST, body_instance_id=BAD_INSTANCE))
    assert _err(exc) == (404, "DBS.200002")
    standby = json.dumps([n.node_id for n in _ids(model).nodes if n.role != platform_ids.ROLE_MASTER])
    assert _raw(model, registry, G_LIST, generic(model, registry, G_LIST, node_ids=standby))["total"] == 0
    with pytest.raises(ApiPlatformError) as exc:
        _raw(model, registry, G_LIST, generic(model, registry, G_LIST, node_ids='["nope"]'))
    assert _err(exc) == (400, "DBS.280001")


def _slow_id(model, registry):
    return _raw(model, registry, G_LIST, generic(model, registry, G_LIST))["slow_sql_infos"][0]["sql_id"]


def test_slowsql_detail_formats(model, registry):
    sid = _slow_id(model, registry)
    g = _raw(model, registry, G_DETAIL, generic(model, registry, G_DETAIL, sql_id=sid))
    t = _raw(model, registry, T_DETAIL, generic(model, registry, T_DETAIL, sql_id=sid))
    assert g["total"] == len(g["slow_sql_details"]) == t["total"] >= 1
    for a, b in zip(g["slow_sql_details"], t["slow_sql_details"]):
        assert a["sql_id"] == sid and UTC_TEXT.match(a["start_time"]) and UTC_TEXT.match(a["finish_time"])
        assert isinstance(b["start_time"], int) and len(str(b["start_time"])) == 13
        assert b["finish_time"] >= b["start_time"]
        assert int(a["total_time"]) == pytest.approx(int(b["total_time"]) * 1000, abs=1000)
        prim = _ids(model).node_by_name("dn_6001")
        assert a["node_name"] == prim.gauss_name and b["node_name"] == prim.tpops_name and a["client_ip"]


def test_slowsql_detail_matches_history_and_rejects_bad_id(model, registry):
    st = _state(model)
    sid = _slow_id(model, registry)
    details = _raw(model, registry, G_DETAIL, generic(model, registry, G_DETAIL, sql_id=sid))["slow_sql_details"]
    hist = [r for r in st.statement_history(AT - HOUR, AT) if str(r.sql_id) == sid]
    assert len(details) == len(hist)
    with pytest.raises(ApiPlatformError) as exc:
        _raw(model, registry, G_DETAIL, generic(model, registry, G_DETAIL, sql_id="abc"))
    assert _err(exc) == (400, "DBS.280001")


# -- 实时会话与关键视图节点 ------------------------------------------------------------------

REALTIME = ["api.gaussdb.session.realtime", "api.tpops.session.realtime"]
SESSION_FIELDS = {"session_id", "pid", "unique_sql_id", "database_name", "client_ip", "user_name", "wait",
                  "block_session", "wait_event", "state", "query_runtime", "query", "back_end_start",
                  "transaction_start", "query_start", "application_name", "exec_time"}


@pytest.mark.parametrize("name", REALTIME)
def test_realtime_sessions_match_library(model, registry, name):
    sessions = _api(model, registry, name, generic(model, registry, name))["sessions"]
    st = _state(model)
    clients = [v for v in st.sessions_at(AT) if v.kind != "background"]
    assert len(sessions) == len(clients) == platform_sessions.online(st, AT)
    assert {s["pid"] for s in sessions} == {str(v.pid) for v in clients}
    assert all(set(s) == SESSION_FIELDS for s in sessions)
    assert all(isinstance(s["back_end_start"], int) and len(str(s["back_end_start"])) == 13 for s in sessions)
    blocked = [s for s in sessions if s["block_session"]]
    assert blocked and all(s["wait"] == "t" for s in blocked)
    assert {s["block_session"] for s in blocked} <= {s["session_id"] for s in sessions}
    active = [s for s in sessions if s["state"] == "active"]
    assert all(re.match(r"^\d{2}:\d{2}:\d{2}\.\d{6}$", s["query_runtime"]) for s in active)


def test_realtime_filters_and_component(model, registry):
    name = REALTIME[0]
    rows = _api(model, registry, name, generic(model, registry, name, user_name="trade_user"))["sessions"]
    assert rows and all(s["user_name"] == "trade_user" for s in rows)
    with pytest.raises(ApiPlatformError) as exc:
        _raw(model, registry, name, generic(model, registry, name, component_id="dn_6002"))
    assert _err(exc) == (400, "DBS.280001")
    standby = next(n for n in _ids(model).nodes if n.node_name == "dn_6002")
    rows = _api(model, registry, name, generic(model, registry, name, node_id=standby.node_id,
                                               component_id="dn_6002"))["sessions"]
    st = _state(model, inst="db-standby1")
    assert len(rows) == sum(1 for v in st.sessions_at(AT) if v.kind != "background")


def test_tpops_session_nodes(model, registry):
    name = "api.tpops.session.nodes"
    nodes = _api(model, registry, name, generic(model, registry, name))["nodes"]
    assert [n["component_id"] for n in nodes] == ["dn_6001", "dn_6002", "dn_6003"]
    assert all(n["type"] == "DN" and n["detail"] == "Normal" and n["distributed_id"] == "60011" for n in nodes)


# -- 表与锁 ---------------------------------------------------------------------------

LOCKS = "api.tpops.db.relation_locks"


def test_relation_locks_counts_match_lock_graph(model, registry):
    raw = _raw(model, registry, LOCKS, generic(model, registry, LOCKS))
    rows = [r for r in model.lock_graph("db-primary", AT).rows if r.session.db == "coredb"]
    assert raw["total_lock_count"] == str(len(rows))
    parts = [int(raw[k]) for k in ("rel_lock_count", "row_lock_count", "other_lock_count")]
    assert sum(parts) == len(rows) and parts[0] == sum(1 for r in rows if r.lock.locktype == "relation")
    assert all(DIGITS.match(raw[k]) for k in ("user_count", "app_count"))
    assert {i["table_name"] for i in raw["relations_info"]} <= {t.qualified for t in model.catalog.tables_in("coredb")}
    waiting = [i for i in raw["locks_info"] if not i["is_granted"]]
    assert waiting and all(i["grant_lock_type"] in ("Table", "Row") for i in raw["locks_info"])
    starts = [int(i["query_start_time"]) for i in raw["locks_info"]]
    assert starts == sorted(starts)


def test_relation_locks_limit_and_bad_db(model, registry):
    raw = _raw(model, registry, LOCKS, generic(model, registry, LOCKS, table_limit="2"))
    assert len(raw["relations_info"]) == 2 and len(raw["locks_info"]) == 2
    for bad in ({"name": "nosuchdb"}, {"table_limit": "0"}, {"table_limit": "x"}):
        with pytest.raises(ApiPlatformError) as exc:
            _raw(model, registry, LOCKS, generic(model, registry, LOCKS, **bad))
        assert _err(exc) == (400, "DBS.280001")
    empty = _raw(model, registry, LOCKS, generic(model, registry, LOCKS, name="template1"))
    assert empty["relations_info"] == [] and empty["total_lock_count"] == "0"


# -- SQL 管控 -------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["api.gaussdb.sql_patch.list", "api.tpops.sql_patch.list"])
def test_sql_patch_list_empty(model, registry, name):
    assert _raw(model, registry, name, generic(model, registry, name)) == {}
    assert _raw(model, registry, name, generic(model, registry, name, sql_id="28f61af50fc9452a")) == {}
    with pytest.raises(ApiPlatformError) as exc:
        _raw(model, registry, name, generic(model, registry, name, node_id="nope"))
    assert _err(exc) == (400, "DBS.280001")


def test_sqlctl_normal_empty(model, registry):
    name = "api.gaussdb.sql_patch.filtered_list"
    assert _api(model, registry, name, generic(model, registry, name)) == {"total": 0, "sql_patch_infos": []}
    with pytest.raises(ApiPlatformError):
        _raw(model, registry, name, generic(model, registry, name, limit="0"))
    name = "api.gaussdb.sql_patch.auto_abort_config"
    assert _api(model, registry, name, generic(model, registry, name)) == {
        "auto_create_abort_patch_state": "off", "auto_patch_strategies": []}
    name = "api.gaussdb.plan.bindings"
    assert _api(model, registry, name, generic(model, registry, name)) == {"total": 0, "sql_plan_bind_state_list": []}
    with pytest.raises(ApiPlatformError):
        _raw(model, registry, name, generic(model, registry, name, page_size="0"))
    for name in ("api.gaussdb.sql_limit.tasks", "api.tpops.sql_limit.tasks"):
        raw = _raw(model, registry, name, generic(model, registry, name))
        assert raw == {"limit_task_list": [], "total_count": 0, "limit": 10, "offset": 0}


@pytest.mark.parametrize("name", ["api.gaussdb.sql_limit.templates", "api.tpops.sql_limit.templates"])
def test_sql_limit_templates_paging_and_source(model, registry, name):
    st = _state(model)
    lib = [str(r.sql_id) for r in ps.top_sql(st, st.instance_start, AT, ("dn_6001",))]
    first = _raw(model, registry, name, generic(model, registry, name, limit="5"))
    second = _raw(model, registry, name, generic(model, registry, name, limit="5", offset="5"))
    assert first["total_count"] == len(lib)
    got = [i["sql_id"] for i in first["node_limit_sql_model_list"] + second["node_limit_sql_model_list"]]
    assert got == lib[:10]
    hits = _raw(model, registry, name, generic(model, registry, name, limit="100", sql_model="acct.t_acct_bal"))
    assert hits["total_count"] >= 1
    assert all("acct.t_acct_bal" in i["sql_model"].lower() for i in hits["node_limit_sql_model_list"])
