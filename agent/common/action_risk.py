"""处置风险确定性量化模块 —— 纯函数计算,零额外查询延迟。

覆盖三类高频处置动作:
  1. 终止会话(assess_terminate_session):基于 diag.xact_rollback_risk 输出量化回滚代价与锁释放影响;
  2. 表级 DDL/维护(assess_table_ddl):基于 diag.table_impact 输出量化锁级别、预计耗时、写放大与备机回放影响;
  3. 参数调整(assess_guc_change):基于参数生效上下文(session/sighup/postmaster)量化生效范围与重启风险。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Tuple

LEVEL_LOW, LEVEL_MEDIUM, LEVEL_HIGH = "低", "中", "高"

_MIB = 1024 * 1024
_GIB = 1024 * _MIB
_SYSTEM_USER_HINTS = ("rds", "repl", "omm", "sysadmin", "backup")

# 动作 → (锁级别说明, 阻塞特性, 基础风险权重: 0=低 1=中 2=高)
_DDL_LOCK_TABLE: Dict[str, Tuple[str, str, int]] = {
    "analyze": ("ShareUpdateExclusiveLock(4 级锁)", "不阻塞常规读写", 0),
    "vacuum": ("ShareUpdateExclusiveLock(4 级锁)", "不阻塞常规读写(尾部空页截断瞬时 8 级)", 0),
    "create_index_concurrently": ("ShareUpdateExclusiveLock(4 级锁)", "在线建索引不阻塞读写", 0),
    "create_index": ("ShareLock(5 级锁)", "阻塞表上全部 DML 写入", 1),
    "alter_table": ("AccessExclusiveLock(8 级锁)", "阻塞表上全部读写且可能形成锁队列放大", 2),
    "vacuum_full": ("AccessExclusiveLock(8 级锁)", "重写全表并阻塞全部读写", 2),
}


@dataclass(frozen=True)
class ActionRisk:
    """单条处置动作的量化风险卡片(与 StructuredJudgment.actions[].risk 对齐)。"""
    action_type: str
    level: str
    lock_level: str
    est_duration: str
    rollback_cost: str
    replication_impact: str
    peer_review_required: bool = False
    notes: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "action_type": self.action_type,
            "level": self.level,
            "lock_level": self.lock_level,
            "est_duration": self.est_duration,
            "rollback_cost": self.rollback_cost,
            "replication_impact": self.replication_impact,
            "peer_review_required": self.peer_review_required,
            "notes": list(self.notes),
        }


def _int(row: Mapping[str, Any], *keys: str, default: int = 0) -> int:
    for k in keys:
        if k in row and row[k] not in (None, ""):
            try:
                return int(float(str(row[k]).strip()))
            except (TypeError, ValueError):
                continue
    return default


def _fmt_bytes(n: int) -> str:
    if n >= _GIB:
        return "%.2f GB" % (n / _GIB)
    if n >= _MIB:
        return "%.1f MB" % (n / _MIB)
    return "%d KB" % max(1, n // 1024)


def _fmt_duration_sec(sec: int) -> str:
    if sec < 60:
        return "%d 秒" % sec
    if sec < 3600:
        return "%.1f 分钟" % (sec / 60.0)
    return "%.1f 小时" % (sec / 3600.0)


def _float(row: Mapping[str, Any], *keys: str, default: float = 0.0) -> float:
    for k in keys:
        if k in row and row[k] not in (None, ""):
            try:
                return float(str(row[k]).strip())
            except (TypeError, ValueError):
                continue
    return default


def assess_terminate_session(row: Mapping[str, Any], *, is_system_session: bool = False) -> ActionRisk:
    """量化终止指定会话的回滚代价与阻塞解除影响(输入对齐 diag.xact_rollback_risk)。"""
    xact_sec = _int(row, "xact_sec", "xact_age_s")
    write_locks = _int(row, "write_locks")
    held_locks = _int(row, "held_locks")
    waiters = _int(row, "direct_waiters", "waiters")
    if "used_mem_mb" in row and row["used_mem_mb"] not in (None, ""):
        mem_mb = _float(row, "used_mem_mb")
    elif "used_mem_kb" in row and row["used_mem_kb"] not in (None, ""):
        mem_mb = _float(row, "used_mem_kb") / 1024.0
    else:
        mem_mb = 0.0
    state = str(row.get("state") or "").strip().lower()
    usename = str(row.get("usename") or "").strip().lower()
    app_name = str(row.get("app_name") or "").strip()

    sys_sess = is_system_session or any(h in usename for h in _SYSTEM_USER_HINTS)
    notes: List[str] = []
    if waiters > 0:
        notes.append("终止后将解除 %d 个直接等待会话的阻塞" % waiters)
    if state == "idle in transaction":
        notes.append("会话当前处于 idle in transaction，需同步排查应用侧连接池/外部调用")
    if app_name:
        notes.append("关联应用=%s" % app_name)

    if sys_sess:
        level = LEVEL_HIGH
        est = "不可预期"
        rollback = "目标为系统/复制相关会话(%s)，直接终止可能导致备份或主备复制中断" % (usename or "system")
        repl = "高：可能影响复制或运维任务"
    elif write_locks >= 50 or xact_sec >= 1800 or mem_mb >= 1024.0:
        level = LEVEL_HIGH
        est = "数十秒至数分钟(视已修改数据量)"
        rollback = (
            "事务持续 %s、持有 %d 个写锁、内存 %.1f MB；强制终止会触发较大规模事务回滚，需应用侧确认"
            % (_fmt_duration_sec(xact_sec), write_locks, mem_mb)
        )
        repl = "中：大规模回滚可能短暂增加备机 WAL 回放延迟"
    elif write_locks > 0 or xact_sec >= 300:
        level = LEVEL_MEDIUM
        est = "5–30 秒"
        rollback = (
            "事务持续 %s、持有 %d 个写锁(总持锁 %d)；未提交修改将回滚，需业务确认"
            % (_fmt_duration_sec(xact_sec), write_locks, held_locks)
        )
        repl = "低：少量回滚 WAL"
    else:
        level = LEVEL_LOW
        est = "<5 秒"
        rollback = "未检测到写锁且事务时长 %s，回滚代价低(仍需业务确认)" % _fmt_duration_sec(xact_sec)
        repl = "无明显影响"

    return ActionRisk(
        action_type="terminate_session",
        level=level,
        lock_level="释放目标会话已持有的 %d 个锁" % held_locks,
        est_duration=est,
        rollback_cost=rollback,
        replication_impact=repl,
        peer_review_required=(level == LEVEL_HIGH),
        notes=tuple(notes),
    )


def _ddl_duration_by_size(action: str, total_bytes: int) -> str:
    if action == "analyze":
        return "<5 秒" if total_bytes < 5 * _GIB else "5–30 秒"
    if total_bytes < 100 * _MIB:
        return "<10 秒"
    if total_bytes < _GIB:
        return "10 秒–2 分钟"
    if total_bytes < 10 * _GIB:
        return "2–15 分钟"
    return ">15 分钟(建议变更窗口执行)"


def assess_table_ddl(action: str, row: Mapping[str, Any], *, has_standby: bool = False) -> ActionRisk:
    """量化建索引/ANALYZE/VACUUM/ALTER 的锁级别、耗时与 WAL 复制放大(对齐 diag.table_impact)。"""
    act = str(action or "").strip().lower()
    lock_desc, lock_note, base_rank = _DDL_LOCK_TABLE.get(
        act, ("未知锁级别", "需人工确认该 DDL 锁级别", 1),
    )
    total_bytes = _int(row, "total_bytes", "heap_bytes")
    idx_cnt = _int(row, "index_cnt")
    fk_in = _int(row, "fk_in_cnt")
    fk_out = _int(row, "fk_out_cnt")
    table_name = str(row.get("table_name") or "").strip()

    rank = base_rank
    if act in ("vacuum_full", "alter_table") and total_bytes >= 50 * _MIB:
        rank = 2
    elif act == "create_index" and total_bytes >= 500 * _MIB:
        rank = 2
    elif act in ("create_index_concurrently", "vacuum") and total_bytes >= 10 * _GIB:
        rank = max(rank, 1)

    level = (LEVEL_LOW, LEVEL_MEDIUM, LEVEL_HIGH)[min(rank, 2)]
    est = _ddl_duration_by_size(act, total_bytes)
    notes: List[str] = [lock_note]
    if table_name:
        notes.append("表=%s(体积 %s, 现有索引 %d 个)" % (table_name, _fmt_bytes(total_bytes), idx_cnt))
    if fk_in + fk_out > 0:
        notes.append("外键关联:入向 %d / 出向 %d(DDL 锁可能波及关联表)" % (fk_in, fk_out))
    if act == "create_index" and total_bytes >= 100 * _MIB:
        notes.append("优先评估改为 CREATE INDEX CONCURRENTLY 以避免 5 级锁阻塞写入")

    wal_heavy = act in ("vacuum_full", "create_index", "create_index_concurrently", "vacuum") and total_bytes >= 500 * _MIB
    if wal_heavy and has_standby:
        repl = "中高：大表(%s)操作会产生大量 WAL，可能引起主备回放延迟" % _fmt_bytes(total_bytes)
    elif wal_heavy:
        repl = "中：大表操作会产生较多 WAL，注意磁盘与归档空间"
    else:
        repl = "低"

    rollback = (
        "可取消(CREATE INDEX CONCURRENTLY 中断后需清理 INVALID 索引)"
        if act == "create_index_concurrently"
        else ("表级重写中断或回滚代价高，须安排变更窗口" if act == "vacuum_full" else "执行完毕前可取消，注意设置 lockwait_timeout")
    )
    return ActionRisk(
        action_type=act,
        level=level,
        lock_level=lock_desc,
        est_duration=est,
        rollback_cost=rollback,
        replication_impact=repl,
        peer_review_required=(level == LEVEL_HIGH),
        notes=tuple(notes),
    )


def assess_guc_change(param_name: str, *, context: str = "sighup", scope: str = "global") -> ActionRisk:
    """量化参数调整风险(session 级 / sighup 热加载 / postmaster 需重启)。"""
    ctx = str(context or "sighup").strip().lower()
    sc = str(scope or "global").strip().lower()
    if sc == "session":
        return ActionRisk(
            action_type="guc_change",
            level=LEVEL_LOW,
            lock_level="无锁",
            est_duration="即时生效",
            rollback_cost="仅影响当前会话，断开或 RESET %s 即恢复" % param_name,
            replication_impact="无",
            peer_review_required=False,
        )
    if ctx == "postmaster":
        return ActionRisk(
            action_type="guc_change",
            level=LEVEL_HIGH,
            lock_level="需重启数据库实例",
            est_duration="变更窗口重启耗时(数分钟)",
            rollback_cost="需记录原值并在变更窗口二次重启回退",
            replication_impact="高：重启期间主备切换或短时不可用",
            peer_review_required=True,
            notes=("参数 %s 为 postmaster 级，严禁业务时段直接调整" % param_name,),
        )
    return ActionRisk(
        action_type="guc_change",
        level=LEVEL_MEDIUM,
        lock_level="无表锁(全局参数重载)",
        est_duration="<5 秒(gs_guc reload)",
        rollback_cost="保留变更前取值，异常时执行 reload 回退",
        replication_impact="低：需确认主备参数一致性",
        peer_review_required=False,
        notes=("参数 %s 全局生效，优先验证会话级或表级方案" % param_name,),
    )


def requires_peer_review(priority: str, risk: ActionRisk) -> bool:
    """P0 且高风险动作必须触发同行复核/人工审批闸门。"""
    return risk.peer_review_required or (str(priority or "").strip().upper() == "P0" and risk.level == LEVEL_HIGH)
