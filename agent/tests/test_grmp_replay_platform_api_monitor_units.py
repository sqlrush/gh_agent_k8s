"""回放后端的管控 API:监控曲线与指标分组(projectors/api_monitor.py)。

  - 形态 A:每个指标一条,node_id 逗号拼接,series 键为节点数据 IP,值数组与 timestamps 对齐;
  - 时间窗与间隔:≤1h 10 秒、≤6h 60 秒、更长 300 秒;步长 = max(采集周期, 间隔);采样点不晚于此刻;
  - 宕机节点对应的点为 null;取值与模型(platform_metrics.sample)一致;node_ids 过滤;
  - 认不出的指标回 400 DBS.280001 [metric_names];实例不对回 404;分组名认不出回 400 DBS.280270;
  - 通用参数下 T、T+90s、T+300s 不抛异常;确定性;原始响应里没有敏感字段和禁用字样。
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
from grmp_middleware.grmp_mock.replay.model import platform_metrics as pm  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_nodes as pn  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_time as pt  # noqa: E402
from grmp_middleware.grmp_mock.replay.model.platform_metric_table import BY_GROUP  # noqa: E402
from grmp_middleware.grmp_mock.replay.run import FixedClock, run_api  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State, WorldModel  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
LCK3 = ROOT / "eval" / "harbor" / "scenarios" / "LCK-3"
ANCHOR = 1_765_000_000.0
NOW = 10.0
HOUR = 3600.0
FORBIDDEN = re.compile(r"\b(mock|test|scenario)\b|剧本|题号|场景", re.I)
REGISTRY = ApiRegistry()
METRICS, GROUPS = "api.tpops.monitor.metrics", "api.tpops.monitor.metric_groups"
NAMES = ["sys001_cpu_usage", "rds143_gaussv5_online_session", "sys065_disk_usage"]
IPS = ["10.0.0.9", "10.0.0.10", "10.0.0.11"]
FAULT_AT = -1800.0


@pytest.fixture(scope="module")
def model():
    return WorldModel.load(LCK3, BASE)


@pytest.fixture(scope="module")
def fault_model(model):
    raw = model.doc.raw
    hosts = [{"node": "dn_6002", "status": [["start", "normal"], ["T-30m", "fault"]]}]
    return WorldModel(world.compile_doc(dict(raw, platform=dict(raw.get("platform") or {}, hosts=hosts))))


def _backend(model, t=NOW):
    return ReplayBackend(model, FixedClock(ANCHOR, t), latency=False)


def _state(model, t=NOW):
    return State(model, "db-primary", t, "postgres", _backend(model, t).clock.local)


def _params(model, a, b, names=NAMES, t=NOW, **extra):
    st = _state(model, t)
    out = {"instance_id": pn.ids(st).instance_id, "metric_names": json.dumps(names),
           "start_time": str(pt.epoch_ms(st, a)), "end_time": str(pt.epoch_ms(st, b))}
    out.update(extra)
    return out


def _generic(model, t):
    st = _state(model, t)
    node_ids = json.dumps([n.node_id for n in pn.ids(st).nodes])
    return {METRICS: _params(model, t - HOUR, t, t=t, node_ids=node_ids),
            GROUPS: {"name": json.dumps(["CPUMEMORY", "CONNECTION"])}}


def _api(model, name, params, t=NOW, conn="db-primary"):
    return run_api(_backend(model, t), name, params, conn)["data"]


def _raw(model, name, params, t=NOW, conn="db-primary"):
    backend = _backend(model, t)
    entry = REGISTRY.find(name)
    typed = parse_values(entry, params)
    request = build_request(entry, typed, {"project_id": backend.project_id()})
    return backend.execute_api(entry, typed, request, conn)


def _metrics(model, a, b, names=NAMES, t=NOW, **extra):
    info = _api(model, METRICS, _params(model, a, b, names, t, **extra), t=t)["metric_infos"]
    assert len(info) == 1
    return info[0]


# -- 通用 ------------------------------------------------------------------------------------

def test_generic_params_at_t_t90_t300_and_determinism(model):
    for t in (NOW, NOW + 90.0, NOW + 300.0):
        for name, params in _generic(model, t).items():
            first = _raw(model, name, params, t=t)
            assert first == _raw(model, name, params, t=t) == _raw(model, name, params, t=t, conn="db-standby2")
            assert sensitive_keys(first) == [] and not FORBIDDEN.search(json.dumps(first, ensure_ascii=False))


# -- 曲线形态 ----------------------------------------------------------------------------------

def test_shape_is_one_item_per_metric_keyed_by_data_ip(model):
    st = _state(model)
    info = _metrics(model, NOW - HOUR, NOW)
    assert info["instance_id"] == pn.ids(st).instance_id and info["time_interval"] == 10
    assert [m["name"] for m in info["metrics"]] == NAMES
    ids = ",".join(pn.ids(st).node_by_name(n).node_id for n in ("dn_6001", "dn_6002", "dn_6003"))
    for m in info["metrics"]:
        assert set(m) == {"name", "series", "timestamps", "node_id", "collection_frequency"}
        assert m["node_id"] == ids and list(m["series"]) == IPS
        assert all(len(v) == len(m["timestamps"]) for v in m["series"].values())
    assert [m["collection_frequency"] for m in info["metrics"]] == [10, 60, 60]


def test_points_are_on_the_grid_inside_the_window_and_not_after_now(model):
    st = _state(model)
    now_ms, start_ms = pt.epoch_ms(st, NOW), pt.epoch_ms(st, NOW - HOUR)
    info = _metrics(model, NOW - HOUR, NOW + HOUR)                      # 终点在将来:只给到此刻
    assert info["time_interval"] == 60
    for m, step in zip(info["metrics"], (60000, 60000, 60000)):
        ts = m["timestamps"]
        assert ts and start_ms <= ts[0] and ts[-1] <= now_ms
        assert all(b - a == step for a, b in zip(ts, ts[1:])) and all(x % step == 0 for x in ts)


@pytest.mark.parametrize("span,interval,cpu_step", [(HOUR, 10, 10000), (3 * HOUR, 60, 60000),
                                                    (12 * HOUR, 300, 300000)])
def test_interval_follows_the_window(model, span, interval, cpu_step):
    info = _metrics(model, NOW - span, NOW, names=["sys001_cpu_usage", "rds143_gaussv5_online_session"])
    assert info["time_interval"] == interval == pm.interval_for(span)
    cpu, sess = info["metrics"]
    assert cpu["timestamps"][1] - cpu["timestamps"][0] == cpu_step
    assert sess["timestamps"][1] - sess["timestamps"][0] == max(60, interval) * 1000


def test_values_match_the_model_samples(model):
    st = _state(model)
    m = _metrics(model, NOW - 600.0, NOW, names=["sys001_cpu_usage"])["metrics"][0]
    xs = pt.grid(st, NOW - 600.0, NOW, 10.0)
    assert m["timestamps"] == [pt.epoch_ms(st, x) for x in xs]
    assert m["series"]["10.0.0.10"] == [pm.sample(st, "dn_6002", "sys001_cpu_usage", x) for x in xs]


def test_node_ids_filter(model):
    st = _state(model)
    standby = pn.ids(st).node_by_name("dn_6003")
    m = _metrics(model, NOW - 600.0, NOW, node_ids=json.dumps([standby.node_id]))["metrics"][0]
    assert m["node_id"] == standby.node_id and list(m["series"]) == ["10.0.0.11"]


def test_down_host_points_are_null(fault_model):
    st = _state(fault_model)
    m = _metrics(fault_model, FAULT_AT - 600.0, NOW, names=["sys001_cpu_usage"])["metrics"][0]
    cut = pt.epoch_ms(st, FAULT_AT)
    pairs = list(zip(m["timestamps"], m["series"]["10.0.0.10"]))
    assert all(v is None for ts, v in pairs if ts >= cut)
    assert all(isinstance(v, float) for ts, v in pairs if ts < cut)
    assert all(v is not None for v in m["series"]["10.0.0.9"])


# -- 报错 ------------------------------------------------------------------------------------

@pytest.mark.parametrize("names", [["no_such_metric"], ["cpu_usage"], []])
def test_unknown_metric_names_are_400(model, names):
    with pytest.raises(ApiPlatformError) as exc:
        _api(model, METRICS, _params(model, NOW - HOUR, NOW, names))
    assert (exc.value.status, exc.value.code) == (400, "DBS.280001") and "[metric_names]" in exc.value.msg


def test_wrong_instance_is_404_and_bad_node_is_400(model):
    params = dict(_params(model, NOW - HOUR, NOW), instance_id="0" * 32 + "in14")
    with pytest.raises(ApiPlatformError) as exc:
        _api(model, METRICS, params)
    assert (exc.value.status, exc.value.code) == (404, "DBS.200002")
    with pytest.raises(ApiPlatformError) as exc:
        _api(model, METRICS, _params(model, NOW - HOUR, NOW, node_ids=json.dumps(["nope"])))
    assert exc.value.status == 400


# -- 指标分组 ----------------------------------------------------------------------------------

def test_metric_groups_follow_the_table(model):
    body = _api(model, GROUPS, {"name": json.dumps(["CONNECTION", "CPUMEMORY", "CONNECTION"])})
    assert [g["name"] for g in body["series"]] == ["CONNECTION", "CPUMEMORY"]
    cpu = body["series"][1]["metrics"]
    assert cpu == [{"name": m.name, "unit": m.unit} for m in BY_GROUP["CPUMEMORY"]]
    assert {"name": "sys001_cpu_usage", "unit": "%"} in cpu


@pytest.mark.parametrize("names", [["NOPE"], ["CPUMEMORY", "NOPE"], []])
def test_unknown_group_is_280270(model, names):
    with pytest.raises(ApiPlatformError) as exc:
        _api(model, GROUPS, {"name": json.dumps(names)})
    assert (exc.value.status, exc.value.code, exc.value.msg) == (400, "DBS.280270", "The parameter does not exist.")
