"""回放引擎时间模型(model/aggregates.time_model):PARSE / PLAN 等按比例拆的底数扣掉排队等待(等同步备落盘、等锁),
锁风暴、同步备变慢时它们不跟着 DB_TIME 涨;扣掉的部分全进 EXECUTION_TIME;各项之和不超过 DB_TIME;累计只增不减。"""
import pathlib
import sys
import time

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from grmp_middleware.grmp_mock.replay.clock import SceneClock  # noqa: E402
from grmp_middleware.grmp_mock.replay.state import State, WorldModel  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
BASE = ROOT / "eval" / "harbor" / "scenarios" / "_base"
LCK3 = ROOT / "eval" / "harbor" / "scenarios" / "LCK-3"
H = 3600.0
SID = 990101                       # 测试专用的 SQL(统一环境里没有)
SPLIT = ("PARSE_TIME", "PLAN_TIME", "REWRITE_TIME", "PL_EXECUTION_TIME", "PL_COMPILATION_TIME")
PARTS = ("EXECUTION_TIME",) + SPLIT


def _state(model, t=0.0):
    return State(model, "db-primary", t, "coredb", SceneClock(time.time()).local)


def _world(tmp_path, sub, load_lines):
    d = tmp_path / sub
    d.mkdir()
    body = ("question_clock: '10:00:00'\nsqls:\n  - id: %d\n    text: \"UPDATE acct.t_demo SET v = v + 1 WHERE id = $1\"\n"
            "    app: trade-svc\n    diurnal: false\n    load:\n%s\n"
            % (SID, "\n".join("      - " + ln for ln in load_lines)))
    (d / "world.yaml").write_text(body, encoding="utf-8")
    return WorldModel.load(d, BASE)


def _delta(model, a, b):
    st = _state(model)
    x, y = st.time_model(a), st.time_model(b)
    return {k: y[k] - x[k] for k in y}


@pytest.fixture(scope="module")
def lck3():
    return WorldModel.load(LCK3, BASE)


@pytest.mark.parametrize("surge", ["{from: T-2h, until: T-1h, ms: 202.0, sync_ms: 201.0}",
                                   "{from: T-2h, until: T-1h, ms: 202.0, lock_ms: 200.0, sync_ms: 1.0}"])
def test_sql_queued_waits_do_not_inflate_parse_plan(tmp_path, surge):
    """同一小时、同样的执行次数:每次多等 200 ms 的同步备或行锁,DB_TIME 涨 7.2 万秒,PARSE / PLAN 一点不涨。"""
    lines = ["{from: start, rate: 100, ms: 2.0, cpu_ms: 1.0, sync_ms: 1.0}"]
    calm = _delta(_world(tmp_path, "calm", lines), -2 * H, -H)
    slow = _delta(_world(tmp_path, "slow", lines + [surge]), -2 * H, -H)
    grew = slow["DB_TIME"] - calm["DB_TIME"]
    assert grew == pytest.approx(100 * H * 200.0 * 1000.0, rel=1e-6)
    assert slow["EXECUTION_TIME"] - calm["EXECUTION_TIME"] == pytest.approx(grew, rel=1e-6)
    for k in SPLIT:
        assert slow[k] == pytest.approx(calm[k], rel=1e-9), k
    assert slow["CPU_TIME"] == pytest.approx(calm["CPU_TIME"], rel=1e-9)


def test_lock_storm_parse_plan_stay_flat(lck3):
    """LCK-3:最后 10 分钟 160 个会话排队等表锁,DB_TIME 是一小时前同样 10 分钟的几倍,PARSE / PLAN 基本不动。"""
    storm = _delta(lck3, -600.0, 0.0)
    calm = _delta(lck3, -4200.0, -3600.0)
    assert storm["DB_TIME"] > 3 * calm["DB_TIME"]
    for k in ("PARSE_TIME", "PLAN_TIME"):
        assert storm[k] == pytest.approx(calm[k], rel=0.25), k
    assert storm["EXECUTION_TIME"] / storm["DB_TIME"] > 0.97      # 多出来的都是执行中的等待


def test_parts_never_exceed_db_time(lck3, tmp_path):
    slow = _world(tmp_path, "slow", ["{from: start, rate: 100, ms: 2.0, cpu_ms: 1.0, sync_ms: 1.0}",
                                     "{from: T-2h, until: T-1h, ms: 202.0, lock_ms: 200.0, sync_ms: 1.0}"])
    for model in (lck3, slow):
        st = _state(model)
        for t in (-30 * H, -3 * H, -1.5 * H, -600.0, -30.0, 0.0, 60.0):
            tm = st.time_model(t)
            assert sum(tm[k] for k in PARTS) <= tm["DB_TIME"] * (1 + 1e-12)
            assert all(tm[k] >= 0 for k in tm)
        for a, b in ((-2 * H, -H), (-600.0, 0.0), (-H, 0.0)):
            d = _delta(model, a, b)
            assert sum(d[k] for k in PARTS) <= d["DB_TIME"] * (1 + 1e-9) + 1.0


def test_time_model_cumulative_monotonic(lck3, tmp_path):
    slow = _world(tmp_path, "slow", ["{from: start, rate: 100, ms: 2.0, cpu_ms: 1.0, sync_ms: 1.0}",
                                     "{from: T-2h, until: T-1h, ms: 202.0, sync_ms: 201.0}"])
    times = [-3 * H, -2.5 * H, -2 * H, -1.9 * H, -1.2 * H, -H, -900.0, -600.0, -300.0, -30.0, 0.0, 5.0, 90.0, 300.0]
    for model in (lck3, slow):
        st = _state(model)
        prev = None
        for t in times:
            cur = st.time_model(t)
            if prev is not None:
                for k, v in cur.items():
                    assert v >= prev[k] - 1e-6, (k, t)
            prev = cur


# -- 显式的解析 / 计划 / 重写耗时(load 分段写 parse_ms / plan_ms / rewrite_ms)与世界级比例覆盖(time_model.shares) --

def _world_raw(tmp_path, sub, body):
    d = tmp_path / sub
    d.mkdir()
    (d / "world.yaml").write_text(body, encoding="utf-8")
    return WorldModel.load(d, BASE)


def _demo_sql(load_line):
    return ("  - id: %d\n    text: \"SELECT v FROM acct.t_demo WHERE id IN (1, 2)\"\n    app: query-svc\n"
            "    diurnal: false\n    load:\n      - %s\n" % (SID, load_line))


def test_explicit_parse_plan_rewrite_come_from_the_sql(tmp_path):
    """写了 parse_ms / plan_ms / rewrite_ms 的 SQL:PARSE / PLAN / REWRITE 按它自己的单次值记,不按固定比例拆;
    其余(单次耗时 − 三项)全记进 EXECUTION_TIME,PL_* 不记。"""
    head = "question_clock: '10:00:00'\nsqls:\n"
    off = _world_raw(tmp_path, "off", head + _demo_sql("{from: start, rate: 0, ms: 8.0}"))
    on = _world_raw(tmp_path, "on", head + _demo_sql(
        "{from: start, rate: 100, ms: 8.0, cpu_ms: 6.5, net_ms: 0.4, parse_ms: 1.5, plan_ms: 4.0, rewrite_ms: 0.5}"))
    a, b = _delta(off, -2 * H, -H), _delta(on, -2 * H, -H)
    calls = 100 * H
    us = lambda ms: calls * ms * 1000.0                                  # noqa: E731
    assert b["DB_TIME"] - a["DB_TIME"] == pytest.approx(us(8.0), rel=1e-6)
    assert b["PARSE_TIME"] - a["PARSE_TIME"] == pytest.approx(us(1.5), rel=1e-6)
    assert b["PLAN_TIME"] - a["PLAN_TIME"] == pytest.approx(us(4.0), rel=1e-6)
    assert b["REWRITE_TIME"] - a["REWRITE_TIME"] == pytest.approx(us(0.5), rel=1e-6)
    assert b["EXECUTION_TIME"] - a["EXECUTION_TIME"] == pytest.approx(us(2.0), rel=1e-6)
    for k in ("PL_EXECUTION_TIME", "PL_COMPILATION_TIME"):
        assert b[k] == pytest.approx(a[k], rel=1e-9), k
    assert b["CPU_TIME"] - a["CPU_TIME"] == pytest.approx(us(6.5), rel=1e-6)


def test_explicit_split_only_from_its_segment(tmp_path):
    """分段里写了三项以后的执行才按显式值记;之前的分段仍按比例拆(三项沿用到后面的分段)。"""
    body = ("question_clock: '10:00:00'\nsqls:\n  - id: %d\n    text: \"SELECT v FROM acct.t_demo WHERE id = $1\"\n"
            "    app: query-svc\n    diurnal: false\n    load:\n"
            "      - {from: start, rate: 100, ms: 2.0, cpu_ms: 1.0}\n"
            "      - {from: T-1h, parse_ms: 0.01, plan_ms: 0.02, rewrite_ms: 0.0}\n"
            "      - {from: T-30m, rate: 200}\n" % SID)
    model = _world_raw(tmp_path, "seg", body)
    base = _world_raw(tmp_path, "base", "question_clock: '10:00:00'\nsqls:\n" + _demo_sql("{from: start, rate: 0, ms: 2.0}"))
    before = {k: _delta(model, -2 * H, -H)[k] - _delta(base, -2 * H, -H)[k] for k in ("DB_TIME", "PARSE_TIME")}
    assert before["PARSE_TIME"] == pytest.approx(before["DB_TIME"] * 0.0062, rel=1e-6)
    after = {k: _delta(model, -H, 0.0)[k] - _delta(base, -H, 0.0)[k] for k in ("PARSE_TIME", "PLAN_TIME", "REWRITE_TIME")}
    calls = 100 * 1800 + 200 * 1800
    assert after["PARSE_TIME"] == pytest.approx(calls * 0.01 * 1000.0, rel=1e-3)
    assert after["PLAN_TIME"] == pytest.approx(calls * 0.02 * 1000.0, rel=1e-3)
    assert after["REWRITE_TIME"] == pytest.approx(0.0, abs=1e-6)


def test_explicit_parts_never_exceed_ms(tmp_path):
    with pytest.raises(Exception, match="解析|计划|重写|分项"):
        _world_raw(tmp_path, "bad", "question_clock: '10:00:00'\nsqls:\n" + _demo_sql(
            "{from: start, rate: 10, ms: 2.0, cpu_ms: 1.0, parse_ms: 1.5, plan_ms: 1.0}"))


def test_world_shares_override(tmp_path):
    """time_model.shares 覆盖按比例拆的比例(只覆盖写了的项),DB_TIME、CPU_TIME 不变。"""
    plain = _world_raw(tmp_path, "plain", "question_clock: '10:00:00'\n")
    tuned = _world_raw(tmp_path, "tuned", "question_clock: '10:00:00'\n"
                       "time_model: {shares: {PARSE_TIME: 0.0031, PLAN_TIME: 0.0109}}\n")
    a, b = _delta(plain, -2 * H, -H), _delta(tuned, -2 * H, -H)
    assert b["DB_TIME"] == pytest.approx(a["DB_TIME"], rel=1e-12)
    assert b["CPU_TIME"] == pytest.approx(a["CPU_TIME"], rel=1e-12)
    assert b["PARSE_TIME"] == pytest.approx(a["PARSE_TIME"] * 0.0031 / 0.0062, rel=1e-9)
    assert b["PLAN_TIME"] == pytest.approx(a["PLAN_TIME"] * 0.0109 / 0.0218, rel=1e-9)
    assert b["REWRITE_TIME"] == pytest.approx(a["REWRITE_TIME"], rel=1e-12)
    assert sum(b[k] for k in PARTS) <= b["DB_TIME"] * (1 + 1e-12)


@pytest.mark.parametrize("body", ["time_model: {shares: {PARSE: 0.1}}\n",
                                  "time_model: {shares: {EXECUTION_TIME: 0.99, PLAN_TIME: 0.05}}\n",
                                  "time_model: {shares: {PARSE_TIME: -0.1}}\n"])
def test_world_shares_validated(tmp_path, body):
    with pytest.raises(Exception, match="time_model"):
        _world_raw(tmp_path, "bad", "question_clock: '10:00:00'\n" + body)
