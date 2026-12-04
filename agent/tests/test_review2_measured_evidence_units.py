"""实测口径回归。每组输入同时指定可作为事实的数值和必须保持未知的量。"""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common.action_risk import assess_table_ddl, assess_terminate_session
from common.evidence.grounding import ungrounded_number
from common.evidence.ledger import EvidenceItem
from common.triage import compare, sql_delta, time_model


def session(sid, blocker=None, state="active", client=1):
    return dict(sessionid=sid, block_sessionid=blocker, state=state, client_connection=client)


def test_snapshot_counts_follow_one_root_and_exclude_background():
    rows = [session(1, 2), session(2, 3), session(3, state="idle in transaction"),
            session(4, 5), session(5, state="idle in transaction"), session(6), session(7, 3, client=0)]
    assert time_model.snapshot_lock_counts(rows, 20) == (4, 3)
    assert time_model.snapshot_lock_counts(rows, 20, root=3) == (4, 2)
    assert time_model.snapshot_lock_counts(rows, 20, root=5) == (4, 1)
    assert time_model.snapshot_lock_counts(rows, len(rows)) == (None, None)


@pytest.mark.parametrize("rows,want", [
    ([], (0, 0)), ([dict(sessionid=1, state="active")], (None, None)),
    ([session(1, state=None)], (None, None)), ([session(1, 1)], (1, 0)),
])
def test_partial_snapshot_is_distinct_from_measured_zero(rows, want):
    assert time_model.snapshot_lock_counts(rows, 5) == want


@pytest.mark.parametrize("active,waiting,expected", [(3, 1, 33.3), (4, 2, 50), (1, 1, 100),
                                                    (None, 1, None), (1, 2, None), (0, 0, None)])
def test_realtime_has_counts_but_no_synthetic_elapsed(active, waiting, expected):
    result = time_model.derive_realtime_time_model(time_model.analyze_time_model(),
        lock_edge_count=1, root_count=1, active_sessions=active, total_waiters=waiting,
        root_xact_age_s=400, waiter_sum_wait_s=999, waiter_max_wait_s=80)
    assert result.dominant_pct == expected
    assert (result.db_time_ms, result.lock_wait_ms, result.realtime_max_wait_s) == (None, None, None)
    assert not result.db_normal_signal


def test_window_share_requires_both_measured_values_from_a_valid_window():
    wait = [dict(wait_class="LOCK_EVENT", wait_us=5000)]
    assert time_model.analyze_time_model([], wait).dominant_pct is None
    model = time_model.analyze_time_model([dict(stat_name="DB_TIME", delta_us=20000)], wait)
    assert (model.db_time_ms, model.lock_wait_ms, model.dominant_pct) == (20, 5, 25)
    crossed = time_model.analyze_time_model([dict(stat_name="DB_TIME", delta_us=20000),
                                             dict(stat_name="CPU_TIME", delta_us=-1)], wait)
    assert crossed.crosses_restart and crossed.dominant_pct is None


@pytest.mark.parametrize("readings,ms", [([], None), ([0], None), ([1000, None, 3000], None),
                                         ([1000, 0, 3000], None), ([1000, 1000], 0), ([1000, 4000], 3)])
def test_two_endpoints_and_no_reset_are_required(readings, ms):
    pts = [{"db_time": n} for n in readings]
    assert compare._sum_db_time_ms(pts) == ms
    if ms is None:
        assert time_model._series_deltas(pts, "db_time")[0] == []


def test_missing_sql_counters_are_not_zero_growth():
    assert not sql_delta.analyze_sql_deltas(compare_rows=[dict(sql_id="11", cur_db_ms=100)])
    assert not sql_delta.analyze_sql_deltas(top_sql_rows=[dict(sql_id="22", calls=12, avg_ms=4)])
    item, = sql_delta.analyze_sql_deltas(top_sql_rows=[dict(sql_id="22", calls=12, avg_ms=4, total_sec=.048)])
    facts = item.to_dict()
    assert facts["driver"] == "cumulative" and facts["delta_share_pct"] is None
    assert facts["top_list_share_pct"] == 100 and facts["delta_db_ms"] is None


def test_risk_reports_only_observed_amounts():
    risk = assess_terminate_session(dict(xact_sec=540, direct_waiters=3))
    assert "3 个" in " ".join(risk.notes) and "9.0 分钟" in risk.rollback_cost
    assert "0 个" not in risk.rollback_cost and not any(ch.isdigit() for ch in risk.est_duration)
    ddl = assess_table_ddl("create_index", {"table_name": "orders"})
    assert all("0 个" not in s for s in ddl.notes)
    assert not any(ch.isdigit() for ch in ddl.est_duration)


def test_lock_count_cannot_support_cost_or_rollback_rows():
    item = EvidenceItem("E1", "triage.lock_chain", "挡住 1 个等待会话，等待方语句已运行 8 秒")
    assert not ungrounded_number("下游有 1 个等待会话", [item])
    assert ungrounded_number("预计减少 1 毫秒", [item])
    assert ungrounded_number("回滚 1 行", [item])


def test_qualified_backup_action_preserves_unconditional_prohibitions():
    from common.evidence import kb_policy
    rule = "禁止首选直接断开数据库会话"
    prescribed = "联系应用侧回收异常连接池；仅在应用侧确认无法回收且阻塞持续时，才由 DBA 经审批断开 pid/sessionid 42"
    assert not kb_policy._action_matches(rule, prescribed)
    assert kb_policy._action_matches(rule, prescribed + "。现在直接终止阻塞会话。")
    assert kb_policy._action_matches(rule, "直接断开数据库会话后再通知应用侧回收连接池。")
    assert kb_policy._action_matches("任何情况均禁止直接断开数据库会话", prescribed)


def test_a_percentage_beside_session_is_not_a_session_identifier():
    from common.evidence.grounding import identifiers
    assert not identifiers("当时等锁的活跃会话 100.0%")
    assert identifiers("根会话 4219")


def test_config_timeout_keeps_snapshot_time_and_is_not_current_wait():
    from common.env_profile.schema import EnvProfile, ParamLayer
    rows = []
    def record(source, category, summary, **values):
        rows.append((source, category, summary, values))
    time_model.add_lock_timeout(record, EnvProfile())
    assert rows == []
    profile = EnvProfile(built_at="2026-01-01T10:00:00Z", param_layer=ParamLayer({"锁": {"lockwait_timeout": "30min"}}))
    time_model.add_lock_timeout(record, profile)
    source, category, summary, values = rows[0]
    assert (source, category, values["ts"], values["value"]) == ("env.profile", "configuration", profile.built_at, 1800)
    assert "配置上限" in summary and "等待了" not in summary

def test_second_reported_query_keeps_its_plan_when_the_model_omits_backticks():
    from common.evidence.grounding import _question_matches
    from common.triage.dispatch import explicit_select, infer_candidate_branches
    from common.triage.pack import LockChainSummary, _has_lock_conflict_signals
    from common.timeline import ReliabilityInfo
    sql = "select id from app.orders where customer_id = 123 order by amount desc limit 20"
    query = "下单更新卡住（锁等待）；按 customer_id 查大额订单变慢：" + sql
    locks = LockChainSummary(edge_count=1, root_sessions=({"pid": 1},))
    assert _has_lock_conflict_signals(locks=locks, biz_sqls=(), chg=None, rel=ReliabilityInfo(),
                                      query_text=query, wdr_requested=False, memory_pressure=False)
    candidate, = infer_candidate_branches(query_text=query, lock_already_observed=True)
    assert candidate.stdin == sql
    row = EvidenceItem(id="E4", source="sqltune.plan", objects=("app.orders",), summary="实际估算计划 Seq Scan")
    assert _question_matches([row], query)
    assert not _question_matches([row], "app.orders 更新发生锁阻塞")
    assert not explicit_select("请核对：select 1; select 2")
