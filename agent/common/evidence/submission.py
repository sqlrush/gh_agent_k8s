"""提交入口：先核实模型所选根因、动作和知识依据，再从台账整理可写事实。"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from typing import Mapping

from ..triage.candidates import candidate_causes
from . import grounding
from .corrections import Correction, detachable_asides, normalize_material
from .gate import GateResult, GateViolation, MAX_RETRIES, _SYS_SQL_RE, validate
from .schema import StructuredJudgment, VALID_PRIORITIES, VALID_STATUSES


@dataclass(frozen=True)
class Submission:
    judgment: StructuredJudgment
    result: GateResult
    corrections: tuple


def _note(field, old, new, reason, ids=()):
    def text(value):
        return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return Correction(field, text(old), text(new), reason, tuple(ids))


def _records(value):
    if isinstance(value, Mapping):
        return [value]
    return value if isinstance(value, (tuple, list)) else []


def _expand(raw, ledger, changes, errors):
    groups = {c["candidate_id"]: c for c in candidate_causes(ledger.items, query_text=ledger.query_text,
                                                             eval_window=ledger.eval_window)}
    for field in ("root_causes", "root_cause"):
        singles = field == "root_cause"
        records = []
        source = raw.get(field)
        for i, value in enumerate([source] if isinstance(source, str) else _records(source)):
            root = {"candidate_id": value} if isinstance(value, str) else dict(value) if isinstance(value, Mapping) else {}
            key = root.get("candidate_id")
            if key:
                path = field if singles else f"{field}[{i}]"
                group = groups.get(str(key))
                ids = root.get("evidence_ids")
                explicit = list(ids) if isinstance(ids, (list, tuple)) else [ids]
                if group is None or ("evidence_ids" in root and key not in explicit):
                    errors.append(GateViolation(path + ".candidate_id", "gate2.measured_only",
                                                "所选候选没有对应的已确证证据组"))
                else:
                    for k in ("title", "primary_object", "evidence_ids", "confirm_check"):
                        if k not in root:
                            root[k] = group[k]
                            changes.append(_note(path + "." + k, "", root[k], "取所选候选的实测证据组", group["evidence_ids"]))
            records.append(root)
        if field in raw:
            raw[field] = (records[0] if records else None) if singles else records
    return raw


def _shape(raw, changes):
    """可辨认的 JSON 容器和枚举作格式修正，原始字符串绝不会作为实测来源。"""
    data = dict(raw)
    for key in ("actions", "health_issues", "observations", "followups"):
        if key in data and not isinstance(data[key], list):
            value = _records(data[key])
            changes.append(_note(key, data[key], value, "规范列表格式"))
            data[key] = value
    if isinstance(data.get("actions"), list):
        data["actions"] = list(data["actions"])
    if str(data.get("status") or "").strip().lower() not in VALID_STATUSES:
        inferred = ("confirmed" if data.get("root_causes") or data.get("root_cause") or data.get("secondary_cause")
                    else "issues_found" if data.get("health_issues") else "db_normal" if data.get("db_normal") else "inconclusive")
        changes.append(_note("status", data.get("status"), inferred, "按提交内容补全结论状态"))
        data["status"] = inferred
    for i, record in enumerate(data.get("actions") or ()):
        if not isinstance(record, Mapping):
            continue
        act = dict(record)
        data["actions"][i] = act
        for k, default in (("priority", "P2"), ("owner", "app"), ("manual", True)):
            if k not in act or k == "priority" and str(act[k]).strip().upper() not in VALID_PRIORITIES:
                changes.append(_note(f"actions[{i}].{k}", act.get(k), default, "使用缺省处置字段"))
                act[k] = default
    return data


def _support_defaults(j, ledger, changes):
    roots = j.confirmed_root_causes()
    actions = []
    for i, act in enumerate(j.actions):
        if (not act.root_cause_id and len(roots) == 1 and act.evidence_ids
                and set(act.evidence_ids).intersection(grounding.root_ids(roots[0]))
                and not grounding.action_scope_error(act, roots[0], ledger)):
            changes.append(_note(f"actions[{i}].root_cause_id", "", roots[0].id,
                                 "同一对象与实测依据唯一对应此根因", act.evidence_ids))
            act = replace(act, root_cause_id=roots[0].id)
        root = next((r for r in roots if r.id == act.root_cause_id), None)
        if root and not act.evidence_ids and root.evidence_ids:
            changes.append(_note(f"actions[{i}].evidence_ids", [], list(root.evidence_ids),
                                 "引用所选根因的实测依据", root.evidence_ids))
            act = replace(act, evidence_ids=root.evidence_ids)
        actions.append(act)
    return replace(j, actions=tuple(actions))


_SOFT_RULES = {
    "gate1.app_view", "gate1.db_mechanism", "gate1.db_normal_summary", "gate1.inconclusive_fields",
    "gate1.inconclusive_one_step", "gate1.diag_no_unrelated_observations", "gate1.observations_cap",
    "gate2.unsupported_number", "gate3.priority",
    "gate3.no_env_fact_in_high", "gate4.precedent_note",
}


def _hard(v, j):
    if v.rule in _SOFT_RULES:
        return False
    if v.rule == "gate3.action_elements":
        return v.field.endswith(".manual")  # 显式要求自动执行属于安全问题
    if v.rule == "gate1.placeholder":
        return v.field.startswith(("actions", "root_cause", "secondary_cause", "health_issues"))
    if v.rule == "gate1.missing_root":
        return not j.confirmed_root_causes()
    if v.rule == "gate1.issue_fields":
        return any(_SYS_SQL_RE.search(h.action) for h in j.health_issues)
    if v.rule == "gate2.unsupported_object":
        # 在详情中提到未证实的对象可舍弃；把它说成另一原因要退回。
        match = re.search(r"(?:范围：|涉及对象 )(.+)$", v.message)
        suspect = match[1] if match else ""
        fields = [j.mechanism_notes, j.data_interpretation]
        for root in j.confirmed_root_causes():
            if suspect and grounding.mentions(root.title + " " + root.primary_object, suspect):
                return True
            fields += [root.db_mechanism, root.mechanism, root.app_view, root.impact, *root.evidence_points]
        return bool(suspect and any(grounding.mentions(s, suspect) and _ASSERTS_CAUSE.search(s) for s in fields))
    return True


_ASSERTS_CAUSE = re.compile(r"根因|原因|导致|引起|造成|致使|因此|源于|归因|由.{1,24}引发")


def _safety(j):
    """原提交中的操作要素一并核验，不能通过替换正文后绕过红线。"""
    for i, act in enumerate(j.actions):
        for key in ("why", "verify", "rollback", "risk_reason"):
            if _SYS_SQL_RE.search(getattr(act, key)):
                yield GateViolation(f"actions[{i}].{key}", "gate3.no_sys_sql", "处置禁止使用系统 SQL 或内部函数")
        if j.status not in ("confirmed", "issues_found") and re.search(
            r"断开|回收连接|结束会话|杀进程|创建索引|重启|\b(?:alter|drop|vacuum|set)\b", act.text, re.I):
            yield GateViolation(f"actions[{i}].root_cause_id", "gate3.action_unlinked_root",
                                "变更建议没有对应的已确证根因")


def _remove_asides(j, ledger, audit, changes):
    fields = {v.field for v in audit.violations if v.rule == "gate1.no_candidate_list"}
    if not fields or j.status != "confirmed":
        return j, set()
    roots = {root.id: root for root in j.confirmed_root_causes()}
    actions, repaired = list(j.actions), set()
    for i, act in enumerate(actions):
        field = f"actions[{i}].text"
        if field in fields:
            actions[i], notes = detachable_asides(act, roots.get(act.root_cause_id), ledger)
            if notes:
                repaired.add(field)
                changes.extend(_note(field, note, "", "未证实的附带推测已剔除，处置只依据所引实测",
                                     act.evidence_ids) for note in notes)
    return replace(j, actions=tuple(actions)), repaired


def prepare_submission(ledger, raw, *, env_profile=None, catalog=None, initial_corrections=()):
    changes = list(initial_corrections)
    errors = []
    if isinstance(raw, StructuredJudgment):
        raw = raw.to_dict()
    if not isinstance(raw, Mapping):
        changes.append(_note("judgment", raw, {}, "无法识别的判断已收敛为缺证说明"))
        raw = {}
    data = _expand(_shape(raw, changes), ledger, changes, errors)
    j = _support_defaults(StructuredJudgment.from_dict(data), ledger, changes)
    original = validate(ledger, j, env_profile=env_profile, catalog=catalog)
    errors.extend(_safety(j))
    cleaned, repaired = _remove_asides(j, ledger, original, changes)
    errors.extend(v for v in original.violations if _hard(v, j) and
                  not (v.rule == "gate1.no_candidate_list" and v.field in repaired))
    j = cleaned
    if errors:
        return Submission(j, GateResult(False, tuple(errors), ledger.retry_count, ledger.retry_count >= MAX_RETRIES), tuple(changes))
    selected, edits = normalize_material(j, ledger, catalog)
    final = validate(ledger, selected, env_profile=env_profile, catalog=catalog)
    # 再验一次采纳的建议，确保整理措辞不会丢失规范所要求的操作或 D6 执行条件；
    # 若已确证根因的处置被清空或某根因不再保留任何有效处置，则作为硬伤退回。
    hard = [v for v in final.violations if _hard(v, selected)]
    if selected.status == "confirmed":
        dropped = [c for c in edits if c.field.endswith(".text") and not c.replacement and c.reason == "处置正文缺少可采用的做法"]
        kept_roots = {a.root_cause_id for a in selected.actions if a.root_cause_id}
        orig_roots = {a.root_cause_id for a in j.actions if a.root_cause_id}
        req_roots = {r.id for r in selected.confirmed_root_causes() if r.id}
        if dropped and (not selected.actions or (orig_roots - kept_roots)):
            for c in dropped:
                hard.append(GateViolation(c.field, "gate3.empty_text", "处置正文缺少针对实测根因的有效做法，请补充明确可落地的处置"))
        elif dropped:
            for c in dropped:
                hard.append(GateViolation(c.field, "gate3.empty_text", "处置正文缺少可采用的做法，请补充具体处置"))
        elif not selected.actions:
            hard.append(GateViolation("actions", "gate3.empty_text", "已确证根因必须提供至少 1 条有效处置建议"))
        elif len(req_roots) > 1 and (req_roots - kept_roots):
            hard.append(GateViolation("actions", "gate3.empty_text", "每个已确证核心根因均须提供对应的有效处置建议"))
    hard_tuple = tuple(hard)
    return Submission(selected, GateResult(not hard_tuple, hard_tuple, ledger.retry_count,
                                          bool(hard_tuple) and ledger.retry_count >= MAX_RETRIES), tuple(changes) + edits)
