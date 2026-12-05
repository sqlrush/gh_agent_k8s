"""把模型的选择投影到本次实测和已采用的知识原文，记录每个替换或舍弃的字段。"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace

from .. import guc_policy
from ..kb.text import normalize
from . import grounding, kb_policy
from .schema import DbNormalInfo, InconclusiveInfo


@dataclass(frozen=True)
class Correction:
    field: str
    original: str
    replacement: str
    reason: str
    evidence_ids: tuple = ()

    def to_dict(self):
        return {"field": self.field, "original": self.original, "replacement": self.replacement,
                "reason": self.reason, "evidence_ids": list(self.evidence_ids)}

    @classmethod
    def from_dict(cls, d):
        return cls(*(str(d.get(key) or "") for key in ("field", "original", "replacement", "reason")),
                   tuple(d.get("evidence_ids") or ()))


def _as_text(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


class Material:
    def __init__(self, ledger, catalog):
        self.ledger = ledger
        self.catalog = catalog
        self.changes = []
        self.environment = " ".join((ledger.env_summary, *(str(v) for v in ledger.eval_window.values())))

    def change(self, field, old, new, reason, rows=()):
        if old != new:
            self.changes.append(Correction(field, _as_text(old), _as_text(new), reason,
                                           tuple(dict.fromkeys(it.id for it in rows))))
        return new

    def fact(self, field, value, rows, fallback="", context=""):
        """自由文本只有能逐字定位于单个来源才进正向素材，不能拼接两个事实来证明第三个。"""
        if value and _verbatim(value, rows, context):
            return value
        return self.change(field, value, fallback, "采用所引来源的原文" if value else "补全写作要素", rows)

    def root(self, rc, index, context):
        path = f"root_causes[{index}]"
        rows = grounding.entries(rc.evidence_ids + rc.confirm_check.all_ids(), self.ledger)
        chain = grounding.entries(rc.confirm_check.chain_closed_ids, self.ledger)
        primary = next((it for it in chain if it.summary), rows[0] if rows else None)
        evidence = primary.summary if primary else ""
        obj = rc.primary_object
        if not obj or not all(grounding.names_object(v.strip(), " ".join(grounding.item_text(it) for it in rows))
                              for v in re.split(r"[/、，,|]", obj) if v.strip()):
            obj = self.change(path + ".primary_object", obj, " / ".join(primary.objects) if primary else "",
                              "按实测记录点名对象", rows)
        supplements = []
        for i, point in enumerate(rc.evidence_points):
            cleaned = self.fact(f"{path}.evidence_points[{i}]", point, rows, context=self.environment)
            if cleaned:
                supplements.append(cleaned)
        ids = list(rc.evidence_ids)
        text = " ".join((context, rc.title, rc.impact, rc.db_mechanism, rc.mechanism, *rc.evidence_points))
        _append_timeout_ids(self.ledger, rows, rc, text, path, ids, self.change)
        return replace(rc, title=self.fact(path + ".title", rc.title, rows, evidence),
                       primary_object=obj, evidence_ids=tuple(ids),
                       app_view=self.fact(path + ".app_view", rc.app_view, rows, evidence),
                       db_mechanism=self.fact(path + ".db_mechanism", rc.db_mechanism, rows, evidence),
                       impact=self.fact(path + ".impact", rc.impact, rows),
                       mechanism=self.fact(path + ".mechanism", rc.mechanism, rows),
                       evidence_points=tuple(supplements))

    def conditions(self, act, path, rows, source):
        if act.kb_ref_id and guc_policy.recommendations(act.text):
            entry, hit = kb_policy.resolve_reference(act.kb_ref_id, self.ledger, self.catalog)
            declared = (entry.meta.get("action_conditions") if entry else None) or (hit or {}).get("action_conditions")
            if declared:
                canonical = (declared,) if isinstance(declared, str) else tuple(map(str, declared))
                # 原提交已逐项通过 D6 的方向校验，适用条件直接使用原文，保留完整的限制。
                return self.change(path + ".kb_conditions", act.kb_conditions, canonical,
                                   "使用已校验的知识条款原文")
        return tuple(c for i, val in enumerate(act.kb_conditions)
                     if (c := self.fact(f"{path}.kb_conditions[{i}]", val, rows, context=source)))

    def action(self, act, index, roots, kb):
        path = f"actions[{index}]"
        root = next((r for r in roots if r.id == act.root_cause_id), None)
        ids = act.evidence_ids or (root.evidence_ids if root else ())
        self.change(path + ".evidence_ids", act.evidence_ids, ids, "引用所选根因的直接证据")
        rows = grounding.entries(ids + (root.evidence_ids + root.confirm_check.all_ids() if root else ()), self.ledger)
        refs = set(kb.matched_ids() + kb.adopted_rule_ids) | {act.kb_ref_id}
        source = grounding._kb_context(refs, self.ledger, self.catalog)
        target = act.target if _verbatim(act.target, rows) else (root.primary_object if root else "")
        self.change(path + ".target", act.target, target, "使用所选根因的实测对象", rows)
        if root is not None and grounding.action_scope_error(act, root, self.ledger):
            self.change(path + ".text", act.text, "", "处置正文缺少可采用的做法", rows)
            return None
        step = action_step(act.text, rows, source)
        if not step:
            self.change(path + ".text", act.text, "", "处置正文缺少可采用的做法", rows)
            return None
        self.change(path + ".text", act.text, step, "仅采用有依据的处置和适用条件", rows)
        why, verify, risk = action_details(step, rows)
        card = act.risk
        if card:
            card = replace(card, lock_level=self.fact(path + ".risk.lock_level", card.lock_level, rows),
                           rollback_cost=self.fact(path + ".risk.rollback_cost", card.rollback_cost, rows),
                           replication_impact=self.fact(path + ".risk.replication_impact", card.replication_impact, rows),
                           est_duration=self.change(path + ".risk.est_duration", card.est_duration,
                              card.est_duration if grounding.duration_basis(act, self.ledger) else "",
                              "预计耗时只使用同类操作的实测", rows),
                           level=self.change(path + ".risk.level", card.level,
                              card.level if card.level in ("高", "中", "低", "高风险", "中风险", "低风险") else "",
                              "规范风险等级"))
        owner = act.owner if act.owner in ("app", "ops", "dba", "both") else "dba"
        if "由 DBA" in step:
            owner = "both" if "先由应用" in step else "dba"
        elif "由运维" in step or "请运维" in step:
            owner = "ops"
        elif "应用负责人" in step or "应用事务边界" in step:
            owner = "app"
        self.change(path + ".owner", act.owner, owner, "与实际执行该处置的一方一致", rows)
        conditions = self.conditions(act, path, rows, source)
        if _lock_rows(rows) and any(_ZERO_WAITER_GOAL.fullmatch(c.strip())
                                   for c in re.split(r"[。，,；;]", act.verify)):
            verify = "复查同一阻塞链，目标是等待会话数回到 0。"
        return replace(act, text=step, target=target, owner=owner, role=self.fact(path + ".role", act.role, (),
                           act.role if act.role in ("止血", "根治", "优化", "观察", "复查") else ""),
                       evidence_ids=ids, kb_conditions=conditions, risk=card,
                       why=self.fact(path + ".why", act.why, rows, why, source),
                       verify=self.fact(path + ".verify", act.verify, rows, verify, source),
                       risk_reason=self.fact(path + ".risk_reason", act.risk_reason, rows, risk, source),
                       rollback=self.fact(path + ".rollback", act.rollback, rows, context=source))


def _append_timeout_ids(ledger, rows, rc, text, path, ids, change_fn):
    used = grounding.root_ids(rc) | set(ids)
    checks = []
    if _lock_rows(rows) and re.search(r"lockwait_timeout|(?:等锁|锁等待)(?:时长)?(?:上限|超时)", text, re.I):
        checks.append(("lockwait_timeout_seconds", "补列已实测的锁等待配置上限"))
    if re.search(r"statement_timeout|(?:单句|语句|查询)(?:执行)?超时", text, re.I):
        checks.append(("statement_timeout_seconds", "补列已实测的单句超时配置上限"))
    for metric, reason in checks:
        for it in ledger.items:
            if it.source == "env.profile" and it.metric == metric and it.kind == "measured" and it.confirmed and it.id not in used:
                ids.append(it.id)
                used.add(it.id)
                change_fn(path + ".evidence_ids", "", it.id, reason, (it,))


def _verbatim(value, rows, context=""):
    if not value:
        return False
    text = normalize(value).strip(" 。；;")
    if not text:
        return False
    boundary = re.compile(r"(?<![a-z0-9_$])" + re.escape(text) + r"(?![a-z0-9_$])", re.I)
    return any(boundary.search(normalize(grounding.item_text(r))) for r in rows) or bool(
        context and boundary.search(normalize(context)))


# 「回到 0」在这里是复查目标。不能将已经恢复或另外声称的响应时间写成实测或目标。
_ZERO_WAITER_GOAL = re.compile(
    r"(?:请|复查|观察|确认|目标是|处置后|回收后|操作后|完成后|再|\s)*"
    r"(?:等待|等锁|锁等待|阻塞)[^，,。；;\d]{0,32}(?:会话数|等待者数|队列长度|队列)"
    r"\s*(?:应当?|预期)?(?:回到|降至|降为|归于)\s*0\s*(?:个|条)?")


_LOCK_ONLY_METHODS = (
    (r"回滚|rollback", "由应用负责人核实事务状态和影响后人工回滚未提交事务。"),
    (r"(?<![未没不无])(?<!未及时)(?<!高频)提交(?:或回滚|该事务|持锁事务|当前事务|事务)?(?!频次|频率|记录|日志|耗时|延迟|事务行锁)|\bcommit\b",
     "由应用负责人核对业务状态后结束事务，确认应提交或回滚的修改。"),
)
_ACTION_METHODS = (
    (r"测试库.{0,24}(?:验证|评估).{0,24}索引|验证.{0,12}索引", "在测试库验证目标查询的索引方案，比较执行计划与真实耗时。"),
    (r"建(?:立)?(?:.{0,12})?索引|创建.{0,60}索引|create\s+(?:unique\s+)?index|补(?:建|充)?(?:.{0,8})?索引",
     "评估维护窗口和空间后，在目标表为本次查询建立匹配的索引。"),
    (r"统计信息|analy[sz]e", "为目标表重新收集统计信息后复查同一语句的执行计划。"),
    (r"vacuum|清理死元组", "在维护窗口对目标表执行清理，随后复查死元组和空间变化。"),
    (r"(?:去掉|删除|移除|移出|精简|裁掉|缩减).{0,24}(?:排序|order\s+by)|(?:排序|order\s+by).{0,16}(?:移除|移出|去掉|删除|精简)",
     "核对业务返回顺序后，移除查询中无业务用途的排序键。"),
    (r"事务.{0,8}(?:边界|范围)|缩短.{0,6}事务|finally|事务内|外部调用", "核对应用事务边界，缩短持锁区间，检查异常分支是否能及时结束事务。"),
    (r"重写|改写|优化.{0,10}(?:查询|语句|SQL)", "针对已定位的查询调整写法，用相同输入复查计划与运行时间。"),
    (r"复查|观察|检查|核对|确认|采集|调取|排查|跟踪|监控|补查|复核|比对|测量|回放|关注", "按同一对象和时段复查已采集的指标。"),
)


def _session_action_step(text, rows):
    clauses = [c for c in re.split(r"[。；;，,]|但(?:是)?|改为", normalize(text)) if c.strip()]
    kill = any(kb_policy._ends_session(c) for c in clauses)
    _conn_mod = r"(?:会话\s*(?:号?\s*[=:：#]?\s*\d+\s*)?(?:对应的?|的)?|应用(?:侧|端)?|连接池(?:中|里)?|异常|空闲|持锁|阻塞|对应|该|的|\s)*"
    app_recycle = _selected_step(
        rf"(?:回收|归还|重置|重启){_conn_mod}(?:连接池|连接)|"
        r"(?:连接池|连接)(?:的)?(?:回收|归还|重置|重启)(?!前|监控|配置)|"
        rf"释放{_conn_mod}连接池?|关闭(?:异常|空闲|持锁|对应|该)*连接|"
        rf"(?:在|由|请)应用(?:侧|端|方)?(?:清理掉?|清掉){_conn_mod}连接",
        text,
    )
    app_end_xact = _lock_rows(rows) and _selected_step(
        r"(?:应用(?:侧|方|端|负责人)?[^。；;]{0,24})?(?:结束|释放)(?:该|此|当前|未提交|异常|阻塞)?(?:持锁|未提交|异常|阻塞)?(?:事务|行锁|事务锁)",
        text,
    )
    is_boundary_fix = _lock_rows(rows) and _selected_step(
        r"事务.{0,6}(?:边界|范围|区间)|(?:缩短|收短).{0,6}事务|移出(?:数据库)?事务|异常(?:分支|路径).{0,10}回滚",
        text,
    )
    if _lock_rows(rows) and _selected_step(r"(?:让|由|请)应用(?:方|负责人)?(?:核实后|确认后|尽快|及时|立即)?提交(?:或|/|或者)回滚", text):
        return "由应用负责人核对业务结果，提交或回滚持锁事务，随后复查阻塞链和等待请求。"
    if is_boundary_fix and not kill and not app_end_xact and not _selected_step(
        r"(?:立即|尽快|马上|先由应用|先走应用|联系应用|通知应用).{0,18}(?:回收|释放连接|重启连接池|回滚该)", text
    ):
        return "核对应用事务边界，缩短持锁区间，检查异常分支是否能及时结束事务。"
    has_approval = kb_policy.has_valid_approval(text)
    if (app_recycle or app_end_xact) and kill:
        if has_approval:
            return "先由应用侧回收持锁连接。如应用侧无法处理，取得业务确认并评估回滚影响后，再由 DBA 人工处置阻塞会话。"
        return "先由应用侧回收持锁连接。如应用侧无法处理，评估回滚影响后，由 DBA 人工处置阻塞会话。"
    if app_end_xact:
        return "由应用负责人核对请求并由应用侧结束持锁事务，释放锁后复查阻塞链和等待请求。"
    if app_recycle:
        return "由应用负责人核对持锁事务并回收对应连接。" if _lock_rows(rows) else "由应用负责人核对并回收对应连接。"
    if kill:
        if has_approval:
            return "先由业务确认会话可以断开，并核对未提交事务的回滚影响，再由 DBA 人工断开目标会话。"
        return "先核对未提交事务的回滚影响，再由 DBA 人工断开目标会话。"
    if is_boundary_fix:
        return "核对应用事务边界，缩短持锁区间，检查异常分支是否能及时结束事务。"
    return ""


def _guc_action_step(text, source):
    if not re.search(r"\b(?:set|set_config)\b|gs_guc|(?:调大|调小|调整|设置|调低|调高|开启|启用|关闭)\s*[a-z_]", text, re.I):
        return ""
    words = re.findall(r"\b[a-z][a-z0-9_]*_[a-z0-9_]+\b", text, re.I | re.ASCII)
    if not words:
        return ""
    if all(p in guc_policy.OBSERVABILITY for p in words):
        return "若缺少诊断所需的采样，请运维评估开启 " + "、".join(dict.fromkeys(words)) + " 后采集。"
    if all(p in guc_policy.CATEGORY or grounding.mentions(source, p) for p in words):
        operation = next((m.group() for m in re.finditer(r"调大|调小|调低|调高|开启|启用|关闭", text)), "调整")
        basis = "并按规范" if all(grounding.mentions(source, p) for p in words) else "及当前配置后"
        return "由运维核对适用条件" + basis + "人工" + operation + " " + "、".join(dict.fromkeys(words)) + "。"
    return ""


def _batch_commit_step(text, source):
    if not _selected_step(r"(?:拆|合)批|批量提交|合并.{0,8}小事务|降低提交频次", text):
        return ""
    if source and re.search(r"小事务|批量提交|提交频次|刷盘", source):
        return "按规范在应用侧合并高频小事务或控制批量提交粒度，降低日志刷盘争用。"
    return "在应用侧合并高频小事务或控制批量提交粒度，降低日志提交争用。"


def action_step(text, rows, source):
    """现场事实取原文；另可选择处置方法，避免把选择中附带的现场断言当成证据。"""
    if _verbatim(text, rows, source):
        return text
    if not text or grounding._PLACEHOLDER.search(text) or grounding._EMPTY_DETAIL.fullmatch(text):
        return ""
    if re.search(r"(?:逐一|轮流|依次|逐个)(?:尝试|试)", text):
        return ""
    lock_candidates = _LOCK_ONLY_METHODS if _lock_rows(rows) else ()
    return (
        _session_action_step(text, rows)
        or _guc_action_step(text, source)
        or _batch_commit_step(text, source)
        or next((step for pattern, step in (*lock_candidates, *_ACTION_METHODS) if _selected_step(pattern, text)), "")
    )


_PAREN_COMMA = re.compile(r"\([^()]{1,120}\)|（[^（）]{1,120}）")


def _selected_step(pattern, text):
    from .kb_policy import _negated
    masked = _PAREN_COMMA.sub(lambda m: m.group().replace(",", " ").replace("，", " "), normalize(text))
    clauses = re.split(r"[。；;，,]|但(?:是)?|改为", masked)
    return any(not _negated(clause, hit.start()) for clause in clauses for hit in re.finditer(pattern, clause, re.I))


_ASIDE = re.compile(r"（([^（）()]*)）|\(([^（）()]*)\)")
_RELIANT = re.compile(r"据此|基于(?:该|此|上述)(?:推断|猜测|判断|假设)|(?:若|如(?:果)?)(?:上述|这一|这一点|该判断)?"
                     r"(?:属实|成立|为真)|因此(?:应|需|请|建议)|若是这样|前述原因")
_GUESS_AFFECTS_ACTION = re.compile(r"根因|主因|前提|风险|代价|安全|审批|权限|可回滚|只读事务|无(?:须|需)(?:核对|确认)|"
                                  r"(?:没有|不会|无|未)(?:影响|涉及|修改|写入|丢失)|"
                                  r"(?:应当?|请|建议|才可|可直接|可以|必须|需要)(?:立即|先|直接)?"
                                  r"(?:断开|结束|重启|清理|回收|删除|回滚|提交|执行|调大|调小)|"
                                  r"(?:是|为|就是)(?:要处置的|该|本次的?)?(?:阻塞源|根会话|目标会话|目标表)")
_DISRUPTIVE = re.compile(r"断开|终止|强杀|结束(?:根|阻塞)?会话|重启|删除|全量清理|"
                         r"\b(?:alter|drop|vacuum|set|kill)\b|调大|调小|全量回滚", re.I)


def detachable_asides(act, root, ledger):
    """只删除独立解释性旁注。主体、前提、风险和依赖该猜测的动作仍须退回。"""
    notes = [m for m in _ASIDE.finditer(act.text)
             if grounding._SPECULATION.match((m[1] or m[2]).strip())]
    if not notes or not root or not act.evidence_ids:
        return act, ()
    for m in notes:
        before = re.split(r"[，,。；;]", act.text[:m.start()])[-1]
        after = act.text[m.end():].lstrip(" ，,。；;")
        if (_GUESS_AFFECTS_ACTION.search(m[0]) or re.search(r"若|如果|仅当|一旦|由于|因为|根据|依据|基于|对象是|风险为", before)
                or re.match(r"时|则|才|就|因此|所以|据此|成立后|属实后", after)):
            return act, ()
    rest = act.text
    for m in reversed(notes):
        rest = rest[:m.start()] + rest[m.end():]
    if (grounding._SPECULATION.search(rest) or _RELIANT.search("。".join((rest, act.why, act.verify,
                                                                        act.rollback, act.risk_reason)))):
        return act, ()
    cleaned = replace(act, text=rest)
    rows = grounding.entries(root.evidence_ids + root.confirm_check.all_ids() + act.evidence_ids, ledger)
    named = any(grounding.names_object(obj, rest) for row in rows for obj in row.objects)
    lock_step = (_lock_rows(rows) and _selected_step(r"提交|回滚|回收|归还", rest)
                 and (named or re.search(r"持锁(?:事务|连接)|阻塞源|根会话", rest)))
    if not lock_step and not (named and action_step(rest, rows, "")):
        return act, ()
    disruptive = _DISRUPTIVE.findall(rest)
    if disruptive and not _verbatim(rest, rows):
        measured_disconnect = (all(re.fullmatch(r"断开|终止|结束(?:根|阻塞)?会话", op) for op in disruptive)
                               and any(row.source == "confirm.xact_rollback_risk" for row in rows))
        if not (named and measured_disconnect and re.search(r"核对|业务确认|审批", rest)):
            return act, ()
    if grounding.action_scope_error(cleaned, root, ledger):
        return act, ()
    return cleaned, tuple(m[1] or m[2] for m in notes)


def _lock_rows(rows):
    return any(r.category in ("lock", "lockwait") or r.source == "triage.lock_chain" for r in rows)


def action_details(step, rows):
    if _lock_rows(rows):
        return ("解除实测记录中的持锁关系，使等待写入能够继续。", "复查同一会话的阻塞链及等待者数量。",
                "先由业务核对未提交修改，评估事务回滚和业务重试的代价。")
    if "索引" in step or "计划" in step or "查询" in step:
        return ("针对本次查询的执行路径。", "用相同输入比较执行计划与运行时间。",
                "变更前评估锁和空间需求，并保留原方案以便回退。")
    return ("针对本次实测异常涉及的对象。", "复查目标对象的同一指标，与本次采样或基线比较。",
            "先由负责人确认操作范围和回退条件。")


_CHANGE_TYPES = {"DDL": r"ddl|结构|索引", "统计/回收更新": r"统计|analyze|vacuum", "GUC 参数变化": r"GUC|参数|配置"}


def change_coverage(ledger):
    for item in ledger.items:
        if item.source == "triage.changes" and item.kind == "measured" and item.confirmed:
            missing = tuple(label for label in _CHANGE_TYPES if label + "未取数" in item.summary)
            if missing:
                return item, missing
    return None, ()


def _trace_coverage(m, trace):
    item, missing = change_coverage(m.ledger)
    if not item:
        return trace
    kept = []
    for i, ex in enumerate(trace.excluded):
        subject = ex.hypothesis
        types = {label for label, pattern in _CHANGE_TYPES.items() if re.search(pattern, subject, re.I)}
        if set(missing).intersection(types) or (not types and re.search(r"变更|改动|发布|上线", subject)):
            m.change(f"investigation_trace.excluded[{i}]", ex.to_dict(), "", "变更采集未覆盖该排除结论", (item,))
        else:
            kept.append(ex)
    return replace(trace, excluded=tuple(kept))


def normalize_material(judgment, ledger, catalog=None):
    m = Material(ledger, catalog)
    context = " ".join((judgment.data_interpretation, judgment.mechanism_notes,
                        *(a.text + " " + a.why for a in judgment.actions)))
    roots = tuple(m.root(rc, n, context) for n, rc in enumerate(judgment.confirmed_root_causes()))
    by_ids = tuple(eid for r in roots for eid in r.evidence_ids + r.confirm_check.all_ids())
    rows = grounding.entries(by_ids if roots else ledger.measured_confirmed_ids(), ledger)
    kb = judgment.kb_adoption
    reason_rows = grounding.entries(kb.rejected_precedent_evidence_ids, ledger)
    note = ("本次没有采用知识库先例。" if not kb.matched_ids() else "本次采用已核对的知识库先例。")
    kb_source = grounding._kb_context(set(kb.matched_ids() + kb.adopted_rule_ids), ledger, catalog)
    kb = replace(kb, precedent_note=m.fact("kb_adoption.precedent_note", kb.precedent_note, rows, note, kb_source),
                 not_adopted_reason=m.fact("kb_adoption.not_adopted_reason", kb.not_adopted_reason, reason_rows,
                     "；".join(it.summary for it in reason_rows) if kb.not_adopted_reason else ""),
                 defect_verdict=m.fact("kb_adoption.defect_verdict", kb.defect_verdict, rows, context=kb_source))
    actions = tuple(a for n, act in enumerate(judgment.actions) if (a := m.action(act, n, roots, kb)))
    changes = dict(root_causes=roots, root_cause=roots[0] if len(roots) == 1 else None,
                   investigation_trace=_trace_coverage(m, judgment.investigation_trace),
                   secondary_cause=None, kb_adoption=kb, actions=actions)
    secondary = judgment.secondary_cause
    if secondary and secondary.contribution_pct is not None:
        evidence = grounding.entries(secondary.evidence_ids + secondary.confirm_check.magnitude_ids, ledger)
        measured = next((i.contribution_pct for i in evidence if i.contribution_pct is not None), None)
        m.change("secondary_cause.contribution_pct", secondary.contribution_pct, measured,
                 "贡献比例取该根因的实测记录", evidence)
    for field in ("data_interpretation", "mechanism_notes", "followup_prompt"):
        changes[field] = m.fact(field, getattr(judgment, field), rows, context=m.environment)
    changes.update(_status_material(m, judgment, rows))
    return replace(judgment, **changes), tuple(m.changes)


def _status_material(m, judgment, rows):
    status = judgment.status
    observations = []
    for i, obs in enumerate(judgment.observations):
        if (status in ("healthy", "issues_found") and len(observations) < 5 and
                any(_verbatim(obs.metric, [it]) and _verbatim(obs.value, [it]) for it in rows)):
            observations.append(replace(obs, note=m.fact(f"observations[{i}].note", obs.note, rows)))
        else:
            m.change(f"observations[{i}]", obs.to_dict(), "", "诊断无关或未测得的观察不进正文")
    fields = dict(observations=tuple(observations))
    if status == "inconclusive":
        inc = judgment.inconclusive or InconclusiveInfo("", "", "")
        fields["inconclusive"] = InconclusiveInfo(
            m.fact("inconclusive.confirmed_so_far", inc.confirmed_so_far, rows,
                   rows[0].summary if rows else "本次没有可用于确认根因的实测记录。"),
            m.fact("inconclusive.missing_evidence", inc.missing_evidence, rows, "缺少故障时段内能把问题对象与症状连起来的记录。"),
            m.fact("inconclusive.next_step", inc.next_step, rows, "请补充故障发生时同一对象的运行记录。"))
        if judgment.actions:
            m.change("actions", [a.to_dict() for a in judgment.actions], "", "缺证时仅保留一个取证动作")
            fields["actions"] = ()
    if status == "db_normal":
        dn = judgment.db_normal or DbNormalInfo("")
        metrics = tuple(s for i, v in enumerate(dn.key_metrics) if
                        (s := m.fact(f"db_normal.key_metrics[{i}]", v, rows)))
        handoff = "请结合同一时段的应用日志和连接池记录检查请求在哪个环节等待。"
        fields["db_normal"] = DbNormalInfo(m.fact("db_normal.summary", dn.summary, rows,
            "本次采集的数据库侧指标见下方实测记录。"), metrics,
            m.fact("db_normal.handoff_direction", dn.handoff_direction, rows, handoff))
    if status == "issues_found":
        issues = []
        for i, issue in enumerate(judgment.health_issues):
            evidence = grounding.entries(issue.evidence_ids, m.ledger)
            p = f"health_issues[{i}]"
            step = action_step(issue.action, evidence, "") or "请由负责人复查该对象的同一指标。"
            issues.append(replace(issue, title=m.fact(p + ".title", issue.title, evidence,
                evidence[0].summary if evidence else ""), impact=m.fact(p + ".impact", issue.impact, evidence,
                "实测记录列在下方。"), action=m.change(p + ".action", issue.action, step, "保留可核对的处置", evidence),
                severity=m.change(p + ".severity", issue.severity, issue.severity if issue.severity in ("P0", "P1", "P2", "INFO") else "P2", "规范优先级")))
        fields["health_issues"] = tuple(issues)
    return fields
