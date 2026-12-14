"""回放后端的管控 API:任务中心 / 操作日志 / 租户(api_change)、参数模板与实例参数(api_config)、库与用户(api_db)。

  - 形状:字段、类型、时间写法(+0800 串、带 Z 的 UTC 串、毫秒时间戳、不带时区的 UTC 串)照文档;
  - 分页与时间窗是真的;实例 ID 不对回 404 DBS.200002;刻意的平台报错(租户、模板 ID、任务 ID)照写明的错误码;
  - 与库内同一事实一致:参数现值、修改历史的时刻、实例参数差异(param_changes 里 via platform / via sql 各一条);
  - 确定性:两次调用相同、换连接的实例相同;没有敏感字段与禁用字样。
"""
import json
import pathlib
import re
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from common.grmp.api_entry import build_request, parse_values, sensitive_keys  # noqa: E402
from common.grmp.api_registry import ApiRegistry  # noqa: E402
from grmp_middleware.grmp_mock.api_platform import ApiPlatformError  # noqa: E402
from grmp_middleware.grmp_mock.replay import world  # noqa: E402
from grmp_middleware.grmp_mock.replay.backend import ReplayBackend  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_changes as pc  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_nodes as pn  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_time as pt  # noqa: E402
from grmp_middleware.grmp_mock.replay.projectors import api_db  # noqa: E402
from grmp_middleware.grmp_mock.replay.run import FixedClock, run_api  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State, WorldModel  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
LCK3 = ROOT / "eval" / "harbor" / "scenarios" / "LCK-3"
AT = 10.0
OFFSET_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+0800$")
Z_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
PLAIN_TIME = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
FORBIDDEN = re.compile(r"(?<![a-z])(mock|test|scenario)(?![a-z])|剧本|题号|LCK-3", re.I)
PARAM_CHANGES = [{"at": "T-2h", "name": "work_mem", "value": "131072", "via": "platform"},
                 {"at": "T-40m", "name": "maintenance_work_mem", "value": "4194304", "via": "sql"}]


@pytest.fixture(scope="module")
def model():
    return WorldModel.load(LCK3, BASE)


@pytest.fixture(scope="module")
def pmodel(model):
    """统一环境加两条参数改动:work_mem 在平台上改(进修改历史),maintenance_work_mem 用 SQL 直接改(进实例参数差异)。"""
    return WorldModel(world.compile_doc(dict(model.doc.raw, param_changes=PARAM_CHANGES)))


def _clock():
    return FixedClock(1_765_000_000.0, AT)


def _backend(m):
    return ReplayBackend(m, _clock(), latency=False, sleep=lambda s: None, log=sys.stderr)


def _state(m):
    return State(m, "db-primary", AT, "postgres", _clock().local)


def _raw(m, name, values=None, instance="db-primary"):
    """平台原始响应体(不经 keep 过滤,能看到 total_count 一类)。"""
    backend = _backend(m)
    entry = ApiRegistry().find(name)
    typed = parse_values(entry, {k: str(v) for k, v in (values or {}).items()})
    request = build_request(entry, typed, {"project_id": backend.project_id()})
    return backend.execute_api(entry, typed, request, instance)


def _api(m, name, values=None, instance="db-primary"):
    """经 replay.run 的同一套流程(类型转换、拼请求、投影、过滤)。"""
    return run_api(_backend(m), name, {k: str(v) for k, v in (values or {}).items()}, instance)["data"]


def _iid(m):
    return pn.ids(_state(m)).instance_id


def _err(m, name, values):
    with pytest.raises(ApiPlatformError) as info:
        _raw(m, name, values)
    return info.value


# -- 任务中心 --------------------------------------------------------------------------

def test_task_list_shape_and_time_format(model):
    data = _raw(model, "api.gaussdb.task.list", {"limit": 100})
    st = _state(model)
    assert data["total_count"] == len(pc.tasks_at(st, AT)) == len(data["tasks"])
    names = {t["name"] for t in data["tasks"]}
    assert {"ResetGaussDBV5Password", "ModifyGaussDBV5InstanceAlias", "CreateGaussDBV5AutoBackup"} <= names
    for t in data["tasks"]:
        assert set(t) == {"instance_info", "job_id", "name", "status", "process", "created_at", "ended_at",
                          "fail_reason"}
        assert UUID.match(t["job_id"]) and t["status"] in ("Running", "Completed", "Failed")
        assert OFFSET_TIME.match(t["created_at"]) and (t["ended_at"] is None or OFFSET_TIME.match(t["ended_at"]))
        assert t["instance_info"]["instance_id"] == _iid(model)
        assert t["instance_info"]["instance_status"] == "normal"
    created = [pt.parse_time(st, t["created_at"]) for t in data["tasks"]]
    assert created == sorted(created, reverse=True)


def test_task_list_window_paging_and_filters(model):
    st = _state(model)
    alias = next(x for x in pc.tasks_at(st, AT) if x.name == "ModifyGaussDBV5InstanceAlias")
    win = {"start_time": pt.epoch_ms(st, alias.start - 60), "end_time": pt.epoch_ms(st, alias.start + 60)}
    hit = _raw(model, "api.gaussdb.task.list", win)
    assert [t["job_id"] for t in hit["tasks"]] == [alias.job_id] and hit["total_count"] == 1
    assert pt.parse_time(st, hit["tasks"][0]["created_at"]) == pytest.approx(alias.start, abs=1.0)
    full = _raw(model, "api.gaussdb.task.list")
    page = _raw(model, "api.gaussdb.task.list", {"limit": 2, "offset": 1})
    assert page["tasks"] == full["tasks"][1:3] and page["total_count"] == full["total_count"]
    done = _raw(model, "api.gaussdb.task.list", {"status": "Completed"})
    assert done["tasks"] and all(t["status"] == "Completed" for t in done["tasks"])
    named = _raw(model, "api.gaussdb.task.list", {"name": "*Password"})
    assert {t["name"] for t in named["tasks"]} == {"ResetGaussDBV5Password"}
    assert _err(model, "api.gaussdb.task.list", {"status": "Done"}).code == "DBS.280001"


def test_job_detail_and_status_agree_with_the_task_list(model):
    st = _state(model)
    task = pc.tasks_at(st, AT)[0]
    gauss = _api(model, "api.gaussdb.job.detail", {"id": task.job_id})["job"]
    tpops = _api(model, "api.tpops.job.status", {"id": task.job_id})["job"]
    assert gauss["id"] == tpops["id"] == task.job_id and gauss["status"] == tpops["status"]
    assert OFFSET_TIME.match(gauss["created"]) and isinstance(tpops["created"], int)
    assert pt.parse_time(st, gauss["created"]) == pytest.approx(pt.parse_time(st, tpops["created"]), abs=1.0)
    assert gauss["instance"] == {"id": _iid(model), "name": pn.ids(st).instance_name}
    assert tpops["instance_id"] == _iid(model) and gauss["fail_reason"] is None
    err = _err(model, "api.gaussdb.job.detail", {"id": "00000000-0000-0000-0000-000000000000"})
    assert (err.status, err.code) == (404, "DBS.280011")


# -- 操作日志 --------------------------------------------------------------------------

def test_audit_operations_shape_window_sort_and_filters(model):
    st = _state(model)
    data = _api(model, "api.tpops.audit.operations", {"limit": 100})
    assert data["total_count"] == len(pc.operations_at(st, AT)) == 6
    for tr in data["traces"]:
        assert Z_TIME.match(tr["occur_time"]) and tr["service_type"] == "GaussDB"
        assert tr["trace_rating"] == "normal" and tr["code"] == 200 and tr["message"] is None
    times = [tr["occur_time"] for tr in data["traces"]]
    assert times == sorted(times, reverse=True)
    asc = _api(model, "api.tpops.audit.operations", {"sort_dir": "asc", "limit": 2, "offset": 1})
    assert [tr["occur_time"] for tr in asc["traces"]] == sorted(times)[1:3]
    swapped = _api(model, "api.tpops.audit.operations", {"sort_key": "asc", "sort_dir": "occur_time", "limit": 100})
    assert [tr["occur_time"] for tr in swapped["traces"]] == sorted(times)
    newest = pc.operations_at(st, AT)[0]
    win = {"start_time": pt.iso_z(st, newest.at - 60), "end_time": pt.iso_z(st, newest.at + 60) + "+0800"}
    one = _api(model, "api.tpops.audit.operations", win)
    assert one["total_count"] == 1 and one["traces"][0]["trace_name"] == newest.trace_name
    auditor = _api(model, "api.tpops.audit.operations", {"user_name": "sec_auditor"})
    assert auditor["total_count"] == 2
    assert _err(model, "api.tpops.audit.operations", {"trace_rating": "bad"}).code == "DBS.280001"
    assert _err(model, "api.tpops.audit.operations", {"sort_key": "nope"}).code == "DBS.280001"


# -- 租户 ------------------------------------------------------------------------------

def test_centralized_instance_has_no_tenants(model):
    assert _raw(model, "api.gaussdb.tenant.list", {"instance_id": _iid(model)}) == {"total_count": 0, "pdb_infos": []}
    err = _err(model, "api.gaussdb.tenant.config", {"instance_id": _iid(model), "pdb_id": "0" * 32 + "po08"})
    assert (err.status, err.code) == (400, "DBS.6013084")


# -- 参数模板与实例参数 ----------------------------------------------------------------------

def test_templates_list_and_detail(model):
    st = _state(model)
    default, custom = pc.templates(st)
    data = _api(model, "api.gaussdb.config.templates")
    assert [c["id"] for c in data["configurations"]] == [default.config_id, custom.config_id]
    assert [c["user_defined"] for c in data["configurations"]] == [False, True]
    assert all(PLAIN_TIME.match(c["updated"]) for c in data["configurations"])
    detail = _raw(model, "api.gaussdb.config.template_detail", {"config_id": custom.config_id})
    assert OFFSET_TIME.match(detail["created_at"]) and OFFSET_TIME.match(detail["updated_at"])
    rows = {p["name"]: p for p in detail["configuration_parameters"]}
    assert rows["work_mem"]["value"] == "64MB" and rows["work_mem"]["data_type"] == "integer"
    assert rows["max_connections"]["need_restart"] is True and rows["max_connections"]["value"] == "1000"
    assert rows["autovacuum"]["data_type"] == "boolean" and rows["autovacuum"]["value_range"] == "on,off"
    sync = rows["synchronous_commit"]
    assert sync["data_type"] == "list" and "remote_apply" in sync["value_range"]
    assert set(rows) == set(st.model.identity.params)


@pytest.mark.parametrize("name,key", [
    ("api.gaussdb.config.template_detail", "config_id"),
    ("api.gaussdb.config.change_history", "config_id"),
    ("api.gaussdb.config.applied_history", "config_id"),
])
def test_unknown_template_is_404(model, name, key):
    err = _err(model, name, {key: "f" * 32 + "pr14"})
    assert (err.status, err.code) == (404, "DBS.200058")


def test_unknown_template_in_compare_is_404(model):
    default, _ = pc.templates(_state(model))
    err = _err(model, "api.gaussdb.config.template_compare", {"source_id": default.config_id, "target_id": "x"})
    assert (err.status, err.code) == (404, "DBS.200058")


def test_change_history_compare_and_applied_follow_platform_edits(pmodel):
    st = _state(pmodel)
    default, custom = pc.templates(st)
    edit_at = pmodel.doc.at("T-2h")
    hist = _raw(pmodel, "api.gaussdb.config.change_history", {"config_id": custom.config_id})
    assert hist["total_count"] == 1
    item = hist["histories"][0]
    assert (item["parameter_name"], item["old_value"], item["new_value"]) == ("work_mem", "64MB", "128MB")
    assert OFFSET_TIME.match(item["updated_at"])
    assert pt.parse_time(st, item["updated_at"]) == pytest.approx(edit_at, abs=1.0)
    assert _raw(pmodel, "api.gaussdb.config.change_history", {"config_id": default.config_id})["histories"] == []
    diff = _api(pmodel, "api.gaussdb.config.template_compare",
                {"source_id": default.config_id, "target_id": custom.config_id})["differences"]
    assert diff == [{"name": "work_mem", "source_value": "64MB", "target_value": "128MB"}]
    applied = _raw(pmodel, "api.gaussdb.config.applied_history", {"config_id": custom.config_id})
    assert applied["total_count"] == 2 and all(h["apply_result"] == "SUCCESS" for h in applied["histories"])
    assert pt.parse_time(st, applied["histories"][0]["applied_at"]) == pytest.approx(edit_at, abs=1.0)
    paged = _raw(pmodel, "api.gaussdb.config.applied_history", {"config_id": custom.config_id, "offset": 1})
    assert paged["histories"] == applied["histories"][1:] and paged["total_count"] == 2


def test_instance_params_and_difference_match_the_world(pmodel):
    st = _state(pmodel)
    iid = _iid(pmodel)
    diff = _api(pmodel, "api.gaussdb.config.instance_difference", {"instance_id": iid})["differences"]
    assert diff == [{"name": "maintenance_work_mem", "instance_value": "4GB", "platform_value": "2GB"}]
    actual = pmodel.identity.params_at(AT, "db-primary")["maintenance_work_mem"]
    assert pc.to_kb(diff[0]["instance_value"]) == float(actual)
    gauss = _raw(pmodel, "api.gaussdb.config.instance", {"instance_id": iid})
    tpops = _raw(pmodel, "api.tpops.config.instance", {"instance_id": iid})
    assert gauss == tpops
    rows = {p["name"]: p for p in gauss["configuration_parameters"]}
    assert rows["work_mem"]["value"] == "128MB" and rows["maintenance_work_mem"]["value"] == "2GB"
    assert pc.to_kb(rows["work_mem"]["value"]) == float(pmodel.identity.params_at(AT, "db-primary")["work_mem"])
    assert set(rows["work_mem"]) == {"name", "value", "type", "description", "restart_required", "value_range",
                                     "risk_description", "is_risk_parameter"}
    assert PLAIN_TIME.match(gauss["updated"])
    assert pt.parse_time(st, gauss["updated"]) == pytest.approx(pmodel.doc.at("T-2h"), abs=1.0)


def test_no_edits_means_no_history_and_no_difference(model):
    _, custom = pc.templates(_state(model))
    assert _raw(model, "api.gaussdb.config.change_history", {"config_id": custom.config_id})["histories"] == []
    assert _raw(model, "api.gaussdb.config.instance_difference", {"instance_id": _iid(model)})["differences"] == []


# -- 库与用户 ----------------------------------------------------------------------------

def test_databases_skip_templates_and_page_by_each_doc(model):
    iid = _iid(model)
    gauss = _raw(model, "api.gaussdb.db.databases", {"instance_id": iid})
    assert [d["name"] for d in gauss["databases"]] == ["postgres", "coredb"] and gauss["total_count"] == 2
    for d in gauss["databases"]:
        assert re.match(r"^\d+ MB$", d["size"]) and d["character_set"] == "UTF8"
        assert d["compatibility_type"] == "GaussDB"
    assert gauss["databases"][0]["size"] == "98 MB"
    tpops = _raw(model, "api.tpops.db.databases", {"instance_id": iid})
    assert "compatibility_type" not in tpops["databases"][0]
    assert _raw(model, "api.gaussdb.db.databases", {"instance_id": iid, "limit": 1, "offset": 1})["databases"][0][
        "name"] == "coredb"
    assert _raw(model, "api.tpops.db.databases", {"instance_id": iid, "limit": 1, "offset": 1})["databases"][0][
        "name"] == "coredb"


def test_users_are_the_known_accounts_without_password_fields(model):
    iid = _iid(model)
    data = _raw(model, "api.gaussdb.db.users", {"instance_id": iid, "limit": 100})
    names = [u["name"] for u in data["users"]]
    assert names[0] == model.identity.initial_user and len(names) == len(set(names)) == data["total_count"]
    assert {model.identity.grmp_user, "app_owner", "trade_user", "rpt_user"} <= set(names)
    assert data["users"][0]["attribute"]["rolsuper"] is True
    assert all(u["attribute"]["rolsuper"] is False for u in data["users"][1:])
    assert not any("password" in k for u in data["users"] for k in u["attribute"])
    tpops = _raw(model, "api.tpops.db.users", {"instance_id": iid, "limit": "3", "offset": "1"})
    assert [u["name"] for u in tpops["users"]] == names[1:4]
    paged = _raw(model, "api.gaussdb.db.users", {"instance_id": iid, "limit": 3, "offset": 1})
    assert [u["name"] for u in paged["users"]] == names[3:6]
    assert api_db.known_users(_state(model)) == names


# -- 通用:实例校验、确定性、敏感字段与禁用字样 ------------------------------------------------------

def _common_values(m):
    st = _state(m)
    default, custom = pc.templates(st)
    iid = _iid(m)
    hour_ms = {"start_time": pt.epoch_ms(st, AT - 3600), "end_time": pt.epoch_ms(st, AT)}
    hour_z = {"start_time": pt.iso_z(st, AT - 3600), "end_time": pt.iso_z(st, AT)}
    inst = {"instance_id": iid}
    return {
        "api.gaussdb.task.list": dict(hour_ms, limit=10, offset=0),
        "api.gaussdb.job.detail": {"id": pc.tasks_at(st, AT)[0].job_id},
        "api.tpops.job.status": {"id": pc.tasks_at(st, AT)[0].job_id},
        "api.tpops.audit.operations": dict(hour_z, limit=10, offset=0),
        "api.gaussdb.tenant.list": inst,
        "api.gaussdb.config.templates": {"limit": 10, "offset": 0},
        "api.gaussdb.config.template_detail": {"config_id": custom.config_id},
        "api.gaussdb.config.template_compare": {"source_id": default.config_id, "target_id": custom.config_id},
        "api.gaussdb.config.instance": inst,
        "api.gaussdb.config.instance_difference": inst,
        "api.gaussdb.config.change_history": {"config_id": custom.config_id, "limit": 10, "offset": 0},
        "api.gaussdb.config.applied_history": {"config_id": custom.config_id, "limit": 10, "offset": 0},
        "api.tpops.config.instance": inst,
        "api.gaussdb.db.databases": dict(inst, limit=10, offset=0),
        "api.gaussdb.db.users": dict(inst, limit=10, offset=0),
        "api.tpops.db.databases": dict(inst, limit=10, offset=0),
        "api.tpops.db.users": dict(inst, limit=10, offset=0),
    }


ALL_NAMES = sorted(["api.gaussdb.task.list", "api.gaussdb.job.detail", "api.tpops.job.status",
                    "api.tpops.audit.operations", "api.gaussdb.tenant.list", "api.gaussdb.config.templates",
                    "api.gaussdb.config.template_detail", "api.gaussdb.config.template_compare",
                    "api.gaussdb.config.instance", "api.gaussdb.config.instance_difference",
                    "api.gaussdb.config.change_history", "api.gaussdb.config.applied_history",
                    "api.tpops.config.instance", "api.gaussdb.db.databases", "api.gaussdb.db.users",
                    "api.tpops.db.databases", "api.tpops.db.users"])
INSTANCE_BOUND = [n for n in ALL_NAMES if "config.instance" in n or ".db." in n or "tenant" in n]


@pytest.mark.parametrize("name", ALL_NAMES)
def test_deterministic_conn_independent_and_clean(pmodel, name):
    values = _common_values(pmodel)[name]
    first = _raw(pmodel, name, values, "db-primary")
    assert _raw(pmodel, name, values, "db-primary") == first
    assert _raw(pmodel, name, values, "db-standby2") == first
    assert sensitive_keys(first) == []
    assert not FORBIDDEN.search(json.dumps(first, ensure_ascii=False))
    assert _api(pmodel, name, values, "db-standby1") is not None


@pytest.mark.parametrize("name", INSTANCE_BOUND + ["api.gaussdb.tenant.config"])
def test_wrong_instance_is_404(model, name):
    extra = {"pdb_id": "0" * 32 + "po08"} if name.endswith("tenant.config") else {}
    values = dict(_common_values(model).get(name, {}), instance_id="0" * 32 + "in14", **extra)
    err = _err(model, name, values)
    assert (err.status, err.code) == (404, "DBS.200002")
