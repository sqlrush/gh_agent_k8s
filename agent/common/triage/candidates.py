"""从同一次台账的已核实记录分组，选择键就是该原因的直接证据编号。"""
from __future__ import annotations

import re

from .dispatch import explicit_select


_PAST_WINDOW = re.compile(
    r"昨(?:日|天|晚|夜|晨|早)|前天|上(?:周|星期|个月|月)|刚才|当时|故障时段|"
    r"\d{1,2}[:：]\d{2}\s*(?:至|到|[-~～—])\s*\d{1,2}[:：]\d{2}|"
    r"\d{4}[-年]\d{1,2}[-月]\d{1,2}|\b(?:yesterday|last night)\b", re.I,
)
_ONGOING = re.compile(r"一直到现在|至今仍|目前仍|现在(?:仍|还|依然)|直到现在|此刻仍")
_RELATION = r"[a-z_][a-z0-9_$]*\.[a-z_][a-z0-9_$]*"
_QUALIFIED_TABLE = re.compile(r"\b(?:from|update|into|join|table)\s+(" + _RELATION + ")", re.I | re.ASCII)
_NAMED_RELATION = re.compile(r"(?<![a-z0-9_$.])" + _RELATION + r"(?![a-z0-9_$.])", re.I | re.ASCII)
_LOCK_SYMPTOM = re.compile(r"阻塞|持锁|锁等待|卡住|卡顿|排队|\bblock(?:ed|ing)?\b", re.I)
_WRITE_OR_LOCK = re.compile(r"更新|写入|下单|事务|锁链|持锁|锁等待|\bupdate\b", re.I)


def historical_question(query_text):
    return bool(_PAST_WINDOW.search(query_text) and not _ONGOING.search(query_text))


def fact_question(query_text):
    if re.search(r"变慢|超时|卡[顿住死]|阻塞|原因|调优|异常|并行|慢\s*SQL|故障|压力|激增|飙升", query_text, re.I):
        return False
    return bool(re.search(r"(?:什么|哪个|多少|查询|查看|告诉我).{0,6}版本|版本.{0,6}(?:多少|是什么)|"
                          r"数据库版本|当前版本|版本号|主备角色|登录账号|登录用户|"
                          r"是主库还是备(?:库|机)|当前(?:库名|数据库名|会话号).{0,8}(?:多少|什么)|"
                          r"支持哪些(?:功能|技能)|有哪些(?:功能|技能)", query_text))


def lock_question_text(question):
    """更新阻塞与另一条慢查询分别查证，仅用前一现象指定的对象匹配阻塞链。"""
    sql = explicit_select(question)
    if sql:
        parts = re.split(r"[，,；;。]|\bbut\b|另一边|另一路", question.replace(sql, ""), flags=re.I)
        write_issues = [s for s in parts if _LOCK_SYMPTOM.search(s) and _WRITE_OR_LOCK.search(s)]
        if write_issues and any("查询" in s or "报表" in s or "SQL" in s.upper() for s in parts if s not in write_issues):
            return "，".join(write_issues)
    return question


def _question_tables(question):
    return {m[1].lower() for m in _QUALIFIED_TABLE.finditer(question)} or {
        m[0].lower() for m in _NAMED_RELATION.finditer(question)}


def _fact(item):
    return {k: getattr(item, k) for k in ("id", "summary", "metric", "value", "baseline", "contribution_pct")}


def _candidate(item, title, primary_object, magnitude=(), context=()):
    magnitude = magnitude or [item]
    group = {ev.id: ev for ev in [item, *magnitude, *context]}
    return {
        "candidate_id": item.id, "title": title, "primary_object": primary_object,
        "evidence_ids": list(group),
        "confirm_check": {
            "exists_ids": [item.id], "time_match_ids": [item.id],
            "magnitude_ids": [ev.id for ev in magnitude], "chain_closed_ids": [item.id],
        },
        "facts": [_fact(ev) for ev in group.values()],
    }


def _lock_candidate(item, shares, settings, risks):
    if item.metric == "lock_cycle":
        return _candidate(item, "阻塞链形成环形等待", "阻塞链")
    if item.metric not in ("root_waiters", ""):
        return None
    obj = item.objects[0] if item.objects else ""
    primary = ("pid=" + obj) if obj.isdigit() else obj
    title = "空闲事务持锁阻塞后续请求" if "state=idle in transaction" in item.summary else "根会话持锁阻塞后续请求"
    related_shares = [s for s in shares if set(s.objects).intersection(item.objects)]
    related_risks = [r for r in risks if primary in r.objects and isinstance(r.value, dict)
                     and str(r.value.get("pid")) == obj and str(r.value.get("sessionid")) in item.objects]
    return _candidate(item, title, primary, magnitude=related_shares, context=[*settings, *related_risks[-1:]])


def _plan_title(summary):
    # 用户 SQL 或索引定义也可能含有算子名称，只认计划段。
    plan = re.split(r"(?:估算|实际)执行计划[：:]", summary, maxsplit=1)
    if len(plan) != 2:
        return ""
    ops = plan[1].split("已核对索引目录", 1)[0]
    if re.search(r"\b(?:Seq Scan|CStore Scan)\b", ops, re.I):
        return "指定查询的计划使用全表扫描"
    if re.search(r"\bSort\b", ops):
        return "指定查询的计划需要排序"
    return ""


def candidate_causes(items, *, query_text="", eval_window=None):
    """供首诊与提交判断共用。累计排行、变更次数、空闲计数和参数本身不能建立因果链。"""
    if fact_question(query_text):
        return []
    rows = [it for it in items if it.id and it.kind == "measured" and it.confirmed]
    past = historical_question(query_text) or (eval_window or {}).get("mode") == "window"
    locks = [it for it in rows if it.source == "triage.lock_chain"]
    shares = [it for it in rows if it.metric == "realtime_lock_wait_ratio_pct"] if len(locks) == 1 else []
    settings = [it for it in rows if it.source == "env.profile" and it.metric == "lockwait_timeout_seconds"]
    risks = [it for it in rows if it.source == "confirm.xact_rollback_risk" and it.metric == "rollback_observation"]
    lock_text = lock_question_text(query_text)
    lock_tables = _question_tables(lock_text)
    query_tables = _question_tables(explicit_select(query_text) or query_text)
    found = []
    for item in rows:
        objects = {str(o).lower() for o in item.objects}
        requested_tables = lock_tables if item.source == "triage.lock_chain" else query_tables
        if requested_tables and not requested_tables.intersection(objects):
            continue
        candidate = None
        if item.source == "triage.lock_chain" and not past:
            if not re.search(r"\bselect\b", query_text, re.I) or _LOCK_SYMPTOM.search(query_text):
                candidate = _lock_candidate(item, shares, settings, risks)
        elif item.source == "sqltune.plan" and item.metric == "observed_plan" and item.objects and not past:
            title = _plan_title(item.summary)
            if title:
                candidate = _candidate(item, title, "、".join(item.objects))
        elif item.source == "triage.sql_delta" and item.metric in ("sql_calls_surge", "sql_new_load"):
            if item.objects and not re.search(r"单次|接口慢|请求慢", query_text):
                title = "语句调用增加，推高窗口内累计耗时" if item.metric == "sql_calls_surge" else "新增业务语句贡献窗口内耗时增量"
                candidate = _candidate(item, title, "SQL " + item.objects[0])
        if candidate:
            found.append(candidate)
    return found
