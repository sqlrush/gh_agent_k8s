"""证据门写作素材生成器与 D3 硬降级输出器(对齐 RULINGS 第十/十一/十二节)。

定位变更(第十一/十二节):
  - 证据门只做判断校验并返回「写作素材(writing brief)」,最终回答由模型以资深 DBA 口吻自然写出;
  - 保留轻量小标题做骨架(如「根因」「止血（P0）」「根治（P1）」/「结论」「建议」「下一步」),
    每一块里面用连贯的自然段落写,严禁「怎么做：」「为什么是它：」「做完看：」「风险：」这类逐项填表标签;
  - 写作素材会把台账里被引用的实测数字与上下文一并展开,确保模型「把数据讲透」而不只输出 E1/E2 编号;
  - D3 降级:第 3 次证据门仍不通过或超 45s 截止仍未证实时,统一走 render_degraded_inconclusive(),
    严格按「还不能确定根因」收敛,绝不退化成候选列表或编造 P0/P1。
"""
from __future__ import annotations

import time
from typing import Dict, List, Optional, Sequence

from ..kb import catalog as kbcatalog
from ..kb import citestyle
from .gate import GateViolation
from .ledger import EvidenceItem, EvidenceLedger
from .schema import ActionItem, RootCause, StructuredJudgment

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


_INTERNAL_CODE_MAP = (
    ("LOCK_EVENT", "锁等待"),
    ("LWLOCK_EVENT", "轻量锁等待"),
    ("IO_EVENT", "磁盘 IO 等待"),
    ("DB_TIME", "数据库总耗时"),
    ("STOP_EXPLAINED", "主因已确证"),
    ("STOP_DB_NORMAL", "数据库侧正常"),
)


def _humanize_internal_codes(text: str) -> str:
    out = str(text or "")
    for code, label in _INTERNAL_CODE_MAP:
        out = out.replace(code, label)
    return out


def _format_evidence_detail(ev_ids: Sequence[str], ev_map: Dict[str, EvidenceItem]) -> List[str]:
    seen = set()
    lines: List[str] = []
    for eid in ev_ids:
        if eid in seen:
            continue
        seen.add(eid)
        it = ev_map.get(eid)
        if it is None:
            continue
        summary = _humanize_internal_codes(it.summary)
        val_part = ""
        if it.value is not None and str(it.value).strip() != "":
            val_s = _humanize_internal_codes(str(it.value).strip())
            if val_s not in summary:
                val_part = "（实测值=%s）" % val_s[:80]
        objs = [_humanize_internal_codes(o) for o in it.objects]
        obj_part = (" 对象=%s" % ",".join(objs)) if objs else ""
        lines.append("  - [%s] %s%s%s" % (it.id, summary, val_part, obj_part))
    return lines


def _format_action_brief(act: ActionItem, *, catalog: Optional[kbcatalog.Catalog] = None) -> List[str]:
    owner = _OWNER_LABEL.get(act.owner, act.owner)
    rc_tag = (" -> 对应根因 %s" % act.root_cause_id) if act.root_cause_id else ""
    role_tag = ("（%s）" % act.role) if act.role else ""
    head = "- [%s / %s%s]%s：%s" % (act.priority, owner, role_tag, rc_tag, act.text)
    out = [head]
    details: List[str] = []
    if act.target:
        details.append("目标对象=%s" % act.target)
    if act.why:
        details.append("选择理由=%s" % act.why)
    if act.verify:
        details.append("做完看什么=%s" % act.verify)
    if act.kb_conditions:
        details.append("适用条件=%s" % "；".join(act.kb_conditions))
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
            details.append("代价与风险=%s" % "，".join(r_bits))
    if act.risk_reason:
        details.append("风险说明=%s" % act.risk_reason)
    if act.rollback:
        details.append("回退=%s" % act.rollback)
    if act.manual:
        details.append("需人工执行")
    if act.evidence_ids:
        details.append("实测依据=%s" % ",".join(act.evidence_ids))
    if act.kb_ref_id:
        title = ""
        if catalog is not None:
            ent = catalog.find(act.kb_ref_id)
            if ent is not None:
                title = ent.title
        details.append("知识库出处=%s" % _format_kb_cite(act.kb_ref_id, title))
    if details:
        out.append("  要素：" + " ｜ ".join(details))
    return out


def _env_brief_lines(ledger: EvidenceLedger, status_label: str) -> List[str]:
    lines = [
        "【证据门校验通过｜写作素材】结论状态：%s" % status_label,
        "- 实例环境（须自然带入回答开头）：%s" % (ledger.env_summary or ledger.instance_key),
        "- 评估时段：%s" % _window_str(ledger),
    ]
    if ledger.reliability_warnings:
        lines.append("- 数据可信度提醒：%s" % "；".join(ledger.reliability_warnings[:2]))
    if ledger.skipped_items:
        lines.append("- 单项降级说明：%s" % "；".join(ledger.skipped_items[:2]))
    return lines


def _format_kb_brief(judgment: StructuredJudgment, *, catalog: Optional[kbcatalog.Catalog] = None) -> List[str]:
    kb_ad = judgment.kb_adoption
    lines: List[str] = []
    if kb_ad.precedent_matched and kb_ad.precedent_id:
        title = ""
        if catalog is not None:
            ent = catalog.find(kb_ad.precedent_id)
            if ent is not None:
                title = ent.title
        cite = _format_kb_cite(kb_ad.precedent_id, kb_ad.precedent_note or title or "历史同类已确认先例")
        lines.append("- 命中同类先例（请保留上色出处）：%s" % cite)
    elif kb_ad.precedent_note:
        lines.append("- 先例核对：%s" % kb_ad.precedent_note)
    if kb_ad.adopted_rule_ids:
        rule_strs: List[str] = []
        for rid in kb_ad.adopted_rule_ids:
            title = ""
            if catalog is not None:
                ent = catalog.find(rid)
                if ent is not None:
                    title = ent.title
            rule_strs.append(_format_kb_cite(rid, title) if title else rid)
        lines.append("- 遵循规范（请保留上色出处并讲清来由）：%s" % "；".join(rule_strs))
    if kb_ad.defect_verdict:
        lines.append("- 已知缺陷核对：%s" % kb_ad.defect_verdict)
    if kb_ad.not_adopted_reason:
        lines.append("- 未采用先例/规范说明：%s" % kb_ad.not_adopted_reason)
    return lines


def _render_confirmed_brief(
    ledger: EvidenceLedger,
    judgment: StructuredJudgment,
    *,
    catalog: Optional[kbcatalog.Catalog] = None,
) -> str:
    roots: Sequence[RootCause] = judgment.confirmed_root_causes()
    ev_map = ledger.by_id()
    lines = _env_brief_lines(ledger, "已确证（共 %d 个核心根因）" % len(roots))

    lines.append("")
    lines.append("### 已确证核心根因（按影响排序，有几个讲几个）")
    all_cited_ids: List[str] = []
    for rc in roots:
        obj_tag = ("｜对象=%s" % rc.primary_object) if rc.primary_object else ""
        imp_tag = ("｜影响=%s" % rc.impact) if rc.impact else ""
        lines.append("- [%s] %s%s%s" % (rc.id or "RC", rc.title, obj_tag, imp_tag))
        lines.append("  应用视角：%s" % rc.app_view)
        lines.append("  数据库机制：%s" % rc.db_mechanism)
        if rc.mechanism:
            lines.append("  机制与版本/参数展开：%s" % rc.mechanism)
        if rc.evidence_points:
            lines.append("  模型补充数据解读：%s" % "；".join(rc.evidence_points))
        rc_ids = list(rc.evidence_ids) + list(rc.confirm_check.all_ids())
        all_cited_ids.extend(rc_ids)
        ev_lines = _format_evidence_detail(rc_ids, ev_map)
        if ev_lines:
            lines.append("  实测数据（请写入正文并讲清与基线/预期的对比及因果关系）：")
            lines.extend(ev_lines)

    sc = judgment.secondary_cause
    if sc is not None and sc.title:
        pct = ("（占比 %.0f%%）" % sc.contribution_pct) if sc.contribution_pct is not None else ""
        lines.append("- [附加已确证根因] %s%s" % (sc.title, pct))
        lines.extend(_format_evidence_detail(sc.evidence_ids, ev_map))
        all_cited_ids.extend(sc.evidence_ids)

    if judgment.data_interpretation:
        lines.append("")
        lines.append("### 数据解读补充")
        lines.append(judgment.data_interpretation)
    if judgment.mechanism_notes:
        lines.append("")
        lines.append("### 机制与环境行为补充")
        lines.append(judgment.mechanism_notes)

    kb_lines = _format_kb_brief(judgment, catalog=catalog)
    if kb_lines:
        lines.append("")
        lines.append("### 知识库依据")
        lines.extend(kb_lines)

    if judgment.actions:
        lines.append("")
        lines.append("### 建议要素（写成连贯自然段，不要逐项填表）")
        ordered = sorted(judgment.actions, key=lambda a: _PRIORITY_ORDER.get(a.priority, 9))
        for act in ordered:
            lines.extend(_format_action_brief(act, catalog=catalog))
            all_cited_ids.extend(act.evidence_ids)

    # 附台账里未在根因块列出但被其他证据引用的实测数字(不带无关发现提示)
    extra_measured = [it for it in ledger.items if it.kind == "measured" and it.confirmed and it.id in set(all_cited_ids)]
    if not extra_measured and ledger.items:
        lines.append("")
        lines.append("### 台账实测摘要")
        for it in ledger.items[:5]:
            lines.append("- [%s] %s" % (it.id, it.summary))

    lines.append("")
    lines.append("### 写作要求（请据此用自然语言写出最终回答，不要照抄本素材）")
    lines.append("- 骨架：用少量轻量小标题分块（如 **根因**、**止血（P0）**、**根治（P1）** 或 **优化建议（P1）**），按问题需要取舍，不必凑齐。")
    lines.append("- 口吻：像资深 DBA 跟同事讲明白，每块内写连贯的自然段落；严禁出现「怎么做：」「为什么是它：」「做完看：」「风险：」这类逐项标签。")
    lines.append("- 内容：把上面实测数字、基线/预期对比、因果链与机制讲透；每条建议自然写清做法、理由、做完看什么、代价/风险及「需人工执行」；数字多需对比可用小表，合法维护语句用代码块。")
    lines.append("- 严禁：不写未确证猜测（「可能是」/候选列表）；不提与本次问题无关的其他发现或全景表；严禁写系统 SQL（如 pg_terminate_backend / pg_* / gs_*）。")
    if judgment.followup_prompt:
        lines.append("- 可选收尾引导：%s" % judgment.followup_prompt)
    else:
        lines.append("- 可选收尾：按需一句提示可追问「看排查过程」或继续定向深挖。")
    return "\n".join(lines).rstrip() + "\n"


def _render_db_normal_brief(ledger: EvidenceLedger, judgment: StructuredJudgment) -> str:
    dn = judgment.db_normal
    assert dn is not None
    lines = _env_brief_lines(ledger, "数据库侧正常")
    lines.append("")
    lines.append("### 核对事实")
    lines.append("- 结论：%s" % dn.summary)
    if dn.key_metrics:
        lines.append("- 关键实测指标：%s" % "；".join(dn.key_metrics))
    measured = [it for it in ledger.items if it.kind == "measured" and it.confirmed]
    if measured:
        lines.append("- 台账实测数据：")
        for it in measured[:5]:
            lines.append("  - [%s] %s" % (it.id, it.summary))
    if dn.handoff_direction:
        lines.append("- 建议排查方向：%s" % dn.handoff_direction)
    lines.append("")
    lines.append("### 写作要求")
    lines.append("- 用 **结论** 和 **建议** 轻量小标题（自然段落）写清「不是数据库的问题」、用上面的实测数字与耗时对比证明数据库侧正常，并给出指向应用/连接池/网络的下一步建议；禁止编造数据库侧 P0/P1 动作或无关发现。")
    return "\n".join(lines).rstrip() + "\n"


def _render_inconclusive_brief(ledger: EvidenceLedger, judgment: StructuredJudgment) -> str:
    inc = judgment.inconclusive
    assert inc is not None
    lines = _env_brief_lines(ledger, "还不能确定根因")
    lines.append("")
    lines.append("### 核对事实")
    lines.append("- 已确认到哪一步：%s" % inc.confirmed_so_far)
    lines.append("- 还差哪一样证据：%s" % inc.missing_evidence)
    lines.append("- 唯一下一步：%s" % inc.next_step)
    lines.append("")
    lines.append("### 写作要求")
    lines.append("- 用 **结论** 和 **下一步** 轻量小标题自然说清「现在还不能确定根因」以及缺失的证据和唯一的下一步动作；严禁猜列「可能是 A、可能是 B」候选原因，严禁输出 P0/P1 处置。")
    return "\n".join(lines).rstrip() + "\n"


def _render_health_brief(
    ledger: EvidenceLedger,
    judgment: StructuredJudgment,
    *,
    catalog: Optional[kbcatalog.Catalog] = None,
) -> str:
    ev_map = ledger.by_id()
    if judgment.status == "healthy":
        lines = _env_brief_lines(ledger, "巡检无待处理异常")
        lines.append("")
        lines.append("### 核对事实")
        lines.append("- 核心运行指标、锁等待、慢 SQL 与空间状态均在正常范围内，无须立即处理的异常。")
        measured = [it for it in ledger.items if it.kind == "measured" and it.confirmed]
        if measured:
            for it in measured[:6]:
                lines.append("- [%s] %s" % (it.id, it.summary))
        if judgment.observations:
            lines.append("")
            lines.append("### 可留意但不用处理的观察项")
            for obs in judgment.observations[:5]:
                note = ("（%s）" % obs.note) if obs.note else ""
                lines.append("- %s：%s%s" % (obs.metric, obs.value, note))
        lines.append("")
        lines.append("### 写作要求")
        lines.append("- 巡检无问题时可以不用小标题，用两三段自然的话交代环境、报出关键健康数字，若有观察项一句带过即可；不铺全景表，不提已豁免项。")
        return "\n".join(lines).rstrip() + "\n"

    lines = _env_brief_lines(ledger, "巡检发现 %d 项待处理异常" % len(judgment.health_issues))
    lines.append("")
    lines.append("### 待处理异常（按严重程度排序）")
    ordered_issues = sorted(judgment.health_issues, key=lambda i: _PRIORITY_ORDER.get(i.severity, 9))
    for hi in ordered_issues:
        lines.append("- [%s] %s ｜ 影响：%s ｜ 建议：%s" % (hi.severity, hi.title, hi.impact, hi.action))
        lines.extend(_format_evidence_detail(hi.evidence_ids, ev_map))
    if judgment.actions:
        lines.append("")
        lines.append("### 建议要素")
        for act in sorted(judgment.actions, key=lambda a: _PRIORITY_ORDER.get(a.priority, 9)):
            lines.extend(_format_action_brief(act, catalog=catalog))
    if judgment.observations:
        lines.append("")
        lines.append("### 观察项（最多 5 条）")
        for obs in judgment.observations[:5]:
            note = ("（%s）" % obs.note) if obs.note else ""
            lines.append("- %s：%s%s" % (obs.metric, obs.value, note))
    lines.append("")
    lines.append("### 写作要求")
    lines.append("- 用轻量小标题（如 **核心异常**、**处置建议**、**可留意项**）自然分段写清每个异常的实测数据、影响与处理要点，不要逐项填表、不要铺满全景清单、不要报已豁免项；严禁系统 SQL。")
    return "\n".join(lines).rstrip() + "\n"


def render_writing_brief(
    ledger: EvidenceLedger,
    judgment: StructuredJudgment,
    *,
    catalog: Optional[kbcatalog.Catalog] = None,
) -> str:
    """证据门校验通过后，生成供模型用自然语言撰写最终回答的写作素材（writing brief）。"""
    if judgment.status == "confirmed":
        return _render_confirmed_brief(ledger, judgment, catalog=catalog)
    if judgment.status == "db_normal":
        return _render_db_normal_brief(ledger, judgment)
    if judgment.status == "inconclusive":
        return _render_inconclusive_brief(ledger, judgment)
    return _render_health_brief(ledger, judgment, catalog=catalog)


# 向后兼容函数名：证据门改定位后 render_judgment 直接返回写作素材
render_judgment = render_writing_brief


def render_degraded_inconclusive(
    ledger: EvidenceLedger,
    violations: Sequence[GateViolation] = (),
    *,
    reason: str = "",
) -> str:
    """D3 硬降级输出:第 3 次校验仍不过或超 45s 截止仍未证实时使用。

    以轻量小标题「结论 / 下一步」自然表达「还不能确定根因 + 已确认到哪一步 + 还差哪一样 + 一个下一步」,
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

    env_str = ledger.env_summary or ledger.instance_key
    win_str = _window_str(ledger)
    lines = [
        "**结论**",
        "",
        "当前还不能确定根因（%s，评估时段 %s）。已确认到这一步：%s；目前还差关键证据：%s。"
        % (env_str, win_str, confirmed_so_far, missing),
        "",
        "**下一步**",
        "",
        next_step,
    ]
    return "\n".join(lines).rstrip() + "\n"
