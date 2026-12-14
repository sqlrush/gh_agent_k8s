"""回放后端的管控 API 投影器:存储空间、WDR / ASP、资源管理、FFIC、Dorado 存储池(projectors/api_misc.py)。

  - 存储空间与平台磁盘模型同源;WDR 开关的时间是库内最早 / 最新 WDR 快照,写法 "yyyy-mm-dd hh:mm:ss.ffffff+08";
  - 世界里没有的东西(报告导出任务、控制组、资源池、FFIC 日志、Dorado 存储池)回文档形态的空结果,分页与时间窗照常校验;
  - TPOPS 下载 WDR 一律 404 DBS.280011(没有导出任务),GaussDB 不给 job_id 回 {};
  - 实例 ID 不对回 404 DBS.200002;确定性、与调用方连在哪个实例无关;T、T+90s、T+300s 通用参数不报错;
  - 没有敏感字段(下载链接一律不给)、没有禁用字样。
"""
import json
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
from grmp_middleware.grmp_mock.replay.model import platform_disk, platform_ids  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_time as pt  # noqa: E402
from grmp_middleware.grmp_mock.replay.projectors import api_misc  # noqa: E402
from grmp_middleware.grmp_mock.replay.run import FixedClock, run_api  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State, WorldModel  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
LCK3 = ROOT / "eval" / "harbor" / "scenarios" / "LCK-3"
ANCHOR = 1_765_000_000.0
AT = 10.0
CHECK_TIMES = (AT, AT + 90.0, AT + 300.0)
HOUR = 3600.0
NAMES = sorted(api_misc.API_PROJECTORS)
SCOPED = [n for n in NAMES if n != "api.gaussdb.storage.dorado_pools"]
FORBIDDEN = re.compile(r"(?<![a-z])(mock|test|scenario)(?![a-z])|剧本|题号|LCK-3|_base", re.I)
SNAPSHOT_TEXT = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{6}\+08$")
BAD_INSTANCE = "0" * 32 + "in14"
TYPES = {"api.gaussdb.resource.cgroups": "default", "api.gaussdb.resource.pools": "query_class"}
TPOPS_DOWNLOAD = "api.tpops.wdr.download"
JOB_ID = "56c196275a9a59f6c4c047414d64a5a7"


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
    backend = _backend(model, at)
    entry = registry.find(name)
    typed = parse_values(entry, values)
    check_window(entry, typed)
    request = build_request(entry, typed, {"project_id": backend.project_id()})
    return backend.execute_api(entry, typed, request, inst)


def _api(model, registry, name, values, at=AT, inst="db-primary"):
    return run_api(_backend(model, at), name, values, inst, registry=registry)["data"]


def _time_value(st, key, at):
    when = at - HOUR if key.startswith("start") else at
    return pt.iso_ms_z(st, when) if key.endswith("_utc") else pt.iso_z(st, when)


def generic(model, registry, name, at=AT, **override):
    """一致性检查的通用取值(只填必填参数)。"""
    st = _state(model, at)
    ids = platform_ids.ids_for(model)
    base = {"instance_id": ids.instance_id, "node_ids": json.dumps([n.node_id for n in ids.nodes]),
            "type": TYPES.get(name, ""), "job_id": JOB_ID}
    out = {}
    for p in registry.find(name).params:
        if p.required:
            out[p.key] = _time_value(st, p.key, at) if "time" in p.key else base[p.key]
    out.update(override)
    return out


def _err(exc):
    return exc.value.status, exc.value.code


# -- 通用性质 -------------------------------------------------------------------------

def test_projectors_registered_and_in_registry(registry):
    table = projectors.load_all_api()
    assert len(NAMES) == 14
    for name in NAMES:
        assert name in table and registry.find(name).name == name


@pytest.mark.parametrize("name", [n for n in NAMES if n != TPOPS_DOWNLOAD])
def test_generic_params_at_check_times(model, registry, name):
    for at in CHECK_TIMES:
        assert isinstance(_api(model, registry, name, generic(model, registry, name, at), at=at), dict)


@pytest.mark.parametrize("at", CHECK_TIMES)
def test_tpops_download_is_deliberate_404(model, registry, at):
    with pytest.raises(ApiPlatformError) as exc:
        _api(model, registry, TPOPS_DOWNLOAD, generic(model, registry, TPOPS_DOWNLOAD, at), at=at)
    assert _err(exc) == (404, "DBS.280011")


@pytest.mark.parametrize("name", [n for n in NAMES if n != TPOPS_DOWNLOAD])
def test_deterministic_and_conn_independent(model, registry, name):
    values = generic(model, registry, name)
    first = _raw(model, registry, name, values)
    assert _raw(model, registry, name, values) == first
    assert _raw(model, registry, name, values, inst="db-standby1") == first
    assert _raw(model, registry, name, values, inst="db-standby2") == first


@pytest.mark.parametrize("name", [n for n in NAMES if n != TPOPS_DOWNLOAD])
def test_no_sensitive_keys_or_forbidden_words(model, registry, name):
    raw = _raw(model, registry, name, generic(model, registry, name))
    assert sensitive_keys(raw) == []
    assert not FORBIDDEN.search(json.dumps(raw, ensure_ascii=False))


@pytest.mark.parametrize("name", SCOPED)
def test_wrong_instance_is_404(model, registry, name):
    with pytest.raises(ApiPlatformError) as exc:
        _raw(model, registry, name, generic(model, registry, name, instance_id=BAD_INSTANCE))
    assert _err(exc) == (404, "DBS.200002")


# -- 存储空间与开关 ----------------------------------------------------------------------

def test_volume_usage_matches_disk_model(model, registry):
    name = "api.gaussdb.instance.volume_usage"
    for at in CHECK_TIMES:
        data = _api(model, registry, name, generic(model, registry, name, at), at=at)
        st = _state(model, at)
        assert data == {"used": "%.1f" % (platform_disk.used_bytes(st, at) / platform_disk.GIB),
                        "total": "%.1f" % (platform_disk.capacity_bytes(st) / platform_disk.GIB)}
        assert 0 < float(data["used"]) < float(data["total"])


@pytest.mark.parametrize("name", ["api.gaussdb.wdr.switch", "api.tpops.wdr.switch"])
def test_wdr_switch_uses_snapshots(model, registry, name):
    data = _api(model, registry, name, generic(model, registry, name))
    snaps = _state(model).snapshots()
    assert data["status"] == "ON"
    assert SNAPSHOT_TEXT.match(data["start_time"]) and SNAPSHOT_TEXT.match(data["end_time"])
    st = _state(model)
    assert data["start_time"].startswith(st.local(snaps[0].t).strftime("%Y-%m-%d %H:%M:%S"))
    assert data["end_time"].startswith(st.local(snaps[-1].t).strftime("%Y-%m-%d %H:%M:%S"))
    assert data["start_time"] < data["end_time"]


def test_asp_switch_on(model, registry):
    name = "api.gaussdb.asp.switch"
    assert _api(model, registry, name, generic(model, registry, name)) == {"status": "ON"}


# -- 报告导出任务与下载 -------------------------------------------------------------------

@pytest.mark.parametrize("name,key", [("api.gaussdb.wdr.results", "wdr_snapshots"),
                                      ("api.tpops.wdr.results", "wdr_snapshots"),
                                      ("api.gaussdb.asp.results", "asp")])
def test_report_jobs_empty_with_validation(model, registry, name, key):
    st = _state(model)
    values = generic(model, registry, name, start_time=pt.iso_z(st, AT - HOUR), end_time=pt.iso_z(st, AT),
                     offset="0", limit="10")
    assert _api(model, registry, name, values) == {key: [], "total_count": 0}
    for bad in ({"limit": "0"}, {"limit": "101"}, {"offset": "-1"}, {"start_time": "someday"}):
        with pytest.raises(ApiPlatformError) as exc:
            _raw(model, registry, name, generic(model, registry, name, **bad))
        assert _err(exc) == (400, "DBS.280001")


def test_gaussdb_wdr_download(model, registry):
    name = "api.gaussdb.wdr.download"
    assert _raw(model, registry, name, generic(model, registry, name)) == {}
    with pytest.raises(ApiPlatformError) as exc:
        _raw(model, registry, name, generic(model, registry, name, job_id=JOB_ID))
    assert _err(exc) == (404, "DBS.280011")


# -- 资源管理 -------------------------------------------------------------------------

def test_resource_pool_limits(model, registry):
    name = "api.gaussdb.resource.pool_limits"
    data = _api(model, registry, name, generic(model, registry, name))
    st = _state(model)
    assert data == {"max_dynamic_memory": "256GB", "shared_buffer": "128GB",
                    "max_connections": int(st.param("max_connections")), "max_concurrency": 1000}


def test_resource_cgroups_and_pools_empty(model, registry):
    cg, pools = "api.gaussdb.resource.cgroups", "api.gaussdb.resource.pools"
    assert _raw(model, registry, cg, generic(model, registry, cg)) == {"total_count": 0, "cgroups": []}
    assert _api(model, registry, pools, generic(model, registry, pools, offset="0", limit="10")) == {
        "resource_pools": {"total_count": 0, "resource_pools": []}}
    for name in (cg, pools):
        with pytest.raises(ApiPlatformError) as exc:
            _raw(model, registry, name, generic(model, registry, name, limit="x"))
        assert _err(exc) == (400, "DBS.280001")


# -- FFIC 与 Dorado -------------------------------------------------------------------

def test_ffic_files_empty_and_validated(model, registry):
    name = "api.gaussdb.ffic.files"
    assert _api(model, registry, name, generic(model, registry, name)) == {"total": 0, "ffic_log_file_infos": []}
    with pytest.raises(ApiPlatformError) as exc:
        _raw(model, registry, name, generic(model, registry, name, node_ids='["nope"]'))
    assert _err(exc) == (400, "DBS.280001")


def test_dorado_pools_empty(model, registry):
    name = "api.gaussdb.storage.dorado_pools"
    assert _api(model, registry, name, generic(model, registry, name, availability_zone="az1")) == {
        "storage_pools": []}
