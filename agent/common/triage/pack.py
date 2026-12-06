"""首诊包并发采集与证据台账组装 —— 并发完成环境读取、本地 KB 检索与数据库快查，输出 ≤2 KB 摘要并原子落盘明细。"""
from __future__ import annotations

import datetime as _dt
import json
import os
import pathlib
import time
import uuid
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .. import action_risk, config as gconfig
from .. import timeline as tl
from ..env_profile.parsers import build_summary_line
from ..lockmodes import LOCK_MODES, conflicts
from ..grmp.safe_call import SafeResult, collect_stale_findings, format_unavailable, safe_run
from ..kb import env_weight as kbenv
from ..kb import query as kbquery
from ..kb import types as kbtypes
from . import assessment, budget as tbudget
from .candidates import action_candidates, candidate_causes, fact_question, historical_question, kb_action_conditions, runbook_action_material
from .dispatch import _CHANGE_CORROBORATION_RE, _SYS_OBJ_PREFIXES, _extract_sql_objects, _has_lock_conflict_signals
from . import changes as tchanges
from . import dispatch as tdispatch
from . import sql_delta as tsql
from . import time_model as tmodel

ENV_TRIAGE_CONCURRENCY = "GSDB_TRIAGE_CONCURRENCY"
DEFAULT_CONCURRENCY = 3
MAX_CONCURRENCY = 6
DEFAULT_ITEM_TIMEOUT_S = 10.0
MAX_DETAIL_FILES = 20


@dataclass(frozen=True)
class TriageEvidence:
    """首诊包产出的单条带编号事实证据(E1, E2, ...)。"""
    id: str
    source: str
    category: str
    summary: str
    metric: str = ""
    value: Any = None
    baseline: Any = None
    contribution_pct: Optional[float] = None
    objects: Tuple[str, ...] = ()
    confirmed: bool = True
    kind: str = "measured"
    ts: str = ""
    waiter_pairs: Tuple[Dict[str, str], ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            **({"waiter_pairs": list(self.waiter_pairs)} if self.waiter_pairs else {}),
            "id": self.id,
            "source": self.source,
            "kind": self.kind,
            "category": self.category,
            "metric": self.metric,
            "value": self.value,
            "baseline": self.baseline,
            "contribution_pct": self.contribution_pct,
            "summary": self.summary,
            "objects": list(self.objects),
            "confirmed": self.confirmed,
            "ts": self.ts,
        }


@dataclass(frozen=True)
class LockChainSummary:
    """阻塞链上溯与死锁环检测摘要。"""
    edge_count: int = 0
    root_sessions: Tuple[Dict[str, Any], ...] = ()
    total_waiters: int = 0
    has_cycle: bool = False
    long_xact_count: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "edge_count": self.edge_count,
            "root_sessions": list(self.root_sessions),
            "total_waiters": self.total_waiters,
            "has_cycle": self.has_cycle,
            "long_xact_count": self.long_xact_count,
        }


@dataclass(frozen=True)
class TriagePack:
    """首诊包全量结构化交付物。"""
    pack_id: str
    instance_key: str
    env_summary: str
    eval_window: Dict[str, Any]
    started_at: float
    elapsed_s: float
    reliability: tl.ReliabilityInfo
    time_model: tmodel.TimeModelSummary
    sql_deltas: Tuple[tsql.SqlDeltaItem, ...] = ()
    lock_summary: LockChainSummary = field(default_factory=LockChainSummary)
    changes: Optional[tchanges.ChangesReport] = None
    kb_hits: Dict[str, List[Dict[str, Any]]] = field(default_factory=dict)
    evidence: Tuple[TriageEvidence, ...] = ()
    timeline: Tuple[tl.TimelineEvent, ...] = ()
    stop_decision: tbudget.StopDecision = field(default_factory=lambda: tbudget.evaluate_stop_rules())
    dispatch_plan: Optional[tdispatch.DispatchPlan] = None
    skipped_items: Tuple[str, ...] = ()
    stale_findings: Tuple[Dict[str, Any], ...] = ()
    detail_file: str = ""
    query_text: str = ""

    @property
    def candidate_causes(self) -> List[Dict[str, Any]]:
        return candidate_causes(self.evidence, query_text=self.query_text, eval_window=self.eval_window)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "pack_id": self.pack_id,
            "instance_key": self.instance_key,
            "env_summary": self.env_summary,
            "eval_window": dict(self.eval_window),
            "started_at": round(self.started_at, 3),
            "elapsed_s": round(self.elapsed_s, 2),
            "reliability": self.reliability.to_dict(),
            "time_model": self.time_model.to_dict(),
            "sql_deltas": [s.to_dict() for s in self.sql_deltas],
            "lock_summary": self.lock_summary.to_dict(),
            "changes": self.changes.to_dict() if self.changes else None,
            "kb_hits": self.kb_hits,
            "evidence": [e.to_dict() for e in self.evidence],
            "candidate_causes": self.candidate_causes,
            "action_candidates": action_candidates(self),
            "timeline": [e.to_dict() for e in self.timeline],
            "stop_decision": self.stop_decision.to_dict(),
            "dispatch_plan": self.dispatch_plan.to_dict() if self.dispatch_plan else None,
            "skipped_items": list(self.skipped_items),
            "stale_findings": list(self.stale_findings),
            "detail_file": self.detail_file,
        }


def triage_concurrency(env: Optional[Mapping[str, str]] = None) -> int:
    raw = str((os.environ if env is None else env).get(ENV_TRIAGE_CONCURRENCY, "")).strip()
    if not raw:
        return DEFAULT_CONCURRENCY
    try:
        val = int(raw)
    except ValueError:
        return DEFAULT_CONCURRENCY
    return max(1, min(val, MAX_CONCURRENCY))


def _lock_identifier(raw):
    value = str(raw or "").strip()
    return value if value.isascii() and value.isdecimal() and int(value) > 0 else ""


def _attach_waiter_pairs(locks, chain_rows, pair_rows):
    holders = {}
    pid_sessions = {}
    for row in pair_rows:
        for role in ("holder", "waiter"):
            pid = _lock_identifier(row.get(role + "_pid"))
            pid_sessions.setdefault(pid, set()).add(_lock_identifier(row.get(role + "_sessionid")))
    for row in chain_rows:
        waiter, holder = _lock_identifier(row.get("sessionid")), _lock_identifier(row.get("block_sessionid"))
        if waiter and holder and waiter != holder:
            holders.setdefault(waiter, set()).add(holder)
    pairs = {}
    for row in pair_rows:
        waiter = _lock_identifier(row.get("waiter_sessionid"))
        holder = _lock_identifier(row.get("holder_sessionid"))
        if not holder or holders.get(waiter) != {holder}:
            continue
        hm, wm = row.get("holder_mode"), row.get("waiter_mode")
        if hm not in LOCK_MODES or wm not in LOCK_MODES or not conflicts(hm, wm):
            continue
        pair = {key: str(row.get(key) or "").strip() for key in (
            "holder_mode", "waiter_mode", "waiter_app", "locktype", "lock_object")}
        pid = _lock_identifier(row.get("waiter_pid"))
        pair.update(holder_sessionid=holder, holder_pid=_lock_identifier(row.get("holder_pid")),
                    waiter_sessionid=waiter, waiter_pid=pid if pid_sessions[pid] == {waiter} else "")
        if pair not in pairs.setdefault(holder, []):
            pairs[holder].append(pair)
    roots = []
    for root in locks.root_sessions:
        direct = tuple(p for p in pairs.get(root["sessionid"], ()) if p["holder_pid"] == root["pid"])
        roots.append({**root, "waiter_pairs": direct} if direct else root)
    return replace(locks, root_sessions=tuple(roots))



def analyze_lock_chain(
    chain_rows: Sequence[Mapping[str, Any]],
    long_xact_rows: Sequence[Mapping[str, Any]] = (),
    pair_rows: Sequence[Mapping[str, Any]] = (),
) -> LockChainSummary:
    """纯函数上溯阻塞边(sessionid -> block_sessionid):找唯一根会话、统计下游等待者并检测死锁环。"""
    edges: Dict[str, str] = {}
    for r in chain_rows:
        w = str(r.get("sessionid") or "").strip()
        b = str(r.get("block_sessionid") or "").strip()
        if not w or not b or w == b:
            continue
        edges[w] = b

    xact_by_sid: Dict[str, Mapping[str, Any]] = {}
    for r in long_xact_rows:
        for k in ("sessionid", "pid"):
            val = str(r.get(k) or "").strip()
            if val:
                xact_by_sid[val] = r

    pair_by_holder: Dict[str, Dict[str, Any]] = {}
    for r in pair_rows:
        keys = [str(r.get(k) or "").strip() for k in ("holder_sessionid", "holder_pid")]
        keys = [k for k in keys if k and k != "0"]
        if not keys:
            continue
        wait_s = 0.0
        try:
            if r.get("waiter_wait_s") not in (None, ""):
                wait_s = float(str(r.get("waiter_wait_s")).strip())
        except (TypeError, ValueError):
            wait_s = 0.0
        h_age = 0.0
        try:
            if r.get("holder_xact_age_s") not in (None, ""):
                h_age = float(str(r.get("holder_xact_age_s")).strip())
        except (TypeError, ValueError):
            h_age = 0.0
        for hk in keys:
            cur = pair_by_holder.setdefault(hk, {
                "holder_pid": str(r.get("holder_pid") or hk),
                "holder_app": str(r.get("holder_app") or "").strip(),
                "holder_state": str(r.get("holder_state") or "").strip(),
                "holder_xact_age_s": h_age,
                "holder_query": str(r.get("holder_query") or "").strip(),
                "lock_object": str(r.get("lock_object") or "").strip(),
                "max_wait_s": wait_s,
                "waiter_apps": [], "waiter_query": str(r.get("waiter_query") or "").strip(),
            })
            if not cur["holder_app"] and r.get("holder_app"):
                cur["holder_app"] = str(r.get("holder_app")).strip()
            if not cur["holder_state"] and r.get("holder_state"):
                cur["holder_state"] = str(r.get("holder_state")).strip()
            if h_age > cur["holder_xact_age_s"]:
                cur["holder_xact_age_s"] = h_age
            if not cur["holder_query"] and r.get("holder_query"):
                cur["holder_query"] = str(r.get("holder_query")).strip()
            if not cur["lock_object"] and r.get("lock_object"):
                cur["lock_object"] = str(r.get("lock_object")).strip()
            if wait_s > cur["max_wait_s"]:
                cur["max_wait_s"] = wait_s
            waiter_id = str(r.get("waiter_sessionid") or r.get("waiter_pid") or "").strip()
            if waiter_id:
                cur.setdefault("waiter_waits", {})[waiter_id] = max(
                    cur.setdefault("waiter_waits", {}).get(waiter_id, 0.0), wait_s
                )
            wapp = str(r.get("waiter_app") or "").strip()
            if wapp and wapp not in cur["waiter_apps"]:
                cur["waiter_apps"].append(wapp)

    has_cycle = False
    roots_waiters: Dict[str, int] = {}
    for waiter in edges:
        cur = waiter
        seen = {cur}
        while cur in edges:
            nxt = edges[cur]
            if nxt in seen:
                has_cycle = True
                break
            seen.add(nxt)
            cur = nxt
        else:
            roots_waiters[cur] = roots_waiters.get(cur, 0) + 1

    roots: List[Dict[str, Any]] = []
    for root_id, wcnt in sorted(roots_waiters.items(), key=lambda kv: (-kv[1], kv[0])):
        info = xact_by_sid.get(root_id, {})
        pinfo = pair_by_holder.get(root_id, {})
        xage = 0.0
        try:
            if info.get("xact_age_s") not in (None, ""):
                xage = float(str(info.get("xact_age_s")).strip())
        except (TypeError, ValueError):
            xage = 0.0
        if pinfo.get("holder_xact_age_s", 0.0) > xage:
            xage = float(pinfo["holder_xact_age_s"])
        qtext = str(info.get("query") or pinfo.get("holder_query") or "").strip()
        objs = _extract_sql_objects(qtext) or _extract_sql_objects(pinfo.get("waiter_query") or "")
        lock_obj = str(pinfo.get("lock_object") or "").strip() or (objs[0] if objs else "")
        raw_xstart = str(info.get("xact_start") or "").strip()
        waiter_waits = pinfo.get("waiter_waits") or {}
        sum_wait_s = round(sum(waiter_waits.values()), 1) if waiter_waits else round(float(pinfo.get("max_wait_s") or 0.0), 1)
        roots.append({
            "sessionid": root_id,
            "pid": str(info.get("pid") or pinfo.get("holder_pid") or root_id),
            "app_name": str(info.get("application_name") or info.get("app_name") or pinfo.get("holder_app") or ""),
            "state": str(info.get("state") or pinfo.get("holder_state") or ""),
            "xact_start": raw_xstart,
            "xact_age_s": round(xage, 1),
            "max_wait_s": round(float(pinfo.get("max_wait_s") or 0.0), 1),
            "sum_wait_s": sum_wait_s,
            "waiter_apps": list(pinfo.get("waiter_apps") or []),
            "lock_object": lock_obj,
            "query": qtext[:240],
            "waiters": wcnt,
        })
    return LockChainSummary(
        edge_count=len(edges),
        root_sessions=tuple(roots),
        total_waiters=len(edges),
        has_cycle=has_cycle,
        long_xact_count=len(long_xact_rows),
    )


def _kb_hits_from_result(res: kbquery.QueryResult, kb_dir=None) -> Dict[str, List[Dict[str, Any]]]:
    out: Dict[str, List[Dict[str, Any]]] = {"precedents": [], "rules": [], "runbooks": [], "defects": [], "docs": []}
    if not res.status.attached or not res.items:
        return out
    item = res.items[0]
    for c in item.cases[:3]:
        conditions = kb_action_conditions(c)
        dist_ev = c.sections.get("区分证据") or (c.meta.get("sections") or {}).get("区分证据") or ""
        out["precedents"].append({
            **conditions, "id": c.short_id, "title": c.title, "score": c.score,
            "conclusion": c.meta.get("conclusion", ""), "action": c.sections.get("处置", ""),
            "distinguishing_evidence": str(dist_ev).strip()[:200],
            "historical_observation": str(c.sections.get("现场") or "").strip()[:200],
            "versions": list(kbtypes.as_list(c.meta.get("versions"))),
            "superseded": c.meta.get("superseded") or [], "expires_at": str(c.meta.get("expires_at") or ""),
            "anti_patterns": list(kbtypes.as_list(c.meta.get("anti_patterns"))),
            "action_conditions": kbtypes.as_list(conditions.get("action_conditions")),
            "related_runbooks": list(kbtypes.as_list(c.meta.get("related_runbooks"))),
        })
    for cl in item.clauses:
        out["rules"].append({"id": cl.short_id, "title": cl.title, "score": cl.score,
                             **kb_action_conditions(cl), **kbquery.rule_metadata(cl)})
    for r in item.typed:
        if r.kind == "runbook":
            out["runbooks"].append({"id": r.short_id, "title": r.title, "score": r.score, **runbook_action_material(r, kb_dir)})
        elif r.kind == "defect":
            out["defects"].append({"id": r.short_id, "title": r.title, "verdict": r.meta.get("_applies", ""), "score": r.score})
        elif r.kind == "product":
            out["docs"].append({"id": r.short_id, "title": r.title, "score": r.score})
    return out


def _persist_detail(instance_key: str, pack_id: str, payload: Dict[str, Any], detail_dir: Optional[pathlib.Path]) -> str:
    try:
        from .. import io_util
        base = detail_dir or (gconfig.state_dir() / "details" / "triage")
        path = base / ("%s-%s.json" % (pack_id, instance_key or "default"))
        io_util.atomic_write_0600(path, json.dumps(payload, ensure_ascii=False, indent=2))
        files = sorted(base.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in files[MAX_DETAIL_FILES:]:
            try:
                old.unlink()
            except OSError:
                pass
        return str(path)
    except OSError:
        return ""


def _add_sql_and_change_evidence(add, tm: tmodel.TimeModelSummary, sqls: Sequence[tsql.SqlDeltaItem], chg: Optional[tchanges.ChangesReport]) -> None:
    biz_sqls = [s for s in sqls if not s.is_maintenance]
    for top in biz_sqls[:3]:
        if top.driver == "baseline_unobserved":
            add("triage.sql_window_current", "sql",
                "语句 %s 在故障窗执行 %d 次，累计 %.1f ms，平均 %.1f ms。可见基线缺少该对象的完整样本，无法比较。" %
                (top.sql_id, top.cur_calls, top.cur_db_ms, top.cur_avg_ms),
                metric="sql_window_total_ms", value=top.cur_db_ms,
                objects=(top.sql_id, *_extract_sql_objects(top.query_sample)))
            continue
        if top.delta_db_ms is None:
            add("triage.top_sql", "sql", "语句 %s 在榜内累计耗时 %.1f ms，执行 %d 次，平均 %.1f ms；没有对比窗口" %
                (top.sql_id, top.cur_db_ms, top.cur_calls, top.cur_avg_ms), metric="sql_total_ms", value=top.cur_db_ms, objects=(top.sql_id,))
            break
        if top.delta_db_ms > 0:
            metric = {"calls_surge": "sql_calls_surge", "both": "sql_calls_surge",
                      "new_sql": "sql_new_load"}.get(top.driver) if tdispatch.sql_needs_check(top) else None
            add("triage.sql_delta", "sql", "语句 %s：故障窗口与基线的累计耗时 %.1f / %.1f ms，调用 %d / %d 次，单次 %.1f ms / %s；累计增加 %.1f ms，占榜内正增量 %.1f%%" %
                (top.sql_id, top.cur_db_ms, top.base_db_ms, top.cur_calls, top.base_calls, top.cur_avg_ms,
                 ("%.1f ms" % top.base_avg_ms) if top.base_calls else "无调用", top.delta_db_ms, top.delta_share_pct),
                metric=metric or "sql_window_total_ms", value=top.cur_db_ms, baseline=top.base_db_ms,
                contribution_pct=top.delta_share_pct, objects=(top.sql_id, *_extract_sql_objects(top.query_sample)))
    if chg and (chg.has_changes or any(src.startswith("change.") for src in chg.measured_sources)
                or any("change." in note for note in chg.skipped_items)):
        add("triage.changes", "change", "近 %d 小时：%s%s" % (chg.hours, chg.count_summary(), "，窗口内启动过实例" if chg.restarted_within_window else ""),
            metric="observed_changes", value=None)
    if tm.current_db_ms_per_s is not None and tm.baseline_db_ms_per_s is not None:
        add("triage.time_model", "time_model", "快照窗口数据库总耗时速率 %.2f 毫秒/秒，建档基线 %.2f 毫秒/秒" %
            (tm.current_db_ms_per_s, tm.baseline_db_ms_per_s), metric="db_ms_per_s", value=tm.current_db_ms_per_s, baseline=tm.baseline_db_ms_per_s)


def _build_evidence(
    tm: tmodel.TimeModelSummary, locks: LockChainSummary, sqls: Sequence[tsql.SqlDeltaItem],
    chg: Optional[tchanges.ChangesReport], sampled_at: str = "", env_profile=None,
) -> Tuple[TriageEvidence, ...]:
    items: List[TriageEvidence] = []
    add = lambda source, category, summary, **kw: items.append(
        TriageEvidence(id="E%d" % (len(items) + 1), source=source, category=category, summary=summary, ts=kw.pop("ts", sampled_at), **kw)
    )
    tmodel.add_evidence(add, tm)
    for r0 in locks.root_sessions:
        age_txt = ("，事务已持续 %.1fs" % float(r0["xact_age_s"])) if float(r0.get("xact_age_s") or 0.0) > 0 else ""
        wait_txt = ("（等待方语句最长已运行 %.1fs）" % float(r0["max_wait_s"])) if float(r0.get("max_wait_s") or 0.0) > 0 else ""
        obj_txt = ("，对象 %s" % r0["lock_object"]) if r0.get("lock_object") else ""
        add("triage.lock_chain", "lock",
            "阻塞根会话 %s(%s, state=%s%s%s) 挡住 %d 个等待会话%s%s%s"
            % (r0["pid"], r0["app_name"] or "-", r0["state"] or "-", age_txt, obj_txt, r0["waiters"], wait_txt,
               "，等待方 " + "、".join(r0["waiter_apps"]) if r0.get("waiter_apps") else "",
               "，持锁方语句 " + r0["query"] if r0.get("query") else ""),
            metric="root_waiters", value=r0["waiters"], contribution_pct=None, waiter_pairs=r0.get("waiter_pairs", ()),
            objects=tuple(dict.fromkeys(x for x in (str(r0["pid"]), r0["app_name"] or "lock", r0.get("lock_object") or "", str(r0["sessionid"])) if x)))
    if locks.has_cycle:
        add("triage.lock_chain", "lock", "阻塞链检测到环形等待(死锁环),涉及 %d 条阻塞边" % locks.edge_count,
            metric="lock_cycle", value=locks.edge_count, objects=("deadlock",))
    if locks.root_sessions:
        tmodel.add_lock_timeout(add, env_profile, include_statement_timeout=True)
    elif any(not s.is_maintenance for s in sqls):
        tmodel.add_statement_timeout(add, env_profile)
    _add_sql_and_change_evidence(add, tm, sqls, chg)
    return tuple(items)


def _sample_sessions(runner, locks, tm, deadline, skipped):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return tm, None
    sample, errors = _run_triage_tasks(
        {"snapshot": lambda: safe_run(runner, "emergency.snapshot_capture", {"limit": 200})},
        workers=1, timeout_s=remaining)
    skipped.extend(errors)
    result = sample.get("snapshot")
    if not result or not result.ok:
        if result:
            skipped.extend(format_unavailable([result]))
        return tm, None
    active, waiting = tmodel.snapshot_lock_counts(result.rows, 200)
    share = None
    matched_root = ""
    if active and len(locks.root_sessions) == 1:
        root_id = str(locks.root_sessions[0]["sessionid"])
        _, matching = tmodel.snapshot_lock_counts(result.rows, 200, root=root_id)
        share = 100 * matching / active if matching is not None else None
        if matching and matching == waiting:
            matched_root = root_id
    tm = tmodel.derive_realtime_time_model(tm, lock_edge_count=locks.edge_count, root_count=len(locks.root_sessions),
        has_cycle=locks.has_cycle, total_waiters=waiting, active_sessions=active)
    return replace(tm, realtime_lock_root=matched_root), share


def _baseline_db_rate(env_profile: Any) -> Optional[float]:
    ml = getattr(env_profile, "monitor_layer", None)
    baselines = getattr(ml, "baselines", None) if ml is not None else None
    metrics = baselines.get("metrics") if isinstance(baselines, Mapping) else None
    entry = metrics.get("db_time_ms_per_s") if isinstance(metrics, Mapping) else None
    if isinstance(entry, Mapping):
        for k in ("p90", "p50"):
            if entry.get(k) is not None:
                try:
                    return float(entry[k])
                except (TypeError, ValueError):
                    pass
    return None


def _collect_lock_risk(runner, root, deadline, eid, skipped):
    """在首诊总时限内复核仍阻塞业务的同一会话，风险采样不作根因证据。"""
    script = "diag.xact_rollback_risk"
    remaining = deadline - time.monotonic()
    if remaining <= 0 or not str(root["pid"]).isdigit():
        return ()
    results, errors = _run_triage_tasks(
        {script: lambda: safe_run(runner, script, {"pid": int(root["pid"])})},
        workers=1, timeout_s=remaining)
    skipped.extend(errors)
    result = results.get(script)
    if result is None or not result.ok:
        if result is not None:
            skipped.extend(format_unavailable([result]))
        return ()
    matched = [r for r in result.rows if str(r.get("pid")) == root["pid"] and str(r.get("sessionid")) == root["sessionid"]]
    if len(matched) != 1:
        return ()
    row = matched[0]
    if any(root[k] and root[k] != row.get(v) for k, v in (("state", "state"), ("app_name", "app_name"))):
        return ()
    try:
        held, written, waiting, age = (int(row[k]) for k in ("held_locks", "write_locks", "direct_waiters", "xact_sec"))
    except (KeyError, ValueError, TypeError, OverflowError):
        return ()
    if not (0 <= written <= held and waiting > 0 and age + 1 >= root["xact_age_s"]):
        return ()
    card = action_risk.assess_terminate_session(row)
    fields = ("pid", "sessionid", "usename", "app_name", "state", "xact_sec", "held_locks", "write_locks", "direct_waiters", "used_mem_mb")
    return (TriageEvidence(
        id=eid, source="confirm.xact_rollback_risk", category="risk", metric="rollback_observation",
        objects=("pid=" + root["pid"],), value={k: row[k] for k in fields if row.get(k) not in (None, "")},
        ts=tl.format_ts(_dt.datetime.now(tl.TZ_SHANGHAI)),
        summary="会话 pid=%s 的风险采样。%s。%s，直接等待会话 %s 个。%s" %
                (root["pid"], card.rollback_cost, card.lock_level, waiting,
                 "强制断开属高风险，须同行复核。" if card.peer_review_required else ""),
    ),)


def _run_triage_tasks(
    tasks: Mapping[str, Callable[[], Any]],
    *,
    workers: int,
    timeout_s: float,
) -> Tuple[Dict[str, Any], List[str]]:
    from .. import io_util
    skipped: List[str] = []

    def _on_err(name: str, exc: Exception) -> Any:
        skipped.append("%s:执行异常(%s)" % (name, str(exc)[:120]))
        return None

    def _on_to(name: str, budget: float) -> Any:
        skipped.append("%s:超时(>%.0fs)" % (name, budget))
        return None

    raw_out, _timed = io_util.run_daemon_tasks(
        tasks,
        max_workers=max(1, min(int(workers), max(1, len(tasks)))),
        timeout_s=timeout_s,
        on_error=_on_err,
        on_timeout=_on_to,
    )
    return {k: v for k, v in raw_out.items() if v is not None}, skipped


def _lock_kb_features(locks: LockChainSummary) -> Tuple[List[str], List[str]]:
    signals = ["锁阻塞"] if locks.root_sessions or locks.has_cycle else []
    objects = []
    if locks.has_cycle:
        signals.append("死锁")
    for root in locks.root_sessions[:2]:
        state = str(root.get("state") or "").strip().lower()
        if state:
            signals.append(state)
            if state == "idle in transaction":
                signals.append("空闲事务")
            elif state == "active":
                signals.append("活跃事务")
        app = str(root.get("app_name") or "").strip()
        if app and app != "-":
            objects.append(app)
        objects.extend(_extract_sql_objects(str(root.get("query") or "")))
    return list(dict.fromkeys(signals)), list(dict.fromkeys(objects))


def _extract_triage_kb_features(
    tm: tmodel.TimeModelSummary,
    locks: LockChainSummary,
    sqls: Sequence[tsql.SqlDeltaItem],
    chg: Optional[tchanges.ChangesReport],
) -> Dict[str, Any]:
    """从首诊实测证据抽取结构化特征(主等待类、阻塞链、根会话状态、涉及对象、等待事件)。"""
    signals, objects = _lock_kb_features(locks)
    wait_events: List[str] = []

    def _add(dst: List[str], val: str) -> None:
        v = str(val or "").strip()
        if v and v not in dst:
            dst.append(v)

    dom = tm.dominant_wait_class if tm.dominant_wait_class and tm.dominant_wait_class != "OTHER" else ""
    onset = tm.onset_shape if tm.onset_shape and tm.onset_shape != "unknown" else ""

    for ev in tm.top_events[:3]:
        ev_name = str(ev.get("event") or "").strip()
        if ev_name and not ev_name.startswith("Lock/realtime"):
            _add(wait_events, ev_name)

    biz_sqls = [s for s in sqls if not s.is_maintenance]
    for s in biz_sqls[:2]:
        if s.plan_drifted:
            _add(signals, "计划跳变")
        for obj in _extract_sql_objects(s.query_sample):
            _add(objects, obj)

    if chg and chg.ddl_items:
        for row in chg.ddl_items[:3]:
            obj = ".".join(p for p in (row.get("schema_name"), row.get("object_name")) if p)
            if obj and not obj.lower().startswith(_SYS_OBJ_PREFIXES):
                _add(objects, obj)

    return {
        "dominant_wait_class": dom,
        "onset_shape": onset,
        "signals": tuple(signals),
        "wait_events": tuple(wait_events),
        "objects": tuple(objects),
    }


def _build_triage_tasks(
    runner: Any,
    *,
    begin_snap: Optional[int],
    end_snap: Optional[int],
    base_begin_snap: Optional[int],
    base_end_snap: Optional[int],
    begin_time: str,
    end_time: str,
    workers: int,
    timeout_s: float,
) -> Tuple[Dict[str, Callable[[], Any]], bool]:
    has_snap = begin_snap is not None and end_snap is not None and int(begin_snap) < int(end_snap)
    tasks: Dict[str, Callable[[], Any]] = {
        "lockwait.chain": lambda: safe_run(runner, "lockwait.chain"),
        "lockwait.pairs": lambda: safe_run(runner, "lockwait.pairs", {"limit": 20}),
        "health.long_xact": lambda: safe_run(runner, "health.long_xact", {"limit": 20}),
        "topsql.top_sql": lambda: safe_run(runner, "topsql.top_sql", {"order": "total_elapse_time DESC", "limit": 15}),
        "env.fingerprint": lambda: safe_run(runner, "env.fingerprint"),
        "change.recent_ddl": lambda: safe_run(runner, "change.recent_ddl", {"hours": 24, "limit": 30}),
        "change.recent_stats": lambda: safe_run(runner, "change.recent_stats", {"hours": 24, "limit": 30}),
    }
    if has_snap:
        tasks["change.config_diff"] = lambda: safe_run(
            runner, "change.config_diff", {"begin_snap": int(begin_snap), "end_snap": int(end_snap)},
        )
    if has_snap:
        tasks["waitevent.instance_time"] = lambda: safe_run(runner, "waitevent.instance_time", {"b": int(begin_snap), "e": int(end_snap)})
        tasks["waitevent.events"] = lambda: safe_run(runner, "waitevent.events", {"b": int(begin_snap), "e": int(end_snap), "top": 15})
        tasks["env.wdr_load_series"] = lambda: safe_run(runner, "env.wdr_load_series", {"begin_snap": int(begin_snap), "end_snap": int(end_snap)})
        if base_begin_snap is not None and base_end_snap is not None and int(base_begin_snap) < int(base_end_snap):
            tasks["diag.sql_baseline_compare"] = lambda: safe_run(
                runner, "diag.sql_baseline_compare",
                {"cur_b": int(begin_snap), "cur_e": int(end_snap),
                 "base_b": int(base_begin_snap), "base_e": int(base_end_snap), "limit": 15},
            )
    if begin_time and end_time:
        tasks["diag.sql_plan_drift"] = lambda: safe_run(
            runner, "diag.sql_plan_drift", {"begin_time": begin_time, "end_time": end_time, "limit": 15},
        )
    return tasks, has_snap


def _initial_queries(tasks, workers, timeout_s, query_text, env_profile, kb_dir):
    text = (query_text or "").strip()
    if text and (kb_dir is None or pathlib.Path(kb_dir).is_dir()):
        context = (kbenv.EnvQueryContext.from_env_profile(env_profile) if env_profile is not None
                   else kbenv.EnvQueryContext())
        tasks["_kb_initial"] = lambda: kbquery.search_with_env(
            text, context, kb_dir=kb_dir, purpose="triage", free_text=True,
        )
    return _run_triage_tasks(tasks, workers=workers, timeout_s=timeout_s)


def _change_report_and_stale(raw, skipped, db_timezone):
    change_keys = ("env.fingerprint", "change.recent_ddl", "change.recent_stats", "change.config_diff")
    changes = {key: raw[key] for key in change_keys if isinstance(raw.get(key), SafeResult)}
    report = tchanges.build_changes_report(changes, hours=24, db_timezone=db_timezone) if changes else None
    others = [value for key, value in raw.items() if key not in change_keys and isinstance(value, SafeResult)]
    skipped.extend(format_unavailable(others))
    stale = [finding.to_dict() for finding in collect_stale_findings(others)]
    if report is not None:
        skipped.extend(report.skipped_items)
        stale.extend(report.stale_findings)
    return report, tuple(stale)


def _enrich_kb(initial, features, query_text, env_profile, kb_dir, deadline, skipped):
    result = initial
    if (any(features.values()) or result is None) and (kb_dir is None or pathlib.Path(kb_dir).is_dir()):
        context = (kbenv.EnvQueryContext.from_env_profile(env_profile, **features) if env_profile is not None
                   else kbenv.EnvQueryContext(**features))
        text = (query_text or "").strip() or " ".join(features["signals"]) or "数据库 性能 慢 阻塞"
        enriched, errors = _run_triage_tasks(
            {"kb": lambda: kbquery.search_with_env(text, context, kb_dir=kb_dir, purpose="triage", free_text=True)},
            workers=1, timeout_s=max(0.0, deadline - time.monotonic()),
        )
        result = enriched.get("kb", result)
        skipped.extend(errors)
    if isinstance(result, kbquery.QueryResult):
        return _kb_hits_from_result(result, kb_dir)
    return {key: [] for key in ("precedents", "rules", "runbooks", "defects", "docs")}


def _collect_observations(runner, request, raw, skipped, env_profile, kb_dir, deadline, window_seconds):
    def rows(key):
        result = raw.get(key)
        return result.rows if isinstance(result, SafeResult) and result.ok else ()

    db_tz = str(getattr(getattr(env_profile, "version_layer", None), "db_timezone", "") or "")
    changes, stale = _change_report_and_stale(raw, skipped, db_tz)
    chain, pairs = rows("lockwait.chain"), rows("lockwait.pairs")
    locks = _attach_waiter_pairs(analyze_lock_chain(chain, rows("health.long_xact"), pairs), chain, pairs)
    snapshots = rows("env.wdr_load_series")
    model = tmodel.analyze_time_model(
        rows("waitevent.instance_time"), rows("waitevent.events"), snapshots,
        window_seconds=window_seconds, baseline_db_ms_per_s=_baseline_db_rate(env_profile),
    )
    root_share = None
    if not request.has_snap and not request.begin_time:
        model, root_share = _sample_sessions(runner, locks, model, deadline, skipped)
    sqls = tsql.analyze_sql_deltas(
        rows("diag.sql_baseline_compare"), rows("diag.sql_plan_drift"), rows("topsql.top_sql"),
    )
    features = _extract_triage_kb_features(model, locks, sqls, changes)
    kb_hits = _enrich_kb(raw.get("_kb_initial"), features, request.query_text, env_profile, kb_dir, deadline, skipped)
    model, reliability = assessment.assess_reliability(request, model, changes, env_profile, db_tz)
    return assessment.Observations(
        time_model=model, locks=locks, sqls=sqls, changes=changes, reliability=reliability,
        kb_hits=kb_hits, root_share=root_share, snapshots=snapshots, skipped=skipped, stale_findings=stale,
        live_queries_ok=all(isinstance(raw.get(key), SafeResult) and raw[key].ok
                            for key in ("lockwait.chain", "topsql.top_sql")),
    )


def _finish_triage(runner, request, obs, *, instance_key, env_summary, env_profile, detail_dir,
                   started_wall, started_mono, timeout_s, env):
    observed_at = "" if request.has_snap or request.begin_time else tl.format_ts(_dt.datetime.now(tl.TZ_SHANGHAI))
    evidence = _build_evidence(obs.time_model, obs.locks, obs.sqls, obs.changes, observed_at, env_profile)
    events = assessment.timeline_events(obs)
    eval_window = request.eval_window()
    elapsed_s = time.monotonic() - started_mono
    past = historical_question(request.query_text)
    roots, stop, plan = assessment.plan_next(
        request, obs, evidence, eval_window, past=past, elapsed_s=elapsed_s, started_at=started_wall, env=env,
    )
    if (plan.mode == "fanout" and any(b.id == "B_LOCK" for b in plan.branches) and not past
            and eval_window["mode"] == "now" and len(obs.locks.root_sessions) == 1 and not obs.locks.has_cycle):
        root = obs.locks.root_sessions[0]
        if any(cause["primary_object"] == "pid=" + root["pid"] for cause in roots):
            deadline = started_mono + min(timeout_s, tbudget.TRIAGE_BUDGET_S, stop.budget.render_deadline_s)
            evidence += _collect_lock_risk(runner, root, deadline, "E%d" % (len(evidence) + 1), obs.skipped)
            elapsed_s = time.monotonic() - started_mono
    pack_id = _dt.datetime.now(tl.TZ_SHANGHAI).strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:12]
    pack = TriagePack(
        pack_id=pack_id, instance_key=instance_key, env_summary=env_summary, eval_window=eval_window,
        started_at=started_wall, elapsed_s=elapsed_s, reliability=obs.reliability, time_model=obs.time_model,
        sql_deltas=obs.sqls, lock_summary=obs.locks, changes=obs.changes, kb_hits=obs.kb_hits, evidence=evidence,
        timeline=tl.build_timeline(events), stop_decision=stop, dispatch_plan=plan,
        skipped_items=tuple(dict.fromkeys(obs.skipped)), stale_findings=obs.stale_findings,
        query_text=request.query_text,
    )
    detail_file = _persist_detail(instance_key, pack_id, pack.to_dict(), detail_dir)
    return replace(pack, detail_file=detail_file)


def collect_triage(
    runner: Any,
    *,
    query_text: str = "",
    intent: str = "diagnose",
    tier: str = tbudget.TIER_STANDARD,
    env_profile: Any = None,
    session_handle: str = "",
    instance_key: str = "",
    kb_dir: Optional[pathlib.Path] = None,
    begin_snap: Optional[int] = None,
    end_snap: Optional[int] = None,
    base_begin_snap: Optional[int] = None,
    base_end_snap: Optional[int] = None,
    begin_time: str = "",
    end_time: str = "",
    window_seconds: float = 0.0,
    wdr_requested: bool = False,
    memory_pressure: bool = False,
    detail_dir: Optional[pathlib.Path] = None,
    timeout_s: float = DEFAULT_ITEM_TIMEOUT_S,
    env: Optional[Mapping[str, str]] = None,
) -> TriagePack:
    """执行首诊包并发采集:缓存环境档案 + 并行本地 KB 检索 + 4 块数据库快查 + 调度计划。"""
    started_wall, started_mono = time.time(), time.monotonic()
    workers = triage_concurrency(env)
    inst_key = str(instance_key or getattr(env_profile, "instance_key", "") or session_handle or "default")
    env_summary = getattr(env_profile, "summary_line", "")
    if not env_summary and getattr(getattr(env_profile, "version_layer", None), "patch", ""):
        env_summary = build_summary_line(env_profile.version_layer, env_profile.config_layer, env_profile.monitor_layer)
    env_summary = str(env_summary or "未建档实例")
    tasks, has_snap = _build_triage_tasks(
        runner, begin_snap=begin_snap, end_snap=end_snap, base_begin_snap=base_begin_snap,
        base_end_snap=base_end_snap, begin_time=begin_time, end_time=end_time, workers=workers, timeout_s=timeout_s,
    )
    request = assessment.TriageRequest(
        query_text=query_text, intent=intent, tier=tier, session_handle=session_handle,
        wdr_requested=wdr_requested, memory_pressure=memory_pressure, begin_snap=begin_snap, end_snap=end_snap,
        begin_time=begin_time, end_time=end_time, has_snap=has_snap,
    )
    raw, skipped = _initial_queries(tasks, workers, timeout_s, query_text, env_profile, kb_dir)
    obs = _collect_observations(
        runner, request, raw, skipped, env_profile, kb_dir, deadline=started_mono + timeout_s,
        window_seconds=window_seconds,
    )
    return _finish_triage(
        runner, request, obs, instance_key=inst_key, env_summary=env_summary, env_profile=env_profile,
        detail_dir=detail_dir, started_wall=started_wall, started_mono=started_mono, timeout_s=timeout_s, env=env,
    )
