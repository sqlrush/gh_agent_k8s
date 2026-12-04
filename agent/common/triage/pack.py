"""首诊包并发采集与证据台账组装 —— 单次 CLI 并发完成环境读取、本地 KB 检索与 4 块数据库快查。

特性:
  · 读 WP2 缓存环境档案(0 DB 调用);
  · 并行执行 WP3 本地知识库检索(search_with_env:先例/规范/缺陷),不阻塞数据库采集;
  · 并发上限由环境变量 GSDB_TRIAGE_CONCURRENCY 控制(默认 3,范围 1..6),单项 10s 超时自动降级跳过;
  · 自动归并阻塞链根会话与死锁环、时间模型与发作形状、Top SQL 增量与计划跳变、近期变更与时间线;
  · 输出统一证据条目 E1..En、数据可信度、停止规则评估与 single/fanout 调度计划;
  · 全量明细原子落盘 <state_dir>/details/triage/(保留 20 份),stdout 仅输出 ≤2 KB 摘要(summary.py)。
"""
from __future__ import annotations

import concurrent.futures
import datetime as _dt
import json
import os
import pathlib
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
        roots.append({
            "sessionid": root_id,
            "pid": str(info.get("pid") or root_id),
            "app_name": str(info.get("application_name") or info.get("app_name") or ""),
            "state": str(info.get("state") or ""),
            "xact_start": str(info.get("xact_start") or ""),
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
        out["precedents"].append({
            "id": c.short_id, "title": c.title, "score": c.score,
            "conclusion": c.meta.get("conclusion", ""),
            "anti_patterns": list(c.meta.get("anti_patterns") or []),
            "related_runbooks": list(c.meta.get("related_runbooks") or []),
        })
    for cl in item.clauses[:3]:
        out["rules"].append({"id": cl.short_id, "title": cl.title, "score": cl.score})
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
        base = detail_dir or (gconfig.state_dir() / "details" / "triage")
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = base / ("%s-%s.json" % (pack_id, instance_key or "default"))
        tmp = path.with_name("%s.%d.tmp" % (path.name, os.getpid()))
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(path)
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
) -> Tuple[TriageEvidence, ...]:
    items: List[TriageEvidence] = []

    def add(source: str, category: str, summary: str, **kw: Any) -> None:
        items.append(TriageEvidence(id="E%d" % (len(items) + 1), source=source, category=category, summary=summary, **kw))

    if tm.db_time_ms > 0 or tm.dominant_pct > 0:
        add("triage.time_model", "time_model",
            "主瓶颈类 %s 占 %.1f%%(DB time %.1f ms, 发作形状=%s)" % (tm.dominant_wait_class, tm.dominant_pct, tm.db_time_ms, tm.onset_shape),
            metric="dominant_wait_pct", value=tm.dominant_pct, baseline=tm.baseline_db_ms_per_s,
            contribution_pct=tm.dominant_pct, objects=(tm.dominant_wait_class,))
    elif tm.db_normal_signal:
        add("triage.time_model", "time_model", "数据库时间模型无显著上升(处于低负载或接近基线)",
            metric="db_time_ms", value=tm.db_time_ms, baseline=tm.baseline_db_ms_per_s)

    if locks.root_sessions:
        r0 = locks.root_sessions[0]
        add("triage.lock_chain", "lock",
            "阻塞根会话 %s(%s, state=%s) 挡住 %d 个等待会话" % (r0["pid"], r0["app_name"] or "-", r0["state"] or "-", r0["waiters"]),
            metric="root_waiters", value=r0["waiters"],
            contribution_pct=tm.dominant_pct if tm.dominant_wait_class == "LOCK_EVENT" else None,
            objects=(str(r0["pid"]), r0["app_name"] or "lock"))
    elif locks.has_cycle:
        add("triage.lock_chain", "lock", "阻塞链检测到环形等待(死锁环),涉及 %d 条阻塞边" % locks.edge_count,
            metric="lock_cycle", value=locks.edge_count, objects=("deadlock",))

    biz_sqls = [s for s in sqls if not s.is_maintenance]
    if biz_sqls:
        top = biz_sqls[0]
        add("triage.sql_delta", "sql",
            "头号增量 SQL `%s` 占增量 %.1f%%(驱动=%s, 计划跳变=%s, 耗时 %.1f ms)"
            % (top.sql_id, top.delta_share_pct, top.driver, "是" if top.plan_drifted else "否", top.delta_db_ms),
            metric="sql_delta_share_pct", value=top.delta_share_pct,
            contribution_pct=top.delta_share_pct, objects=(top.sql_id,))

    if chg and chg.has_changes:
        add("triage.changes", "change",
            "近 %dh 变更: DDL %d 项, 统计更新 %d 表, 参数变更 %d 项%s"
            % (chg.hours, len(chg.ddl_items), len(chg.stats_items), len(chg.config_diffs),
               ", 含实例重启" if chg.restarted_within_window else ""),
            metric="change_count", value=len(chg.ddl_items) + len(chg.config_diffs))
    return tuple(items)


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
    raw_out: Dict[str, Any] = {}
    skipped: List[str] = []
    ex = concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(workers + 1, len(tasks))))
    try:
        futs = {ex.submit(fn): name for name, fn in tasks.items()}
        done, pending = concurrent.futures.wait(futs, timeout=timeout_s)
        for f in done:
            name = futs[f]
            try:
                raw_out[name] = f.result()
            except Exception as exc:                      # noqa: BLE001
                skipped.append("%s:执行异常(%s)" % (name, str(exc)[:120]))
        for f in pending:
            name = futs[f]
            f.cancel()
            skipped.append("%s:超时(>%.0fs)" % (name, timeout_s))
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    return raw_out, skipped


def _build_triage_tasks(
    runner: Any,
    *,
    query_text: str,
    env_profile: Any,
    kb_dir: Optional[pathlib.Path],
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
        "health.long_xact": lambda: safe_run(runner, "health.long_xact", {"limit": 20}),
        "topsql.top_sql": lambda: safe_run(runner, "topsql.top_sql", {"order": "total_elapse_time DESC", "limit": 15}),
        "changes": lambda: tchanges.collect_changes(
            runner, hours=24, limit=30,
            begin_snap=begin_snap if has_snap else None,
            end_snap=end_snap if has_snap else None,
            max_workers=min(3, workers), timeout_s=timeout_s,
        ),
    }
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
    kb_ctx = kbenv.EnvQueryContext.from_env_profile(env_profile) if env_profile is not None else kbenv.EnvQueryContext()
    tasks["kb"] = lambda: kbquery.search_with_env(query_text or "数据库 性能 慢 阻塞", kb_ctx, kb_dir=kb_dir, purpose="triage")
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
        runner, query_text=query_text, env_profile=env_profile, kb_dir=kb_dir,
        begin_snap=begin_snap, end_snap=end_snap, base_begin_snap=base_begin_snap,
        base_end_snap=base_end_snap, begin_time=begin_time, end_time=end_time,
        workers=workers, timeout_s=timeout_s,
    )
    raw_out, skipped = _run_triage_tasks(tasks, workers=workers, timeout_s=timeout_s)

    safe_results = [v for v in raw_out.values() if isinstance(v, SafeResult)]
    skipped.extend(format_unavailable(safe_results))
    stales = [f.to_dict() for f in collect_stale_findings(safe_results)]
    rows = lambda name: raw_out[name].rows if isinstance(raw_out.get(name), SafeResult) and raw_out[name].ok else ()
    chg = raw_out.get("changes") if isinstance(raw_out.get("changes"), tchanges.ChangesReport) else None
    if chg is not None:
        skipped.extend(chg.skipped_items)
        stales.extend(chg.stale_findings)

    tm = tmodel.analyze_time_model(
        rows("waitevent.instance_time"), rows("waitevent.events"), rows("env.wdr_load_series"),
        window_seconds=window_seconds, baseline_db_ms_per_s=_baseline_db_rate(env_profile),
    )
    sqls = tsql.analyze_sql_deltas(rows("diag.sql_baseline_compare"), rows("diag.sql_plan_drift"), rows("topsql.top_sql"))
    locks = analyze_lock_chain(rows("lockwait.chain"), rows("health.long_xact"))
    kb_res = raw_out.get("kb") if isinstance(raw_out.get("kb"), kbquery.QueryResult) else None
    kb_hits = _kb_hits_from_result(kb_res) if kb_res is not None else {"precedents": [], "rules": [], "runbooks": [], "defects": [], "docs": []}

    fp = getattr(env_profile, "fingerprint", None)
    rel = tl.assess_reliability(
        start_time=(chg.start_time if chg and chg.start_time else getattr(fp, "start_time", "")),
        stats_reset_at=(chg.stats_reset if chg and chg.stats_reset else getattr(fp, "stats_reset", "")),
        eval_begin=begin_time, eval_end=end_time,
    )
    if tm.crosses_restart and not rel.crosses_restart:
        rel = tl.ReliabilityInfo(
            stats_reset_at=rel.stats_reset_at, start_time=rel.start_time, crosses_restart=True,
            stats_age_hours=rel.stats_age_hours, sampling_coverage=rel.sampling_coverage,
            warnings=rel.warnings + ("时间模型检测到快照间负增量(窗口跨越实例重启)",),
        )

    evidence = _build_evidence(tm, locks, sqls, chg)
    tl_events: List[Optional[tl.TimelineEvent]] = list(chg.timeline) if chg else []
    if tm.onset_ts:
        tl_events.append(tl.make_event(tm.onset_ts, source="triage.time_model", category="symptom",
                                       summary="负载/等待拐点(%s, 峰值/基线=%.1fx)" % (tm.onset_shape, tm.peak_to_baseline_ratio),
                                       evidence_id="E1"))
    if locks.root_sessions and locks.root_sessions[0].get("xact_start"):
        tl_events.append(tl.make_event(locks.root_sessions[0]["xact_start"], source="triage.lock_chain", category="blocker",
                                       summary="阻塞根会话 %s 事务启动" % locks.root_sessions[0]["pid"]))

    biz_sqls = [s for s in sqls if not s.is_maintenance]
    top_share = max([tm.dominant_pct] + ([biz_sqls[0].delta_share_pct] if biz_sqls else [0.0]))
    top_ok = bool(
        (tm.dominant_wait_class == "LOCK_EVENT" and locks.root_sessions and tm.dominant_pct >= tbudget.EXPLAINED_SHARE_THRESHOLD)
        or (biz_sqls and biz_sqls[0].delta_share_pct >= tbudget.EXPLAINED_SHARE_THRESHOLD and (biz_sqls[0].plan_drifted or biz_sqls[0].driver in ("calls_surge", "per_call_slower", "both", "new_sql")))
    )
    elapsed_s = time.monotonic() - started_mono
    stop = tbudget.evaluate_stop_rules(
        tier=tier, mode=intent, top_cause_share_pct=top_share, top_cause_confirmed=top_ok,
        db_normal_signal=tm.db_normal_signal, dominant_wait_class=tm.dominant_wait_class,
        steps_used=1, elapsed_s=elapsed_s, skipped_items=skipped,
    )
    plan = tdispatch.build_dispatch_plan(
        intent=intent, stop=stop, started_at=started_wall, env=env,
        candidates=tdispatch.infer_candidate_branches(
            session_handle=session_handle, dominant_wait_class=tm.dominant_wait_class,
            has_blocking_chain=bool(locks.root_sessions or locks.has_cycle),
            top_sql_ids=tuple(s.sql_id for s in biz_sqls[:2] if s.sql_id),
            has_recent_changes=bool(chg and chg.has_changes), has_kb_precedent=bool(kb_hits.get("precedents")),
            wdr_requested=wdr_requested, memory_pressure=memory_pressure,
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
