"""回放 · 管控适配层端到端:common/mgmt 的 24 个高层函数 × 回放后端的平台投影,两边的形状对不对得上。

用回放后端起一个取数器(接口同 tests/mgmt_fake.FakeRunner;取数走 replay/run.run_api:登记校验 → 拼平台请求 →
投影器 → 按登记过滤,与 mock 接口二同一条路),在统一环境(_base)里把 24 个高层函数各调一次,断言:
  - status 为 ok —— 统一环境没配容灾,dr_status 是平台的 400 DBS.280638(有意为之,PLATFORM.md §2.9);
  - rows 不为空,自然就该为空的除外(没人建过 SQL Patch、计划绑定;统一环境近 7 天没改过参数、没有实例参数差异);
  - 行里的时刻都换成了数据库时钟,且与平台原始响应里同一时刻差不过 1 秒,不晚于此刻;平台原始响应按产品口径换算
    (平台给真实时刻,加库钟偏移成库钟;replay/check_clock.RealTime),不用回放自己的 platform_time;
  - 行里没有敏感字段与禁用字样。
另一组世界在统一环境上加告警、参数改动与容灾,让上面「自然为空」的几项也有数。两组世界各按「GaussDB 管理面优先」
和「只开 TPOPS」各跑一遍:G / T 同名接口两边的形状都要对得上。
时钟也跑两种:显示钟点 = 真实时刻(Δ = 0,库钟偏移 +8 小时),和显示钟点比真实时刻早 7 小时 45 分(Δ = −27900 秒,
库钟偏移 +15 分钟,INS-03 冒烟里的样子)。适配层按库钟偏移换算后,告警首次时刻等要对上库内(剧本写的那一刻)。

PLATFORM.md §3.5 定下的几处形状(TopSql 页码从 1 起、计划绑定从 0 起、主机按自带的实例 id / 节点 id / 数据 IP
对本实例)各有一条用例;这几条原先是适配层对不上时记的 strict xfail,适配层改好后转成普通用例。
"""
import collections
import datetime as _dt
import pathlib
import re
import sys

import pytest
import yaml

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from common import mgmt  # noqa: E402
from common.grmp import api_call, api_entry  # noqa: E402
from common.grmp.api_registry import ApiRegistry  # noqa: E402
from common.grmp.errors import BAD_PARAMS_PREFIX, PLATFORM_ERROR, ApiBadParams, ApiNotEnabled  # noqa: E402
from common.mgmt import apis, flatten  # noqa: E402
from grmp_middleware.grmp_mock.api_platform import ApiPlatformError  # noqa: E402
from grmp_middleware.grmp_mock.replay import check_api, run  # noqa: E402
from grmp_middleware.grmp_mock.replay.backend import ReplayBackend  # noqa: E402
from grmp_middleware.grmp_mock.replay.check_clock import RealTime  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State, WorldModel  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
REG = ApiRegistry(pathlib.Path(__file__).resolve().parents[1] / "scripts" / "registry")
ANCHOR = 1_765_000_000.0
AT = 10.0
INSTANCE, DATA_IP = "db-primary", "10.0.0.9"
# 显示偏移 Δ(秒)→ 产品登录时测得的库钟偏移(分钟,库钟 − UTC = +8 小时 + Δ)
CLOCKS = {"real": 0.0, "shifted": -27900.0}
QUESTION_CLOCK = "10:00:00"
TEXT = "%Y-%m-%d %H:%M:%S"
EPOCH = _dt.datetime(1970, 1, 1)
DB_TEXT = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
CLOCK_SLACK_S = 1

RICH = {
    "param_changes": [{"at": "T-2h", "name": "work_mem", "value": "131072"},
                      {"at": "T-90m", "name": "maintenance_work_mem", "value": "4194304", "via": "sql"}],
    "platform": {
        "alarms": [{"name": "连接数过高", "severity": "critical", "first": "T-10m", "metric": "connections",
                    "threshold": 400},
                   {"name": "活跃会话数过高", "severity": "minor", "node": "dn_6001", "first": "T-30m",
                    "cleared": "T-25m", "metric": "active_sessions", "threshold": 150}],
        "dr": {"peer": "gauss-dr-01", "type": "stream", "link": "dn_6003", "rpo_threshold_s": 60,
               "rto_threshold_s": 600},
    },
}
WORLDS = {"base": {}, "rich": RICH}
# 只开 TPOPS:G / T 同名接口里 GaussDB 管理面那个关掉,适配层应换用 TPOPS 的
TPOPS_ONLY = frozenset(pair[0] for pair in apis.PREFER.values())

# 调用顺序(后面的要用前面的结果:指标名取自 metric_groups,sql_id 取自 slow_sql_list)与各自的时间窗(小时)
ORDER = ("instance_info", "components", "hosts", "ha_balance", "storage_usage", "dr_status",
         "alarms", "alarm_counts", "metric_groups", "metric_series",
         "top_sql", "slow_sql_list", "slow_sql_detail", "sql_patches", "plan_bindings",
         "tasks", "operations", "param_history", "param_diff",
         "backups", "backup_policy", "restorable_window", "platform_inspections", "platform_inspection_items")
WINDOW_H = {"alarms": 24 * 7, "metric_series": 1, "top_sql": 1, "slow_sql_list": 24, "slow_sql_detail": 24,
            "tasks": 24, "operations": 24, "param_history": 24 * 7, "backups": 72, "restorable_window": 24,
            "platform_inspections": 24 * 7, "platform_inspection_items": 24 * 7}
BY_SQL_ID = ("slow_sql_detail", "sql_patches", "plan_bindings")
METRICS = ("sys001_cpu_usage", "rds143_gaussv5_online_session")
# 自然就该为空的:世界里没有这类事实
NATURALLY_EMPTY = {"base": {"sql_patches", "plan_bindings", "param_history", "param_diff"},
                   "rich": {"sql_patches", "plan_bindings"}}
NO_DR = {"base": ("dr_status", PLATFORM_ERROR, "DBS.280638")}

Called = collections.namedtuple("Called", "result seen")


class ReplayRunner:
    """回放后端上的取数器,接口同 tests/mgmt_fake.FakeRunner(run / api_enabled / api_entry / run_api)。
    取值一律字符串(与真取数器一致);平台报错按中间件的报错文字归类(api_call.classify),与真取数器同一条路。
    每次调用的原始响应(已按登记过滤)按顺序记下,核对时刻用。"""

    def __init__(self, backend, off=frozenset()):
        self.backend = backend
        self.off = frozenset(off)
        self.calls = ()

    def run(self, script, values=None):
        return []

    def api_enabled(self, api):
        return api not in self.off and self.backend.has_api_projector(api)

    def api_entry(self, api):
        return REG.find(api) if self.api_enabled(api) else None

    def run_api(self, api, values=None):
        if not self.api_enabled(api):
            raise ApiNotEnabled(api, "管控接口 %s 本环境未开通" % api)
        given = dict(values or {})
        assert all(isinstance(v, str) for v in given.values()), "取值一律字符串承载:%r" % given
        try:
            data = run.run_api(self.backend, api, given, INSTANCE, REG)["data"]
        except api_entry.ApiEntryError as exc:
            raise ApiBadParams(api, "%s:%s" % (BAD_PARAMS_PREFIX, exc)) from None
        except ApiPlatformError as exc:
            text = exc.message()
            raise (api_call.classify(api, text) or api_call.platform_error(api, text)) from None
        self.calls = self.calls + ((api, given, data),)
        return data

    def sent(self, api):
        return [values for name, values, _ in self.calls if name == api]


def _text(at):
    return at.strftime(TEXT)


def _kwargs(name, done, local):
    """各函数的调用参数:时间窗是数据库时钟(场景此刻往前 N 小时);sql_id、指标名取自前面的结果。"""
    kw = {}
    if name in WINDOW_H:
        kw = {"start": _text(local(AT - WINDOW_H[name] * 3600)), "end": _text(local(AT))}
    if name == "metric_series":
        kw = {**kw, "metrics": list(METRICS)}
    if name in BY_SQL_ID:
        rows = done["slow_sql_list"].result.rows
        kw = {**kw, "sql_id": str(rows[0]["sql_id"]) if rows else ""}
    return kw


def _world_dir(tmp, key):
    path = tmp / key
    path.mkdir()
    doc = {"question_clock": QUESTION_CLOCK, **WORLDS[key]}
    (path / "world.yaml").write_text(yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8")
    return path


def db_clock_minutes(delta: float) -> int:
    return int(8 * 60 + delta // 60)


def _backend(path, delta):
    clk = run.FixedClock(ANCHOR, AT, delta)
    return ReplayBackend(WorldModel.load(path, BASE, ref=clk.local(0)), clk, latency=False)


@pytest.fixture(scope="module")
def backends(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("mgmt-e2e")
    dirs = {key: _world_dir(tmp, key) for key in WORLDS}
    return {(key, clock): _backend(dirs[key], delta) for key in WORLDS for clock, delta in CLOCKS.items()}


@pytest.fixture(scope="module", params=[(w, p, c) for c in CLOCKS for w in WORLDS for p in ("gaussdb", "tpops")],
                ids=lambda p: "%s-%s-%s" % p)
def session_run(request, backends):
    world, platform, clock = request.param
    backend = backends[(world, clock)]
    runner = ReplayRunner(backend, TPOPS_ONLY if platform == "tpops" else frozenset())
    s = mgmt.MgmtSession(runner, DATA_IP, db_clock=db_clock_minutes(CLOCKS[clock]), registry=REG)
    done = {}
    for name in ORDER:
        done[name] = Called(getattr(mgmt, name)(s, **_kwargs(name, done, backend.clock.local)), len(runner.calls))
    state = State(backend.model, INSTANCE, AT, "postgres", backend.clock.local)
    return world, platform, runner, done, state


# -- 时刻核对 ---------------------------------------------------------------------------

def _seconds(at):
    return int(round((at - EPOCH).total_seconds()))


def _raw_seconds(state, calls):
    """平台原始响应里所有像时刻的取值,按产品口径(真实时刻 + 库钟偏移)换成库钟(东八区显示钟点)的整秒。"""
    out = set()
    rt = RealTime.of_state(state)
    for _api, _values, data in calls:
        for key, value in check_api.leaves(data):
            t = check_api.scene_time(rt, key, value)
            if t is not None:
                out.add(_seconds(state.local(t)))
    return out


def _time_cells(rows):
    """行里键名像时间的格子:(列名, 值)。"""
    return [(k, v) for row in rows for k, v in row.items() if flatten.is_time_key(k)]


def _not_converted(key, value):
    """键名像时间、值却不是库钟文本:没换(毫秒数、ISO 串)。耗时(数值,如 db_time)与 UTC 查询日期(*_date)除外。"""
    if value is None or DB_TEXT.match(str(value)):
        return False
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return abs(value) >= 1e12
    return not (key.endswith("_date") and DATE_ONLY.match(str(value)))


def _time_problems(state, runner, called):
    known = _raw_seconds(state, runner.calls[:called.seen])
    now = _seconds(state.local(AT))
    problems = []
    for key, value in _time_cells(called.result.rows):
        if _not_converted(key, value):
            problems.append("%s=%r 没换成库钟" % (key, value))
        elif isinstance(value, str) and DB_TEXT.match(value):
            sec = _seconds(_dt.datetime.strptime(value, TEXT))
            if not any(sec + d in known for d in (-1, 0, 1)):
                problems.append("%s=%s 在平台原始响应里找不到同一时刻" % (key, value))
            if sec > now + CLOCK_SLACK_S:
                problems.append("%s=%s 晚于此刻" % (key, value))
    return problems


@pytest.mark.parametrize("key,value,bad", [
    ("first_alarm_time", 1765000000000, True), ("created_at", "2025-12-06T01:30:00Z", True),
    ("begin_time", "2025-12-06T09:30:00+0800", True), ("db_time", 360.06, False),
    ("query_date", "2025-12-06", False), ("time", "2025-12-06 09:30:00", False), ("ended_at", None, False)])
def test_not_converted_rule(key, value, bad):
    assert _not_converted(key, value) is bad


@pytest.mark.parametrize("clock", list(CLOCKS))
def test_time_check_catches_wrong_db_clock(backends, clock):
    """核对本身要能抓到错:库钟偏移给错(按 UTC 读),告警、备份的时刻都对不上平台原始响应。"""
    backend = backends[("rich", clock)]
    runner = ReplayRunner(backend)
    s = mgmt.MgmtSession(runner, DATA_IP, db_clock="+00:00", registry=REG)
    state = State(backend.model, INSTANCE, AT, "postgres", backend.clock.local)
    for name in ("alarms", "backups"):
        res = getattr(mgmt, name)(s, **_kwargs(name, {}, backend.clock.local))
        assert res.rows and _time_problems(state, runner, Called(res, len(runner.calls)))


# -- 逐函数核对 ---------------------------------------------------------------------------

def test_order_covers_all_high_level_functions():
    names = {n for n in mgmt.__all__ if n[0].islower() and n != "locate"}
    assert len(ORDER) == 24 and set(ORDER) == names


@pytest.mark.parametrize("name", ORDER)
def test_status_and_rows(session_run, name):
    world, platform, _runner, done, _state = session_run
    res = done[name].result
    expected = NO_DR.get(world)
    if expected and expected[0] == name:
        assert res.status == expected[1] and expected[2] in res.note, (res.status, res.note)
        return
    assert res.status == mgmt.OK, "%s/%s %s:%s %s" % (world, platform, name, res.status, res.note)
    if name not in NATURALLY_EMPTY[world]:
        assert res.rows, "%s/%s %s 没有行(%s)" % (world, platform, name, res.note)


@pytest.mark.parametrize("name", ORDER)
def test_times_are_db_clock(session_run, name):
    _world, _platform, runner, done, state = session_run
    assert _time_problems(state, runner, done[name]) == []


@pytest.mark.parametrize("name", ORDER)
def test_no_sensitive_or_forbidden(session_run, name):
    _world, _platform, _runner, done, _state = session_run
    res = done[name].result
    words = check_api.forbidden_words("")
    assert not [k for row in res.rows for k in row if api_entry.SENSITIVE_KEY.search(str(k))]
    assert api_entry.sensitive_keys(res.raw) == []
    assert not [v for row in res.rows for v in row.values() if isinstance(v, str) and words.search(v)]


def test_platform_choice_follows_preference(session_run):
    """G / T 同名接口:G 优先时用 GaussDB 管理面的,只开 TPOPS 时换成 TPOPS 的(适配层不报未开通)。"""
    _world, platform, _runner, done, _state = session_run
    used = {done[n].result.api for n in ("instance_info", "components", "backups", "restorable_window")}
    want = apis.T if platform == "tpops" else apis.G
    assert {apis.product(a) for a in used} == {want}


# -- 与世界事实对得上(挑几项不依赖适配层细节的) -------------------------------------------------

def test_instance_target_is_primary(session_run):
    _world, _platform, _runner, done, _state = session_run
    rows = done["instance_info"].result.rows
    target = [r for r in rows if r["is_target"]]
    assert len(rows) == 3 and len(target) == 1
    assert target[0]["node_ip"] == DATA_IP and target[0]["role"] == "primary"
    assert {ip.strip() for ip in rows[0]["private_ips"].split(",")} == {"10.0.0.9", "10.0.0.10", "10.0.0.11"}


def test_metric_series_has_every_node(session_run):
    _world, _platform, _runner, done, _state = session_run
    rows = done["metric_series"].result.rows
    assert {r["metric"] for r in rows} == set(METRICS)
    assert {r["node_role"] for r in rows} == {"primary", "standby"} and all(r["node_id"] for r in rows)


def test_rich_world_facts(session_run):
    world, _platform, _runner, done, _state = session_run
    if world != "rich":
        pytest.skip("只核加了告警、参数改动与容灾的世界")
    alarms = {r["alarm_name"]: r for r in done["alarms"].result.rows}
    assert alarms["连接数过高"]["active"] and not alarms["活跃会话数过高"]["active"]
    assert [r["parameter_name"] for r in done["param_history"].result.rows] == ["work_mem"]
    assert [r["name"] for r in done["param_diff"].result.rows] == ["maintenance_work_mem"]
    dr = done["dr_status"].result.rows[0]
    assert (dr["rpo_threshold"], dr["rto_threshold"]) == (60, 600)
    assert isinstance(dr["rpo"], int) and isinstance(dr["rto"], int)


def test_topsql_offset_is_first_page(session_run):
    """TopSql 的 offset 是页码,从 1 起(PLATFORM.md §3.5)。"""
    _world, _platform, runner, _done, _state = session_run
    assert {v.get("offset") for v in runner.sent(apis.T_TOPSQL)} == {"1"}


# -- PLATFORM.md §3.5 末尾那两处(原为 strict xfail,适配层已改) ------------------------------------------

def test_plan_bindings_offset_is_first_page(session_run):
    """计划绑定的 offset 是页序号,从 0 起(文档「起始页码,取值 ≥ 0」、请求示例 0);传 1 会跳过第一页。"""
    _world, _platform, runner, _done, _state = session_run
    assert {v.get("offset") for v in runner.sent(apis.G_PLAN_BINDINGS)} == {"0"}


def test_hosts_related_when_tpops(session_run):
    _world, platform, _runner, done, _state = session_run
    if platform != "tpops":
        pytest.skip("G 优先的情形见下一条")
    assert done["hosts"].result.rows and all(r["related"] for r in done["hosts"].result.rows)


def test_hosts_related_when_gaussdb_first(session_run):
    """GaussDB 实例列表的节点没有 hostname:按主机列表自带的 instance_id / node_id / ip.data_ip 对本实例。"""
    _world, platform, _runner, done, _state = session_run
    if platform != "gaussdb":
        pytest.skip("只看 G 优先的情形")
    assert done["hosts"].result.rows and all(r["related"] for r in done["hosts"].result.rows)


# -- 显示钟点 ≠ 真实时钟:平台时刻按库钟偏移换算后对上库内 ---------------------------------------------

def test_alarm_first_time_matches_the_world_in_db_clock(session_run):
    """告警首次时刻:平台给真实时刻,适配层按库钟偏移换成库钟,应正好是剧本写的 T-10m(库钟 = 显示钟点)。
    回放要是把显示钟点当成真实时刻,Δ ≠ 0 时这里会差 Δ(INS-03 冒烟:02:06:23 对 09:51:23)。"""
    world, _platform, _runner, done, state = session_run
    if world != "rich":
        pytest.skip("只核加了告警的世界")
    row = next(r for r in done["alarms"].result.rows if r["alarm_name"] == "连接数过高")
    assert row["first_alarm_time"] == state.local(-600.0).replace(microsecond=0).strftime(TEXT)      # T-10m


def test_metric_series_reaches_now_in_db_clock(session_run):
    """监控曲线:产品按真实时刻请求最近一小时,最后一个采样点换回库钟离此刻不超过一个采样步长。"""
    _world, _platform, _runner, done, state = session_run
    times = sorted(r["time"] for r in done["metric_series"].result.rows if r.get("time"))
    assert times
    last = _dt.datetime.strptime(times[-1], TEXT)
    gap = (state.local(AT).replace(microsecond=0) - last).total_seconds()
    assert 0 <= gap <= 60 + CLOCK_SLACK_S, (times[-1], state.local(AT))
