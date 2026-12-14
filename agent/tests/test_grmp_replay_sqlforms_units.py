"""回放引擎「拼字面量的应用」(model/sql_forms.py):世界的 sql_forms 一节把一个模板展开成 N 条普通 SQL。

- 每种写法去掉常量后各不相同,编号 = 核心 sqltext.unique_sql_id(正文),与只写正文的语句同一口径;
- 合计的速率按权重分摊到各写法,单次值相同,所以合计的次数、耗时、显式解析耗时与模板一致;
- 同一世界展开结果确定;不写这一节的世界不受影响。
"""
import pathlib
import re
import sys
import time

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from grmp_middleware.grmp_mock.replay import sqltext  # noqa: E402
from grmp_middleware.grmp_mock.replay.clock import SceneClock  # noqa: E402
from grmp_middleware.grmp_mock.replay.model import sql_forms  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State, WorldModel  # noqa: E402
from grmp_middleware.grmp_mock.replay.world import WorldError  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
H = 3600.0

TEXT = ("SELECT t.cust_id, t.tag_code FROM acct.t_account t WHERE t.acct_no IN ({strs:1-30:A01|A02|A03|A04|A05|A06|A07|A08|A09|A10|"
        "A11|A12|A13|A14|A15|A16|A17|A18|A19|A20|A21|A22|A23|A24|A25|A26|A27|A28|A29|A30|A31|A32}) "
        "AND t.acct_id IN ({ints:1-40:1000000-9999999}){opt:0.5: AND t.org_no = '{pick:0101|0102|0203}'}"
        "{opt:0.3: AND t.balance > {int:100-90000}}")


def _world(tmp_path, sub="w", count=200, skew=0.0, extra=""):
    d = tmp_path / sub
    d.mkdir()
    body = ("question_clock: '10:00:00'\napps:\n  mkt-svc: {user: mkt_app, pool_max: 120, conns: 120}\n"
            "sql_forms:\n  - name: tagq\n    app: mkt-svc\n    count: %d\n    skew: %s\n    seed: s1\n"
            "    text: \"%s\"\n    tables: {acct.t_account: {idx_scan: 2, tup_fetched: 3}}\n"
            "    load:\n      - {from: start, rate: 0, ms: 8.1, cpu_ms: 6.59, net_ms: 0.4, parse_ms: 1.48, plan_ms: 4.12, rewrite_ms: 0.47}\n"
            "      - {from: T-1h, rate: 2960}\n%s" % (count, skew, TEXT, extra))
    (d / "world.yaml").write_text(body, encoding="utf-8")
    return WorldModel.load(d, BASE)


def _forms(model):
    return [s for s in model.workload.sqls if s.extra.get("form_of") == "tagq"]


def test_expands_into_distinct_normalized_forms(tmp_path):
    model = _world(tmp_path)
    forms = _forms(model)
    assert len(forms) == 200
    norm = {sqltext.normalize(s.text) for s in forms}
    assert len(norm) == 200                                     # 去掉常量后各不相同
    for s in forms:
        assert s.id == sqltext.unique_sql_id(s.text)
        assert s.app == "mkt-svc" and s.user == "mkt_app" and s.kind == "select"
        assert dict(s.tables) == {"acct.t_account": {"idx_scan": 2, "tup_fetched": 3}}
        assert "{" not in s.text and "}" not in s.text
        n_ids = len(re.search(r"acct_id IN \(([^)]*)\)", s.text).group(1).split(","))
        assert 1 <= n_ids <= 40
    assert len({s.id for s in model.workload.sqls}) == len(model.workload.sqls)


def test_rates_add_up_and_per_call_is_shared(tmp_path):
    model = _world(tmp_path, skew=0.4)
    forms = _forms(model)
    st = State(model, "db-primary", 0.0, "coredb", SceneClock(time.time()).local)
    calls = sum(st.sql_window(s, "calls", -H, 0.0) for s in forms)
    assert calls == pytest.approx(2960 * H, rel=1e-6)
    parse = sum(st.sql_window(s, "parse_ms", -H, 0.0) for s in forms)
    assert parse == pytest.approx(2960 * H * 1.48, rel=1e-6)
    rates = sorted((s.rate(-60.0) for s in forms), reverse=True)
    assert rates[0] > rates[-1] * 2                             # skew:头部写法比尾部多
    assert all(s.per_call(-60.0, "cpu_ms") == pytest.approx(6.59) for s in forms)
    assert all(s.rate(-2 * H) == 0 for s in forms)


def test_time_model_counts_forms_explicitly(tmp_path):
    model = _world(tmp_path)
    st = State(model, "db-primary", 0.0, "coredb", SceneClock(time.time()).local)
    a, b = st.time_model(-2 * H), st.time_model(-H)
    c = st.time_model(0.0)
    calm = b["PARSE_TIME"] - a["PARSE_TIME"]
    busy = c["PARSE_TIME"] - b["PARSE_TIME"]
    assert busy - calm == pytest.approx(2960 * H * 1.48 * 1000.0, rel=0.01)


def test_deterministic(tmp_path):
    a = sorted((s.id, s.text) for s in _forms(_world(tmp_path, "a")))
    b = sorted((s.id, s.text) for s in _forms(_world(tmp_path, "b")))
    assert a == b


def test_template_tokens():
    import random
    r = random.Random(7)
    for _ in range(50):
        out = sql_forms.render("x IN ({ints:2-3:10-99}) {opt:1.0:AND y = '{pick:a|b}'}{opt:0.0: AND z = {int:1-5}} {strs:2-2:p|q|r}", r)
        m = re.fullmatch(r"x IN \((\d\d(?:, \d\d){1,2})\) AND y = '([ab])' ('[pqr]', '[pqr]')", out)
        assert m, out
        assert len(set(m.group(1).split(", "))) == len(m.group(1).split(", "))
        assert len(set(m.group(3).split(", "))) == 2


@pytest.mark.parametrize("bad", ["{ints:5-1:1-9}", "{pick:}", "{nope:1}", "{opt:2:x}", "{opt:0.5:x"])
def test_template_errors(bad):
    import random
    with pytest.raises(WorldError):
        sql_forms.render(bad, random.Random(1))


def test_not_enough_distinct_forms(tmp_path):
    d = tmp_path / "few"
    d.mkdir()
    (d / "world.yaml").write_text(
        "question_clock: '10:00:00'\nsql_forms:\n  - name: few\n    app: query-svc\n    count: 50\n"
        "    text: \"SELECT 1 FROM acct.t_account WHERE acct_id = {int:1-9}\"\n"
        "    load: [{from: start, rate: 10, ms: 1.0}]\n", encoding="utf-8")
    with pytest.raises(WorldError, match="写法"):
        WorldModel.load(d, BASE)


def test_world_without_section_unchanged(tmp_path):
    d = tmp_path / "plain"
    d.mkdir()
    (d / "world.yaml").write_text("question_clock: '10:00:00'\n", encoding="utf-8")
    plain = WorldModel.load(d, BASE)
    assert not any(s.extra.get("form_of") for s in plain.workload.sqls)
    assert sql_forms.generate(plain.doc, [s.id for s in plain.workload.sqls]) == []
