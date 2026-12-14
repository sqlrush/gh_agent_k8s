"""回放后端的管控 API:备份与恢复(projectors/api_backup.py,13 个接口)。

  - 健康世界:每晚自动全量备份都成功、一晚一条、在策略窗口里开始;字段、类型、时间写法照响应示例
  - 备份列表:保留期过滤、时间窗过滤、按 ID / 类型过滤、真分页;差量备份默认关闭时差量列表为空
  - 可恢复时间段:起点 = 保留期内最早一次成功全量备份的结束,终点不晚于此刻;按 UTC 日期截断
  - 剧本写的 runs(一条失败、一条进行中)与策略改动(changed_at / previous_start_time)的派生结果
  - 策略、扩展配置、归档路径、备份详情(按 backup_id 或 job_id)、恢复详情(没有恢复任务 → 404)
  - 实例 ID 不对回 404;两次调用、换连接名结果一致;核对的通用取值在 T / T+90s / T+300s 都不抛;
    没有敏感字段、没有不该出现的字样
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
from grmp_middleware.grmp_mock.replay.model import platform_backup as pb  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_changes, platform_time as pt  # noqa: E402
from grmp_middleware.grmp_mock.replay.model.platform_nodes import ids  # noqa: E402
from grmp_middleware.grmp_mock.replay.projectors import api_backup  # noqa: E402
from grmp_middleware.grmp_mock.replay.run import FixedClock, run_api  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State, WorldModel  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
LCK3 = ROOT / "eval" / "harbor" / "scenarios" / "LCK-3"
ANCHOR = 1_765_000_000.0
AT = 10.0
HOUR = 3600.0
DAY = 86400.0
OFFSET_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+0800$")
BACKUP_ID = re.compile(r"^[0-9a-f]{32}br14$")
FORBIDDEN = re.compile(r"(?<![a-z])(mock|test|scenario)(?![a-z])|剧本|题号|场景|LCK", re.I)
APIS = sorted(api_backup.API_PROJECTORS)
PATH_INSTANCE_APIS = [a for a in APIS if not a.endswith("backup.list")]
REGISTRY = ApiRegistry()


@pytest.fixture(scope="module")
def model():
    return WorldModel.load(LCK3, BASE)


def _state(model, at=AT, conn="db-primary"):
    return State(model, conn, at, "postgres", FixedClock(ANCHOR, at).local)


def _story(st, text):
    """平台的开始时刻(真实时刻的 +0800 串)→ 剧本帧的钟点(题面钟点那一套;本文件的时钟显示钟点 ≠ 题面,差 frame_shift)。"""
    return pt.story_local(st, pt.parse_time(st, text))


def _api(model, name, params=None, at=AT, conn="db-primary"):
    backend = ReplayBackend(model, FixedClock(ANCHOR, at), latency=False)
    return run_api(backend, name, {k: str(v) for k, v in (params or {}).items()}, conn)["data"]


def _platform_error(model, name, params, at=AT):
    with pytest.raises(ApiPlatformError) as info:
        _api(model, name, params, at)
    return info.value


def _with_backups(model, **backups):
    plat = dict(model.doc.raw["platform"])
    plat["backups"] = dict(plat["backups"], **backups)
    return WorldModel(world.compile_doc(dict(model.doc.raw, platform=plat)))


def _iid(model):
    return ids(_state(model)).instance_id


def _generic(model, name, at=AT):
    """核对用的通用取值(只取该接口登记了的参数)。"""
    st = _state(model, at)
    latest = max(pb.backups_at(st, at), key=lambda b: b.start)
    values = {"instance_id": ids(st).instance_id, "date": pt.utc_date(st, at), "backup_id": latest.key,
              "job_id": "0d7b3c1e-0000-4000-8000-000000000001", "limit": "10", "offset": "0",
              "begin_time": pt.iso_z(st, at - HOUR), "end_time": pt.iso_z(st, at)}
    keys = {p.key for p in REGISTRY.find(name).params}
    return {k: v for k, v in values.items() if k in keys}


# -- 备份列表 ----------------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["api.gaussdb.backup.list", "api.tpops.backup.list"])
def test_healthy_world_every_night_backup_succeeds(model, name):
    data = _api(model, name)
    rows = data["backups"]
    st = _state(model)
    keep = st.model.doc.raw["platform"]["backups"]["policy"]["keep_days"]
    assert data["total_count"] == len(rows) and keep <= len(rows) <= keep + 1
    assert all(r["status"] == "COMPLETED" and r["type"] == "auto" for r in rows)
    nights = [_story(st, r["begin_time"]).date() for r in rows]
    assert len(set(nights)) == len(nights)                              # 一晚一条
    assert all("01:30:00" <= _story(st, r["begin_time"]).strftime("%H:%M:%S") <= "01:31:30" for r in rows)  # 窗口起点 + 抖动
    shown = pt.shown_window(st, "01:30-02:30")                          # 显示帧的窗口(策略接口给的)也包得住
    assert pt.frame_shift(st) != 0 and shown != "01:30-02:30"
    for r in rows:
        at = st.local(pt.parse_time(st, r["begin_time"]))
        assert pt.in_window(at.hour * 3600 + at.minute * 60 + at.second, shown)
    assert [r["begin_time"] for r in rows] == sorted((r["begin_time"] for r in rows), reverse=True)   # 新的在前


def test_backup_list_shape_and_formats(model):
    row = _api(model, "api.gaussdb.backup.list", {"limit": 1})["backups"][0]
    st = _state(model)
    assert set(row) == {"id", "name", "instance_id", "status", "type", "size", "begin_time", "end_time",
                        "detail_message", "backup_method", "datastore"}
    assert BACKUP_ID.match(row["id"]) and row["instance_id"] == _iid(model)
    assert re.match(r"^GaussDB-%s-\d{17}$" % re.escape(ids(st).instance_name), row["name"])
    assert OFFSET_TIME.match(row["begin_time"]) and OFFSET_TIME.match(row["end_time"])
    assert row["begin_time"] < row["end_time"]
    assert isinstance(row["size"], float) and row["size"] > 0
    assert row["backup_method"] == "Physics" and row["detail_message"] == "success"
    assert row["datastore"]["type"] == "GaussDB" and row["datastore"]["version"]


def test_backup_list_name_is_utc_millis_of_begin(model):
    st = _state(model)
    b = max((b for b in pb.backups_at(st, AT) if b.type == pb.FULL), key=lambda x: x.start)
    row = _api(model, "api.tpops.backup.list", {"backup_id": b.key})["backups"][0]
    ms = pt.epoch_ms(st, b.start)
    assert row["name"].endswith(pt.iso_z(st, b.start)[:19].replace("-", "").replace("T", "").replace(":", "")
                                + "%03d" % (ms % 1000))
    assert row["begin_time"] == pt.iso_offset(st, b.start)


def test_backup_list_retention_window_filter_and_paging(model):
    full = _api(model, "api.gaussdb.backup.list")["backups"]
    page = _api(model, "api.gaussdb.backup.list", {"limit": 2, "offset": 1})
    assert [r["id"] for r in page["backups"]] == [r["id"] for r in full[1:3]]
    assert page["total_count"] == len(full)
    st = _state(model)
    target = [b for b in pb.backups_at(st, AT) if b.key == full[2]["id"]][0]
    hit = _api(model, "api.gaussdb.backup.list", {"begin_time": pt.iso_z(st, target.start - 60),
                                                  "end_time": pt.iso_z(st, target.start + 60)})
    assert [r["id"] for r in hit["backups"]] == [target.key] and hit["total_count"] == 1
    since = _api(model, "api.tpops.backup.list", {"begin_time": pt.iso_z(st, AT - 2 * DAY)})["backups"]
    assert [r["id"] for r in since] == [r["id"] for r in full if r["begin_time"] >= pt.iso_offset(st, AT - 2 * DAY)]
    short = _with_backups(model, policy=dict(model.doc.raw["platform"]["backups"]["policy"], keep_days=2))
    kept = _api(short, "api.gaussdb.backup.list")["backups"]
    assert 2 <= len(kept) <= 3 and len(kept) < len(full)
    assert all(r["begin_time"] >= pt.iso_offset(st, AT - 2 * DAY) for r in kept)


def test_backup_list_filters_by_id_type_and_instance(model):
    full = _api(model, "api.gaussdb.backup.list")["backups"]
    one = _api(model, "api.gaussdb.backup.list", {"backup_id": full[0]["id"]})
    assert [r["id"] for r in one["backups"]] == [full[0]["id"]]
    assert _api(model, "api.gaussdb.backup.list", {"backup_type": "manual"})["backups"] == []
    assert len(_api(model, "api.gaussdb.backup.list", {"backup_type": "auto"})["backups"]) == len(full)
    other = _api(model, "api.gaussdb.backup.list", {"instance_id": "0" * 32 + "in14"})
    assert other == {"backups": [], "total_count": 0}
    with pytest.raises(ApiPlatformError, match="DBS.280001"):
        _api(model, "api.gaussdb.backup.list", {"limit": 0})


# -- 剧本写的备份与策略改动 ---------------------------------------------------------------------

def test_runs_failed_and_running_and_policy_change(model):
    pol = dict(model.doc.raw["platform"]["backups"]["policy"], changed_at="T-3d", previous_start_time="03:00-04:00")
    runs = [{"type": "full", "start": "T-1d8h", "end": "T-1d7h40m", "status": "failed", "reason": "归档日志不连续"},
            {"type": "full", "start": "T-5m", "status": "running", "auto": False}]
    m = _with_backups(model, policy=pol, runs=runs)
    st = _state(m)
    rows = _api(m, "api.gaussdb.backup.list")["backups"]
    building, failed = rows[0], next(r for r in rows if r["status"] == "FAILED")
    assert building["status"] == "BUILDING" and building["type"] == "manual"
    assert building["end_time"] is None and building["size"] == 0.0 and building["detail_message"] == ""
    assert failed["detail_message"] == "归档日志不连续" and failed["size"] == 0.0 and OFFSET_TIME.match(failed["end_time"])
    day_of = lambda r: _story(st, r["begin_time"]).date()                           # noqa: E731 —— 剧本帧的日子
    for day in (day_of(failed), day_of(building)):
        assert sum(1 for r in rows if day_of(r) == day) == 1                     # 写了 runs 的那天不再派生
    changed = pt.iso_offset(st, -3 * DAY)
    nightly = [r for r in rows if r["type"] == "auto" and r["status"] == "COMPLETED"]
    hour = lambda r: _story(st, r["begin_time"]).strftime("%H")                     # noqa: E731
    assert all(hour(r) == ("03" if r["begin_time"] < changed else "01") for r in nightly)
    assert any(hour(r) == "03" for r in nightly) and any(hour(r) == "01" for r in nightly)
    policy = _api(m, "api.gaussdb.backup.policy", {"instance_id": _iid(m)})["backup_policy"]
    assert policy["start_time"] == pt.shown_window(st, "01:30-02:30")
    detail = _api(m, "api.tpops.backup.detail", {"instance_id": _iid(m), "backup_id": building["id"]})
    assert detail["status"] == "BUILDING"
    later = _api(m, "api.tpops.backup.list", {"backup_id": building["id"]}, at=AT + 300)["backups"][0]
    assert later["status"] == "BUILDING"                                        # 没写结束 = 一直在跑


def test_differential_list_empty_by_default_and_lists_diff_runs(model):
    iid = _iid(model)
    for name in ("api.gaussdb.backup.differential_list", "api.tpops.backup.differential_list"):
        assert _api(model, name, {"instance_id": iid}) == {"differential_backups": [], "total_count": 0}
    pol = dict(model.doc.raw["platform"]["backups"]["policy"], differential_period=60)
    runs = [{"type": "diff", "start": "T-3h", "end": "T-2h58m", "status": "success"},
            {"type": "diff", "start": "T-2h", "end": "T-1h59m", "status": "success"}]
    m = _with_backups(model, policy=pol, runs=runs)
    data = _api(m, "api.gaussdb.backup.differential_list", {"instance_id": iid})
    assert data["total_count"] == 2
    row = data["differential_backups"][0]
    assert set(row) == {"id", "name", "status", "size", "begin_time", "end_time"} and row["status"] == "COMPLETED"
    assert row["begin_time"] > data["differential_backups"][1]["begin_time"] and row["size"] > 0
    paged = _api(m, "api.tpops.backup.differential_list", {"instance_id": iid, "limit": "1", "offset": "1"})
    assert [r["id"] for r in paged["differential_backups"]] == [data["differential_backups"][1]["id"]]
    full_ids = {r["id"] for r in _api(m, "api.gaussdb.backup.list")["backups"]}
    assert not full_ids & {r["id"] for r in data["differential_backups"]}       # 差量不进全量列表
    st = _state(m)
    narrow = _api(m, "api.gaussdb.backup.differential_list",
                  {"instance_id": iid, "begin_time": pt.iso_z(st, -2.5 * HOUR), "end_time": pt.iso_z(st, AT)})
    assert narrow["total_count"] == 1


# -- 策略、配置、可恢复时间段 -------------------------------------------------------------------

def test_policy_matches_world_and_tpops_keeps_catalog_spelling(model):
    iid = _iid(model)
    want = model.doc.raw["platform"]["backups"]["policy"]
    g = _api(model, "api.gaussdb.backup.policy", {"instance_id": iid})["backup_policy"]
    t = _api(model, "api.tpops.backup.policy", {"instance_id": iid})["backup_policy"]
    for key in ("keep_days", "period", "differential_period"):
        assert g[key] == want[key] == t[key]
    assert g["start_time"] == t["start_time"] == pt.shown_window(_state(model), want["start_time"])
    assert t["differential_priod"] == str(want["differential_period"]) and "differential_priod" not in g
    assert isinstance(g["rate_limit"], int) and isinstance(g["enable_standby_backup"], bool)
    assert _api(model, "api.gaussdb.backup.policy", {"instance_id": iid, "schema_type": "instance"}) == \
        {"backup_policy": g}
    with pytest.raises(ApiPlatformError, match="DBS.280001"):
        _api(model, "api.gaussdb.backup.policy", {"instance_id": iid, "schema_type": "TABLE"})


def test_config_shapes(model):
    iid = _iid(model)
    g = _api(model, "api.gaussdb.backup.config", {"instance_id": iid})
    t = _api(model, "api.tpops.backup.config", {"instance_id": iid})
    assert set(g) == {"rate_limit", "prefetch_block", "enable_standby_backup", "close_compression"}
    assert set(t) == set(g) | {"default_backup_media_type", "default_backup_method"}
    assert {k: t[k] for k in g} == g and t["default_backup_media_type"] == "PHYSICAL_BACKUP"
    policy = _api(model, "api.gaussdb.backup.policy", {"instance_id": iid})["backup_policy"]
    assert policy["rate_limit"] == g["rate_limit"] and policy["prefetch_block"] == g["prefetch_block"]


@pytest.mark.parametrize("name", ["api.gaussdb.backup.restore_windows", "api.tpops.backup.restore_windows"])
def test_restore_windows_start_at_earliest_full_end_and_stop_before_now(model, name):
    st = _state(model)
    fulls = [b for b in pb.backups_at(st, AT) if b.type == pb.FULL and b.status_at(AT) == pb.SUCCESS]
    earliest = min(fulls, key=lambda b: b.start)
    first_day = _api(model, name, {"instance_id": _iid(model), "date": pt.utc_date(st, earliest.end)})
    assert first_day["restore_time"][0]["start_time"] == pt.epoch_ms(st, earliest.end)
    today = _api(model, name, {"instance_id": _iid(model), "date": pt.utc_date(st, AT)})["restore_time"]
    assert len(today) == 1 and today[0]["end_time"] <= pt.epoch_ms(st, AT)
    day0 = pt.parse_time(st, pt.utc_date(st, AT))
    assert today[0]["start_time"] == pt.epoch_ms(st, day0)                     # 截到 UTC 零点
    assert all(len(str(v)) == 13 for w in today for v in w.values())
    gone = _api(model, name, {"instance_id": _iid(model), "date": pt.utc_date(st, earliest.end - 3 * DAY)})
    assert gone == {"restore_time": []}
    with pytest.raises(ApiPlatformError, match="DBS.280001"):
        _api(model, name, {"instance_id": _iid(model), "date": "2026/12/01"})


# -- 归档路径、备份详情、恢复详情 -----------------------------------------------------------------

def test_archive_path_follows_archive_command(model):
    assert _api(model, "api.tpops.backup.archive_path", {"instance_id": _iid(model)}) == {"path": "/data/archive"}
    off = WorldModel(world.compile_doc(dict(model.doc.raw, params=dict(model.doc.raw["params"], archive_mode="off"))))
    assert _api(off, "api.tpops.backup.archive_path", {"instance_id": _iid(off)}) == {"path": ""}


def test_backup_detail_by_backup_id_or_job_id(model):
    st = _state(model)
    latest = max(pb.backups_at(st, AT), key=lambda b: b.start)
    by_id = _api(model, "api.tpops.backup.detail", {"instance_id": _iid(model), "backup_id": latest.key})
    job = platform_changes.job_id(ids(st).seed, "backup", latest.key)
    by_job = _api(model, "api.tpops.backup.detail", {"instance_id": _iid(model), "job_id": job})
    assert by_id == by_job and by_id["status"] == "COMPLETED" and by_id["instance_id"] == _iid(model)
    node = by_id["backup_node_infos"][0]
    primary = next(n for n in ids(st).nodes if n.role == "master")
    assert node["node_id"] == primary.node_id and re.match(r"^[0-9a-f]{32}$", node["volumes"][0]["extra_iaas_id"])
    missing = {"instance_id": _iid(model), "backup_id": "f" * 32 + "br14"}
    err = _platform_error(model, "api.tpops.backup.detail", missing)
    assert (err.status, err.code) == (404, "DBS.280011")
    assert _platform_error(model, "api.tpops.backup.detail", {"instance_id": _iid(model)}).status == 400


def test_restore_detail_has_no_restore_job(model):
    err = _platform_error(model, "api.tpops.backup.restore_detail", {"instance_id": _iid(model), "job_id": "x"})
    assert (err.status, err.code) == (404, "DBS.280011")


@pytest.mark.parametrize("name", PATH_INSTANCE_APIS)
def test_wrong_instance_is_404(model, name):
    params = dict(_generic(model, name), instance_id="0" * 32 + "in14")
    err = _platform_error(model, name, params)
    assert (err.status, err.code) == (404, "DBS.200002")


# -- 确定性、核对取值、敏感字段 ----------------------------------------------------------------

def _all_outputs(model, at, conn="db-primary"):
    out = {}
    for name in APIS:
        try:
            out[name] = _api(model, name, _generic(model, name, at), at, conn)
        except ApiPlatformError as e:
            out[name] = ("error", e.status, e.code)
    return out


def test_deterministic_and_independent_of_connection(model):
    first = _all_outputs(model, AT)
    assert first == _all_outputs(model, AT)
    assert first == _all_outputs(model, AT, conn="db-standby2")


@pytest.mark.parametrize("at", [AT, AT + 90, AT + 300])
def test_generic_check_params_never_raise_unexpectedly(model, at):
    out = _all_outputs(model, at)
    errors = {k for k, v in out.items() if isinstance(v, tuple)}
    assert errors == {"api.tpops.backup.restore_detail"}                        # 有意的 404(没有恢复任务)


def test_no_sensitive_fields_or_forbidden_words(model):
    pol = dict(model.doc.raw["platform"]["backups"]["policy"], differential_period=60)
    m = _with_backups(model, policy=pol, runs=[{"type": "diff", "start": "T-30m", "end": "T-29m", "status": "success"}])
    for target in (model, m):
        out = _all_outputs(target, AT)
        text = json.dumps(out, ensure_ascii=False)
        assert sensitive_keys(out) == []
        assert not FORBIDDEN.search(text), FORBIDDEN.search(text)
