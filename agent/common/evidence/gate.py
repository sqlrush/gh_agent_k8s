"""通用证据门(EvidenceGate) —— 五道硬校验 + D3 退回上限 + D6 四条件参数放行。

五道硬校验(对齐 RULINGS 第十/十一节):
  1. 已确证核心根因闸: confirmed 允许 1 个及以上与问题强相关的核心根因(按影响排序,均须点名对象、
     不含未确证原因/候选列表措辞);诊断类回答严禁附带与根因无关的观察项(健康检查保留 observations ≤ 5);
     inconclusive 必填 3 项且仅 1 个下一步动作(禁 P0/P1);
  2. 确证四条件闸: 每一个已确证核心根因均须通过 exists / time_match / magnitude / chain_closed 四条件,
     且全引台账 measured+confirmed 真实证据;
  3. 建议可靠性、根因挂钩与 D6 四条件放行闸:
     - 取消 P0/P1 数量上限,改为每条高优建议必须挂钩某个已确证根因、引用台账实测证据,禁可观测开关/环境事实/系统 SQL;
     - 清单内参数写法违规静态拦截不动;清单外参数仅在同时满足 D6 全部 4 条件时放行;
  4. 知识库采用与反向禁令闸: 高分已确认先例/强制规范未采用须说明理由,触犯先例 anti_patterns 且未证伪则拦住;
  5. 引用真实性闸: 所有 kb_ref_id / precedent_id / adopted_rule_ids 必须真实存在(防模型编造编号)。
"""
from __future__ import annotations

import datetime as _dt
import pathlib
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .. import guc_policy
from ..kb import catalog as kbcatalog
from ..kb import supersede as kbsup
from ..kb import versions as kbversions
from .ledger import EvidenceItem, EvidenceLedger
from .schema import (
    VALID_PRIORITIES,
    VALID_STATUSES,
    ActionItem,
    StructuredJudgment,
)

MAX_RETRIES = 2
MAX_OBSERVATIONS = 5
HIGH_SCORE_PRECEDENT = 0.45

# 未确证原因 / 候选列表措辞拦截(允许已确证的多个根因,但严禁未确证猜测与候选列表)
_CANDIDATE_LIST_PATTERNS = (
    re.compile(r"可能原因\s*[12一二]"),
    re.compile(r"候选原因"),
    re.compile(r"可能是.{1,40}也可能是"),
    re.compile(r"(?:原因|根因)\s*(?:可能|大概|或许|怀疑)是"),
    re.compile(r"尚不确定.{0,12}可能"),
    re.compile(r"可能有以下几点|以下几种可能"),
)

# 根因标题里点名具体对象的常见形态(若 primary_object 为空时的兜底识别)
_CONCRETE_OBJ_RE = re.compile(
    r"(?:pid\s*=\s*\d+|会话\s*\d+|sql_id|unique_sql_id|[a-zA-Z_][\w$]*\.[a-zA-Z_][\w$]*"
    r"|[a-zA-Z][a-zA-Z0-9_-]{2,}|idx_[a-zA-Z0-9_]+|lc_collate|排序规则|发版|DDL|索引|语句|事务|表|批处理|作业)",
    re.I,
)

# 禁止进正文/动作的系统 SQL
_SYS_SQL_RE = re.compile(
    r"\b(?:select\s+.{0,80}\bfrom\s+(?:pg_|gs_|dbe_perf\.|information_schema\.)"
    r"|pg_terminate_backend\s*\(|pg_cancel_backend\s*\()",
    re.I | re.S,
)

# 纯环境事实描述(不应编入 P0/P1 处置)
_NON_ACTION_FACT_RE = re.compile(
    r"^(?:当前(?:环境|实例|版本|主备|备机)|实例(?:为|采用|运行在)|系统版本(?:为|是))",
)

# 强制规范判定词
_MANDATORY_RULE_RE = re.compile(r"强制|必须|严禁|must|mandatory|critical|high", re.I)

# D6 动作里表达适用条件的标记词(用于条目未声明结构化 action_conditions 时的兜底核对)
_CONDITION_MARKER_RE = re.compile(r"仅当|前提|适用(?:于|条件)|需先|满足.{1,20}时|变更窗口|业务低峰|停机窗口")


@dataclass(frozen=True)
class GateViolation:
    field: str
    rule: str
    message: str

    def to_dict(self) -> Dict[str, str]:
        return {"field": self.field, "rule": self.rule, "message": self.message}


@dataclass(frozen=True)
class GateResult:
    ok: bool
    violations: Tuple[GateViolation, ...] = ()
    retry_count: int = 0
    must_degrade: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "retry_count": self.retry_count,
            "must_degrade": self.must_degrade,
            "violations": [v.to_dict() for v in self.violations],
        }


def _today_str(today: str = "") -> str:
    return today.strip() or _dt.date.today().isoformat()


def _extract_kernel_version_str(raw: str) -> str:
    """从 version() 原文优先提取 GaussDB/openGauss 版本号,避免误取前导 PostgreSQL 9.2.4。"""
    text = str(raw or "").strip()
    if not text:
        return ""
    m = re.search(
        r"(?:GaussDB\s+Kernel|GaussDB|openGauss-lite|openGauss|MogDB)\s+"
        r"([0-9]+(?:\.[0-9]+)*(?:-[A-Za-z0-9]+)?(?:\.SPC[0-9]+)?)",
        text,
        re.I,
    )
    return m.group(1) if m else text


def _extract_env_version(env_profile: Any) -> str:
    if env_profile is None:
        return ""
    if isinstance(env_profile, Mapping):
        vl = env_profile.get("version_layer")
        if isinstance(vl, Mapping):
            for k in ("patch", "major"):
                v = str(vl.get(k) or "").strip()
                if v:
                    return v
        for k in ("version", "version_short", "engine_version", "version_raw"):
            v = str(env_profile.get(k) or "").strip()
            if v:
                return _extract_kernel_version_str(v)
        fp = env_profile.get("fingerprint")
        if isinstance(fp, Mapping):
            return _extract_kernel_version_str(str(fp.get("version_raw") or ""))
        return ""
    vl = getattr(env_profile, "version_layer", None)
    if vl is not None:
        for attr in ("patch", "major"):
            val = getattr(vl, attr, None)
            if val:
                return str(val).strip()
    for attr in ("version", "version_short", "engine_version"):
        val = getattr(env_profile, attr, None)
        if val:
            return _extract_kernel_version_str(str(val))
    fp = getattr(env_profile, "fingerprint", None)
    if fp is not None:
        return _extract_kernel_version_str(str(getattr(fp, "version_raw", "") or ""))
    return ""


def _resolve_catalog(
    catalog: Optional[kbcatalog.Catalog],
    kb_dir: Optional[pathlib.Path],
) -> Optional[kbcatalog.Catalog]:
    if catalog is not None:
        return catalog
    if kb_dir is not None and pathlib.Path(kb_dir).is_dir():
        try:
            return kbcatalog.load(pathlib.Path(kb_dir))
        except (OSError, ValueError, RuntimeError) as exc:
            import sys as _sys
            print("warn: 证据门加载知识库目录失败(%s)" % exc, file=_sys.stderr)
            return None
    return None


def _find_kb_record(
    ref_id: str,
    cat: Optional[kbcatalog.Catalog],
    ledger: EvidenceLedger,
) -> Tuple[Optional[kbcatalog.Entry], Optional[Mapping[str, Any]]]:
    """在 catalog 与 ledger.kb_hits 中查找知识库条目。"""
    key = ref_id.strip()
    if not key:
        return None, None
    entry = cat.find(key) if cat is not None else None
    hit: Optional[Mapping[str, Any]] = None
    for rows in ledger.kb_hits.values():
        if not isinstance(rows, list):
            continue
        for r in rows:
            if isinstance(r, Mapping) and str(r.get("id") or "").strip() == key:
                hit = r
                break
        if hit is not None:
            break
    return entry, hit


# ---------------------------------------------------------------- 门 1: 已确证核心根因闸(不限个数,禁未确证与无关发现)

def _check_gate1_single_root(
    ledger: EvidenceLedger,
    judgment: StructuredJudgment,
    violations: List[GateViolation],
) -> None:
    if judgment.status not in VALID_STATUSES:
        violations.append(GateViolation(
            "status", "gate1.status",
            "status=%r 非法,必须为 %s 之一" % (judgment.status, "/".join(VALID_STATUSES)),
        ))
        return

    # 诊断类回答严禁附带与本次问题无关的观察项;健康检查保留观察项(≤5 条)
    if judgment.status in ("confirmed", "db_normal", "inconclusive"):
        if judgment.observations:
            violations.append(GateViolation(
                "observations", "gate1.diag_no_unrelated_observations",
                "诊断类回答不允许附带与本次问题无关的观察项(共 %d 条);无关发现仅留结论包或待健康检查时再报"
                % len(judgment.observations),
            ))
    elif len(judgment.observations) > MAX_OBSERVATIONS:
        violations.append(GateViolation(
            "observations", "gate1.observations_cap",
            "观察项共 %d 条,超过上限 %d 条" % (len(judgment.observations), MAX_OBSERVATIONS),
        ))

    ev_map = ledger.by_id()

    if judgment.status == "confirmed":
        roots = judgment.confirmed_root_causes()
        if not roots:
            violations.append(GateViolation(
                "root_causes", "gate1.missing_root",
                "status=confirmed 必须提供至少 1 个已确证核心根因(root_causes 或 root_cause)",
            ))
        for idx, rc in enumerate(roots):
            prefix = "root_causes[%d]" % idx if len(roots) > 1 else "root_cause"
            if not rc.title:
                violations.append(GateViolation(prefix + ".title", "gate1.missing_root", "核心根因缺少标题(title)"))
                continue
            if not rc.primary_object and not _CONCRETE_OBJ_RE.search(rc.title):
                violations.append(GateViolation(
                    prefix + ".primary_object", "gate1.primary_object_required",
                    "核心根因必须点名到具体对象(会话号/应用/SQL/表/变更/排序规则等),不能只写笼统类别",
                ))
            if not rc.app_view:
                violations.append(GateViolation(prefix + ".app_view", "gate1.app_view", "根因缺少应用视角说明(app_view)"))
            if not rc.db_mechanism:
                violations.append(GateViolation(prefix + ".db_mechanism", "gate1.db_mechanism", "根因缺少数据库机制说明(db_mechanism)"))
            if not rc.evidence_ids:
                violations.append(GateViolation(prefix + ".evidence_ids", "gate1.evidence_ids", "根因必须引用至少 1 条实测证据编号"))
            combined = "%s %s %s %s" % (rc.title, rc.app_view, rc.db_mechanism, rc.mechanism)
            for pat in _CANDIDATE_LIST_PATTERNS:
                if pat.search(combined):
                    violations.append(GateViolation(
                        prefix, "gate1.no_candidate_list",
                        "根因描述包含未确证猜测或候选列表措辞(%s);未确证原因不得出现在已确证结论中" % pat.pattern,
                    ))
                    break

        # 兼容旧调用方传 secondary_cause 时校验实测证据(不再设 30% 硬门槛)
        sc = judgment.secondary_cause
        if sc is not None and sc.title:
            if not sc.evidence_ids or any(
                (eid not in ev_map) or (not ev_map[eid].confirmed) or (ev_map[eid].kind != "measured")
                for eid in sc.evidence_ids
            ):
                violations.append(GateViolation(
                    "secondary_cause.evidence_ids", "gate1.secondary_evidence",
                    "附加已确证根因必须全部引用台账中已证实的实测证据(kind=measured, confirmed=True)",
                ))

    elif judgment.status == "inconclusive":
        inc = judgment.inconclusive
        if inc is None:
            violations.append(GateViolation("inconclusive", "gate1.inconclusive_fields", "status=inconclusive 必须提供 inconclusive 三项"))
        else:
            if not inc.confirmed_so_far:
                violations.append(GateViolation("inconclusive.confirmed_so_far", "gate1.inconclusive_fields", "缺少 confirmed_so_far(已确认到哪一步)"))
            if not inc.missing_evidence:
                violations.append(GateViolation("inconclusive.missing_evidence", "gate1.inconclusive_fields", "缺少 missing_evidence(还差哪一样证据)"))
            if not inc.next_step:
                violations.append(GateViolation("inconclusive.next_step", "gate1.inconclusive_fields", "缺少 next_step(一个下一步动作)"))
        high = [a for a in judgment.actions if a.priority in ("P0", "P1")]
        if high:
            violations.append(GateViolation("actions", "gate1.inconclusive_no_high", "证据不足时禁止输出 P0/P1 处置动作"))
        if len(judgment.actions) > 1:
            violations.append(GateViolation("actions", "gate1.inconclusive_one_step", "证据不足时最多允许 1 条下一步排查动作"))

    elif judgment.status == "db_normal":
        if judgment.db_normal is None or not judgment.db_normal.summary:
            violations.append(GateViolation("db_normal", "gate1.db_normal_summary", "status=db_normal 必须填写 db_normal.summary"))
        if any(a.priority in ("P0", "P1") for a in judgment.actions):
            violations.append(GateViolation("actions", "gate1.db_normal_no_high", "数据库侧正常时禁止输出 P0/P1 数据库变更动作"))

    elif judgment.status == "issues_found":
        if not judgment.health_issues:
            violations.append(GateViolation("health_issues", "gate1.issues_required", "status=issues_found 必须提供 health_issues 列表"))
        for idx, hi in enumerate(judgment.health_issues):
            if not hi.evidence_ids or any(eid not in ev_map or not ev_map[eid].confirmed for eid in hi.evidence_ids):
                violations.append(GateViolation(
                    "health_issues[%d].evidence_ids" % idx, "gate1.issue_evidence",
                    "巡检异常「%s」必须引用台账中真实已证实的证据编号" % hi.title,
                ))


# ---------------------------------------------------------------- 门 2: 确证四条件闸

def _is_measured_confirmed(eid: str, ev_map: Mapping[str, EvidenceItem]) -> bool:
    it = ev_map.get(eid)
    return it is not None and it.kind == "measured" and it.confirmed


def _check_gate2_confirm_four(
    ledger: EvidenceLedger,
    judgment: StructuredJudgment,
    violations: List[GateViolation],
) -> None:
    if judgment.status != "confirmed":
        return
    roots = judgment.confirmed_root_causes()
    if not roots:
        return
    ev_map = ledger.by_id()
    for idx, rc in enumerate(roots):
        prefix = "root_causes[%d]" % idx if len(roots) > 1 else "root_cause"
        bad_rc = [eid for eid in rc.evidence_ids if not _is_measured_confirmed(eid, ev_map)]
        if bad_rc:
            violations.append(GateViolation(
                "%s.evidence_ids" % prefix, "gate2.measured_only",
                "根因 %s 引用了不存在或非已证实实测的证据: %s" % (rc.id or prefix, ", ".join(bad_rc)),
            ))

        cc = rc.confirm_check
        checks = (
            ("exists_ids", "存在性", cc.exists_ids),
            ("time_match_ids", "时间吻合", cc.time_match_ids),
            ("magnitude_ids", "量级贡献", cc.magnitude_ids),
            ("chain_closed_ids", "因果闭环", cc.chain_closed_ids),
        )
        for field_name, label, ids in checks:
            if not ids:
                violations.append(GateViolation(
                    "%s.confirm_check.%s" % (prefix, field_name), "gate2.four_conditions",
                    "根因 %s 确证四条件缺少「%s」(%s);未过四条件的根因不能写进结论" % (rc.id or prefix, label, field_name),
                ))
                continue
            bad = [eid for eid in ids if not _is_measured_confirmed(eid, ev_map)]
            if bad:
                violations.append(GateViolation(
                    "%s.confirm_check.%s" % (prefix, field_name), "gate2.measured_only",
                    "根因 %s 确证「%s」引用了无效/非实测证据: %s" % (rc.id or prefix, label, ", ".join(bad)),
                ))


# ---------------------------------------------------------------- 门 3: P 级硬规则 + D6 参数四条件

_PROHIBIT_PARAM_RE = re.compile(r"(?:不要|禁止|严禁|切勿|勿|不建议|不以|不得|不能)[^。；;\n]{0,20}", re.I)


def _strip_anti_patterns(obj: Mapping[str, Any]) -> Dict[str, Any]:
    cleaned: Dict[str, Any] = {}
    for k, v in obj.items():
        if str(k).lower() == "anti_patterns":
            continue
        if str(k).lower() == "sections" and isinstance(v, Mapping):
            cleaned[k] = {sk: sv for sk, sv in v.items() if "禁忌" not in str(sk)}
        else:
            cleaned[k] = v
    return cleaned


def _has_positive_param_mention(text: str, param: str) -> bool:
    """确认条目是在正向处置/规范上下文中提及该参数,而非在禁止/反模式句子中出现。"""
    low = text.lower()
    p = param.lower()
    if p not in low:
        return False
    for seg in re.split(r"[。；;\n!?！？]+", text):
        if p not in seg.lower():
            continue
        # 仅当该句不是「禁止/严禁/不要 调 X」类反向禁令句时才算正向提及
        idx = seg.lower().find(p)
        prefix = seg[max(0, idx - 24):idx]
        if _PROHIBIT_PARAM_RE.search(prefix):
            continue
        return True
    return False


def _entry_mentions_param(param: str, entry: Optional[kbcatalog.Entry], hit: Optional[Mapping[str, Any]]) -> bool:
    haystacks: List[str] = []
    if entry is not None:
        haystacks.extend([entry.title, entry.summary])
        meta = _strip_anti_patterns(entry.meta or {})
        sections = meta.get("sections") if isinstance(meta.get("sections"), Mapping) else {}
        for sec_val in sections.values():
            haystacks.append(str(sec_val))
        for k, v in meta.items():
            if k != "sections":
                haystacks.append(str(v))
    if hit is not None:
        h_clean = _strip_anti_patterns(hit)
        haystacks.append(str(h_clean))
    return any(_has_positive_param_mention(h, param) for h in haystacks)


def _condition_matches_declared(declared_conds: Sequence[Any], action: ActionItem) -> bool:
    """核验动作携带的 kb_conditions/正文与条目声明的 action_conditions 存在实质语义重合。"""
    from ..kb import text as kbtext
    combined = " ".join([*(str(c) for c in action.kb_conditions), action.text or ""])
    comb_low = combined.lower()
    comb_toks = set(kbtext.tokenize(comb_low))
    for cond in declared_conds:
        c_str = str(cond or "").strip()
        if not c_str:
            continue
        c_low = c_str.lower()
        if len(c_low) >= 4 and (c_low in comb_low or c_low[:10] in comb_low):
            return True
        c_toks = [t for t in kbtext.tokenize(c_low) if len(t) >= 2]
        if not c_toks:
            if c_low in comb_low:
                return True
            continue
        overlap = sum(1 for t in set(c_toks) if t in comb_toks or t in comb_low)
        if overlap >= 2 or (overlap / float(len(set(c_toks)))) >= 0.4:
            return True
    return False


def _is_entry_superseded(meta: Mapping[str, Any], hit: Optional[Mapping[str, Any]]) -> bool:
    if kbsup.fully_superseded(meta):
        return True
    for src in (meta, hit or {}):
        st = str(src.get("status") or "").strip().lower()
        if st in ("superseded", "deprecated", "archived"):
            return True
        if src.get("superseded_by"):
            return True
    return False


def _check_d6_unlisted_param(
    idx: int,
    action: ActionItem,
    param: str,
    cat: Optional[kbcatalog.Catalog],
    ledger: EvidenceLedger,
    env_version: str,
    today: str,
) -> Optional[GateViolation]:
    """D6 四条件核验:返回 None 表示满足全部四条件允许放行,否则返回具体违规说明。"""
    fld = "actions[%d].text" % idx
    ref_id = action.kb_ref_id.strip()
    if not ref_id:
        return GateViolation(
            fld, "gate3.guc_d6_no_ref",
            "参数 %s 不在允许清单里;若依据管理员导入的知识库提出,必须附带真实 kb_ref_id、适用条件并标注人工执行" % param,
        )

    entry, hit = _find_kb_record(ref_id, cat, ledger)
    if entry is None and hit is None:
        return GateViolation(
            fld, "gate3.guc_d6_missing_kb",
            "参数 %s 引用的知识库编号 %s 不存在,拒绝放行" % (param, ref_id),
        )

    meta: Mapping[str, Any] = entry.meta if entry is not None else (hit or {})
    etype = entry.type if entry is not None else str((hit or {}).get("type") or (hit or {}).get("kind") or "")
    archived = entry.archived if entry is not None else bool((hit or {}).get("archived", False))

    # 条件 1: 必须来自管理员导入的知识库(排除 docset 官方集与 product 文档)
    if meta.get("docset") or etype == "product":
        return GateViolation(
            fld, "gate3.guc_d6_source",
            "参数 %s 引用的 %s 属于官方文档集而非管理员导入的本地规范/先例,不满足放行条件 1" % (param, ref_id),
        )

    # 条件 2: 条目现行(未归档、未被取代、未过期)且类型必须是 norm/rule/runbook 或 已确认 case
    if archived or _is_entry_superseded(meta, hit):
        return GateViolation(
            fld, "gate3.guc_d6_superseded",
            "参数 %s 引用的 %s 已归档或已被取代,非现行依据,拒绝放行" % (param, ref_id),
        )
    expires_at = str(meta.get("expires_at") or (hit or {}).get("expires_at") or "").strip()
    if expires_at and expires_at < today:
        return GateViolation(
            fld, "gate3.guc_d6_expired",
            "参数 %s 引用的 %s 已于 %s 过期,拒绝放行" % (param, ref_id, expires_at),
        )

    allowed_types = ("norm", "rule", "runbook", "case")
    if etype not in allowed_types:
        return GateViolation(
            fld, "gate3.guc_d6_type",
            "参数 %s 引用的 %s 类型为 %s,仅允许现行规范/手册或已确认案例" % (param, ref_id, etype or "未知"),
        )
    if etype == "case":
        conclusion = str(
            (entry.verification if entry is not None else "")
            or meta.get("conclusion")
            or (hit or {}).get("conclusion")
            or ""
        ).strip()
        if conclusion != "已确认":
            return GateViolation(
                fld, "gate3.guc_d6_unconfirmed_case",
                "参数 %s 引用的案例 %s 结论强度为「%s」,仅「已确认」案例允许放行清单外参数"
                % (param, ref_id, conclusion or "未知"),
            )

    # 条件 3: 若条目声明了版本范围,必须匹配当前环境版本
    applies = meta.get("applies") if isinstance(meta.get("applies"), Mapping) else {}
    vers = applies.get("versions") or meta.get("versions") or (hit or {}).get("versions")
    if isinstance(vers, (list, tuple)):
        vers_spec = ",".join(str(v).strip() for v in vers if str(v).strip())
    else:
        vers_spec = str(vers or "").strip()
    if vers_spec:
        if not env_version:
            return GateViolation(
                fld, "gate3.guc_d6_version_unknown",
                "条目 %s 限定版本 %s,但当前实例版本未知,无法验证版本适用性,拒绝放行参数 %s"
                % (ref_id, vers_spec, param),
            )
        matched = kbversions.version_matches(vers_spec, env_version)
        if matched is not True:
            return GateViolation(
                fld, "gate3.guc_d6_version_mismatch",
                "先例/规范 %s 适用于版本 %s,不适用当前环境版本 %s,拒绝放行参数 %s"
                % (ref_id, vers_spec, env_version, param),
            )

    # 条件 4: 条目确实涉及该参数 + 动作携带适用条件 + 标注人工执行
    if not _entry_mentions_param(param, entry, hit):
        return GateViolation(
            fld, "gate3.guc_d6_param_unrelated",
            "条目 %s 正文与元数据未提及参数 %s,禁止借无关编号放行清单外参数" % (ref_id, param),
        )
    if not action.manual:
        return GateViolation(
            fld, "gate3.guc_d6_manual_required",
            "清单外参数 %s 必须设置 manual=True 并明确标注「需人工执行」" % param,
        )
    declared_conds = meta.get("action_conditions") or (hit or {}).get("action_conditions") or ()
    has_cond = bool(action.kb_conditions) or bool(_CONDITION_MARKER_RE.search(action.text))
    if declared_conds:
        cond_list = declared_conds if isinstance(declared_conds, (list, tuple)) else [declared_conds]
        if not _condition_matches_declared(cond_list, action):
            return GateViolation(
                fld, "gate3.guc_d6_conditions_missing",
                "条目 %s 声明了适用条件(%s),动作必须在 kb_conditions 或正文中如实对应写明"
                % (ref_id, "；".join(str(c) for c in cond_list[:2])),
            )
    elif not has_cond:
        return GateViolation(
            fld, "gate3.guc_d6_conditions_missing",
            "清单外参数 %s 必须写明适用条件(kb_conditions 或在正文中写清执行前提)" % param,
        )
    return None


def _check_gate3_actions_and_guc(
    ledger: EvidenceLedger,
    judgment: StructuredJudgment,
    cat: Optional[kbcatalog.Catalog],
    env_version: str,
    today: str,
    violations: List[GateViolation],
) -> None:
    ev_map = ledger.by_id()
    roots = judgment.confirmed_root_causes() if judgment.status == "confirmed" else ()
    valid_root_ids = {r.id for r in roots if r.id}

    for idx, act in enumerate(judgment.actions):
        fld = "actions[%d]" % idx
        if act.priority not in VALID_PRIORITIES:
            violations.append(GateViolation(fld + ".priority", "gate3.priority", "非法优先级: %s" % act.priority))
            continue
        if not act.text:
            violations.append(GateViolation(fld + ".text", "gate3.empty_text", "处置动作正文为空"))
            continue

        if _SYS_SQL_RE.search(act.text):
            violations.append(GateViolation(fld + ".text", "gate3.no_sys_sql", "处置动作严禁输出系统 SQL 或内部函数调用"))

        is_high = act.priority in ("P0", "P1")
        if is_high:
            if judgment.status == "confirmed" and roots:
                if act.root_cause_id and act.root_cause_id not in valid_root_ids:
                    violations.append(GateViolation(
                        fld + ".root_cause_id", "gate3.action_unlinked_root",
                        "高优建议挂钩的根因编号 %s 不在已确证根因列表 %s 中"
                        % (act.root_cause_id, sorted(valid_root_ids)),
                    ))
                elif len(roots) > 1 and not act.root_cause_id:
                    violations.append(GateViolation(
                        fld + ".root_cause_id", "gate3.action_unlinked_root",
                        "存在多个已确证根因(%s)时,每条 %s 建议必须通过 root_cause_id 标明对应哪个根因"
                        % (",".join(sorted(valid_root_ids)), act.priority),
                    ))
            if not act.evidence_ids:
                violations.append(GateViolation(
                    fld + ".evidence_ids", "gate3.high_evidence",
                    "%s 动作必须引用台账中已证实的证据编号" % act.priority,
                ))
            else:
                bad = [eid for eid in act.evidence_ids if eid not in ev_map or not ev_map[eid].confirmed]
                has_measured = any(_is_measured_confirmed(eid, ev_map) for eid in act.evidence_ids)
                if bad or not has_measured:
                    violations.append(GateViolation(
                        fld + ".evidence_ids", "gate3.high_evidence",
                        "%s 动作必须引用台账真实已证实的实测证据(无效项: %s)" % (act.priority, ", ".join(bad) or "无实测证据"),
                    ))
            if _NON_ACTION_FACT_RE.match(act.text) and not act.target:
                violations.append(GateViolation(
                    fld + ".text", "gate3.no_env_fact_in_high",
                    "禁止把环境事实说明编入 %s 处置动作" % act.priority,
                ))

        # 参数治理核验:清单内静态拦截不动,清单外走 D6 四条件
        for param, _sent, reason in guc_policy.violations(act.text):
            pcat = guc_policy.CATEGORY.get(param)
            if pcat is not None:
                violations.append(GateViolation(
                    fld + ".text", "gate3.guc_policy",
                    "参数 %s 违反写法红线: %s" % (param, reason),
                ))
            else:
                v = _check_d6_unlisted_param(idx, act, param, cat, ledger, env_version, today)
                if v is not None:
                    violations.append(v)

        # C 类可观测开关禁止编进 P0/P1(即使写了「需运维开启」也只能进 P2/INFO)
        if is_high:
            low_text = act.text.lower()
            for obs_p in guc_policy.OBSERVABILITY:
                if re.search(r"\b" + re.escape(obs_p) + r"\b", low_text):
                    violations.append(GateViolation(
                        fld + ".priority", "gate3.no_obs_switch_in_high",
                        "可观测开关 %s 严禁编入 %s 处置,请降级到 P2/INFO 监控建议" % (obs_p, act.priority),
                    ))
                    break


# ---------------------------------------------------------------- 门 4: KB 采用与反向禁令闸

def _anti_pattern_hit(anti: str, action_text: str) -> bool:
    """判断一条动作正文是否撞上先例的 anti_pattern 禁忌做法。"""
    clean_anti = re.sub(r"^(?:禁止|不要|严禁|切勿|避免|不可)", "", anti.strip()).strip()
    if not clean_anti:
        return False
    low_act = action_text.lower()
    if clean_anti.lower() in low_act:
        return True
    # 拆词(连续中文字段或英文标识符 ≥3 字符):若关键动作词命中 ≥2 个(或唯一长词命中)则判撞上
    tokens = [t.lower() for t in re.findall(r"[a-zA-Z_][a-zA-Z0-9_]{2,}|[\u4e00-\u9fff]{2,}", clean_anti)]
    tokens = [t for t in tokens if t not in ("直接", "盲目", "随意", "强行", "立即", "业务", "数据库", "操作")]
    if not tokens:
        return False
    hits = [t for t in tokens if t in low_act]
    return len(hits) >= min(2, len(tokens))


def _check_gate4_kb_and_anti_patterns(
    ledger: EvidenceLedger,
    judgment: StructuredJudgment,
    violations: List[GateViolation],
) -> None:
    kb_ad = judgment.kb_adoption
    precs = [r for r in (ledger.kb_hits.get("precedents") or ()) if isinstance(r, Mapping)]
    rules = [r for r in (ledger.kb_hits.get("rules") or ()) if isinstance(r, Mapping)]
    ev_map = ledger.by_id()

    if not kb_ad.precedent_matched and not kb_ad.precedent_note:
        violations.append(GateViolation(
            "kb_adoption.precedent_note", "gate4.precedent_note",
            "未匹配历史先例时必须在 kb_adoption.precedent_note 中明确说明(如「知识库无匹配先例」)",
        ))

    # 高分已确认先例未采用须写理由
    high_precs = [
        p for p in precs
        if str(p.get("conclusion") or "").strip() == "已确认"
        and float(p.get("score") or 0.0) >= HIGH_SCORE_PRECEDENT
    ]
    for p in high_precs:
        pid = str(p.get("id") or "").strip()
        adopted = kb_ad.precedent_matched and kb_ad.precedent_id == pid
        if not adopted and not kb_ad.not_adopted_reason:
            violations.append(GateViolation(
                "kb_adoption.not_adopted_reason", "gate4.precedent_not_adopted",
                "高分已确认先例 %s 未被采用,必须在 kb_adoption.not_adopted_reason 说明不采用理由" % pid,
            ))
            break

    # 强制规范未采用须写理由
    for r in rules:
        rid = str(r.get("id") or "").strip()
        sev = str(r.get("severity") or r.get("verification") or "")
        if rid and _MANDATORY_RULE_RE.search(sev):
            if rid not in kb_ad.adopted_rule_ids and not kb_ad.not_adopted_reason:
                violations.append(GateViolation(
                    "kb_adoption.not_adopted_reason", "gate4.rule_not_adopted",
                    "命中强制规范 %s 但未列入 adopted_rule_ids,须说明不采用理由" % rid,
                ))
                break

    # 反向禁令(anti_patterns):除非用已证实实测证据证伪先例,否则拦住
    refuted_with_evidence = bool(
        kb_ad.not_adopted_reason
        and kb_ad.rejected_precedent_evidence_ids
        and all(_is_measured_confirmed(eid, ev_map) for eid in kb_ad.rejected_precedent_evidence_ids)
    )
    active_precs = [
        p for p in precs
        if (kb_ad.precedent_matched and str(p.get("id") or "") == kb_ad.precedent_id)
        or (str(p.get("conclusion") or "") == "已确认" and float(p.get("score") or 0.0) >= HIGH_SCORE_PRECEDENT)
    ]
    for p in active_precs:
        pid = str(p.get("id") or "").strip()
        antis = p.get("anti_patterns") or ()
        if isinstance(antis, str):
            antis = (antis,)
        for anti in antis:
            anti_s = str(anti).strip()
            if not anti_s:
                continue
            for idx, act in enumerate(judgment.actions):
                if _anti_pattern_hit(anti_s, act.text) and not refuted_with_evidence:
                    violations.append(GateViolation(
                        "actions[%d].text" % idx, "gate4.anti_pattern",
                        "动作触发已命中先例 %s 的反向禁令「%s」;若先例不适用须提供实测证伪证据"
                        % (pid, anti_s),
                    ))


# ---------------------------------------------------------------- 门 5: 引用真实性闸

def _check_gate5_ref_authenticity(
    ledger: EvidenceLedger,
    judgment: StructuredJudgment,
    cat: Optional[kbcatalog.Catalog],
    violations: List[GateViolation],
) -> None:
    hit_ids = set(ledger.kb_hit_ids())
    refs: List[Tuple[str, str]] = []
    if judgment.kb_adoption.precedent_id:
        refs.append(("kb_adoption.precedent_id", judgment.kb_adoption.precedent_id))
    for i, rid in enumerate(judgment.kb_adoption.adopted_rule_ids):
        refs.append(("kb_adoption.adopted_rule_ids[%d]" % i, rid))
    for i, act in enumerate(judgment.actions):
        if act.kb_ref_id:
            refs.append(("actions[%d].kb_ref_id" % i, act.kb_ref_id))

    for fld, ref_id in refs:
        exists_in_cat = cat is not None and cat.find(ref_id) is not None
        exists_in_hits = ref_id in hit_ids
        if not exists_in_cat and not exists_in_hits:
            violations.append(GateViolation(
                fld, "gate5.fake_kb_ref",
                "知识库引用编号 %s 在本地知识库与本次检索命中中均不存在,禁止编造引用" % ref_id,
            ))


# ---------------------------------------------------------------- 统一入口

def validate(
    ledger: EvidenceLedger,
    judgment: StructuredJudgment,
    *,
    env_profile: Any = None,
    kb_dir: Optional[pathlib.Path] = None,
    catalog: Optional[kbcatalog.Catalog] = None,
    today: str = "",
) -> GateResult:
    """对 StructuredJudgment 执行全部五道硬校验。"""
    cat = _resolve_catalog(catalog, kb_dir)
    env_ver = _extract_env_version(env_profile)
    day = _today_str(today)
    violations: List[GateViolation] = []

    _check_gate1_single_root(ledger, judgment, violations)
    _check_gate2_confirm_four(ledger, judgment, violations)
    _check_gate3_actions_and_guc(ledger, judgment, cat, env_ver, day, violations)
    _check_gate4_kb_and_anti_patterns(ledger, judgment, violations)
    _check_gate5_ref_authenticity(ledger, judgment, cat, violations)

    ok = len(violations) == 0
    must_degrade = (not ok) and (ledger.retry_count >= MAX_RETRIES)
    return GateResult(
        ok=ok,
        violations=tuple(violations),
        retry_count=ledger.retry_count,
        must_degrade=must_degrade,
    )
