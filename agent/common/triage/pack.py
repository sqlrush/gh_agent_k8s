"""首诊包并发采集与证据台账组装 —— 并发完成环境读取、本地 KB 检索与数据库快查，输出 ≤2 KB 摘要并原子落盘明细。"""
from __future__ import annotations

import datetime as _dt
import json
import os
import pathlib
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .. import config as gconfig
from .. import timeline as tl
from ..grmp.safe_call import SafeResult, collect_stale_findings, format_unavailable, safe_run
from ..kb import env_weight as kbenv
from ..kb import query as kbquery
from . import budget as tbudget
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


def _build_evidence(
    tm: tmodel.TimeModelSummary,
    locks: LockChainSummary,
    sqls: Sequence[tsql.SqlDeltaItem],
    chg: Optional[tchanges.ChangesReport],
    sampled_at: str = "", env_profile=None,
) -> Tuple[TriageEvidence, ...]:
    items: List[TriageEvidence] = []

    def add(source: str, category: str, summary: str, **kw: Any) -> None:
        items.append(TriageEvidence(id="E%d" % (len(items) + 1), source=source, category=category, summary=summary, ts=kw.pop("ts", sampled_at), **kw))

    tmodel.add_evidence(add, tm)
    for r0 in locks.root_sessions:
        age_txt = ("，持续 %.1fs" % float(r0["xact_age_s"])) if float(r0.get("xact_age_s") or 0.0) > 0 else ""
        wait_txt = ("（等待方语句最长已运行 %.1fs）" % float(r0["max_wait_s"])) if float(r0.get("max_wait_s") or 0.0) > 0 else ""
        obj_txt = ("，对象 %s" % r0["lock_object"]) if r0.get("lock_object") else ""
        add("triage.lock_chain", "lock",
            "阻塞根会话 %s(%s, state=%s%s%s) 挡住 %d 个等待会话%s%s%s"
            % (r0["pid"], r0["app_name"] or "-", r0["state"] or "-", age_txt, obj_txt, r0["waiters"], wait_txt,
               "，等待方 " + "、".join(r0["waiter_apps"]) if r0.get("waiter_apps") else "",
               "，持锁方语句 " + r0["query"] if r0.get("query") else ""),
            metric="root_waiters", value=r0["waiters"],
            contribution_pct=None,
            objects=tuple(x for x in (str(r0["pid"]), r0["app_name"] or "lock", r0.get("lock_object") or "") if x))
    if locks.has_cycle:
        add("triage.lock_chain", "lock", "阻塞链检测到环形等待(死锁环),涉及 %d 条阻塞边" % locks.edge_count,
            metric="lock_cycle", value=locks.edge_count, objects=("deadlock",))

    if locks.root_sessions:
        tmodel.add_lock_timeout(add, env_profile)
    biz_sqls = [s for s in sqls if not s.is_maintenance]
    if biz_sqls:
        top = biz_sqls[0]
        if top.delta_db_ms is None:
            add("triage.top_sql", "sql", "语句 %s 在榜内累计耗时 %.1f ms，执行 %d 次；没有对比窗口" %
                (top.sql_id, top.cur_db_ms, top.cur_calls), metric="sql_total_ms", value=top.cur_db_ms,
                objects=(top.sql_id,))
        else:
            add("triage.sql_delta", "sql", "语句 %s 的累计耗时比对照窗口增加 %.1f ms，占榜内正增量 %.1f%%" %
                (top.sql_id, top.delta_db_ms, top.delta_share_pct), metric="sql_delta_share_pct",
                value=top.delta_share_pct, contribution_pct=top.delta_share_pct, objects=(top.sql_id,))

    if chg and chg.has_changes:
        add("triage.changes", "change",
            "近 %d 小时：%s%s" % (chg.hours, chg.count_summary(), "，窗口内启动过实例" if chg.restarted_within_window else ""),
            metric="observed_changes", value=None)
    if tm.current_db_ms_per_s is not None and tm.baseline_db_ms_per_s is not None:
        add("triage.time_model", "time_model", "数据库总耗时速率（毫秒/秒）",
            metric="db_ms_per_s", value=tm.current_db_ms_per_s, baseline=tm.baseline_db_ms_per_s)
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
    if active and len(locks.root_sessions) == 1:
        _, matching = tmodel.snapshot_lock_counts(result.rows, 200, root=locks.root_sessions[0]["sessionid"])
        share = 100 * matching / active if matching is not None else None
    tm = tmodel.derive_realtime_time_model(tm, lock_edge_count=locks.edge_count, root_count=len(locks.root_sessions),
        has_cycle=locks.has_cycle, total_waiters=waiting, active_sessions=active)
    return tm, share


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


_SQL_TABLE_RE = re.compile(
    r"\b(?:update|from|into|join|table)\s+([a-zA-Z_][\w$]*(?:\.[a-zA-Z_][\w$]*)?)",
    re.I,
)
_CHANGE_CORROBORATION_RE = re.compile(
    r"(?:上线|发布|变更|改动|ddl|加索引|删索引|改参数|参数变化|并行|互证|同时|多分支)",
    re.I,
)
_SYS_OBJ_PREFIXES = ("pg_", "gs_", "dbe_", "snapshot.", "information_schema.")


def _extract_sql_objects(sql_text: str) -> Tuple[str, ...]:
    objs: List[str] = []
    for m in _SQL_TABLE_RE.finditer(sql_text or ""):
        name = m.group(1).strip().strip('"').lower()
        if not name or name.startswith(_SYS_OBJ_PREFIXES):
            continue
        if name not in objs:
            objs.append(name)
        if "." in name:
            bare = name.split(".", 1)[1]
            if bare and bare not in objs:
                objs.append(bare)
    return tuple(objs)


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


def _has_lock_conflict_signals(
    *,
    locks: LockChainSummary,
    biz_sqls: Sequence[tsql.SqlDeltaItem],
    chg: Optional[tchanges.ChangesReport],
    rel: tl.ReliabilityInfo,
    query_text: str,
    wdr_requested: bool,
    memory_pressure: bool,
) -> bool:
    """判断实时阻塞链之外是否存在冲突信号或多分支互证线索。

    仅当确实存在需要独立分支交叉验证的冲突线索时返回 True:
      1. 多根阻塞(>1 个根会话)或存在死锁环;
      2. 显式多维资源/WDR 需求(wdr_requested / memory_pressure);
      3. 存在独立的 SQL 计划跳变或基线对比显著异常增幅(≥30%);
      4. 存在 GUC 参数变更(config_diffs);
      5. 存在真实运行期近期 DDL 变更(排除刚启库/初始化建表 <0.5h),或用户显式请求变更/上线/并行互证且确有变更记录。
    """
    if len(locks.root_sessions) != 1 or locks.has_cycle:
        return True
    if wdr_requested or memory_pressure or tdispatch.explicit_select(query_text) or re.search(r"(?:查询|报表|慢\s*SQL).{0,45}(?:慢|超时)|(?:另一边|另一路|同时).{0,55}(?:查询|扫描)", query_text, re.I):
        return True
    if biz_sqls:
        s0 = biz_sqls[0]
        if s0.plan_drifted:
            return True
        if s0.driver in ("calls_surge", "per_call_slower", "both", "new_sql") and s0.delta_share_pct >= 30.0:
            return True
    if chg is not None:
        if chg.config_diffs:
            return True
        if chg.has_changes and _CHANGE_CORROBORATION_RE.search(query_text or ""):
            return True
        # 仅当近期 DDL 与当前阻塞/热点对象存在交集(或无对象上下文时)才判为真实冲突线索,避免无关表 DDL 误触 fanout
        freshly_booted = (
            chg.restarted_within_window
            and rel.stats_age_hours is not None
            and rel.stats_age_hours < 0.5
        )
        if chg.ddl_items and not freshly_booted:
            hot_objs: set = set()
            for r in locks.root_sessions:
                for tok in (str(r.get("lock_object") or ""), *_extract_sql_objects(str(r.get("query") or ""))):
                    low = tok.strip().lower()
                    if low:
                        hot_objs.add(low)
                        if "." in low:
                            hot_objs.add(low.split(".", 1)[1])
            for s in biz_sqls[:2]:
                for tok in _extract_sql_objects(s.query_sample):
                    hot_objs.add(tok.lower())
            ddl_overlaps = False
            for drow in chg.ddl_items:
                dname = str(drow.get("object_name") or "").strip().lower()
                dschema = str(drow.get("schema_name") or "").strip().lower()
                dfq = f"{dschema}.{dname}" if dschema and dname else dname
                if (
                    not hot_objs
                    or (dname and dname in hot_objs)
                    or (dfq and dfq in hot_objs)
                    or (dname and any(len(h) >= 4 and h in dname for h in hot_objs))
                ):
                    ddl_overlaps = True
                    break
            if ddl_overlaps:
                return True
    return False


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
    inst_key = str(getattr(env_profile, "instance_key", "") or session_handle or "default")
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
    if has_db_feats or kb_res is None:
        if env_profile is not None:
            kb_ctx = kbenv.EnvQueryContext.from_env_profile(env_profile, **kb_feats)
        else:
            kb_ctx = kbenv.EnvQueryContext(**kb_feats)
        effective_q = (query_text or "").strip() or " ".join(kb_feats["signals"]) or "数据库 性能 慢 阻塞"
        try:
            kb_res = kbquery.search_with_env(effective_q, kb_ctx, kb_dir=kb_dir, purpose="triage", free_text=True)
        except Exception as exc:                              # noqa: BLE001
            skipped.append("kb:执行异常(%s)" % str(exc)[:120])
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

    biz_sqls = [s for s in sqls if not s.is_maintenance]
    top_share = (root_share if tm.source_kind == "derived" else tm.dominant_pct) or 0.0
    lock_conflict = _has_lock_conflict_signals(
        locks=locks, biz_sqls=biz_sqls, chg=chg, rel=rel,
        query_text=query_text, wdr_requested=wdr_requested, memory_pressure=memory_pressure,
    )
    compared_sql = bool(biz_sqls and biz_sqls[0].driver in ("calls_surge", "both", "new_sql", "per_call_slower"))
    if compared_sql and not locks.edge_count:
        top_share = biz_sqls[0].delta_share_pct or 0.0
    top_ok = bool(
        (tm.dominant_wait_class == "LOCK_EVENT" and locks.root_sessions
         and len(locks.root_sessions) == 1 and top_share >= tbudget.EXPLAINED_SHARE_THRESHOLD and not lock_conflict)
        or (compared_sql and not locks.edge_count and biz_sqls[0].delta_share_pct >= tbudget.EXPLAINED_SHARE_THRESHOLD
            and (biz_sqls[0].plan_drifted or biz_sqls[0].driver in ("calls_surge", "both", "new_sql")))
    )
    elapsed_s = time.monotonic() - started_mono
    stop = tbudget.evaluate_stop_rules(
        tier=tier, mode=intent, top_cause_share_pct=top_share, top_cause_confirmed=top_ok,
        share_measure=("活跃会话中等待该源头的占比" if tm.source_kind == "derived" else "采样占比"),
        db_normal_signal=tm.db_normal_signal, dominant_wait_class=tm.dominant_wait_class,
        steps_used=1, elapsed_s=elapsed_s, skipped_items=skipped,
    )
    recent_ddl = bool(chg and chg.ddl_items and
                      (not chg.restarted_within_window or
                       rel.stats_age_hours is not None and rel.stats_age_hours >= 0.5))
    plan = tdispatch.build_dispatch_plan(
        intent=intent, stop=stop, started_at=started_wall, env=env,
        candidates=tdispatch.infer_candidate_branches(
            session_handle=session_handle, query_text=query_text, lock_already_observed=bool(locks.root_sessions and locks.root_sessions[0].get("state")),
            dominant_wait_class=tm.dominant_wait_class,
            has_blocking_chain=bool(locks.root_sessions or locks.has_cycle),
            top_sql_ids=tuple(s.sql_id for s in biz_sqls[:2] if s.sql_id and
                              (has_snap or not locks.edge_count or compared_sql or re.search(r"查询|慢\s*SQL|报表", query_text, re.I))),
            has_recent_changes=bool(chg and chg.has_changes and
                                    (has_snap or not locks.edge_count or lock_conflict and recent_ddl or
                                     chg.config_diffs or _CHANGE_CORROBORATION_RE.search(query_text))),
            has_kb_precedent=bool(kb_hits.get("precedents") and re.search(r"先例|旧案|规范", query_text)),
            wdr_requested=wdr_requested, memory_pressure=memory_pressure,
            begin_snap=begin_snap, end_snap=end_snap,
        ),
    )
    pack_id = _dt.datetime.now(tl.TZ_SHANGHAI).strftime("%Y%m%d-%H%M%S")
    eval_win = {"begin": begin_time or (str(begin_snap) if has_snap else "now"),
                "end": end_time or (str(end_snap) if has_snap else "now"),
                "mode": "window" if (has_snap or (begin_time and end_time)) else "now"}
    pack = TriagePack(
        pack_id=pack_id, instance_key=inst_key, env_summary=env_summary, eval_window=eval_win,
        started_at=started_wall, elapsed_s=elapsed_s, reliability=rel, time_model=tm,
        sql_deltas=sqls, lock_summary=locks, changes=chg, kb_hits=kb_hits, evidence=evidence,
        timeline=tl.build_timeline(tl_events), stop_decision=stop, dispatch_plan=plan,
        skipped_items=tuple(dict.fromkeys(skipped)), stale_findings=tuple(stales),
    )
    return TriagePack(**{**pack.__dict__, "detail_file": _persist_detail(inst_key, pack_id, pack.to_dict(), detail_dir)})
