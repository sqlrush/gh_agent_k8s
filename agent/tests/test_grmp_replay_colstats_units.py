"""回放 · 列统计覆盖(tables[].column_stats):相对写法 span_days 与覆盖写法的校验。

span_days:时间列的直方图以最近一次收集统计的时刻为终点往前推 N 天,随锚点移动(不写字面日期,不漂移);
校验:写错键名、类型不对、列不存在,载入世界(编目录)时就报 WorldError,并列出合法的键。
另跑一遍仓库里现有的全部剧本,确认新校验不拦它们。
"""
import datetime as dt
import io
import pathlib
import sys

import pytest
import yaml

AGENT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT))

from common.grmp.registry import Registry  # noqa: E402
from grmp_middleware.grmp_mock.replay import world  # noqa: E402
from grmp_middleware.grmp_mock.replay.backend import ReplayBackend  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import catalog  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import proc_colstats as pc  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import sqlplan_colstats as cs  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import sqlplan_quals as quals  # noqa: E402
from grmp_middleware.grmp_mock.replay.run import FixedClock, run_one  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State, WorldModel  # noqa: E402
from grmp_middleware.grmp_mock.replay.world import WorldError  # noqa: E402

ROOT = AGENT.parent
SCENARIOS = ROOT / "eval" / "harbor" / "scenarios"
BASE = SCENARIOS / "_base"
CHG1 = SCENARIOS / "CHG-1"
ANCHOR = 1_765_000_000.0
THREE_DAYS = 3 * 86400.0
REG = Registry()
COLUMNS = [["txn_id", "bigint"], ["acct_no", "varchar(32)"], ["txn_date", "date"], ["txn_time", "timestamp"],
           ["txn_type", "varchar(8)"], ["amount", "numeric(18,2)"]]
ANALYZED_LOCAL = dt.datetime(2026, 12, 9, 2, 6, 48)
ANALYZED_AT = -6 * 3600.0
ROWS = 600_000_000.0


# -- 小工具 ------------------------------------------------------------------------------

def _table(column_stats):
    raw = {"question_clock": "09:00:00", "instances": [{"name": "db-primary", "data_ip": "10.0.0.9"}],
           "databases": [{"name": "coredb", "compat": "A"}], "business_db": "coredb",
           "tables": [{"name": "acct.t_txn", "rows": int(ROWS), "columns": COLUMNS, "column_stats": column_stats}]}
    return catalog.build(world.compile_doc(raw)).require_table("acct.t_txn")


def _stats(column_stats, local=ANALYZED_LOCAL, at=ANALYZED_AT):
    return {s.attname: s for s in pc.column_stats(_table(column_stats), ROWS, at, local, "A")}


def _bounds(stat):
    return cs.parse_array(stat.histogram_bounds)


def _day(text):
    return dt.date.fromisoformat(text[:10])


def _chg1_world(tmp_path, anchor, overlay_stats):
    """CHG-1 上给 t_acct_txn 再叠一层列统计,按给定锚点载入;返回 (模型, 后端, 收集时刻的本地日期)。"""
    raw = yaml.safe_load((CHG1 / "world.yaml").read_text(encoding="utf-8"))
    overlay = {"tables": [{"name": "acct.t_acct_txn", "column_stats": overlay_stats}]}
    path = tmp_path / ("W%d" % int(anchor))
    path.mkdir(exist_ok=True)
    (path / "world.yaml").write_text(yaml.safe_dump(world.merge(raw, overlay), allow_unicode=True), encoding="utf-8")
    clock = FixedClock(anchor, 10.0)
    model = WorldModel.load(path, BASE, ref=clock.local(0))
    backend = ReplayBackend(model, clock, latency=False, log=io.StringIO())
    analyzed = model.doc.at(model.catalog.require_table("acct.t_acct_txn").stats["last_analyze"])
    return model, backend, clock.local(analyzed).date()


def _column_rows(backend):
    rows = run_one(backend, "sqltune.column_stats", {"names": "'t_acct_txn'"}, "db-primary", "coredb", REG)["data"]
    return {r["attname"]: r for r in rows}


# -- span_days:边界数、首尾日期、分布 -----------------------------------------------------------

def test_span_days_date_bounds_count_and_ends():
    s = _stats({"txn_date": {"span_days": 200, "correlation": 0.99}})["txn_date"]
    b = _bounds(s)
    assert len(b) == pc.HIST_BOUNDS == 101
    assert b[0] == "2026-05-23 00:00:00" and b[-1] == "2026-12-09 00:00:00"      # 收集那天往前 200 天 → 收集那天
    assert {(_day(y) - _day(x)).days for x, y in zip(b, b[1:])} == {2}            # 均匀:每 2 天一个边界
    assert s.n_distinct == 200.0 and s.correlation == 0.99                        # date 列 n_distinct 默认取天数


def test_span_days_short_span_one_bound_per_day():
    b = _bounds(_stats({"txn_date": {"span_days": 30}})["txn_date"])
    assert len(b) == 31 and _day(b[0]) == dt.date(2026, 11, 9) and _day(b[-1]) == dt.date(2026, 12, 9)


def test_span_days_explicit_n_distinct_wins():
    s = _stats({"txn_date": {"span_days": 200, "n_distinct": 180}})["txn_date"]
    assert s.n_distinct == 180.0 and len(_bounds(s)) == 101


def test_span_days_timestamp_column():
    plain = _stats({})["txn_time"]
    s = _stats({"txn_time": {"span_days": 10}})["txn_time"]
    b = _bounds(s)
    assert len(b) == 101 and list(b) == sorted(b)
    assert _day(b[0]) == dt.date(2026, 11, 29) and _day(b[-1]) == dt.date(2026, 12, 9)
    assert s.n_distinct == plain.n_distinct < 0                                   # 时间戳仍按比例写 n_distinct


def test_span_days_moves_with_analyze_moment_only():
    a = _stats({"txn_date": {"span_days": 200}})["txn_date"]
    b = _stats({"txn_date": {"span_days": 200}}, local=ANALYZED_LOCAL + dt.timedelta(days=3))["txn_date"]
    assert [(_day(y) - _day(x)).days for x, y in zip(_bounds(a), _bounds(b))] == [3] * 101
    assert (a.n_distinct, a.correlation, a.null_frac) == (b.n_distinct, b.correlation, b.null_frac)


def test_without_span_days_generator_unchanged():
    """不写 span_days 时照旧:跨度 400–820 天、date 列 n_distinct 等于跨度。"""
    s = _stats({})["txn_date"]
    b = _bounds(s)
    assert len(b) == 101 and 400 <= s.n_distinct <= 820
    assert (_day(b[-1]) - _day(b[0])).days == int(s.n_distinct) and _day(b[-1]) == ANALYZED_LOCAL.date()


def test_span_days_coexists_with_literal_overrides():
    s = _stats({"txn_date": {"span_days": 200},
                "amount": {"histogram_bounds": "{0.01,10.00,100.00,1000.00}"},
                "txn_type": {"n_distinct": 2, "most_common_vals": "{TRFO,TRFI}", "most_common_freqs": "{.6,.4}"}})
    assert len(_bounds(s["txn_date"])) == 101
    assert s["amount"].histogram_bounds == "{0.01,10.00,100.00,1000.00}"
    assert s["txn_type"].most_common_vals == "{TRFO,TRFI}" and s["txn_type"].n_distinct == 2.0


# -- 端到端:CHG-1 世界、两个锚点、脚本输出与优化器 ----------------------------------------------

def test_span_days_follows_anchor_end_to_end(tmp_path):
    spec = {"txn_date": {"span_days": 200, "n_distinct": 200, "correlation": 0.99}}
    ends, firsts = [], []
    for anchor in (ANCHOR, ANCHOR + THREE_DAYS):
        _, backend, analyzed_day = _chg1_world(tmp_path, anchor, spec)
        rows = _column_rows(backend)
        b = cs.parse_array(rows["txn_date"]["histogram_bounds"])
        assert len(b) == 101 and _day(b[-1]) == analyzed_day and _day(b[0]) == analyzed_day - dt.timedelta(days=200)
        assert float(rows["txn_date"]["n_distinct"]) == 200 and float(rows["txn_date"]["correlation"]) == 0.99
        assert rows["txn_type"]["most_common_vals"].startswith("{TRF_OUT,")   # 本题原有的字面覆盖照旧
        ends.append(_day(b[-1]))
        firsts.append(_day(b[0]))
    assert (ends[1] - ends[0]).days == 3 and (firsts[1] - firsts[0]).days == 3


def test_planner_reads_span_days_histogram(tmp_path):
    model, backend, analyzed_day = _chg1_world(tmp_path, ANCHOR, {"txn_date": {"span_days": 200}})
    st = State(model, "db-primary", 10.0, "coredb", backend.clock.local)
    table = model.catalog.require_table("acct.t_acct_txn")
    stat = cs.column_stat(st, table, "txn_date", 10.0)
    assert len(stat.histogram) == 101
    since = (analyzed_day - dt.timedelta(days=6)).isoformat()
    week = quals.qual_sel(stat, "date", ROWS, quals.Qual("", "txn_date", ">=", "'%s'" % since))
    assert week == pytest.approx(6 / 200, abs=1e-9)                               # 近 7 天(收集之后的不在统计里)
    old = quals.qual_sel(stat, "date", ROWS, quals.Qual("", "txn_date", ">=", "'2024-01-01'"))
    assert old == 1.0


# -- 校验:写错就在载入时报错 ------------------------------------------------------------------

def _refused(column_stats):
    with pytest.raises(WorldError) as exc:
        _table(column_stats)
    return str(exc.value)


def test_unknown_key_refused_with_legal_keys_and_hint():
    msg = _refused({"txn_date": {"n_distint": 200}})
    assert "acct.t_txn" in msg and "txn_date" in msg and "n_distint" in msg
    assert "n_distinct" in msg and "span_days" in msg and "histogram_bounds" in msg


@pytest.mark.parametrize("key,value", [
    ("n_distinct", "200"), ("n_distinct", 0), ("n_distinct", -1.5), ("n_distinct", True), ("n_distinct", None),
    ("null_frac", 1.5), ("null_frac", -0.1), ("null_frac", "0.02"),
    ("correlation", 2), ("correlation", "0.99"),
    ("avg_width", 12.5), ("avg_width", 0), ("avg_width", True),
    ("span_days", 200.5), ("span_days", 0), ("span_days", True), ("span_days", "200d"),
    ("histogram_bounds", ["2026-01-01", "2026-02-01"]), ("histogram_bounds", "2026-01-01,2026-02-01"),
])
def test_bad_value_type_refused(key, value):
    msg = _refused({"txn_date": {key: value}})
    assert key in msg and "txn_date" in msg


def test_good_values_accepted():
    _table({"txn_date": {"n_distinct": -0.5, "null_frac": 0, "correlation": None, "avg_width": 4, "span_days": 1},
            "amount": {"histogram_bounds": "", "n_distinct": 1}})


def test_span_days_only_on_time_columns():
    msg = _refused({"acct_no": {"span_days": 200}})
    assert "span_days" in msg and "acct_no" in msg


def test_span_days_conflicts_with_histogram_bounds():
    msg = _refused({"txn_date": {"span_days": 200, "histogram_bounds": "{2026-01-01,2026-02-01}"}})
    assert "span_days" in msg and "histogram_bounds" in msg


@pytest.mark.parametrize("spec", [
    {"most_common_vals": "{A,B}"},
    {"most_common_freqs": "{.5,.4}"},
    {"most_common_vals": "{A,B}", "most_common_freqs": "{.5}"},
    {"most_common_vals": "{A,B}", "most_common_freqs": "{.7,.6}"},
    {"most_common_vals": "{A,B}", "most_common_freqs": "{.5,x}"},
])
def test_mcv_pair_refused(spec):
    msg = _refused({"txn_type": spec})
    assert "most_common_" in msg and "txn_type" in msg


def test_unknown_column_refused():
    msg = _refused({"txn_dt": {"span_days": 200}})
    assert "txn_dt" in msg and "txn_date" in msg


@pytest.mark.parametrize("column_stats", [{"txn_date": 200}, [["txn_date", {"span_days": 200}]], "txn_date"])
def test_shape_refused(column_stats):
    assert "column_stats" in _refused(column_stats)


def test_load_refuses_bad_world(tmp_path):
    """写错的世界在载入时就报错,不等到有人查列统计。"""
    with pytest.raises(WorldError):
        _chg1_world(tmp_path, ANCHOR, {"txn_date": {"span_day": 200}})


# -- 现有剧本都过新校验 ----------------------------------------------------------------------

def _scenario_dirs():
    found = sorted(p.parent for p in SCENARIOS.glob("*/world.yaml") if p.parent.name != "_base")
    found += sorted(p.parent for p in SCENARIOS.glob("_parked/*/world.yaml"))
    return found


@pytest.mark.parametrize("scenario", _scenario_dirs(), ids=lambda p: p.name)
def test_existing_scenarios_pass_validation(scenario):
    doc = world.load(scenario, BASE, ref=FixedClock(ANCHOR, 0.0).local(0))
    cat = catalog.build(doc)
    for t in cat.tables:
        pc.validate_overrides(t.qualified, t.columns, t.extra.get("column_stats"))
