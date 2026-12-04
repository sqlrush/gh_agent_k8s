"""结构化判断(StructuredJudgment)数据模型 —— 模型提交给证据门的唯一契约。

全部使用不可变 frozen dataclass,支持 JSON dict 往返序列化。
五种合法状态:
  - confirmed: 已确证唯一根因
  - inconclusive: 证据不足,还不能确定根因(D3 固定 3 项 + 1 个下一步)
  - db_normal: 数据库侧指标正常,指向应用/网络/上游排查(3–5 行)
  - healthy: 巡检正常
  - issues_found: 巡检发现异常(三档健康版式)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Mapping, Optional, Tuple

VALID_STATUSES = ("confirmed", "inconclusive", "db_normal", "healthy", "issues_found")
VALID_PRIORITIES = ("P0", "P1", "P2", "INFO")
VALID_OWNERS = ("app", "ops", "dba", "both")


def _str_tuple(raw: Any) -> Tuple[str, ...]:
    if isinstance(raw, str):
        return (raw.strip(),) if raw.strip() else ()
    return tuple(str(x).strip() for x in (raw or ()) if str(x).strip())


def _opt_float(raw: Any) -> Optional[float]:
    if raw is None or str(raw).strip() == "":
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class ConfirmCheck:
    """确证四条件:存在性 / 时间吻合 / 量级贡献 / 因果闭环。"""
    exists_ids: Tuple[str, ...] = ()
    time_match_ids: Tuple[str, ...] = ()
    magnitude_ids: Tuple[str, ...] = ()
    chain_closed_ids: Tuple[str, ...] = ()

    def all_ids(self) -> Tuple[str, ...]:
        return self.exists_ids + self.time_match_ids + self.magnitude_ids + self.chain_closed_ids

    def to_dict(self) -> Dict[str, Any]:
        return {
            "exists_ids": list(self.exists_ids),
            "time_match_ids": list(self.time_match_ids),
            "magnitude_ids": list(self.magnitude_ids),
            "chain_closed_ids": list(self.chain_closed_ids),
        }

    @classmethod
    def from_dict(cls, data: Optional[Mapping[str, Any]]) -> "ConfirmCheck":
        d = data or {}
        return cls(
            exists_ids=_str_tuple(d.get("exists_ids")),
            time_match_ids=_str_tuple(d.get("time_match_ids")),
            magnitude_ids=_str_tuple(d.get("magnitude_ids")),
            chain_closed_ids=_str_tuple(d.get("chain_closed_ids")),
        )


@dataclass(frozen=True)
class RootCause:
    """唯一主根因(仅在 status=='confirmed' 时有效)。"""
    title: str
    app_view: str
    db_mechanism: str
    primary_object: str = ""
    evidence_ids: Tuple[str, ...] = ()
    confirm_check: ConfirmCheck = field(default_factory=ConfirmCheck)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "title": self.title,
            "app_view": self.app_view,
            "db_mechanism": self.db_mechanism,
            "primary_object": self.primary_object,
            "evidence_ids": list(self.evidence_ids),
            "confirm_check": self.confirm_check.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "RootCause":
        return cls(
            title=str(data.get("title") or "").strip(),
            app_view=str(data.get("app_view") or "").strip(),
            db_mechanism=str(data.get("db_mechanism") or "").strip(),
            primary_object=str(data.get("primary_object") or "").strip(),
            evidence_ids=_str_tuple(data.get("evidence_ids")),
            confirm_check=ConfirmCheck.from_dict(
                data.get("confirm_check") if isinstance(data.get("confirm_check"), Mapping) else None
            ),
        )


@dataclass(frozen=True)
class SecondaryCause:
    """已证实的次因(硬门槛:占比 ≥30% 且全引台账实测证据)。"""
    title: str
    contribution_pct: Optional[float] = None
    evidence_ids: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "title": self.title,
            "contribution_pct": self.contribution_pct,
            "evidence_ids": list(self.evidence_ids),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SecondaryCause":
        return cls(
            title=str(data.get("title") or "").strip(),
            contribution_pct=_opt_float(data.get("contribution_pct")),
            evidence_ids=_str_tuple(data.get("evidence_ids")),
        )


@dataclass(frozen=True)
class InconclusiveInfo:
    """证据不足固定三项(D3:不退化成候选列表)。"""
    confirmed_so_far: str
    missing_evidence: str
    next_step: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "confirmed_so_far": self.confirmed_so_far,
            "missing_evidence": self.missing_evidence,
            "next_step": self.next_step,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "InconclusiveInfo":
        return cls(
            confirmed_so_far=str(data.get("confirmed_so_far") or "").strip(),
            missing_evidence=str(data.get("missing_evidence") or "").strip(),
            next_step=str(data.get("next_step") or "").strip(),
        )


@dataclass(frozen=True)
class DbNormalInfo:
    """数据库侧正常时的精简说明(3–5 行)。"""
    summary: str
    key_metrics: Tuple[str, ...] = ()
    handoff_direction: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "summary": self.summary,
            "key_metrics": list(self.key_metrics),
            "handoff_direction": self.handoff_direction,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "DbNormalInfo":
        return cls(
            summary=str(data.get("summary") or "").strip(),
            key_metrics=_str_tuple(data.get("key_metrics")),
            handoff_direction=str(data.get("handoff_direction") or "").strip(),
        )


@dataclass(frozen=True)
class KbAdoption:
    """本地知识库采用、未采用说明与缺陷裁定。"""
    precedent_matched: bool = False
    precedent_id: str = ""
    precedent_note: str = ""
    adopted_rule_ids: Tuple[str, ...] = ()
    not_adopted_reason: str = ""
    defect_verdict: str = ""
    rejected_precedent_evidence_ids: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "precedent_matched": self.precedent_matched,
            "precedent_id": self.precedent_id,
            "precedent_note": self.precedent_note,
            "adopted_rule_ids": list(self.adopted_rule_ids),
            "not_adopted_reason": self.not_adopted_reason,
            "defect_verdict": self.defect_verdict,
            "rejected_precedent_evidence_ids": list(self.rejected_precedent_evidence_ids),
        }

    @classmethod
    def from_dict(cls, data: Optional[Mapping[str, Any]]) -> "KbAdoption":
        d = data or {}
        return cls(
            precedent_matched=bool(d.get("precedent_matched", False)),
            precedent_id=str(d.get("precedent_id") or "").strip(),
            precedent_note=str(d.get("precedent_note") or "").strip(),
            adopted_rule_ids=_str_tuple(d.get("adopted_rule_ids")),
            not_adopted_reason=str(d.get("not_adopted_reason") or "").strip(),
            defect_verdict=str(d.get("defect_verdict") or "").strip(),
            rejected_precedent_evidence_ids=_str_tuple(d.get("rejected_precedent_evidence_ids")),
        )


@dataclass(frozen=True)
class ActionRiskCard:
    """处置动作量化风险卡片(与 common.action_risk.ActionRisk 对齐)。"""
    level: str = ""
    lock_level: str = ""
    est_duration: str = ""
    rollback_cost: str = ""
    replication_impact: str = ""
    peer_review_required: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "level": self.level,
            "lock_level": self.lock_level,
            "est_duration": self.est_duration,
            "rollback_cost": self.rollback_cost,
            "replication_impact": self.replication_impact,
            "peer_review_required": self.peer_review_required,
        }

    @classmethod
    def from_dict(cls, data: Optional[Mapping[str, Any]]) -> Optional["ActionRiskCard"]:
        if not isinstance(data, Mapping) or not data:
            return None
        return cls(
            level=str(data.get("level") or "").strip(),
            lock_level=str(data.get("lock_level") or "").strip(),
            est_duration=str(data.get("est_duration") or "").strip(),
            rollback_cost=str(data.get("rollback_cost") or "").strip(),
            replication_impact=str(data.get("replication_impact") or "").strip(),
            peer_review_required=bool(data.get("peer_review_required", False)),
        )


@dataclass(frozen=True)
class ActionItem:
    """单条处置动作(严格过门 3 与 D6 四条件检查)。"""
    priority: str
    owner: str
    text: str
    evidence_ids: Tuple[str, ...] = ()
    target: str = ""
    manual: bool = True
    kb_ref_id: str = ""
    kb_conditions: Tuple[str, ...] = ()
    risk: Optional[ActionRiskCard] = None
    rollback: str = ""
    verify: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "priority": self.priority,
            "owner": self.owner,
            "text": self.text,
            "evidence_ids": list(self.evidence_ids),
            "target": self.target,
            "manual": self.manual,
            "kb_ref_id": self.kb_ref_id,
            "kb_conditions": list(self.kb_conditions),
            "risk": self.risk.to_dict() if self.risk else None,
            "rollback": self.rollback,
            "verify": self.verify,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ActionItem":
        return cls(
            priority=str(data.get("priority") or "P2").strip().upper(),
            owner=str(data.get("owner") or "app").strip().lower(),
            text=str(data.get("text") or "").strip(),
            evidence_ids=_str_tuple(data.get("evidence_ids")),
            target=str(data.get("target") or "").strip(),
            manual=bool(data.get("manual", True)),
            kb_ref_id=str(data.get("kb_ref_id") or "").strip(),
            kb_conditions=_str_tuple(data.get("kb_conditions")),
            risk=ActionRiskCard.from_dict(
                data.get("risk") if isinstance(data.get("risk"), Mapping) else None
            ),
            rollback=str(data.get("rollback") or "").strip(),
            verify=str(data.get("verify") or "").strip(),
        )


@dataclass(frozen=True)
class HealthIssue:
    """巡检异常条目(用于 status=='issues_found')。"""
    severity: str
    title: str
    impact: str
    action: str
    evidence_ids: Tuple[str, ...] = ()
    exemption_code: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "severity": self.severity,
            "title": self.title,
            "impact": self.impact,
            "action": self.action,
            "evidence_ids": list(self.evidence_ids),
            "exemption_code": self.exemption_code,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "HealthIssue":
        return cls(
            severity=str(data.get("severity") or "P2").strip().upper(),
            title=str(data.get("title") or "").strip(),
            impact=str(data.get("impact") or "").strip(),
            action=str(data.get("action") or "").strip(),
            evidence_ids=_str_tuple(data.get("evidence_ids")),
            exemption_code=str(data.get("exemption_code") or "").strip(),
        )


@dataclass(frozen=True)
class ObservationItem:
    """观察项(最多 5 条,不构成根因但可留待关注)。"""
    metric: str
    value: str
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"metric": self.metric, "value": self.value, "note": self.note}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ObservationItem":
        return cls(
            metric=str(data.get("metric") or "").strip(),
            value=str(data.get("value") or "").strip(),
            note=str(data.get("note") or "").strip(),
        )


@dataclass(frozen=True)
class ExcludedHypothesis:
    """被证伪的假设(仅入 investigation_trace,不进正文)。"""
    hypothesis: str
    evidence_id: str = ""
    reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "hypothesis": self.hypothesis,
            "evidence_id": self.evidence_id,
            "reason": self.reason,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ExcludedHypothesis":
        return cls(
            hypothesis=str(data.get("hypothesis") or "").strip(),
            evidence_id=str(data.get("evidence_id") or "").strip(),
            reason=str(data.get("reason") or "").strip(),
        )


@dataclass(frozen=True)
class InvestigationTrace:
    """排查过程存档(正文严禁展开,仅追问「看排查过程」时由 trace 子命令零连库输出)。"""
    triage_summary: str = ""
    branches_run: Tuple[str, ...] = ()
    excluded: Tuple[ExcludedHypothesis, ...] = ()
    kb_hits: Tuple[str, ...] = ()
    skipped_items: Tuple[str, ...] = ()
    timing_ms: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "triage_summary": self.triage_summary,
            "branches_run": list(self.branches_run),
            "excluded": [x.to_dict() for x in self.excluded],
            "kb_hits": list(self.kb_hits),
            "skipped_items": list(self.skipped_items),
            "timing_ms": self.timing_ms,
        }

    @classmethod
    def from_dict(cls, data: Optional[Mapping[str, Any]]) -> "InvestigationTrace":
        d = data or {}
        excl = tuple(
            ExcludedHypothesis.from_dict(x) for x in (d.get("excluded") or ())
            if isinstance(x, Mapping)
        )
        return cls(
            triage_summary=str(d.get("triage_summary") or "").strip(),
            branches_run=_str_tuple(d.get("branches_run")),
            excluded=excl,
            kb_hits=_str_tuple(d.get("kb_hits")),
            skipped_items=_str_tuple(d.get("skipped_items")),
            timing_ms=int(d.get("timing_ms") or 0),
        )


@dataclass(frozen=True)
class FollowupItem:
    """复查锚点(用于 diagnose.py recheck 定向只查 1–2 个原指标)。"""
    kind: str                       # lockwait / topsql / wait_event / table_bloat / session
    target: str                     # pid / sql_id / table_name / wait_class
    baseline_metric: str = ""
    baseline_value: Any = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "kind": self.kind,
            "target": self.target,
            "baseline_metric": self.baseline_metric,
            "baseline_value": self.baseline_value,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "FollowupItem":
        return cls(
            kind=str(data.get("kind") or "").strip().lower(),
            target=str(data.get("target") or "").strip(),
            baseline_metric=str(data.get("baseline_metric") or "").strip(),
            baseline_value=data.get("baseline_value"),
        )


@dataclass(frozen=True)
class StructuredJudgment:
    """模型提交给证据门的完整结构化判断。"""
    status: str
    root_cause: Optional[RootCause] = None
    secondary_cause: Optional[SecondaryCause] = None
    inconclusive: Optional[InconclusiveInfo] = None
    db_normal: Optional[DbNormalInfo] = None
    kb_adoption: KbAdoption = field(default_factory=KbAdoption)
    actions: Tuple[ActionItem, ...] = ()
    health_issues: Tuple[HealthIssue, ...] = ()
    observations: Tuple[ObservationItem, ...] = ()
    investigation_trace: InvestigationTrace = field(default_factory=InvestigationTrace)
    followups: Tuple[FollowupItem, ...] = ()
    extra_root_causes_count: int = 0   # 仅用于拦截模型非法提交 root_causes 多根因数组

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status,
            "root_cause": self.root_cause.to_dict() if self.root_cause else None,
            "secondary_cause": self.secondary_cause.to_dict() if self.secondary_cause else None,
            "inconclusive": self.inconclusive.to_dict() if self.inconclusive else None,
            "db_normal": self.db_normal.to_dict() if self.db_normal else None,
            "kb_adoption": self.kb_adoption.to_dict(),
            "actions": [a.to_dict() for a in self.actions],
            "health_issues": [h.to_dict() for h in self.health_issues],
            "observations": [o.to_dict() for o in self.observations],
            "investigation_trace": self.investigation_trace.to_dict(),
            "followups": [f.to_dict() for f in self.followups],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "StructuredJudgment":
        rc_raw = data.get("root_cause")
        sc_raw = data.get("secondary_cause")
        inc_raw = data.get("inconclusive")
        dn_raw = data.get("db_normal")
        extra_rc = 0
        if isinstance(data.get("root_causes"), list):
            extra_rc = len(data["root_causes"])
        return cls(
            status=str(data.get("status") or "").strip().lower(),
            root_cause=RootCause.from_dict(rc_raw) if isinstance(rc_raw, Mapping) else None,
            secondary_cause=SecondaryCause.from_dict(sc_raw) if isinstance(sc_raw, Mapping) else None,
            inconclusive=InconclusiveInfo.from_dict(inc_raw) if isinstance(inc_raw, Mapping) else None,
            db_normal=DbNormalInfo.from_dict(dn_raw) if isinstance(dn_raw, Mapping) else None,
            kb_adoption=KbAdoption.from_dict(
                data.get("kb_adoption") if isinstance(data.get("kb_adoption"), Mapping) else None
            ),
            actions=tuple(ActionItem.from_dict(x) for x in (data.get("actions") or ()) if isinstance(x, Mapping)),
            health_issues=tuple(
                HealthIssue.from_dict(x) for x in (data.get("health_issues") or ()) if isinstance(x, Mapping)
            ),
            observations=tuple(
                ObservationItem.from_dict(x) for x in (data.get("observations") or ()) if isinstance(x, Mapping)
            ),
            investigation_trace=InvestigationTrace.from_dict(
                data.get("investigation_trace") if isinstance(data.get("investigation_trace"), Mapping) else None
            ),
            followups=tuple(
                FollowupItem.from_dict(x) for x in (data.get("followups") or ()) if isinstance(x, Mapping)
            ),
            extra_root_causes_count=extra_rc,
        )
