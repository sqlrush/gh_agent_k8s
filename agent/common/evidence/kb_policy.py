"""按命中条目逐项检查采用、动作禁忌及其区分证据。"""
from __future__ import annotations

import re
from typing import Mapping

from ..kb import supersede, versions
from ..kb.text import normalize, query_tokens
from .grounding import entries, item_text

HIGH_SCORE_PRECEDENT = 0.45
_NEG = r"(?:不应该?|不要|不宜|不可|不能|不得|不必|不建议|禁止|严禁|切勿|避免|无需|拒绝|勿|不)"
_SPLIT = re.compile(r"[。，；,;！!？?\n]|但(?:是)?|然而|而是|随后|然后|改为")
_VERBS = {
    "终止": r"终止|终结|结束|中止|断开|切断|强杀|杀掉|杀死|踢掉|掐断|关闭|kill|terminate",
    "回收": r"回收|归还",
    "回滚": r"回滚|rollback",
    "调大": r"调大|调高|增大|增高|提高|增加|上调|扩大|升高|加大|扩容",
    "调小": r"调小|调低|减小|降低|减少|下调|缩小|缩减",
    "调整": r"调整|修改|更改|改动|设置",
    "重启": r"重启|重新启动|restart",
    "删除": r"删除|移除|删掉|drop",
    "全量清理": r"vacuum\s+full",
}
_NOISE = re.compile(r"严禁|禁止|不要|不建议|切勿|避免|不得|不可|不应|直接|盲目|立即|随意|强制|执行|建议")
_SESSION = re.compile(r"后端(?:进程|会话)?|后台进程|会话|连接(?!池)|session(?:id)?|backend|\bpid\b", re.I | re.ASCII)
# 「清理」可以以日志为对象。只有实际处置的是会话/后端，才与终止会话具有同样的后果。
_SESSION_END = re.compile(_VERBS["终止"] + r"|清理掉?|清掉|清除|干掉|断掉|回收掉?|释放", re.I)
_SESSION_QUALIFIER = re.compile(r"(?:掉|掉了|数据库|库里|数据库端|服务端|后台|进程|异常|目标|相应|指定|该|这个|这条|"
                                r"残留|失效|业务|根|阻塞|阻塞源|空闲|持锁|故障|无响应|的|"
                                r"the|stuck|blocking|idle|root|\s)*", re.I)
_SESSION_SUFFIX = re.compile(r"(?:\s*(?:号|编号|为|[=:：#/]|pid|sessionid|\d+|上|直接|强制|安全|立即))*", re.I)
_SESSION_ARTIFACT = re.compile(r"\s*(?:号?\s*[=:：#]?\s*\d+)?\s*(?:的\s*)?"
                               r"(?:过期|异常|运行|历史|采样|跟踪|诊断|临时|执行)*"
                               r"(?:日志|记录|文件|快照|缓存|指标|统计|列表|报告)")


def _parts(value):
    return (value,) if isinstance(value, str) else tuple(value or ())


def _verbs(text):
    return {name for name, pattern in _VERBS.items() if re.search(pattern, text, re.I)}


def _negated(clause, position):
    prefix = clause[max(0, position - 48):position]
    if re.search(r"(?:不是不|并非不|不能不|不得不|不可不)(?:去|把|将|数据库|侧|端|直接|强制|\s)*$", prefix):
        return False
    negations = list(re.finditer(_NEG, prefix))
    if not negations:
        return False
    between = prefix[negations[-1].end():]
    return not re.sub(r"直接|立即|盲目|强行|强制|随意|自行|数据库|运维|异常|阻塞|会话|后端|进程|"
                      r"再|去|让|把|将|由|请|从|在|侧|里|[a-z_0-9=]+|\s", "", between)


def _ends_session(clause):
    for verb in _SESSION_END.finditer(clause):
        before, after = clause[:verb.start()], clause[verb.end():]
        if _negated(clause, verb.start()):
            continue
        if re.search(r"应用(?:侧|端|负责人)|(?:请|让|联系|交给|由)应用|连接池", before) and not re.search(
                r"数据库(?:侧|里|中|端)|服务端|由\s*dba", before, re.I):
            continue
        for obj in _SESSION.finditer(after):
            if _SESSION_QUALIFIER.fullmatch(after[:obj.start()]) and not _SESSION_ARTIFACT.match(after[obj.end():]):
                return True
        if any(_SESSION_SUFFIX.fullmatch(before[obj.end():]) for obj in _SESSION.finditer(before)):
            return True
    return False


def _clause_hits(anti, clause):
    verbs = _verbs(anti)
    if _SESSION.search(anti) and ("终止" in verbs or _ends_session(_NOISE.sub("", anti))):
        return _ends_session(clause)
    if verbs:
        for verb in verbs:
            pattern = "|".join((_VERBS["调整"], _VERBS["调大"], _VERBS["调小"])) if verb == "调整" else _VERBS[verb]
            if not any(not _negated(clause, m.start()) for m in re.finditer(pattern, clause, re.I)):
                continue
            if verb == "回收" and _SESSION.search(anti):
                return bool(_SESSION.search(clause))
            if verb == "回滚" and "事务" in anti:
                return "事务" in clause or "rollback" in clause
            if verb == "全量清理":
                return True
            operands = re.findall(r"[a-z][a-z0-9_]+", re.sub(_VERBS[verb], "", anti))
            if operands:
                return all(re.search(r"(?<![a-z0-9_])" + re.escape(x) + r"(?![a-z0-9_])", clause) for x in operands)
            obj_tokens = set(query_tokens(_NOISE.sub("", re.sub(_VERBS[verb], "", anti))))
            if obj_tokens and obj_tokens & set(query_tokens(clause)):
                return True
        return False
    needle = _NOISE.sub("", anti).strip()
    if not needle:
        return False
    pos = clause.find(needle)
    if pos >= 0:
        return not _negated(clause, pos)
    tokens = set(query_tokens(needle))
    return (len(tokens) >= 2 and len(tokens & set(query_tokens(clause))) / len(tokens) >= 0.7
            and not re.search(_NEG, clause))


def _action_matches(instruction, action):
    if (_SESSION.search(instruction) and re.search(r"直接|首选|首要|第一选择|优先", instruction)
            and not re.search(r"任何情况|一律|绝不允许", instruction)):
        # 只移去有应用回收失败、审批两个前提的后备动作，其他无条件处置仍逐句核验。
        app_first = re.search(r"(?:应用侧|应用端|连接池)[^。；;]{0,32}(?:回收|归还|释放|重启)", action)
        fallback = re.search(
            r"(?:如果|若|如遇|仅当|仅在|只有)[^。；;]{0,20}(?:应用|连接池)[^。；;]{0,25}"
            r"(?:处理不了|无法(?:处理|回收)|不能(?:处理|回收)|未响应|无响应|回收失败|无效)"
            r"[^。；;]{0,36}(?:审批|业务确认|获准)(?:通过|完成|后|同意)?[，,]?\s*(?:(?:方可|再|才|由|请|让|值班|管理员|DBA)\s*){0,4}"
            r"(?:断开|终止|结束|中止)(?:数据库|根|阻塞)?(?:会话|连接|进程|\s*pid(?:/sessionid)?)", action, re.I)
        if app_first and fallback and app_first.start() < fallback.start():
            action = action[:fallback.start()] + "。" + action[fallback.end():]
    return any(_clause_hits(normalize(instruction), normalize(clause)) for clause in _SPLIT.split(action) if clause.strip())


def _prohibition(clause):
    if re.search(r"禁止|严禁|不得|不可|不能|不宜|不应|不建议|不允许|不要|切勿|避免", clause):
        return True
    return any(_negated(clause, m.start()) for pattern in _VERBS.values()
               for m in re.finditer(pattern, clause, re.I))


def _required_operations(body):
    """有明确操作且无待核前提的强制条文，必须落实到实际建议。"""
    if re.search(r"如果|若|仅当|除非|前提|满足.{0,16}时", body):
        return
    for clause in _SPLIT.split(body):
        if not re.search(r"必须|务必|须先|需先|应当", clause) or _prohibition(clause):
            continue
        if _verbs(clause) and not re.search(r"或者|或是|二选一|择一", clause):
            yield clause


# 在区分条件与实测值之间检查方向；只复述先例的适用条件是正证。
_OPPOSITES = (
    (r"idle in transaction|事务内空闲|空闲事务", r"state\s*=\s*active|活跃执行|正在执行|会话活跃"),
    (r"业务高峰|业务峰值|高峰期", r"停机(?:维护)?窗|维护时段|业务低峰|非业务高峰"),
    (r"主库|primary", r"备库|standby"),
    (r"全表扫描|seq scan", r"索引扫描|index scan"),
)
_PROPERTY = re.compile(r"(?<![a-z0-9_])([a-z][a-z0-9_.]*)\s*=\s*([a-z0-9_.-]+)")


def _contradicts(condition, fact, reason):
    for pair in _OPPOSITES:
        for expected, actual in (pair, pair[::-1]):
            if re.search(expected, condition) and re.search(actual, fact) and re.search(actual, reason):
                return True
    observed = dict(_PROPERTY.findall(fact))
    for key, expected in _PROPERTY.findall(condition):
        actual = observed.get(key)
        if actual and actual != expected and (key, actual) in _PROPERTY.findall(reason):
            return True
    return False


def _refuted(record, rows, reason, roots):
    if not rows or not reason:
        return False
    notes = [record.get(k) for k in ("distinguishing_evidence", "title", "rule")]
    notes.extend(_parts(record.get("anti_patterns")))
    condition = normalize(" ".join(str(n) for n in notes if n))
    objects = {o for it in roots for o in it.objects}
    for row in rows:
        if row.objects and objects and not objects.intersection(row.objects):
            continue
        fact = normalize(f"{item_text(row)} {row.metric}={row.value}")
        if _contradicts(condition, fact, normalize(reason)):
            return True
    return False


def resolve_reference(ref_id, ledger, catalog, group=None):
    """只接受实有编号、登记别名或唯一短案例号。"""
    groups = [ledger.kb_hits.get(group, ())] if group else ledger.kb_hits.values()
    hits = {p["id"]: p for rows in groups for p in rows if isinstance(p, Mapping) and p.get("id")}
    entry = catalog.by_id().get(ref_id) if catalog else None
    wanted = {"rules": "norm", "precedents": "case"}.get(group)
    hit = hits.get(ref_id) or {}
    if (entry and (entry.archived or (wanted and entry.type != wanted))) or hit.get("archived") or hit.get("status") in ("archived", "superseded", "deprecated"):
        return None, None
    if re.fullmatch(r"S[1-4]-\d{8}", ref_id):
        long_ids = {key for key in hits if key.startswith(ref_id + "-")}
        if catalog:
            long_ids.update(e.id for e in catalog.entries if e.type == "case" and e.id.startswith(ref_id + "-"))
        if len(long_ids) > 1:
            return None, None
        if long_ids:
            key = long_ids.pop()
            return (catalog.by_id().get(key) if catalog else None), hits.get(key) or hits.get(ref_id)
    return entry, hits.get(ref_id)


def canonical_id(ref_id, ledger, catalog, group=None):
    entry, hit = resolve_reference(ref_id, ledger, catalog, group)
    return entry.id if entry else (hit or {}).get("id", "")


def _source(hit, cat):
    entry = cat.find(str(hit.get("id") or "")) if cat is not None else None
    if entry is None:
        return hit
    meta = entry.meta or {}
    return {**hit, **meta, "title": entry.title, "verification": entry.verification or hit.get("verification"),
            "archived": entry.archived, "distinguishing_evidence": (meta.get("sections") or {}).get("区分证据")
            or hit.get("distinguishing_evidence")}


def _applicable(row, env_version, today):
    if row.get("archived") or supersede.fully_superseded(row) or row.get("status") in ("archived", "superseded", "deprecated"):
        return False
    if row.get("expires_at") and str(row["expires_at"])[:10] < today:
        return False
    return not (env_version and row.get("versions") and
                versions.judge(dict(row), {"version": env_version}).state == versions.NOT_APPLICABLE)


def _mandatory(row):
    if str(row.get("severity") or "").lower() in ("warn", "warning", "info"):
        return False
    strengths = " ".join(str(row.get(k) or "") for k in ("severity", "verification")).strip()
    if re.search(r"强制|必须|严禁|\b(?:error|must|mandatory|critical|high)\b", strengths, re.I):
        return True
    return bool(re.search(r"必须|严禁|不得|强制|不直接", str(row.get("rule") or row.get("title") or "")))


def _high_score(case):
    try:
        return case.get("conclusion") == "已确认" and float(case.get("score") or 0) >= HIGH_SCORE_PRECEDENT
    except (TypeError, ValueError):
        return False


def adoption_errors(ledger, judgment, cat, env_version, today):
    kb = judgment.kb_adoption
    if kb.precedent_matched and not kb.precedent_id:
        yield "kb_adoption.precedent_id", "gate4.precedent_id", "匹配先例时必须给出真实的案例编号"
    if not kb.precedent_matched and kb.adopted_precedent_ids:
        yield "kb_adoption.adopted_precedent_ids", "gate4.precedent_id", "补充采用的案例与未匹配先例的声明矛盾"
    if not kb.precedent_matched and not kb.precedent_note:
        yield "kb_adoption.precedent_note", "gate4.precedent_note", "请交代先例的核对结果"
    refs = entries(kb.rejected_precedent_evidence_ids, ledger)
    if len(refs) != len(set(kb.rejected_precedent_evidence_ids)):
        yield "kb_adoption.rejected_precedent_evidence_ids", "gate4.refutation", "反证必须全部来自已确认的实测记录"
        refs = []
    roots = entries([eid for r in judgment.confirmed_root_causes() for eid in r.evidence_ids], ledger)
    for hit in ledger.kb_hits.get("rules", ()):
        if not isinstance(hit, Mapping):
            continue
        row = _source(hit, cat)
        rid = row.get("id")
        if not rid or not _applicable(row, env_version, today) or not _mandatory(row):
            continue
        if _refuted(row, refs, kb.not_adopted_reason, roots):
            continue
        if rid not in kb.adopted_rule_ids:
            yield "kb_adoption.adopted_rule_ids", "gate4.rule_not_adopted", f"请采用规范 {rid} 或以实测说明不适用"
        body = str(row.get("rule") or row.get("title") or "")
        forbidden = [c for c in _SPLIT.split(body) if _prohibition(c)]
        if judgment.status == "confirmed" and judgment.actions:
            for required in _required_operations(body):
                if not any(_action_matches(required, act.text) for act in judgment.actions):
                    yield "actions", "gate4.rule_not_followed", f"建议缺少规范 {rid} 明确要求的操作：{required}"
        for i, act in enumerate(judgment.actions):
            if any(_action_matches(c, "。".join((act.text, act.verify, act.rollback))) for c in forbidden):
                yield f"actions[{i}].text", "gate4.rule_conflict", f"建议与已命中规范 {rid} 的禁止条款相抵触"
    yield from _case_errors(ledger, judgment, cat, env_version, today, refs, roots)


def _case_errors(ledger, judgment, cat, env_version, today, refs, roots):
    kb = judgment.kb_adoption
    cases = {p["id"]: p for p in ledger.kb_hits.get("precedents", ()) if isinstance(p, Mapping) and p.get("id")}
    matched = {canonical_id(pid, ledger, cat, "precedents") for pid in kb.matched_ids()}
    matched.discard("")
    for pid in matched:
        cases.setdefault(pid, {"id": pid})
    if refs and matched and not (set(cases) - matched):
        yield "kb_adoption.rejected_precedent_evidence_ids", "gate4.refutation", "同一先例不能同时采用和证伪"
    for pid, hit in cases.items():
        case = _source(hit, cat)
        adopted = canonical_id(pid, ledger, cat, "precedents") in matched
        if not _applicable(case, env_version, today):
            if adopted:
                yield "kb_adoption.precedent_id", "gate4.inapplicable", f"先例 {pid} 不适用于当前环境"
            continue
        if not adopted and not _high_score(case):
            continue
        refuted = not adopted and _refuted(case, refs, kb.not_adopted_reason, roots)
        if not adopted and not refuted:
            yield "kb_adoption.not_adopted_reason", "gate4.precedent_not_adopted", f"请采用先例 {pid} 或以实测说明区分特征"
        for i, act in enumerate(judgment.actions):
            action = "。".join([act.text, act.rollback, act.verify])
            if not refuted and any(_action_matches(anti, action) for anti in _parts(case.get("anti_patterns")) if anti):
                yield f"actions[{i}].text", "gate4.anti_pattern", f"建议触犯先例 {pid} 的禁忌，请核对区分证据"
