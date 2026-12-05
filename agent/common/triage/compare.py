"""深挖档:时段对比(故障窗口 vs 基线窗口) —— 一次并发完成负载/等待/SQL/参数四维差值计算。

典型用法(diagnose.py compare):
  输入故障窗口快照号(--cur-begin / --cur-end)与基线窗口(--base-begin / --base-end),
  并发拉取 env.wdr_load_series(两段) + diag.wdr_wait_series + diag.sql_baseline_compare + change.config_diff,
  纯脚本输出「时间模型差值 + 次数/单次耗时拆解 + 新上榜 SQL + 参数变更」与可并入台账的 EvidenceItem。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .. import io_util
from ..evidence.ledger import EvidenceItem
from ..grmp.safe_call import SafeResult, format_unavailable, safe_run
from . import sql_delta as tsql

DEFAULT_COMPARE_TIMEOUT_S = 10.0


def _flt(row: Mapping[str, Any], *keys: str) -> Optional[float]:
    for k in keys:
        if k in row and row[k] not in (None, ""):
            try:
                return float(row[k])
            except (TypeError, ValueError):
                continue
    return None


@dataclass(frozen=True)
class WaitDelta:
    wait_class: str
    cur_ms: float
    base_ms: float
    delta_ms: float
    ratio: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "wait_class": self.wait_class,
            "cur_ms": round(self.cur_ms, 2),
            "base_ms": round(self.base_ms, 2),
            "delta_ms": round(self.delta_ms, 2),
            "ratio": round(self.ratio, 2) if self.ratio is not None else None,
        }


@dataclass(frozen=True)
class CompareReport:
    cur_window: Tuple[int, int]
    base_window: Tuple[int, int]
    cur_db_time_ms: Optional[float]
    base_db_time_ms: Optional[float]
    db_time_delta_ms: Optional[float]
    db_time_ratio: Optional[float]
    wait_deltas: Tuple[WaitDelta, ...] = ()
    sql_deltas: Tuple[tsql.SqlDeltaItem, ...] = ()
    config_diffs: Tuple[Dict[str, Any], ...] = ()
    evidence: Tuple[EvidenceItem, ...] = ()
    skipped_items: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "cur_window": list(self.cur_window),
            "base_window": list(self.base_window),
            "cur_db_time_ms": self.cur_db_time_ms,
            "base_db_time_ms": self.base_db_time_ms,
            "db_time_delta_ms": self.db_time_delta_ms,
            "db_time_ratio": round(self.db_time_ratio, 2) if self.db_time_ratio is not None else None,
            "wait_deltas": [w.to_dict() for w in self.wait_deltas],
            "sql_deltas": [s.to_dict() for s in self.sql_deltas],
            "config_diffs": list(self.config_diffs),
            "evidence": [e.to_dict() for e in self.evidence],
            "skipped_items": list(self.skipped_items),
        }


def _sum_db_time_ms(
    series_rows: Sequence[Mapping[str, Any]],
    window: Optional[Tuple[int, int]] = None,
) -> Optional[float]:
    """累计量需要起止两个有效快照端点；缺测、端点缺失或计数器重置时不计算差值。"""
    if not series_rows:
        return None
    if any("db_time_ms" in r or "db_time_delta_ms" in r for r in series_rows):
        values = [_flt(r, "db_time_ms", "db_time_delta_ms") for r in series_rows]
        return round(sum(values), 2) if all(v is not None and v >= 0 for v in values) else None
    if window is not None and any("snapshot_id" in r for r in series_rows):
        points: Dict[int, float] = {}
        for r in series_rows:
            val = _flt(r, "db_time")
            try:
                snap = int(r["snapshot_id"])
            except (KeyError, TypeError, ValueError):
                return None
            if val is None or val < 0:
                return None
            points[snap] = val
        ordered = [v for _, v in sorted(points.items())]
        if window[0] not in points or window[1] not in points or any(b < a for a, b in zip(ordered, ordered[1:])):
            return None
        return round((points[window[1]] - points[window[0]]) / 1000, 2)
    values = [_flt(r, "db_time") for r in series_rows]
    if len(values) < 2 or any(v is None or v < 0 for v in values) or any(b < a for a, b in zip(values, values[1:])):
        return None
    return round((values[-1] - values[0]) / 1000, 2)


def _agg_waits(rows: Sequence[Mapping[str, Any]], window: Tuple[int, int]) -> Dict[str, Optional[float]]:
    """窗口返回的类别计时。出现但缺少端点、读数无效或计数器重置的类别保留为未知。"""
    counters: Dict[str, Dict[int, float]] = {}
    totals: Dict[str, Optional[float]] = {}
    invalid = set()
    for r in rows:
        cls = str(r.get("wait_type") or r.get("wait_class") or r.get("type") or r.get("event") or "").strip()
        if not cls:
            continue
        microseconds = "total_wait_us" in r or "wait_us" in r
        val = _flt(r, "total_wait_us", "wait_us") if microseconds else _flt(r, "wait_time_ms", "total_wait_time_ms", "wait_time")
        if val is None or val < 0:
            invalid.add(cls)
            continue
        if microseconds and "snapshot_id" in r:
            try:
                snap = int(r["snapshot_id"])
            except (TypeError, ValueError):
                invalid.add(cls)
                continue
            by_snap = counters.setdefault(cls, {})
            by_snap[snap] = by_snap.get(snap, 0.0) + val
        else:
            # 兼容输入的窗口汇总行；白名单的累计计数均带 snapshot_id。
            totals[cls] = totals.get(cls, 0.0) + (val / 1000 if microseconds else val)
    for cls, points in counters.items():
        values = [v for _, v in sorted(points.items())]
        if window[0] not in points or window[1] not in points or any(b < a for a, b in zip(values, values[1:])):
            invalid.add(cls)
        else:
            totals[cls] = (points[window[1]] - points[window[0]]) / 1000
    totals.update(dict.fromkeys(invalid))
    return totals


def _build_compare_evidence(
    cur_db: Optional[float],
    base_db: Optional[float],
    delta_db: Optional[float],
    ratio_db: Optional[float],
    w_deltas: Sequence[WaitDelta],
    sql_deltas: Sequence[tsql.SqlDeltaItem],
    cfg_diffs: Sequence[Dict[str, Any]],
) -> Tuple[EvidenceItem, ...]:
    evs: List[EvidenceItem] = []
    ratio_txt = ("（%.2fx）" % ratio_db) if ratio_db is not None else ""
    if delta_db is not None and cur_db is not None and base_db is not None:
        evs.append(EvidenceItem(
            id="", source="compare.load", kind="measured", category="time_model",
            metric="db_time_delta_ms", value=round(delta_db, 1), baseline=round(base_db, 1),
            summary="数据库总耗时：故障段 %.1fms vs 基线段 %.1fms，变化 %+.1fms%s"
            % (cur_db, base_db, delta_db, ratio_txt), confirmed=True,
        ))
    if w_deltas and w_deltas[0].delta_ms > 0:
        top_w = w_deltas[0]
        evs.append(EvidenceItem(
            id="", source="compare.wait", kind="measured", category="wait",
            metric=top_w.wait_class, value=round(top_w.cur_ms, 1), baseline=round(top_w.base_ms, 1),
            summary="最大增量等待类 %s：%.1fms vs 基线 %.1fms（%+.1fms）"
            % (top_w.wait_class, top_w.cur_ms, top_w.base_ms, top_w.delta_ms), confirmed=True,
        ))
    biz_sqls = [s for s in sql_deltas if not s.is_maintenance]
    if biz_sqls:
        s0 = biz_sqls[0]
        evs.append(EvidenceItem(
            id="", source="compare.sql_delta", kind="measured", category="sql_delta",
            metric="sql_delta", value=round(s0.delta_db_ms, 1), contribution_pct=s0.delta_share_pct,
            objects=(s0.sql_id,) if s0.sql_id else (),
            summary="头号增量 SQL %s：增量占比 %.1f%%（驱动=%s）" % (s0.sql_id or "?", s0.delta_share_pct, s0.driver),
            confirmed=True,
        ))
    if cfg_diffs:
        names = [str(r.get("param_name") or r.get("name") or r.get("param") or "")
                 for r in cfg_diffs[:4] if r.get("param_name") or r.get("name") or r.get("param")]
        evs.append(EvidenceItem(
            id="", source="compare.config_diff", kind="measured", category="change",
            metric="config_diff_count", value=len(cfg_diffs), objects=tuple(names),
            summary="两窗口间参数变化 %d 项：%s" % (len(cfg_diffs), "、".join(names) or "见明细"), confirmed=True,
        ))
    return tuple(evs)


def compute_compare(
    *,
    cur_window: Tuple[int, int],
    base_window: Tuple[int, int],
    cur_load_rows: Sequence[Mapping[str, Any]],
    base_load_rows: Sequence[Mapping[str, Any]],
    cur_wait_rows: Sequence[Mapping[str, Any]],
    base_wait_rows: Sequence[Mapping[str, Any]],
    sql_compare_rows: Sequence[Mapping[str, Any]],
    config_diff_rows: Sequence[Mapping[str, Any]],
    skipped_items: Sequence[str] = (),
) -> CompareReport:
    """纯函数计算故障窗口与基线窗口的 4 维差值与证据列表。"""
    cur_db = _sum_db_time_ms(cur_load_rows, cur_window)
    base_db = _sum_db_time_ms(base_load_rows, base_window)
    delta_db = cur_db - base_db if cur_db is not None and base_db is not None else None
    ratio_db = (cur_db / base_db) if cur_db is not None and base_db and base_db > 0 else None

    cur_w = _agg_waits(cur_wait_rows, cur_window)
    base_w = _agg_waits(base_wait_rows, base_window)
    cur_default = 0.0 if any(v is not None for v in cur_w.values()) else None
    base_default = 0.0 if any(v is not None for v in base_w.values()) else None
    w_deltas: List[WaitDelta] = []
    for cls in sorted(cur_w.keys() | base_w.keys()):
        c_ms, b_ms = cur_w.get(cls, cur_default), base_w.get(cls, base_default)
        if c_ms is None or b_ms is None:
            continue
        w_deltas.append(WaitDelta(wait_class=cls, cur_ms=c_ms, base_ms=b_ms,
                                  delta_ms=c_ms - b_ms, ratio=(c_ms / b_ms) if b_ms > 0 else None))
    w_deltas.sort(key=lambda w: w.delta_ms, reverse=True)

    sql_deltas = tsql.analyze_sql_deltas(sql_compare_rows, (), ())
    cfg_diffs = tuple(dict(r) for r in config_diff_rows if isinstance(r, Mapping))
    evs = _build_compare_evidence(cur_db, base_db, delta_db, ratio_db, w_deltas, sql_deltas, cfg_diffs)
    return CompareReport(
        cur_window=cur_window, base_window=base_window, cur_db_time_ms=cur_db, base_db_time_ms=base_db,
        db_time_delta_ms=delta_db, db_time_ratio=ratio_db, wait_deltas=tuple(w_deltas[:6]),
        sql_deltas=sql_deltas, config_diffs=cfg_diffs, evidence=evs, skipped_items=tuple(skipped_items),
    )


def collect_compare(
    runner: Any,
    *,
    cur_begin: int,
    cur_end: int,
    base_begin: int,
    base_end: int,
    timeout_s: float = DEFAULT_COMPARE_TIMEOUT_S,
) -> CompareReport:
    """1 次并发执行时段对比所需的全部 6 条只读查询(单项超时降级)。"""
    jobs = {
        "cur_load": lambda: safe_run(runner, "env.wdr_load_series", {"begin_snap": cur_begin, "end_snap": cur_end}),
        "base_load": lambda: safe_run(runner, "env.wdr_load_series", {"begin_snap": base_begin, "end_snap": base_end}),
        "cur_wait": lambda: safe_run(runner, "diag.wdr_wait_series", {"begin_snap": cur_begin, "end_snap": cur_end}),
        "base_wait": lambda: safe_run(runner, "diag.wdr_wait_series", {"begin_snap": base_begin, "end_snap": base_end}),
        "sql_cmp": lambda: safe_run(runner, "diag.sql_baseline_compare", {
            "cur_b": cur_begin, "cur_e": cur_end, "base_b": base_begin, "base_e": base_end, "limit": 15,
        }),
        "cfg_diff": lambda: safe_run(runner, "change.config_diff", {"begin_snap": base_end, "end_snap": cur_end}),
    }
    out, _timed_out = io_util.run_daemon_tasks(
        jobs,
        max_workers=4,
        timeout_s=timeout_s,
        on_error=lambda k, exc: SafeResult(script=k, ok=False, error=str(exc)[:200]),
        on_timeout=lambda k, budget: SafeResult(script=k, ok=False, skipped_reason="单项超时(%.0fs)" % budget),
    )

    rows = lambda k: out[k].rows if out[k].ok else ()
    skipped = format_unavailable(list(out.values()))
    return compute_compare(
        cur_window=(cur_begin, cur_end),
        base_window=(base_begin, base_end),
        cur_load_rows=rows("cur_load"),
        base_load_rows=rows("base_load"),
        cur_wait_rows=rows("cur_wait"),
        base_wait_rows=rows("base_wait"),
        sql_compare_rows=rows("sql_cmp"),
        config_diff_rows=rows("cfg_diff"),
        skipped_items=skipped,
    )


def render_compare_markdown(report: CompareReport) -> str:
    """将时段对比渲染为精简 Markdown 概要(≤2 KB)。"""
    ratio_s = ("（%.2fx）" % report.db_time_ratio) if report.db_time_ratio is not None else ""
    lines = [
        "## 时段对比（故障快照 %d~%d vs 基线快照 %d~%d）"
        % (report.cur_window[0], report.cur_window[1], report.base_window[0], report.base_window[1]),
        (("- **数据库总耗时**：%.1fms vs %.1fms（%+.1fms%s）" % (report.cur_db_time_ms, report.base_db_time_ms,
           report.db_time_delta_ms, ratio_s)) if report.db_time_delta_ms is not None else "- 时间模型差值缺少可比的完整快照"),
    ]
    if report.wait_deltas:
        top_w = report.wait_deltas[:3]
        lines.append("- **等待类变化**：" + "；".join(
            "%s %+.1fms（%.1f→%.1f）" % (w.wait_class, w.delta_ms, w.base_ms, w.cur_ms) for w in top_w
        ))
    else:
        lines.append("- 两个窗口缺少可比较的等待计时")
    biz_sqls = [s for s in report.sql_deltas if not s.is_maintenance][:3]
    if biz_sqls:
        lines.append("- **Top SQL 变化拆解**：")
        for s in biz_sqls:
            lines.append("  - sql_id=%s：增量占比 %.1f%%，驱动=%s%s"
                         % (s.sql_id or "?", s.delta_share_pct, s.driver, "（计划跳变）" if s.plan_drifted else ""))
    if report.config_diffs:
        names = [str(r.get("param_name") or r.get("name") or r.get("param") or "?") for r in report.config_diffs[:5]]
        lines.append("- **快照间参数变更（%d 项）**：%s" % (len(report.config_diffs), "、".join(names)))
    else:
        lines.append("- **快照间参数变更**：本次未取得变更记录")
    if report.skipped_items:
        lines.append("- **单项降级**：%s" % "；".join(report.skipped_items[:2]))
    return "\n".join(lines).rstrip() + "\n"
