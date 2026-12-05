"""从提交到写作素材、落盘检查实测作用域和自动校正。"""
import io
import json
import importlib.util
from dataclasses import replace
from pathlib import Path

import pytest

from common.evidence import (ConclusionPack, EvidenceItem, EvidenceLedger, build_pack, prepare_submission,
                             render_writing_brief)


@pytest.fixture
def ledger():
    return EvidenceLedger("sample", "demo", "openGauss 7.0.0 主库", eval_window={"begin": "09:10", "end": "09:20"},
        items=(
            EvidenceItem("E1", "triage.lock_chain", "09:12 根会话 pid=139871 持锁阻塞 app.orders 更新，等待方语句已运行 21.3s",
                         objects=("139871", "app.orders"), category="lockwait", metric="root_waiters", value=2, ts="09:12"),
            EvidenceItem("E2", "env.profile", "锁等待超时上限 lockwait_timeout=1800s", metric="lockwait_timeout_seconds", value=1800),
            EvidenceItem("E3", "confirm.xact_rollback_risk", "根会话采样 pid=139871，持有 2 个锁",
                         objects=("pid=139871",), category="risk"),
            EvidenceItem("E4", "confirm.xact_rollback_risk", "根会话采样 pid=178882，持有 8 个锁",
                         objects=("pid=178882", "app.orders"), category="risk"),
            EvidenceItem("E5", "采集", "app.archive 的等待方语句已运行 800 秒",
                         objects=("app.archive",), ts="09:14", metric="query_age_seconds", value=800),
        ))


def judgment():
    return {"status": "confirmed", "root_causes": [{
        "id": "RC1", "primary_object": "app.orders", "title": "app.orders 持锁阻塞写入",
        "app_view": "写入排队", "db_mechanism": "根会话持锁阻塞更新",
        "evidence_ids": ["E1"], "confirm_check": {k: ["E1"] for k in (
            "exists_ids", "time_match_ids", "magnitude_ids", "chain_closed_ids")}}],
        "actions": [{"root_cause_id": "RC1", "text": "请应用负责人回收连接", "evidence_ids": ["E1", "E3"]}]}


def material(ledger, raw, **kwargs):
    result = prepare_submission(ledger, raw, **kwargs)
    assert result.result.ok, result.result.violations
    brief = render_writing_brief(ledger, result.judgment, corrections=result.corrections)
    positive, excluded = brief.split("### 正文禁提", 1)
    return result, positive, excluded


def test_claims_come_from_the_cited_rows_and_changes_survive_round_trip(ledger):
    raw = judgment()
    rc = raw["root_causes"][0]
    rc.update(impact="锁等待 800 秒", evidence_points=["等待方语句运行约 21 秒"])
    raw["data_interpretation"] = "调度器昨天启动了灾备切换；锁等待超时上限 lockwait_timeout=1800s"
    raw["actions"][0].update(risk_reason="业务已全量切换到异地，操作只需 3 秒")
    result, positive, excluded = material(ledger, raw)
    for fact in ("21.3s", "lockwait_timeout=1800s", "采样 pid=139871", "需人工执行"):
        assert fact in positive
    for wrong in ("800 秒", "约 21 秒", "灾备切换", "全量切换到异地", "3 秒"):
        assert wrong not in positive and wrong in excluded
    assert result.judgment.actions[0].why and result.judgment.actions[0].verify
    pack = build_pack(ledger, positive, judgment=result.judgment, corrections=result.corrections)
    assert ConclusionPack.from_dict(pack.to_dict()).corrections == pack.corrections
    assert not ConclusionPack.from_dict({}).corrections
    assert ledger.retry_count == 0


@pytest.mark.parametrize("defect", ["另一会话", "假证据", "假根因", "猜测", "不相关的根因", "自动执行", "系统操作", "参数"])
def test_material_never_corrects_a_hard_error_into_acceptance(ledger, defect):
    raw = judgment()
    action = raw["actions"][0]
    if defect == "另一会话":
        action["evidence_ids"] = ["E1", "E4"]
    elif defect == "假证据":
        action["evidence_ids"] = ["E1", "E19"]
    elif defect == "假根因":
        action["root_cause_id"] = "RC7"
    elif defect == "猜测":
        raw["root_causes"][0]["title"] = "可能是应用连接池阻塞"
    elif defect == "不相关的根因":
        raw["root_causes"][0]["title"] = "app.archive 超时导致写入排队"
    elif defect == "自动执行":
        action["manual"] = False
    elif defect == "系统操作":
        action["verify"] = "SELECT pg_cancel_backend(139871)"
    else:
        action["verify"] = "SET enable_seqscan = off;"
    assert not prepare_submission(ledger, raw).result.ok


def test_candidate_expands_only_the_selected_group(ledger):
    raw = {"status": "confirmed", "root_causes": [{"candidate_id": "E1", "db_mechanism": "持锁阻塞更新"}],
           "actions": [{"root_cause_id": "RC1", "text": "回收对应连接"}]}
    result, positive, _ = material(ledger, raw)
    root = result.judgment.confirmed_root_causes()[0]
    assert root.confirm_check.chain_closed_ids == ("E1",) and "21.3s" in positive
    raw["root_causes"][0]["candidate_id"] = "E5"
    assert not prepare_submission(ledger, raw).result.ok


def test_statement_age_is_never_reported_as_time_waiting_for_that_lock(ledger):
    direct = replace(ledger.items[0], summary="09:12 根会话 pid=139871 持锁阻塞 app.orders 更新，"
                     "等待方语句最长已运行 23.4s")
    ledger = replace(ledger, items=(direct,) + ledger.items[1:])
    raw = judgment()
    age_as_wait = "同一个更新已等锁 23.4 秒"
    colloquial = "已经在等这把行锁 23.4 秒"
    raw["root_causes"][0]["evidence_points"] = [age_as_wait, colloquial]
    result, positive, excluded = material(ledger, raw)
    assert "等待方语句最长已运行 23.4s" in positive
    for s in (age_as_wait, colloquial):
        assert s not in positive and s in excluded
        assert any(c.original == s and c.evidence_ids == ("E1",) for c in result.corrections)


def test_writer_finishes_on_the_measured_clocks_and_keeps_action_ownership(ledger):
    observed = replace(ledger.items[0], summary="09:12 根会话 pid=139871 持锁阻塞 app.orders 更新，"
                       "事务已持续 35.1s，等待方语句最长已运行 33.1s")
    raw = judgment()
    raw["root_causes"][0]["db_mechanism"] = "更新被阻塞约 36 秒"
    action = raw["actions"][0]
    action["text"] = "由 DBA 断开根阻塞会话"
    raw["actions"].append({"root_cause_id": "RC1", "priority": "P1", "text":
        "修正应用事务边界，检查异常分支；由运维评估设置 idle_in_transaction_session_timeout。"})
    for measured_wait in ("", "，锁等待耗时 4 秒"):
        direct = replace(observed, summary=observed.summary + measured_wait)
        sample = replace(ledger, items=(direct,) + ledger.items[1:])
        result, positive, excluded = material(sample, raw)
        first, second = result.judgment.actions
        assert first.owner == "dba" and second.owner == "app" and "应用事务边界" in second.text
        assert "idle_in_transaction_session_timeout" not in positive and "36 秒" not in positive
        source = excluded.partition("### 写作要求")[-1]
        assert "事务已持续 35.1s，等待方语句最长已运行 33.1s" in source and "36 秒" not in source
        assert ("没有测得实际等锁时长" in source) == (not measured_wait)


def test_measured_lock_and_separate_query_objects_use_their_own_causal_chains(ledger):
    queried = replace(ledger, query_text="下单更新卡住，另一条报表查询很慢：select * from app.invoices")
    no_act = prepare_submission(queried, {"root_causes": [{"candidate_id": "E1"}]})
    assert [v.rule for v in no_act.result.violations] == ["gate3.empty_text"]
    assert no_act.judgment.confirmed_root_causes()[0].confirm_check.chain_closed_ids == ("E1",)
    result = prepare_submission(queried, {"root_causes": [{"candidate_id": "E1"}],
                                          "actions": [{"root_cause_id": "RC1", "text": "回收对应连接"}]})
    assert result.result.ok, result.result.violations
    assert result.judgment.confirmed_root_causes()[0].confirm_check.chain_closed_ids == ("E1",)
    unrelated = replace(queried, query_text="仅排查更新 app.invoices 卡住的原因")
    assert not prepare_submission(unrelated, judgment()).result.ok


def test_historical_claim_cannot_use_a_current_lock_as_the_only_causal_link(ledger):
    for historical in (replace(ledger, query_text="昨晚下单卡住的原因是什么"),
                       replace(ledger, eval_window={"mode": "window", "begin": "20", "end": "21"})):
        result = prepare_submission(historical, judgment())
        assert any(v.rule == "gate2.causal_support" for v in result.result.violations)


def test_resolution_target_does_not_turn_a_prediction_into_a_measurement(ledger):
    raw = judgment()
    raw["actions"][0]["verify"] = "回收后等锁会话数回到 0，下单更新耗时估计能降到 1 毫秒以内"
    result, positive, excluded = material(ledger, raw)
    assert "目标是等待会话数回到 0" in positive
    assert "1 毫秒" not in positive and "1 毫秒" in excluded
    assert any(c.field == "actions[0].verify" and "1 毫秒" in c.original for c in result.corrections)


def test_only_an_independent_speculative_aside_is_removed_from_a_verified_action(ledger):
    raw = judgment()
    aside = "疑似提交/回滚路径被外部调用或连接池卡住"
    raw["actions"][0]["text"] = f"联系应用方确认 pid=139871 挂起的原因（{aside}），让应用尽快提交或回滚释放 app.orders 上的锁。"
    result, good, excluded = material(ledger, raw)
    assert aside not in good and aside in excluded
    assert "提交或回滚持锁事务" in good
    assert any(c.field == "actions[0].text" and c.original == aside and not c.replacement
               and c.evidence_ids == ("E1", "E3") for c in result.corrections)


@pytest.mark.parametrize("text", [
    "疑似连接池挂起，需回收 app.orders 的持锁连接。",
    "请处理（疑似阻塞源）的会话。",
    "联系应用核对 pid=139871（疑似是阻塞源），再回收连接。",
    "若根会话 pid=139871（疑似连接池挂起），让应用提交或回滚。",
    "核对 pid=139871 的状态（疑似连接池挂起），若属实就回收持锁连接。",
    "核对 pid=139871（疑似没有写入，可以安全回滚），请应用回滚事务。",
    "核对 pid=139871（疑似另一根因是外部接口超时），请应用回滚事务。",
    "核对 pid=139871（疑似是连接池卡住）后重启整个连接池。",
    "联系 pid=139871 对应应用核对原因（疑似故障需执行 SELECT pg_cancel_backend(139871)），再回收连接。",
    "联系 pid=139871 对应应用核对原因（疑似故障，建议 SET enable_seqscan = off），再回收连接。",
])
def test_hypothetical_target_condition_risk_or_operation_still_returns_the_submission(ledger, text):
    raw = judgment()
    raw["actions"][0]["text"] = text
    assert not prepare_submission(ledger, raw).result.ok


def test_action_risk_must_be_independent_of_an_incidental_guess(ledger):
    raw = judgment()
    raw["actions"][0].update(text="核对 pid=139871 的事务（疑似连接池挂起），请应用回滚持锁事务。",
                             risk_reason="基于上述假设可以安全回滚。")
    assert not prepare_submission(ledger, raw).result.ok


def test_partial_change_history_preserves_the_gap_and_the_same_object_risk(ledger):
    risk = replace(ledger.items[2], metric="rollback_observation", value={"pid": 139871, "write_locks": 5},
                   summary="根会话采样 pid=139871，持有 5 个写锁")
    changes = EvidenceItem("E6", "triage.changes", "近 24 小时：DDL 0 项 ｜ 统计/回收更新 0 表 ｜ GUC 参数变化未取数",
                           metric="observed_changes", category="change")
    sample = replace(ledger, items=ledger.items[:2] + (risk,) + ledger.items[3:] + (changes,),
                     query_text="更新卡住，核对锁链与近 24 小时变更")
    raw = judgment()
    raw["investigation_trace"] = {"excluded": [
        {"hypothesis":"配置变更", "evidence_id":"E6", "reason":"已排除配置变化"},
        {"hypothesis":"近期变更", "evidence_id":"E6", "reason":"已排除所有变更"},
        {"hypothesis":"窗口内 DDL", "evidence_id":"E6", "reason":"实测 DDL 0 项"}]}
    result, good, negative = material(sample, raw)
    assert "pid=139871，持有 5 个写锁" in good and "pid=178882" not in good
    assert "近 24 小时：DDL 0 项" in good and "GUC 参数变化未取数" in good and "仍待核对" in good
    trace = result.judgment.investigation_trace
    assert [ex.hypothesis for ex in trace.excluded] == ["窗口内 DDL"]
    assert all(f"已排除{claim}" not in good for claim in ("配置变化","所有变更"))
    assert all(any(c.field == f"investigation_trace.excluded[{i}]" and c.evidence_ids == ("E6",) for c in result.corrections)
               for i in (0, 1))
    raw["actions"][0]["evidence_ids"] = ["E1", "E4"]
    assert not prepare_submission(sample, raw).result.ok


def test_a_ddl_on_the_same_table_has_no_causal_timeline_link_by_itself(ledger):
    event = {"source":"change.recent_ddl", "objects":["app.orders"], "ts":"09:11", "summary":"DDL 变更: app.orders"}
    sample = replace(ledger, timeline=(event,))
    _, good, negative = material(sample, judgment())
    assert "09:11 DDL 变更" not in good and "09:11 DDL 变更" in negative


def test_missing_session_and_cross_instance_do_not_read_or_mutate_judgment(tmp_path, monkeypatch, capsys, ledger):
    from common import session
    from common.config import ConfigError
    from common.evidence import load_ledger
    script = Path(__file__).resolve().parents[1] / "skills/gaussdb-diagnose/scripts/diagnose.py"
    spec = importlib.util.spec_from_file_location("test_session_corrections", script)
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    monkeypatch.setenv("GSDB_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(session, "_selected", None)
    # CLI 会给子进程设置句柄。空串代表未选择，且允许夹具在变量原本不存在时也恢复环境。
    monkeypatch.setenv(session.ENV_HANDLE, "")
    path = tmp_path / "ledger.json"
    path.write_text(json.dumps(ledger.to_dict()))
    monkeypatch.setattr(cli.gconfig, "resolve", lambda _: (_ for _ in ()).throw(ConfigError("会话不存在")))
    for sub, before in (("render", True), ("merge-branches", False)):
        args = [sub, "--ledger", str(path)]
        switch = ["--session", "synthetic"]
        assert cli.main(switch + args if before else args + switch) == 2
        assert "会话不存在" in capsys.readouterr().err
    monkeypatch.setattr(cli.gconfig, "resolve", lambda _: None)
    monkeypatch.setattr(cli.ep_store, "instance_key_for", lambda _: "other")
    monkeypatch.setattr("sys.stdin", io.StringIO("[{}]"))
    assert cli.main(["merge-branches", "--ledger", str(path), "--session", "synthetic"]) == 2
    assert "不同实例" in capsys.readouterr().err and load_ledger(str(path)).items == ledger.items
