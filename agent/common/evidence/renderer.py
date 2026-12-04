"""单根因固定版式渲染器与 D3 硬降级渲染器。

核心约束:
  1. confirmed: 正文固定结构,应用视角与数据库机制只写在根因上,处置带量化风险与「需人工执行」,
     investigation_trace 绝不进正文(仅尾部提示可追问「看排查过程」);
  2. db_normal: 3–5 行极简版式;
  3. inconclusive: 固定三项(已确认到哪一步 / 还差哪一样证据 / 下一步仅 1 动作);
  4. healthy / issues_found: 三档健康巡检版式(观察项 ≤5 条);
  5. D3 降级: 第 3 次证据门仍不通过或超 45s 截止仍未证实时,统一走 render_degraded_inconclusive(),
     严格按「还不能确定根因」输出,绝不退化成候选列表或原始数据堆砌。
"""
from __future__ import annotations

import time
from typing import Any, List, Optional, Sequence

from ..kb import catalog as kbcatalog
from ..kb import citestyle
from .gate import GateViolation
from .ledger import EvidenceLedger
from .schema import ActionItem, StructuredJudgment

DEFAULT_RENDER_DEADLINE_S = 45.0
_PRIORITY_ORDER = {"P0": 0, "P1": 1, "P2": 2, "INFO": 3}
_OWNER_LABEL = {"app": "应用侧", "ops": "运维侧", "dba": "DBA 侧", "both": "应用+运维"}


def elapsed_since_start(ledger: EvidenceLedger, now: Optional[float] = None) -> float:
    if ledger.started_at <= 0:
        return 0.0
    cur = time.time() if now is None else float(now)
    return max(0.0, cur - ledger.started_at)


def is_past_render_deadline(
    ledger: EvidenceLedger,
    *,
    now: Optional[float] = None,
    deadline_s: float = DEFAULT_RENDER_DEADLINE_S,
) -> bool:
    """60 秒纪律:判断是否已到 45s 渲染截止线。"""
    return elapsed_since_start(ledger, now=now) >= float(deadline_s)


def _window_str(ledger: EvidenceLedger) -> str:
    w = ledger.eval_window or {}
    begin = str(w.get("begin") or "").strip()
    end = str(w.get("end") or "").strip()
    if begin and end:
        return "%s ~ %s" % (begin, end)
    return begin or end or "当前实时"


def _format_kb_cite(ref_id: str, sentence: str = "", *, note: str = "") -> str:
    if not ref_id:
        return ""
    if sentence:
        styled = citestyle.format_ref(ref_id, sentence, note=note)
        if styled:
            return styled
    return "〔引用 %s%s〕" % (ref_id, ("，" + note) if note else "")


def _format_action_line(act: ActionItem, *, catalog: Optional[kbcatalog.Catalog] = None) -> str:
    owner = _OWNER_LABEL.get(act.owner, act.owner)
    parts: List[str] = ["**[%s / %s]** %s" % (act.priority, owner, act.text)]
    if act.target:
        parts.append("对象：%s" % act.target)
    if act.kb_conditions:
        parts.append("适用条件：%s" % "；".join(act.kb_conditions))
    if act.risk is not None:
        r = act.risk
        r_bits = [b for b in (
            ("风险%s" % r.level) if r.level else "",
            r.lock_level,
            ("预计耗时 %s" % r.est_duration) if r.est_duration else "",
            ("回滚：%s" % r.rollback_cost) if r.rollback_cost else "",
            ("备机：%s" % r.replication_impact) if r.replication_impact else "",
        ) if b]
        if r_bits:
            parts.append("影响评估：%s" % "，".join(r_bits))
    if act.manual:
        parts.append("需人工执行")
    if act.evidence_ids:
        parts.append("依据[%s]" % ",".join(act.evidence_ids))
    if act.kb_ref_id:
        title = ""
        if catalog is not None:
            ent = catalog.find(act.kb_ref_id)
            if ent is not None:
                title = ent.title
        parts.append(_format_kb_cite(act.kb_ref_id, title))
    return "- " + " ｜ ".join(parts)


def _header_lines(ledger: EvidenceLedger, status_label: str) -> List[str]:
    lines = [
        "**实例**：%s ｜ **评估窗口**：%s ｜ **结论**：%s"
        % (ledger.env_summary or ledger.instance_key, _window_str(ledger), status_label)
    ]
    notes: List[str] = []
    if ledger.reliability_warnings:
        notes.append("数据可信度提醒：" + "；".join(ledger.reliability_warnings[:2]))
    if ledger.skipped_items:
        notes.append("单项降级：" + "；".join(ledger.skipped_items[:2]))
    if notes:
        lines.append("> " + " ｜ ".join(notes))
    return lines


def _render_confirmed(
    ledger: EvidenceLedger,
    judgment: StructuredJudgment,
    *,
    catalog: Optional[kbcatalog.Catalog] = None,
) -> str:
    rc = judgment.root_cause
    assert rc is not None
    lines = _header_lines(ledger, "已确证")
    lines.append("")
    lines.append("## 根因")
    ev_tag = "[%s]" % ",".join(rc.evidence_ids) if rc.evidence_ids else ""
    obj_tag = "（关键对象：%s）" % rc.primary_object if rc.primary_object else ""
    lines.append("**%s**%s %s" % (rc.title, obj_tag, ev_tag))
    lines.append("- **应用视角**：%s" % rc.app_view)
    lines.append("- **数据库机制**：%s" % rc.db_mechanism)

    sc = judgment.secondary_cause
    if sc is not None and sc.title:
        pct = ("（占比 %.0f%%）" % sc.contribution_pct) if sc.contribution_pct is not None else ""
        sev = "[%s]" % ",".join(sc.evidence_ids) if sc.evidence_ids else ""
        lines.append("- **次要诱因**：%s%s %s" % (sc.title, pct, sev))

    kb_ad = judgment.kb_adoption
    kb_bits: List[str] = []
    if kb_ad.precedent_matched and kb_ad.precedent_id:
        kb_bits.append("先例：%s" % _format_kb_cite(kb_ad.precedent_id, kb_ad.precedent_note or "历史同类已确认先例"))
    elif kb_ad.precedent_note:
        kb_bits.append("先例：%s" % kb_ad.precedent_note)
    if kb_ad.adopted_rule_ids:
        kb_bits.append("遵循规范：%s" % "、".join(kb_ad.adopted_rule_ids))
    if kb_ad.defect_verdict:
        kb_bits.append("已知缺陷：%s" % kb_ad.defect_verdict)
    if kb_ad.not_adopted_reason:
        kb_bits.append("未采用说明：%s" % kb_ad.not_adopted_reason)
    if kb_bits:
        lines.append("- **知识库核对**：" + " ｜ ".join(kb_bits))

    if judgment.actions:
        lines.append("")
        lines.append("## 处置")
        ordered = sorted(judgment.actions, key=lambda a: _PRIORITY_ORDER.get(a.priority, 9))
        for act in ordered:
            lines.append(_format_action_line(act, catalog=catalog))

    if judgment.observations:
        lines.append("")
        lines.append("## 观察项")
        for obs in judgment.observations[:5]:
            note = ("（%s）" % obs.note) if obs.note else ""
            lines.append("- %s：%s%s" % (obs.metric, obs.value, note))

    lines.append("")
    lines.append("如需查看本次排除的假设与排查细节，可追问「看排查过程」。")
    return "\n".join(lines).rstrip() + "\n"


def _render_db_normal(ledger: EvidenceLedger, judgment: StructuredJudgment) -> str:
    dn = judgment.db_normal
    assert dn is not None
    lines = [
        "**实例**：%s ｜ **评估窗口**：%s ｜ **结论**：数据库侧当前正常"
        % (ledger.env_summary or ledger.instance_key, _window_str(ledger)),
        "- **核对结论**：%s" % dn.summary,
    ]
    if dn.key_metrics:
        lines.append("- **关键指标**：%s" % "；".join(dn.key_metrics[:4]))
    if dn.handoff_direction:
        lines.append("- **建议排查方向**：%s" % dn.handoff_direction)
    return "\n".join(lines[:5]).rstrip() + "\n"


def _render_inconclusive(ledger: EvidenceLedger, judgment: StructuredJudgment) -> str:
    inc = judgment.inconclusive
    assert inc is not None
    lines = _header_lines(ledger, "还不能确定根因")
    lines.append("")
    lines.append("## 结论：还不能确定根因")
    lines.append("- **已确认到哪一步**：%s" % inc.confirmed_so_far)
    lines.append("- **还差哪一样证据**：%s" % inc.missing_evidence)
    lines.append("- **下一步**：%s" % inc.next_step)
    return "\n".join(lines).rstrip() + "\n"


def _render_health(
    ledger: EvidenceLedger,
    judgment: StructuredJudgment,
    *,
    catalog: Optional[kbcatalog.Catalog] = None,
) -> str:
    if judgment.status == "healthy":
        lines = _header_lines(ledger, "巡检正常")
        lines.append("")
        lines.append("核心运行指标、锁等待、慢 SQL 与空间状态均在正常基线内，未发现需立即干预的异常。")
        if judgment.observations:
            lines.append("")
            lines.append("## 观察项")
            for obs in judgment.observations[:5]:
                note = ("（%s）" % obs.note) if obs.note else ""
                lines.append("- %s：%s%s" % (obs.metric, obs.value, note))
        return "\n".join(lines).rstrip() + "\n"

    lines = _header_lines(ledger, "发现 %d 项待处理异常" % len(judgment.health_issues))
    lines.append("")
    lines.append("## 异常清单")
    ordered_issues = sorted(judgment.health_issues, key=lambda i: _PRIORITY_ORDER.get(i.severity, 9))
    for hi in ordered_issues:
        ev = ("[%s]" % ",".join(hi.evidence_ids)) if hi.evidence_ids else ""
        lines.append("- **[%s] %s** %s — 影响：%s ｜ 建议：%s" % (hi.severity, hi.title, ev, hi.impact, hi.action))
    if judgment.actions:
        lines.append("")
        lines.append("## 处置")
        for act in sorted(judgment.actions, key=lambda a: _PRIORITY_ORDER.get(a.priority, 9)):
            lines.append(_format_action_line(act, catalog=catalog))
    if judgment.observations:
        lines.append("")
        lines.append("## 观察项")
        for obs in judgment.observations[:5]:
            note = ("（%s）" % obs.note) if obs.note else ""
            lines.append("- %s：%s%s" % (obs.metric, obs.value, note))
    return "\n".join(lines).rstrip() + "\n"


def render_judgment(
    ledger: EvidenceLedger,
    judgment: StructuredJudgment,
    *,
    catalog: Optional[kbcatalog.Catalog] = None,
) -> str:
    """将已通过证据门的 StructuredJudgment 按固定版式渲染为 Markdown 正文。"""
    if judgment.status == "confirmed":
        return _render_confirmed(ledger, judgment, catalog=catalog)
    if judgment.status == "db_normal":
        return _render_db_normal(ledger, judgment)
    if judgment.status == "inconclusive":
        return _render_inconclusive(ledger, judgment)
    return _render_health(ledger, judgment, catalog=catalog)


def render_degraded_inconclusive(
    ledger: EvidenceLedger,
    violations: Sequence[GateViolation] = (),
    *,
    reason: str = "",
) -> str:
    """D3 硬降级模板:第 3 次校验仍不过或超 45s 截止仍未证实时使用。

    严格输出「还不能确定根因 + 已确认到哪一步 + 还差哪一样 + 一个下一步」,
    绝不罗列候选列表、绝不堆砌原始事实清单、绝不编造 P0/P1 结论。
    """
    measured = [it for it in ledger.items if it.kind == "measured" and it.confirmed]
    if measured:
        top = measured[:2]
        confirmed_so_far = "已完成首诊采集并核实 %d 条实测证据（如 [%s] %s）" % (
            len(measured), top[0].id, top[0].summary[:72],
        )
    else:
        confirmed_so_far = "已完成首诊连接与基础状态采集，但尚未获得可直接锁定根因的实测异常证据"

    if violations:
        missing = "；".join(dict.fromkeys(v.message[:64] for v in violations[:2]))
    elif reason:
        missing = reason
    else:
        missing = "在本次时间预算内尚未凑齐存在性、时间吻合、量级与因果闭环四项确证证据"

    if ledger.skipped_items:
        next_step = "在业务低峰或排查窗内先补采本次跳过的关键采集项（%s），再复核主因。" % ledger.skipped_items[0]
    else:
        next_step = "围绕上述缺失证据定向补查单条专项证据（如阻塞根会话详情或目标 SQL 实际执行计划），确认闭环后再行处置。"

    lines = _header_lines(ledger, "还不能确定根因")
    lines.append("")
    lines.append("## 结论：还不能确定根因")
    lines.append("- **已确认到哪一步**：%s" % confirmed_so_far)
    lines.append("- **还差哪一样证据**：%s" % missing)
    lines.append("- **下一步**：%s" % next_step)
    return "\n".join(lines).rstrip() + "\n"
