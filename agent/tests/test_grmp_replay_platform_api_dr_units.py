"""回放后端的管控 API:跨区域容灾(api_dr)。

  - 没有 platform.dr:关系列表空、操作记录空、监控回 400 DBS.280638 容灾关系记录不存在;
  - 有 platform.dr:一条主实例侧的流式容灾关系;监控的 RPO / RTO 与平台监控的 FORDR 指标同源,阈值取剧本;
    源节点宕机时监控状态 archive_fail;一条搭建容灾的操作记录,按关系 ID 或同步 ID 查得到;
  - 过滤、分页、实例 ID 校验;确定性、与连接的实例无关;没有敏感字段(尤其以 link 结尾的键)与禁用字样。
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
from grmp_middleware.grmp_mock.replay.model import platform_metrics  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_nodes as pn  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_time as pt  # noqa: E402
from grmp_middleware.grmp_mock.replay.projectors import api_dr  # noqa: E402
from grmp_middleware.grmp_mock.replay.run import FixedClock, run_api  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State, WorldModel  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
LCK3 = ROOT / "eval" / "harbor" / "scenarios" / "LCK-3"
AT = 10.0
DR = {"peer": "gauss-dr-01", "type": "stream", "link": "dn_6003", "rpo_threshold_s": 30, "rto_threshold_s": 300}
OFFSET_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+0800$")
Z_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
FORBIDDEN = re.compile(r"(?<![a-z])(mock|test|scenario)(?![a-z])|剧本|题号|LCK-3", re.I)
NAMES = ["api.gaussdb.dr.relations", "api.gaussdb.dr.monitor", "api.gaussdb.dr.operation_history",
         "api.tpops.dr.relations", "api.tpops.dr.monitor", "api.tpops.dr.operation_history"]


@pytest.fixture(scope="module")
def model():
    return WorldModel.load(LCK3, BASE)


def _with_platform(model, **extra):
    raw = dict(model.doc.raw, platform=dict(model.doc.raw["platform"], **extra))
    return WorldModel(world.compile_doc(raw))


@pytest.fixture(scope="module")
def drmodel(model):
    return _with_platform(model, dr=DR)


def _clock():
    return FixedClock(1_765_000_000.0, AT)


def _state(m):
    return State(m, "db-primary", AT, "postgres", _clock().local)


def _raw(m, name, values=None, instance="db-primary"):
    backend = ReplayBackend(m, _clock(), latency=False, sleep=lambda s: None, log=sys.stderr)
    entry = ApiRegistry().find(name)
    typed = parse_values(entry, {k: str(v) for k, v in (values or {}).items()})
    request = build_request(entry, typed, {"project_id": backend.project_id()})
    return backend.execute_api(entry, typed, request, instance)


def _api(m, name, values=None, instance="db-primary"):
    backend = ReplayBackend(m, _clock(), latency=False, sleep=lambda s: None, log=sys.stderr)
    return run_api(backend, name, {k: str(v) for k, v in (values or {}).items()}, instance)["data"]


def _err(m, name, values):
    with pytest.raises(ApiPlatformError) as info:
        _raw(m, name, values)
    return info.value


def _iid(m):
    return pn.ids(_state(m)).instance_id


def _ids(m):
    st = _state(m)
    dr = pn.spec(st).dr
    return api_dr.relation_id(st, dr), api_dr.synchronization_id(st, dr)


def _values(m, name):
    st = _state(m)
    dr = pn.spec(st).dr
    entity = api_dr.relation_id(st, dr) if dr is not None else "0" * 8 + "-0000-0000-0000-" + "0" * 12
    if name.endswith("relations"):
        return {"limit": 10, "offset": 0}
    if name.endswith("monitor"):
        return {"instance_id": _iid(m), "disaster_type": "stream"}
    return {"instance_id": _iid(m), "entity_type": "dr", "entity_id": entity, "limit": 10, "offset": 0}


# -- 没有容灾 ----------------------------------------------------------------------------

def test_without_dr_lists_are_empty_and_monitor_reports_no_relation(model):
    assert _raw(model, "api.gaussdb.dr.relations") == {"total": 0, "relations": []}
    assert _raw(model, "api.tpops.dr.relations") == {"total": 0, "relations": []}
    for name in ("api.gaussdb.dr.operation_history", "api.tpops.dr.operation_history"):
        assert _raw(model, name, _values(model, name)) == {"records": []}
    for name in ("api.gaussdb.dr.monitor", "api.tpops.dr.monitor"):
        err = _err(model, name, _values(model, name))
        assert (err.status, err.code, err.msg) == (400, "DBS.280638", "容灾关系记录不存在。")


# -- 有容灾 ----------------------------------------------------------------------------

def test_relation_shape_and_ids(drmodel):
    st = _state(drmodel)
    rid, sync = _ids(drmodel)
    data = _api(drmodel, "api.gaussdb.dr.relations")
    assert data["total"] == 1
    rel = data["relations"][0]
    assert rel["id"] == rid and rel["synchronization_id"] == sync and UUID.match(rid) and UUID.match(sync)
    assert (rel["status"], rel["disaster_type"], rel["disaster_role"]) == ("normal", "stream", "master")
    assert rel["instance_id"] == _iid(drmodel) and rel["instance_name"] == pn.ids(st).instance_name
    assert OFFSET_TIME.match(rel["created"]) and OFFSET_TIME.match(rel["updated"])
    assert pt.parse_time(st, rel["created"]) < pt.parse_time(st, rel["updated"]) < AT
    master, slave = rel["master_region_instance_info"], rel["slave_region_instance_info"]
    assert master["instance_id"] == _iid(drmodel) and slave["instance_id"] != master["instance_id"]
    assert master["ip_address"].split(",")[0] == drmodel.doc.primary().data_ip
    assert len(slave["ip_address"].split(",")) == 3 and rel["name"] == "DR-gauss-dr-01"
    assert rel["actions"] == ["STREAM_DISASTER_RELATION_MASTER_TAG"] and rel["instance_status"] == "normal"
    tpops = _api(drmodel, "api.tpops.dr.relations")["relations"][0]
    assert tpops["action"] == ["STREAM_DISASTER_RELATION_MASTER_TAG"] and tpops["skip_monitor"] is False
    assert tpops["id"] == rid and "instance_status" not in tpops


def test_relation_filters_and_paging(drmodel):
    iid = _iid(drmodel)
    assert _raw(drmodel, "api.gaussdb.dr.relations", {"dr_role": "master", "dr_type": "stream"})["total"] == 1
    assert _raw(drmodel, "api.gaussdb.dr.relations", {"dr_role": "disaster"})["total"] == 0
    assert _raw(drmodel, "api.gaussdb.dr.relations", {"dr_status": "failover"})["total"] == 0
    assert _raw(drmodel, "api.gaussdb.dr.relations", {"instance_id": iid})["total"] == 1
    assert _raw(drmodel, "api.gaussdb.dr.relations", {"instance_id": "0" * 32 + "in14"})["total"] == 0
    name = pn.ids(_state(drmodel)).instance_name
    assert _raw(drmodel, "api.tpops.dr.relations", {"instance_name": "*" + name[2:]})["total"] == 1
    assert _raw(drmodel, "api.tpops.dr.relations", {"instance_name": "other"})["total"] == 0
    paged = _raw(drmodel, "api.tpops.dr.relations", {"limit": 1, "offset": 1})
    assert paged == {"total": 1, "relations": []}
    assert _err(drmodel, "api.tpops.dr.relations", {"limit": 0}).code == "DBS.280001"


def test_monitor_is_the_same_source_as_the_fordr_metrics(drmodel):
    st = _state(drmodel)
    for name in ("api.gaussdb.dr.monitor", "api.tpops.dr.monitor"):
        mon = _api(drmodel, name, _values(drmodel, name))
        rpo = platform_metrics.value_at(st, "dn_6003", "rds176_streaming_dr_rpo", AT)
        rto = platform_metrics.value_at(st, "dn_6003", "rds177_streaming_dr_rto", AT)
        assert rpo is not None and rto is not None
        assert mon["rpo"] == "%d" % round(rpo) and mon["rto"] == "%d" % round(rto)
        assert (mon["status"], mon["rpo_threshold"], mon["rto_threshold"]) == ("archive", "30", "300")
        assert mon["instance_id"] == _iid(drmodel) and mon["switchover_progress"] == ""
        assert all(isinstance(v, str) for v in mon.values())


def test_monitor_rejects_other_types_and_other_relations(drmodel):
    iid = _iid(drmodel)
    err = _err(drmodel, "api.gaussdb.dr.monitor", {"instance_id": iid, "disaster_type": "dorado"})
    assert (err.status, err.code) == (400, "DBS.280638")
    err = _err(drmodel, "api.tpops.dr.monitor", {"instance_id": iid, "disaster_type": "stream",
                                                 "synchronization_id": "x"})
    assert (err.status, err.code) == (400, "DBS.280638")
    _, sync = _ids(drmodel)
    ok = _raw(drmodel, "api.tpops.dr.monitor", {"instance_id": iid, "disaster_type": "stream",
                                                "synchronization_id": sync})
    assert ok["status"] == "archive"


def test_monitor_reports_archive_fail_when_the_source_node_is_down(model):
    down = _with_platform(model, dr=DR, hosts=[{"node": "dn_6003", "status": [["start", "normal"], ["T-5m", "fault"]]}])
    mon = _raw(down, "api.gaussdb.dr.monitor", {"instance_id": _iid(down), "disaster_type": "stream"})
    assert (mon["status"], mon["rpo"], mon["rto"]) == ("archive_fail", "", "")


def test_operation_history_has_the_establish_record(drmodel):
    st = _state(drmodel)
    rid, sync = _ids(drmodel)
    for name in ("api.gaussdb.dr.operation_history", "api.tpops.dr.operation_history"):
        recs = _api(drmodel, name, _values(drmodel, name))["records"]
        assert len(recs) == 1
        rec = recs[0]
        assert (rec["action"], rec["status"], rec["entity_type"], rec["entity_id"]) == \
            ("dr_stream_establish", "success", "dr", rid)
        assert Z_TIME.match(rec["created_at"]) and rec["created_at"] == rec["updated_at"]
        assert pt.parse_time(st, rec["created_at"]) == pytest.approx(api_dr.established(), abs=1.0)
        assert UUID.match(rec["id"]) and UUID.match(rec["job_id"]) and rec["instance_id"] == _iid(drmodel)
    by_sync = dict(_values(drmodel, NAMES[2]), entity_id=sync)
    assert len(_raw(drmodel, NAMES[2], by_sync)["records"]) == 1
    assert _raw(drmodel, NAMES[2], dict(by_sync, entity_id="other"))["records"] == []
    assert _raw(drmodel, NAMES[2], dict(by_sync, entity_type="instance"))["records"] == []
    assert _raw(drmodel, NAMES[2], dict(by_sync, offset=1))["records"] == []


# -- 通用 ------------------------------------------------------------------------------

@pytest.mark.parametrize("name", NAMES)
def test_deterministic_conn_independent_and_clean(drmodel, name):
    values = _values(drmodel, name)
    first = _raw(drmodel, name, values, "db-primary")
    assert _raw(drmodel, name, values, "db-primary") == first
    assert _raw(drmodel, name, values, "db-standby1") == first
    text = json.dumps(first, ensure_ascii=False)
    assert sensitive_keys(first) == [] and not FORBIDDEN.search(text)
    assert not re.search(r'link"\s*:', text)


@pytest.mark.parametrize("name", [n for n in NAMES if not n.endswith("relations")])
def test_wrong_instance_is_404(drmodel, name):
    err = _err(drmodel, name, dict(_values(drmodel, name), instance_id="0" * 32 + "in14"))
    assert (err.status, err.code) == (404, "DBS.200002")
