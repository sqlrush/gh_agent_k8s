"""白名单没对齐要一眼看到(v1.5.9)。

11-30、12-03 两次现场问题都是中间件没导白名单增量。12-03:health.unused_index 还是 11-25 之前的旧 SQL,M 兼容库上
布尔列 indisprimary 取回 [B@…,健康检查只报「布尔列转换错误」,要模型去猜「请导入最新增量」。
钉住:健康检查 / 登录(部署自检见 test_selfcheck_units)认出「没登记」与「还是旧版本」时,输出里写明哪条脚本、
属于哪份增量、最省事怎么对齐(scripts-align.sql 第一部分整段、第二部分只补没登记的);健康检查认出的按实例记下,
登录读得到;输出里不出现中间件端口与接口路径。
"""
from __future__ import annotations

import importlib.util
import json
import pathlib
import sys

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_HEALTH = _ROOT / "skills" / "gaussdb-health" / "scripts"
_LOGIN = _ROOT / "skills" / "gaussdb-login" / "scripts"

for _m in ("model", "thresholds", "util", "collectors", "report", "health", "aggregate", "render", "wal",
           "walslots", "running_sql", "counters", "window"):
    sys.modules.pop(_m, None)
sys.path.insert(0, str(_HEALTH))
sys.path.insert(0, str(_ROOT))

import health  # noqa: E402
from common import session  # noqa: E402
from common.config import Connection  # noqa: E402
from common.grmp import stale  # noqa: E402
from common.grmp.errors import QueryError  # noqa: E402
from common.grmp.registry import Registry  # noqa: E402

JAVA = "[B@276fe535"                              # 12-03 现场照片里的取值
IP = "10.0.0.9"
CONN = Connection(name="10-0-0-9-appdb", type="gaussdb", host="127.0.0.1", port=8769, database="appdb",
                  user="grmp", driver="grmp", data_ip=IP, app="api")


@pytest.fixture(autouse=True)
def _home(monkeypatch, tmp_path):
    monkeypatch.setenv("GSDB_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GSDB_KB_DIR", str(tmp_path / "no-kb"))
    monkeypatch.delenv("GSDB_REPORTS_DIR", raising=False)
    monkeypatch.delenv("GSDB_USER_ID", raising=False)


class _Client:
    def __init__(self, unregistered=()):
        self.unregistered = set(unregistered)

    def registered(self, name):
        return name not in self.unregistered


class _Runner:
    """中间件取数器替身:client 回答登记了没有;rows 按脚本给结果,没给的抛 QueryError(这一项查不了)。"""

    def __init__(self, rows=None, unregistered=()):
        self.client = _Client(unregistered)
        self.rows = rows or {}

    def run(self, name, values=None):
        if name in self.rows:
            return self.rows[name]
        raise QueryError("测试替身没有准备 %s" % name)


def _unused(primary=JAVA):
    return [{"idx_name": "app.ix_a", "idx_bytes": str(64 << 20), "idx_scan": "0", "indisprimary": primary,
             "indisunique": "0", "table_idx_scan": "0", "table_seq_scan": "3"}]


# ---------------------------------------------------------------- 认信号、属于哪份增量、怎么对齐

def test_java_object_columns_are_found_by_value():
    assert stale.java_columns([{"a": "1", "b": JAVA}, {"a": "[C@1f", "b": "x"}]) == ["b", "a"]
    assert stale.java_columns([{"a": "t", "b": "0"}]) == []


@pytest.mark.parametrize("finding,delta", [
    (stale.Finding("health.unused_index", stale.STALE), "scripts-delta-20261125.sql"),   # 最近一次更新它的那份
    (stale.Finding("health.wal_slots", stale.MISSING), "scripts-delta-20261018.sql"),     # 新增它的那份
    (stale.Finding("memanalyze.sql_sort_hash", stale.MISSING), "scripts-delta-20261201.sql"),
    (stale.Finding("no.such_script", stale.STALE), ""),
])
def test_each_script_is_tied_to_the_delta_that_carries_it(finding, delta):
    assert stale.delta_of(finding) == delta


def test_the_fix_is_the_align_sql_and_names_only_the_missing_ones():
    s = stale.Finding("health.unused_index", stale.STALE, "列 indisprimary 取回来是 %s" % JAVA)
    m = stale.Finding("health.wal_slots", stale.MISSING)
    assert "第一部分(按脚本名更新正文)整段执行;第二部分不用执行" in stale.fix([s])
    both = stale.fix([s, m])
    assert "scripts-align.sql" in both and "第二部分(补登记)只执行这 1 条:health.wal_slots" in both
    assert "不用按顺序导各份增量" in both


# ---------------------------------------------------------------- 取数器包一层

def test_guard_turns_a_java_value_into_a_named_stale_script():
    g = stale.Guard(_Runner(rows={"health.unused_index": _unused()}))
    with pytest.raises(stale.StaleScriptError) as e:
        g.run("health.unused_index")
    assert isinstance(e.value, QueryError), "各技能的降级逻辑照常接住"
    assert "health.unused_index" in str(e.value) and "白名单没对齐" in str(e.value)
    (f,) = g.found
    assert f.kind == stale.STALE and "indisprimary" in f.detail and JAVA in f.detail


def test_guard_names_a_missing_script_before_running_it():
    inner = _Runner(unregistered={"health.wal_slots"})
    g = stale.Guard(inner)
    with pytest.raises(stale.StaleScriptError):
        g.run("health.wal_slots")
    assert [f.kind for f in g.found] == [stale.MISSING]
    assert g.client is inner.client, "其余属性原样透传"


def test_guard_records_what_ran_fine():
    g = stale.Guard(_Runner(rows={"health.overview": [{"in_recovery": "0"}]}))
    assert g.run("health.overview") == [{"in_recovery": "0"}] and g.ok == {"health.overview"}


# ---------------------------------------------------------------- 健康检查:报告开头一节 + JSON + 记下来

def _health(monkeypatch, capsys, runner, include, fmt=()):
    monkeypatch.setattr(health.access, "for_conn", lambda *a, **k: runner)
    monkeypatch.setattr(health.common.config, "resolve", lambda name=None: CONN)
    rc = health.main(["-c", "x", "--include", include, *fmt])
    return rc, capsys.readouterr().out


OVERVIEW = [{"cache_hit_pct": "99.5", "numbackends": "10", "max_conn": "200", "in_recovery": "0",
             "oldest_xact_s": "0"}]


def test_the_12_03_case_puts_the_stale_script_at_the_top_of_the_health_report(monkeypatch, capsys):
    runner = _Runner(rows={"health.unused_index": _unused(), "health.overview": OVERVIEW})
    rc, out = _health(monkeypatch, capsys, runner, "overview,schema")
    head = out[:out.index("## 本次未采集到的维度")]
    assert "## 白名单没对齐" in head, "放在报告最前面,一眼看到"
    assert ("health.unused_index:中间件上还是旧版本 —— 列 indisprimary 取回来是 %s" % JAVA) in head
    assert "本版最近一次在 scripts-delta-20261125.sql 里更新它" in head
    assert "scripts-align.sql —— 第一部分(按脚本名更新正文)整段执行;第二部分不用执行" in head
    assert "布尔列取回来是" not in out, "不再只报「布尔列转换错误」让人去猜"
    assert "对象(1 项):脚本 health.unused_index 在中间件白名单里还是旧版本" in out
    for leak in ("8769", "127.0.0.1", "http", "/grmp/"):
        assert leak not in out, leak


def test_when_nothing_could_be_collected_the_whitelist_section_still_comes_first(monkeypatch, capsys):
    rc, out = _health(monkeypatch, capsys, _Runner(rows={"health.unused_index": _unused()}), "schema")
    assert out.index("总体状态：无法判断") < out.index("## 白名单没对齐") < out.index("## 无法查询的部分")


def test_the_json_carries_the_whitelist_items_for_the_dashboard(monkeypatch, capsys):
    rc, out = _health(monkeypatch, capsys, _Runner(rows={"health.unused_index": _unused()}), "schema",
                      ("--format", "json"))
    w = json.loads(out)["whitelist"]
    (item,) = w["items"]
    assert item["script"] == "health.unused_index" and item["kind"] == "stale"
    assert item["delta"] == "scripts-delta-20261125.sql" and "health.unused_index" in item["text"]
    assert "scripts-align.sql" in w["fix"]


def test_a_missing_script_is_named_with_the_delta_that_adds_it(monkeypatch, capsys):
    runner = _Runner(rows={"health.bgwriter": [{"checkpoints_timed": "10", "checkpoints_req": "0"}],
                           "health.archive_mode": [{"setting": "off"}]},
                     unregistered={"health.wal_slots"})
    rc, out = _health(monkeypatch, capsys, runner, "logs")
    assert "health.wal_slots:中间件白名单里没有登记(本版在 scripts-delta-20261018.sql 里新增)" in out
    assert "第二部分(补登记)只执行这 1 条:health.wal_slots" in out


def test_findings_are_remembered_per_instance_and_cleared_once_the_script_is_fine(monkeypatch, capsys):
    _health(monkeypatch, capsys, _Runner(rows={"health.unused_index": _unused()}), "schema")
    assert [f.script for f in stale.recall(IP)] == ["health.unused_index"]
    _health(monkeypatch, capsys, _Runner(rows={"health.unused_index": _unused(primary="0")}), "schema")
    assert stale.recall(IP) == [], "中间件导完增量、取数正常之后从记录里删掉"


def test_a_clean_run_has_no_whitelist_section(monkeypatch, capsys):
    rc, out = _health(monkeypatch, capsys, _Runner(rows={"health.unused_index": _unused(primary="0")}), "schema")
    assert "白名单没对齐" not in out


# ---------------------------------------------------------------- 登录:表格里一行提醒

def _login_mod():
    spec = importlib.util.spec_from_file_location("login_stale_under_test", _LOGIN / "login.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def login(monkeypatch, tmp_path):
    mod = _login_mod()
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.yaml").write_text(
        "connection_mode: api\napi_connection:\n  - host: 127.0.0.1\n    port: 8769\n"
        "    token_env: GRMP_AUTH_TOKEN\n", encoding="utf-8")
    monkeypatch.setenv("GRMP_AUTH_TOKEN", "test-token")
    monkeypatch.delenv(session.ENV_HANDLE, raising=False)
    session.use(None)
    monkeypatch.setattr(mod, "_verify", lambda conn: (True, "中间件应答正常"))
    monkeypatch.setattr(mod, "_probe_role", lambda conn: "主库（in_recovery=false）")
    monkeypatch.setattr(mod, "_check_database", lambda conn: mod.DbCheck("ok", conn.database, user="diag"))
    monkeypatch.setattr(mod.sessinfo, "probe_version", lambda conn: "openGauss 5.0.0 build a07d57c3")
    yield mod
    session.use(None)


def _login_row(out):
    return next((ln for ln in out.splitlines() if ln.startswith("| 白名单 |")), "")


def test_login_names_a_stale_script_found_by_an_earlier_health_check(login, monkeypatch, capsys):
    from selfcheck import used_names
    monkeypatch.setattr(login, "whitelist", lambda conn: sorted(used_names(Registry())))
    stale.remember(IP, [stale.Finding("health.unused_index", stale.STALE,
                                      "列 indisprimary 取回来是 %s" % JAVA, "2026-12-03 10:20")])
    assert login.main(["--ip", IP, "--database", "postgres"]) == 0
    row = _login_row(capsys.readouterr().out)
    assert row.startswith("| 白名单 | **没对齐**:2026-12-03 10:20 取数时发现:health.unused_index:中间件上还是旧版本")
    assert "scripts-delta-20261125.sql" in row and "scripts-align.sql" in row and "第二部分不用执行" in row
    assert "8769" not in row and "127.0.0.1" not in row


def test_login_names_missing_scripts_from_the_list_itself(login, monkeypatch, capsys):
    from selfcheck import used_names
    names = sorted(used_names(Registry()) - {"memanalyze.sql_sort_hash"})
    monkeypatch.setattr(login, "whitelist", lambda conn: names)
    login.main(["--ip", IP, "--database", "postgres"])
    row = _login_row(capsys.readouterr().out)
    assert "memanalyze.sql_sort_hash:中间件白名单里没有登记(本版在 scripts-delta-20261201.sql 里新增)" in row
    assert "第二部分(补登记)只执行这 1 条:memanalyze.sql_sort_hash" in row


def test_login_without_problems_has_no_whitelist_row(login, monkeypatch, capsys):
    from selfcheck import used_names
    monkeypatch.setattr(login, "whitelist", lambda conn: sorted(used_names(Registry())))
    login.main(["--ip", IP, "--database", "postgres"])
    assert _login_row(capsys.readouterr().out) == ""
