"""首诊包并发采集与证据台账组装 —— 并发完成环境读取、本地 KB 检索与数据库快查，输出 ≤2 KB 摘要并原子落盘明细。"""
from __future__ import annotations

import datetime as _dt
import json
import os
import pathlib
import re
import time
import uuid
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .. import action_risk, config as gconfig
from .. import timeline as tl
from ..grmp.safe_call import SafeResult, collect_stale_findings, format_unavailable, safe_run
from ..kb import env_weight as kbenv
from ..kb import query as kbquery
from ..kb import types as kbtypes
from . import budget as tbudget
from .candidates import candidate_causes, fact_question, historical_question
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

    def to_dict(self) -> Dict[str, Any]:
        return {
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


def _kb_hits_from_result(res: kbquery.QueryResult) -> Dict[str, List[Dict[str, Any]]]:
    out: Dict[str, List[Dict[str, Any]]] = {"precedents": [], "rules": [], "runbooks": [], "defects": [], "docs": []}
    if not res.status.attached or not res.items:
        return out
    item = res.items[0]
    for c in item.cases[:3]:
        dist_ev = (
            c.sections.get("区分证据")
            or (c.meta.get("sections") or {}).get("区分证据")
            or ""
        )
        out["precedents"].append({
            "id": c.short_id, "title": c.title, "score": c.score,
            "conclusion": c.meta.get("conclusion", ""),
            "distinguishing_evidence": str(dist_ev).strip()[:200],
            "versions": list(c.meta.get("versions") or []) if isinstance(c.meta.get("versions"), (list, tuple)) else ([str(c.meta.get("versions"))] if c.meta.get("versions") else []),
            "superseded": list(c.meta.get("superseded") or []),
            "expires_at": str(c.meta.get("expires_at") or ""),
            "anti_patterns": list(c.meta.get("anti_patterns") or []),
            "action_conditions": kbtypes.as_list(c.meta.get("action_conditions")),
            "related_runbooks": list(c.meta.get("related_runbooks") or []),
        })
    for cl in item.clauses:
        out["rules"].append({"id": cl.short_id, "title": cl.title, "score": cl.score,
                             **kbquery.rule_metadata(cl)})
    for r in item.typed:
        if r.kind == "runbook":
            out["runbooks"].append({"id": r.short_id, "title": r.title, "score": r.score})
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
            metric="root_waiters", value=r0["waiters"], contribution_pct=None,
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


def _extract_triage_kb_features(
    tm: tmodel.TimeModelSummary,
    locks: LockChainSummary,
    sqls: Sequence[tsql.SqlDeltaItem],
    chg: Optional[tchanges.ChangesReport],
) -> Dict[str, Any]:
    """从首诊实测证据抽取结构化特征(主等待类、阻塞链、根会话状态、涉及对象、等待事件)。"""
    signals: List[str] = []
    wait_events: List[str] = []
    objects: List[str] = []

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

    if locks.root_sessions or locks.has_cycle:
        _add(signals, "锁阻塞")
        _add(signals, "行锁")
        if locks.has_cycle:
            _add(signals, "死锁")
        for r in locks.root_sessions[:2]:
            st = str(r.get("state") or "").strip().lower()
            if st == "idle in transaction":
                _add(signals, "idle in transaction")
                _add(signals, "空闲事务")
            elif st == "active":
                _add(signals, "active")
                _add(signals, "活跃事务")
            elif st:
                _add(signals, st)
            app = str(r.get("app_name") or "").strip()
            if app and app != "-":
                _add(objects, app)
            for obj in _extract_sql_objects(str(r.get("query") or "")):
                _add(objects, obj)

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
    env_summary = str(getattr(env_profile, "summary_line", "") or "未建档实例")
    tasks, has_snap = _build_triage_tasks(
        runner,
        begin_snap=begin_snap, end_snap=end_snap, base_begin_snap=base_begin_snap,
        base_end_snap=base_end_snap, begin_time=begin_time, end_time=end_time,
        workers=workers, timeout_s=timeout_s,
    )
    # 若用户已提供查询文本且本地 KB 存在,将其与 DB 快查放进同一并发池并行启动
    if (query_text or "").strip() and (kb_dir is None or pathlib.Path(kb_dir).is_dir()):
        init_ctx = kbenv.EnvQueryContext.from_env_profile(env_profile) if env_profile is not None else kbenv.EnvQueryContext()
        tasks["_kb_initial"] = lambda: kbquery.search_with_env(
            (query_text or "").strip(), init_ctx, kb_dir=kb_dir, purpose="triage", free_text=True,
        )
    raw_out, skipped = _run_triage_tasks(tasks, workers=workers, timeout_s=timeout_s)

    db_tz = str(getattr(getattr(env_profile, "version_layer", None), "db_timezone", "") or "")
    chg_keys = ("env.fingerprint", "change.recent_ddl", "change.recent_stats", "change.config_diff")
    chg_map = {k: raw_out[k] for k in chg_keys if isinstance(raw_out.get(k), SafeResult)}
    chg = tchanges.build_changes_report(chg_map, hours=24, db_timezone=db_tz) if chg_map else None

    safe_results = [v for k, v in raw_out.items() if k not in chg_keys and isinstance(v, SafeResult)]
    skipped.extend(format_unavailable(safe_results))
    stales = [f.to_dict() for f in collect_stale_findings(safe_results)]
    rows = lambda name: raw_out[name].rows if isinstance(raw_out.get(name), SafeResult) and raw_out[name].ok else ()
    if chg is not None:
        skipped.extend(chg.skipped_items)
        stales.extend(chg.stale_findings)

    long_xact_rows = rows("health.long_xact")
    locks = analyze_lock_chain(rows("lockwait.chain"), long_xact_rows, rows("lockwait.pairs"))
    tm = tmodel.analyze_time_model(
        rows("waitevent.instance_time"), rows("waitevent.events"), rows("env.wdr_load_series"),
        window_seconds=window_seconds, baseline_db_ms_per_s=_baseline_db_rate(env_profile),
    )
    root_share = None
    if not has_snap and not begin_time:
        tm, root_share = _sample_sessions(runner, locks, tm, started_mono + timeout_s, skipped)
    sqls = tsql.analyze_sql_deltas(rows("diag.sql_baseline_compare"), rows("diag.sql_plan_drift"), rows("topsql.top_sql"))

    kb_feats = _extract_triage_kb_features(tm, locks, sqls, chg)
    has_db_feats = any(kb_feats.values())
    kb_res = raw_out.get("_kb_initial")
    if (has_db_feats or kb_res is None) and (kb_dir is None or pathlib.Path(kb_dir).is_dir()):
        if env_profile is not None:
            kb_ctx = kbenv.EnvQueryContext.from_env_profile(env_profile, **kb_feats)
        else:
            kb_ctx = kbenv.EnvQueryContext(**kb_feats)
        effective_q = (query_text or "").strip() or " ".join(kb_feats["signals"]) or "数据库 性能 慢 阻塞"
        enriched, kb_errors = _run_triage_tasks(
            {"kb": lambda: kbquery.search_with_env(effective_q, kb_ctx, kb_dir=kb_dir, purpose="triage", free_text=True)},
            workers=1, timeout_s=max(0.0, started_mono + timeout_s - time.monotonic()),
        )
        kb_res = enriched.get("kb", kb_res)
        skipped.extend(kb_errors)
    kb_hits = _kb_hits_from_result(kb_res) if isinstance(kb_res, kbquery.QueryResult) else {"precedents": [], "rules": [], "runbooks": [], "defects": [], "docs": []}

    fp = getattr(env_profile, "fingerprint", None)
    rel = tl.assess_reliability(
        start_time=(chg.start_time if chg and chg.start_time else getattr(fp, "start_time", "")),
        stats_reset_at=(chg.stats_reset if chg and chg.stats_reset else getattr(fp, "stats_reset", "")),
        eval_begin=begin_time, eval_end=end_time,
        db_timezone=db_tz,
    )
    if tm.crosses_restart and not rel.crosses_restart:
        rel = tl.ReliabilityInfo(
            stats_reset_at=rel.stats_reset_at, start_time=rel.start_time, crosses_restart=True,
            stats_age_hours=rel.stats_age_hours, sampling_coverage=rel.sampling_coverage,
            warnings=rel.warnings + ("时间模型检测到快照间负增量(窗口跨越实例重启)",),
        )

    evidence = _build_evidence(tm, locks, sqls, chg, "" if has_snap or begin_time else tl.format_ts(_dt.datetime.now(tl.TZ_SHANGHAI)), env_profile)
    tl_events: List[Optional[tl.TimelineEvent]] = list(chg.timeline) if chg else []
    if tm.onset_ts:
        tl_events.append(tl.make_event(tm.onset_ts, source="triage.time_model", category="symptom",
                                       summary="负载/等待拐点(%s, 峰值/基线=%.1fx)" % (tm.onset_shape, tm.peak_to_baseline_ratio),
                                       evidence_id="E1"))
    if locks.root_sessions and locks.root_sessions[0].get("xact_start"):
        tl_events.append(tl.make_event(locks.root_sessions[0]["xact_start"], source="triage.lock_chain", category="blocker",
                                       summary="阻塞根会话 %s 事务启动" % locks.root_sessions[0]["pid"]))

    eval_win = {"begin": begin_time or (str(begin_snap) if has_snap else "now"),
                "end": end_time or (str(end_snap) if has_snap else "now"),
                "mode": "window" if (has_snap or (begin_time and end_time)) else "now"}
    elapsed_s = time.monotonic() - started_mono
    biz_sqls = [s for s in sqls if not s.is_maintenance]
    past = historical_question(query_text)
    compared = [s for s in biz_sqls if s.delta_db_ms is not None]
    sampled_load = (tm.dominant_pct is not None and not tm.db_normal_signal and tm.source_kind == "measured"
                    and tm.cpu_time_ms is not None and tm.db_time_ms and tm.cpu_time_ms / tm.db_time_ms >= 0.3)
    abnormal = [s for s in biz_sqls if tdispatch.sql_needs_check(s, sampled_load=sampled_load)]
    roots = candidate_causes(evidence, query_text=query_text, eval_window=eval_win)
    top_share = (root_share if tm.source_kind == "derived" else tm.dominant_pct) or 0.0
    lock_conflict = _has_lock_conflict_signals(
        locks=locks, biz_sqls=biz_sqls, chg=chg, rel=rel,
        query_text=query_text, wdr_requested=wdr_requested, memory_pressure=memory_pressure,
    )
    compared_sql = bool(compared and not locks.edge_count)
    if compared_sql:
        top_share = compared[0].delta_share_pct
    top_ok = bool(roots and not tm.crosses_restart and (
        (tm.source_kind == "derived" and not lock_conflict)
        or (compared_sql and compared[0].driver in ("calls_surge", "both", "new_sql") and not wdr_requested)
    ))
    quiet_now = (tm.realtime_active_sessions == 0 and tm.realtime_waiting_sessions == 0 and not locks.edge_count
                 and all(isinstance(raw_out.get(k), SafeResult) and raw_out[k].ok for k in ("lockwait.chain", "topsql.top_sql")))
    # 没有活跃会话时累计排行无法证明当前有慢调用；查询原文或窗口增量可以单独定向查证。
    sql_ids = tuple(s.sql_id for s in abnormal if s.delta_db_ms is not None or
                    (not quiet_now and not wdr_requested and
                     (has_snap or not locks.edge_count or re.search(r"查询|慢\s*SQL|报表", query_text, re.I))))
    history_times = {str(r.get("snapshot_id")): r.get("end_ts") or r.get("start_ts") or ""
                     for r in rows("env.wdr_load_series")}
    lock_begin, lock_end = begin_time or history_times.get(str(begin_snap), ""), end_time or history_times.get(str(end_snap), "")
    branches = tdispatch.infer_candidate_branches(
        session_handle=session_handle, query_text=query_text,
        lock_already_observed=bool(len(locks.root_sessions) == 1 and not locks.has_cycle and
                                   locks.root_sessions[0].get("state") and roots),
        dominant_wait_class=tm.dominant_wait_class,
        has_blocking_chain=bool(locks.root_sessions or locks.has_cycle) and not past,
        top_sql_ids=sql_ids, has_recent_changes=tdispatch.related_change(
            locks=locks, biz_sqls=biz_sqls, chg=chg, rel=rel, query_text=query_text),
        has_kb_precedent=bool(kb_hits.get("precedents") and re.search(r"先例|旧案|规范", query_text)),
        wdr_requested=wdr_requested, memory_pressure=memory_pressure, begin_snap=begin_snap, end_snap=end_snap,
        begin_time=lock_begin, end_time=lock_end,
    )
    normal = (tm.db_normal_signal or quiet_now) and not abnormal and not roots and not branches
    gap = ""
    if (past or eval_win["mode"] == "window") and not (tm.db_time_ms is not None or compared):
        gap = "首诊未取得覆盖所问故障时段的快照或语句记录，当前采样不能用于追溯"
    elif not (normal or branches or roots):
        gap = "本次采样不足以将报告的现象与数据库对象建立因果联系"
    stop = tbudget.evaluate_stop_rules(
        tier=tier, mode=intent, top_cause_share_pct=top_share, top_cause_confirmed=top_ok,
        share_measure=("榜内正增量占比" if compared_sql else "活跃会话中等待该源头的占比"),
        db_normal_signal=normal, evidence_gap=gap, dominant_wait_class=tm.dominant_wait_class,
        steps_used=1, elapsed_s=elapsed_s, skipped_items=skipped,
    )
    plan = tdispatch.build_dispatch_plan(
        intent="info" if fact_question(query_text) else intent, stop=stop,
        started_at=started_wall, env=env, candidates=branches,
    )
    if (plan.mode == "fanout" and any(b.id == "B_LOCK" for b in plan.branches) and not past and
            eval_win["mode"] == "now" and len(locks.root_sessions) == 1 and not locks.has_cycle):
        root = locks.root_sessions[0]
        if any(c["primary_object"] == "pid=" + root["pid"] for c in roots):
            deadline = started_mono + min(timeout_s, tbudget.TRIAGE_BUDGET_S, stop.budget.render_deadline_s)
            evidence += _collect_lock_risk(runner, root, deadline, "E%d" % (len(evidence) + 1), skipped)
            elapsed_s = time.monotonic() - started_mono
    pack_id = _dt.datetime.now(tl.TZ_SHANGHAI).strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:12]
    pack = TriagePack(
        pack_id=pack_id, instance_key=inst_key, env_summary=env_summary, eval_window=eval_win,
        started_at=started_wall, elapsed_s=elapsed_s, reliability=rel, time_model=tm,
        sql_deltas=sqls, lock_summary=locks, changes=chg, kb_hits=kb_hits, evidence=evidence,
        timeline=tl.build_timeline(tl_events), stop_decision=stop, dispatch_plan=plan,
        skipped_items=tuple(dict.fromkeys(skipped)), stale_findings=tuple(stales), query_text=query_text,
    )
    return TriagePack(**{**pack.__dict__, "detail_file": _persist_detail(inst_key, pack_id, pack.to_dict(), detail_dir)})
