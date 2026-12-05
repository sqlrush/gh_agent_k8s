"""核对判断与其所引实测记录的对象、量纲和因果证据。"""
from __future__ import annotations

import re
from datetime import time as clock_time
from decimal import Decimal
from typing import Mapping

from ..kb.text import normalize
from ..timeline import parse_ts
from ..triage.candidates import historical_question, lock_question_text
from .ledger import EvidenceItem, EvidenceLedger
from .schema import ActionItem, RootCause

_TABLE = r'[a-z_][a-z0-9_$]*\.[a-z_][a-z0-9_$]*'
_IDENTIFIER = re.compile(r'(?<![a-z0-9_$])(?:' + _TABLE + r'|(?:pid|sql_id|会话号?|进程号)\s*[=:：]?\s*\d+(?![\d.]|\s*(?:个|条|[%％]|毫秒|秒|分钟|小时|等待|超时|被阻塞)))', re.I)
_NUM = r'\d+(?:,\d{3})*(?:\.\d+)?'
_AMOUNT = re.compile(r'(?<![a-z0-9_.])(' + _NUM + r')\s*(毫秒/秒|ms/s(?![a-z])|毫秒|分钟|小时|秒|ms\b|s(?![a-z])|%|个|条|行|次|页|字节|[kmgt]?b(?![a-z]))', re.I | re.ASCII)
_NUMBER = re.compile(r'(?<![a-z0-9_])' + _NUM + r'(?![a-z0-9_])', re.I)
_REFERENCE = re.compile(r'(?<![a-zA-Z0-9_])E[1-9]\d*(?![a-zA-Z0-9_])')
_KB_CODE = re.compile(r'(?<![a-z0-9_])(?:GS-[A-Z]+-\d+|S[1-4]-\d{8}(?:-[\w-]+)?|P[012])', re.ASCII)
_DURATION = {"毫秒": 1, "ms": 1, "秒": 1000, "s": 1000, "分钟": 60000, "小时": 3600000}
_SIZE = {"字节": 1, "b": 1, "kb": 1024, "mb": 1024**2, "gb": 1024**3, "tb": 1024**4}
_LOCK = re.compile(r'阻塞|持锁|等锁|锁等待|排队|挡住|lock|block|waiter', re.I)
_SCAN = re.compile(r'扫描|索引|查询|执行计划|读盘|落盘|\bselect\b|seq scan|index scan|sort', re.I)
_LINK = re.compile(r'阻塞|排队|等待|挡住|持锁|落盘|扫描|耗时|突增|导致|引发|致使|造成|超时|拖慢|回收受阻|blocked|scan|waiter|spill|timeout', re.I)
_TIME = re.compile(r'\d{1,2}:\d{2}|持续|时段|同时|实时|采样|拐点|窗口|快照|当时|同期|发版前后|\d\s*(?:ms|s\b|秒|分钟|小时)', re.I)
# 根因中的具体机制需要同类实测；环境、应用及 SQL 的一般说明不作为异常信号。
_MECHANISMS = (
    (r"磁盘.{0,5}(?:满|耗尽|不足)|空间耗尽", r"磁盘|可用空间|disk|free_bytes"),
    (r"死元组|表膨胀", r"死元组|膨胀|dead_tup|bloat"),
    (r"统计信息(?:过期|陈旧|失真)", r"统计信息|上次收集|last_analyze|reltuples"),
    (r"索引(?:缺失|缺少)|缺(?:少)?索引|无索引", r"无索引|没有.{0,10}索引|缺.{0,8}索引|索引缺|仅有.{0,15}索引|无可用索引|已核对索引目录"),
    (r"(?:锁住|阻塞|挡住)(?:整张表|整个表|全表)(?:的)?(?:更新|写入)?", r"表级排他锁|AccessExclusiveLock|阻塞全表写入"),
    (r"全表扫描", r"全表扫描|顺序扫描|seq(?:uential)?\s*scan"),
    (r"网络抖动|网络丢包|网络延迟|tcp\s*重传", r"网络|丢包|重传|net_time|tcp"),
    (r"cpu.{0,4}(?:饱和|打满|耗尽)", r"cpu|处理器"),
    (r"内存.{0,4}(?:不足|耗尽)|内存压力", r"内存|oom|memory"),
    (r"连接池.{0,4}(?:满|耗尽)", r"连接池|pool"),
    (r"(?:rpc|远程调用|外部接口).{0,12}(?:超时|失败)", r"(?:rpc|远程调用|外部接口).{0,12}(?:超时|失败|timeout|failed)"),
)
_LOCK_MODE = re.compile(r"\b(?:Access(?:Share|Exclusive)|Row(?:Share|Exclusive)|Share(?:UpdateExclusive|RowExclusive)?|Exclusive)Lock\b", re.I)
_NEGATIVE = re.compile(r"(?:未发现|未见|不存在|没有|无|未|并非|排除|不是)\s*(?:任何|发生|明显|出现|正在|造成)?")
_PLACEHOLDER = re.compile(r'<[^<>]{1,100}>')
_EMPTY_DETAIL = re.compile(r'[.。…—\-]+|待(?:填(?:写)?|补充|核实|定)|略|同上|N/?A|TODO|TBD', re.I)
_SPECULATION = re.compile(
    r'候选(?:原因|根因)|(?:可能|可疑)(?:的)?(?:原因|根因)|可能性包括|以下几种可能|可能有以下几点|'
    r'(?<!不)可能(?:是|为|由|因|存在)|(?:不能|无法|难以|不)排除|疑似|怀疑|猜测|推测|'
    r'(?:大概|估计|多半)(?:是|由)|大概率|或许|也许|很可能|尚不确定.{0,12}可能|'
    r'(?:原因|根因)(?:尚未确定|不确定|可能|疑为)|\b(?:possibly|suspected|might be)\b', re.I)


def strings(value, path=""):
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, Mapping):
        for key, part in value.items():
            yield from strings(part, f"{path}.{key}" if path else key)
    elif isinstance(value, (tuple, list)):
        for i, part in enumerate(value):
            yield from strings(part, f"{path}[{i}]")


def prose_errors(judgment, ledger):
    data = judgment.to_dict()
    for key in ("investigation_trace", "followups"):
        data.pop(key, None)
    if data.get("root_causes"):
        data.pop("root_cause", None)
    by_id = ledger.by_id()
    for field, text in strings(data):
        claims = re.sub(r"(?:无法|不能|无需|不再)(?:推测|猜测|判断)(?:根因|原因)?", "", text)
        if _SPECULATION.search(claims):
            yield field, "gate1.no_candidate_list", "描述含有未确证原因，请只保留已核实的事实"
        if _PLACEHOLDER.search(text) or _EMPTY_DETAIL.fullmatch(text.strip()):
            yield field, "gate1.placeholder", "请用本次证据替换判断模板中的占位符"
        if field.startswith("actions") and re.search(r"(?:逐一|轮流|依次|逐个)(?:尝试|试)", text):
            yield field, "gate3.alternatives", "请针对实测根因选择处置，存在取舍时交代适用条件"
        if any(eid not in by_id for eid in _REFERENCE.findall(text)):
            yield field, "gate2.measured_only", "文字中引用了台账不存在的证据编号"


def item_text(item):
    parts = [item.summary, item.metric, *item.objects, item.ts]
    if item.value is not None:
        parts.append(str(item.value))
    if item.baseline is not None:
        parts.append(str(item.baseline))
    if item.contribution_pct is not None:
        parts.append(f"{item.contribution_pct}%")
    return " ".join(parts)


def mentions(text, obj):
    """只在标识符边界匹配，避免会话号前缀、同名但不同模式的表混淆。"""
    if not obj:
        return False
    return bool(re.search(r"(?<![a-z0-9_$.])" + re.escape(normalize(obj)) + r"(?![a-z0-9_$])", normalize(text)))


def identifiers(text):
    return [normalize(m.group()) for m in _IDENTIFIER.finditer(text)]


def names_object(name, facts):
    if mentions(facts, name):
        return True
    match = re.fullmatch(r"(pid|会话号?|进程号|sql_id)\s*[=:：]?\s*(\d+)", name, re.I)
    if match:
        kind = r"(?:sql_id|语句)" if match[1].lower() == "sql_id" else r"(?:pid|会话号?|进程号)"
        return bool(re.search(kind + r"\s*[=:：]?\s*" + match[2] + r"(?!\d)", facts, re.I))
    return False


def root_ids(root):
    return set(root.evidence_ids + root.confirm_check.all_ids())


def entries(ids, ledger):
    by_id = ledger.by_id()
    return [by_id[i] for i in dict.fromkeys(ids) if i in by_id and by_id[i].kind == "measured" and by_id[i].confirmed]


def duration_basis(action, ledger):
    """处置耗时的估算只能引用同类操作的实测时长。"""
    duration = action.risk.est_duration if action.risk else ""
    if not duration or not re.search(r"\d", duration):
        return ""
    operations = (r"回滚|rollback", r"建(?:立)?索引|创建索引|create\s+index",
                  r"收集统计|analy[sz]e", r"回收连接|断开(?:连接|会话)|结束会话", r"重启")
    action_text = action.text + " " + action.risk.rollback_cost
    for item in entries(action.evidence_ids, ledger):
        for clause in re.split(r"[；;。\n]", item.summary):
            if not any(re.search(op, action_text, re.I) and re.search(op, clause, re.I) for op in operations):
                continue
            if re.search(r"(?:实际|实测|曾|上次|历史|演练|同类).{0,60}?(?:耗时|用时|历时)\s*(?:为|约)?\s*"
                         + re.escape(duration) + r"(?![\d.])", clause):
                return clause.strip()
    return ""


def _anchors(root):
    text = root.primary_object or root.title
    explicit = identifiers(text)
    if explicit:
        return explicit
    return [p.strip() for p in re.split(r'[/、，,|]', text) if p.strip()]


def _bare_table(name, rows):
    matches = {obj.lower() for it in rows for obj in it.objects
               if re.fullmatch(_TABLE, obj, re.I) and obj.rsplit(".", 1)[1].lower() == name.lower()}
    return len(matches) == 1


def _supports_object(root, rows):
    facts = " ".join(item_text(it) for it in rows)
    for obj in _anchors(root):
        if names_object(obj, facts) or _bare_table(obj, rows):
            return True
        # 首诊锁链以纯数字保存会话号，以原始应用名、表名保存其他对象。
        for it in rows:
            if any(mentions(obj, name) for name in it.objects if name):
                return True
    return False


_TYPED_ID = re.compile(r"(?<![\w$])(?:根会话|会话号?|pid|sessionid|进程号|unique_sql_id|sql(?:_id|_)?)\s*[=:：]?\s*(\d+)(?![\d.])", re.I | re.ASCII)


def _identities(row):
    """关联独立采集的同一会话/语句。数量、时长和无类型的其他对象不能作连接键。"""
    keys = set()
    for value in row.objects:
        match = _TYPED_ID.fullmatch(value.strip())
        if match:
            kind = "sql" if "sql" in value.lower() else "pid"
            keys.add((kind, match[1]))
        elif value.isdecimal():
            if row.source in ("triage.lock_chain", "confirm.root_clues", "confirm.xact_rollback_risk"):
                keys.add(("pid", value))
            elif row.category in ("sql_delta", "topsql"):
                keys.add(("sql", value))
    return keys


def _associated(root, row, witnesses):
    # 同名表上可能同时有多个会话或语句；不能通过表名给另一操作借用处置依据。
    root_keys = _identities_from_text(root.primary_object)
    if not root_keys:
        root_keys = {key for w in witnesses if w.id in root.confirm_check.chain_closed_ids for key in _identities(w)}
    keys = _identities(row)
    for kind in ("pid", "sql"):
        expected = {value for typ, value in root_keys if typ == kind}
        actual = {value for typ, value in keys if typ == kind}
        if expected and actual and expected.isdisjoint(actual):
            return False
    if _supports_object(root, [row]):
        return True
    return any(keys.intersection(_identities(w)) for w in witnesses if _supports_object(root, [w]))


def _identities_from_text(text):
    return {("sql" if "sql" in m[0].lower() else "pid", m[1]) for m in _TYPED_ID.finditer(text)}


def _named_facts(text, rows, environment=""):
    facts = " ".join(item_text(i) for i in rows)
    for obj in identifiers(text):
        if names_object(obj, facts):
            continue
        if re.search(r"(?:排序规则|lc_collate)\s*[=:：为]?\s*[\x60「']?" + re.escape(obj) +
                     r"(?![a-z0-9_.])", environment, re.I):
            continue
        number = re.fullmatch(r"(?:pid|会话号?|进程号)\s*[=:：]?\s*(\d+)", obj)
        if number and any(number[1] in it.objects for it in rows):
            continue
        return obj
    for obj in re.findall(r"(?:应用(?:名)?|application_name|app_name)\s*[=：:]?\s*[`「]?([a-z][\w.-]*[-_][\w.-]+)", text, re.I | re.ASCII):
        if not mentions(facts, obj):
            return obj
    return ""


def _size_proof(it):
    if it.contribution_pct is not None:
        return 0 < it.contribution_pct <= 100
    if isinstance(it.value, (int, float)):
        identity = re.search(r"(?:^|_)(?:pid|oid|id|sessionid)$|^root_session$", it.metric, re.I)
        return it.value > 0 and not identity
    return any(_amount(*m.groups())[1] > 0 for m in _AMOUNT.finditer(normalize(it.summary)))


def _in_window(ts, window):
    if not ts:
        return True
    begin, end = str(window.get("begin") or ""), str(window.get("end") or "")
    dated = [parse_ts(s) for s in (ts, begin, end)]
    if all(dated):
        return dated[1] <= dated[0] <= dated[2]
    try:
        point, start, stop = (clock_time.fromisoformat(str(s).split()[-1]) for s in (ts, begin, end))
        return start <= point <= stop if start <= stop else point >= start or point <= stop
    except (ValueError, IndexError, TypeError):
        return True


def _positive_link(summary):
    for clause in re.split(r"[。，、,；;！!？?]", summary):
        for match in _LINK.finditer(clause):
            if not re.search(_NEGATIVE.pattern + r"$", clause[:match.start()]):
                return True
    return False


def _timely(item, ledger):
    if re.search(r"(?:症状|阻塞|延迟|卡顿).{0,30}(?:早于|先于).{0,18}(?:事务|持锁|变更)", item.summary):
        return False
    times = re.search(r"(?:阻塞|延迟|卡顿|症状)(?:始于|开始于?)\s*(\d\d?:\d\d).{0,42}"
                      r"(?:直到|晚至)\s*(\d\d?:\d\d).{0,8}才", item.summary)
    if times and clock_time.fromisoformat(times[1].zfill(5)) < clock_time.fromisoformat(times[2].zfill(5)):
        return False
    if item.ts:
        return _in_window(item.ts, ledger.eval_window)
    times = [e["ts"] for e in ledger.timeline if e.get("evidence_id") == item.id and e.get("ts")]
    times.extend(re.findall(r"\b\d{1,2}:\d{2}(?::\d{2})?\b", item.summary))
    if times:
        return any(_in_window(ts, ledger.eval_window) for ts in times)
    return bool(_TIME.search(item.summary))


def _missing_mechanism(text, rows):
    observed = " ".join(item_text(it) for it in rows)
    # 索引缺失等结论本身带否定，所以只去掉明确排除假设的句子。
    asserted = " ".join(c for c in re.split(r"[。，；,;]", text) if not re.search(r"排除|并非|不是", c))
    for mode in _LOCK_MODE.findall(asserted):
        if not mentions(observed, mode):
            return mode
    states = (r"idle in transaction|事务内空闲|空闲事务", r"state\s*[=:]\s*active|正在执行|活跃执行")
    measured_states = " ".join(it.summary + " " + it.metric + "=" + str(it.value) for it in rows
                               if it.metric.lower() == "state" or "state=" in it.summary.lower())
    for expected, contrary in (states, states[::-1]):
        match = re.search(expected, asserted, re.I)
        if match and re.search(contrary, measured_states, re.I) and not re.search(expected, measured_states, re.I):
            return match.group()
    return next((claim for pattern, witness in _MECHANISMS for claim in re.findall(pattern, asserted, re.I)
                 if not re.search(witness, observed, re.I)), "")


def _question_matches(rows, question):
    if not question:
        return True
    sources = {it.source for it in rows}
    if "triage.lock_chain" in sources and not any("plan" in s for s in sources):
        question = lock_question_text(question)
    question_objs = identifiers(question)
    facts = " ".join(item_text(it) for it in rows)
    if question_objs and not any(names_object(obj, facts) for obj in question_objs):
        return False
    if _LOCK.search(question) and not _SCAN.search(question):
        return bool(_LOCK.search(facts))
    return True


def proof_errors(root: RootCause, ledger: EvidenceLedger):
    cc = root.confirm_check
    exists = entries(cc.exists_ids, ledger)
    chain = entries(cc.chain_closed_ids, ledger)
    magnitude = entries(cc.magnitude_ids, ledger)
    direct = entries(root.evidence_ids, ledger)
    if (_named_facts(root.primary_object, exists + chain) or not _supports_object(root, exists + chain)
            or not _supports_object(root, direct)):
        yield "primary_object", "所指对象与存在性、因果或直接引用的实测对象不符"
    if not _question_matches(chain + direct, ledger.query_text):
        yield "confirm_check.chain_closed_ids", "实测因果链未关联提问涉及的对象或现象"
    if chain and all(it.source in ("triage.lock_chain", "sqltune.plan") for it in chain):
        window = ledger.eval_window
        begin, end = str(window.get("begin") or ""), str(window.get("end") or "")
        historical = historical_question(ledger.query_text)
        if ((historical and not any(it.ts and all(parse_ts(t) for t in (it.ts, begin, end))
                                    and _in_window(it.ts, window) for it in chain))
                or (window.get("mode") == "window" and begin.isdigit() and end.isdigit())):
            yield "confirm_check.chain_closed_ids", "当前锁链或当前计划不能证明过去故障时段的根因"
    if not any(_size_proof(it) for it in magnitude):
        yield "confirm_check.magnitude_ids", "所引实测记录不能证明该原因对问题有量级贡献"
    if not any(_associated(root, it, direct + exists) and _positive_link(it.summary) for it in chain):
        yield "confirm_check.chain_closed_ids", "需要将该对象和实际症状连起来的实测记录"
    timed = entries(cc.time_match_ids, ledger)
    if not any(_timely(it, ledger) for it in timed):
        yield "confirm_check.time_match_ids", "需要表明该现象发生时间或持续区间的实测记录"
    missing = _missing_mechanism("。".join((root.title, root.app_view, root.db_mechanism, root.impact,
                                         *root.evidence_points)), direct + chain)
    if missing:
        yield "db_mechanism", f"实测证据没有支持该机制：{missing}"
    for it in direct + exists + magnitude + chain + timed:
        if it.source == "env.profile" and it.metric in ("lockwait_timeout_seconds", "statement_timeout_seconds"):
            if it in exists + magnitude + chain + timed:
                yield "confirm_check", f"{it.id} 是配置上限；存在性、时段、量级和因果链请引用现象本身的实测记录"
            continue
        if it.objects and not _associated(root, it, direct + exists + chain) and it.category not in ("time_model", "wait_event"):
            yield "confirm_check", "条件引用了另一个对象的记录"
            break


def _has_positive_op(pattern: str, text: str) -> bool:
    from .kb_policy import _negated
    clauses = re.split(r"[。；;，,\n]|但(?:是)?|改为", normalize(text))
    return any(not _negated(c, m.start()) for c in clauses for m in re.finditer(pattern, c, re.I))


def _action_mechanism_error(action_text: str, rows: list, ledger: EvidenceLedger) -> str:
    kb_text = " ".join(s for g in ledger.kb_hits.values() for r in g if isinstance(r, Mapping)
                       for k in ("title", "rule", "summary", "anti_patterns", "sections") for _, s in strings(r.get(k)))
    has_plan_or_sql = any(
        it.category in ("sql", "sql_delta", "topsql", "plan", "index")
        or any(k in it.source for k in ("sqltune", "topsql", "sql_", "index"))
        or re.search(r"全表扫描|顺序扫描|seq\s*scan|index\s*scan|无索引|缺.{0,8}索引|已核对索引|执行计划", it.summary, re.I)
        for it in rows
    )
    has_stats = has_plan_or_sql or any(
        "stats" in it.source or "vacuum" in it.source
        or re.search(r"统计信息|analy[sz]e|reltuples|死元组|dead_tup|stale", it.summary + " " + it.metric, re.I)
        for it in rows
    )
    has_vac = (any("vacuum" in it.source or re.search(r"死元组|dead_tup|bloat|膨胀|vacuum|autovacuum|年龄|xid",
                                                      it.summary + " " + it.metric, re.I) for it in rows)
               or bool(re.search(r"\bvacuum\b|死元组|膨胀", kb_text, re.I)))
    has_batch = (any(it.metric in ("sql_calls_surge", "sql_new_load") or it.source in ("triage.sql_delta", "triage.top_sql")
                     or re.search(r"高频|小事务|批量|wal|xlog|sync|刷盘|日志同步|提交频次|(?:调用|执行)\s*\d+\s*次",
                                  it.summary + " " + it.metric, re.I) for it in rows)
                 or bool(re.search(r"小事务|批量提交|提交频次|刷盘", kb_text)))
    has_sort = any(re.search(r"\bsort\b|排序|work_mem|落盘|temp", it.summary + " " + it.metric, re.I) for it in rows)
    if _has_positive_op(r"建(?:立)?(?:.{0,12})?索引|创建.{0,60}索引|create\s+(?:unique\s+)?index|补(?:建|充)?(?:.{0,8})?索引|验证.{0,12}索引", action_text) and not has_plan_or_sql:
        return "建议的索引处置与所挂根因的实测机制不符（缺少慢查询扫描或索引缺失证据）"
    if _has_positive_op(r"统计信息|\banaly[sz]e\b", action_text) and not has_stats:
        return "建议收集统计信息与所挂根因的实测机制不符（缺少执行计划或统计信息证据）"
    if _has_positive_op(r"\bvacuum\b|清理死元组", action_text) and not has_vac:
        return "建议清理死元组与所挂根因的实测机制不符（缺少死元组或膨胀证据）"
    if _has_positive_op(r"合批|批量提交|合并.{0,8}小事务|降低提交频次", action_text) and not has_batch:
        return "建议合并高频小事务与所挂根因的实测机制不符（缺少高频提交或日志同步等待证据）"
    if _has_positive_op(r"(?:去掉|删除|移除|移出|精简|裁掉|缩减).{0,24}(?:排序|order\s+by)|(?:排序|order\s+by).{0,16}(?:移除|移出|去掉|删除|精简)", action_text) and not has_sort:
        return "建议移除排序键与所挂根因的实测机制不符（缺少排序或落盘证据）"
    return ""


def action_scope_error(action: ActionItem, root: RootCause, ledger: EvidenceLedger):
    sources = entries(root_ids(root), ledger)
    extra = entries(action.evidence_ids, ledger)
    if not extra or any(it.id not in root_ids(root) and not _associated(root, it, sources) for it in extra):
        return "建议未引用与所挂根因对应的实测记录"
    facts = " ".join(item_text(it) for it in sources + extra)
    details = " ".join((action.text, action.why, action.verify, action.rollback, action.risk_reason))
    text = re.sub(r"create\s+(?:unique\s+)?index\s+(?:concurrently\s+)?[a-z_][\w$.]*\s+on\b",
                  "建索引于", details, flags=re.I)
    if _named_facts(" ".join((text, action.target)), sources + extra):
        return "建议操作的对象与所挂根因的实测对象不符"
    for it in ledger.items:
        for obj in it.objects:
            if re.fullmatch(_TABLE, obj, re.I):
                bare = obj.rsplit(".", 1)[-1]
                if mentions(text, bare) and not (mentions(facts, obj) or mentions(facts, bare)):
                    return "建议涉及另一个未关联的表"
    if action.target and not names_object(action.target, facts) and not _bare_table(action.target, sources + extra):
        if not any(mentions(action.target, name) for it in sources + extra for name in it.objects):
            return "建议的目标对象在根因证据中找不到"
    return _action_mechanism_error(action.text, sources + extra, ledger)


def _amount(value, unit):
    n = Decimal(str(value).replace(",", ""))
    unit = unit.lower()
    if unit in _DURATION:
        return "时间", n * _DURATION[unit]
    if unit in _SIZE:
        return "空间", n * _SIZE[unit]
    if unit in ("毫秒/秒", "ms/s"):
        return "毫秒/秒", n
    return unit, n


def _metric_amounts(it):
    metric = it.metric.lower()
    if metric.endswith("_ms_per_s"):
        unit = "毫秒/秒"
    elif "pct" in metric or "ratio" in metric:
        unit = "%"
    elif metric.endswith(("_ms", "_sec", "_s", "_seconds", "_bytes")):
        unit = {"ms": "ms", "sec": "s", "s": "s", "seconds": "s", "bytes": "b"}[metric.rsplit("_", 1)[1]]
    elif re.search(r"rows|tup", metric):
        unit = "行"
    elif "pages" in metric:
        unit = "页"
    elif "calls" in metric:
        unit = "次"
    elif re.search(r"waiter|count|sessions|locks", metric):
        unit = "个"
    else:
        return set()
    return {_amount(n, unit) for n in (it.value, it.baseline) if isinstance(n, (int, float))}


def _query_cap_in_context(before, number, rows):
    """只认所引原语句的行数上限，不能用 LIMIT 证明实际行数。"""
    clause = re.split(r"[，,。；;]", before)[-1]
    if re.search(r"实际|实测|返回|回滚|影响|扫描了|命中了", clause):
        return False
    if not re.search(r"(?:取前|再取|最多取|至多取|取\s*[a-z_][\w.]*\s*(?:最大|最小)的)\s*$", clause):
        return False
    for item in rows:
        if item.source != "sqltune.plan":
            continue
        statement, separator, _ = item.summary.partition("。")
        if not separator or not statement.startswith("本次语句 ") or re.search(r"--|/\*|\$[\w]*\$", statement):
            continue
        limit = re.search(r"\blimit\s+(\d+)\s*;?\s*$", statement, re.I)
        if limit and Decimal(limit[1]) == number:
            return True
    return False


def ungrounded_number(text, rows, context=""):
    """先核单位，再核其余数字。台账编号、时间戳不能冒充等待者数或贡献率。"""
    facts = normalize(" ".join([*(item_text(it) for it in rows), context]))
    text = normalize(_KB_CODE.sub("", _REFERENCE.sub("", text)))
    amounts = {_amount(*m.groups()) for m in _AMOUNT.finditer(facts)}
    for it in rows:
        amounts.update(_metric_amounts(it))
    for m in _AMOUNT.finditer(text):
        kind, value = _amount(*m.groups())
        if (kind, value) in amounts:
            continue
        if kind in ("行", "条") and _query_cap_in_context(text[:m.start()], value, rows):
            continue
        if kind == "%" and re.search(r"(?:约|大致|大概)\s*$", text[:m.start()]):
            half_unit = Decimal(5).scaleb(value.as_tuple().exponent - 1)
            if any(k == kind and abs(n - value) <= half_unit for k, n in amounts):
                continue
        return m.group()
    rest = _AMOUNT.sub("", text)
    numbers = {Decimal(x.replace(",", "")) for x in _NUMBER.findall(facts)}
    return next((n for n in _NUMBER.findall(rest) if Decimal(n.replace(",", "")) not in numbers), "")


def _kb_context(ids, ledger, catalog):
    """只取条目正文，检索得分、案例编号及日期不能充当阈值。"""
    records = [record for group in ledger.kb_hits.values() for record in group
               if isinstance(record, Mapping) and record.get("id") in ids]
    if catalog:
        for rid in filter(None, ids):
            entry = catalog.find(rid)
            if entry:
                records.append({**entry.meta, "title": entry.title, "summary": entry.summary})
    fields = ("title", "summary", "rule", "sections", "distinguishing_evidence", "action_conditions", "action", "anti_patterns")
    return " ".join(s for row in records for k in fields for _, s in strings(row.get(k)))


_WAIT_DURATION = re.compile(
    r"(?:等锁|锁等待|等(?:待)?(?:这把|该|同一把)?(?:行锁|表锁|锁)|(?:已被|被)阻塞|已等待)"
    r"(?:已持续|已达|长达|了|耗时|时间为|时长为|持续)?"
    r"\s*(?:大约|约)?\s*(\d+(?:\.\d+)?)\s*(毫秒|分钟|小时|秒|ms|s)(?![A-Za-z])", re.I)


def _wait_times(items):
    amounts = set()
    for item in items:
        if re.fullmatch(r"(?:lock_)?wait_(?:ms|s|seconds)", item.metric, re.I):
            amounts.update(_metric_amounts(item))
        for hit in _WAIT_DURATION.finditer(item.summary):
            amounts.add(_amount(*hit.groups()))
    return amounts


def _root_claim_errors(root, ledger, common):
    ids = root_ids(root)
    values = (root.title, root.impact, root.app_view, root.db_mechanism, root.mechanism, *root.evidence_points)
    direct = entries(ids, ledger)
    for value in values:
        for hit in _WAIT_DURATION.finditer(value):
            # 等待方语句的年龄与同一记录中的事务年龄均不能用作实际等锁时长。
            if _amount(*hit.groups()) not in _wait_times(direct):
                yield "root_causes", "gate2.unsupported_number", "所引记录没有测得该锁等待时长"
        foreign = _named_facts(value, direct, common)
        if foreign:
            yield "root_causes", "gate2.unsupported_object", f"所引实测记录没有涉及对象 {foreign}"
    yield from _check_numbers(values, "root_causes", direct, common)


def claim_errors(judgment, ledger, catalog):
    common = " ".join([ledger.env_summary, *map(str, ledger.eval_window.values())])
    adoption = judgment.kb_adoption
    kb_ids = set(adoption.adopted_rule_ids + adoption.matched_ids())
    roots = judgment.confirmed_root_causes()
    used = set()
    for root in roots:
        used.update(root_ids(root))
        yield from _root_claim_errors(root, ledger, common)
    secondary = judgment.secondary_cause
    if secondary and secondary.contribution_pct is not None:
        measured = entries(secondary.evidence_ids + secondary.confirm_check.magnitude_ids, ledger)
        if not any(it.contribution_pct == secondary.contribution_pct for it in measured):
            yield "secondary_cause.contribution_pct", "gate2.unsupported_number", "附加根因的贡献率没有实测依据"
    for act in judgment.actions:
        ids = set(act.evidence_ids)
        for root in roots:
            if root.id == act.root_cause_id:
                ids.update(root_ids(root))
        used.update(ids)
        target = re.sub(r"(?<!已经)(?<!已)(?:应当?|预期|目标是)?(?:降为|降至|回到|归于)\s*0\s*(?:个|条)?",
                        "回到目标", act.verify)
        values = (act.text, act.why, target, act.risk_reason, act.rollback, *act.kb_conditions)
        if act.risk:
            values += tuple(s for key, s in strings(act.risk.to_dict()) if key != "est_duration")
        advice_context = common + " " + _kb_context(kb_ids | {act.kb_ref_id}, ledger, catalog)
        yield from _check_numbers(values, "actions", entries(ids, ledger), advice_context)
    for issue in judgment.health_issues:
        yield from _check_numbers((issue.title, issue.impact, issue.action), "health_issues",
                                  entries(issue.evidence_ids, ledger), common)
    rest = [judgment.data_interpretation, judgment.mechanism_notes,
            re.sub(r"(?:大约|约需|预计|约)\s*\d+(?:\.\d+)?\s*(?:分钟|秒)", "", judgment.followup_prompt)]
    for part in (judgment.db_normal, judgment.inconclusive, *judgment.observations):
        if part:
            rest.extend(text for _, text in strings(part.to_dict()))
    if not roots:
        used.update(ledger.measured_confirmed_ids())
    rows = entries(used, ledger)
    case_ids = kb_ids | {row["id"] for row in ledger.kb_hits.get("precedents", ()) if isinstance(row, Mapping) and row.get("id")}
    kb_notes = (adoption.precedent_note, adoption.not_adopted_reason, adoption.defect_verdict)
    yield from _check_numbers(kb_notes, "kb_adoption", rows + entries(adoption.rejected_precedent_evidence_ids, ledger),
                              common + " " + _kb_context(case_ids, ledger, catalog))
    if roots:
        for text in rest:
            foreign = _named_facts(text, rows) or _missing_mechanism(text, rows)
            if foreign:
                yield "judgment", "gate2.unsupported_object", f"补充解读超出已确证根因的证据范围：{foreign}"
    yield from _check_numbers(rest, "judgment", rows, common)


def _check_numbers(values, field, rows, context):
    for value in filter(None, values):
        number = ungrounded_number(value, rows, context)
        if number:
            yield field, "gate2.unsupported_number", f"在所引证据中找不到同口径的数字 {number}"
            return
