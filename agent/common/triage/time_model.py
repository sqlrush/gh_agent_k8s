"""时间模型解析、openGauss 5.0/7.0 兼容归并、发作形状识别与基线对比 —— 纯函数模块。

严格遵循实测约束:
  · openGauss 7.0 instance_time 含 26 行(含 SRT1_Q..SRT14_HARD_PARSE 细分项),绝不将 SRT* 重复累加进 DB_TIME;
  · 任一增量出现负值即显式标记 crosses_restart=True,绝不静默归零;
  · 等待事件排除 STATUS/NONE 空闲等待,与 waitevent.events / wdr.waits 保持同一口径。
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

_IGNORED_WAIT_CLASSES = frozenset({"STATUS", "NONE", ""})
_TOP_INSTANCE_STATS = frozenset({
    "DB_TIME", "CPU_TIME", "EXECUTION_TIME", "DATA_IO_TIME", "NET_SEND_TIME",
    "PLAN_TIME", "PARSE_TIME", "REWRITE_TIME", "PL_EXECUTION_TIME", "PL_COMPILATION_TIME",
})
_LOW_LOAD_DB_MS_PER_S = 20.0
_SIGNIFICANT_INCREASE_RATIO = 1.20


@dataclass(frozen=True)
class TimeModelSummary:
    """窗口或实时时间模型解析结果。"""
    db_time_ms: float = 0.0
    cpu_time_ms: float = 0.0
    io_time_ms: float = 0.0
    net_time_ms: float = 0.0
    lock_wait_ms: float = 0.0
    lwlock_wait_ms: float = 0.0
    wait_io_ms: float = 0.0
    dominant_wait_class: str = "OTHER"
    dominant_pct: float = 0.0
    top_events: Tuple[Dict[str, Any], ...] = ()
    onset_shape: str = "unknown"       # sudden | gradual | periodic | steady | unknown
    onset_ts: str = ""
    peak_to_baseline_ratio: float = 0.0
    baseline_db_ms_per_s: Optional[float] = None
    current_db_ms_per_s: Optional[float] = None
    db_normal_signal: bool = False
    crosses_restart: bool = False
    ignored_srt_rows: int = 0
    source_kind: str = "measured"      # measured(WDR快照实测) | derived(实时会话快照推导)
    realtime_active_sessions: int = 0
    realtime_waiting_sessions: int = 0
    realtime_max_wait_s: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "db_time_ms": self.db_time_ms,
            "cpu_time_ms": self.cpu_time_ms,
            "io_time_ms": self.io_time_ms,
            "net_time_ms": self.net_time_ms,
            "lock_wait_ms": self.lock_wait_ms,
            "lwlock_wait_ms": self.lwlock_wait_ms,
            "wait_io_ms": self.wait_io_ms,
            "dominant_wait_class": self.dominant_wait_class,
            "dominant_pct": self.dominant_pct,
            "top_events": list(self.top_events),
            "onset_shape": self.onset_shape,
            "onset_ts": self.onset_ts,
            "peak_to_baseline_ratio": self.peak_to_baseline_ratio,
            "baseline_db_ms_per_s": self.baseline_db_ms_per_s,
            "current_db_ms_per_s": self.current_db_ms_per_s,
            "db_normal_signal": self.db_normal_signal,
            "crosses_restart": self.crosses_restart,
            "ignored_srt_rows": self.ignored_srt_rows,
            "source_kind": self.source_kind,
            "realtime_active_sessions": self.realtime_active_sessions,
            "realtime_waiting_sessions": self.realtime_waiting_sessions,
            "realtime_max_wait_s": self.realtime_max_wait_s,
        }


def _num(val: Any) -> float:
    try:
        return float(str(val).strip())
    except (TypeError, ValueError):
        return 0.0


def _series_deltas(rows: Sequence[Mapping[str, Any]], value_key: str) -> Tuple[List[Tuple[str, float]], bool]:
    """将累计 WDR 序列转为相邻快照增量;遇到下降记 crosses_restart=True。"""
    pts: List[Tuple[str, float]] = []
    restarted = False
    prev_val: Optional[float] = None
    for row in rows:
        ts = str(row.get("end_ts") or row.get("start_ts") or "").strip()
        cur = _num(row.get(value_key))
        if prev_val is not None:
            delta = cur - prev_val
            if delta < 0:
                restarted = True
            else:
                pts.append((ts, delta))
        prev_val = cur
    return pts, restarted


def detect_onset_shape(points: Sequence[Tuple[str, float]]) -> Tuple[str, str, float]:
    """识别时间序列发作形状:(shape, onset_ts, peak_to_baseline_ratio)。"""
    clean = [(str(ts or ""), max(0.0, float(v))) for ts, v in points]
    if len(clean) < 3:
        return "unknown", "", 0.0
    vals = [v for _, v in clean]
    peak = max(vals)
    peak_idx = vals.index(peak)
    med = statistics.median(vals)
    # 用前段基线与全窗中位数的较小正值作基线,避免持续阶跃 [100,500,500,500,500] 抬高中位数误判 steady
    lead = vals[:max(1, len(vals) // 3)]
    lead_med = statistics.median(lead)
    pos_cands = [x for x in (med, lead_med) if x > 0]
    base = min(pos_cands) if pos_cands else (min(v for v in vals if v > 0) if any(v > 0 for v in vals) else 1.0)
    ratio = round(peak / base, 2) if base > 0 else 0.0
    if peak <= max(base * _SIGNIFICANT_INCREASE_RATIO, 1.0):
        return "steady", "", ratio

    # 检测周期性多峰(>=2 个高于阈值且中间存在明显回落谷值)
    high_thr = max(base * 1.8, peak * 0.65)
    low_thr = max(base * 1.3, peak * 0.45)
    peaks: List[int] = []
    in_peak = False
    for idx, v in enumerate(vals):
        if v >= high_thr and not in_peak:
            peaks.append(idx)
            in_peak = True
        elif v <= low_thr and in_peak:
            in_peak = False
    if len(peaks) >= 2:
        return "periodic", clean[peaks[0]][0], ratio

    # 识别突变(单步跃升 >= 2x 且起点原本低位)vs 渐变(连续多步爬升)
    if peak_idx > 0:
        prev = vals[peak_idx - 1]
        if prev <= peak * 0.45 and peak >= max(prev * 2.0, base * 1.8):
            return "sudden", clean[peak_idx][0], ratio

    rise_len = 0
    rise_start = peak_idx
    idx = peak_idx
    while idx > 0 and vals[idx] > vals[idx - 1] * 1.05:
        rise_len += 1
        rise_start = idx - 1
        idx -= 1
    if rise_len >= 2:
        return "gradual", clean[rise_start][0], ratio
    return "sudden", clean[peak_idx][0], ratio


def _parse_instance_time(rows: Sequence[Mapping[str, Any]]) -> Tuple[Dict[str, float], bool, int]:
    stats_ms: Dict[str, float] = {}
    restarted = False
    srt_ignored = 0
    for row in rows:
        name = str(row.get("stat_name") or row.get("snap_stat_name") or "").strip().upper()
        if not name:
            continue
        if name.startswith("SRT"):
            srt_ignored += 1
            continue
        if name not in _TOP_INSTANCE_STATS:
            continue
        raw_us = _num(row.get("delta_us") if "delta_us" in row else row.get("value"))
        if raw_us < 0:
            restarted = True
            continue
        stats_ms[name] = round(raw_us / 1000.0, 2)
    return stats_ms, restarted, srt_ignored


def _parse_wait_events(rows: Sequence[Mapping[str, Any]]) -> Tuple[Dict[str, float], Tuple[Dict[str, Any], ...], bool]:
    by_class: Dict[str, float] = {}
    events: List[Dict[str, Any]] = []
    restarted = False
    for row in rows:
        wc = str(row.get("wait_class") or row.get("wait_type") or "").strip().upper()
        if wc in _IGNORED_WAIT_CLASSES:
            continue
        raw_us = _num(row.get("wait_us") if "wait_us" in row else row.get("total_wait_us"))
        if raw_us < 0:
            restarted = True
            continue
        ms = round(raw_us / 1000.0, 2)
        by_class[wc] = round(by_class.get(wc, 0.0) + ms, 2)
        ev = str(row.get("event") or wc).strip()
        events.append({
            "wait_class": wc,
            "event": ev,
            "wait_ms": ms,
            "waits": int(_num(row.get("waits") if "waits" in row else row.get("wait_cnt"))),
        })
    events.sort(key=lambda e: (-e["wait_ms"], e["event"]))
    return by_class, tuple(events[:5]), restarted


def analyze_time_model(
    instance_time_rows: Sequence[Mapping[str, Any]] = (),
    wait_event_rows: Sequence[Mapping[str, Any]] = (),
    wdr_load_rows: Sequence[Mapping[str, Any]] = (),
    *,
    window_seconds: float = 0.0,
    baseline_db_ms_per_s: Optional[float] = None,
) -> TimeModelSummary:
    """综合 instance_time、wait_events 与 WDR 序列输出时间模型摘要与发作形状。"""
    stats_ms, rst_it, srt_ignored = _parse_instance_time(instance_time_rows)
    waits_ms, top_events, rst_ev = _parse_wait_events(wait_event_rows)

    onset_shape, onset_ts, peak_ratio = "unknown", "", 0.0
    rst_wdr = False
    if wdr_load_rows:
        pts, rst_wdr = _series_deltas(wdr_load_rows, "db_time")
        onset_shape, onset_ts, peak_ratio = detect_onset_shape(pts)

    db_ms = stats_ms.get("DB_TIME", 0.0)
    cpu_ms = stats_ms.get("CPU_TIME", 0.0)
    io_ms = stats_ms.get("DATA_IO_TIME", 0.0)
    net_ms = stats_ms.get("NET_SEND_TIME", 0.0)
    lock_ms = waits_ms.get("LOCK_EVENT", 0.0)
    lwlock_ms = waits_ms.get("LWLOCK_EVENT", 0.0)
    wait_io_ms = waits_ms.get("IO_EVENT", 0.0)

    buckets = {
        "LOCK_EVENT": lock_ms,
        "LWLOCK_EVENT": lwlock_ms,
        "IO_EVENT": max(io_ms, wait_io_ms),
        "CPU": cpu_ms,
        "NETWORK": net_ms,
    }
    denom = max(db_ms, sum(buckets.values()), 1.0)
    dom_class, dom_val = max(buckets.items(), key=lambda kv: kv[1])
    if dom_val <= 0:
        dom_class, dom_pct = "OTHER", 0.0
    else:
        dom_pct = round(min(100.0, (dom_val / denom) * 100.0), 1)

    cur_rate: Optional[float] = None
    if window_seconds > 0 and db_ms >= 0:
        cur_rate = round(db_ms / window_seconds, 2)

    db_normal = False
    if cur_rate is not None:
        if cur_rate < _LOW_LOAD_DB_MS_PER_S and lock_ms < 1000.0:
            db_normal = True
        elif baseline_db_ms_per_s and baseline_db_ms_per_s > 0 and cur_rate < baseline_db_ms_per_s * _SIGNIFICANT_INCREASE_RATIO and lock_ms < 1000.0:
            db_normal = True
    elif onset_shape == "steady" and dom_val <= 0:
        db_normal = True

    return TimeModelSummary(
        db_time_ms=db_ms,
        cpu_time_ms=cpu_ms,
        io_time_ms=io_ms,
        net_time_ms=net_ms,
        lock_wait_ms=lock_ms,
        lwlock_wait_ms=lwlock_ms,
        wait_io_ms=wait_io_ms,
        dominant_wait_class=dom_class,
        dominant_pct=dom_pct,
        top_events=top_events,
        onset_shape=onset_shape,
        onset_ts=onset_ts,
        peak_to_baseline_ratio=peak_ratio,
        baseline_db_ms_per_s=baseline_db_ms_per_s,
        current_db_ms_per_s=cur_rate,
        db_normal_signal=db_normal,
        crosses_restart=(rst_it or rst_ev or rst_wdr),
        ignored_srt_rows=srt_ignored,
    )


def derive_realtime_time_model(
    tm: TimeModelSummary,
    *,
    lock_edge_count: int = 0,
    root_count: int = 0,
    total_waiters: int = 0,
    has_cycle: bool = False,
    root_xact_age_s: float = 0.0,
    active_sessions: int = 0,
    waiter_sum_wait_s: float = 0.0,
    waiter_max_wait_s: float = 0.0,
) -> TimeModelSummary:
    """无 WDR 快照增量时,仅依据此刻实测的活跃/等锁会话数与等待者实测等待时长推导实时时间模型。

    严格不编造常量占比或用「根事务时长 × 等待数」冒充实测 DB_TIME:
      · 等待占比由「等锁会话数 / 活跃会话数」实测相除得到(无活跃计数时以等锁数作分母);
      · 锁等耗时仅汇总等待者实测 wait_s(无 wait_s 则记 0.0,不借根事务时长虚构);
      · 显式标注 source_kind='derived',区隔于 WDR 快照实测('measured')。
    """
    if tm.db_time_ms > 0 or tm.dominant_pct > 0:
        return tm
    if lock_edge_count <= 0 or (root_count <= 0 and not has_cycle):
        return tm

    waiters = max(1, int(total_waiters or lock_edge_count))
    active = max(waiters, int(active_sessions or 0))
    single_clear_chain = (root_count == 1 and not has_cycle)
    # 多根或死锁环时不能按单根占比触发早停,由调用方结合 root_count/has_cycle 判定
    dom_pct = round(min(100.0, (waiters / float(active)) * 100.0), 1)
    sum_wait_s = max(0.0, float(waiter_sum_wait_s or 0.0))
    max_wait_s = max(0.0, float(waiter_max_wait_s or 0.0))
    lock_ms = round(sum_wait_s * 1000.0, 2) if sum_wait_s > 0 else round(max_wait_s * 1000.0, 2)
    event_name = "Lock/realtime_blocking_chain" if single_clear_chain else "Lock/realtime_multi_or_cycle"
    return TimeModelSummary(
        db_time_ms=0.0,
        cpu_time_ms=tm.cpu_time_ms,
        io_time_ms=tm.io_time_ms,
        net_time_ms=tm.net_time_ms,
        lock_wait_ms=lock_ms,
        lwlock_wait_ms=tm.lwlock_wait_ms,
        wait_io_ms=tm.wait_io_ms,
        dominant_wait_class="LOCK_EVENT",
        dominant_pct=dom_pct,
        top_events=({"wait_class": "LOCK_EVENT", "event": event_name, "wait_ms": lock_ms, "waits": waiters},),
        onset_shape="sudden",
        onset_ts=tm.onset_ts,
        peak_to_baseline_ratio=tm.peak_to_baseline_ratio,
        baseline_db_ms_per_s=tm.baseline_db_ms_per_s,
        current_db_ms_per_s=tm.current_db_ms_per_s,
        db_normal_signal=False,
        crosses_restart=tm.crosses_restart,
        ignored_srt_rows=tm.ignored_srt_rows,
        source_kind="derived",
        realtime_active_sessions=active,
        realtime_waiting_sessions=waiters,
        realtime_max_wait_s=round(max_wait_s, 1),
    )
