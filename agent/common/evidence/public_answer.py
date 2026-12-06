"""写作服务未生成有效正文时，交付本次校验通过的结论与建议。"""
from ..reports import metric_text
from .corrections import change_coverage
from .grounding import entries
from .renderer import _requested_plan_observation


def _sentence(text):
    return text.strip().rstrip("。；;") + "。" if text and text.strip() else ""


def _root_paragraph(root, ledger):
    subject = "（%s）" % root.primary_object if root.primary_object else ""
    facts = [root.title + subject]
    rows = entries(root.evidence_ids + root.confirm_check.all_ids(), ledger)
    for item in rows:
        if item.source == "triage.lock_chain" and item.metric == "root_waiters":
            facts.append(item.summary.partition("，持锁方语句")[0])
            break
    plan = _requested_plan_observation(ledger.query_text, rows)
    return "".join(_sentence(text) for text in (*facts, plan))


def _action_paragraph(action):
    approval = {"需要且待审批": "这项建议仍待审批", "已被驳回": "此项审批已被驳回，请勿执行",
                "需要且已取得": "这项建议已取得所需审批"}.get(action.approval, "")
    manual = "由%s人工执行" % action.executor if action.manual and action.executor != "未知" else ""
    conditions = "仅在%s时适用" % "、".join(action.kb_conditions) if action.kb_conditions else ""
    lead = " ".join(filter(None, (action.priority, action.role, action.text)))
    cautions = [approval, conditions, manual if action.approval != "已被驳回" else "", action.risk_reason]
    if action.risk:
        cautions.extend((action.risk.lock_level, action.risk.rollback_cost, action.risk.replication_impact))
    return _sentence(lead) + "".join(_sentence(text) for text in (*cautions, action.verify))


def render_public_answer(submission):
    """仅接收与台账绑定、通过证据门的提交，不采用自由说明或被丢弃的判断。"""
    if not submission.result.ok:
        raise ValueError("写作后备正文需要已通过校验的判断")
    ledger, judgment = submission.ledger, submission.judgment
    lines = []
    if judgment.status == "confirmed":
        lines.extend(_root_paragraph(root, ledger) for root in judgment.confirmed_root_causes())
        coverage, missing = change_coverage(ledger)
        if coverage and any(term in ledger.query_text for term in ("变更", "发布", "上线", "DDL", "配置改动")):
            lines.append(_sentence(coverage.summary) + "、".join(missing) + "仍待核对。")
    elif judgment.status == "inconclusive":
        inc = judgment.inconclusive
        lines.append("当前还不能确定根因。" + "".join(_sentence(v) for v in (
            inc.confirmed_so_far, inc.missing_evidence, inc.next_step)))
    elif judgment.status == "db_normal":
        data = judgment.db_normal
        lines.append("数据库侧正常。" + "".join(_sentence(v) for v in (
            data.summary, *data.key_metrics, data.handoff_direction)))
    elif judgment.status == "healthy":
        lines.append("本次巡检未发现需要处理的异常。")
    else:
        lines.extend(_sentence(" ".join((issue.severity, issue.title))) + _sentence(issue.impact) +
                     _sentence(issue.action) for issue in judgment.health_issues)
    lines.extend(_action_paragraph(action) for action in judgment.actions)
    return metric_text("\n\n".join(filter(None, (ledger.env_summary, *lines))))
