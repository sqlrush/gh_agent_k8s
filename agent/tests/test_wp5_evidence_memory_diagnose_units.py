"""WP5 单元测试:通用证据台账、五道硬校验证据门(含 D3/D6)、单根因渲染、实例记忆与 D8 双层豁免、主诊 CLI 与 ops_cache 并发安全。"""
from __future__ import annotations

import concurrent.futures
import importlib.util
import json
import os
import pathlib
import stat
import sys
import time
from typing import Any, Dict, List, Optional

import pytest
import yaml

_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))

from common.evidence import (  # noqa: E402
    DEFAULT_RENDER_DEADLINE_S,
    MAX_BRANCH_BYTES,
    EvidenceItem,
    EvidenceLedger,
    StructuredJudgment,
    append_items,
    build_pack,
    from_triage_pack,
    is_past_render_deadline,
    load_latest,
    load_ledger,
    merge_branch_results,
    parse_branch_result,
    render_degraded_inconclusive,
    render_judgment,
    render_trace,
    save_ledger,
    save_pack,
    validate,
    with_retry_count,
)
from common.grmp import ops_cache  # noqa: E402
from common.kb import catalog as kbcatalog  # noqa: E402
from common.memory import (  # noqa: E402
    ACTION_ENFORCE,
    ACTION_EXEMPT,
    SOURCE_LOCAL,
    SOURCE_SHARED,
    Exemption,
    add_local_exemption,
    effective_exemptions,
    filter_exempted,
    load_memory,
    merge_exemptions,
    record_baseline_snapshot,
    record_conclusion,
    remove_local_exemption,
    render_exemption_template,
)
from common.triage import pack as tpack  # noqa: E402
from common.triage import time_model as tmodel  # noqa: E402
from common import timeline as tl  # noqa: E402


def _load_diagnose_module():
    path = _ROOT / "skills" / "gaussdb-diagnose" / "scripts" / "diagnose.py"
    spec = importlib.util.spec_from_file_location("wp5_diagnose_cli", str(path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_ledger(
    *,
    retry_count: int = 0,
    started_at: Optional[float] = None,
    kb_hits: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    extra_items: tuple = (),
) -> EvidenceLedger:
    base_items = (
        EvidenceItem(
            id="E1", source="triage.time_model", kind="measured", category="time_model",
            metric="LOCK_EVENT", value=78.5, contribution_pct=78.5,
            summary="主等待类 LOCK_EVENT 占比 78.5%，拐点 10:02:00", confirmed=True,
        ),
        EvidenceItem(
            id="E2", source="triage.lock_chain", kind="measured", category="lockwait",
            metric="waiters", value=24, objects=("pid=1001", "orders"),
            summary="根会话 pid=1001 处于 idle in transaction 阻塞 24 个会话", confirmed=True,
        ),
        EvidenceItem(
            id="E3", source="triage.sql_delta", kind="measured", category="sql_delta",
            metric="db_time", value=12000, contribution_pct=35.0, objects=("sql_8899",),
            summary="关联订单更新语句 sql_8899 耗时增幅 35%", confirmed=True,
        ),
        EvidenceItem(
            id="E4", source="model.guess", kind="inferred", category="guess",
            summary="猜测网络抖动引起事务未提交", confirmed=True,
        ),
        EvidenceItem(
            id="E5", source="triage.pending", kind="measured", category="pending",
            summary="未确认待复核记录", confirmed=False,
        ),
    ) + extra_items
    return EvidenceLedger(
        ledger_id="L-20261204-100500",
        instance_key="inst1__appdb",
        env_summary="GaussDB 505.2(集中式/A模式) 主库",
        eval_window={"begin": "10:00", "end": "10:10", "mode": "window"},
        started_at=time.time() if started_at is None else started_at,
        items=base_items,
        kb_hits=kb_hits or {"precedents": [], "rules": [], "runbooks": [], "defects": [], "docs": []},
        retry_count=retry_count,
    )


def _valid_confirmed_dict(**overrides: Any) -> Dict[str, Any]:
    base: Dict[str, Any] = {
        "status": "confirmed",
        "root_cause": {
            "title": "订单支付批处理长事务持锁未提交引发大面积行锁阻塞",
            "app_view": "支付回调服务在事务中调用外部 RPC 超时未提交，导致 orders 表热点行持续持锁。",
            "db_mechanism": "根会话 pid=1001 持有 RowExclusiveLock 并停留在 idle in transaction，导致 24 个并发更新排队等待。",
            "primary_object": "pid=1001 / orders",
            "evidence_ids": ["E1", "E2"],
            "confirm_check": {
                "exists_ids": ["E2"],
                "time_match_ids": ["E1"],
                "magnitude_ids": ["E1"],
                "chain_closed_ids": ["E2"],
            },
        },
        "kb_adoption": {
            "precedent_matched": False,
            "precedent_note": "本地知识库无匹配历史先例",
        },
        "actions": [
            {
                "priority": "P0",
                "owner": "dba",
                "root_cause_id": "RC1",
                "text": "与业务确认后由 DBA 断开阻塞根会话 pid=1001 以恢复排队写入",
                "target": "pid=1001",
                "why": "释放该空闲事务持有的行锁即可立即放行下游排队请求",
                "verify": "等锁会话数回到 0",
                "evidence_ids": ["E2"],
                "manual": True,
                "risk": {
                    "level": "中",
                    "lock_level": "释放 3 个写锁",
                    "est_duration": "5–15 秒",
                    "rollback_cost": "未提交修改回滚",
                    "replication_impact": "低",
                },
            },
            {
                "priority": "P1",
                "owner": "app",
                "root_cause_id": "RC1",
                "text": "将外部 RPC 调用移出数据库事务边界并缩短事务持有时间",
                "target": "payment-callback-service",
                "evidence_ids": ["E2"],
                "manual": True,
            },
        ],
        "investigation_trace": {
            "triage_summary": "主等待类 LOCK_EVENT 78.5%",
            "branches_run": ["B1:gaussdb-lockwait"],
            "excluded": [
                {"hypothesis": "磁盘 IO 瓶颈", "evidence_id": "E1", "reason": "IO 等待占比不足 2%"},
            ],
        },
        "followups": [
            {"kind": "lockwait", "target": "pid=1001", "baseline_metric": "waiters", "baseline_value": 24},
        ],
    }
    base.update(overrides)
    return base


def _make_catalog(entries: List[kbcatalog.Entry]) -> kbcatalog.Catalog:
    return kbcatalog.Catalog(entries=tuple(entries), topics=())


# ================================================================ 1. 证据台账与分支合并

def test_ledger_from_triage_pack_and_atomic_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("GSDB_HOME", str(tmp_path))
    pack = tpack.TriagePack(
        pack_id="P-01",
        instance_key="db1__biz",
        env_summary="GaussDB 505.2",
        eval_window={"begin": "now", "end": "now"},
        started_at=1700000000.0,
        elapsed_s=2.3,
        reliability=tl.ReliabilityInfo(warnings=("统计已重置",)),
        time_model=tmodel.TimeModelSummary(dominant_wait_class="LOCK_EVENT", dominant_pct=80.0),
        evidence=(tpack.TriageEvidence(id="E1", source="triage", category="lock", summary="阻塞 10 会话"),),
        skipped_items=("diag.sql_plan_drift: 跳过",),
    )
    ledger = from_triage_pack(pack, triage_summary="首诊摘要")
    assert ledger.started_at == 1700000000.0
    assert ledger.items[0].id == "E1"
    assert ledger.skipped_items == ("diag.sql_plan_drift: 跳过",)
    saved = save_ledger(ledger)
    assert stat.S_IMODE(saved.stat().st_mode) == 0o600
    reloaded = load_ledger("latest", instance_key="db1__biz")
    assert reloaded.ledger_id == "P-01" and reloaded.items[0].summary == "阻塞 10 会话"


def test_ledger_append_items_assigns_monotonic_ids():
    ledger = _make_ledger()
    updated = append_items(ledger, [
        EvidenceItem(id="", source="confirm", summary="补充确认1"),
        EvidenceItem(id="E1", source="confirm", summary="撞号自动续编"),
    ])
    assert len(ledger.items) == 5
    assert [it.id for it in updated.items[-2:]] == ["E6", "E7"]


def test_branch_result_under_limit_not_truncated():
    raw = {
        "branch_id": "B1",
        "skill": "gaussdb-lockwait",
        "status": "ok",
        "hypothesis_verdict": "supported",
        "summary": "根会话 pid=1001 持锁 120s",
        "evidence": [{"source": "lockwait", "summary": "阻塞 12 会话"}],
    }
    br = parse_branch_result(raw)
    assert not br.truncated
    assert br.branch_id == "B1" and len(br.evidence) == 1


def test_branch_result_over_1kb_is_hard_truncated():
    raw = {
        "branch_id": "B2",
        "skill": "gaussdb-sqltune",
        "status": "ok",
        "hypothesis_verdict": "supported",
        "summary": "超长摘要" * 400,
        "evidence": [{"source": "sqltune", "summary": "证据明细" * 200} for _ in range(10)],
    }
    br = parse_branch_result(raw)
    assert br.truncated is True
    assert br.raw_bytes > MAX_BRANCH_BYTES
    serialized = json.dumps(br.to_dict(), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    assert len(serialized) <= MAX_BRANCH_BYTES


def test_merge_branch_results_merges_branches_and_evidence():
    ledger = _make_ledger()
    merged = merge_branch_results(ledger, [
        {"branch_id": "B1", "skill": "gaussdb-lockwait", "summary": "确认锁源",
         "evidence": [{"summary": "根会话应用为 pay-svc", "category": "lockwait"}]},
        {"branch_id": "B2", "skill": "gaussdb-changes", "summary": "无 DDL",
         "evidence": [{"summary": "近 24h 无 DDL", "category": "change"}]},
    ])
    assert len(merged.branches) == 2
    assert len(merged.items) == len(ledger.items) + 2
    assert merged.items[-1].id == "E7"


def test_ledger_retention_caps_at_30_files(tmp_path, monkeypatch):
    monkeypatch.setenv("GSDB_HOME", str(tmp_path))
    for i in range(34):
        led = EvidenceLedger(ledger_id=f"L-{i:03d}", instance_key="cap__db", env_summary="x")
        p = save_ledger(led)
        os.utime(p, (1700000000 + i, 1700000000 + i))
    root = tmp_path / "evidence" / "cap__db"
    non_latest = [p for p in root.glob("*.json") if p.name != "latest.json"]
    assert len(non_latest) == 30


# ================================================================ 2. 证据门 — 门 1 & 门 2

def test_gate_passes_clean_confirmed_judgment():
    res = validate(_make_ledger(), StructuredJudgment.from_dict(_valid_confirmed_dict()))
    assert res.ok and res.violations == () and not res.must_degrade


def test_gate1_rejects_invalid_status():
    res = validate(_make_ledger(), StructuredJudgment.from_dict({"status": "maybe"}))
    assert not res.ok and any(v.rule == "gate1.status" for v in res.violations)


@pytest.mark.parametrize("bad_title", [
    "可能原因 1：锁等待；可能原因 2：CPU 不足",
    "候选原因包括慢 SQL 与表膨胀",
    "可能是长事务也可能是网络抖动",
    "原因可能是表膨胀导致",
])
def test_gate1_rejects_candidate_list_wording(bad_title):
    data = _valid_confirmed_dict()
    data["root_cause"]["title"] = bad_title
    res = validate(_make_ledger(), StructuredJudgment.from_dict(data))
    assert not res.ok and any(v.rule == "gate1.no_candidate_list" for v in res.violations)


def test_gate1_allows_multiple_confirmed_root_causes_and_enforces_four_conditions_and_action_link():
    """第十节：已确证核心根因有几个写几个，每个都须过四条件，且高优建议须指明对应 root_cause_id。"""
    multi_ok = {
        "status": "confirmed",
        "root_causes": [
            {
                "id": "RC1",
                "title": "根会话 pid=1001 空闲事务持锁阻塞 orders 更新",
                "primary_object": "pid=1001 / orders",
                "impact": "导致 24 个并发更新排队（占比约 78%）",
                "app_view": "支付回调事务未提交",
                "db_mechanism": "RowExclusiveLock 阻塞后续行更新",
                "evidence_ids": ["E1", "E2"],
                "confirm_check": {"exists_ids": ["E2"], "time_match_ids": ["E1"], "magnitude_ids": ["E1"], "chain_closed_ids": ["E2"]},
            },
            {
                "id": "RC2",
                "title": "订单查询语句 sql_8899 缺索引导致全表扫描",
                "primary_object": "sql_8899 / orders",
                "impact": "该语句耗时增幅 35%",
                "app_view": "订单列表按 customer_id 查询无索引",
                "db_mechanism": "全表扫描放大单次耗时与 IO",
                "evidence_ids": ["E3"],
                "confirm_check": {"exists_ids": ["E3"], "time_match_ids": ["E3"], "magnitude_ids": ["E3"], "chain_closed_ids": ["E3"]},
            },
        ],
        "kb_adoption": {"precedent_matched": False, "precedent_note": "本地知识库无匹配先例"},
        "actions": [
            {"priority": "P0", "owner": "dba", "root_cause_id": "RC1", "text": "与业务确认后由 DBA 断开 pid=1001", "evidence_ids": ["E2"], "manual": True},
            {"priority": "P1", "owner": "dba", "root_cause_id": "RC2", "text": "在 orders(customer_id) 在线建索引", "evidence_ids": ["E3"], "manual": True},
        ],
    }
    res_ok = validate(_make_ledger(), StructuredJudgment.from_dict(multi_ok))
    assert res_ok.ok, [v.to_dict() for v in res_ok.violations]

    # 第二个根因缺少确证四条件 -> 退回
    bad_rc2 = json.loads(json.dumps(multi_ok))
    bad_rc2["root_causes"][1]["confirm_check"]["chain_closed_ids"] = []
    r1 = validate(_make_ledger(), StructuredJudgment.from_dict(bad_rc2))
    assert not r1.ok and any(v.rule == "gate2.four_conditions" for v in r1.violations)

    # 多根因时建议未标 root_cause_id -> 退回
    bad_link = json.loads(json.dumps(multi_ok))
    bad_link["actions"][1]["root_cause_id"] = ""
    r2 = validate(_make_ledger(), StructuredJudgment.from_dict(bad_link))
    assert not r2.ok and any(v.rule == "gate3.action_unlinked_root" for v in r2.violations)


def test_gate1_secondary_cause_requires_measured_evidence_without_30pct_cap():
    ok_data = _valid_confirmed_dict(secondary_cause={
        "title": "热点订单查询索引缺失导致全表扫描", "contribution_pct": 18.0, "evidence_ids": ["E3"],
    })
    assert validate(_make_ledger(), StructuredJudgment.from_dict(ok_data)).ok

    inferred_ev = _valid_confirmed_dict(secondary_cause={
        "title": "猜测诱因", "contribution_pct": 40.0, "evidence_ids": ["E4"],
    })
    r2 = validate(_make_ledger(), StructuredJudgment.from_dict(inferred_ev))
    assert not r2.ok and any(v.rule == "gate1.secondary_evidence" for v in r2.violations)


def test_gate1_inconclusive_rules_and_limits():
    good = StructuredJudgment.from_dict({
        "status": "inconclusive",
        "inconclusive": {
            "confirmed_so_far": "已确认 LOCK_EVENT 占比 78.5%",
            "missing_evidence": "根会话 pid=1001 对应应用侧调用栈",
            "next_step": "调用 confirm --pid 1001 补查事务内历史语句",
        },
        "kb_adoption": {"precedent_matched": False, "precedent_note": "无匹配先例"},
        "actions": [{"priority": "P2", "owner": "dba", "text": "补查根会话事务明细"}],
    })
    assert validate(_make_ledger(), good).ok

    bad = StructuredJudgment.from_dict({
        "status": "inconclusive",
        "inconclusive": {"confirmed_so_far": "已查", "missing_evidence": "", "next_step": "再查"},
        "kb_adoption": {"precedent_matched": False, "precedent_note": "无匹配先例"},
        "actions": [
            {"priority": "P0", "owner": "dba", "text": "断开会话", "evidence_ids": ["E2"]},
            {"priority": "P2", "owner": "app", "text": "第二步"},
        ],
    })
    res = validate(_make_ledger(), bad)
    rules = {v.rule for v in res.violations}
    assert "gate1.inconclusive_fields" in rules
    assert "gate1.inconclusive_no_high" in rules
    assert "gate1.inconclusive_one_step" in rules


def test_gate1_db_normal_diag_no_observations_and_health_observations_cap():
    good = StructuredJudgment.from_dict({
        "status": "db_normal",
        "db_normal": {"summary": "DB_TIME 低于基线且无阻塞与慢 SQL", "handoff_direction": "排查网关与应用侧超时"},
        "kb_adoption": {"precedent_matched": False, "precedent_note": "无匹配先例"},
    })
    assert validate(_make_ledger(), good).ok

    # 诊断类附带无关观察项必须拦截
    diag_with_obs = _valid_confirmed_dict(observations=[{"metric": "t_quartz 死元组", "value": "10000"}])
    res_diag = validate(_make_ledger(), StructuredJudgment.from_dict(diag_with_obs))
    assert any(v.rule == "gate1.diag_no_unrelated_observations" for v in res_diag.violations)

    # 健康检查允许观察项，但超过 5 条仍拦截
    too_many_health_obs = StructuredJudgment.from_dict({
        "status": "healthy",
        "kb_adoption": {"precedent_matched": False, "precedent_note": "巡检正常"},
        "observations": [{"metric": f"m{i}", "value": "1"} for i in range(6)],
    })
    res_h = validate(_make_ledger(), too_many_health_obs)
    assert any(v.rule == "gate1.observations_cap" for v in res_h.violations)


def test_gate2_missing_any_of_four_conditions_is_rejected():
    for missing_key in ("exists_ids", "time_match_ids", "magnitude_ids", "chain_closed_ids"):
        data = _valid_confirmed_dict()
        data["root_cause"]["confirm_check"][missing_key] = []
        res = validate(_make_ledger(), StructuredJudgment.from_dict(data))
        assert not res.ok and any(v.rule == "gate2.four_conditions" for v in res.violations)


@pytest.mark.parametrize("bad_eid", ["E99", "E4", "E5"])
def test_gate2_rejects_missing_inferred_or_unconfirmed_evidence(bad_eid):
    data = _valid_confirmed_dict()
    data["root_cause"]["confirm_check"]["chain_closed_ids"] = [bad_eid]
    res = validate(_make_ledger(), StructuredJudgment.from_dict(data))
    assert not res.ok and any(v.rule == "gate2.measured_only" for v in res.violations)


# ================================================================ 3. 证据门 — 门 3 与 D6 四条件

def test_gate3_allows_more_than_three_linked_actions_and_blocks_bad_root_id():
    # 第十节取消 P0+P1<=3 数量死上限，只要均挂钩已确证根因并引实测证据即放行
    data = _valid_confirmed_dict(actions=[
        {"priority": "P1", "owner": "dba", "root_cause_id": "RC1", "text": f"动作{i}", "evidence_ids": ["E2"], "manual": True}
        for i in range(4)
    ])
    res_ok = validate(_make_ledger(), StructuredJudgment.from_dict(data))
    assert res_ok.ok, [v.to_dict() for v in res_ok.violations]

    # 挂钩不存在的根因编号 -> 拦截
    bad_ref = _valid_confirmed_dict(actions=[
        {"priority": "P0", "owner": "dba", "root_cause_id": "RC9", "text": "断开会话", "evidence_ids": ["E2"], "manual": True},
    ])
    res_bad = validate(_make_ledger(), StructuredJudgment.from_dict(bad_ref))
    assert any(v.rule == "gate3.action_unlinked_root" for v in res_bad.violations)


def test_gate3_rejects_obs_switch_and_sys_sql_in_high_actions():
    data = _valid_confirmed_dict(actions=[
        {"priority": "P1", "owner": "ops", "text": "需运维开启 track_stmt_stat_level 采集慢语句", "evidence_ids": ["E1"]},
        {"priority": "P0", "owner": "dba", "text": "执行 SELECT * FROM pg_stat_activity 核对会话", "evidence_ids": ["E2"]},
    ])
    res = validate(_make_ledger(), StructuredJudgment.from_dict(data))
    rules = {v.rule for v in res.violations}
    assert "gate3.no_obs_switch_in_high" in rules
    assert "gate3.no_sys_sql" in rules


def test_gate3_static_guc_policy_violation_still_blocked():
    data = _valid_confirmed_dict(actions=[
        {"priority": "P1", "owner": "ops", "text": "将 max_connections 调大到 5000", "evidence_ids": ["E1"]},
    ])
    res = validate(_make_ledger(), StructuredJudgment.from_dict(data))
    assert any(v.rule == "gate3.guc_policy" for v in res.violations)


def test_gate3_d6_unlisted_param_allowed_when_all_four_conditions_met():
    case_entry = kbcatalog.Entry(
        id="S1-20261001-PAY-01",
        type="case",
        title="开启 enable_nestloop 导致大表嵌套循环慢",
        summary="经验证在 505.2 版本上针对该报表语句评估调整 enable_nestloop 有效",
        file="cases/S1-20261001-PAY-01.md",
        verification="已确认",
        meta={
            "conclusion": "已确认",
            "versions": ["505.2"],
            "action_conditions": ["仅限报表批次会话", "需在业务低峰验证执行计划"],
            "expires_at": "2028-12-31",
        },
    )
    cat = _make_catalog([case_entry])
    data = _valid_confirmed_dict(actions=[
        {
            "priority": "P1",
            "owner": "dba",
            "text": "按先例在报表会话评估关闭 enable_nestloop 规避错误嵌套循环",
            "target": "report-batch",
            "evidence_ids": ["E3"],
            "manual": True,
            "kb_ref_id": "S1-20261001-PAY-01",
            "kb_conditions": ["仅限报表批次会话", "需在业务低峰验证执行计划"],
        }
    ])
    res = validate(
        _make_ledger(), StructuredJudgment.from_dict(data),
        env_profile={"version": "505.2.1"}, catalog=cat, today="2026-12-04",
    )
    assert res.ok, [v.to_dict() for v in res.violations]


def test_gate3_d6_blocks_model_invented_unlisted_param_without_kb_ref():
    data = _valid_confirmed_dict(actions=[
        {"priority": "P1", "owner": "dba", "text": "建议调大 shared_buffers 提升缓存命中", "evidence_ids": ["E1"], "manual": True},
    ])
    res = validate(_make_ledger(), StructuredJudgment.from_dict(data), env_profile={"version": "505.2"})
    assert any(v.rule == "gate3.guc_d6_no_ref" for v in res.violations)


def test_gate3_d6_blocks_official_docset_unconfirmed_superseded_expired_version_mismatch_and_missing_conds():
    # 1) 官方文档集 docset
    doc_entry = kbcatalog.Entry(
        id="PROD-505-001", type="product", title="shared_buffers 参数说明", summary="shared_buffers",
        file="docsets/g505/PROD-505-001.md", meta={"docset": "g505", "versions": "505.2"},
    )
    # 2) 推测案例
    spec_case = kbcatalog.Entry(
        id="S2-20261002-PAY-02", type="case", title="shared_buffers 推测案例", summary="shared_buffers",
        file="cases/S2.md", verification="推测", meta={"conclusion": "推测", "versions": "505.2"},
    )
    # 3) 已被取代案例
    sup_case = kbcatalog.Entry(
        id="S1-20250101-PAY-03", type="case", title="shared_buffers 旧做法", summary="shared_buffers",
        file="cases/S3.md", verification="已确认",
        meta={"conclusion": "已确认", "versions": "505.2", "superseded": [{"action": "调大"}], "current": 0},
    )
    # 4) 已过期案例
    exp_case = kbcatalog.Entry(
        id="S1-20250201-PAY-04", type="case", title="shared_buffers 过期做法", summary="shared_buffers",
        file="cases/S4.md", verification="已确认",
        meta={"conclusion": "已确认", "versions": "505.2", "expires_at": "2026-01-01"},
    )
    # 5) 版本不匹配(仅 503.*, 当前 505.2)
    ver_case = kbcatalog.Entry(
        id="S1-20260301-PAY-05", type="case", title="shared_buffers 503 先例", summary="shared_buffers",
        file="cases/S5.md", verification="已确认",
        meta={"conclusion": "已确认", "versions": "503.*"},
    )
    # 6) 合法条目但缺 manual / conditions / 参数无关
    good_norm = kbcatalog.Entry(
        id="GS-MEM-009", type="norm", title="shared_buffers 调整规范", summary="shared_buffers 仅限停机窗口调整",
        file="rules/mem.yaml", meta={"versions": "505.*", "action_conditions": ["仅限停机窗口执行"]},
    )
    unrelated = kbcatalog.Entry(
        id="GS-LCK-001", type="norm", title="锁超时规范", summary="缩短业务事务时长",
        file="rules/lck.yaml", meta={"versions": "505.*"},
    )
    cat = _make_catalog([doc_entry, spec_case, sup_case, exp_case, ver_case, good_norm, unrelated])

    cases = [
        ("PROD-505-001", True, ["停机窗口"], "gate3.guc_d6_source"),
        ("S2-20261002-PAY-02", True, ["停机窗口"], "gate3.guc_d6_unconfirmed_case"),
        ("S1-20250101-PAY-03", True, ["停机窗口"], "gate3.guc_d6_superseded"),
        ("S1-20250201-PAY-04", True, ["停机窗口"], "gate3.guc_d6_expired"),
        ("S1-20260301-PAY-05", True, ["停机窗口"], "gate3.guc_d6_version_mismatch"),
        ("GS-MEM-009", False, ["仅限停机窗口执行"], "gate3.guc_d6_manual_required"),
        ("GS-MEM-009", True, [], "gate3.guc_d6_conditions_missing"),
        ("GS-LCK-001", True, ["仅限停机窗口执行"], "gate3.guc_d6_param_unrelated"),
    ]
    for ref_id, manual, conds, expected_rule in cases:
        data = _valid_confirmed_dict(actions=[{
            "priority": "P1", "owner": "dba",
            "text": "调整 shared_buffers 缓解缓存抖动",
            "evidence_ids": ["E1"], "manual": manual,
            "kb_ref_id": ref_id, "kb_conditions": conds,
        }])
        res = validate(
            _make_ledger(), StructuredJudgment.from_dict(data),
            env_profile={"version": "505.2"}, catalog=cat, today="2026-12-04",
        )
        assert any(v.rule == expected_rule for v in res.violations), f"{ref_id} 未触发 {expected_rule}: {res.violations}"


# ================================================================ 4. 证据门 — 门 4 & 门 5

def test_gate4_high_score_precedent_not_adopted_requires_reason():
    ledger = _make_ledger(kb_hits={
        "precedents": [{"id": "S1-20260901-PAY-01", "conclusion": "已确认", "score": 0.82, "anti_patterns": []}],
        "rules": [], "runbooks": [], "defects": [], "docs": [],
    })
    res = validate(ledger, StructuredJudgment.from_dict(_valid_confirmed_dict()))
    assert any(v.rule == "gate4.precedent_not_adopted" for v in res.violations)

    data_ok = _valid_confirmed_dict()
    data_ok["kb_adoption"]["not_adopted_reason"] = "本例为外部 RPC 挂起所致，与先例批量作业锁冲突场景不同"
    assert validate(ledger, StructuredJudgment.from_dict(data_ok)).ok


def test_gate4_mandatory_rule_not_adopted_requires_reason():
    ledger = _make_ledger(kb_hits={
        "precedents": [],
        "rules": [{"id": "GS-OPS-001", "severity": "强制", "title": "禁止高峰执行大表 DDL"}],
        "runbooks": [], "defects": [], "docs": [],
    })
    res = validate(ledger, StructuredJudgment.from_dict(_valid_confirmed_dict()))
    assert any(v.rule == "gate4.rule_not_adopted" for v in res.violations)


def test_gate4_anti_pattern_blocks_unless_refuted_with_measured_evidence():
    ledger = _make_ledger(kb_hits={
        "precedents": [{
            "id": "S1-20260901-PAY-09", "conclusion": "已确认", "score": 0.85,
            "anti_patterns": ["禁止业务高峰执行 VACUUM FULL"],
        }],
        "rules": [], "runbooks": [], "defects": [], "docs": [],
    })
    data = _valid_confirmed_dict()
    data["kb_adoption"] = {"precedent_matched": True, "precedent_id": "S1-20260901-PAY-09", "precedent_note": "命中先例"}
    data["actions"] = [{
        "priority": "P1", "owner": "dba",
        "text": "建议立即对 orders 执行 VACUUM FULL 回收空间",
        "evidence_ids": ["E2"], "manual": True,
    }]
    res = validate(ledger, StructuredJudgment.from_dict(data))
    assert any(v.rule == "gate4.anti_pattern" for v in res.violations)

    # 用实测证据证伪先例并说明理由后放行
    data["kb_adoption"] = {
        "precedent_matched": False,
        "precedent_note": "已证伪该先例",
        "not_adopted_reason": "当前实测已处于停机维护窗，非业务高峰",
        "rejected_precedent_evidence_ids": ["E1"],
    }
    assert validate(ledger, StructuredJudgment.from_dict(data)).ok


def test_gate5_rejects_fabricated_kb_reference_id():
    data = _valid_confirmed_dict()
    data["kb_adoption"] = {"precedent_matched": True, "precedent_id": "S1-20990101-FAKE-99", "precedent_note": "伪造"}
    res = validate(_make_ledger(), StructuredJudgment.from_dict(data), catalog=_make_catalog([]))
    assert any(v.rule == "gate5.fake_kb_ref" for v in res.violations)


# ================================================================ 5. 渲染器、D3 降级、45s 截止与结论包

def test_render_confirmed_outputs_writing_brief_with_measured_numbers_and_hides_trace():
    ledger = _make_ledger()
    judgment = StructuredJudgment.from_dict(_valid_confirmed_dict())
    brief = render_judgment(ledger, judgment)
    assert "写作素材" in brief and "已确证核心根因" in brief
    assert "78.5%" in brief and "pid=1001" in brief and "24 个会话" in brief  # 展开台账实测数字而非仅编号
    assert "需人工执行" in brief and "释放 3 个写锁" in brief
    assert "不要照抄本素材" in brief and "逐项标签" in brief
    assert "看排查过程" in brief
    assert "磁盘 IO 瓶颈" not in brief  # investigation_trace 绝不进写作素材


def test_render_db_normal_writing_brief_contains_metrics_and_guidance():
    judgment = StructuredJudgment.from_dict({
        "status": "db_normal",
        "db_normal": {
            "summary": "数据库 CPU 与 DB_TIME 均处于日常基线，无阻塞与慢 SQL。",
            "key_metrics": ["DB_TIME=12ms/s", "活跃等待=0"],
            "handoff_direction": "建议排查应用连接池与上游网关超时。",
        },
        "kb_adoption": {"precedent_matched": False, "precedent_note": "无匹配先例"},
    })
    brief = render_judgment(_make_ledger(), judgment)
    assert "数据库侧正常" in brief and "DB_TIME=12ms/s" in brief and "应用连接池" in brief


def test_d3_retry_escalation_and_degraded_template():
    bad = StructuredJudgment.from_dict({"status": "confirmed", "kb_adoption": {"precedent_matched": False, "precedent_note": "无"}})
    r0 = validate(_make_ledger(retry_count=0), bad)
    r1 = validate(_make_ledger(retry_count=1), bad)
    r2 = validate(_make_ledger(retry_count=2), bad)
    assert not r0.must_degrade and not r1.must_degrade and r2.must_degrade

    md = render_degraded_inconclusive(_make_ledger(retry_count=2), r2.violations)
    assert "还不能确定根因" in md
    assert "已确认到这一步" in md and "还差关键证据" in md and "**下一步**" in md
    assert "可能原因 1" not in md and "P0" not in md


def test_45s_render_deadline_check():
    t0 = 1700000000.0
    led = _make_ledger(started_at=t0)
    assert not is_past_render_deadline(led, now=t0 + 44.9, deadline_s=DEFAULT_RENDER_DEADLINE_S)
    assert is_past_render_deadline(led, now=t0 + 45.0, deadline_s=DEFAULT_RENDER_DEADLINE_S)


def test_conclusion_pack_save_and_zero_db_trace(tmp_path, monkeypatch):
    monkeypatch.setenv("GSDB_HOME", str(tmp_path))
    ledger = _make_ledger()
    judgment = StructuredJudgment.from_dict(_valid_confirmed_dict())
    md = render_judgment(ledger, judgment)
    pack = build_pack(ledger, md, judgment=judgment)
    p = save_pack(pack)
    assert stat.S_IMODE(p.stat().st_mode) == 0o600
    latest = load_latest("inst1__appdb")
    assert latest is not None and latest.pack_id == pack.pack_id
    trace_md = render_trace(latest)
    assert "磁盘 IO 瓶颈" in trace_md and "pid=1001" in trace_md


# ================================================================ 6. 实例记忆与 D8 双层豁免

def test_instance_memory_records_conclusions_and_baselines(tmp_path, monkeypatch):
    monkeypatch.setenv("GSDB_HOME", str(tmp_path))
    ledger = _make_ledger()
    judgment = StructuredJudgment.from_dict(_valid_confirmed_dict())
    for i in range(4):
        p = build_pack(ledger, "md", judgment=judgment)
        p = type(p)(**{**p.__dict__, "pack_id": f"C-{i}"})
        record_conclusion("inst1__appdb", p, max_history=3)
    record_baseline_snapshot("inst1__appdb", {"db_time_ms": 120.5}, max_snapshots=2)
    record_baseline_snapshot("inst1__appdb", {"db_time_ms": 130.0}, max_snapshots=2)
    record_baseline_snapshot("inst1__appdb", {"db_time_ms": 140.0}, max_snapshots=2)

    mem = load_memory("inst1__appdb")
    assert [c.pack_id for c in mem.recent_conclusions] == ["C-3", "C-2", "C-1"]
    assert len(mem.baseline_snapshots) == 2 and mem.baseline_snapshots[0].metrics["db_time_ms"] == 140.0


def test_d8_shared_overrides_local_and_enforce_vetoes_local(tmp_path, monkeypatch):
    monkeypatch.setenv("GSDB_HOME", str(tmp_path / "state"))
    kb = tmp_path / "kb"
    (kb / "exemptions").mkdir(parents=True)
    (kb / "exemptions" / "shared.yaml").write_text(
        yaml.safe_dump({
            "exemptions": [
                {
                    "code": "dead_tuples", "object": "public.tmp_log", "action": "exempt",
                    "reason": "共享审批临时表豁免", "approved_by": "sec-dba", "expires_at": "2028-01-01",
                },
                {
                    "code": "missing_pk", "object": "public.orders", "action": "enforce",
                    "reason": "核心交易表严禁豁免无主键检查", "approved_by": "arch-team", "expires_at": "2028-01-01",
                },
                {
                    "code": "long_xact", "object": "*", "action": "enforce",
                    "reason": "全库收回长事务豁免", "approved_by": "ops-lead",
                },
                {
                    "code": "old_item", "object": "public.t1", "action": "exempt",
                    "reason": "已过期项", "expires_at": "2025-01-01",
                },
            ]
        }, allow_unicode=True),
        encoding="utf-8",
    )

    add_local_exemption("inst1__appdb", code="dead_tuples", obj="public.tmp_log", reason="本地旧理由", expires_at="2028-01-01")
    add_local_exemption("inst1__appdb", code="missing_pk", obj="public.orders", reason="本地想静默", expires_at="2028-01-01")
    add_local_exemption("inst1__appdb", code="long_xact", obj="public.pay", reason="本地想静默长事务", expires_at="2028-01-01")
    add_local_exemption("inst1__appdb", code="local_only", obj="public.stg", reason="仅本地有效", expires_at="2028-01-01")

    eff = effective_exemptions("inst1__appdb", kb_dir=kb, today="2026-12-04")
    by_key = {e.key(): e for e in eff}
    # 冲突以共享为准
    assert by_key[("dead_tuples", "public.tmp_log")].source == SOURCE_SHARED
    assert by_key[("dead_tuples", "public.tmp_log")].reason == "共享审批临时表豁免"
    # 共享 enforce 否决本地精确项与通配项
    assert ("missing_pk", "public.orders") not in by_key
    assert ("long_xact", "public.pay") not in by_key
    # 过期项自动失效
    assert ("old_item", "public.t1") not in by_key
    # 无冲突本地项保留
    assert by_key[("local_only", "public.stg")].source == SOURCE_LOCAL

    findings = [
        {"code": "dead_tuples", "object": "public.tmp_log"},
        {"code": "missing_pk", "object": "public.orders"},
        {"code": "local_only", "object": "public.stg"},
    ]
    active, exempted = filter_exempted(findings, eff)
    assert [f["code"] for f in active] == ["missing_pk"]
    assert len(exempted) == 2

    remove_local_exemption("inst1__appdb", code="local_only", obj="public.stg")
    eff2 = effective_exemptions("inst1__appdb", kb_dir=kb, today="2026-12-04")
    assert ("local_only", "public.stg") not in {e.key() for e in eff2}


def test_d8_exemption_template_is_valid_yaml():
    parsed = yaml.safe_load(render_exemption_template())
    assert isinstance(parsed, dict) and isinstance(parsed.get("exemptions"), list) and len(parsed["exemptions"]) >= 1


# ================================================================ 7. 主诊 CLI 与 ops_cache 线程安全

class _FakeRunner:
    def __init__(self, responses: Dict[str, List[Dict[str, Any]]]):
        self._responses = responses
        self.conn = None

    def run(self, name: str, params: Optional[Dict[str, Any]] = None, **_kw: Any):
        return list(self._responses.get(name, []))


def test_diagnose_cli_render_retry_and_d3_degrade_and_trace(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GSDB_HOME", str(tmp_path))
    cli_mod = _load_diagnose_module()
    ledger = _make_ledger(started_at=time.time())
    lpath = save_ledger(ledger)

    bad_file = tmp_path / "bad.json"
    bad_file.write_text(json.dumps({"status": "confirmed", "kb_adoption": {"precedent_matched": False, "precedent_note": "无"}}), encoding="utf-8")

    # 第 1 次退回 exit 2
    assert cli_mod.main(["render", "--ledger", str(lpath), "--judgment", str(bad_file)]) == 2
    assert load_ledger(str(lpath)).retry_count == 1
    # 第 2 次退回 exit 2
    assert cli_mod.main(["render", "--ledger", str(lpath), "--judgment", str(bad_file)]) == 2
    assert load_ledger(str(lpath)).retry_count == 2
    # 第 3 次触发 D3 降级模板 exit 0
    capsys.readouterr()
    assert cli_mod.main(["render", "--ledger", str(lpath), "--judgment", str(bad_file)]) == 0
    out = capsys.readouterr().out
    assert "还不能确定根因" in out
    latest = load_latest("inst1__appdb")
    assert latest is not None and latest.degraded is True

    # trace 零连库回放
    assert cli_mod.main(["trace", "--instance-key", "inst1__appdb"]) == 0
    trace_out = capsys.readouterr().out
    assert "排查过程回放" in trace_out and "已降级" in trace_out


def test_diagnose_cli_render_past_45s_deadline_degrades_immediately(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GSDB_HOME", str(tmp_path))
    cli_mod = _load_diagnose_module()
    ledger = _make_ledger(started_at=time.time() - 50.0, retry_count=0)
    lpath = save_ledger(ledger)
    bad_file = tmp_path / "bad.json"
    bad_file.write_text(json.dumps({"status": "confirmed", "kb_adoption": {"precedent_matched": False, "precedent_note": "无"}}), encoding="utf-8")

    assert cli_mod.main(["render", "--ledger", str(lpath), "--judgment", str(bad_file), "--deadline", "45"]) == 0
    out = capsys.readouterr().out
    assert "还不能确定根因" in out


def test_diagnose_cli_merge_branches_confirm_recheck_and_emergency(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GSDB_HOME", str(tmp_path))
    cli_mod = _load_diagnose_module()
    ledger = _make_ledger()
    lpath = save_ledger(ledger)

    # merge-branches
    br_file = tmp_path / "branches.json"
    br_file.write_text(json.dumps([{"branch_id": "B1", "skill": "gaussdb-lockwait", "summary": "ok", "evidence": [{"summary": "ev1"}]}]), encoding="utf-8")
    assert cli_mod.main(["merge-branches", "--ledger", str(lpath), "--input", str(br_file)]) == 0
    mb_out = json.loads(capsys.readouterr().out)
    assert mb_out["merged_branches"] == 1 and mb_out["added_evidence_count"] == 1

    # confirm --pid & --table
    fake_runner = _FakeRunner({
        "lockwait.root_clues": [{"row_kind": "session", "app_name": "pay-svc", "state": "idle in transaction", "dur_sec": 420}],
        "diag.xact_rollback_risk": [{"xact_sec": 420, "write_locks": 3, "held_locks": 5, "direct_waiters": 12, "used_mem_kb": 10240, "state": "idle in transaction", "usename": "appuser", "app_name": "pay-svc"}],
        "diag.table_impact": [{"table_name": "orders", "total_bytes": 2 * 1024**3, "n_dead_tup": 50000, "index_cnt": 4, "fk_in_cnt": 1, "fk_out_cnt": 0}],
        "emergency.snapshot_capture": [{"pid": 1001, "sessionid": 9001, "state": "idle in transaction"}],
        "lockwait.chain": [],
        "topsql.top_sql": [{"unique_sql_id": "777", "total_elapse_time": 9000}],
        "change.recent_ddl": [{"relname": "orders"}],
    })
    monkeypatch.setattr(cli_mod, "_resolve_runner_and_key", lambda _c, **_kw: (fake_runner, "inst1__appdb", None))

    assert cli_mod.main(["confirm", "--ledger", str(lpath), "--pid", "1001", "--table", "orders"]) == 0
    cf_out = json.loads(capsys.readouterr().out)
    assert len(cf_out["risks"]) == 2 and len(cf_out["added_evidence"]) == 3

    # 先写一份正常结论包以便 recheck
    good_file = tmp_path / "good.json"
    good_file.write_text(json.dumps(_valid_confirmed_dict()), encoding="utf-8")
    assert cli_mod.main(["render", "--ledger", str(lpath), "--judgment", str(good_file)]) == 0
    capsys.readouterr()

    # recheck: lockwait.chain 为空 -> 已恢复
    assert cli_mod.main(["recheck", "--instance-key", "inst1__appdb"]) == 0
    rc_out = capsys.readouterr().out
    assert "已恢复" in rc_out

    # emergency: 先留证落盘 + 止血快报
    assert cli_mod.main(["emergency"]) == 0
    em_out = capsys.readouterr().out
    assert "应急止血快报" in em_out and "留证文件" in em_out
    inc_files = list((tmp_path / "incidents").glob("*.json"))
    assert len(inc_files) == 1 and stat.S_IMODE(inc_files[0].stat().st_mode) == 0o600


def test_ops_cache_multithread_save_has_no_tmp_race(tmp_path, monkeypatch):
    """验证 WP3S 项 7 修复:同进程多线程并发写 ops_cache 临时文件名带线程 ID,无撞名竞争。"""
    monkeypatch.setenv("GSDB_HOME", str(tmp_path))
    errors: List[Exception] = []

    def worker(idx: int) -> None:
        try:
            for j in range(15):
                ops_cache.save("http://grmp", "", "/ops", "10.0.0.1", [{"cmd_name": f"c_{idx}_{j}"}])
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        futs = [pool.submit(worker, i) for i in range(12)]
        for f in futs:
            f.result()

    assert errors == []
    loaded = ops_cache.load("http://grmp", "", "/ops", "10.0.0.1")
    assert loaded and loaded[0]["cmd_name"].startswith("c_")
    leftovers = list((tmp_path / "grmp_ops").glob("*.tmp"))
    assert leftovers == []


# ================================================================ 8. 补充边界与健康/应急/首诊回归

def test_gate1_healthy_and_issues_found_validation_and_render():
    healthy = StructuredJudgment.from_dict({
        "status": "healthy",
        "kb_adoption": {"precedent_matched": False, "precedent_note": "巡检正常"},
        "observations": [{"metric": "连接使用率", "value": "35%"}],
    })
    assert validate(_make_ledger(), healthy).ok
    h_md = render_judgment(_make_ledger(), healthy)
    assert "巡检无待处理异常" in h_md and "连接使用率" in h_md

    issues_ok = StructuredJudgment.from_dict({
        "status": "issues_found",
        "health_issues": [
            {"severity": "P1", "title": "存在 24 个锁等待会话", "impact": "写入超时", "action": "核查 pid=1001", "evidence_ids": ["E2"]},
        ],
        "kb_adoption": {"precedent_matched": False, "precedent_note": "无匹配先例"},
    })
    assert validate(_make_ledger(), issues_ok).ok
    i_md = render_judgment(_make_ledger(), issues_ok)
    assert "待处理异常" in i_md and "存在 24 个锁等待会话" in i_md

    issues_bad = StructuredJudgment.from_dict({
        "status": "issues_found",
        "health_issues": [{"severity": "P1", "title": "无证据异常", "impact": "x", "action": "y", "evidence_ids": ["E99"]}],
        "kb_adoption": {"precedent_matched": False, "precedent_note": "无"},
    })
    assert any(v.rule == "gate1.issue_evidence" for v in validate(_make_ledger(), issues_bad).violations)


def test_gate3_p2_obs_switch_allowed_and_env_fact_in_p1_blocked():
    ok_p2 = _valid_confirmed_dict(actions=[
        {"priority": "P2", "owner": "ops", "text": "当前缺慢语句采集数据，需运维开启 track_stmt_stat_level 才能监控后续慢 SQL"},
    ])
    assert validate(_make_ledger(), StructuredJudgment.from_dict(ok_p2)).ok

    bad_env_fact = _valid_confirmed_dict(actions=[
        {"priority": "P1", "owner": "ops", "text": "当前环境为集中式主备架构", "evidence_ids": ["E1"]},
    ])
    res = validate(_make_ledger(), StructuredJudgment.from_dict(bad_env_fact))
    assert any(v.rule == "gate3.no_env_fact_in_high" for v in res.violations)


def test_gate3_d6_norm_and_runbook_allowed_and_unknown_env_version_blocked():
    rb = kbcatalog.Entry(
        id="RB-MEM-001", type="runbook", title="work_mem 与 enable_hashjoin 调优手册",
        summary="针对特定报表批处理可在会话级评估 enable_hashjoin", file="runbooks/RB-MEM-001.md",
        meta={"versions": "505.*", "action_conditions": ["仅限夜间报表会话"]},
    )
    cat = _make_catalog([rb])
    data = _valid_confirmed_dict(actions=[{
        "priority": "P1", "owner": "dba",
        "text": "参照手册在夜间报表会话评估调整 enable_hashjoin",
        "evidence_ids": ["E3"], "manual": True,
        "kb_ref_id": "RB-MEM-001", "kb_conditions": ["仅限夜间报表会话"],
    }])
    assert validate(_make_ledger(), StructuredJudgment.from_dict(data), env_profile={"version": "505.2"}, catalog=cat).ok
    # 缺失当前环境版本时不能瞎放行有版本限定的条目
    res_no_ver = validate(_make_ledger(), StructuredJudgment.from_dict(data), env_profile=None, catalog=cat)
    assert any(v.rule == "gate3.guc_d6_version_unknown" for v in res_no_ver.violations)


def test_gate3_high_action_without_measured_evidence_is_blocked():
    data = _valid_confirmed_dict(actions=[
        {"priority": "P0", "owner": "dba", "text": "断开会话", "evidence_ids": ["E4"]},
    ])
    res = validate(_make_ledger(), StructuredJudgment.from_dict(data))
    assert any(v.rule == "gate3.high_evidence" for v in res.violations)


def test_diagnose_cli_triage_creates_ledger_and_compact_summary(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GSDB_HOME", str(tmp_path))
    cli_mod = _load_diagnose_module()
    fake_runner = _FakeRunner({
        "lockwait.chain": [{"sessionid": "200", "block_sessionid": "100", "pid": 200, "block_pid": 100}],
        "health.long_xact": [],
        "topsql.top_sql": [{"unique_sql_id": "555", "total_elapse_time": 80000}],
    })
    monkeypatch.setattr(cli_mod, "_resolve_runner_and_key", lambda _c, **_kw: (fake_runner, "inst1__appdb", None))
    assert cli_mod.main(["triage", "--query", "锁等待超时"]) == 0
    out = capsys.readouterr().out
    assert "台账文件：" in out and "判断模板" in out and "confirm_check" in out
    assert len(out.encode("utf-8")) <= 2600


def test_triage_judgment_template_passes_gate_on_first_try(tmp_path, monkeypatch, capsys):
    """RULINGS 第六节 #1：首诊包输出的判断模板填入文字后应能一次通过证据门（retry_count=0）。"""
    monkeypatch.setenv("GSDB_HOME", str(tmp_path))
    cli_mod = _load_diagnose_module()
    fake_runner = _FakeRunner({
        "lockwait.chain": [{"sessionid": "200", "block_sessionid": "100", "pid": 200, "block_pid": 100}],
        "health.long_xact": [{"sessionid": "100", "pid": 100, "application_name": "order-api", "state": "idle in transaction"}],
        "topsql.top_sql": [{"unique_sql_id": "555", "total_elapse_time": 80000}],
    })
    monkeypatch.setattr(cli_mod, "_resolve_runner_and_key", lambda _c, **_kw: (fake_runner, "inst1__appdb", None))
    assert cli_mod.main(["triage", "--query", "下单卡住", "--format", "json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    tpl = payload["judgment_template"]
    assert tpl["status"] == "confirmed"
    assert tpl["root_causes"][0]["confirm_check"]["exists_ids"]
    assert tpl["kb_adoption"]["precedent_note"]

    # 直接按模板骨架填入具体诊断文本提交 render，应一次通过（exit 0，retry_count=0）
    tpl["root_causes"][0]["title"] = "根会话 pid=100 空闲事务持锁阻塞下单写入"
    tpl["root_causes"][0]["primary_object"] = "pid=100 / order-api"
    tpl["root_causes"][0]["app_view"] = "order-api 开启事务后未提交"
    tpl["root_causes"][0]["db_mechanism"] = "未提交行锁阻塞后续 UPDATE"
    tpl["actions"][0]["text"] = "请应用侧排查并重启 order-api 异常连接，需人工执行"
    jfile = tmp_path / "j.json"
    jfile.write_text(json.dumps(tpl, ensure_ascii=False), encoding="utf-8")
    assert cli_mod.main(["render", "--ledger", payload["ledger_file"], "--judgment", str(jfile)]) == 0
    rendered = capsys.readouterr().out
    assert "空闲事务持锁阻塞下单写入" in rendered and "写作素材" in rendered
    assert load_ledger(payload["ledger_file"]).retry_count == 0


def test_build_judgment_template_prefills_db_normal_and_kb_hits():
    from common import timeline as tl
    from common.triage import budget as tbudget, pack as tpack, summary as tsummary, time_model as tmodel

    p_norm = tpack.TriagePack(
        pack_id="P1", instance_key="inst__db", env_summary="5.0.3", eval_window={"begin": "now", "end": "now"},
        started_at=time.time(), elapsed_s=0.4, reliability=tl.ReliabilityInfo(),
        time_model=tmodel.TimeModelSummary(dominant_wait_class="OTHER", dominant_pct=0.0, db_time_ms=10.0),
        stop_decision=tbudget.StopDecision(should_stop=True, code=tbudget.STOP_DB_NORMAL, reason="数据库低负载"),
        evidence=(tpack.TriageEvidence(id="E1", source="triage.time_model", category="time_model", summary="低负载"),),
        kb_hits={"precedents": [{"id": "S2-20250120"}], "rules": [{"id": "GS-XACT-001"}], "defects": [], "runbooks": [], "docs": []},
    )
    tpl = tsummary.build_judgment_template(p_norm)
    assert tpl["status"] == "db_normal"
    assert tpl["kb_adoption"]["precedent_matched"] is True
    assert tpl["kb_adoption"]["precedent_id"] == "S2-20250120"
    assert tpl["kb_adoption"]["adopted_rule_ids"] == ["GS-XACT-001"]
    hint = tsummary.render_judgment_template(p_norm, "/tmp/led.json")
    assert "判断模板" in hint and "/tmp/led.json" in hint and "status=inconclusive" in hint


def test_diagnose_cli_recheck_reports_not_recovered_and_emergency_reports_blocker(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GSDB_HOME", str(tmp_path))
    cli_mod = _load_diagnose_module()
    ledger = _make_ledger()
    pack = build_pack(ledger, "md", judgment=StructuredJudgment.from_dict(_valid_confirmed_dict()))
    save_pack(pack)

    busy_runner = _FakeRunner({
        "lockwait.chain": [{"sessionid": "201", "block_sessionid": "101", "pid": 201, "block_pid": 101}],
        "emergency.snapshot_capture": [{"pid": 101, "sessionid": 101}],
        "topsql.top_sql": [{"unique_sql_id": "8899", "total_elapse_time": 9999}],
        "change.recent_ddl": [],
    })
    monkeypatch.setattr(cli_mod, "_resolve_runner_and_key", lambda _c, **_kw: (busy_runner, "inst1__appdb", None))
    assert cli_mod.main(["recheck", "--instance-key", "inst1__appdb"]) == 0
    assert "未完全恢复" in capsys.readouterr().out

    assert cli_mod.main(["emergency"]) == 0
    em_out = capsys.readouterr().out
    assert "阻塞源头" in em_out and "根会话" in em_out


def test_merge_exemptions_pure_function_precedence_and_expiry():
    s = [
        Exemption(code="c1", object="t1", reason="shared-r", source=SOURCE_SHARED, action=ACTION_EXEMPT, expires_at="2028-01-01"),
        Exemption(code="c2", object="t2", reason="shared-deny", source=SOURCE_SHARED, action=ACTION_ENFORCE),
        Exemption(code="c3", object="t3", reason="expired-shared", source=SOURCE_SHARED, action=ACTION_EXEMPT, expires_at="2024-01-01"),
    ]
    l = [
        Exemption(code="c1", object="t1", reason="local-r", source=SOURCE_LOCAL, action=ACTION_EXEMPT, expires_at="2028-01-01"),
        Exemption(code="c2", object="t2", reason="local-try", source=SOURCE_LOCAL, action=ACTION_EXEMPT, expires_at="2028-01-01"),
        Exemption(code="c3", object="t3", reason="local-live", source=SOURCE_LOCAL, action=ACTION_EXEMPT, expires_at="2028-01-01"),
        Exemption(code="c4", object="t4", reason="local-expired", source=SOURCE_LOCAL, action=ACTION_EXEMPT, expires_at="2025-01-01"),
    ]
    merged = merge_exemptions(s, l, today="2026-12-04")
    by_k = {e.key(): e for e in merged}
    assert by_k[("c1", "t1")].reason == "shared-r"
    assert ("c2", "t2") not in by_k
    assert by_k[("c3", "t3")].reason == "local-live"
    assert ("c4", "t4") not in by_k


def test_diagnose_resolve_runner_uses_config_resolve_for_profile_key(tmp_path, monkeypatch):
    """确认 diagnose._resolve_runner_and_key 在 runner 无 .conn 属性时也能通过 config.resolve 命中缓存环境档案。"""
    from common.config import Connection
    from common.env_profile.schema import EnvFingerprint, EnvProfile, VersionLayer
    from common.env_profile import store as ep_store

    monkeypatch.setenv("GSDB_HOME", str(tmp_path))
    cli_mod = _load_diagnose_module()
    conn = Connection(
        name="orderdb", type="opengauss", driver="grmp", host="grmp", port=8080,
        user="gaussdb", data_ip="10.0.0.9", database="postgres",
    )
    key = ep_store.instance_key_for(conn)
    prof = EnvProfile(
        instance_key=key,
        summary_line="openGauss 5.0.3（PG 兼容，主库）",
        fingerprint=EnvFingerprint(version_raw="openGauss 5.0.3"),
        version_layer=VersionLayer(product="openGauss", major="5.0", patch="5.0.3"),
    )
    ep_store.save_profile(prof)

    class _NoConnRunner:
        pass

    monkeypatch.setattr(cli_mod.access, "for_conn", lambda _c, **_kw: _NoConnRunner())
    monkeypatch.setattr(cli_mod.gconfig, "resolve", lambda _c: conn)
    _runner, got_key, got_prof = cli_mod._resolve_runner_and_key("")
    assert got_key == key
    assert got_prof is not None and "5.0.3" in got_prof.summary_line


def test_health_apply_exemptions_bidirectional_shared_and_enforce(tmp_path, monkeypatch):
    """RULINGS 第八节 #6：验证 health.apply_exemptions 双向生效——无豁免会报、共享豁免静默、共享 enforce 否决本地。"""
    from common.finding import Finding, Severity

    monkeypatch.setenv("GSDB_HOME", str(tmp_path / "state"))
    h_dir = _ROOT / "skills" / "gaussdb-health" / "scripts"
    # 与全仓其他技能（如 memanalyze/wdr）的同名 sibling 模块隔离 sys.modules
    for mod_name in ("health", "model", "report", "aggregate", "collectors", "counters", "thresholds", "window", "util", "render"):
        monkeypatch.delitem(sys.modules, mod_name, raising=False)
    monkeypatch.syspath_prepend(str(h_dir))
    spec = importlib.util.spec_from_file_location("wp5_health_mod", h_dir / "health.py")
    hmod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hmod)

    from model import DimResult, HealthEvidence
    from report import render_health

    def _make_ev():
        f = Finding(
            dimension="Dead Tuples", code="VACUUM_OVERDUE", severity=Severity.WARN,
            metric="死元组数 / 触发线", value="3000", threshold="350",
            evidence="app.t_quartz_noise：死元组 3000 已超过触发线 350；从未被 autovacuum 服务过。",
            skill="gaussdb-vacuum",
        )
        return HealthEvidence(
            conn="orderdb",
            dims=[DimResult(dimension="Dead Tuples & Bloat", findings=[f])],
            findings=[f],
            overall=Severity.WARN,
        )

    # 方向 1：无豁免时保留告警
    ev_none = _make_ev()
    assert hmod.apply_exemptions(ev_none, "orderdb", kb_dir=tmp_path / "empty_kb") == 0
    assert len(ev_none.findings) == 1 and ev_none.findings[0].code == "VACUUM_OVERDUE"
    assert ev_none.overall == Severity.WARN

    # 方向 2：挂载共享豁免时静默并降级 overall 为 OK
    kb = tmp_path / "kb"
    (kb / "exemptions").mkdir(parents=True)
    (kb / "exemptions" / "shared.yaml").write_text(
        yaml.safe_dump({
            "exemptions": [{
                "code": "VACUUM_OVERDUE", "object": "app.t_quartz_noise", "instance": "*",
                "action": "exempt", "reason": "定时调度队列小表每日重建，共享清单已豁免",
                "approved_by": "dba-team", "expires_at": "2028-12-31",
            }]
        }, allow_unicode=True),
        encoding="utf-8",
    )
    ev_shared = _make_ev()
    assert hmod.apply_exemptions(ev_shared, "orderdb", kb_dir=kb) == 1
    assert ev_shared.findings == [] and ev_shared.overall == Severity.OK
    assert len(ev_shared.exempted) == 1 and ev_shared.exempted[0]["object"] == "app.t_quartz_noise"
    md = render_health(ev_shared)
    assert "已按豁免清单静默 1 项" in md and "app.t_quartz_noise" in md

    # 方向 3：共享 enforce 否决本地豁免，告警重新报出
    add_local_exemption("orderdb", code="VACUUM_OVERDUE", obj="app.t_quartz_noise", reason="本地临时豁免", expires_at="2028-12-31")
    (kb / "exemptions" / "shared.yaml").write_text(
        yaml.safe_dump({
            "exemptions": [{
                "code": "VACUUM_OVERDUE", "object": "app.t_quartz_noise", "instance": "*",
                "action": "enforce", "reason": "强制收回豁免", "approved_by": "ops-lead",
            }]
        }, allow_unicode=True),
        encoding="utf-8",
    )
    ev_enforced = _make_ev()
    assert hmod.apply_exemptions(ev_enforced, "orderdb", kb_dir=kb) == 0
    assert len(ev_enforced.findings) == 1 and ev_enforced.overall == Severity.WARN


def test_env_profile_compat_fallback_from_settings_and_clean_summary_line():
    from common.config import Connection
    from common.env_profile import parsers as ep_parsers
    from common.env_profile.schema import ConfigLayer, EnvFingerprint, MonitorLayer
    from common.grmp.safe_call import SafeResult

    conn = Connection(name="orderdb", type="opengauss", driver="grmp", host="grmp", port=8080, user="gaussdb", database="postgres")
    fp = EnvFingerprint(version_raw="(openGauss 5.0.3 build x)", in_recovery=False)
    empty = SafeResult(script="probe", ok=True, rows=[])
    st_res = SafeResult(script="config.settings", ok=True, rows=[
        {"name": "sql_compatibility", "setting": "PG"},
        {"name": "lower_case_table_names", "setting": "0"},
    ])
    vl = ep_parsers.parse_version_layer(conn, fp, empty, empty, settings_res=st_res)
    assert vl.compat_mode == "PG" and vl.product == "openGauss" and vl.patch == "5.0.3"
    line = ep_parsers.build_summary_line(vl, ConfigLayer(), MonitorLayer(), alias="orderdb")
    assert line == "orderdb｜openGauss 5.0.3，PG 兼容，主库"


def test_triage_analyze_lock_chain_merges_pair_rows_for_app_name_and_wait_time():
    chain_rows = [{"sessionid": "200", "block_sessionid": "100", "pid": 200, "block_pid": 100}]
    pair_rows = [{
        "holder_pid": 100, "holder_sessionid": "100", "holder_app": "order-api",
        "holder_state": "idle in transaction", "holder_xact_age_s": 380,
        "waiter_pid": 200, "waiter_app": "checkout-svc", "waiter_wait_s": 35, "lock_object": "app.orders",
    }]
    ls = tpack.analyze_lock_chain(chain_rows, [], pair_rows)
    assert ls.total_waiters == 1 and len(ls.root_sessions) == 1
    r0 = ls.root_sessions[0]
    assert r0["app_name"] == "order-api" and r0["xact_age_s"] == 380 and r0["max_wait_s"] == 35
    assert r0["lock_object"] == "app.orders" and "checkout-svc" in r0["waiter_apps"]

