"""回放后端的管控 API(回放 mock 设计 §3.1、§3.3):

  - ReplayBackend.execute_api:State(此刻)→ API 投影器 → 原始响应体;没有投影器回 HTTP 501 并在 stderr 提示(不回空)
  - API 调用的自然时延 0.3–0.8 秒(确定性抖动)
  - projectors.load_all_api:汇总 api_*.py 的 API_PROJECTORS,重名报错
  - api.gaussdb.instance.list / api.tpops.instance.list:与世界的 instances、identity 一致,ID 由世界种子确定、多次调用稳定
  - 经 mock 接口二全程:信封 type=json、过滤后没有敏感字段
"""
import dataclasses
import io
import json
import pathlib
import re
import sys
import types

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from common.grmp.api_entry import (  # noqa: E402
    PlatformRequest, build_request, filter_response, parse_entry, parse_values, sensitive_keys)
from common.grmp.settings import Settings  # noqa: E402
from grmp_middleware.grmp_mock import api_invoke, api_platform as ap  # noqa: E402
from grmp_middleware.grmp_mock import instances as inst, server, store as st  # noqa: E402
from grmp_middleware.grmp_mock.replay import projectors, world  # noqa: E402
from grmp_middleware.grmp_mock.replay.backend import ReplayBackend  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_ids  # noqa: E402
from grmp_middleware.grmp_mock.replay.projectors import api_instance  # noqa: E402
from grmp_middleware.grmp_mock.replay.run import FixedClock, run_api  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import WorldModel  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
LCK3 = ROOT / "eval" / "harbor" / "scenarios" / "LCK-3"
TOKEN = "0123456789abcdef0123456789abcdef"
LIST_PATH = "/example/grmp/diagnostic/agent/common-operations"
INSTANCE_ID = re.compile(r"^[0-9a-f]{32}in14$")
NODE_ID = re.compile(r"^[0-9a-f]{32}no14$")

GAUSSDB_LIST = {
    "name": "api.gaussdb.instance.list", "kind": "api", "product": "gaussdb", "method": "GET",
    "path": "/gaussdb/v3.3/{project_id}/instances", "readonly": True,
    "params": [{"key": k, "type": t, "in": "query", "required": False}
               for k, t in (("id", "STRING"), ("name", "STRING"), ("offset", "INTEGER"), ("limit", "INTEGER"))],
    "fixed": {"datastore_type": "GaussDB"}, "response": {"keep": ["total_count", "instances"], "drop": []},
    "limits": {"timeout_s": 10},
}
TPOPS_LIST = dict(GAUSSDB_LIST, name="api.tpops.instance.list", product="tpops", path="/gaussdb/v3.2/instances")
NO_PROJECTOR = dict(GAUSSDB_LIST, name="api.gaussdb.nothing.here", path="/gaussdb/v3/{project_id}/nothing")


class _World:
    """只带 doc 与 identity 的世界替身(平台 ID 只用这两样);普通对象,能当弱引用缓存的键。"""

    def __init__(self, doc, identity):
        self.doc = doc
        self.identity = identity


@pytest.fixture(scope="module")
def model():
    return WorldModel.load(LCK3, BASE)


def _backend(model, latency=False, sleep=None, log=None):
    clk = FixedClock(1_765_000_000.0, 10.0)
    return ReplayBackend(model, clk, latency=latency, sleep=sleep or (lambda s: None), log=log or sys.stderr)


def _call(backend, raw, values=None, instance="db-primary"):
    entry = parse_entry(raw, raw["name"])
    typed = parse_values(entry, values or {})
    request = build_request(entry, typed, {"project_id": backend.project_id()})
    return entry, backend.execute_api(entry, typed, request, instance)


# -- 投影器的汇总 ------------------------------------------------------------------------------

def test_load_all_api_has_the_instance_lists_and_returns_a_copy():
    table = projectors.load_all_api()
    assert table["api.gaussdb.instance.list"] is api_instance.gaussdb_instance_list
    assert table["api.tpops.instance.list"] is api_instance.tpops_instance_list
    table.pop("api.gaussdb.instance.list")
    assert "api.gaussdb.instance.list" in projectors.load_all_api()     # 改返回值不影响缓存


def test_merge_api_tables_refuses_duplicates_and_missing_tables():
    a = types.SimpleNamespace(__name__="pkg.api_a", API_PROJECTORS={"api.gaussdb.x.y": len})
    b = types.SimpleNamespace(__name__="pkg.api_b", API_PROJECTORS={"api.gaussdb.x.y": str})
    with pytest.raises(ValueError, match="重复登记"):
        projectors.merge_api_tables([a, b])
    with pytest.raises(ValueError, match="没有导出 API_PROJECTORS"):
        projectors.merge_api_tables([types.SimpleNamespace(__name__="pkg.api_c")])
    assert projectors.merge_api_tables([a]) == {"api.gaussdb.x.y": len}


# -- 平台 ID --------------------------------------------------------------------------------

def test_platform_ids_are_deterministic_and_shaped_like_huawei_ids(model):
    ids = platform_ids.ids_for(model)
    again = platform_ids.ids_for(WorldModel.load(LCK3, BASE))
    assert ids == again                                                 # 同一世界,重新载入也一样
    assert INSTANCE_ID.match(ids.instance_id) and re.match(r"^[0-9a-f]{32}$", ids.project_id)
    assert [n.node_name for n in ids.nodes] == [i.node_name for i in model.doc.instances]
    assert all(NODE_ID.match(n.node_id) for n in ids.nodes) and len({n.node_id for n in ids.nodes}) == 3
    assert ids.seed == str(model.identity.system_identifier)
    assert platform_ids.instance_id("other-seed") != ids.instance_id


def test_platform_ids_world_overrides_and_bad_values(model):
    fixed = "b331ed66cc3249f78bc20737308c01f4in14"
    raw = dict(model.doc.raw, platform={"ids": {"instance_id": fixed, "project_id": "ab" * 16, "seed": "s1"}})
    over = _World(world.compile_doc(raw), model.identity)
    ids = platform_ids.ids_for(over)
    assert ids.instance_id == fixed and ids.project_id == "ab" * 16 and ids.seed == "s1"
    assert ids.nodes[0].node_id == platform_ids.node_id("s1", "dn_6001")
    # 写法不对:载入世界时(platform_spec 整节校验)就报;绕过载入直接取 ID,platform_ids 自己也会报
    with pytest.raises(world.WorldError, match="instance_id"):
        world.compile_doc(dict(model.doc.raw, platform={"ids": {"instance_id": "x1"}}))
    bad_doc = dataclasses.replace(model.doc, raw=dict(model.doc.raw, platform={"ids": {"instance_id": "x1"}}))
    with pytest.raises(world.WorldError, match="instance_id"):
        platform_ids.ids_for(_World(bad_doc, model.identity))


@pytest.mark.parametrize("raw, want", [
    ("x", "platform.ids 必须是映射"),
    ({"seed": "s", "zone": "a"}, "认不出的键 zone"),
    ({"seed": True}, "platform.ids.seed"),
    ({"seed": ["a"]}, "platform.ids.seed"),
    ({"project_id": "AB" * 16}, "platform.ids.project_id"),          # 大写不收:要拼进请求路径
    ({"instance_id": "ab" * 16}, "platform.ids.instance_id"),        # 少了 in14 这类后缀
    ({"instance_name": "9x"}, "platform.ids.instance_name"),
])
def test_check_ids_is_the_single_rule_for_platform_ids(raw, want):
    with pytest.raises(world.WorldError, match=re.escape(want)):
        platform_ids.check_ids(raw)


def test_check_ids_accepts_unset_auto_and_valid_values_and_returns_a_copy():
    assert platform_ids.check_ids(None) == {} and platform_ids.check_ids("") == {}
    raw = {"seed": 2026, "project_id": "auto", "instance_id": "", "instance_name": "gauss-9e88"}
    out = platform_ids.check_ids(raw)
    assert out == raw and out is not raw
    assert platform_ids.IDS_KEYS == {"seed", "project_id", "instance_id", "instance_name"}


# -- execute_api ------------------------------------------------------------------------------

def test_gaussdb_instance_list_matches_the_world(model):
    backend = _backend(model)
    _, body = _call(backend, GAUSSDB_LIST)
    ids = platform_ids.ids_for(model)
    assert body["total_count"] == 1 and len(body["instances"]) == 1
    item = body["instances"][0]
    assert item["id"] == ids.instance_id and item["name"] == ids.instance_name and item["status"] == "ACTIVE"
    assert item["type"] == "centralization_standard" and item["port"] == 8000
    assert item["datastore"]["complete_kernel_version"] == model.identity.kernel
    assert item["datastore"]["complete_kernel_version"] in model.identity.version   # 与 env.fingerprint 的版本串同源
    assert item["flavor_info"] == {"vcpu": 64, "mem": 512} and item["volume"]["size"] == 4096
    # 平台节点名是文档风格的 <实例名>_gaussdbv5dn<序号>_0,与库内 dn_6001 不同;节点按数据 IP 对到世界里的实例
    world_nodes = [("%s_gaussdbv5dn%d_0" % (ids.instance_name, k), i.data_ip, "slave" if i.is_standby else "master")
                   for k, i in enumerate(model.doc.instances, start=1)]
    assert [(n["name"], n["data_ip"], n["role"]) for n in item["nodes"]] == world_nodes
    assert [n["id"] for n in item["nodes"]] == [n.node_id for n in ids.nodes]
    assert item["private_ips"] == [" / ".join(i.data_ip for i in model.doc.instances)]
    assert all(n["status"] == "ACTIVE" for n in item["nodes"])


def test_tpops_instance_list_uses_its_own_shape(model):
    _, body = _call(_backend(model), TPOPS_LIST)
    item = body["instances"][0]
    assert item["type"] == "Ha" and set(item["datastore"]) == {"type", "version"}
    assert "flavor_info" not in item and "volume" not in item
    inst = platform_ids.ids_for(model).instance_name
    assert [n["hostname"] for n in item["nodes"]] == ["%s_root_%d" % (inst, k) for k in range(3)]
    assert [n["name"] for n in item["nodes"]] == [n["hostname"] for n in item["nodes"]]
    _, gauss = _call(_backend(model), GAUSSDB_LIST)
    assert item["id"] == gauss["instances"][0]["id"]                    # 两个平台看到的是同一个实例
    assert [n["id"] for n in item["nodes"]] == [n["id"] for n in gauss["instances"][0]["nodes"]]


def test_instance_list_is_stable_across_calls_instances_and_times(model):
    backend = _backend(model)
    _, first = _call(backend, GAUSSDB_LIST)
    _, again = _call(backend, GAUSSDB_LIST)
    _, from_standby = _call(backend, GAUSSDB_LIST, instance="db-standby2")
    backend.clock._at = 400.0  # noqa: SLF001 —— 换一个场景时刻
    _, later = _call(backend, GAUSSDB_LIST)
    assert first == again == from_standby == later
    assert json.dumps(first, sort_keys=True) == json.dumps(again, sort_keys=True)


@pytest.mark.parametrize("values,total,count", [
    ({}, 1, 1), ({"name": "*gauss"}, 1, 1), ({"name": "gauss"}, 0, 0), ({"offset": "1"}, 1, 0),
    ({"limit": "1"}, 1, 1),
])
def test_instance_list_filters_and_pages(model, values, total, count):
    _, body = _call(_backend(model), GAUSSDB_LIST, values)
    assert body["total_count"] == total and len(body["instances"]) == count


def test_instance_list_filters_by_exact_id(model):
    ids = platform_ids.ids_for(model)
    _, body = _call(_backend(model), GAUSSDB_LIST, {"id": ids.instance_id})
    assert body["total_count"] == 1
    _, body = _call(_backend(model), GAUSSDB_LIST, {"id": "*" + ids.instance_id[-8:]})
    assert body["total_count"] == 1


@pytest.mark.parametrize("values", [{"limit": "0"}, {"limit": "101"}, {"offset": "-1"}, {"id": "*"}])
def test_instance_list_platform_param_errors(model, values):
    with pytest.raises(ap.ApiPlatformError) as exc:
        _call(_backend(model), GAUSSDB_LIST, values)
    assert exc.value.status == 400 and exc.value.code == "DBS.280001"


def test_registered_api_without_projector_is_501_not_empty(model):
    log = io.StringIO()
    with pytest.raises(ap.ApiPlatformError) as exc:
        _call(_backend(model, log=log), NO_PROJECTOR)
    assert exc.value.message() == "管控接口调用失败:HTTP 501 NotImplemented 本环境未开通该接口"
    assert "[REPLAY]" in log.getvalue() and "api.gaussdb.nothing.here" in log.getvalue()


def test_replay_api_calls_have_natural_latency(model):
    sleeps = []
    backend = _backend(model, latency=True, sleep=sleeps.append)
    _call(backend, GAUSSDB_LIST)
    _call(backend, GAUSSDB_LIST)
    assert len(sleeps) == 2 and all(0.25 < s <= 0.8 for s in sleeps)
    assert abs(sleeps[0] - sleeps[1]) < 0.05                            # 同一接口同一秒:同一个目标耗时


def test_project_id_comes_from_the_world(model):
    backend = _backend(model)
    assert backend.project_id() == platform_ids.ids_for(model).project_id
    assert api_invoke.default_project_id(backend) == backend.project_id()


def test_projector_output_survives_the_common_filter(model):
    entry, body = _call(_backend(model), GAUSSDB_LIST)
    assert sensitive_keys(body) == []
    assert filter_response(body, entry.keep, entry.drop) == body


# -- 经 mock 接口二全程 -------------------------------------------------------------------------

def test_mock_invoke_end_to_end_on_the_replay_backend(model, tmp_path):
    store = st.ScriptStore(tmp_path / "wl.db")
    for raw in (GAUSSDB_LIST, NO_PROJECTOR):
        store.register(parse_entry(raw, raw["name"]).to_record())
    backend = _backend(model)
    app = server.App(store=store, instances=inst.InstanceMap(backend.instance_map()), token=TOKEN,
                     settings=Settings(), backend=backend)
    _, listing = app.handle("POST", LIST_PATH, {"auth": TOKEN}, json.dumps({"dataIp": "10.0.0.10"}).encode())
    ids = {d["cmd_name"]: d["id"] for d in listing["result"]["list"]}

    def invoke(name, values):
        body = {"dataIp": "10.0.0.10", "id": ids[name],
                "param": [{"param_name": k, "param_value": v} for k, v in values.items()]}
        return app.handle("POST", LIST_PATH + "/invoke", {"auth": TOKEN}, json.dumps(body).encode())

    status, payload = invoke("api.gaussdb.instance.list", {"limit": "10"})
    assert status == 200 and payload["status"] == "finished" and payload["result"]["type"] == "json"
    assert payload["result"]["data"]["instances"][0]["id"] == platform_ids.ids_for(model).instance_id
    status, payload = invoke("api.gaussdb.instance.list", {"limit": "0"})
    assert status == 200 and payload["msg"] == "管控接口调用失败:HTTP 400 DBS.280001 参数错误。 [limit]"
    status, payload = invoke("api.gaussdb.nothing.here", {})
    assert status == 200 and "result" not in payload and "HTTP 501" in payload["msg"]


def test_request_seen_by_projector_has_project_id_in_path(model):
    seen = []
    backend = _backend(model)
    original = backend._api_projectors["api.gaussdb.instance.list"]  # noqa: SLF001

    def spy(state, typed, request):
        seen.append(request)
        return original(state, typed, request)

    backend._api_projectors = {**backend._api_projectors, "api.gaussdb.instance.list": spy}  # noqa: SLF001
    _call(backend, GAUSSDB_LIST, {"limit": "3"})
    assert isinstance(seen[0], PlatformRequest)
    assert seen[0].path == "/gaussdb/v3.3/%s/instances" % platform_ids.ids_for(model).project_id
    assert seen[0].query == {"datastore_type": "GaussDB", "limit": 3}


@pytest.mark.parametrize("name,values", [
    ("api.gaussdb.instance.list", {"limit": "10"}),
    ("api.tpops.instance.list", {"datastore_type": "gaussdb", "type": "Ha"}),
])
def test_real_registrations_run_through_run_api(model, name, values):
    """本版 registry 里的正式登记(api/ 下)走 replay.run 的同一套流程:类型转换、拼请求、投影、过滤。"""
    result = run_api(_backend(model), name, values, "db-standby1")
    assert result["type"] == "json" and set(result["data"]) == {"total_count", "instances"}
    assert result["data"]["total_count"] == 1
    assert result["data"]["instances"][0]["id"] == platform_ids.ids_for(model).instance_id
    assert sensitive_keys(result["data"]) == []
