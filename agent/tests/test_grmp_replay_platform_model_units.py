"""回放 · 平台侧模型(replay/model/platform_*.py)与统一环境的平台剧本(_base/platform.yaml)。

  - platform 一节的解析与校验:写错当场报出哪一项、哪个键、收到什么;世界载入时就校验;
  - 派生规则逐条:主机 CPU = 库内忙核 ÷ 核数 + 底噪 + 库外负荷;在线 / 活跃会话 = 库内会话;磁盘 =(库文件 + WAL 目录
    含复制槽滞留与归档积压两个钩子 + 其他)÷ 容量;TopSql / 慢 SQL 与库内同一批语句(平台保留期更长);实时会话 = 会话;
    参数历史与差异按 via 规则;主备延迟按复制位置、主机宕机无数据;每晚备份、手工备份顶掉当晚、策略改窗口;
    可恢复时间段 = 最早成功全量结束起 + 连续归档(缺口钩子断开);告警数值默认取曲线;巡检按时刻与任务分组;
  - 确定性:分别载入两次的同一世界,派生结果完全相同;
  - 健康的统一环境:没有活动告警,没有失败的任务与备份,巡检全部正常。
"""
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from grmp_middleware.grmp_mock.replay import world  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import env_host, health_repl  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_alarms as pa  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_backup as pb  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_changes as pc  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_disk as pdisk  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_inspect as pi  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_metrics as pm  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_nodes as pn  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_sessions as pss  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_spec as ps  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_sql as psql  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import platform_time as pt_mod  # noqa: E402
from grmp_middleware.grmp_mock.replay.run import FixedClock  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State, WorldModel  # noqa: E402
from grmp_middleware.grmp_mock.replay.world import WorldError  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
LCK3 = ROOT / "eval" / "harbor" / "scenarios" / "LCK-3"
ANCHOR = 1_765_000_000.0
AT = 10.0
NODES = ["dn_6001", "dn_6002", "dn_6003"]
GIB = 1024.0 ** 3
CPU, ONLINE, ACTIVE, DELAY = ("sys001_cpu_usage", "rds143_gaussv5_online_session", "rds117_gaussv5_active_session",
                              "rds083_gaussv5_standby_delay")


@pytest.fixture(scope="module")
def model():
    return WorldModel.load(LCK3, BASE)


def _with(model, **sections):
    """在 LCK-3 + 统一环境上改几节(platform 一节按键覆盖),重新编译成新世界。"""
    raw = dict(model.doc.raw)
    plat = dict(raw.get("platform") or {})
    plat.update(sections.pop("platform", {}))
    return WorldModel(world.compile_doc(dict(raw, platform=plat, **sections)))


def _st(m, t=AT, inst="db-primary"):
    return State(m, inst, t, "postgres", FixedClock(ANCHOR, t).local)


def _clients(st, x):
    return [v for v in st.sessions_at(x) if v.kind != "background"]


# -- 解析与校验 ---------------------------------------------------------------------------

BAD = [
    ({"foo": 1}, "platform 有认不出的键 foo"),
    ({"alarms": [{"name": "x", "severity": "huge", "first": "T-1h"}]}, "platform.alarms[0].severity 须为"),
    ({"alarms": [{"name": "x", "severity": "major", "first": "T-1h", "cleared": "T-2h"}]}, "cleared 早于 first"),
    ({"alarms": [{"name": "x", "severity": "major", "first": "T-1h", "value": 3}]}, "写了 value 却没写 metric"),
    ({"alarms": [{"name": "x", "severity": "major", "first": "T-1h", "node": "dn_9"}]}, "须为世界里的节点名"),
    ({"alarms": [{"name": "x", "severity": "major", "first": "T+abc"}]}, "platform.alarms[0].first 时刻写法不对"),
    ({"hosts": [{"node": "dn_6002", "status": [["T-1h", "fault"], ["T-2h", "normal"]]}]}, "时刻要按先后排"),
    ({"hosts": [{"node": "dn_6002", "status": [["T-1h", "down"]]}]}, "须为 normal/fault/abnormal 之一"),
    ({"tasks": [{"name": "重启实例", "status": "success", "at": "T-1h", "end": "T-2h"}]}, "end 不能早于 at"),
    ({"backups": {"policy": {"start_time": "09:30-10:30", "changed_at": "T-2d"}}}, "要一起写"),
    ({"backups": {"policy": {"start_time": "9:30"}}}, "须写成 HH:MM-HH:MM"),
    ({"backups": {"policy": {"period": "1,8"}}}, "period 须为 1–7 的逗号列表"),
    ({"backups": {"runs": [{"type": "full", "start": "T-3h", "end": "T-2h", "status": "running"}]}}, "不写 end"),
    ({"backups": {"runs": [{"type": "full", "start": "T-3h", "status": "success"}]}}, "要写晚于 start 的 end"),
    ({"backups": {"nightly": "yes"}}, "nightly 须为 true / false"),
    ({"metrics": {"host_extra": [{"node": "dn_6001", "from": "T-1h", "to": "T-2h", "cpu_pct": 10}]}}, "要晚于 from"),
    ({"metrics": {"disk": {"capacity_gb": -1}}}, "capacity_gb 须为"),
    ({"inspection_records": [{"at": "T-1h", "item": "实例状态", "result": "bad"}]}, "result 须为"),
    ({"dr": {"peer": "p", "type": "stream", "link": "dn_9"}}, "platform.dr.link 须为世界里的节点名"),
    ({"ids": {"bogus": 1}}, "platform.ids 有认不出的键 bogus"),
    ({"operations": [{"at": "T-1h", "user": "u", "action": "登录", "detail": "x"}]}, "detail 必须是映射"),
]


@pytest.mark.parametrize("raw,message", BAD)
def test_bad_platform_sections_are_rejected_with_a_clear_message(raw, message):
    with pytest.raises(WorldError) as exc:
        ps.parse(raw, None, NODES)
    assert message in str(exc.value)


def test_world_load_validates_the_platform_section(model):
    with pytest.raises(WorldError, match="severity"):
        _with(model, platform={"alarms": [{"name": "x", "severity": "huge", "first": "T-1h"}]})


def test_base_platform_section_parses(model):
    spec = ps.spec_for(model)
    assert len(spec.alarms) == 3 and all(a.cleared is not None for a in spec.alarms)
    assert [t.status for t in spec.tasks] == ["success", "success"]
    assert spec.nightly and spec.policy.keep_days == 7 and spec.policy.start_time == "01:30-02:30"
    assert spec.disk.capacity_gb == 4096 and spec.dr is None


# -- 派生规则 -----------------------------------------------------------------------------

def test_host_cpu_is_db_busy_cores_plus_noise_floor_plus_host_extra(model):
    st = _st(model)
    ns = pn.node_state(st, "dn_6001")
    for x in (AT - 600.0, AT - 300.0, AT):
        base = env_host.busy_cores(ns, x) / max(1, int(ns.im.cores)) * 100.0
        assert 0.6 - 0.01 <= pm.sample(st, "dn_6001", CPU, x) - base <= 1.4 + 0.01
    busy = _with(model, platform={"metrics": {"host_extra": [{"node": "dn_6001", "from": "T-1h", "cpu_pct": 40}]}})
    bst = _st(busy)
    assert 39.0 <= pm.sample(bst, "dn_6001", CPU, AT) - pm.sample(st, "dn_6001", CPU, AT) <= 41.0
    assert abs(pm.sample(bst, "dn_6002", CPU, AT) - pm.sample(st, "dn_6002", CPU, AT)) < 1e-9


def test_online_and_active_sessions_equal_in_db_session_counts(model):
    st = _st(model)
    for x in (AT - 900.0, AT - 60.0, AT):
        assert pss.online(st, x) == len(_clients(st, x))
        active = [v for v in st.active_sessions_at(x) if v.kind != "background"]
        assert pss.active_counts(st, x)[0] == len(active)
    for node, inst in (("dn_6001", "db-primary"), ("dn_6002", "db-standby1")):
        x = AT - 120.0
        assert pm.sample(st, node, ONLINE, x) == len(_clients(_st(model, x, inst), x))


def test_disk_usage_is_db_files_plus_wal_plus_other_over_capacity(model, monkeypatch):
    st = _st(model)
    x = AT - 1234.5
    used = pdisk.db_files_bytes(st, x) + pdisk.wal_dir_bytes(st, x) + pdisk.other_bytes(st)
    assert pdisk.capacity_bytes(st) == 4096 * GIB and pdisk.other_bytes(st) == 62 * GIB
    assert abs(pdisk.usage_pct(st, x) - used / (4096 * GIB) * 100.0) < 1e-9
    # 统一环境:两个物理槽跟着备库已落盘的位置走,保留量就是复制落后(几百 KB,与 health.wal_slots 同源);归档跟得上
    held = pdisk.slot_retained_bytes(st, x)
    lags = [health_repl.align(st.im.primary_lsn(x)) - s.restart_pos
            for s in health_repl.slots_at(st.im, model.doc, x) if s.restart_pos is not None]
    assert 0 < held < pdisk.SEGMENT_BYTES and held == max(lags)
    assert pdisk.archive_backlog_bytes(st, x) == 0
    keep = pdisk.wal_dir_bytes(st, x)
    assert keep > held + pdisk.SEGMENT_BYTES          # 远小于 wal_keep_segments,WAL 目录还是那一项
    # 被扣住的日志都从此刻写入位置往回数:复制槽保留与归档积压取大的那个(同一段日志不重复算),再加一个段
    monkeypatch.setattr(pdisk, "WAL_RETENTION", [lambda s, t: 100 * GIB])
    monkeypatch.setattr(pdisk, "ARCHIVE_BACKLOG", [lambda s, t: 20 * GIB])
    assert abs(pdisk.wal_dir_bytes(st, x) - (100 * GIB + pdisk.SEGMENT_BYTES)) < 1.0
    assert abs(pdisk.used_bytes(st, x) - (used - keep + 100 * GIB + pdisk.SEGMENT_BYTES)) < 1.0


def test_topsql_and_slow_sql_come_from_the_same_statements_with_longer_retention(model):
    st = _st(model)
    rows = psql.top_sql(st, AT - 3600.0, AT, pn.node_tuple(st))
    assert rows and all(st.sql_by_id(r.sql_id) is not None for r in rows)
    a, b = AT - 20 * 86400.0, AT
    default = st.statement_history(a, b)
    assert st.statement_history(a, b, retention_s=None) == default
    longer = st.statement_history(a, b, retention_s=psql.SLOW_RETENTION_S)
    assert {(r.sql_id, r.start) for r in default} <= {(r.sql_id, r.start) for r in longer}
    slow = psql.slow_records(st, "dn_6001", a, b, 1)
    assert slow and all(r.duration_ms >= 1000.0 and r in longer for r in slow)


def test_realtime_sessions_are_the_client_sessions(model):
    st = _st(model)
    lives = psql.live_sessions(st, "dn_6001")
    assert sorted(lv.view.pid for lv in lives) == sorted(v.pid for v in _clients(st, AT))
    waiting = {r.session.pid for r in model.lock_graph("db-primary", AT).waiting()}
    assert {lv.view.pid for lv in lives if lv.blocker_pid is not None} == waiting


PARAMS = [{"at": "T-2h", "name": "work_mem", "value": "131072"},
          {"at": "T-90m", "name": "maintenance_work_mem", "value": "4194304", "via": "sql"},
          {"at": "T-80m", "name": "random_page_cost", "value": "1.5", "instance": "db-standby2"},
          {"at": "T-70m", "name": "work_mem", "value": "65536", "scope": "database", "db": "coredb"}]


def test_param_history_and_difference_follow_the_via_rule(model):
    m = _with(model, param_changes=PARAMS)
    st = _st(m)
    hist = pc.param_history(st, AT)
    assert [(e.name, e.new) for e in hist] == [("work_mem", "131072")]          # 只有 via: platform(默认)的
    assert pc.platform_values(st, AT)["work_mem"] == "131072"
    diffs = {name: (inst, plat) for name, inst, plat in pc.differences(st, AT)}
    assert set(diffs) == {"maintenance_work_mem", "random_page_cost"}         # via: sql 与单台实例的改动
    assert diffs["maintenance_work_mem"] == ("4GB", pc.display(st, "maintenance_work_mem",
                                                              m.identity.params.get("maintenance_work_mem", "")))
    assert pc.param_history(st, AT - 3 * 3600.0) == []


def test_standby_delay_follows_replication_positions_and_fault_hosts_have_no_data(model):
    st = _st(model)
    x = AT - 60.0
    primary = model.instances[model.doc.primary().name]
    pos = health_repl.positions(primary, health_repl.standby_spec(model.doc, "dn_6002"), x)
    assert abs(pm.sample(st, "dn_6002", DELAY, x) - max(0.0, pos.primary - pos.replay) / 1024.0 ** 2) <= 0.01
    assert pm.sample(st, "dn_6001", DELAY, x) == 0.0
    down = _with(model, platform={"hosts": [{"node": "dn_6003", "status": [["start", "normal"], ["T-10m", "fault"]]}]})
    dst = _st(down)
    assert pm.sample(dst, "dn_6003", CPU, AT) is None and pm.sample(dst, "dn_6003", CPU, AT - 900.0) is not None
    assert pn.instance_status(dst, AT) == pn.INSTANCE_ABNORMAL and pn.instance_status(st, AT) == pn.INSTANCE_ACTIVE
    assert {c.status for c in pn.components(dst, AT) if c.node.name == "dn_6003"} == {pn.DOWN}


def _local_hm(st, t):
    """剧本帧的钟点(每晚备份按剧本帧的窗口起跑;本文件的时钟显示钟点 ≠ 题面,差 frame_shift)。"""
    return pt_mod.story_local(st, t).strftime("%H:%M")


def test_nightly_backups_follow_the_policy_window_and_keep_days(model):
    st = _st(model)
    nightly = [b for b in pb.backups_at(st, AT) if b.derived]
    assert len(nightly) == 7 and all(b.status_at(AT) == pb.SUCCESS and b.auto for b in nightly)
    assert all(_local_hm(st, b.start) in ("01:30", "01:31") for b in nightly)
    assert all(15 * 60 <= b.end - b.start <= 40 * 60 for b in nightly)


def test_manual_full_backup_replaces_that_nights_backup_and_policy_change_moves_the_window(model):
    st = _st(model)
    nightly = sorted((b for b in pb.backups_at(st, AT) if b.derived), key=lambda b: b.start)
    target = nightly[-3]
    run_at = target.start + 4 * 3600.0
    m = _with(model, platform={"backups": {"runs": [{"type": "full", "start": "T%+ds" % int(run_at - AT),
                                                       "end": "T%+ds" % int(run_at + 1500 - AT), "status": "success",
                                                       "auto": False}]}})
    mst = _st(m)
    day = pt_mod.story_local(st, target.start).date()
    same_day = [b for b in pb.backups_at(mst, AT) if pt_mod.story_local(st, b.start).date() == day]
    assert [(b.derived, b.auto) for b in same_day] == [(False, False)]
    change = nightly[-2].start + 3 * 3600.0                       # 前一晚备份之后、当晚窗口之前改成 09:30
    moved = _with(model, platform={"backups": {"policy": {
        "start_time": "09:30-10:30", "changed_at": "T%+ds" % int(change - AT), "previous_start_time": "01:30-02:30"}}})
    starts = [_local_hm(st, b.start) for b in sorted(pb.backups_at(_st(moved), AT), key=lambda b: b.start)]
    assert starts[-2][:4] == "01:3" and starts[-1][:4] in ("09:3",)


def test_backup_host_load_defaults_and_world_keys(model):
    """备份进程的主机负荷:派生的每晚备份默认 CPU 6%、读 380 MB/s;platform.backups.load 改它;
    runs 默认不加,load: true 按 backups.load、写映射另给;进行中(没写 end)的一直算到此刻。"""
    st = _st(model)
    night = sorted((b for b in pb.backups_at(st, AT) if b.derived), key=lambda b: b.start)[-2]   # 前一晚(下面的 runs 在今天)
    mid = (night.start + night.end) / 2.0
    assert pb.host_load(st, "dn_6001", mid) == (6.0, 380.0, 0.0)
    assert pb.host_load(st, "dn_6002", mid) == (0.0, 0.0, 0.0)
    assert pb.host_load(st, "dn_6001", night.end + 1) == (0, 0, 0)
    heavy = _with(model, platform={"backups": {"load": {"cpu_pct": 60, "read_mbps": 600}, "runs": [
        {"type": "full", "start": "T-20m", "status": "running", "auto": False, "load": True},
        {"type": "full", "start": "T-5h", "end": "T-4h", "status": "success", "load": {"cpu_pct": 30}},
        {"type": "full", "start": "T-8h", "end": "T-7h", "status": "success"}]}})
    hst = _st(heavy)
    assert pb.host_load(hst, "dn_6001", mid) == (60.0, 600.0, 0.0)
    assert pb.host_load(hst, "dn_6001", AT) == (60.0, 600.0, 0.0)                 # 进行中的手工备份
    assert pb.host_load(hst, "dn_6001", -4.5 * 3600) == (30.0, 380.0, 0.0)          # 没写的项按默认值
    assert pb.host_load(hst, "dn_6001", -7.5 * 3600) == (0.0, 0.0, 0.0)             # 不写 load 不加
    base = pm.sample(st, "dn_6001", CPU, pm.last_point(st, "dn_6001", CPU, AT))
    assert pm.sample(hst, "dn_6001", CPU, pm.last_point(hst, "dn_6001", CPU, AT)) - base == pytest.approx(60.0, abs=1.0)


@pytest.mark.parametrize("raw,message", [
    ({"backups": {"load": {"cpu_pct": 120}}}, "platform.backups.load.cpu_pct"),
    ({"backups": {"load": {"gpu": 1}}}, "认不出的键 gpu"),
    ({"backups": {"runs": [{"type": "full", "start": "T-1h", "end": "T-30m", "status": "success", "load": "yes"}]}},
     "platform.backups.runs[0].load 须为 true / false"),
])
def test_bad_backup_load_is_rejected(raw, message):
    with pytest.raises(WorldError) as exc:
        ps.parse(raw, None, NODES)
    assert message in str(exc.value)


def test_restore_windows_start_at_the_earliest_full_backup_and_split_on_archive_gaps(model, monkeypatch):
    st = _st(model)
    fulls = sorted((b for b in pb.backups_at(st, AT) if b.status_at(AT) == pb.SUCCESS), key=lambda b: b.start)
    assert pb.restore_windows(st, AT) == [(fulls[0].end, AT - pb.ARCHIVE_DELAY_S)]
    gap = (fulls[2].end + 3600.0, fulls[2].end + 7200.0)
    monkeypatch.setattr(pb, "ARCHIVE_GAPS", [lambda s: [gap]])
    assert pb.restore_windows(st, AT) == [(fulls[0].end, gap[0]), (fulls[3].end, AT - pb.ARCHIVE_DELAY_S)]


ALARMS = [{"name": "CPU使用率过高", "severity": "major", "node": "dn_6001", "first": "T-20m", "metric": "cpu_usage",
           "threshold": 85},
          {"name": "连接数过高", "severity": "critical", "first": "T-10m", "metric": "connections", "threshold": 100},
          {"name": "主机内存使用率过高", "severity": "minor", "node": "dn_6003", "first": "T-15m", "metric": "mem_usage",
           "value": 91, "threshold": 80, "type": "system-metric"}]


def test_alarm_value_defaults_to_the_curve_at_first_unless_given(model):
    m = _with(model, platform={"alarms": ALARMS})
    st = _st(m)
    by_name = {a.spec.name: a for a in pa.alarms_at(st, AT)}
    cpu, conn, mem = by_name["CPU使用率过高"], by_name["连接数过高"], by_name["主机内存使用率过高"]
    assert cpu.value == pm.value_at(st, "dn_6001", "cpu_usage", cpu.first)
    assert conn.value == pm.value_at(st, "dn_6001", "connections", conn.first)     # 实例级告警按主节点的曲线
    assert mem.value == 91
    assert "%" in cpu.description and "Count" not in conn.description
    assert [a.spec.name for a in pa.active_alarms(st, AT)] == ["连接数过高", "主机内存使用率过高", "CPU使用率过高"]


def test_inspection_records_group_by_time_and_task(model):
    m = _with(model, platform={"inspection_records": [
        {"at": "T-3h", "item": "实例状态", "result": "normal"},
        {"at": "T-3h", "item": "审计日志备份至OBS", "result": "abnormal", "detail": "未开启审计日志备份。"},
        {"at": "T-3h", "item": "实例状态", "result": "normal", "task": "weekly"}]})
    runs = pi.runs_at(_st(m), AT)
    assert sorted(r.task for r in runs) == ["daily", "weekly"]
    daily = next(r for r in runs if r.task == "daily")
    assert daily.count(pi.ABNORMAL) == 1 and len(daily.results) == len(pi.ITEMS)


# -- 确定性与健康的统一环境 ------------------------------------------------------------------

def _fingerprint(m):
    st = _st(m)
    return ([(a.alarm_id, a.status) for a in pa.alarms_at(st, AT)], [t.job_id for t in pc.tasks_at(st, AT)],
            [(b.key, b.start, b.end) for b in pb.backups_at(st, AT)], pb.restore_windows(st, AT),
            [pm.sample(st, n, k, AT - 300.0) for n in NODES for k in (CPU, ONLINE, DELAY)],
            [r.record_id for r in pi.runs_at(st, AT)])


def test_same_world_loaded_twice_derives_the_same_platform_facts(model):
    assert _fingerprint(model) == _fingerprint(WorldModel.load(LCK3, BASE))


def test_healthy_base_has_no_active_alarms_failed_tasks_or_failed_backups(model):
    st = _st(model)
    for t in (AT, AT + 90.0, AT + 300.0):
        assert pa.active_alarms(st, t) == []
        assert all(task.status_at(t) != pc.FAILED for task in pc.tasks_at(st, t))
        assert all(b.status_at(t) in (pb.SUCCESS, pb.RUNNING) for b in pb.backups_at(st, t))
    runs = pi.runs_at(st, AT)
    assert len(runs) == 1 and runs[0].count(pi.NORMAL) == len(runs[0].results)
    assert pn.instance_status(st, AT) == pn.INSTANCE_ACTIVE
