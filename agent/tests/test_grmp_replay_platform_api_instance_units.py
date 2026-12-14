"""回放后端的管控 API:实例、拓扑、主机与周边配置(projectors/api_instance.py、api_topology.py、api_host.py)。

  - 实例状态随平台模型:主机宕机 → 实例 ABNORMAL、节点 ABNORMAL;每晚全量备份窗口内 → BACKING UP;
  - 组件列表(GaussDB / TPOPS 两种形态)、主备平衡、扩展信息、高级特性;
  - 主机列表(宕机为 fault)、标准化检查、机房、Agent、规格、部署形态、标签、插件、日志推送持久化;
  - 通用参数下 T、T+90s、T+300s 不抛异常;确定性(两次调用、换连接实例结果相同);实例 ID 不对回 404;
    原始响应里没有敏感字段和禁用字样。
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
from grmp_middleware.grmp_mock.replay.model import platform_backup as pb  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_nodes as pn  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_time as pt  # noqa: E402
from grmp_middleware.grmp_mock.replay.run import FixedClock, run_api  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State, WorldModel  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
LCK3 = ROOT / "eval" / "harbor" / "scenarios" / "LCK-3"
ANCHOR = 1_765_000_000.0
NOW = 10.0
FORBIDDEN = re.compile(r"\b(mock|test|scenario)\b|剧本|题号|场景", re.I)
OFFSET_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+0800$")
REGISTRY = ApiRegistry()
FAULT_AT = "T-30m"
INSTANCE_APIS = (
    "api.gaussdb.instance.components", "api.tpops.instance.components", "api.gaussdb.instance.ha_balance",
    "api.gaussdb.instance.extend_info", "api.tpops.instance.extend_info", "api.tpops.instance.features",
    "api.tpops.agent.status", "api.gaussdb.tags.instance", "api.gaussdb.plugin.extensions",
    "api.gaussdb.plugin.installed", "api.gaussdb.log.persistence_status",
)


@pytest.fixture(scope="module")
def model():
    return WorldModel.load(LCK3, BASE)


def _with_hosts(model, hosts):
    raw = model.doc.raw
    return WorldModel(world.compile_doc(dict(raw, platform=dict(raw.get("platform") or {}, hosts=hosts))))


@pytest.fixture(scope="module")
def fault_model(model):
    return _with_hosts(model, [{"node": "dn_6002", "status": [["start", "normal"], [FAULT_AT, "fault"]]}])


def _backend(model, t=NOW):
    return ReplayBackend(model, FixedClock(ANCHOR, t), latency=False)


def _state(model, t=NOW):
    return State(model, "db-primary", t, "postgres", _backend(model, t).clock.local)


def _g(model, node):
    """节点在 GaussDB 接口里的名字(<实例名>_gaussdbv5dn<序号>_0)。"""
    return pn.ids(_state(model)).node_by_name(node).gauss_name


def _t(model, node):
    """节点在 TPOPS 接口里的名字与主机名(<实例名>_root_<序号-1>)。"""
    return pn.ids(_state(model)).node_by_name(node).tpops_name


def _api(model, name, params=None, t=NOW, conn="db-primary"):
    return run_api(_backend(model, t), name, dict(params or {}), conn)["data"]


def _raw(model, name, params=None, t=NOW, conn="db-primary"):
    """投影器的原始响应体(不经响应过滤),查敏感字段与禁用字样用。"""
    backend = _backend(model, t)
    entry = REGISTRY.find(name)
    typed = parse_values(entry, dict(params or {}))
    request = build_request(entry, typed, {"project_id": backend.project_id()})
    return backend.execute_api(entry, typed, request, conn)


def _generic(model):
    """一致性检查的通用参数 + 本组接口另需的必填参数。"""
    st = _state(model)
    ids = pn.ids(st)
    iid = {"instance_id": ids.instance_id}
    host = pn.host_id(st, pn.primary_name(st))
    return {
        "api.gaussdb.instance.list": {}, "api.tpops.instance.list": {},
        "api.gaussdb.instance.components": iid, "api.tpops.instance.components": iid,
        "api.gaussdb.instance.ha_balance": iid,
        "api.gaussdb.instance.extend_info": dict(iid, key="BackupSet"),
        "api.tpops.instance.extend_info": dict(iid, key="BackupSet"),
        "api.tpops.instance.features": iid,
        "api.tpops.host.list": {}, "api.tpops.host.check_results": {"host_id": host},
        "api.tpops.datacenter.list": {}, "api.tpops.agent.list": iid, "api.tpops.agent.status": iid,
        "api.gaussdb.engine.flavors": {}, "api.gaussdb.instance.deployment_form": iid,
        "api.gaussdb.tags.instance": iid,
        "api.gaussdb.plugin.extensions": dict(iid, plugin_name="postgis", db_name="coredb"),
        "api.gaussdb.plugin.installed": iid, "api.gaussdb.log.persistence_status": iid,
    }


# -- 通用:不抛异常、确定性、敏感字段与禁用字样、404 ------------------------------------------------

def test_every_api_runs_with_generic_params_at_t_t90_t300(model):
    for name, params in _generic(model).items():
        for t in (NOW, NOW + 90.0, NOW + 300.0):
            assert _api(model, name, params, t=t) is not None, name


def test_outputs_are_deterministic_and_independent_of_the_connection(model):
    for name, params in _generic(model).items():
        first = _raw(model, name, params)
        assert first == _raw(model, name, params) == _raw(model, name, params, conn="db-standby2"), name
        assert json.dumps(first, sort_keys=True) == json.dumps(_raw(model, name, params), sort_keys=True)


def test_raw_payloads_have_no_sensitive_keys_or_forbidden_words(model, fault_model):
    for m in (model, fault_model):
        for name, params in _generic(model).items():
            body = _raw(m, name, params)
            assert sensitive_keys(body) == [], name
            assert not FORBIDDEN.search(json.dumps(body, ensure_ascii=False)), name


@pytest.mark.parametrize("name", INSTANCE_APIS)
def test_wrong_instance_id_is_404(model, name):
    params = dict(_generic(model)[name], instance_id="0" * 32 + "in14")
    with pytest.raises(ApiPlatformError) as exc:
        _api(model, name, params)
    assert (exc.value.status, exc.value.code) == (404, "DBS.200002")


# -- 实例状态 ----------------------------------------------------------------------------------

def test_host_fault_makes_instance_and_node_abnormal(fault_model):
    for name in ("api.gaussdb.instance.list", "api.tpops.instance.list"):
        item = _api(fault_model, name)["instances"][0]
        assert item["status"] == "ABNORMAL"
        shown = _t if name.startswith("api.tpops.") else _g
        assert {n["name"]: n["status"] for n in item["nodes"]} == {
            shown(fault_model, "dn_6001"): "ACTIVE", shown(fault_model, "dn_6002"): "ABNORMAL",
            shown(fault_model, "dn_6003"): "ACTIVE"}
        before = _api(fault_model, name, t=-3600.0)["instances"][0]           # 宕机之前
        assert before["status"] == "ACTIVE" and all(n["status"] == "ACTIVE" for n in before["nodes"])


def test_instance_is_backing_up_inside_the_nightly_full_backup(model):
    st = _state(model)
    nightly = [b for b in pb.all_backups(st) if b.type == pb.FULL and b.end is not None and b.end < 0]
    b = nightly[-1]
    t = b.start + 120.0
    assert pb.running_full(_state(model, t), t) is not None
    for name in ("api.gaussdb.instance.list", "api.tpops.instance.list"):
        item = _api(model, name, t=t)["instances"][0]
        assert item["status"] == "BACKING UP" and all(n["status"] == "ACTIVE" for n in item["nodes"])
        assert _api(model, name, t=b.end + 60.0)["instances"][0]["status"] == "ACTIVE"


# -- 组件与主备平衡 ------------------------------------------------------------------------------

def test_gaussdb_components_follow_the_doc_shape(model):
    iid = pn.ids(_state(model)).instance_id
    body = _api(model, "api.gaussdb.instance.components", {"instance_id": iid})
    names = [n["name"] for n in body["nodes"]]
    assert body["total_count"] == 3 and names == [_g(model, n) for n in ("dn_6001", "dn_6002", "dn_6003")]
    inst = pn.ids(_state(model)).instance_name
    assert names == ["%s_gaussdbv5dn%d_0" % (inst, k) for k in (1, 2, 3)]
    first = body["nodes"][0]
    assert set(first) == {"components", "id", "name", "availability_zone_id", "description", "status"}
    assert first["components"] == [
        {"id": "cm_1", "role": "master", "status": "Primary", "distributed_id": "", "type": "CM", "detail": ""},
        {"id": "etcd_7001", "role": "master", "status": "StateLeader", "distributed_id": "", "type": "ETCD",
         "detail": ""},
        {"id": "dn_6001", "role": "master", "status": "Primary", "distributed_id": "60011", "type": "DN",
         "detail": "Normal"}]
    assert [n["availability_zone_id"] for n in body["nodes"]] == ["az1", "az1", "az2"]
    assert all(n["status"] == "normal" for n in body["nodes"])


def test_gaussdb_components_filter_and_page(model):
    iid = pn.ids(_state(model)).instance_id
    dn = _api(model, "api.gaussdb.instance.components", {"instance_id": iid, "component_type": "dn"})
    assert all([c["type"] for c in n["components"]] == ["DN"] for n in dn["nodes"])
    az2 = _api(model, "api.gaussdb.instance.components", {"instance_id": iid, "availability_zone_id": "az2"})
    assert az2["total_count"] == 1 and az2["nodes"][0]["name"] == _g(model, "dn_6003")
    paged = _api(model, "api.gaussdb.instance.components", {"instance_id": iid, "limit": "1", "offset": "1"})
    assert paged["total_count"] == 3 and [n["name"] for n in paged["nodes"]] == [_g(model, "dn_6002")]
    with pytest.raises(ApiPlatformError):
        _api(model, "api.gaussdb.instance.components", {"instance_id": iid, "component_type": "XX"})


def test_tpops_components_have_hostname_and_typed_ids(model):
    iid = pn.ids(_state(model)).instance_id
    body = _api(model, "api.tpops.instance.components", {"instance_id": iid})
    assert body["total_count"] == 9
    inst = pn.ids(_state(model)).instance_name
    assert [n["hostname"] for n in body["nodes"]] == ["%s_root_%d" % (inst, k) for k in (0, 1, 2)]
    assert [n["name"] for n in body["nodes"]] == [n["hostname"] for n in body["nodes"]]
    comps = body["nodes"][1]["components"]
    assert comps[0]["distributed_id"] is None and comps[0]["detail"] is None
    assert comps[2] == {"id": "dn_6002", "role": "slave", "status": "Standby", "distributed_id": 60011,
                        "type": "DN", "detail": "Normal"}
    one = _api(model, "api.tpops.instance.components", {"instance_id": iid, "hostname": _t(model, "dn_6003")})
    assert [n["name"] for n in one["nodes"]] == [_t(model, "dn_6003")] and one["total_count"] == 3


def test_host_fault_takes_its_components_down(fault_model):
    iid = pn.ids(_state(fault_model)).instance_id
    body = _api(fault_model, "api.gaussdb.instance.components", {"instance_id": iid})
    down = body["nodes"][1]
    assert down["name"] == _g(fault_model, "dn_6002") and down["status"] == "abnormal"
    assert all(c["status"] == "Down" for c in down["components"]) and down["components"][2]["detail"] == "Disconnected"
    assert body["nodes"][0]["components"][2]["status"] == "Primary"


def test_abnormal_host_only_takes_the_dn_down(model):
    m = _with_hosts(model, [{"node": "dn_6003", "status": [["start", "normal"], ["T-5m", "abnormal"]]}])
    iid = pn.ids(_state(m)).instance_id
    node = _api(m, "api.gaussdb.instance.components", {"instance_id": iid})["nodes"][2]
    assert [c["status"] for c in node["components"]] == ["Standby", "StateFollower", "Down"]
    hosts = _api(m, "api.tpops.host.list")["hosts"]
    assert next(h for h in hosts if h["name"] == _t(m, "dn_6003"))["status"] == "in_use"


def test_ha_balance_extend_info_and_features(model):
    iid = pn.ids(_state(model)).instance_id
    assert _api(model, "api.gaussdb.instance.ha_balance", {"instance_id": iid}) == {"balanced": True}
    for name in ("api.gaussdb.instance.extend_info", "api.tpops.instance.extend_info"):
        assert _api(model, name, {"instance_id": iid, "key": "XbsaRoute"}) == {"key": "XbsaRoute", "value": ""}
        with pytest.raises(ApiPlatformError) as exc:
            _api(model, name, {"instance_id": iid, "key": "Nope"})
        assert exc.value.status == 400 and "[key]" in exc.value.msg
    feat = _api(model, "api.tpops.instance.features", {"instance_id": iid})["features"]
    assert [(f["name"], f["status"], f["value"]) for f in feat] == [("vector", "off", "off")]


# -- 主机、机房、Agent ---------------------------------------------------------------------------

def test_host_list_matches_nodes(model):
    st = _state(model)
    body = _api(model, "api.tpops.host.list")
    assert body["total_count"] == 3
    hosts = body["hosts"]
    assert [h["id"] for h in hosts] == [pn.host_id(st, n) for n in ("dn_6001", "dn_6002", "dn_6003")]
    assert [h["data_center"] for h in hosts] == ["DC01", "DC01", "DC02"]
    assert hosts[2]["data_center_id"] == pn.datacenter_id(st, "DC02")
    assert all(h["status"] == "in_use" and OFFSET_TIME.match(h["created_at"]) for h in hosts)
    assert hosts[0]["spec"]["vcpus"] == 64 and hosts[0]["spec"]["mem"] == 512 and hosts[0]["ip"]["data_ip"] == "10.0.0.9"


def test_host_list_filters_sorts_and_pages(model):
    st = _state(model)
    dc2 = _api(model, "api.tpops.host.list", {"data_center_id": pn.datacenter_id(st, "DC02")})
    assert [h["name"] for h in dc2["hosts"]] == [_t(model, "dn_6003")]
    page = _api(model, "api.tpops.host.list", {"limit": "1", "offset": "1", "sort_key": "name", "sort_order": "desc"})
    assert page["total_count"] == 3 and [h["name"] for h in page["hosts"]] == [_t(model, "dn_6002")]
    for bad in ({"sort_key": "spec"}, {"sort_order": "up"}, {"limit": "0"}):
        with pytest.raises(ApiPlatformError):
            _api(model, "api.tpops.host.list", bad)


def test_host_fault_shows_in_host_list_and_agent_status(fault_model):
    st = _state(fault_model)
    hosts = {h["name"]: h for h in _api(fault_model, "api.tpops.host.list")["hosts"]}
    sb1, prim = _t(fault_model, "dn_6002"), _t(fault_model, "dn_6001")
    assert hosts[sb1]["status"] == "fault" and hosts[prim]["status"] == "in_use"
    assert hosts[sb1]["updated_at"] == pt.iso_offset(st, -1800.0)
    for wanted in ("fault", "故障"):
        assert _api(fault_model, "api.tpops.host.list", {"status": wanted})["total_count"] == 1
    iid = pn.ids(st).instance_id
    nodes = _api(fault_model, "api.tpops.agent.status", {"instance_id": iid})["node_list"]
    assert [n["agent_status"] for n in nodes] == ["WORKING", "ABNORMAL", "WORKING"]
    assert _api(fault_model, "api.tpops.agent.list")["instances"][0]["instance_status"] == "abnormal"


def test_check_results_datacenters_and_agents(model):
    st = _state(model)
    res = _api(model, "api.tpops.host.check_results", {"host_id": pn.host_id(st, "dn_6001")})
    assert res["total_count"] == 7 and all(r["result"] == "passed" for r in res["detection_results"])
    assert res["detection_results"][0]["actual_result"] == "64"
    with pytest.raises(ApiPlatformError) as exc:
        _api(model, "api.tpops.host.check_results", {"host_id": "nope"})
    assert (exc.value.status, exc.value.code) == (404, "DBS.280011")
    dcs = _api(model, "api.tpops.datacenter.list")
    assert [(d["name"], d["hosts_num"]) for d in dcs["data_centers"]] == [("DC01", 2), ("DC02", 1)]
    agents = _api(model, "api.tpops.agent.list")["instances"]
    assert agents[0]["id"] == pn.ids(st).instance_id and agents[0]["mode"] == "Ha"
    assert re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3}$", agents[0]["created_at"])
    assert _api(model, "api.tpops.agent.list", {"upgrade_status": "unupgraded"})["total_count"] == 0
    assert _api(model, "api.tpops.agent.list", {"instance_id": "x"})["instances"] == []


# -- 规格、部署形态、标签、插件、日志推送 ----------------------------------------------------------------

def test_flavors_and_deployment_form(model):
    body = _api(model, "api.gaussdb.engine.flavors")
    assert body["total"] == 1 and body["flavors"][0]["vcpus"] == "64" and body["flavors"][0]["ram"] == "512"
    assert body["flavors"][0]["availability_zone"] == ["az1", "az2"]
    assert _api(model, "api.gaussdb.engine.flavors", {"ha_mode": "combined"})["total"] == 0
    form = _api(model, "api.gaussdb.instance.deployment_form", {"solution": "triset"})
    assert form == {"initial_node_num": 3, "solution": "triset", "shard_num": 1, "replica_num": 3}
    with pytest.raises(ApiPlatformError):
        _api(model, "api.gaussdb.instance.deployment_form", {"solution": "single"})


def test_tags_plugins_and_log_persistence(model):
    iid = pn.ids(_state(model)).instance_id
    assert _api(model, "api.gaussdb.tags.instance", {"instance_id": iid}) == {"tags": [], "total_count": 0}
    assert _api(model, "api.gaussdb.plugin.installed", {"instance_id": iid}) == []
    ext = {"instance_id": iid, "plugin_name": "postgis", "db_name": "coredb"}
    assert _api(model, "api.gaussdb.plugin.extensions", ext) == []
    with pytest.raises(ApiPlatformError):
        _api(model, "api.gaussdb.plugin.extensions", dict(ext, db_name="nodb"))
    raw = _raw(model, "api.gaussdb.log.persistence_status", {"instance_id": iid})
    assert raw["switch_status"] == "off" and raw["log_collect_ranges"] == [] and raw["cluster_mode"] == "Ha"
    assert [n["action_status"] for n in raw["current_nodes"]] == ["closed"] * 3
