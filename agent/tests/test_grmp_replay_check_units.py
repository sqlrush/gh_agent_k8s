"""回放 · 一致性检查工具(replay/check.py)与它的参数构造(replay/check_params.py)。"""
import pathlib
import sys

import pytest

AGENT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT))

from grmp_middleware.grmp_mock.replay import check, check_params  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State  # noqa: E402

ROOT = AGENT.parent
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
LCK3 = ROOT / "eval" / "harbor" / "scenarios" / "LCK-3"
A_PID, B_PID = "140213876543232", "140213901234567"
SCRIPTS = ("health.*", "lockwait.*", "env.fingerprint", "sqltune.version")


@pytest.fixture(scope="module")
def checker():
    return check.Checker(LCK3, BASE, SCRIPTS, ["db-primary", "db-standby1"])


def test_lck3_core_scripts_have_no_findings(checker):
    out = checker.run(("T", "T+90s"))
    assert out.runs == 2 * 2 * len(checker.scripts)
    assert [f.line() for f in out.findings] == []


def test_facts_point_at_real_sessions_and_snapshots(checker):
    m = checker.model
    st = State(m, "db-primary", 10.0, m.catalog.default_db, checker.backend.clock.local)
    fx = check_params.facts(st)
    assert fx["pid_holder"] == A_PID                               # 阻塞链的根是 A,不是 B
    assert int(fx["pid_waiter"]) in {r.pid for r in st.locks.waiting()}
    assert fx["snap_e"] == str(st.snapshots()[-1].id)
    assert int(fx["snap_b"]) == int(fx["snap_e"]) - 1
    p = check_params.params_for("lockwait.root_clues", ["pid", "limit"], fx)
    assert p == {"pid": A_PID, "limit": "50"}
    assert check_params.params_for("diag.table_impact", ["names"], fx)["names"].count("'") == 0


def test_future_timestamp_and_counter_drop_are_reported(checker, monkeypatch):
    proj = dict(checker.backend._projectors)                       # noqa: SLF001
    proj["health.xlog_position"] = lambda st, params: [{"lsn": "0/10", "at": st.local(st.t + 3600)}]
    monkeypatch.setattr(checker.backend, "_projectors", proj)
    c = check.Checker.__new__(check.Checker)
    c.__dict__.update(checker.__dict__, scripts=["health.xlog_position"], instances=["db-primary"], out=check.Outcome())
    out = c.run(("T",))
    assert [f.kind for f in out.findings] == ["时间"]

    c._monotonic("db-primary", [("T", {"health.live_counters": [{"item": "xact_commit", "value": "10"}]}),
                                ("T+90s", {"health.live_counters": [{"item": "xact_commit", "value": "9"}]})])
    assert c.out.findings[-1].kind == "单调"


def test_parameterized_sql_gets_sample_literals(checker):
    m = checker.model
    st = State(m, "db-primary", 10.0, m.catalog.default_db, checker.backend.clock.local)
    from grmp_middleware.grmp_mock.replay.model import sqlplan_sqltext as sqltext
    texts = [s.text for s in st.sqls if s.kind == "select" and s.text and sqltext.placeholders(s.text)]
    assert texts
    for text in texts[:20]:
        filled = check_params._with_literals(st, text)                 # noqa: SLF001
        assert not sqltext.placeholders(filled), filled
        assert sqltext.normalize(filled) == sqltext.normalize(text)    # 计划家族按归一文本能对回世界里的 SQL
    assert check_params._literal("numeric(18,2)") == "1" and check_params._literal("date") == "'2026-01-01'"  # noqa: SLF001
    assert check_params._literal("varchar(32)") == "'X1'"              # noqa: SLF001


def test_waiter_inside_a_procedure_is_not_held_to_holder_xact_age(checker):
    """过程里的语句等锁时 query 是顶层 CALL,waiter_wait_s(按 query_start 算)是整条 CALL 的时长,不和持有者的事务年龄比。"""
    m = checker.model
    st = State(m, "db-primary", 10.0, m.catalog.default_db, checker.backend.clock.local)
    c = check.Checker.__new__(check.Checker)
    c.__dict__.update(checker.__dict__, out=check.Outcome())
    pair = {"waiter_pid": "1", "waiter_sessionid": "1", "waiter_wait_s": "2399.7", "holder_xact_age_s": "0.9"}
    chain = [{"sessionid": "1", "block_sessionid": "2"}]
    c._locks(st, "T", {"lockwait.pairs": [dict(pair, waiter_query="CALL trade.p_x('2026-12-08')")],  # noqa: SLF001
                       "lockwait.chain": chain})
    assert c.out.findings == []
    c._locks(st, "T", {"lockwait.pairs": [dict(pair, waiter_query="UPDATE t SET a = 1")], "lockwait.chain": chain})  # noqa: SLF001
    assert [f.kind for f in c.out.findings] == ["锁"]
