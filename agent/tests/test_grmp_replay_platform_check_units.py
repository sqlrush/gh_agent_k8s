"""回放 · 一致性检查的管控 API 部分(replay/check_api.py、check_api_facts.py、check_params.api_params)。

  - 每个登记的 API 用 check_params 的取值都能通过登记校验(必填参数齐、类型对);
  - LCK-3 + 统一环境(加两条参数改动、三条指标告警)在 T 跑一遍:没有发现,报错只有登记的几种有意报错;
  - 每一项核对都真能抓到问题:把某个 API 的响应改坏(角色、IP、会话数、会话时刻、SQL 编号、慢 SQL 次数、参数值、
    参数差异、修改时刻、复制延迟、曲线采样点、告警数值、可恢复时间段、平台节点名、复制槽保留量、
    数据盘对被扣住的 WAL、成功备份对归档),对应核对报出发现;
  - 逐条核对:敏感字段、禁用字样、晚于此刻的时刻、投影器异常、意外的平台报错、随连接实例变化的响应;
  - check.Checker 接上 API:按 --scripts 筛选,API 次数单独计。
"""
import copy
import dataclasses
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from common.grmp.api_entry import parse_values  # noqa: E402
from grmp_middleware.grmp_mock.api_platform import ApiPlatformError  # noqa: E402
from grmp_middleware.grmp_mock.replay import check, check_api, check_api_facts, check_params, world  # noqa: E402
from grmp_middleware.grmp_mock.replay.backend import ReplayBackend  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_backup as pb  # noqa: E402
from grmp_middleware.grmp_mock.replay.run import FixedClock  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import WorldModel  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
LCK3 = ROOT / "eval" / "harbor" / "scenarios" / "LCK-3"
ANCHOR = 1_765_000_000.0
AT = 10.0
PARAMS = [{"at": "T-2h", "name": "work_mem", "value": "131072"},
          {"at": "T-90m", "name": "maintenance_work_mem", "value": "4194304", "via": "sql"}]
ALARMS = [{"name": "CPU使用率过高", "severity": "major", "node": "dn_6001", "first": "T-20m", "metric": "cpu_usage",
           "threshold": 85},
          {"name": "连接数过高", "severity": "critical", "first": "T-10m", "metric": "connections", "threshold": 100},
          {"name": "活跃会话数过高", "severity": "minor", "first": "T-30m", "cleared": "T-25m",
           "metric": "active_sessions", "threshold": 150}]
MONITOR, REALTIME = "api.tpops.monitor.metrics", "api.gaussdb.session.realtime"


@pytest.fixture(scope="module")
def model():
    base = WorldModel.load(LCK3, BASE)
    raw = dict(base.doc.raw)
    plat = dict(raw.get("platform") or {})
    plat["alarms"] = list(plat.get("alarms") or []) + ALARMS
    return WorldModel(world.compile_doc(dict(raw, platform=plat, param_changes=PARAMS)))


def _checker(model, sink):
    backend = ReplayBackend(model, FixedClock(ANCHOR, AT), latency=False, sleep=lambda s: None)
    return check_api.ApiChecker(backend, "LCK-3", ("api.*",), lambda *a: sink.append(a))


@pytest.fixture(scope="module")
def run(model):
    sink = []
    ck = _checker(model, sink)
    got = ck.run_at(AT, "T", first=True)
    return ck, got, sink


def _fresh(ck):
    """同一个检查器,发现记到新的列表里。"""
    out = []
    c = copy.copy(ck)
    c.add = lambda *a: out.append(a)
    return c, out


def _mutate(got, name, fn, index=0):
    """got 的副本:name 的第 index 次结果的 data 经 fn 改过。"""
    out = {k: list(v) for k, v in got.items()}
    r = out[name][index]
    out[name][index] = dataclasses.replace(r, data=fn(copy.deepcopy(r.data)))
    return out


def _kinds(ck, got, fn):
    c, out = _fresh(ck)
    fn(c, ck.state(AT), "T", got)
    return [a[2] for a in out]


# -- 取值与干净的一次 ---------------------------------------------------------------------------

def test_api_params_pass_registry_validation(run):
    ck, _, _ = run
    st = ck.state(AT)
    fx = check_params.api_facts(st)
    for entry in ck.entries:
        for params in check_params.api_param_sets(entry, fx, st):
            assert {p.key for p in entry.params if p.required} <= set(params), entry.name
            parse_values(entry, params)
    assert len(ck.entries) == len(ck.registry.names())


def test_clean_world_has_no_findings_and_only_intended_errors(run):
    ck, got, sink = run
    assert sink == []
    allowed = set(check_api.EXPECTED_ERRORS) | set(check_api.NO_DR_ERRORS)
    assert ck.expected_errors and {e.split(" ")[1].split(":")[0] for e in ck.expected_errors} <= allowed
    assert len(got[MONITOR]) == 2 and len(got["api.tpops.alarm.records"]) == 3
    assert check_api.first_data(got, "api.gaussdb.config.change_history")["histories"]
    assert check_api.first_data(got, "api.gaussdb.config.instance_difference")["differences"]


# -- 同一事实的核对都能抓到问题 ----------------------------------------------------------------------

def _swap_role(d):
    d["instances"][0]["nodes"][0]["role"] = "slave"
    return d


def _world_node_name(d):
    d["instances"][0]["nodes"][0]["name"] = "dn_6001"                  # 平台上该是文档风格的节点名
    return d


def _component_node_name(d):
    d["nodes"][1]["name"] = "dn_6002"
    return d


def _hostname(d):
    d["hosts"][0]["name"] = "db-primary"                                # 主机名该与 TPOPS 节点名相同
    return d


def _bump_series(metric, delta):
    def fn(d):
        for m in d["metric_infos"][0]["metrics"]:
            if m["name"] == metric:
                for values in m["series"].values():
                    values[-1] = values[-1] + delta
        return d
    return fn


def _future_stamp(d):
    m = d["metric_infos"][0]["metrics"][0]
    m["timestamps"][-1] += 3600 * 1000
    return d


def _first_param_not_in_diff(d):
    d["configuration_parameters"][0]["value"] = "zzz"
    return d


def _shift_history(d):
    h = d["histories"][0]
    h["updated_at"] = h["updated_at"].replace("+0800", "+0000")         # 按 UTC 读:改动时刻差 8 小时
    return d


def _drop_session(d):
    d["sessions"] = d["sessions"][1:]
    return d


def _shift_session(d):
    d["sessions"][0]["back_end_start"] += 5000
    return d


def _bad_sql(d):
    d["rows"][0]["unique_sql_id"] = "1"
    return d


def _more_calls(d):
    d["slow_sql_infos"][0]["calls"] += 1
    return d


def _later_detail(d):
    d["slow_sql_details"][0]["start_time"] += 3600 * 1000
    return d


def _wrong_ip(d):
    d["hosts"][0]["ip"]["data_ip"] = "10.9.9.9"
    return d


def _alarm_value(d):
    for rec in d["records"]:
        rec["description"] = rec["description"].replace("当前值 ", "当前值 9")
    return d


CASES = [
    ("instance_nodes", "api.gaussdb.instance.list", _swap_role, 0, "实例"),
    ("instance_nodes", "api.gaussdb.instance.list", _world_node_name, 0, "实例"),
    ("instance_nodes", "api.tpops.instance.list", _world_node_name, 0, "实例"),
    ("components", "api.gaussdb.instance.components", _component_node_name, 0, "实例"),
    ("hosts", "api.tpops.host.list", _hostname, 0, "实例"),
    ("wal_held", MONITOR, _bump_series(check_api_facts.SLOT_MB, 5), 0, "复制槽"),
    ("hosts", "api.tpops.host.list", _wrong_ip, 0, "实例"),
    ("sessions", MONITOR, _bump_series(check_api_facts.ONLINE, 5), 0, "会话"),
    ("realtime", REALTIME, _drop_session, 0, "会话"),
    ("realtime", REALTIME, _shift_session, 0, "时间"),
    ("sql_ids", "api.tpops.topsql.list", _bad_sql, 0, "SQL"),
    ("slow_sql", "api.gaussdb.slowsql.list", _more_calls, 0, "SQL"),
    ("slow_sql", "api.tpops.slowsql.detail", _later_detail, 0, "时间"),
    ("params", "api.gaussdb.config.instance", _first_param_not_in_diff, 0, "参数"),
    ("params", "api.gaussdb.config.instance_difference", lambda d: {"differences": []}, 0, "参数"),
    ("param_changes", "api.gaussdb.config.change_history", _shift_history, 0, "参数"),
    ("replication", MONITOR, _bump_series(check_api_facts.DELAY, 50), 0, "复制"),
    ("curves", MONITOR, _future_stamp, 0, "曲线"),
    ("alarms", "api.tpops.alarm.records", _alarm_value, 0, "告警"),
    ("alarms", "api.tpops.alarm.records", _alarm_value, 1, "告警"),
]


@pytest.mark.parametrize("fn,name,mutate,index,kind", CASES)
def test_each_fact_check_catches_a_broken_response(run, fn, name, mutate, index, kind):
    ck, got, _ = run
    check = getattr(check_api_facts, fn)
    assert _kinds(ck, got, check) == []
    assert kind in _kinds(ck, _mutate(got, name, mutate, index), check)


def test_wal_held_and_archive_backup_checks_catch_inconsistency(run, monkeypatch):
    ck, got, _ = run
    assert _kinds(ck, got, check_api_facts.wal_held) == []
    assert _kinds(ck, got, check_api_facts.archive_backups) == []
    monkeypatch.setattr(check_api_facts, "_archive_lag", lambda c, x: 1e15)      # 归档落后上千 TB:盘装不下、备份不该成功
    assert "恢复" in _kinds(ck, got, check_api_facts.archive_backups)
    assert "磁盘" in _kinds(ck, got, check_api_facts.wal_held)


# -- 显示钟点 ≠ 真实时钟(Δ ≠ 0):平台给真实时刻,检查按产品口径换算 --------------------------------------

SHIFT = -27900.0                       # INS-03 冒烟里的显示偏移:显示钟点比真实时刻早 7 小时 45 分


def _shifted_run(model, delta=SHIFT):
    sink = []
    backend = ReplayBackend(model, FixedClock(ANCHOR, AT, delta), latency=False, sleep=lambda s: None)
    ck = check_api.ApiChecker(backend, "LCK-3", ("api.*",), lambda *a: sink.append(a))
    ck.run_at(AT, "T", first=True)
    return sink


@pytest.mark.parametrize("delta", [SHIFT, 900.0])
def test_display_offset_world_has_no_findings(model, delta):
    assert _shifted_run(model, delta) == []


@pytest.mark.parametrize("delta", [SHIFT, 900.0])
def test_platform_times_taken_as_display_clock_are_caught(model, monkeypatch, delta):
    """回放要是把显示钟点当成真实时刻(平台时间整体偏 Δ):告警首次时刻、实时会话、慢 SQL 等对不上库内。"""
    from grmp_middleware.grmp_mock.replay.model import platform_time as pt
    monkeypatch.setattr(pt, "display_offset", lambda st: 0.0)
    kinds = {(a[1], a[2]) for a in _shifted_run(model, delta)}
    assert ("api.tpops.alarm.records", "时间") in kinds and ("api.tpops.session.realtime", "时间") in kinds


def test_backup_window_check_catches_windows_in_another_frame(run, monkeypatch):
    """策略窗口原样给剧本帧的 "01:30-02:30"(不换到显示帧):这里的时钟显示钟点比题面晚 3 小时 46 分,
    每晚备份在显示帧 05:16 起跑,不在窗口里,核对报出来。"""
    ck, got, _ = run
    assert _kinds(ck, got, check_api_facts.backup_windows) == []
    from grmp_middleware.grmp_mock.replay.model import platform_time as pt
    monkeypatch.setattr(pt, "shown_window", lambda st, window: window)
    stale = {k: v for k, v in got.items() if not k.endswith("backup.policy")}
    assert "备份" in _kinds(ck, stale, check_api_facts.backup_windows)


def test_restore_window_check_catches_a_window_not_starting_at_a_backup(run, monkeypatch):
    ck, got, _ = run
    assert _kinds(ck, got, check_api_facts.restore) == []
    real = pb.restore_windows
    monkeypatch.setattr(pb, "restore_windows", lambda st, t: [(a + 3600.0, b) for a, b in real(st, t)])
    assert "恢复" in _kinds(ck, got, check_api_facts.restore)


# -- 逐条核对 --------------------------------------------------------------------------------

def _patched(ck, monkeypatch, name, fn):
    table = dict(ck.backend._api_projectors)                              # noqa: SLF001
    table[name] = fn
    monkeypatch.setattr(ck.backend, "_api_projectors", table)


def _call(ck, name, fn, monkeypatch):
    c, out = _fresh(ck)
    _patched(c, monkeypatch, name, fn)
    st = c.state(AT)
    c.call(st, "T", name, check_params.api_params(c.registry.find(name), check_params.api_facts(st), st))
    return [a[2] for a in out]


def _raise(exc):
    def fn(st, typed, request):
        raise exc
    return fn


@pytest.mark.parametrize("payload,kind", [
    ({"wdr_snapshots": [{"download_url": "x"}]}, "敏感"),
    ({"wdr_snapshots": [{"name": "mock run"}]}, "字样"),
    ({"wdr_snapshots": [{"name": "LCK-3"}]}, "字样"),
    ({"wdr_snapshots": [{"name": "剧本"}]}, "字样"),
])
def test_sensitive_keys_and_forbidden_words_are_reported(run, monkeypatch, payload, kind):
    ck, _, _ = run
    assert _call(ck, "api.tpops.wdr.results", lambda st, typed, request: payload, monkeypatch) == [kind]


def test_future_times_exceptions_and_unexpected_errors_are_reported(run, monkeypatch):
    ck, _, _ = run
    late = lambda st, typed, request: {"tasks": [{"created_at": "2099-01-01T00:00:00+0800", "size": 4398046511104}]}
    assert _call(ck, "api.gaussdb.task.list", late, monkeypatch) == ["时间"]
    assert _call(ck, "api.gaussdb.task.list", _raise(KeyError("x")), monkeypatch) == ["异常"]
    assert _call(ck, "api.gaussdb.task.list", _raise(ApiPlatformError(500, "DBS.200001", "x")), monkeypatch) == ["报错"]
    assert _call(ck, "api.tpops.wdr.download", _raise(ApiPlatformError(404, "DBS.280011", "x")), monkeypatch) == []


def test_response_depending_on_the_connected_instance_is_reported(run, monkeypatch):
    ck, got, _ = run
    c, out = _fresh(ck)
    _patched(c, monkeypatch, "api.tpops.wdr.switch", lambda st, typed, request: {"status": st.inst.name})
    hits = {"api.tpops.wdr.switch": [dataclasses.replace(got["api.tpops.wdr.switch"][0], raw={"status": "db-primary"})]}
    c._same_on_other(c.state(AT), "T", hits)                                  # noqa: SLF001
    assert [a[2] for a in out] == ["确定性"]


def test_forbidden_words_use_word_boundaries():
    words = check_api.forbidden_words("LCK-3")
    assert not words.search("latest_version") and not words.search("save_base_dir") and not words.search("LCK-31")
    assert all(words.search(s) for s in ("a mock", "test", "LCK-3", "题号", "_base"))


# -- 接进 check.Checker --------------------------------------------------------------------------

def test_checker_runs_selected_apis_and_counts_them_separately():
    c = check.Checker(LCK3, BASE, ("api.tpops.instance.*",), ["db-primary"])
    out = c.run(("T",))
    assert out.runs == 0 and out.findings == []
    assert out.api_runs >= len(c.api.entries) * 2 > 0
