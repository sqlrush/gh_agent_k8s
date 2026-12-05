"""按命中条目逐项检查采用、动作禁忌及其区分证据。"""
from __future__ import annotations

import re
from typing import Mapping

from ..kb import supersede, versions
from ..kb.text import normalize, query_tokens
from .grounding import entries, item_text

HIGH_SCORE_PRECEDENT = 0.45
_NEG = r"(?:不应该?|不要|不宜|不可|不能|不得|不必|不建议|禁止|严禁|切勿|避免|无需|无须|拒绝|没有?|未曾|并未|勿|未|不)"
_SPLIT = re.compile(r"[。，；,;！!？?\n]|但(?:是)?|然而|而是|随后|然后|改为")
_VERBS = {
    "终止": r"终止|终结|结束|中止|断开|切断|强杀|杀掉|杀死|干掉|踢掉|踢出|掐断|断掉|关闭|关掉|停掉|kill|terminate",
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
_SESSION = re.compile(
    r"后端(?:进程|线程|会话)?|后台(?:进程|线程)|(?<!审批)(?<!流程)进程|(?<!应用)线程|"
    r"会话|连接(?!池)|session_?id|session|backend_pid|backend|thread_id|lwtid|\bpid\b|\bthread\b",
    re.I | re.ASCII,
)
# 「清理」可以以日志为对象。只有实际处置的是会话/后端，才与终止会话具有同样的后果。
_SESSION_END = re.compile(
    _VERBS["终止"] + r"|清理掉?|清掉|清除|回收掉?|释放|(?<!误)杀(?=\s*(?:会话|进程|线程|连接|后端|根|阻塞|持锁|\d))",
    re.I,
)
_HARD_KILL_VERB = re.compile(r"强杀|杀掉|杀死|干掉|踢掉|踢出|掐断|kill|terminate|(?<!误)杀", re.I)
_DB_ACTOR = re.compile(r"数据库(?:侧|里|中|端)|服务端|(?:由|请|让)\s*(?:值班\s*)?(?:dba|运维|管理员)", re.I)
_APP_ACTOR = re.compile(r"应用(?:侧|端|方|组|负责人)?|连接池", re.I)
_APP_FAIL_SHIFT = re.compile(r"无法|不能|无响应|未响应|失败|超时|处理不了|失效|通知|告知|打招呼")
_DBA_DISPOSE = re.compile(
    r"DBA\s*(?:直接|强行|人工|手工)?(?:处置|处理|清理)(?:该|根|阻塞|持锁|异常|目标|\d+|\s)*(?:会话|进程|连接|后端)"
    r"|\bpg_(?:terminate|cancel)_backend\s*\("
    r"|\balter\s+system\s+kill\s+session\b",
    re.I,
)
_SESSION_QUALIFIER = re.compile(
    r"(?:掉|掉了|数据库(?:侧|端|里|中)?|库里|服务端|后台|后端|进程|异常|目标|相应|对应|指定|该|这个|这条|上述|当前|"
    r"残留|失效|业务|根|阻塞|阻塞源|空闲|持锁|故障|无响应|已经?核对(?:身份)?|已确认|直接|强行|强制|立即|人工|手工|"
    r"号|编号|pid|sessionid|为|[=:：#/]|\d+|的|[（(][^）)]{1,24}[）)]|"
    r"the|stuck|blocking|idle|root|\s)*",
    re.I,
)
_SESSION_SUFFIX = re.compile(
    r"(?:\s*(?:号|编号|为|[=:：#/]|pid|sessionid|\d+|[（(][^）)]{1,24}[）)]|"
    r"上|给|直接|强制|强行|安全|立即|立刻|马上|人工|手工|执行|进行|做|"
    r"由\s*(?:值班\s*)?(?:dba|运维|管理员)|请\s*(?:值班\s*)?(?:dba|运维|管理员)))*\s*",
    re.I,
)
_SESSION_ARTIFACT = re.compile(r"\s*(?:号?\s*[=:：#]?\s*\d+)?\s*(?:的\s*)?"
                               r"(?:过期|异常|运行|历史|采样|跟踪|诊断|临时|执行)*"
                               r"(?:日志|记录|文件|快照|缓存|指标|统计|列表|报告)")
_APPROVAL_POS = re.compile(r"审批|业务(?:方)?(?:确认|同意|批准|授权|许可)|获准|获批")
_NO_APPROVAL = re.compile(
    r"(?:无需|无须|不必|不用|不需要|不经(?:过)?|未经(?:过)?|没有(?:经过)?|没经过|没走|不走|未走|省去|省略|略过|缺乏|缺少|"
    r"跳过|绕过|免除|免去?|不等|不待|未获(?:得)?|未取得|没拿到|未拿到|正在|等待|尚待|有待|边等|在等)"
    r"[^，,。；;]{0,8}(?:变更)?(?:审批|工单|流程|业务(?:方)?(?:确认|同意|批准|授权|许可)|获准|获批)"
    r"|(?:无|待)\s*(?:任何|相关|正式)?(?:变更|业务(?:方)?)?(?:审批|确认|工单|授权|许可)"
    r"|(?:审批|申请|工单)[（(\s]*(?:前|中|流程中|待批|待审|未决|挂起|被(?:拒|驳回|否决|退回)|未予?(?:通过|批准|同意)|"
    r"(?:尚|仍|还)?(?:未|没)(?:有)?(?:通过|完成|同意|批准|获批|落[地实]|下来)|不通过|不同意|不批准|驳回|否决)"
    r"|业务(?:方)?(?:不同意|拒绝|未同意|未批准|驳回|否决|不予批准)"
    r"|(?:事后|后续|先.{0,6}后)(?:补|再走|再补)?(?:审批|确认|报备|工单)"
    r"|(?:未|不|没)获(?:准|批)"
)
_SUBMIT_APP = re.compile(r"(?:提交|发起|提了|提报|上报)[^，,。；;]{0,8}(?:变更)?(?:审批|申请|工单)")
_GRANTED_APP = re.compile(
    r"(?:审批|申请|工单)[^，,。；;]{0,8}(?:已|已经|获)?(?:通过|批准|同意|完成)|获批|获准|"
    r"业务(?:方)?(?:已|已经)?(?:同意|批准|确认可)"
)
_IRRELEVANT_APPROVAL = re.compile(
    r"(?:监控|报表|导出|查询|备份|巡检|日志|归档|只读|保留(?:该|此|当前|这个|这条|原|持锁)?(?:连接|会话|事务)|不(?:去|予)?(?:断开|终止|结束)|继续(?:等待|保留|观察))"
    r"[^，,。；;]{0,14}(?:已|已经|经|获)?(?:变更|业务(?:方)?)?(?:审批|确认|同意|批准|授权|许可)(?:通过)?"
    r"|(?:变更|业务(?:方)?)?(?:审批|确认|同意|批准|授权|许可)"
    r"[^，,。；;]{0,10}(?:保留(?:该|此|当前|这个|这条|原|持锁)?(?:连接|会话|事务)|不(?:去|予)?(?:断开|终止|结束)|继续(?:等待|保留|观察)|报表导出|导出报表|只导出)"
)
_COST_ONLY_CONFIRM = re.compile(
    r"业务(?:方)?确认(?:(?![、，,；;。]|同意|批准|许可|授权|可(?:以)?断开|(?:并且?|且)评估).){0,30}?"
    r"(?:代价|影响|后果|风险|成本)"
)
_APP_FIRST_ACTION = re.compile(
    r"(?:应用(?:侧|端|方|组|负责人)?|连接池|order-api)[^。；;]{0,36}"
    r"(?:回收|归还|释放|重启|重置|关闭.{0,6}连接|提交|回滚|结束.{0,8}事务)",
    re.I,
)
_FALLBACK_FAILURE = re.compile(
    r"(?:如果|若|如遇|如|仅当|仅在|只有|当)(?:"
    r"[^，,。；;]{0,20}(?:应用(?:侧|端|方|组|服务|实例)?|连接池|业务侧)[^，,。；;]{0,20}"
    r"(?:处理不了|无法(?:处理|回收|自愈|恢复|释放|结束|提交|回滚)|不能(?:处理|回收|释放)|未响应|无响应|回收失败|失败|超时|无效|未生效|失效|仍未生效)"
    r"|(?![^，,。；;]{0,16}(?:数据库|巡检|监控|采集|备份|脚本|报表))[^，,。；;]{0,18}"
    r"(?:无法(?:回收|释放|归还|自愈|结束事务)|不能(?:回收|释放)|回收(?:失败|超时|无效)|连接池(?:失效|无响应|无法回收))"
    r")",
    re.I,
)
_APP_POOL_VERB = re.compile(r"回收掉?|归还|释放|关闭|清理掉?|清掉", re.I)
_DB_TARGET_QUAL = re.compile(r"数据库|库里|服务端|后台|后端", re.I)
_SESSION_TO_CONN = re.compile(
    r"[\s=:：#/\d]*(?:对应的?|的)?(?:异常|空闲|持锁|阻塞|故障|该|这[个条]?|上述|应用(?:侧|端)?|连接池(?:中|里)?)*连接(?!池)",
    re.I,
)
_NO_FAILURE = re.compile(r"(?:没有|并未|并非|未曾|未)(?:处理)?(?:失败|失效|超时)|已(?:经)?恢复")
_FALLBACK_OVERRIDE = re.compile(
    r"但(?:是)?|然而|不过|反而|其实|实际|不论|无论|不管|即使|哪怕|不用等|不等|现在就|立刻|马上|直接先|先直接"
)
_FALLBACK_DB_OP = re.compile(
    r"(?:(?:断开|终止|结束|中止|关闭|清理掉?)"
    r"(?:已经?核对(?:身份)?的|已确认的|数据库(?:侧|端|里)?的?|异常的?|持锁的?|阻塞(?:源)?的?|对应的?|这个|这条|该|根|目标|人工|手工|直接|强行|强制|号|编号|pid|sessionid|为|[=:：#/]|\d+|\s)*"
    r"(?:后端(?:进程|线程|会话)?|后台(?:进程|线程)|会话|连接(?!池)|(?<!审批)(?<!流程)进程|(?<!应用)线程|pid(?:/sessionid)?|sessionid)"
    r"(?:\s*(?:号|编号|[=:：#/]|\d+))*"
    r"|(?:把|将|对)?(?:已经?核对(?:身份)?的|数据库(?:侧|端|里)?的?|异常的?|根|阻塞(?:源)?|持锁|该|这个|这条|\d+|\s)*"
    r"(?:后端(?:进程|线程|会话)?|后台(?:进程|线程)|会话|连接(?!池)|(?<!审批)(?<!流程)进程|(?<!应用)线程|pid(?:/sessionid)?|sessionid)"
    r"(?:\s*(?:号|编号|pid|sessionid|为|[=:：#/]|\d+))*(?:直接|强行|强制|人工|手工|立即|给|执行|进行|\s)*"
    r"(?:断开|终止|结束|中止|关闭|清理掉?)"
    r"|DBA\s*(?:直接|强行|人工|手工)?(?:处置|处理|清理)(?:该|根|阻塞|持锁|异常|目标|\d+|\s)*(?:会话|进程|连接|后端))",
    re.I,
)


def _parts(value):
    return (value,) if isinstance(value, str) else tuple(value or ())


def _verbs(text):
    return {name for name, pattern in _VERBS.items() if re.search(pattern, text, re.I)}


def _negated(clause, position):
    prefix = clause[max(0, position - 48):position]
    if re.search(r"(?:不是不|并非不|不能不|不得不|不可不)(?:去|把|将|首选|优先|数据库|侧|端|直接|强行|强制|立即|由|请|dba|\s)*$", prefix, re.I):
        return False
    negations = list(re.finditer(_NEG, prefix))
    if not negations:
        return False
    between = prefix[negations[-1].end():]
    return not re.sub(r"直接|立即|盲目|强行|强制|随意|自行|贸然|手工|人工|首选|优先(?:选择|采用|考虑)?|数据库|运维|异常|阻塞|会话|后端|进程|"
                      r"再|去|让|把|将|由|请|从|在|侧|里|[a-z_0-9=]+|\s", "", between)


def _is_app_only_conn(before, verb_text, obj_text, qualifier="", after_obj=""):
    if _HARD_KILL_VERB.fullmatch(verb_text) or _DB_TARGET_QUAL.search(qualifier):
        return False
    is_conn = bool(re.fullmatch(r"连接", obj_text))
    is_sess_conn = (bool(re.fullmatch(r"会话", obj_text))
                    and bool(_APP_POOL_VERB.fullmatch(verb_text))
                    and bool(_SESSION_TO_CONN.match(after_obj)))
    if not (is_conn or is_sess_conn):
        return False
    actors = list(_APP_ACTOR.finditer(before))
    if not actors:
        return False
    after_app = before[actors[-1].end():]
    return not _DB_ACTOR.search(after_app) and not _APP_FAIL_SHIFT.search(after_app)


def _ends_session(clause):
    for m in _DBA_DISPOSE.finditer(clause):
        if not _negated(clause, m.start()):
            return True
    for verb in _SESSION_END.finditer(clause):
        before, after = clause[:verb.start()], clause[verb.end():]
        if _negated(clause, verb.start()):
            continue
        for obj in _SESSION.finditer(after):
            qual, tail = after[:obj.start()], after[obj.end():]
            if _SESSION_QUALIFIER.fullmatch(qual) and not _SESSION_ARTIFACT.match(tail):
                if not _is_app_only_conn(before, verb.group(), obj.group(), qual, tail):
                    return True
        for obj in _SESSION.finditer(before):
            if _SESSION_SUFFIX.fullmatch(before[obj.end():]):
                qual = before[max(0, obj.start() - 12):obj.start()]
                if not _is_app_only_conn(before[:obj.start()], verb.group(), obj.group(), qual):
                    return True
    return False


def has_valid_approval(text: str) -> bool:
    """确认文本明确要求业务审批/同意，排除否定、驳回、仅提申请、无关审批或仅确认代价。"""
    if not text or _NO_APPROVAL.search(text):
        return False
    cleaned = _IRRELEVANT_APPROVAL.sub("", _COST_ONLY_CONFIRM.sub("", text))
    if _SUBMIT_APP.search(cleaned) and not _GRANTED_APP.search(cleaned):
        return False
    return bool(_APPROVAL_POS.search(cleaned))


def _strip_approved_fallback(action: str) -> str:
    """只剥离位于应用侧首选处置之后、同时满足「应用失败前提 + 有效审批」的单次后备断连。"""
    app_first = None
    for m in _APP_FIRST_ACTION.finditer(action):
        head = re.split(r"[。；;，,\n]", action[:m.start()])[-1]
        if not _negated(head + action[m.start():m.end()], len(head)):
            app_first = m
            break
    if not app_first:
        return action
    out = []
    for seg in re.finditer(r"[^。；;\n]+[。；;\n]?", action):
        s, e = seg.span()
        text = seg.group()
        if e <= app_first.start():
            out.append(text)
            continue
        scan_from = max(0, app_first.end() - s)
        tail = text[scan_from:]
        cut = _approved_fallback_span(tail)
        if cut:
            out.append(text[:scan_from + cut[0]] + "。" + text[scan_from + cut[1]:])
        else:
            out.append(text)
    return "".join(out)


def _approved_fallback_span(tail: str):
    if _NO_FAILURE.search(tail):
        return None
    fail = _FALLBACK_FAILURE.search(tail)
    if fail and not _NO_APPROVAL.search(tail[:fail.start()]):
        after_fail = tail[fail.end():]
        op = _FALLBACK_DB_OP.search(after_fail)
        if op:
            bridge = after_fail[:op.start()]
            if (len(bridge) <= 48 and not _FALLBACK_OVERRIDE.search(bridge)
                    and has_valid_approval(bridge) and not _NO_APPROVAL.search(after_fail[op.end():])):
                return fail.start(), fail.end() + op.end()
    op = _FALLBACK_DB_OP.search(tail)
    if op and not _NO_APPROVAL.search(tail[:op.start()]) and not _FALLBACK_OVERRIDE.search(tail[:op.start()]):
        after_op = tail[op.end():]
        cond = re.match(r"[\s，,（(]*(?:仅限|仅当|仅在|只在|的前提是|必须等)", after_op)
        if (cond and not _FALLBACK_OVERRIDE.search(after_op) and not _NO_APPROVAL.search(after_op)
                and _FALLBACK_FAILURE.search(after_op) and has_valid_approval(after_op)):
            return op.start(), len(tail)
    return None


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
        action = _strip_approved_fallback(action)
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
    if re.match(r"^GS-[A-Z]+-\d+", str(row.get("id") or ""), re.I) and not str(row.get("severity") or "").strip():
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
        if judgment.status == "confirmed":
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
