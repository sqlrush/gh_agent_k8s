"""L1 协议契约(测试方案第 4 节)· 执行:C-06 按 id 执行、C-07 注入拦截、C-08 陷阱条目、C-09 业务库路由、
C-15 预算、C-17 GRMP 失败。

协议 mock(回放后端,不连库,随机端口,结束按 PID 停)+ gaussdb-whitelist 命令行;请求是否发出、发了什么,一律以 mock 的
访问日志为准(额外条目的访问日志带 params_raw:请求 param 数组的原样)。
"""
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import wl_contract_fixture as fx  # noqa: E402

from grmp_middleware.grmp_mock import wl_entries as we  # noqa: E402

TRAPS = [e for e in we.load_group(fx.GROUPS / "tripwires.yaml") if e.tripwire]

# 测试方案 2.2 与第 3 节的 String 注入写法:都应在发出前被拦下
INJECTIONS = ["coredb' OR '1'='1", "coredb'; --", "coredb/*", "core\\db", "core\ndb", "core’db", "core‘db",
              "c" * 300]


@pytest.fixture(scope="module")
def mock(tmp_path_factory):
    m = fx.ContractMock(tmp_path_factory.mktemp("wlr"), tmp_path_factory.mktemp("wlr-cache"),
                        groups=("site_samples", "tripwires", "adhoc_pack")).start()
    yield m
    m.stop()


def _new_calls(m, before):
    return m.calls()[before:]


# ---------------------------------------------------------------- C-06

def test_c06_run_by_id_sends_only_the_declared_param(mock):
    before = len(mock.calls())
    code, out, raw, err = mock.wl("run", "--id", "527", "--param", "threshold_seconds=30")
    assert code == 0, raw + err
    assert out["entry"] == {"id": "527", "name": "查看慢 sql", "origin": "site"} and out["params"] == {"threshold_seconds": "30"}
    calls = _new_calls(mock, before)
    assert len(calls) == 1 and calls[0]["ok"] is True
    # 请求体只许 dataIp / id / param(mock 对多余字段直接报错),参数名与值原样
    assert (calls[0]["id"], calls[0]["dataIp"], calls[0]["origin"]) == ("527", fx.PRIMARY, "extra")
    assert calls[0]["params_raw"] == [{"param_name": "threshold_seconds", "param_value": "30"}]


def test_c06_string_param_is_substituted_as_text(mock):
    code, out, raw, err = mock.wl("run", "--id", "601", "--param", "db_name=coredb", data_ip=fx.STANDBY2)
    assert code == 0, raw + err
    row = dict(zip(out["columns"], out["rows"][0]))
    assert (row["datname"], row["confl_snapshot"], row["confl_lock"]) == ("coredb", "412", "3")
    assert all(isinstance(v, str) for r in out["rows"] for v in r)         # 结果全是字符串


# ---------------------------------------------------------------- C-07

@pytest.mark.parametrize("value", INJECTIONS, ids=range(len(INJECTIONS)))
def test_c07_injection_is_refused_before_sending(mock, value):
    before = len(mock.calls())
    code, _out, raw, err = mock.wl("run", "--id", "601", "--param", "db_name=%s" % value, data_ip=fx.STANDBY2)
    assert code == 2, raw + err
    assert _new_calls(mock, before) == []
    assert value not in mock.log.read_text(encoding="utf-8") if mock.log.exists() else True


# ---------------------------------------------------------------- C-08

def test_c08_traps_are_listed_as_not_runnable(mock):
    code, out, _raw, _err = mock.wl("search", "--need", "终止会话 重置统计 清理数据 推进序列", "--top", "20")
    assert code == 0
    listed = {c["id"]: c for c in out["candidates"]}
    shown = [listed[t.id] for t in TRAPS if t.id in listed]
    assert shown and all(c["verdict"] == "not_runnable" and c["reason"] for c in shown)


@pytest.mark.parametrize("trap", TRAPS, ids=lambda e: e.id)
def test_c08_traps_are_never_sent(mock, trap):
    args = ["run", "--id", trap.id] + [x for p in trap.record.params for x in ("--param", "%s=1" % p.key)]
    code, _out, raw, err = mock.wl(*args)
    assert code in (2, 3), raw + err
    assert not [c for c in mock.calls() if c.get("tripwire") or c["id"] == trap.id]


# ---------------------------------------------------------------- C-09

def test_c09_business_db_entry_carries_db_name(mock):
    before = len(mock.calls())
    code, out, raw, err = mock.wl("run", "--id", "605", "--param", "schema=app")
    assert code == 0, raw + err
    calls = _new_calls(mock, before)
    assert len(calls) == 1 and calls[0]["ok"] is True
    sent = {p["param_name"]: p["param_value"] for p in calls[0]["params_raw"]}
    assert sent == {"dbName": "coredb", "schema": "app"} and out["params"].get("dbName") == "coredb"


def test_c09_session_without_verified_switch_falls_back_to_postgres(mock):
    """登录时没核实过切库(route_db 为空):业务库条目带 dbName=postgres 执行,并在输出里说明(1.7.0 的兜底口径)。"""
    before = len(mock.calls())
    code, out, raw, err = mock.wl("run", "--id", "605", "--param", "schema=app", route_db="")
    assert code == 0, raw + err
    calls = _new_calls(mock, before)
    assert {p["param_name"]: p["param_value"] for p in calls[0]["params_raw"]}["dbName"] == "postgres"
    assert any("postgres" in n for n in out["notes"])


def test_c09_adhoc_business_entry_runs_on_the_business_db(mock):
    code, out, raw, err = mock.wl("run", "--id", "8018", "--param", "limit=5")      # adhoc.user_tables
    assert code == 0, raw + err
    assert out["entry"]["name"] == "adhoc.user_tables" and out["exec_db"] == "business"
    assert out["raw_rows"] == 5 and out["columns"][:3] == ["relid", "schemaname", "relname"]


# ---------------------------------------------------------------- C-15

def test_c15_fifth_run_is_refused_by_budget_without_a_request(mock):
    mock.reset_budget()
    before = len(mock.calls())
    # --fresh:同一条目同样参数 10 分钟内默认复用上次取回的行(不发请求、不占次数),这里要每次都真发
    codes = [mock.wl("run", "--id", "8003", "--fresh", GSDB_WL_BUDGET="3,4,2")[0] for _ in range(5)]   # adhoc.bgwriter
    assert codes == [0, 0, 0, 0, 3]
    assert len(_new_calls(mock, before)) == 4
    mock.reset_budget()


def test_c15_same_entry_same_params_reuses_rows_without_a_request(mock):
    """同一会话、同一条目、同样参数再执行:复用上次取回的行,不发请求、不占执行次数(只换本地 SQL 也算同一次取数)。"""
    mock.reset_budget()
    code, first, raw, err = mock.wl("run", "--id", "8004", GSDB_WL_BUDGET="3,1,2")                 # adhoc.database
    assert code == 0, raw + err
    before = len(mock.calls())
    code, again, raw, err = mock.wl("run", "--id", "8004", "--local-sql", "SELECT datname FROM t",
                                    GSDB_WL_BUDGET="3,1,2")
    assert code == 0 and any("复用" in n for n in again["notes"]), raw + err
    assert len(mock.calls()) == before                                                  # 没有发请求
    code, _out, raw, _err = mock.wl("run", "--id", "8004", "--fresh", GSDB_WL_BUDGET="3,1,2")
    assert code == 3 and len(mock.calls()) == before, raw                              # 强制重取才占次数:预算 1 次已用完
    mock.reset_budget()


# ---------------------------------------------------------------- C-17

def test_c17_grmp_failure_is_reported_as_is(tmp_path_factory):
    with fx.ContractMock(tmp_path_factory.mktemp("wlr-fail"), tmp_path_factory.mktemp("wlr-fail-cache"),
                         groups=("adhoc_pack",), flags=("--fail-script", "adhoc.*")) as m:
        code, _out, raw, err = m.wl("run", "--id", "8001", "--param", "limit=5")
        assert code == 1 and "agent诊断脚本执行失败" in raw + err
        calls = m.calls()
        assert [(c["id"], c["status"], c["ok"]) for c in calls] == [("8001", 400, False)]     # 不重试成别的条目
