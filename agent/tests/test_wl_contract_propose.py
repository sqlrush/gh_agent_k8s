"""L1 协议契约(测试方案第 4 节)· 申请:C-12 申请预检(有 / 没有执行计划条目)、C-13 登记语句可导入、C-14 闭环。

协议 mock(回放后端,不连库,随机端口,结束按 PID 停)+ gaussdb-whitelist 命令行;登记语句用
grmp_register --import-dml 导进 mock 正在用的白名单库(mock 逐次读库,导入后下一次清单就有)。
"""
import pathlib
import subprocess
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import wl_contract_fixture as fx  # noqa: E402

# 白名单里没有、需要申请的三条(本组 mock 不引入 site_samples / adhoc_pack,所以不会被改道到已有条目)
PROPOSALS = [
    dict(sql="SELECT datname, confl_snapshot, confl_lock, confl_bufferpin FROM pg_stat_database_conflicts "
             "WHERE datname = '{{db_name}}'",
         need="备库查询被取消的冲突类型(快照冲突还是锁冲突)",
         purpose="看备库上各类恢复冲突被取消的查询次数", gap="现有技能只能看到回放延迟,看不到冲突按类型的计数",
         decides="confl_snapshot 远大于 confl_lock 时判为快照冲突为主,反之为锁冲突",
         impact="能确认取消的原因是快照冲突还是锁冲突,结论从可能升为确认",
         params=["db_name:String:库名:coredb"]),
    dict(sql="SELECT rolname, rolconnlimit, rolvaliduntil FROM pg_roles WHERE rolname = '{{role_name}}'",
         need="账号级连接数上限",
         purpose="看业务账号的连接数上限与有效期", gap="现有技能看不到账号属性里的连接数上限",
         decides="rolconnlimit 不为 -1 且等于报错时的连接数时,判为账号级上限所致",
         impact="能区分库级上限与账号级上限,确定该找谁调整",
         params=["role_name:String:账号名:rpt_user"]),
    dict(sql="SELECT time, type, result, username, client_conninfo FROM pg_query_audit('{{begin_time}}', '{{end_time}}') "
             "WHERE type = 'login_failed' LIMIT 500",
         need="时段内登录失败的账号与来源",
         purpose="看一段时间内登录失败的账号与客户端", gap="登录失败的连接没建起来,会话与语句里都看不到",
         decides="同一 username 与 client_conninfo 反复出现 login_failed 时,判为该客户端口令不对",
         impact="能确认失败来自哪个账号与哪台机器,而不是笼统地说有登录失败",
         params=["begin_time:DateTime:开始时间:2026-12-16 10:00:00", "end_time:DateTime:结束时间:2026-12-16 11:00:00"]),
]


def _propose(m, p, **env):
    args = ["propose", "--sql", p["sql"], "--purpose", p["purpose"], "--gap", p["gap"], "--decides", p["decides"],
            "--impact", p["impact"]]
    for x in p["params"]:
        args += ["--param", x]
    return m.wl(*args, **env)


@pytest.fixture(scope="module")
def mock(tmp_path_factory):
    m = fx.ContractMock(tmp_path_factory.mktemp("wlp"), tmp_path_factory.mktemp("wlp-cache"),
                        groups=("tripwires",)).start()
    yield m
    m.stop()


# ---------------------------------------------------------------- C-12

def test_c12_precheck_runs_when_a_plan_entry_exists(mock):
    code, out, raw, err = _propose(mock, PROPOSALS[0])
    assert code == 0, raw + err
    assert out["status"] == "new" and out["precheck"]["status"] in ("passed", "failed"), out["precheck"]
    assert "预检" in out["answer_block"] and out["script_name"].startswith("ext.")
    assert not [c for c in mock.calls() if c.get("tripwire")]


def test_c12_without_plan_entries_the_proposal_says_not_prechecked(tmp_path_factory):
    drops = ["explain.*", "sqltune.plan*", "proctune.plan*", "9009"]
    flags = [x for d in drops for x in ("--drop", d)]
    with fx.ContractMock(tmp_path_factory.mktemp("wlp-noplan"), tmp_path_factory.mktemp("wlp-noplan-cache"),
                         groups=("tripwires",), flags=flags) as m:
        code, out, raw, err = _propose(m, PROPOSALS[1])
        assert code == 0, raw + err
        assert out["precheck"]["status"] == "skipped" and "未预检" in out["answer_block"]
        assert m.calls() == []


# ---------------------------------------------------------------- C-13 / C-14

def _import(m, dml_file):
    return subprocess.run([sys.executable, "-m", "grmp_middleware.grmp_register", "--import-dml", str(dml_file),
                           "--db", str(m.store)], cwd=str(fx.AGENT), capture_output=True, text=True, timeout=120)


def test_c13_c14_dml_imports_and_closes_the_loop(mock, tmp_path):
    outs = []
    for p in PROPOSALS:
        code, out, raw, err = _propose(mock, p)
        assert code == 0 and out["status"] in ("new", "duplicate"), raw + err
        outs.append(out)
    dml = tmp_path / "proposals.sql"
    dml.write_text("\n".join(o["dml"] for o in outs) + "\n", encoding="utf-8")
    res = _import(mock, dml)
    assert res.returncode == 0, res.stderr + res.stdout
    for p, o in zip(PROPOSALS, outs):
        code, found, raw, err = mock.wl("search", "--need", p["need"], "--sql", p["sql"].replace("{{", "").replace("}}", ""),
                                        "--refresh", "--top", "5")
        assert code == 0, raw + err
        top = [c for c in found["candidates"] if c["name"] == o["script_name"]]
        assert top, "导入后检索不到 %s" % o["script_name"]
        assert top[0]["origin"] == "site" and top[0]["verdict"] == "direct"
        declared = [(x["name"], x["type"]) for x in top[0]["summary"]["params"] if x["name"] != "dbName"]
        assert declared == [(x["name"], x["type"]) for x in o["params"]]
    again = _import(mock, dml)
    assert again.returncode == 1 and "已存在" in again.stderr                      # 重复导入整批拒绝,一条不写
