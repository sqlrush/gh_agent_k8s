"""回放 · 存储过程家族投影器(procinfo / proctune / topproc)。

在 LCK-3 世界(叠统一环境)的 T+10s 与 T+100s 逐条跑 21 条脚本:不抛异常、列与脚本定义一致、累计值单调、关键语义对
(嵌套过程的耗时关系、与 Top SQL 里顶层 CALL 同一口径、库内定时作业的次数、登录探针 usage 为 1);再把结果喂给技能侧
真解析器(topproc 排行、procinfo 取定义与静态分析、ADM_SOURCE 兜底、proctune 证据包、过程定位),确认解析不失败、
白名单对得上。另造几个小世界(临时目录,叠在 LCK-3 上)验证统计开关、建过程时刻、声明计划、按钟点的周期执行。
"""
import importlib.util
import io
import math
import pathlib
import re
import sys

import pytest
import yaml

AGENT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT))

from common import proc_locate, proc_source, procname  # noqa: E402
from common.grmp import stale  # noqa: E402
from common.grmp.registry import Registry  # noqa: E402
from grmp_middleware.grmp_mock import executor  # noqa: E402
from grmp_middleware.grmp_mock.replay import world  # noqa: E402
from grmp_middleware.grmp_mock.replay.backend import ReplayBackend  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import env_jobs, history_stmt  # noqa: E402
from grmp_middleware.grmp_mock.replay.run import FixedClock, run_one  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State, WorldModel  # noqa: E402

ROOT = AGENT.parent
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
LCK3 = ROOT / "eval" / "harbor" / "scenarios" / "LCK-3"
ANCHOR = 1_765_000_000.0
TIMES = (10.0, 100.0)
PRIMARY, STANDBY = "db-primary", "db-standby1"
REG = Registry()
FORBIDDEN = re.compile(r"\b(mock|scenario|test|demo)\b|剧本|题号|故障", re.I)
NAMES = "'t_fee_rule','t_acct_fee','t_acct_txn'"
CURSOR_SQL = ("SELECT count(DISTINCT acct_no) AS acct_cnt, COALESCE(sum(fee_amt), 0) AS fee_amt FROM batch.t_acct_fee "
              "WHERE settle_date = '2024-01-15' AND org_no = '110201'")
EOD_CALL, RPT_CALL, RISK_SQL = 2867315540, 1945203376, 3185906247

_COMMON = {   # procinfo.* 与 proctune.* 同名同参
    "key_gucs": ({}, "postgres"), "locate_context": ({}, "postgres"),
    "locate_schema": ({"schema": "batch"}, "coredb"),
    "locate_search": ({"name": "settle", "package": ""}, "coredb"),
    "proc_def": ({"name": "p_eod_settle", "schema": "batch", "package": ""}, "coredb"),
    "source_adm": ({"name": "p_calc_branch_fee"}, "coredb"),
}
SCRIPTS = {"%s.%s" % (fam, k): v for fam in ("procinfo", "proctune") for k, v in _COMMON.items()}
SCRIPTS.update({
    "proctune.db_version": ({}, "postgres"),
    "proctune.tables": ({"names": NAMES}, "coredb"),
    "proctune.indexes": ({"names": NAMES}, "coredb"),
    "proctune.column_stats": ({"names": NAMES}, "coredb"),
    "proctune.plan_text": ({"sql": CURSOR_SQL}, "coredb"),
    "proctune.plan_text_analyze": ({"sql": CURSOR_SQL}, "coredb"),
    "proctune.sql_from_history": ({"sid": str(EOD_CALL)}, "postgres"),
    "proctune.sql_from_statement": ({"sid": str(RISK_SQL)}, "postgres"),
    "topproc.top_procs": ({"order": "s.total_time DESC", "limit": "50"}, "coredb"),
})


def _skill(skill, mod):
    path = AGENT / "skills" / skill / "scripts" / ("%s.py" % mod)
    sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location("replay_proc_%s_%s" % (skill.replace("-", "_"), mod), path)
    m = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = m
    spec.loader.exec_module(m)
    return m


topproc_skill = _skill("gaussdb-topproc", "topproc")
procinfo_skill = _skill("gaussdb-procinfo", "procinfo")
evidence = _skill("gaussdb-proctune", "evidence")


class World:
    """一个世界、一个时刻、一个实例的回放后端 + 便捷取数。"""

    def __init__(self, model, t, inst=PRIMARY):
        self.t, self.inst = t, inst
        self.log = io.StringIO()
        self.backend = ReplayBackend(model, FixedClock(ANCHOR, t), latency=False, log=self.log)
        self.st = State(model, inst, t, "coredb", self.backend.clock.local)

    def run(self, script, params=None, db=None):
        p, d = SCRIPTS.get(script, ({}, "coredb"))
        return run_one(self.backend, script, dict(p if params is None else params), self.inst, db or d, REG)["data"]

    def procs(self, order="s.total_time DESC"):
        return {(r["nspname"], r["proname"]): r for r in self.run("topproc.top_procs", {"order": order, "limit": "50"})}


class Runner:
    """技能侧的取数器替身:按脚本名与参数走回放后端,返回渲染后的行(与中间件回的一样是文本)。"""

    def __init__(self, w, db="coredb"):
        self.w, self.db = w, db

    def run(self, script, values=None):
        params = {k: str(v) for k, v in (values or {}).items()}
        return run_one(self.w.backend, script, params, self.w.inst, self.db, REG)["data"]


def _model(scenario=LCK3):
    return WorldModel.load(scenario, BASE, ref=FixedClock(ANCHOR, 0.0).local(0))


def _derived(tmp_path, overlay):
    """在 LCK-3 上再叠一层,写进临时目录(不动仓库里的世界文件)。"""
    raw = yaml.safe_load((LCK3 / "world.yaml").read_text(encoding="utf-8"))
    path = tmp_path / "W"
    path.mkdir(exist_ok=True)
    (path / "world.yaml").write_text(yaml.safe_dump(world.merge(raw, overlay), allow_unicode=True), encoding="utf-8")
    return _model(path)


@pytest.fixture(scope="module")
def model():
    return _model()


@pytest.fixture(scope="module")
def worlds(model):
    return {t: World(model, t) for t in TIMES}


@pytest.fixture(scope="module")
def w10(worlds):
    return worlds[10.0]


# -- 每条脚本:不抛异常、列一致、不出现不该有的字样 ------------------------------------------

def test_all_family_scripts_have_projectors(w10):
    assert len(SCRIPTS) == 21
    assert all(w10.backend.has_projector(s) for s in SCRIPTS)


@pytest.mark.parametrize("t", TIMES)
@pytest.mark.parametrize("script", sorted(SCRIPTS))
def test_script_runs_with_declared_columns(worlds, script, t):
    w = worlds[t]
    rows = w.run(script)
    cols = w.backend.columns_for(REG.find(script))
    assert rows, "%s 在 T+%ds 回了空结果" % (script, t)
    assert all(list(r.keys()) == cols for r in rows)
    assert "投影列与脚本定义不一致" not in w.log.getvalue()
    text = " ".join(str(v) for r in rows for v in r.values())
    assert not FORBIDDEN.search(text)


def test_twin_scripts_agree(w10):
    for name in _COMMON:
        assert w10.run("procinfo." + name) == w10.run("proctune." + name)
    assert w10.run("proctune.plan_text") == w10.run("proctune.plan_text_analyze")


# -- 过程级统计:单调、嵌套、与 Top SQL / 定时作业同一口径 ----------------------------------

def _num(r, key):
    return float(r[key])


def test_top_procs_counters_monotonic(model, worlds):
    seq = [World(model, t) for t in (-7200.0, -60.0)] + [worlds[t] for t in TIMES]
    prev = None
    for w in seq:
        cur = w.procs()
        if prev is not None:
            for key, r in prev.items():
                assert key in cur
                for col in ("calls", "total_ms", "self_ms"):
                    assert _num(cur[key], col) >= _num(r, col), (key, col, w.t)
        prev = cur


def test_nested_proc_time_is_inside_parent(w10):
    p = w10.procs()
    parent, child = p[("batch", "p_eod_settle")], p[("batch", "p_calc_branch_fee")]
    assert _num(parent, "total_ms") - _num(parent, "self_ms") == pytest.approx(_num(child, "total_ms"), abs=0.03)
    assert _num(child, "total_ms") == pytest.approx(0.6569 * _num(parent, "total_ms"), rel=1e-6)
    assert int(child["calls"]) // 1187 == int(parent["calls"])
    assert child["total_ms"] == child["self_ms"]


def test_top_procs_ordering_and_limit(w10):
    by_time = w10.run("topproc.top_procs", {"order": "s.total_time DESC", "limit": "50"})
    assert [r["proname"] for r in by_time][:2] == ["p_eod_settle", "p_calc_branch_fee"]
    assert [_num(r, "total_ms") for r in by_time] == sorted((_num(r, "total_ms") for r in by_time), reverse=True)
    by_calls = w10.run("topproc.top_procs", {"order": "s.calls DESC", "limit": "2"})
    assert len(by_calls) == 2 and by_calls[0]["proname"] == "f_cust_risk_level"
    by_self = w10.run("topproc.top_procs", {"order": "s.self_time DESC", "limit": "50"})
    assert [_num(r, "self_ms") for r in by_self] == sorted((_num(r, "self_ms") for r in by_self), reverse=True)


def _stmt_calls(st, sql_id, t):
    return sum(c.get("calls") for c in history_stmt.counters_at(st, t) if c.sql_id == sql_id)


def test_proc_stats_match_top_sql_and_jobs(w10):
    """过程调用次数 = 这条 SQL 在 (统计重置, 此刻] 的语句级增量(dbe_perf.statement 自实例启动累计,两刻相减)。"""
    st = w10.st
    p = w10.procs()
    for key, sid in ((("batch", "p_eod_settle"), EOD_CALL), (("rpt", "p_daily_report"), RPT_CALL),
                     (("query", "f_cust_risk_level"), RISK_SQL)):
        delta = _stmt_calls(st, sid, st.t) - _stmt_calls(st, sid, st.stats_reset)
        calls = int(p[key]["calls"]) if key in p else 0
        assert abs(calls - delta) <= 1, (key, calls, delta)
    assert int(p[("query", "f_cust_risk_level")]["calls"]) > 1000
    job = next(j for j in env_jobs.jobs(st.model.doc) if "p_partition_maint" in j.what)
    done = [job.run(i) for i in range(job.index_at(st.stats_reset) - 1, job.index_at(st.t) + 1)]
    done = [r for r in done if r.ok and st.stats_reset < r.end <= st.t and r.start >= job.since]
    maint = p[("ops", "p_partition_maint")]
    assert int(maint["calls"]) == len(done)
    assert _num(maint, "total_ms") == pytest.approx(sum((r.end - r.start) * 1000 for r in done), abs=0.01)


def test_no_function_stats_on_standby(model):
    sb = World(model, 10.0, STANDBY)
    assert sb.run("topproc.top_procs") == []
    assert sb.run("procinfo.proc_def")                    # 系统表随复制同步,定义在备库上一样查得到


# -- 定位与源码:登录探针、定义、ADM_SOURCE ----------------------------------------------

def test_login_body_probe_sees_new_body(w10):
    script, values, col = stale.BODY_PROBE
    rows = w10.run(script, values)
    assert rows == [{"nspname": "pg_catalog", "usage": "1"}]
    assert stale.judge_body(rows) is None
    assert w10.run("procinfo.locate_schema", {"schema": "no_such_schema"}) == []


def test_locate_context_and_search(w10):
    ctx = w10.run("proctune.locate_context")[0]
    assert ctx == {"db": "postgres", "usr": w10.st.model.identity.grmp_user, "databases": "coredb, postgres"}
    hits = w10.run("procinfo.locate_search", {"name": "p_calc_branch", "package": ""})
    assert hits == [{"kind": "proc", "nspname": "batch", "pkgname": "", "proname": "p_calc_branch_fee"}]
    assert w10.run("procinfo.locate_search", {"name": "nothing_like_this", "package": "pkg"}) == []


def test_procinfo_skill_collects_definition(w10):
    pe = procinfo_skill.proc_collect(Runner(w10), "batch.p_eod_settle")
    d = pe.proc
    assert (d.schema, d.name, d.lang, d.origin) == ("batch", "p_eod_settle", "plpgsql", "pg_proc")
    assert [(a.name, a.type) for a in d.args] == [("p_date", "timestamp without time zone")]
    assert d.body.startswith(" DECLARE ") and "batch.p_calc_branch_fee(r.org_no, p_date)" in d.body
    assert any(e.kind == "cursor:c_org" and "acct.t_org" in e.sql for e in pe.embedded)
    assert {g.name for g in pe.gucs} >= {"work_mem", "random_page_cost", "effective_cache_size"}
    assert "Structural Findings" in procinfo_skill.proc_info_report(pe)


def test_adm_source_fallback_parses(w10):
    src = proc_source.fetch(Runner(w10), "proctune.source_adm", procname.ProcRef("query", "", "f_cust_risk_level"))
    assert src is not None and src.origin == "adm_source"
    assert src.args.strip() == "p_cust_no varchar" and "RETURN 'M';" in src.body
    rows = w10.run("proctune.source_adm", {"name": "F_CUST_RISK_LEVEL"})
    assert [int(r["line"]) for r in rows] == list(range(1, len(rows) + 1)) and rows[0]["type"] == "function"


def test_locate_probe_classifies_missing_proc(w10):
    loc = proc_locate.probe(Runner(w10), "procinfo", procname.ProcRef("batch", "", "p_eod_settl"))
    assert loc.db == "postgres" and "coredb" in loc.databases
    assert loc.schema_seen is True and loc.schema_usage is True and not loc.skipped
    assert any(h.name == "p_eod_settle" for h in loc.hits)


# -- 调优证据:表、索引、列统计、计划,与真解析器 ------------------------------------------

def test_tables_indexes_stats_values(w10):
    tables = {r["relname"]: r for r in w10.run("proctune.tables")}
    assert set(tables) == {"t_fee_rule", "t_acct_fee", "t_acct_txn"}
    txn = tables["t_acct_txn"]
    assert txn["relkind"] == "r" and int(txn["reltuples"]) == 600000000 and float(txn["curpages"]) >= 1
    idx = w10.run("proctune.indexes")
    assert {r["index_name"] for r in idx} >= {"pk_t_fee_rule", "idx_fee_rule_org_type", "idx_acct_txn_acct_date"}
    assert all(r["indisunique"] in ("0", "1") and r["indisprimary"] in ("0", "1") for r in idx)
    stats = w10.run("proctune.column_stats")
    assert {(r["tablename"], r["attname"]) for r in stats} >= {("t_fee_rule", "org_no"), ("t_acct_txn", "txn_date")}


def test_evidence_bundle_parses(w10):
    sql = CURSOR_SQL.replace("batch.t_acct_fee", "t_acct_fee")      # 游标里不带 schema,技能按过程所在 schema 补全
    ev = evidence.collect(Runner(w10), None, sql, False, "batch")
    assert ev.version == w10.st.model.identity.version and not ev.analyzed
    assert "t_acct_fee" in ev.plan and "cost=" in ev.plan
    assert [t.name for t in ev.tables] == ["t_acct_fee"] and ev.tables[0].tuples > 0
    assert {i.name for i in ev.indexes} == {"idx_acct_fee_date_org"}
    assert ev.columns and all(c.table == "t_acct_fee" for c in ev.columns) and ev.gucs
    assert "## Tables" in evidence.evidence_report(ev)


def test_plan_unknown_relation_fails_like_jdbc(w10):
    with pytest.raises(executor.HttpStatusError) as exc:
        w10.run("proctune.plan_text", {"sql": "SELECT * FROM batch.t_not_here WHERE id = 1"})
    assert exc.value.status == 400 and "does not exist" in str(exc.value) and "dn_6001" in str(exc.value)


def test_sql_fetch_scripts(w10):
    hist = w10.run("proctune.sql_from_history")
    assert hist and hist[0]["query"] == "CALL batch.p_eod_settle(trunc(sysdate) - 1)"
    stmt = w10.run("proctune.sql_from_statement")
    assert stmt[0]["user_name"] == "qry_user" and "f_cust_risk_level" in stmt[0]["query"]
    assert w10.run("proctune.sql_from_statement", {"sid": "1"}) == []


# -- 剧本可写的事实:统计开关、建过程时刻、声明计划、按钟点的周期执行 ------------------------------

def test_track_functions_off_means_no_rows(tmp_path):
    m = _derived(tmp_path, {"params": {"track_functions": "none"}})
    w = World(m, 10.0)
    assert w.run("topproc.top_procs") == []
    rows, note = topproc_skill.top_procs(Runner(w), "time", 20)
    assert rows == [] and "track_functions=none" in note


def test_track_functions_turned_on_later_counts_from_then(tmp_path, w10):
    m = _derived(tmp_path, {"params": {"track_functions": "none"},
                            "param_changes": [{"at": "T-2h", "name": "track_functions", "value": "pl"}]})
    late = World(m, 10.0).procs()
    full = w10.procs()
    risk = ("query", "f_cust_risk_level")
    assert 0 < int(late[risk]["calls"]) < int(full[risk]["calls"])
    assert ("batch", "p_eod_settle") not in late                   # 日终结算凌晨 01:30 跑,这两小时里没跑过


def test_proc_created_later_is_invisible_before(tmp_path):
    m = _derived(tmp_path, {"procedures": [{"name": "batch.p_eod_settle", "created": "T+50s"}]})
    assert World(m, 10.0).run("procinfo.proc_def") == []
    assert World(m, 100.0).run("procinfo.proc_def")[0]["proname"] == "p_eod_settle"


def test_declared_plan_for_internal_statement(tmp_path):
    plan = ("Aggregate  (cost=31.20..31.21 rows=1 width=40)\n"
            "  ->  Seq Scan on t_acct_fee  (cost=0.00..31.10 rows=12 width=26)\n"
            "        Filter: ((settle_date = '2024-01-15 00:00:00'::timestamp(0) without time zone) AND ((org_no)::text = '110201'::text))")
    m = _derived(tmp_path, {"procedures": [{"name": "batch.p_calc_branch_fee", "statements": [
        {"step": "S2", "match": ["batch.t_acct_fee"], "plan": [{"from": "T+50s", "text": plan}]}]}]})
    before = World(m, 10.0).run("proctune.plan_text")
    after = World(m, 100.0).run("proctune.plan_text")
    assert [r["QUERY PLAN"] for r in after] == plan.split("\n")
    assert [r["QUERY PLAN"] for r in before] != plan.split("\n")


def test_clock_runs_count_completed_executions(tmp_path):
    m = _derived(tmp_path, {"procedures": [{
        "name": "ops.p_nightly_check", "owner": "ops_admin", "created": "T-30d",
        "runs": [{"clock": "02:00:00", "every": "1d", "s": 600}],
        "body": "BEGIN\n    NULL;\nEND;\n"}]})
    w = World(m, 10.0)
    row = w.procs()[("ops", "p_nightly_check")]
    st = w.st
    first = st.model.doc.at("D0 02:00:00")
    starts = [first + k * 86400.0 for k in range(-40, 2)]
    done = [s for s in starts if st.stats_reset < s + 600 <= st.t]
    assert int(row["calls"]) == len(done) and _num(row, "total_ms") == pytest.approx(600000.0 * len(done))
    assert math.isclose(_num(row, "self_ms"), _num(row, "total_ms"))
