"""提交入口：先核实模型所选根因、动作和知识依据，再从台账整理可写事实。"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from typing import Mapping, Optional

from ..kb.catalog import Catalog

from ..triage.candidates import candidate_causes
from . import grounding
from .corrections import Correction, detachable_asides, normalize_material
from .gate import GateResult, GateViolation, MAX_RETRIES, _SYS_SQL_RE, _extract_env_version, _today_str, validate
from .ledger import EvidenceLedger
from .schema import StructuredJudgment, VALID_OWNERS, VALID_PRIORITIES, VALID_STATUSES


@dataclass(frozen=True)
class Submission:
    judgment: StructuredJudgment
    result: GateResult
    corrections: tuple
    ledger: Optional[EvidenceLedger] = None
    catalog: Optional[Catalog] = None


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
        if data.get("status"):
            inferred = "inconclusive"
        else:
            inferred = ("confirmed" if data.get("root_causes") or data.get("root_cause") or data.get("secondary_cause")
                        else "issues_found" if data.get("health_issues") else "db_normal" if data.get("db_normal") else "inconclusive")
        changes.append(_note("status", data.get("status"), inferred, "旧格式根据已选结论读取，无法识别的状态按缺证收口"))
        data["status"] = inferred
    for i, record in enumerate(data.get("actions") or ()):
        if not isinstance(record, Mapping):
            continue
        act = dict(record)
        data["actions"][i] = act
        for key, valid, normalize in (("priority", VALID_PRIORITIES, str.upper), ("owner", VALID_OWNERS, str.lower)):
            if act.get(key) and normalize(str(act[key]).strip()) not in valid:
                changes.append(_note(f"actions[{i}].{key}", act[key], "", "未采用无法识别的处置字段"))
                del act[key]
    return data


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
            actions[i], notes = detachable_asides(act, grounding.resolve_action_root(act, tuple(roots.values()), ledger), ledger)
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
    j = StructuredJudgment.from_dict(data)
    original = validate(ledger, j, env_profile=env_profile, catalog=catalog)
    errors.extend(_safety(j))
    cleaned, repaired = _remove_asides(j, ledger, original, changes)
    errors.extend(v for v in original.violations if _hard(v, j) and
                  not (v.rule == "gate1.no_candidate_list" and v.field in repaired))
    j = cleaned
    if errors:
        return Submission(j, GateResult(False, tuple(errors), ledger.retry_count, ledger.retry_count >= MAX_RETRIES), tuple(changes), ledger, catalog)
    selected, edits = normalize_material(j, ledger, catalog, env_version=_extract_env_version(env_profile), today=_today_str())
    # 核查投影后的实际动作。被摘除的写作说明不改变已校验的根因或先例判断。
    audit_judgment = replace(j, actions=selected.actions, health_issues=selected.health_issues)
    final = validate(ledger, audit_judgment, env_profile=env_profile, catalog=catalog)
    hard = [v for v in final.violations if _hard(v, audit_judgment)]
    hard.extend(_missing_actions(selected, edits))
    violations = tuple(hard)
    return Submission(selected, GateResult(not violations, violations, ledger.retry_count,
                      bool(violations) and ledger.retry_count >= MAX_RETRIES), tuple(changes) + edits, ledger, catalog)


def _missing_actions(judgment, edits):
    if judgment.status in ("confirmed", "issues_found"):
        for change in edits:
            if change.field.endswith(".text") and change.reason == "处置正文缺少可采用的做法":
                yield GateViolation(change.field, "gate3.empty_text", "建议中缺少证据支持的具体做法")
    if judgment.status == "issues_found":
        cited = {eid for act in judgment.actions for eid in act.evidence_ids}
        for i, issue in enumerate(judgment.health_issues):
            if not issue.action and not cited.intersection(issue.evidence_ids):
                yield GateViolation(f"health_issues[{i}].action", "gate3.empty_text", "已确证的巡检异常缺少对应的有效建议")
