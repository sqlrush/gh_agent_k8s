"""回放后端的管控 API:平台巡检(projectors/api_inspect.py,10 个接口)。

  - 统一环境的日常巡检全部正常;剧本点名的异常项生效,不在常量表里的项追加在后面;统计与逐项结果对得上
  - 巡检记录:字段、毫秒时间、按开始时刻的时间窗、任务名 / 状态 / 实例名过滤、排序、真分页;记录 ID 查不到回 404
  - 逐项结果:状态 normal / abnormal / fail;TPOPS 两种拼写都有;关键指标的形状与取值同 platform_metrics
  - 巡检项、场景、任务明细里同一巡检项同一个 ID;任务:每天一次,上次 = 最近一次巡检,下次 = 次日同一钟点
  - 与备份同一事实:近 24 小时有失败的全量备份 → 巡检「备份状态」异常,备份列表里也是 FAILED
  - 两次调用、换连接名结果一致;核对的通用取值在 T / T+90s / T+300s 都不抛;没有敏感字段、没有不该出现的字样
"""
import json
import pathlib
import re
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from common.grmp.api_entry import sensitive_keys  # noqa: E402
from common.grmp.api_registry import ApiRegistry  # noqa: E402
from grmp_middleware.grmp_mock.api_platform import ApiPlatformError  # noqa: E402
from grmp_middleware.grmp_mock.replay import world  # noqa: E402
from grmp_middleware.grmp_mock.replay.backend import ReplayBackend  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_inspect as pi  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_metrics, platform_time as pt  # noqa: E402
from grmp_middleware.grmp_mock.replay.model.platform_nodes import ids  # noqa: E402
from grmp_middleware.grmp_mock.replay.projectors import api_inspect  # noqa: E402
from grmp_middleware.grmp_mock.replay.run import FixedClock, run_api  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State, WorldModel  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
LCK3 = ROOT / "eval" / "harbor" / "scenarios" / "LCK-3"
ANCHOR = 1_765_000_000.0
AT = 10.0
HOUR = 3600.0
DAY = 86400.0
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
FORBIDDEN = re.compile(r"(?<![a-z])(mock|test|scenario)(?![a-z])|剧本|题号|场景|LCK", re.I)
APIS = sorted(api_inspect.API_PROJECTORS)
RECORD_APIS = ["api.gaussdb.inspection.records", "api.tpops.inspection.records"]
REGISTRY = ApiRegistry()


@pytest.fixture(scope="module")
def model():
    return WorldModel.load(LCK3, BASE)


@pytest.fixture(scope="module")
def flagged(model):
    """一天两次巡检:T-26h 全部正常;T-2h 点名两项异常、一项失败、外加一项常量表里没有的。"""
    return _with_records(model, [
        {"at": "T-26h", "item": "实例状态", "result": "normal"},
        {"at": "T-2h", "item": "审计日志备份至OBS", "result": "abnormal", "detail": "审计日志未开启备份至OBS。"},
        {"at": "T-2h", "item": "锁等待", "result": "abnormal"},
        {"at": "T-2h", "item": "统计信息", "result": "failed"},
        {"at": "T-2h", "item": "分区表膨胀", "result": "abnormal", "detail": "分区 p202612 膨胀率 41%。"},
    ])


def _with_records(model, records, **platform):
    plat = dict(model.doc.raw["platform"], inspection_records=records, **platform)
    return WorldModel(world.compile_doc(dict(model.doc.raw, platform=plat)))


def _state(model, at=AT, conn="db-primary"):
    return State(model, conn, at, "postgres", FixedClock(ANCHOR, at).local)


def _api(model, name, params=None, at=AT, conn="db-primary"):
    backend = ReplayBackend(model, FixedClock(ANCHOR, at), latency=False)
    return run_api(backend, name, {k: str(v) for k, v in (params or {}).items()}, conn)["data"]


def _direct(model, fn, typed, at=AT):
    """直接调投影器(看过滤前的 total_count 这类字段)。"""
    return fn(_state(model, at), typed, None)


def _runs(model, at=AT):
    return pi.runs_at(_state(model, at), at)


def _generic(model, name, at=AT):
    """核对用的通用取值(只取该接口登记了的参数)。"""
    st = _state(model, at)
    runs = pi.runs_at(st, at)
    values = {"record_id": runs[0].record_id, "inspection_id": pi.task_id(st), "limit": "10", "offset": "0",
              "start_time": str(pt.epoch_ms(st, at - HOUR)), "end_time": str(pt.epoch_ms(st, at))}
    keys = {p.key for p in REGISTRY.find(name).params}
    return {k: v for k, v in values.items() if k in keys}


def _records(model, name, at=AT, **params):
    return _api(model, name, dict({"limit": 10, "offset": 0}, **params), at)["records"]


# -- 巡检记录 ----------------------------------------------------------------------------------

@pytest.mark.parametrize("name", RECORD_APIS)
def test_base_daily_inspection_is_all_normal(model, name):
    rows = _records(model, name)
    assert len(rows) == 1
    row = rows[0]
    assert set(row) == {"status", "progress", "record_id", "instance_id", "instance_name", "inspection_policy",
                        "inspection_scope", "task_name", "start_time", "end_time", "total_count", "failed_count",
                        "abnormal_count", "normal_count"}
    st = _state(model)
    assert UUID.match(row["record_id"]) and row["instance_id"] == ids(st).instance_id
    assert (row["status"], row["progress"], row["task_name"]) == ("completed", "100", "daily")
    assert row["total_count"] == row["normal_count"] == len(pi.ITEMS)
    assert row["failed_count"] == row["abnormal_count"] == 0
    assert len(str(row["start_time"])) == 13 and row["start_time"] == pt.epoch_ms(st, -9 * HOUR - 40 * 60)
    assert 30_000 <= row["end_time"] - row["start_time"] <= 60_000


def test_records_window_filters_sort_and_paging(flagged):
    st = _state(flagged)
    name = "api.gaussdb.inspection.records"
    rows = _records(flagged, name)
    assert [r["start_time"] for r in rows] == [pt.epoch_ms(st, -2 * HOUR), pt.epoch_ms(st, -26 * HOUR)]
    asc = _records(flagged, name, sort="start_time", order="asc")
    assert [r["record_id"] for r in asc] == [r["record_id"] for r in reversed(rows)]
    win = _records(flagged, name, start_time=pt.epoch_ms(st, -3 * HOUR), end_time=pt.epoch_ms(st, AT))
    assert [r["record_id"] for r in win] == [rows[0]["record_id"]]
    assert _records(flagged, name, start_time=pt.epoch_ms(st, -HOUR), end_time=pt.epoch_ms(st, AT)) == []
    paged = _direct(flagged, api_inspect.records, {"limit": 1, "offset": 1})
    assert [r["record_id"] for r in paged["records"]] == [rows[1]["record_id"]] and paged["total_count"] == 2
    assert _records(flagged, name, task_name="weekly") == [] and len(_records(flagged, name, task_name="daily")) == 2
    assert len(_records(flagged, name, status="completed")) == 2 and _records(flagged, name, status="running") == []
    for bad in ({"sort": "name"}, {"order": "up"}, {"limit": 0}):
        with pytest.raises(ApiPlatformError, match="DBS.280001"):
            _records(flagged, name, **bad)


def test_tpops_records_take_string_millis_and_instance_name_list(flagged):
    st = _state(flagged)
    name = "api.tpops.inspection.records"
    mine = json.dumps([ids(st).instance_name])
    assert len(_records(flagged, name, instance_name=mine)) == 2
    assert _records(flagged, name, instance_name=json.dumps(["gauss-other"])) == []
    a, b = str(pt.epoch_ms(st, -30 * HOUR)), str(pt.epoch_ms(st, -20 * HOUR))
    win = _records(flagged, name, start_time=a, end_time=b)
    assert [r["start_time"] for r in win] == [pt.epoch_ms(st, -26 * HOUR)]


def test_records_only_list_finished_runs(flagged):
    assert len(_records(flagged, "api.gaussdb.inspection.records", at=-2 * HOUR + 5)) == 1     # 第二次还在跑
    assert len(_records(flagged, "api.gaussdb.inspection.records", at=-2 * HOUR + 120)) == 2


# -- 逐项结果与统计 -----------------------------------------------------------------------------

def _results(model, name, record_id):
    return _api(model, name, {"record_id": record_id})["inspection_results"]


def test_named_abnormal_items_take_effect_and_extra_item_is_appended(flagged):
    run = _runs(flagged)[0]
    rows = _results(flagged, "api.gaussdb.inspection.item_results", run.record_id)
    by_name = {r["name"]: r for r in rows}
    assert len(rows) == len(pi.ITEMS) + 1 and rows[-1]["name"] == "分区表膨胀"
    assert rows[-1]["inspection_category"] == pi.EXTRA_CATEGORY
    assert rows[-1]["inspection_result"] == "分区 p202612 膨胀率 41%。"
    audit = by_name["审计日志备份至OBS"]
    assert audit["status"] == "abnormal" and audit["inspection_result"] == "审计日志未开启备份至OBS。"
    assert audit["possible_causes"] and audit["suggestions"]
    assert by_name["统计信息"]["status"] == "fail" and by_name["锁等待"]["status"] == "abnormal"
    normal = by_name["CPU使用率"]
    assert normal["status"] == "normal" and normal["possible_causes"] == normal["suggestions"] == ""
    assert {r["status"] for r in rows} == {"normal", "abnormal", "fail"}
    old = _results(flagged, "api.gaussdb.inspection.item_results", _runs(flagged)[1].record_id)
    assert all(r["status"] == "normal" for r in old)


@pytest.mark.parametrize("world_name", ["model", "flagged"])
def test_stats_match_item_results_and_record_counts(request, world_name):
    m = request.getfixturevalue(world_name)
    for run in _runs(m):
        for product in ("gaussdb", "tpops"):
            rows = _results(m, "api.%s.inspection.item_results" % product, run.record_id)
            stats = _api(m, "api.%s.inspection.result_stats" % product, {"record_id": run.record_id})
            count = {s: sum(1 for r in rows if r["status"] == s) for s in ("normal", "abnormal", "fail")}
            assert stats["global_statistics"] == dict(count, total=len(rows))
            cats = [c["name"] for c in stats["category_statistics"]]
            assert cats == list(dict.fromkeys(r["inspection_category"] for r in rows))
            for c in stats["category_statistics"]:
                mine = [r for r in rows if r["inspection_category"] == c["name"]]
                assert c["total"] == len(mine) == c["normal"] + c["abnormal"] + c["fail"]
                assert c["abnormal"] == sum(1 for r in mine if r["status"] == "abnormal")
            record = next(r for r in _records(m, "api.%s.inspection.records" % product)
                          if r["record_id"] == run.record_id)
            got = tuple(record[k] for k in ("total_count", "normal_count", "abnormal_count", "failed_count"))
            assert got == (len(rows), count["normal"], count["abnormal"], count["fail"])


def test_item_results_shape_spelling_and_indicators(model):
    run = _runs(model)[0]
    st = _state(model)
    g = _direct(model, api_inspect.gaussdb_item_results, {"record_id": run.record_id})
    assert (g["start_time"], g["end_time"]) == (pt.epoch_ms(st, run.start), pt.epoch_ms(st, run.end))
    assert g["total_count"] == len(g["inspection_results"]) and g["instance_id"] == ids(st).instance_id
    t_rows = _results(model, "api.tpops.inspection.item_results", run.record_id)
    assert all(r["inspecticon_result"] == r["inspection_result"] for r in t_rows)
    assert all("inspecticon_result" not in r for r in g["inspection_results"])
    cpu = g["inspection_results"][0]
    assert (cpu["item"], cpu["inspection_category"]) == ("os_cpu_usage", "系统资源")
    ind = cpu["indicators"][0]
    assert set(ind) == {"name", "unit", "node", "remarks", "metrics"} and ind["node"] is None and ind["unit"] == "%"
    assert [m["name"] for m in ind["metrics"]] == [n.gauss_name for n in ids(st).nodes]
    by_ip = {n.data_ip: n.node_name for n in ids(st).nodes}
    for m in ind["metrics"]:
        want = round(platform_metrics.value_at(st, by_ip[m["ip"]], "cpu_user_usage", run.start), 2)
        assert m["max"] == m["min"] == m["average"] == m["data"]["metrics"][0] == want
        assert len(m["data"]["time"]) == 1 and m["data"]["time"][0] <= pt.epoch_ms(st, run.start)
    no_metric = next(r for r in g["inspection_results"] if r["item"] == "instance_status")
    assert no_metric["indicators"] is None


@pytest.mark.parametrize("name", ["api.gaussdb.inspection.item_results", "api.gaussdb.inspection.result_stats",
                                  "api.tpops.inspection.item_results", "api.tpops.inspection.result_stats"])
def test_unknown_record_is_404(model, name):
    with pytest.raises(ApiPlatformError) as info:
        _api(model, name, {"record_id": "00000000-0000-4000-8000-000000000000"})
    assert (info.value.status, info.value.code) == (404, "DBS.280011")


def test_failed_backup_shows_in_inspection_and_backup_list(model):
    backups = dict(model.doc.raw["platform"]["backups"],
                   runs=[{"type": "full", "start": "T-12h", "end": "T-11h50m", "status": "failed", "reason": "空间不足"}])
    m = _with_records(model, [{"at": "T-9h40m", "item": "实例状态", "result": "normal"}], backups=backups)
    rows = _results(m, "api.gaussdb.inspection.item_results", _runs(m)[0].record_id)
    assert next(r for r in rows if r["item"] == "backup_status")["status"] == "abnormal"
    listed = _api(m, "api.gaussdb.backup.list")["backups"]
    assert [r["detail_message"] for r in listed if r["status"] == "FAILED"] == ["空间不足"]


# -- 巡检项、场景、任务 ----------------------------------------------------------------------------

def test_items_scenes_and_task_detail_share_item_ids(model):
    items = _api(model, "api.tpops.inspection.items")["inspections"]
    flat = [i for group in items for i in group["items"]]
    assert [g["name"] for g in items] == list(dict.fromkeys(i.category for i in pi.ITEMS))
    assert [i["name"] for i in flat] == [i.name for i in pi.ITEMS] and all(UUID.match(i["id"]) for i in flat)
    scene = _api(model, "api.tpops.inspection.scenes")["scenes"]
    assert len(scene) == 1 and scene[0]["name"] == "Health Check" and scene[0]["is_default"] is True
    assert scene[0]["item_ids"] == [i["id"] for i in flat]
    detail = _api(model, "api.tpops.inspection.task_detail", {"inspection_id": pi.task_id(_state(model))})
    assert detail["item_ids"] == [i["id"] for i in flat]


def test_tasks_daily_periodic_with_last_and_next_run(flagged):
    st = _state(flagged)
    tasks = _api(flagged, "api.tpops.inspection.tasks")["inspections"]
    assert len(tasks) == 1
    task = tasks[0]
    assert task["id"] == pi.task_id(st) and UUID.match(task["id"]) and task["inspection_name"] == "daily"
    assert (task["inspection_policy"], task["inspection_scope"], task["status"]) == ("periodic", "daily", "completed")
    assert task["instance_names"] == ids(st).instance_name
    assert task["last_execute_time"] == pt.epoch_ms(st, -2 * HOUR)
    assert task["next_execute_time"] - task["last_execute_time"] == DAY * 1000
    assert task["create_at"] <= pt.epoch_ms(st, -26 * HOUR)
    utc = lambda t: pt.iso_z(st, t)[:19].replace("-", "/").replace("T", " ")   # noqa: E731 —— 斜杠写法,按 UTC
    hit = {"last_execute_time_start": utc(-3 * HOUR), "last_execute_time_end": utc(-HOUR)}
    assert len(_api(flagged, "api.tpops.inspection.tasks", hit)["inspections"]) == 1
    miss = {"last_execute_time_start": utc(-30 * HOUR), "last_execute_time_end": utc(-20 * HOUR)}
    assert _api(flagged, "api.tpops.inspection.tasks", miss)["inspections"] == []
    assert _api(flagged, "api.tpops.inspection.tasks", {"inspection_name": "weekly"})["inspections"] == []
    assert _direct(flagged, api_inspect.tasks, {"limit": 1, "offset": 1}) == {"total_count": 1, "inspections": []}


def test_task_detail_fields_and_unknown_id(flagged):
    st = _state(flagged)
    d = _direct(flagged, api_inspect.task_detail, {"inspection_id": pi.task_id(st)})
    assert d["instance_ids"] == [ids(st).instance_id] and d["inspection_period"] == "daily"
    assert re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00$", d["inspection_time"])
    assert d["inspection_time"] == st.local(-2 * HOUR).strftime("%Y-%m-%dT%H:%M:%S+08:00")
    assert d["task_start_time"] == st.local(-26 * HOUR).strftime("%Y-%m-%dT%H:%M:%S+08:00")
    with pytest.raises(ApiPlatformError) as info:
        _api(flagged, "api.tpops.inspection.task_detail", {"inspection_id": pi.task_id(st, "weekly")})
    assert (info.value.status, info.value.code) == (404, "DBS.280011")


def test_no_runs_yet_means_no_task(model):
    early = -10 * HOUR
    assert _api(model, "api.tpops.inspection.tasks", at=early)["inspections"] == []
    assert _records(model, "api.gaussdb.inspection.records", at=early) == []


# -- 确定性、核对取值、敏感字段 ----------------------------------------------------------------

def _all_outputs(model, at, conn="db-primary"):
    out = {}
    for name in APIS:
        try:
            out[name] = _api(model, name, _generic(model, name, at), at, conn)
        except ApiPlatformError as e:
            out[name] = ("error", e.status, e.code)
    return out


@pytest.mark.parametrize("world_name", ["model", "flagged"])
def test_deterministic_and_independent_of_connection(request, world_name):
    m = request.getfixturevalue(world_name)
    first = _all_outputs(m, AT)
    assert first == _all_outputs(m, AT) == _all_outputs(m, AT, conn="db-standby2")


@pytest.mark.parametrize("at", [AT, AT + 90, AT + 300])
def test_generic_check_params_never_raise(model, at):
    out = _all_outputs(model, at)
    assert not [k for k, v in out.items() if isinstance(v, tuple)]


@pytest.mark.parametrize("world_name", ["model", "flagged"])
def test_no_sensitive_fields_or_forbidden_words(request, world_name):
    out = _all_outputs(request.getfixturevalue(world_name), AT)
    text = json.dumps(out, ensure_ascii=False)
    assert sensitive_keys(out) == []
    assert not FORBIDDEN.search(text), FORBIDDEN.search(text)
