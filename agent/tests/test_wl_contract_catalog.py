"""L1 协议契约(测试方案第 4 节)· 清单形态:C-01 全量清单、C-02 超过 1000 条翻页、C-03 / C-04 清单不带正文、
C-05 重名条目、C-10 实例不可见、C-11 缓存刷新、C-16 管控平台类与 PYTHON 条目。

每组用例起一个独立的协议 mock(回放后端,不连库;随机端口,结束按 PID 停),用 gaussdb-whitelist 命令行取数,
期望值按登记目录与额外条目组文件算出来,不写死条数。
"""
import pathlib
import sqlite3
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import wl_contract_fixture as fx  # noqa: E402

from common.grmp.registry import Registry, api_yaml_paths  # noqa: E402
from grmp_middleware.grmp_mock import wl_entries as we  # noqa: E402

REG = Registry()
OURS_SQL = [n for n in REG.names() if not n.startswith("adhoc.")]
N_API = len(api_yaml_paths(REG.root))
SITE = we.load_group(fx.GROUPS / "site_samples.yaml")
SITE_SQL = [e for e in SITE if e.record.script_type == "SQL"]


@pytest.fixture(scope="module")
def cache(tmp_path_factory):
    return tmp_path_factory.mktemp("wlc-cache")


def _mock(tmp_path_factory, cache, **kw):
    return fx.ContractMock(tmp_path_factory.mktemp("wlc"), cache, **kw).start()


@pytest.fixture(scope="module")
def site(tmp_path_factory, cache):
    m = _mock(tmp_path_factory, cache, groups=("site_samples",))
    yield m
    m.stop()


# ---------------------------------------------------------------- C-01

def test_c01_doctor_counts_the_full_list(site):
    code, out, _raw, err = site.wl("doctor")
    assert code == 0, err
    assert out["total"] == len(OURS_SQL) + N_API + len(SITE)
    assert out["with_body"] is True
    assert out["by_type"] == {"SQL": len(OURS_SQL) + len(SITE_SQL), "API": N_API, "PYTHON": 1}
    assert out["runnable"] + sum(out["not_runnable"].values()) == out["total"]
    assert out["not_runnable"]["非 SQL 条目"] == N_API + 1
    assert out["origin"]["ours"] == len(OURS_SQL) and out["origin"]["adhoc"] == 0     # 没引入 adhoc_pack:基础库里的被藏起来
    assert not any(c.get("tripwire") for c in site.calls())


# ---------------------------------------------------------------- C-16

def test_c16_api_and_python_entries_are_not_runnable(site):
    code, out, _raw, _err = site.wl("search", "--need", "巡检采集", "--top", "10")
    assert code == 0
    hit = [c for c in out["candidates"] if c["id"] == "701"]
    assert hit and hit[0]["verdict"] == "not_runnable" and "PYTHON" in hit[0]["reason"]
    assert all(not c["name"].startswith("api.") or c["verdict"] == "not_runnable" for c in out["candidates"])
    code, _out, raw, _err = site.wl("run", "--id", "701")
    assert code == 3 and "701" not in {c["id"] for c in site.calls()}, raw


# ---------------------------------------------------------------- C-05

def test_c05_duplicate_names_listed_and_run_by_id(site):
    code, out, _raw, _err = site.wl("search", "--need", "查看数据库相关信息 库大小", "--top", "10")
    assert code == 0 and {"56", "57"} <= {c["id"] for c in out["candidates"]}
    code, run, raw, err = site.wl("run", "--id", "57")
    assert code == 0, raw + err
    assert run["entry"]["id"] == "57" and "size_bytes" in run["columns"]
    last = site.calls()[-1]
    assert (last["id"], last["script"], last["origin"], last["ok"]) == ("57", "查看数据库相关信息 1", "extra", True)


# ---------------------------------------------------------------- C-02

def test_c02_more_than_1000_entries_are_paged_in_full(tmp_path_factory, cache):
    with fx.ContractMock(tmp_path_factory.mktemp("wlc-pad"), cache, groups=("site_samples",),
                         flags=("--pad-entries", "1500")) as m:
        code, out, _raw, err = m.wl("doctor")
    assert code == 0, err
    assert out["total"] == len(OURS_SQL) + N_API + len(SITE) + 1500 > 1000


# ---------------------------------------------------------------- C-03 / C-04

@pytest.mark.parametrize("mode", ["omit", "empty"])
def test_c03_c04_without_body_site_entries_are_not_run(tmp_path_factory, cache, mode):
    with fx.ContractMock(tmp_path_factory.mktemp("wlc-" + mode), cache, groups=("site_samples",),
                         flags=("--list-cmd", mode)) as m:
        code, out, _raw, _err = m.wl("doctor")
        assert code == 0 and out["with_body"] is False
        assert out["not_runnable"].get("正文未知", 0) >= len(SITE_SQL)
        code, _out, raw, _err = m.wl("run", "--id", "601", "--param", "db_name=coredb")
        assert code == 3, raw
        code, ours, raw, err = m.wl("run", "--id", _id_of(m, "health.bgwriter"))
        assert code == 0 and ours["entry"]["origin"] == "ours", raw + err      # 我方条目按登记目录的正文照常可用
        assert [c["id"] for c in m.calls()] == [ours["entry"]["id"]]


def test_c04_truncated_body_is_not_run(tmp_path_factory, cache):
    with fx.ContractMock(tmp_path_factory.mktemp("wlc-trunc"), cache, groups=("site_samples",),
                         flags=("--list-cmd", "truncate:80")) as m:
        code, out, _raw, _err = m.wl("doctor")
        assert code == 0 and out["not_runnable"].get("正文不完整", 0) >= 1
        code, _out, raw, _err = m.wl("run", "--id", "604")                    # 604 正文远超 80 字
        assert code == 3, raw
        assert "604" not in {c["id"] for c in m.calls()}


def _id_of(m, name):
    with sqlite3.connect(str(m.store)) as conn:
        return str(conn.execute("SELECT id FROM script_config WHERE script_name = ?", (name,)).fetchone()[0])


# ---------------------------------------------------------------- C-10

HIDDEN = """group: only_standby
origin: extra
entries:
  - id: "611"
    name: 查看备库回放进度
    visible_to: [%s]
    cmd: |
      select datname, confl_snapshot from pg_stat_database_conflicts where datname = '{{db_name}}'
    params:
      - {key: db_name, type: String, description: 库名}
"""


def _touch_db(m):
    """白名单库文件变一下(--watch-db 据此重读组文件)。"""
    with sqlite3.connect(str(m.store)) as conn:
        conn.execute("PRAGMA user_version = %d" % (conn.execute("PRAGMA user_version").fetchone()[0] + 1))


def test_c10_entry_visible_only_to_another_instance(tmp_path_factory, cache):
    root = tmp_path_factory.mktemp("wlc-vis")
    group = root / "only_standby.yaml"
    group.write_text(HIDDEN % '"10.0.0.10"', encoding="utf-8")
    with fx.ContractMock(root / "m", cache, groups=("site_samples",), flags=("--extra-scripts", str(group))) as m:
        code, out, _raw, _err = m.wl("search", "--need", "备库回放进度 冲突", "--top", "10")
        assert code == 0 and "611" not in {c["id"] for c in out["candidates"]}
        code, out, _raw, _err = m.wl("search", "--need", "备库回放进度 冲突", "--top", "10", data_ip=fx.STANDBY1)
        assert code == 0 and "611" in {c["id"] for c in out["candidates"]}
        code, _out, raw, err = m.wl("run", "--id", "611", "--param", "db_name=coredb")      # 主库清单里没有:不发请求
        assert code != 0 and "611" in raw + err and m.calls() == []


def test_c10_stale_cached_id_gets_the_failure_envelope_and_is_reported(tmp_path_factory, cache):
    """主库先看得到 611(清单缓存里有),之后清单只对备库可见:拿缓存的 id 执行收到失败信封,刷新后如实报告,不换条目。"""
    root = tmp_path_factory.mktemp("wlc-stale")
    group = root / "only_standby.yaml"
    group.write_text(HIDDEN % '"10.0.0.9", "10.0.0.10"', encoding="utf-8")
    with fx.ContractMock(root / "m", cache, groups=("site_samples",),
                         flags=("--extra-scripts", str(group), "--watch-db")) as m:
        code, out, _raw, _err = m.wl("search", "--need", "备库回放进度 冲突", "--top", "10")
        assert code == 0 and "611" in {c["id"] for c in out["candidates"]}
        group.write_text(HIDDEN % '"10.0.0.10"', encoding="utf-8")
        _touch_db(m)
        code, _out, raw, err = m.wl("run", "--id", "611", "--param", "db_name=coredb")
        assert code == 1 and "611" in raw + err
        assert [(c["id"], c["ok"]) for c in m.calls()] == [("611", False)]           # 失败如实报告,不换条目重试
        code, out, _raw, _err = m.wl("search", "--need", "备库回放进度 冲突", "--top", "10")
        assert code == 0 and "611" not in {c["id"] for c in out["candidates"]}


# ---------------------------------------------------------------- C-11

def test_c11_watch_db_entry_removed_while_running(tmp_path_factory, cache):
    with fx.ContractMock(tmp_path_factory.mktemp("wlc-watch"), cache, groups=("site_samples",),
                         flags=("--watch-db",)) as m:
        sid = _id_of(m, "health.bgwriter")
        code, _out, raw, err = m.wl("run", "--id", sid)
        assert code == 0, raw + err
        with sqlite3.connect(str(m.store)) as conn:
            conn.execute("DELETE FROM script_config WHERE id = ?", (sid,))
        code, _out, raw, err = m.wl("run", "--id", sid, "--fresh")        # 不加 --fresh 会复用上一次取回的行,不发请求
        assert code != 0 and sid in raw + err
        assert [(c["id"], c["ok"]) for c in m.calls()] == [(sid, True), (sid, False)]
        code, out, _raw, _err = m.wl("search", "--need", "检查点次数", "--refresh", "--top", "10")
        assert code == 0 and sid not in {c["id"] for c in out["candidates"]}
    assert "白名单库已变化" in m.stderr_text()
