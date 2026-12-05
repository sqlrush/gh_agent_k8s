"""结合首诊观测与所问时段，判断数据可靠性、停止条件和后续分支。"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .. import timeline as tl
from . import budget, dispatch
from .candidates import candidate_causes, fact_question
from .changes import ChangesReport
from .sql_delta import SqlDeltaItem
from .time_model import TimeModelSummary

if TYPE_CHECKING:
    from .pack import LockChainSummary


@dataclass(frozen=True)
class TriageRequest:
    query_text: str
    intent: str
    tier: str
    session_handle: str
    wdr_requested: bool
    memory_pressure: bool
    begin_snap: Optional[int]
    end_snap: Optional[int]
    begin_time: str
    end_time: str
    has_snap: bool

    def eval_window(self):
        return {
            "begin": self.begin_time or (str(self.begin_snap) if self.has_snap else "now"),
            "end": self.end_time or (str(self.end_snap) if self.has_snap else "now"),
            "mode": "window" if self.has_snap or (self.begin_time and self.end_time) else "now",
        }

    def lock_window(self, snapshots):
        times = {str(row.get("snapshot_id")): row.get("end_ts") or row.get("start_ts") or ""
                 for row in snapshots}
        return (self.begin_time or times.get(str(self.begin_snap), ""),
                self.end_time or times.get(str(self.end_snap), ""))


@dataclass(frozen=True)
class Observations:
    time_model: TimeModelSummary
    locks: LockChainSummary
    sqls: Tuple[SqlDeltaItem, ...]
    changes: Optional[ChangesReport]
    reliability: tl.ReliabilityInfo
    kb_hits: Dict[str, List[Dict[str, Any]]]
    root_share: Optional[float]
    snapshots: Sequence[Mapping[str, Any]]
    live_queries_ok: bool
    skipped: List[str]
    stale_findings: Tuple[Dict[str, Any], ...]


def assess_reliability(request: TriageRequest, model: TimeModelSummary, change_report, env_profile, db_timezone):
    fingerprint = getattr(env_profile, "fingerprint", None)
    start_time = getattr(change_report, "start_time", "") or getattr(fingerprint, "start_time", "")
    stats_reset = getattr(change_report, "stats_reset", "") or getattr(fingerprint, "stats_reset", "")
    reliability = tl.assess_reliability(
        start_time=start_time, stats_reset_at=stats_reset, eval_begin=request.begin_time,
        eval_end=request.end_time, db_timezone=db_timezone,
    )
    model = replace(model, crosses_restart=reliability.crosses_restart)
    if model.counters_decreased and not reliability.crosses_restart:
        warning = "快照间累计计数倒退，窗口差值不可用。请核对统计重置与实例启动记录。"
        reliability = replace(reliability, warnings=reliability.warnings + (warning,))
    return model, reliability


def timeline_events(obs: Observations):
    events = list(obs.changes.timeline) if obs.changes else []
    model = obs.time_model
    if model.onset_ts:
        events.append(tl.make_event(
            model.onset_ts, source="triage.time_model", category="symptom", evidence_id="E1",
            summary="负载/等待拐点(%s, 峰值/基线=%.1fx)" % (model.onset_shape, model.peak_to_baseline_ratio),
        ))
    if obs.locks.root_sessions and obs.locks.root_sessions[0].get("xact_start"):
        root = obs.locks.root_sessions[0]
        events.append(tl.make_event(
            root["xact_start"], source="triage.lock_chain", category="blocker",
            summary="阻塞根会话 %s 事务启动" % root["pid"],
        ))
    return events


def _leading_cause(request, obs, business_sqls, compared, roots):
    model = obs.time_model
    lock_conflict = dispatch._has_lock_conflict_signals(
        locks=obs.locks, biz_sqls=business_sqls, chg=obs.changes, rel=obs.reliability,
        query_text=request.query_text, wdr_requested=request.wdr_requested, memory_pressure=request.memory_pressure,
    )
    compared_sql = bool(compared and not obs.locks.edge_count)
    if compared_sql:
        share = compared[0].delta_share_pct
        measure = "榜内正增量占比"
    else:
        share = (obs.root_share if model.source_kind == "derived" else model.dominant_pct) or 0.0
        measure = "活跃会话中等待该源头的占比"
    supported = bool(roots and not (model.crosses_restart or model.counters_decreased) and (
        (model.source_kind == "derived" and not lock_conflict)
        or (compared_sql and compared[0].driver in ("calls_surge", "both", "new_sql") and not request.wdr_requested)
    ))
    return share, measure, supported


def _candidate_branches(request, obs, business_sqls, abnormal, roots, past, quiet_now):
    # 空闲现场的累计排行不能指认当前的慢调用。窗口增量和题述中的查询仍可单独查证。
    locks = obs.locks
    allow_rank = (not quiet_now and not request.wdr_requested and
                  (request.has_snap or not locks.edge_count or re.search(r"查询|慢\s*SQL|报表", request.query_text, re.I)))
    sql_ids = tuple(sql.sql_id for sql in abnormal
                    if sql.delta_db_ms is not None or sql.driver == "baseline_unobserved" or allow_rank)
    begin, end = request.lock_window(obs.snapshots)
    return dispatch.infer_candidate_branches(
        session_handle=request.session_handle, query_text=request.query_text,
        lock_already_observed=bool(len(locks.root_sessions) == 1 and not locks.has_cycle
                                   and locks.root_sessions[0].get("state") and roots),
        dominant_wait_class=obs.time_model.dominant_wait_class,
        has_blocking_chain=bool(locks.root_sessions or locks.has_cycle) and not past,
        top_sql_ids=sql_ids, has_recent_changes=dispatch.related_change(
            locks=locks, biz_sqls=business_sqls, chg=obs.changes, rel=obs.reliability, query_text=request.query_text),
        has_kb_precedent=bool(obs.kb_hits.get("precedents") and re.search(r"先例|旧案|规范", request.query_text)),
        wdr_requested=request.wdr_requested, memory_pressure=request.memory_pressure,
        begin_snap=request.begin_snap, end_snap=request.end_snap, begin_time=begin, end_time=end,
    )


def plan_next(request: TriageRequest, obs: Observations, evidence, eval_window, *, past, elapsed_s, started_at, env):
    model = obs.time_model
    business_sqls = [sql for sql in obs.sqls if not sql.is_maintenance]
    compared = [sql for sql in business_sqls if sql.delta_db_ms is not None]
    sampled_load = (
        model.dominant_pct is not None and not model.db_normal_signal and model.source_kind == "measured"
        and model.cpu_time_ms is not None and model.db_time_ms and model.cpu_time_ms / model.db_time_ms >= 0.3
    )
    abnormal = [sql for sql in business_sqls if dispatch.sql_needs_check(sql, sampled_load=sampled_load)]
    roots = candidate_causes(evidence, query_text=request.query_text, eval_window=eval_window)
    share, measure, supported = _leading_cause(request, obs, business_sqls, compared, roots)
    quiet_now = (model.realtime_active_sessions == 0 and model.realtime_waiting_sessions == 0
                 and not obs.locks.edge_count and obs.live_queries_ok)
    branches = _candidate_branches(request, obs, business_sqls, abnormal, roots, past, quiet_now)
    normal = (model.db_normal_signal or quiet_now) and not abnormal and not roots and not branches
    gap = ""
    if (past or eval_window["mode"] == "window") and not (model.db_time_ms is not None or compared):
        if any(sql.driver == "baseline_unobserved" for sql in business_sqls):
            if not (branches or roots):
                gap = "已取得故障窗内的语句记录，基线缺少同一对象的完整样本，尚不能判断耗时变化或据此归因"
        else:
            gap = "首诊未取得覆盖所问故障时段的快照或语句记录，当前采样不能用于追溯"
    elif not (normal or branches or roots):
        gap = "本次采样不足以将报告的现象与数据库对象建立因果联系"
    stop = budget.evaluate_stop_rules(
        tier=request.tier, mode=request.intent, top_cause_share_pct=share, share_measure=measure,
        top_cause_confirmed=supported, db_normal_signal=normal, evidence_gap=gap,
        dominant_wait_class=model.dominant_wait_class, steps_used=1, elapsed_s=elapsed_s, skipped_items=obs.skipped,
    )
    plan = dispatch.build_dispatch_plan(
        intent="info" if fact_question(request.query_text) else request.intent, stop=stop,
        started_at=started_at, env=env, candidates=branches,
    )
    return roots, stop, plan
