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

import re
import json
import time
from typing import Dict, List, Optional, Sequence

from ..reports import metric_text
from ..kb import catalog as kbcatalog
from ..kb import citestyle
from . import kb_policy
from .corrections import change_coverage
from .submission import prepare_submission
from .gate import GateViolation
from .grounding import _kb_context, _wait_times, duration_basis, entries, mentions, root_ids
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
    return elapsed_since_start(ledger, now=now) >= min(DEFAULT_RENDER_DEADLINE_S, float(deadline_s))


def _window_str(ledger: EvidenceLedger) -> str:
    w = ledger.eval_window or {}
    begin = str(w.get("begin") or "").strip()
    end = str(w.get("end") or "").strip()
    if begin and end:
        return "%s ~ %s" % (begin, end)
    return begin or end or "时段未记录"


def _format_kb_cite(ref_id, ledger, catalog) -> str:
    if not ref_id:
        return ""
    entry, hit = kb_policy.resolve_reference(ref_id, ledger, catalog)
    sentence = (entry.title if entry else "") or (hit or {}).get("title") or ref_id
    ref_id = entry.id if entry else (hit or {}).get("id", ref_id)
    styled = citestyle.format_ref(ref_id, sentence)
    if not styled:
        styled = f"<font color={citestyle.CUSTOMER_COLOR}>{sentence}</font>（知识库 {ref_id}）"
    return styled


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
        summary = metric_text(it.summary)
        details = []
        if it.value is not None and it.value != "":
            details.append(f"实测值={it.value}")
        if it.baseline is not None and it.baseline != "":
            details.append(f"基线={it.baseline}")
        if it.contribution_pct is not None:
            details.append(f"贡献占比={it.contribution_pct}%")
        if it.ts:
            details.append(f"采集时间={it.ts}")
        if it.objects:
            details.append("对象=" + "、".join(it.objects))
        lines.append(f"  - {summary}" + ("（" + "，".join(details) + "）" if details else ""))
    return lines


def _format_action_brief(act: ActionItem, ledger: EvidenceLedger, *, cause_title: str = "", catalog: Optional[kbcatalog.Catalog] = None) -> List[str]:
    owner = _OWNER_LABEL.get(act.owner, act.owner)
    rc_tag = ("，针对%s" % cause_title) if cause_title else ""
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
        basis = duration_basis(act, ledger)
        r_bits = [b for b in (
            ("风险%s" % r.level) if r.level else "",
            r.lock_level,
            ("预计耗时 %s（依据：%s）" % (r.est_duration, basis)) if basis else "",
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
    supporting = [item.summary for item in entries(act.evidence_ids, ledger) if item.summary]
    if supporting:
        details.append("实测依据=" + "；".join(supporting))
    if act.kb_ref_id:
        details.append("知识库出处=%s" % _format_kb_cite(act.kb_ref_id, ledger, catalog))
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


def _format_kb_brief(judgment: StructuredJudgment, ledger: EvidenceLedger, *, catalog: Optional[kbcatalog.Catalog] = None) -> List[str]:
    kb_ad = judgment.kb_adoption
    lines: List[str] = []
    if kb_ad.precedent_matched and kb_ad.precedent_id:
        cite = "；".join(_format_kb_cite(pid, ledger, catalog) for pid in kb_ad.matched_ids())
        if kb_ad.precedent_note:
            lines.append("- 先例核对：%s" % kb_ad.precedent_note)
        lines.append("- 命中同类先例（请保留上色出处）：%s" % cite)
        case_text = _kb_context(set(kb_ad.matched_ids()), ledger, catalog)
        if re.search(r"外部(?:接口|调用)", case_text) and "超时" in case_text:
            lines.append("- 历史案例中的外部接口超时属于该次事故。本次若要确认同一原因，需要核对当前事务的应用日志。")
    elif kb_ad.precedent_note:
        lines.append("- 先例核对：%s" % kb_ad.precedent_note)
    if kb_ad.adopted_rule_ids:
        rule_strs: List[str] = []
        for rid in kb_ad.adopted_rule_ids:
            rule_strs.append(_format_kb_cite(rid, ledger, catalog))
        lines.append("- 遵循规范（请保留上色出处并讲清来由）：%s" % "；".join(rule_strs))
    if kb_ad.defect_verdict:
        lines.append("- 已知缺陷核对：%s" % kb_ad.defect_verdict)
    if kb_ad.not_adopted_reason:
        sources = [p.get("id") for p in ledger.kb_hits.get("precedents", ())
                   if isinstance(p, dict) and p.get("id") and p.get("id") not in kb_ad.matched_ids()]
        citations = "、".join(_format_kb_cite(pid, ledger, catalog) for pid in sources)
        lines.append("- 未采用先例/规范说明：%s %s" % (kb_ad.not_adopted_reason, citations))
    return lines


def _partition_timeline(ledger, cited):
    objs = {obj for it in ledger.items if it.id in cited for obj in it.objects}
    related, other = [], []
    for event in ledger.timeline:
        eid = event.get("evidence_id")
        summary = str(event.get("summary") or event.get("event") or "")
        linked = eid in cited if eid else (objs.intersection(event.get("objects") or ())
                                            or any(mentions(summary, obj) for obj in objs))
        if not eid and str(event.get("source") or "").startswith("change."):
            # 同一张表的 DDL 时间点不能证明它造成了本轮阻塞。
            linked = any(it.id in cited and it.category == "change" and
                         (it.source == event.get("source") or summary in it.summary) for it in ledger.items)
        description = " ".join(str(v) for v in (event.get("ts"), summary) if v)
        if description:
            (related if linked else other).append(description)
    return related, other


_QUALIFIED_OBJ = re.compile(r"^[a-z_][a-z0-9_$]*\.[a-z_][a-z0-9_$]*$", re.I)
_PID_OBJ = re.compile(r"^(?:pid|sessionid|会话号?|进程号)\s*[=:：]?\s*(\d+)$", re.I)
_SQL_OBJ = re.compile(r"^(?:unique_)?sql_id\s*[=:：]?\s*(-?\d+)$", re.I)


def _active_object_sets(ledger, judgment, cited):
    """汇总已确证根因与所引证据自身的对象别名，避免将其重复写入「正文禁提」。"""
    exact, bare_tables, pids, sqls = set(), set(), set(), set()

    def _add(raw: str) -> None:
        token = str(raw or "").strip().lower()
        if not token:
            return
        exact.add(token)
        if _QUALIFIED_OBJ.fullmatch(token):
            bare_tables.add(token.rsplit(".", 1)[1])
        m = _PID_OBJ.fullmatch(token)
        if m:
            pids.add(m[1])
            exact.update((m[1], f"pid={m[1]}", f"sessionid={m[1]}"))
        elif re.fullmatch(r"-?\d+", token):
            if not token.startswith("-"):
                pids.add(token)
            sqls.add(token)
        sm = _SQL_OBJ.fullmatch(token)
        if sm:
            sqls.add(sm[1])
            exact.update((sm[1], f"sql_id={sm[1]}"))

    for it in ledger.items:
        if it.id in cited:
            for obj in it.objects:
                _add(obj)
    for rc in judgment.confirmed_root_causes():
        for part in re.split(r"[/、，,|]", rc.primary_object or ""):
            _add(part)
    for act in judgment.actions:
        for part in re.split(r"[/、，,|]", act.target or ""):
            _add(part)
    return exact, bare_tables, pids, sqls


def _is_active_obj(obj: str, exact, bare_tables, pids, sqls) -> bool:
    token = str(obj or "").strip().lower()
    if not token:
        return True
    if token in exact:
        return True
    if _QUALIFIED_OBJ.fullmatch(token):
        return False
    if token in bare_tables:
        return True
    m = _PID_OBJ.fullmatch(token)
    if m and m[1] in pids:
        return True
    sm = _SQL_OBJ.fullmatch(token)
    if sm and sm[1] in sqls:
        return True
    return False


def _excluded_brief(ledger, judgment, cited, unrelated_events):
    exact, bare_tables, pids, sqls = _active_object_sets(ledger, judgment, cited)
    names = []
    for it in ledger.items:
        if it.id in cited:
            continue
        if it.objects:
            kept = [o for o in it.objects if not _is_active_obj(o, exact, bare_tables, pids, sqls)]
            if kept:
                names.append("、".join(kept))
        elif it.summary:
            names.append(it.summary)
    names.extend(unrelated_events)
    names.extend(f"已排除 {ex.hypothesis}" for ex in judgment.investigation_trace.excluded if ex.hypothesis)
    if not names:
        return []
    return ["", "### 正文禁提的无关、未采用或已排除项", *("- " + n for n in dict.fromkeys(names))]


def _root_brief(rc, ev_map):
    obj_tag = ("｜对象=%s" % rc.primary_object) if rc.primary_object else ""
    imp_tag = ("｜影响=%s" % rc.impact) if rc.impact else ""
    lines = ["- %s%s%s" % (rc.title, obj_tag, imp_tag)]
    if rc.app_view and rc.app_view != rc.title:
        lines.append("  应用视角：%s" % rc.app_view)
    if rc.db_mechanism and rc.db_mechanism not in (rc.title, rc.app_view):
        lines.append("  数据库机制：%s" % rc.db_mechanism)
    if rc.mechanism:
        lines.append("  机制与版本/参数展开：%s" % rc.mechanism)
    if rc.evidence_points:
        lines.append("  模型补充数据解读：%s" % "；".join(rc.evidence_points))
    evidence = _format_evidence_detail(rc.evidence_ids + rc.confirm_check.all_ids(), ev_map)
    if evidence:
        lines.extend(["  实测数据（请写入正文并讲清与基线/预期的对比及因果关系）：", *evidence])
    return lines


_LOCK_AGE = re.compile(r"(?:事务已持续|等待方语句(?:最长)?已运行)\s*\d+(?:\.\d+)?\s*(?:毫秒|分钟|小时|秒|ms|s)(?![a-z])", re.I)


def _sample_wording(ledger, judgment):
    """从每条锁链本轮原文取值，把主体、计时起点和单位一起交给写作者。"""
    lines = []
    for root in judgment.confirmed_root_causes():
        rows = entries(root.evidence_ids + root.confirm_check.all_ids(), ledger)
        timed_locks = []
        for item in rows:
            if item.source != "triage.lock_chain":
                continue
            ages = _LOCK_AGE.findall(item.summary)
            if ages:
                target = item.objects[0] if item.objects else root.primary_object
                timed_locks.append("会话 %s 的这次采样可写「%s」。" % (target, "，".join(ages)))
        lines.extend(timed_locks)
        if timed_locks and not _wait_times(rows):
            lines.append("这组记录没有测得实际等锁时长。事务和语句均从各自开始时计时。")
    return list(dict.fromkeys(lines))


def _render_confirmed_brief(
    ledger: EvidenceLedger,
    judgment: StructuredJudgment,
    *,
    catalog: Optional[kbcatalog.Catalog] = None,
) -> str:
    roots: Sequence[RootCause] = judgment.confirmed_root_causes()
    ev_map = ledger.by_id()
    lines = _env_brief_lines(ledger, "已确证（共 %d 个核心根因）" % len(roots))

    lines.extend(["", "### 已确证核心根因（按影响排序，有几个讲几个）"])
    for rc in roots:
        lines.extend(_root_brief(rc, ev_map))

    if judgment.data_interpretation:
        lines.extend(["", "### 数据解读补充", judgment.data_interpretation])
    if judgment.mechanism_notes:
        lines.extend(["", "### 机制与环境行为补充", judgment.mechanism_notes])

    kb_lines = _format_kb_brief(judgment, ledger, catalog=catalog)
    if kb_lines:
        lines.extend(["", "### 知识库依据", *kb_lines])

    if judgment.actions:
        lines.extend(["", "### 建议要素（写成连贯自然段，不要逐项填表）"])
        ordered = sorted(judgment.actions, key=lambda a: _PRIORITY_ORDER.get(a.priority, 9))
        titles = {rc.id: rc.title for rc in roots}
        for act in ordered:
            lines.extend(_format_action_brief(act, ledger, cause_title=titles.get(act.root_cause_id, ""), catalog=catalog))

    root_evidence = {eid for rc in roots for eid in root_ids(rc)}
    cited = root_evidence | {eid for act in judgment.actions for eid in act.evidence_ids}
    cited.update(judgment.kb_adoption.rejected_precedent_evidence_ids)
    additional = [it.id for it in ledger.items if it.id in cited - root_evidence]
    if additional:
        lines.extend(["", "### 建议的补充实测依据", *_format_evidence_detail(additional, ev_map)])
    coverage, missing = change_coverage(ledger)
    if coverage and (re.search(r"变更|发布|上线|DDL|配置改动", ledger.query_text, re.I)
                     or any(b.branch_id.upper() in ("B_CHANGE", "CHANGES") for b in ledger.branches)
                     or any("CHANGE" in b.upper() for b in judgment.investigation_trace.branches_run)):
        lines.extend(["", "### 变更核查范围", "- %s。%s仍待核对。" % (coverage.summary.rstrip("。"), "、".join(missing))])
    related, other = _partition_timeline(ledger, cited)
    if related:
        lines.extend(["", "### 与根因相关的时间线", *("- " + v for v in related)])
    lines.extend(_excluded_brief(ledger, judgment, cited, other))
    lines.append("")
    lines.append("### 写作要求（请据此用自然语言写出最终回答，不要照抄本素材）")
    lines.append("- 骨架：用少量轻量小标题分块（如 **根因**、**止血（P0）**、**根治（P1）** 或 **优化建议（P1）**），按问题需要取舍，不必凑齐。")
    lines.append("- 口吻：像资深 DBA 跟同事讲明白，每块内写连贯的自然段落；严禁出现「怎么做：」「为什么是它：」「做完看：」「风险：」这类逐项标签。")
    lines.append("- 内容：把上面实测数字、基线/预期对比、因果链与机制讲透；每条建议自然写清做法、理由、做完看什么、代价/风险及「需人工执行」；事务年龄、等待方语句运行时间和实际等锁时长应各按原口径书写。没有应用日志时只建议排查外部调用。数字多需对比可用小表，合法维护语句用代码块。")
    lines.append("- 严禁：不写未确证猜测（「可能是」/候选列表）；不提与本次问题无关的其他发现或全景表；严禁写系统 SQL（如 pg_terminate_backend / pg_* / gs_*）。")
    if judgment.followup_prompt:
        followup = re.sub(r"[，,]?\s*(?:大约|约需|预计|约)\s*\d+(?:\.\d+)?\s*(?:分钟|秒)", "", judgment.followup_prompt)
        lines.append("- 可选收尾引导：%s" % followup)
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
            lines.extend(_format_evidence_detail([it.id], ledger.by_id()))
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
        lines.append("- 本次巡检未报告待处理异常。")
        measured = [it for it in ledger.items if it.kind == "measured" and it.confirmed]
        if measured:
            for it in measured[:6]:
                lines.extend(_format_evidence_detail([it.id], ev_map))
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
            lines.extend(_format_action_brief(act, ledger, catalog=catalog))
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
    corrections=None,
) -> str:
    """证据门校验通过后，生成供模型用自然语言撰写最终回答的写作素材（writing brief）。"""
    if corrections is None:
        submitted = prepare_submission(ledger, judgment, catalog=catalog)
        if not submitted.result.ok:
            return render_degraded_inconclusive(ledger, submitted.result.violations)
        judgment, corrections = submitted.judgment, submitted.corrections
    if judgment.status == "confirmed":
        brief = _render_confirmed_brief(ledger, judgment, catalog=catalog)
    elif judgment.status == "db_normal":
        brief = _render_db_normal_brief(ledger, judgment)
    elif judgment.status == "inconclusive":
        brief = _render_inconclusive_brief(ledger, judgment)
    else:
        brief = _render_health_brief(ledger, judgment, catalog=catalog)
    material, _, instructions = brief.partition("### 写作要求")
    if judgment.status != "confirmed":
        material += "\n".join(_format_kb_brief(judgment, ledger, catalog=catalog)) + "\n"
    if "### 正文禁提" not in material:
        material += "\n### 正文禁提的无关、未采用或已排除项\n"
    omitted = [c for c in corrections if c.original and c.original not in ("null", "[]", "{}")]
    if omitted:
        material += "\n以下提交原文未作为写作依据。只引用上方实测、知识原文和修正后的处置。\n"
        for c in omitted:
            material += "- " + json.dumps(c.original, ensure_ascii=False) + "（" + c.reason + "）\n"
    instructions += ("\n直接回答用户。正文中的对象、锁模式、参数状态和每个数字，只取本次通过回包"
                     "在「正文禁提」之前列出的事实与处置。草稿、退回项及其他单独采样的数值均不补回。\n")
    wording = _sample_wording(ledger, judgment)
    if wording:
        instructions += "\n".join(wording) + "\n"
    return metric_text(material.rstrip() + "\n\n### 写作要求" + instructions)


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
    confirmed_so_far = (f"本次已取得 {len(measured)} 条实测记录" if measured
                        else "本次没有可用于确证根因的实测记录")
    families = {v.rule.split(".")[0] for v in violations}
    if families.intersection(("gate4", "gate5")):
        missing = "还需要核对知识库原文及其适用条件"
        next_step = "请核对相关规范或案例的适用条件，再与本次实测对照。"
    elif "gate3" in families:
        missing = "现有证据不足以支持针对故障对象的处置"
        next_step = "请先复核故障对象与拟采取措施之间的关系。"
    else:
        missing = "还缺少能将具体对象与故障时段、影响联系起来的实测依据"
        next_step = "请补充故障时段对应对象的运行记录，以便核对因果关系。"

    env_str = metric_text(ledger.env_summary or ledger.instance_key)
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
