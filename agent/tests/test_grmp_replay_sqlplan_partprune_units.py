"""回放 · 计划家族:范围分区按边界裁剪(model/sqlplan_partprune,接在 sqlplan_nodes.partitions_selected 上)。

IO-1 的 trade.t_transfer 有 37 个月分区(最后一个是当月);导出语句取「6 个月前的月初 ≤ trans_time < 本月 1 号」,
应选中第 31..36 个分区。条件里有绑定参数、分区没写上界时退回原来的「选择率 × 分区数」估算。
"""
import pathlib
import re
import sys

import pytest

AGENT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AGENT))

from grmp_middleware.grmp_mock.replay.model import sqlplan_engine as eng  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import sqlplan_partprune as pp  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import sqlplan_render as R  # noqa: E402
from grmp_middleware.grmp_mock.replay.model.sqlplan_quals import Qual  # noqa: E402
from grmp_middleware.grmp_mock.replay.run import make_backend  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State  # noqa: E402

ROOT = AGENT.parent
SCEN = ROOT / "eval" / "harbor" / "scenarios"
BASE, IO1 = SCEN / "_base", SCEN / "IO-1"
ANCHOR = 1_765_000_000.0
X_PID = 140219884761856
COLS = "SELECT transfer_id, from_acct, to_acct, amount, trans_time, channel, remark FROM trade.t_transfer WHERE "
ORDER = " ORDER BY to_acct, trans_time"
_ITER = re.compile(r"Iterations: (\S+)")
_PARTS = re.compile(r"Selected Partitions:\s+(\S+)")


def _state(world: pathlib.Path) -> State:
    backend = make_backend(world, BASE, 0.0, anchor=ANCHOR)
    model = backend.model
    return State(model, "db-primary", 0.0, model.catalog.default_db, backend.clock.local)


@pytest.fixture(scope="module")
def st():
    return _state(IO1)


@pytest.fixture(scope="module")
def bounds(st):
    table = next(t for t in st.model.catalog.tables if t.qualified == "trade.t_transfer")
    return [p.bound for p in table.partitions]


def _plan(st, where: str) -> str:
    return "\n".join(str(list(r.values())[0]) for r in eng.explain(st, COLS + where + ORDER, "text"))


def _picked(text: str):
    return _ITER.search(text).group(1), _PARTS.search(text).group(1)


def test_six_full_months_pick_partitions_31_to_36(st, bounds):
    assert len(bounds) == 37
    runtime = eng.runtime_plan(st, st.session_by_pid(X_PID))
    assert _picked(runtime) == ("6", "31..36")
    assert "Sort Key: to_acct, trans_time" in runtime and "width=358" in runtime
    pasted = _plan(st, "trans_time >= '%s' AND trans_time < '%s'" % (bounds[29], bounds[35]))
    assert _picked(pasted) == ("6", "31..36")


def test_timestamp_literal_equals_date_literal(st, bounds):
    a = _plan(st, "trans_time >= '%s' AND trans_time < '%s'" % (bounds[29], bounds[35]))
    b = _plan(st, "trans_time >= '%s 00:00:00' AND trans_time < '%s 00:00:00'" % (bounds[29], bounds[35]))
    assert _picked(a) == _picked(b) == ("6", "31..36")


@pytest.mark.parametrize("where, expect", [
    ("trans_time > '{29}' AND trans_time < '{35}'", ("6", "31..36")),
    ("trans_time >= '{29}' AND trans_time <= '{35}'", ("7", "31..37")),     # 等于上界的取值落在下一个分区
    ("trans_time BETWEEN '{29}' AND '{30}'", ("2", "31..32")),
    ("trans_time = '{29}'", ("1", "31")),
    ("trans_time < '{0}'", ("1", "1")),
    ("trans_time >= '{35}'", ("1", "37")),
])
def test_open_and_closed_edges(st, bounds, where, expect):
    text = where.format(*bounds)
    assert _picked(_plan(st, text)) == expect


@pytest.mark.parametrize("custom, expect", [(False, ("PART", "PART")), (True, ("PART", "PART"))])
def test_bind_parameters_fall_back_to_estimate(st, custom, expect):
    """带绑定参数的语句(执行历史 / 预编译)不按边界算,同原来一样写执行期裁剪 PART(custom plan 也一样)。"""
    req = eng.Request(text=COLS + "trans_time >= $1 AND trans_time < $2" + ORDER, sql_id=0, t=st.t,
                      user=st.model.identity.grmp_user, db=st.db, custom=custom)
    text = "\n".join(R.text_lines(R.plain(eng.plan_tree(st, req))))
    assert _picked(text) == expect


def test_partitions_without_bounds_fall_back_to_estimate(tmp_path, bounds):
    text = (IO1 / "world.yaml").read_text(encoding="utf-8")
    stripped = re.sub(r'bound: "\{\{month:-?\d+\}\}", ', "", text)
    assert stripped != text
    (tmp_path / "world.yaml").write_text(stripped, encoding="utf-8")
    st2 = _state(tmp_path)
    where = "trans_time >= '%s' AND trans_time < '%s'" % (bounds[29], bounds[35])
    assert _picked(_plan(st2, where)) == ("12", "26..37")        # 原来的「选择率 × 分区数、落在最后几个」


def _q(op: str, rhs: str) -> Qual:
    return Qual("t", "k", op, rhs)


def test_select_numeric_bounds_and_maxvalue():
    got = pp.select([_q(">=", "150"), _q("<", "320")], "bigint", ["100", "200", "300", "MAXVALUE"], [1, 1, 2, 4])
    assert (got.first, got.count) == (2, 3) and got.share == pytest.approx(7 / 8)


@pytest.mark.parametrize("quals, typ, bnds", [
    ([_q(">=", "$1")], "timestamp", ["2026-01-01", "2026-02-01"]),            # 绑定参数
    ([_q(">=", "'2026-01-15'")], "timestamp", ["", ""]),                      # 没有上界
    ([_q(">=", "'2026-01-15'")], "varchar(10)", ["2026-01-01", "2026-02-01"]),  # 认不出类型
    ([_q("like", "'2026%'")], "timestamp", ["2026-01-01", "2026-02-01"]),      # 不认识的运算符
    ([_q(">=", "'2026-01-15'")], "timestamp", ["2026-02-01", "2026-01-01"]),   # 上界不递增
    ([_q(">", "5"), _q("<", "5")], "integer", ["10", "20"]),                   # 区间为空
    ([_q(">=", "25")], "integer", ["10", "20"]),                               # 一个分区都不相交
    ([_q(">=", "now")], "timestamp", ["2026-01-01", "2026-02-01"]),            # 取值解析不了
])
def test_select_returns_none_when_not_recognized(quals, typ, bnds):
    assert pp.select(quals, typ, bnds, [1.0] * len(bnds)) is None
