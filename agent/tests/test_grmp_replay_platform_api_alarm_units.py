"""回放后端的管控 API:平台告警(projectors/api_alarm.py)。

  - 健康的统一环境:没有活动告警,历史告警都是已恢复的,告警数量全为 0;
  - is_active 区分活动 / 历史;is_convergence 收敛成组;alarm_id、instance_id 过滤;offset / limit 真分页;
  - 时间为毫秒、不晚于此刻;alarm_duration「X小时Y分钟」;
  - 告警数值:世界写了 value 以世界为准;没写取派生曲线在首次告警时刻的值,与 api.tpops.monitor.metrics 该点的值相同;
  - 告警数量:活动告警按四级计数,系统告警与实例告警分开;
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
from grmp_middleware.grmp_mock.replay.model import platform_alarms as pa  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_metrics as pm  # noqa: E402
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
DURATION = re.compile(r"^\d+小时\d+分钟$")
REGISTRY = ApiRegistry()
RECORDS, COUNTS = "api.tpops.alarm.records", "api.tpops.alarm.counts"
EXTRA_ALARMS = [
    {"name": "CPU使用率过高", "severity": "major", "node": "dn_6001", "first": "T-20m", "metric": "cpu_usage",
     "value": 93, "threshold": 85},
    {"name": "连接数过高", "severity": "critical", "first": "T-10m", "metric": "connections", "threshold": 100},
    {"name": "主机内存使用率过高", "severity": "minor", "node": "dn_6003", "first": "T-15m", "type": "system-metric",
     "metric": "mem_usage", "threshold": 80},
    {"name": "慢SQL数量过多", "severity": "notice", "node": "dn_6001", "first": "T-3h", "cleared": "T-2h50m"},
    {"name": "慢SQL数量过多", "severity": "notice", "node": "dn_6002", "first": "T-2h", "cleared": "T-1h40m"},
    {"name": "备库复制中断", "severity": "major", "node": "dn_6003", "first": "T-5h", "cleared": "T-4h",
     "status": "cleared"},
]


@pytest.fixture(scope="module")
def model():
    return WorldModel.load(LCK3, BASE)


@pytest.fixture(scope="module")
def alarm_model(model):
    raw = model.doc.raw
    plat = dict(raw.get("platform") or {})
    plat["alarms"] = list(plat.get("alarms") or []) + EXTRA_ALARMS
    return WorldModel(world.compile_doc(dict(raw, platform=plat)))


def _backend(model, t=NOW):
    return ReplayBackend(model, FixedClock(ANCHOR, t), latency=False)


def _state(model, t=NOW):
    return State(model, "db-primary", t, "postgres", _backend(model, t).clock.local)


def _raw(model, name, params=None, t=NOW, conn="db-primary"):
    """投影器的原始响应体(不经响应过滤:登记只留 records,total_count 要看原始的)。"""
    backend = _backend(model, t)
    entry = REGISTRY.find(name)
    typed = parse_values(entry, dict(params or {}))
    request = build_request(entry, typed, {"project_id": backend.project_id()})
    return backend.execute_api(entry, typed, request, conn)


def _records(model, active, converge=False, t=NOW, **extra):
    params = {"is_active": "true" if active else "false", "is_convergence": "true" if converge else "false"}
    params.update({k: str(v) for k, v in extra.items()})
    return _raw(model, RECORDS, params, t=t)


def _num(value):
    return ("%d" % value) if float(value).is_integer() else ("%.2f" % value).rstrip("0").rstrip(".")


def _generic():
    return {RECORDS: {"is_active": "true", "is_convergence": "false", "limit": "10", "offset": "0"}, COUNTS: {}}


# -- 通用 ------------------------------------------------------------------------------------

def test_generic_params_at_t_t90_t300_and_determinism(model, alarm_model):
    for m in (model, alarm_model):
        for name, params in _generic().items():
            for t in (NOW, NOW + 90.0, NOW + 300.0):
                assert run_api(_backend(m, t), name, params, "db-primary")["data"] is not None
            first = _raw(m, name, params)
            assert first == _raw(m, name, params) == _raw(m, name, params, conn="db-standby1")


def test_no_sensitive_keys_or_forbidden_words(model, alarm_model):
    for m in (model, alarm_model):
        for active in (True, False):
            for converge in (True, False):
                body = _records(m, active, converge)
                assert sensitive_keys(body) == []
                assert not FORBIDDEN.search(json.dumps(body, ensure_ascii=False))
        assert sensitive_keys(_raw(m, COUNTS)) == []


# -- 健康世界 ----------------------------------------------------------------------------------

def test_healthy_base_has_no_active_alarms(model):
    assert _records(model, True) == {"records": [], "total_count": 0}
    counts = _raw(model, COUNTS)
    for key in ("system_severity_statistics", "instance_severity_statistics"):
        assert counts[key] == [{"severity": s, "count": 0} for s in ("notice", "minor", "major", "critical")]


def test_healthy_base_history_is_recovered_and_shaped_like_the_doc(model):
    st = _state(model)
    body = _records(model, False)
    assert body["total_count"] == 3 and len(body["records"]) == 3
    now_ms = pt.epoch_ms(st, NOW)
    for r in body["records"]:
        assert r["status"] == "recovered" and r["alarm_items_sum"] == 1 and re.match(r"^\d{7}$", r["alarm_id"])
        assert r["first_alarm_time"] <= r["last_alarm_time"] <= now_ms and DURATION.match(r["alarm_duration"])
        assert set(r) >= {"severity", "alarm_name", "alarm_category", "instance_id", "instance_name", "alarm_type",
                          "component_name", "node_id", "description"}
    firsts = [r["first_alarm_time"] for r in body["records"]]
    assert firsts == sorted(firsts, reverse=True)                        # 新的在前
    ntp = next(r for r in body["records"] if r["alarm_name"] == "NTP时钟偏移超过阈值")
    assert ntp["alarm_type"] == "system-event" and ntp["instance_id"] == "" and ntp["alarm_duration"] == "0小时4分钟"
    assert ntp["node_id"] == pn.ids(st).node_by_name("dn_6001").node_id and ntp["component_name"] == "dn_6001"


# -- 过滤、分页、收敛 ----------------------------------------------------------------------------

def test_active_and_history_are_separated(alarm_model):
    active = _records(alarm_model, True)["records"]
    assert {r["alarm_name"] for r in active} == {"CPU使用率过高", "连接数过高", "主机内存使用率过高"}
    assert all(r["status"] == "activated" for r in active)
    history = _records(alarm_model, False)["records"]
    assert {r["status"] for r in history} == {"recovered", "cleared"} and len(history) == 6
    cleared = next(r for r in history if r["alarm_name"] == "备库复制中断")
    assert cleared["status"] == "cleared" and cleared["alarm_duration"] == "1小时0分钟"


def test_offset_and_limit_page_for_real(alarm_model):
    full = _records(alarm_model, False, limit=100)["records"]
    page = _records(alarm_model, False, limit=2, offset=1)
    assert page["total_count"] == 6 and page["records"] == full[1:3]
    assert _records(alarm_model, False, offset=6)["records"] == []
    for bad in ({"limit": 0}, {"limit": 101}, {"offset": -1}):
        with pytest.raises(ApiPlatformError) as exc:
            _records(alarm_model, False, **bad)
        assert (exc.value.status, exc.value.code) == (400, "DBS.280001")


def test_alarm_id_and_instance_id_filters(alarm_model):
    st = _state(alarm_model)
    active = _records(alarm_model, True)["records"]
    one = _records(alarm_model, True, alarm_id=active[1]["alarm_id"])
    assert one["total_count"] == 1 and one["records"][0] == active[1]
    mine = _records(alarm_model, True, instance_id=pn.ids(st).instance_id)["records"]
    assert {r["alarm_type"] for r in mine} == {"metric"} and len(mine) == 2      # 只留实例告警
    assert _records(alarm_model, True, instance_id="0" * 32 + "in14")["records"] == []


def test_convergence_groups_same_alarms(alarm_model):
    rows = _records(alarm_model, False, converge=True)["records"]
    slow = [r for r in rows if r["alarm_name"] == "慢SQL数量过多"]
    assert len(slow) == 1 and slow[0]["alarm_items_sum"] == 2
    detail = [r for r in _records(alarm_model, False)["records"] if r["alarm_name"] == "慢SQL数量过多"]
    assert slow[0]["first_alarm_time"] == min(r["first_alarm_time"] for r in detail)
    assert slow[0]["last_alarm_time"] == max(r["last_alarm_time"] for r in detail)
    assert "node_id" not in slow[0] and "description" not in slow[0]
    assert _records(alarm_model, False, converge=True)["total_count"] == 5


# -- 时间与数值 ---------------------------------------------------------------------------------

def test_times_are_ms_and_duration_runs_to_now(alarm_model):
    st = _state(alarm_model)
    cpu = next(r for r in _records(alarm_model, True)["records"] if r["alarm_name"] == "CPU使用率过高")
    assert cpu["first_alarm_time"] == pt.epoch_ms(st, -1200.0)
    assert cpu["first_alarm_time"] <= cpu["last_alarm_time"] <= pt.epoch_ms(st, NOW)
    assert cpu["alarm_duration"] == "0小时20分钟" and cpu["severity"] == "major"
    later = next(r for r in _records(alarm_model, True, t=NOW + 3600.0)["records"] if r["alarm_name"] == "CPU使用率过高")
    assert later["alarm_duration"] == "1小时20分钟"


def test_value_written_in_the_world_wins(alarm_model):
    cpu = next(r for r in _records(alarm_model, True)["records"] if r["alarm_name"] == "CPU使用率过高")
    assert "当前值 93%" in cpu["description"] and "阈值 85%" in cpu["description"]


def _metric_value_at(model, metric, node_ip, at):
    """api.tpops.monitor.metrics 在 at 及以前最近一个采样点的值。"""
    st = _state(model)
    iid = pn.ids(st).instance_id
    params = {"instance_id": iid, "metric_names": json.dumps([metric]),
              "start_time": str(pt.epoch_ms(st, at - 600.0)), "end_time": str(pt.epoch_ms(st, at))}
    item = run_api(_backend(model), "api.tpops.monitor.metrics", params, "db-primary")["data"]
    m = item["metric_infos"][0]["metrics"][0]
    want = pt.epoch_ms(st, pm.last_point(st, "dn_6001", metric, at))
    return m["series"][node_ip][m["timestamps"].index(want)]


def test_value_not_written_comes_from_the_curve_at_first(alarm_model):
    st = _state(alarm_model)
    spec = next(a for a in pn.spec(st).alarms if a.name == "连接数过高")
    derived = pa.derived_value(st, spec)
    assert derived is not None
    assert _metric_value_at(alarm_model, "rds143_gaussv5_online_session", "10.0.0.9", spec.first) == derived
    rec = next(r for r in _records(alarm_model, True)["records"] if r["alarm_name"] == "连接数过高")
    assert ("当前值 %s" % _num(derived)) in rec["description"] and rec["node_id"] == ""
    assert rec["component_name"] == "连接数过高" and rec["alarm_category"] == "性能监控"


# -- 告警数量 ----------------------------------------------------------------------------------

def test_counts_split_system_and_instance(alarm_model):
    counts = _raw(alarm_model, COUNTS)
    system = {x["severity"]: x["count"] for x in counts["system_severity_statistics"]}
    inst = {x["severity"]: x["count"] for x in counts["instance_severity_statistics"]}
    assert system == {"notice": 0, "minor": 1, "major": 0, "critical": 0}
    assert inst == {"notice": 0, "minor": 0, "major": 1, "critical": 1}
    assert [x["severity"] for x in counts["system_severity_statistics"]] == ["notice", "minor", "major", "critical"]
    before = _raw(alarm_model, COUNTS, t=-1500.0)                      # 三条活动告警(T-20m 起)都还没触发
    assert all(x["count"] == 0 for x in before["instance_severity_statistics"])
