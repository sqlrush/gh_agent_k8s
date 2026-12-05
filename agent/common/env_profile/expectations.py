"""由环境档案确定性推导行为预期(BehaviorExpectation):纯计算、零数据库调用。

覆盖五类核心推导:
  1. 表级 autovacuum 触发死元组数(结合全局 GUC 与单表 reloptions);
  2. 排序/哈希落盘阈值(work_mem 归一化到 MB);
  3. 连接打满/排队阈值(max_connections 与线程池开关);
  4. 锁等待与空闲事务超时行为解读;
  5. 前缀 LIKE 普通 B-Tree 索引可用性(依据 lc_collate 是否为 C/POSIX)与可答/不可答边界。
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

from .schema import (
    AutovacuumExpectation,
    BehaviorExpectation,
    ConfigLayer,
    MonitorLayer,
    ParamLayer,
    VersionLayer,
)

_MEM_RE = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*(8kb|kb|mb|gb|tb|b)?\s*$", re.I)
_TIME_RE = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*(ms|s|min|h|d)?\s*$", re.I)


def parse_reloptions(raw: str) -> Dict[str, str]:
    """解析 pg_class.reloptions 的逗号分隔键值串(如 autovacuum_vacuum_threshold=50000)。"""
    out: Dict[str, str] = {}
    for token in str(raw or "").split(","):
        item = token.strip().strip("{}").strip()
        if "=" not in item:
            continue
        k, v = item.split("=", 1)
        key = k.strip().lower()
        val = v.strip().strip("\"'")
        if key:
            out[key] = val
    return out


def parse_memory_mb(raw: str, default_unit: str = "kB") -> Optional[float]:
    """把内存参数字符串归一化为 MB。支持 64MB / 65536kB / 8kB 块 / 纯数字。"""
    text = str(raw or "").strip()
    if not text:
        return None
    m = _MEM_RE.match(text)
    if not m:
        return None
    val = float(m.group(1))
    unit = (m.group(2) or default_unit or "kB").lower()
    factors = {
        "b": 1.0 / (1024.0 * 1024.0),
        "kb": 1.0 / 1024.0,
        "8kb": 8.0 / 1024.0,
        "mb": 1.0,
        "gb": 1024.0,
        "tb": 1024.0 * 1024.0,
    }
    factor = factors.get(unit)
    if factor is None:
        return None
    return round(val * factor, 2)


def parse_timeout_sec(raw: str, default_unit: str = "ms") -> Optional[float]:
    """把超时参数归一化为秒;0 表示关闭超时限制。"""
    text = str(raw or "").strip()
    if not text:
        return None
    m = _TIME_RE.match(text)
    if not m:
        return None
    val = float(m.group(1))
    unit = (m.group(2) or default_unit or "ms").lower()
    factors = {"ms": 0.001, "s": 1.0, "min": 60.0, "h": 3600.0, "d": 86400.0}
    factor = factors.get(unit)
    return round(val * factor, 3) if factor is not None else None


def _as_bool_opt(raw: str, default: bool) -> bool:
    s = str(raw or "").strip().lower()
    if s in ("on", "true", "t", "1", "yes"):
        return True
    if s in ("off", "false", "f", "0", "no"):
        return False
    return default


def _as_int_opt(raw: str, default: int) -> int:
    try:
        return int(float(str(raw).strip()))
    except (TypeError, ValueError):
        return default


def _as_float_opt(raw: str, default: float) -> float:
    try:
        return float(str(raw).strip())
    except (TypeError, ValueError):
        return default


def _resolve_table_autovac(tbl: Dict[str, object], params: ParamLayer, global_enabled: bool,
                           global_thresh: int, global_scale: float) -> Optional[AutovacuumExpectation]:
    schema = str(tbl.get("schema") or tbl.get("schema_name") or "").strip()
    name = str(tbl.get("table") or tbl.get("table_name") or "").strip()
    if not name:
        return None
    fq = "%s.%s" % (schema, name) if schema else name
    raw_rows = tbl["est_rows"] if "est_rows" in tbl else tbl.get("n_live_tup", 0)
    rel_rows = max(0, _as_int_opt(str(raw_rows), 0))
    opts = parse_reloptions(str(tbl.get("reloptions") or ""))
    if opts.get("storage_type", "").lower() == "ustore":
        return AutovacuumExpectation(table=fq, live_tup=rel_rows, threshold=0, scale=0.0,
                                     trigger_dead_tup=0, source="ustore_skip", enabled=False)
    raw_t, raw_s = opts.get("autovacuum_vacuum_threshold", ""), opts.get("autovacuum_vacuum_scale_factor", "")
    t_val = _as_int_opt(raw_t, -1) if raw_t else -1
    s_val = _as_float_opt(raw_s, -1.0) if raw_s else -1.0
    t_known = (t_val >= 0) or bool(params.get("autovacuum_vacuum_threshold"))
    s_known = (s_val >= 0.0) or bool(params.get("autovacuum_vacuum_scale_factor"))
    tbl_enabled = _as_bool_opt(opts.get("autovacuum_enabled", ""), global_enabled)
    enabled = bool(global_enabled and tbl_enabled)
    if "autovacuum_enabled" in opts and not tbl_enabled:
        return AutovacuumExpectation(table=fq, live_tup=rel_rows, threshold=0, scale=0.0,
                                     trigger_dead_tup=0, source="table_reloptions", enabled=False)
    if not (t_known and s_known):
        return AutovacuumExpectation(table=fq, live_tup=rel_rows, threshold=0, scale=0.0,
                                     trigger_dead_tup=0, source="unavailable", enabled=enabled)
    thresh = global_thresh if t_val < 0 else t_val
    scale = global_scale if s_val < 0.0 else s_val
    has_override = ("autovacuum_enabled" in opts) or (t_val >= 0) or (s_val >= 0.0)
    return AutovacuumExpectation(
        table=fq, live_tup=rel_rows, threshold=thresh, scale=scale,
        trigger_dead_tup=int(thresh + scale * rel_rows),
        source="table_reloptions" if has_override else "global_guc", enabled=enabled,
    )


def _derive_autovacuum(params: ParamLayer, config: ConfigLayer) -> Tuple[AutovacuumExpectation, ...]:
    has_guc = bool(params.groups.get("autovacuum")) or any(
        params.get(k) for k in ("autovacuum", "autovacuum_vacuum_threshold", "autovacuum_vacuum_scale_factor")
    )
    if not has_guc:
        return tuple(
            AutovacuumExpectation(
                table=("%s.%s" % (str(t.get("schema") or t.get("schema_name") or "").strip(),
                                  str(t.get("table") or t.get("table_name") or "").strip())).strip("."),
                live_tup=max(0, _as_int_opt(t.get("est_rows", t.get("n_live_tup", 0)), 0)),
                threshold=0, scale=0.0, trigger_dead_tup=0, source="unavailable", enabled=False,
            )
            for t in config.top_tables if str(t.get("table") or t.get("table_name") or "").strip()
        )
    global_enabled = _as_bool_opt(params.get("autovacuum", "on"), True)
    if str(params.get("autovacuum_mode", "") or "").strip().lower() in ("analyze", "none"):
        global_enabled = False
    if params.get("track_counts") and not _as_bool_opt(params.get("track_counts"), True):
        global_enabled = False
    global_thresh = _as_int_opt(params.get("autovacuum_vacuum_threshold", "50"), 50)
    global_scale = _as_float_opt(params.get("autovacuum_vacuum_scale_factor", "0.2"), 0.2)
    return tuple(
        exp for tbl in config.top_tables
        if (exp := _resolve_table_autovac(tbl, params, global_enabled, global_thresh, global_scale)) is not None
    )


def _derive_lock_wait_behavior(params: ParamLayer) -> str:
    lock_s = parse_timeout_sec(params.get("lockwait_timeout"), "ms")
    upd_s = parse_timeout_sec(params.get("update_lockwait_timeout"), "ms")
    idle_s = parse_timeout_sec(params.get("idle_in_transaction_session_timeout"), "ms")
    sess_s = parse_timeout_sec(params.get("session_timeout"), "s")
    stmt_s = parse_timeout_sec(params.get("statement_timeout"), "ms")
    parts: List[str] = []
    if lock_s is not None:
        parts.append(f"锁等待上限 {lock_s:.15g}s" if lock_s > 0 else "无锁等待超时")
    if upd_s is not None and upd_s != lock_s:
        parts.append(f"行更新等锁 {upd_s:.15g}s" if upd_s > 0 else "无行更新等锁超时")
    if idle_s is not None:
        if idle_s <= 0:
            if sess_s is not None and sess_s > 0:
                parts.append(f"无空闲事务超时，但 session_timeout={sess_s:.15g}s 会主动断开空闲会话（含持锁空闲事务）")
            else:
                parts.append("空闲事务超时已关闭，仅按这项设置，持锁空闲事务不会自动断开")
        else:
            parts.append(f"空闲事务 {idle_s:.15g}s 自动断开")
    elif sess_s is not None and sess_s > 0:
        parts.append(f"空闲会话 {sess_s:.15g}s 自动断开(session_timeout)")
    if stmt_s is not None and stmt_s > 0:
        parts.append(f"单句超时 {stmt_s:.15g}s")
    return "、".join(parts)


def _derive_like_btree(version: VersionLayer, params: ParamLayer) -> Tuple[Optional[bool], str]:
    # 优先目标业务库 datcollate,缺失时回退 config.settings 的 lc_collate
    # 双版实测:仅 C / POSIX 支持前缀 LIKE 普通 B-Tree 索引,C.utf8/C.UTF-8 均走 Seq Scan
    collate = str(version.db_collate or params.get("lc_collate") or "").strip()
    if not collate:
        return None, ""
    upper = collate.upper()
    if upper in ("C", "POSIX"):
        return True, collate
    return False, collate


def _derive_conn_threshold(params: ParamLayer) -> Optional[int]:
    raw_max = params.get("max_connections")
    max_conn = _as_int_opt(raw_max, 0) if raw_max else 0
    if max_conn <= 0:
        return None
    if _as_bool_opt(params.get("enable_thread_pool", ""), False):
        attr = str(params.get("thread_pool_attr") or "").strip()
        m = re.match(r"^\s*(\d+)", attr)
        if m and int(m.group(1)) > 0:
            return int(m.group(1))
        return max_conn
    reserved = max(0, _as_int_opt(params.get("sysadmin_reserved_connections", "0"), 0))
    return max(1, max_conn - reserved) if reserved < max_conn else max_conn


def _derive_capabilities_boundary(
    version: VersionLayer,
    params: ParamLayer,
    config: ConfigLayer,
    monitor: MonitorLayer,
) -> Tuple[Tuple[str, ...], Tuple[str, ...]]:
    can: List[str] = ["realtime_lock", "realtime_sessions"]
    cannot: List[str] = ["disk_free_capacity", "os_iops_detail"]
    wdr_snaps = _as_int_opt(monitor.wdr.get("total_snaps", 0), 0)
    wdr_unknown = str(monitor.wdr.get("status") or "") == "unknown"
    wdr_on = _as_bool_opt(params.get("enable_wdr_snapshot", ""), bool(monitor.wdr.get("enabled")))
    if wdr_on and wdr_snaps >= 2:
        can.append("wdr_window_compare")
    elif not wdr_unknown:
        cannot.append("wdr_window_compare")
    stmt_rows = _as_int_opt(monitor.statement_history.get("rows", 0), 0)
    if version.role == "standby":
        cannot.append("statement_history_on_standby")
    elif stmt_rows > 0 or _as_bool_opt(params.get("enable_stmt_track", ""), False):
        can.append("plan_history")
    else:
        cannot.append("plan_history")
    asp_rows = _as_int_opt(monitor.gs_asp.get("rows", 0), 0)
    if asp_rows > 0 or _as_bool_opt(params.get("enable_asp", ""), False):
        can.append("lock_history_gs_asp")
    else:
        cannot.append("lock_history_gs_asp")
    if config.os_runtime:
        can.append("os_cpu_mem_runtime")
    else:
        cannot.append("os_cpu_mem_runtime")
    if version.capabilities.get("rel:pg_catalog.pg_object"):
        can.append("recent_ddl_tracking")
    return tuple(can), tuple(cannot)


def derive_expectations(
    version: VersionLayer,
    params: ParamLayer,
    config: ConfigLayer,
    monitor: MonitorLayer,
) -> BehaviorExpectation:
    """根据四层环境采集结果推导出可直接给诊断/健康检查复用的行为预期。"""
    triggers = _derive_autovacuum(params, config)
    work_mem_mb = parse_memory_mb(params.get("work_mem"), default_unit="kB")
    max_conn = _derive_conn_threshold(params)
    lock_beh = _derive_lock_wait_behavior(params)
    like_ok, lc_collate = _derive_like_btree(version, params)
    can_ans, cannot_ans = _derive_capabilities_boundary(version, params, config, monitor)
    return BehaviorExpectation(
        autovacuum_triggers=triggers,
        sort_spill_threshold_mb=work_mem_mb,
        conn_queue_threshold=max_conn,
        lock_wait_behavior=lock_beh,
        like_prefix_btree_usable=like_ok,
        lc_collate=lc_collate,
        can_answer=can_ans,
        cannot_answer=cannot_ans,
    )
