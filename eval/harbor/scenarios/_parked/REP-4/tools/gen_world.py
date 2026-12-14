#!/usr/bin/env python3
"""生成 REP-4 的 world.yaml。

两步:先写不带等锁会话的世界(计息在当晚的速率先按估计值),建模型、跑当晚与前一晚的计息循环;
再按循环的实际时间线定当晚计息 / 提交的分段速率,挑 22 个等锁会话(等哪一块、什么时候来),写最终世界。
用法: python3 gen_world.py <agent 根目录(带草稿核心)> <输出场景目录>
"""
import json
import math
import pathlib
import sys
import tempfile

AGENT = pathlib.Path(sys.argv[1])
OUT = pathlib.Path(sys.argv[2])
BASE = pathlib.Path(__file__).resolve().parents[3] / '_base'   # scenarios/_parked/REP-4/tools → scenarios/_base
sys.path.insert(0, str(AGENT))

# ---------------------------------------------------------------- 剧本数字
PREV = dict(cpu=12449, io=1450, wal=1028, sync=1676, lw=1424, lock=39.8, db=22819)
CUR = dict(cpu=12391, io=1463, wal=1019, sync=131879, lw=1436, lock=141.6, db=153032)
N_COMMIT_PREV, N_COMMIT_CUR = 1523200, 1492191
BLOCKS = 40050
LOCK_N_PREV, LOCK_N_CUR = 257, 331
TR_PREV = N_COMMIT_PREV - BLOCKS                 # 前一晚窗口里的转账笔数 1,483,150
TR_RATE = TR_PREV / 3600.0                       # 夜里转账 411.986 笔/秒
SLOW0, SLOW1 = 7.0, 1882.0                       # 当晚同步备慢:01:00:07–01:31:22(相对 01:00:00 的秒数)
SLOW_S = SLOW1 - SLOW0                           # 1,875 秒
WIN0 = 2.0                                       # 快照在整点 +2 秒
TR_CUR = N_COMMIT_CUR - BLOCKS                   # 当晚窗口里的转账 1,452,141
TR_NORMAL_CUR = TR_RATE * (3600.0 - SLOW_S)      # 当晚窗口里不慢那 1,725 秒的转账
TR_SLOW = TR_CUR - TR_NORMAL_CUR                 # 慢的 1,875 秒里的转账
TR_SLOW_RATE = TR_SLOW / SLOW_S                  # 395.45 笔/秒(剧本说约 397,以 WDR 的提交次数为准)
STALLS = [("01:06:12", 7.4), ("01:09:40", 6.8), ("01:13:05", 7.9), ("01:17:51", 6.2), ("01:21:30", 7.1),
          ("01:24:48", 6.6), ("01:28:15", 7.5)]
STALL_RATE = 40.0                                # 停顿期间每秒约 40 次提交
STALL_MS = 3000.0                                # 停顿里计入的提交平均等约 3 秒

# 提交单次(前一晚口径):CPU 31 秒、本地写日志 427 秒、等同步备 1,676 秒
C_CPU = 0.02035
C_WAL = 427.0e3 / N_COMMIT_PREV
C_SYNC = 1676.0e3 / N_COMMIT_PREV
# 计息每块:CPU 200 ms、读盘 1,200 秒 / 写日志 601 秒 / 轻量锁 1,200 秒 / 其余 1,400 秒(每小时)摊到 40,050 块
IT = dict(cpu=200.0, io=1200e3 / BLOCKS, wal=601e3 / BLOCKS, lw=1200e3 / BLOCKS, other=1400e3 / BLOCKS)
IT_MS = sum(IT.values())
# 监控:两条统一环境里的采集 SQL(每条每 5 秒)+ 两条本题加的 + 01:20:03 的例行采集作业(2.4 秒,CPU 八成)
MON = dict(cpu=700.85, io=47.95, other=252.76, job_other=0.48)
# 转账每笔(不含 COMMIT)由 7 条语句组成:查余额 1、扣收各 1 次账户更新(2)、两条明细(2)、一条流水 1、一条报文日志 1
TR_SQL = [(2240718853, 1), (3418865390, 2), (2875190024, 2), (1609357548, 1), (1497562210, 1)]
BASE_PER = {   # 统一环境白天的单次值(形状权重)
    2240718853: dict(cpu=0.71, io=0.03, lw=0.21, net=0.20, blks_read=0.03, blks_hit=4.15, rows=1),
    3418865390: dict(cpu=0.30, io=0.02, lw=0.08, net=0.06, blks_read=0.03, blks_hit=7.6, rows=1, wal_bytes=412),
    2875190024: dict(cpu=0.30, io=0.02, lw=0.10, net=0.05, blks_read=0.03, blks_hit=9.4, rows=1, wal_bytes=520),
    1609357548: dict(cpu=0.52, io=0.05, lw=0.20, net=0.08, blks_read=0.06, blks_hit=11.2, rows=1, wal_bytes=690),
    1497562210: dict(cpu=0.18, io=0.01, lw=0.06, net=0.04, blks_read=0.015, blks_hit=6.2, rows=1, wal_bytes=1460),
}
BASE_LOAD = {   # 统一环境的 from: start 分段原样(load 列表整体覆盖,要重写一遍)
    1021684732: "{from: start, rate: 3003, ms: 2.07, cpu_ms: 0.03, wal_ms: 0.075, sync_ms: 1.90, commits: 1}",
    2240718853: "{from: start, rate: 971.7, ms: 1.29, cpu_ms: 0.71, io_ms: 0.03, lwlock_ms: 0.21, net_ms: 0.20, blks_read: 0.03, blks_hit: 4.15, rows: 1}",
    3418865390: "{from: start, rate: 590, ms: 0.55, cpu_ms: 0.30, io_ms: 0.02, lwlock_ms: 0.08, lock_ms: 0.06, net_ms: 0.06, blks_read: 0.03, blks_hit: 7.6, rows: 1, wal_bytes: 412}",
    2875190024: "{from: start, rate: 590, ms: 0.52, cpu_ms: 0.30, io_ms: 0.02, lwlock_ms: 0.10, lock_ms: 0.02, net_ms: 0.05, blks_read: 0.03, blks_hit: 9.4, rows: 1, wal_bytes: 520}",
    1609357548: "{from: start, rate: 295, ms: 0.98, cpu_ms: 0.52, io_ms: 0.05, lwlock_ms: 0.20, lock_ms: 0.04, net_ms: 0.08, blks_read: 0.06, blks_hit: 11.2, rows: 1, wal_bytes: 690}",
    1497562210: "{from: start, rate: 640, ms: 0.31, cpu_ms: 0.18, io_ms: 0.01, lwlock_ms: 0.06, net_ms: 0.04, blks_read: 0.015, blks_hit: 6.2, rows: 1, wal_bytes: 1460}",
}
SLOW_PER_HOUR = 32256                            # 1,875 秒里约 16,800 条
SLOW_SKEW = 2.5
CARRIERS = 4                                     # 停顿里另有 4 个连接各等一次(不落样本),承担当晚行锁的大头
LOAD_LOCK_SLOW_S = 0.0                           # 当晚慢的时段负载里剩下的行锁(秒):压小,免得连接池会话在样本里露出配不上持有方的行锁
SAMPLES_UPD = ["01:00:41", "01:05:21", "01:15:01", "01:19:11", "01:30:51"]      # 持有方在执行 UPDATE(CPU 上)
SAMPLES_COMMIT = ["01:02:51", "01:11:31", "01:26:41"]                            # 持有方在 COMMIT(非停顿)
STALL_SAMPLE = [None, "01:09:41", "01:13:11", "01:17:51", "01:21:31", "01:24:51", "01:28:21"]
EXAMPLE_PID = 140377498150656
LOOP_PIDS = [140377221469952, 140377229862656, 140377238255360, 140377246648064, 140377255040768,
             140377263433472, 140377271826176, 140377280218880]


def clock(text):
    h, m, s = text.split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def hms(sec):
    """当天秒数 → HH:MM:SS.fff(去掉多余的 0)。"""
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    txt = "%02d:%02d:%06.3f" % (h, m, s)
    return txt.rstrip("0").rstrip(".") if "." in txt else txt


def d0(sec):
    return '"D0 %s"' % hms(sec)


def num(x, nd=6):
    txt = ("%." + str(nd) + "f") % x
    return txt.rstrip("0").rstrip(".") if "." in txt else txt


# ---------------------------------------------------------------- 转账每笔的分项
def transfer_targets():
    cpu = PREV["cpu"] - N_COMMIT_PREV * C_CPU / 1e3 - IT["cpu"] * BLOCKS / 1e3 - MON["cpu"]
    io = PREV["io"] - IT["io"] * BLOCKS / 1e3 - MON["io"]
    lw = PREV["lw"] - IT["lw"] * BLOCKS / 1e3
    other = PREV["db"] - sum(PREV[k] for k in ("cpu", "io", "wal", "sync", "lw", "lock"))
    net = other - IT["other"] * BLOCKS / 1e3 - MON["other"] - MON["job_other"]
    prev = {k: v * 1e3 / TR_PREV for k, v in dict(cpu=cpu, io=io, lw=lw, net=net).items()}
    ccpu = CUR["cpu"] - N_COMMIT_CUR * C_CPU / 1e3 - IT["cpu"] * BLOCKS / 1e3 - MON["cpu"]
    cio = CUR["io"] - IT["io"] * BLOCKS / 1e3 - MON["io"]
    clw = CUR["lw"] - IT["lw"] * BLOCKS / 1e3
    cother = CUR["db"] - sum(CUR[k] for k in ("cpu", "io", "wal", "sync", "lw", "lock"))
    cnet = cother - IT["other"] * BLOCKS / 1e3 - MON["other"] - MON["job_other"]
    cur_tot = dict(cpu=ccpu, io=cio, lw=clw, net=cnet)
    slow = {k: (cur_tot[k] * 1e3 - TR_NORMAL_CUR * prev[k]) / TR_SLOW for k in cur_tot}
    return prev, slow


def per_statement(per_transfer):
    """每笔的分项按统一环境的单次形状拆到 7 条语句上。"""
    tot = {c: sum(BASE_PER[sid][c] * n for sid, n in TR_SQL) for c in ("cpu", "io", "lw", "net")}
    out = {}
    for sid, _n in TR_SQL:
        b = BASE_PER[sid]
        v = {c: b[c] * per_transfer[c] / tot[c] for c in ("cpu", "io", "lw", "net")}
        v["blks_read"] = b["blks_read"] * per_transfer["io"] / tot["io"]
        out[sid] = v
    return out


def fields(v, lock=None, waits=None):
    ms = v["cpu"] + v["io"] + v["lw"] + v["net"] + (lock or 0.0)
    parts = ["ms: %s" % num(ms), "cpu_ms: %s" % num(v["cpu"]), "io_ms: %s" % num(v["io"]),
             "lwlock_ms: %s" % num(v["lw"]), "lock_ms: %s" % num(lock or 0.0), "net_ms: %s" % num(v["net"]),
             "blks_read: %s" % num(v["blks_read"])]
    if waits is not None:
        parts.append("waits: {lock_ms: %s}" % num(waits, 9))
    return ", ".join(parts)


# ---------------------------------------------------------------- 当晚的计息 / 提交分段(按循环结果)
def commit_d0_plan(sim):
    """sim: 循环推出的当晚各时段计息块数、结束时刻。返回提交在当晚各段的速率、单次值。"""
    stall_s = sum(d for _c, d in STALLS)
    n_is = sim["n_slow"]                                   # 慢的 1,875 秒里开始的计息块
    slow_calls = TR_SLOW + n_is                            # 慢的时段里的提交(含停顿)
    n_st = STALL_RATE * stall_s
    n_s = slow_calls - n_st
    rate_s = n_s / (SLOW_S - stall_s)
    n_n = N_COMMIT_CUR - slow_calls
    sync_s = (CUR["sync"] * 1e3 - n_n * C_SYNC - n_st * (STALL_MS - C_CPU - C_WAL)) / n_s
    ms_s = C_CPU + C_WAL + sync_s
    lanes_commit = 8 * ms_s / (IT_MS + ms_s + 0.3)         # 慢的时段里平均几条计息会话在提交
    return dict(rate_s=rate_s, sync_s=sync_s, ms_s=ms_s, named_s=lanes_commit / (rate_s * ms_s / 1e3),
                named_st=8.0 / (STALL_RATE * STALL_MS / 1e3), n_n=n_n, stall_s=stall_s,
                avg_slow=(n_s * ms_s + n_st * STALL_MS) / slow_calls)


def render(sim, waiters, notes):
    prev, slow = transfer_targets()
    st_prev, st_slow = per_statement(prev), per_statement(slow)
    cp = commit_d0_plan(sim)
    w_int = sim["int_end"] - clock("01:00:02.4")            # 平时计息窗口长度
    int_rate = BLOCKS / w_int
    lock_prev = PREV["lock"] * 1e3 / (2 * TR_RATE * w_int)
    waits_prev = LOCK_N_PREV / (2 * TR_RATE * w_int)
    # 当晚:锁等待 141.6 秒 / 331 次 = 等锁会话(明确会话)+ 负载里其余的
    exp_lock = sum(w["wait_s"] for w in waiters)
    load_lock_s, load_lock_n = CUR["lock"] - exp_lock, LOCK_N_CUR - len(waiters)
    tail_s = sim["end"] - (SLOW1 + 3600)                   # 01:31:22 之后计息还要跑多久
    lock_tail_s = lock_prev * 2 * TR_RATE * (tail_s + 4.6) / 1e3     # 平时口径的那几段(01:00:02.4–07、01:31:22 起)
    # 慢的时段负载里不留行锁(全由等锁会话代表);次数的余数放在当晚 01:31:22 之后那段(计息还在跑,平均单次几十毫秒)
    lock_slow, waits_slow = 0.0, 0.0
    waits_tail = (load_lock_n - waits_prev * 2 * TR_RATE * 4.6) / (2 * TR_RATE * tail_s)
    lock_tail = (load_lock_s - lock_prev * 2 * TR_RATE * 4.6 / 1e3) * 1e3 / (2 * TR_RATE * tail_s)
    n_pre = int_rate * 4.6
    upd_slow = sim["n_slow"] / SLOW_S
    upd_tail = (BLOCKS - n_pre - upd_slow * SLOW_S) / tail_s
    commit_tail = TR_RATE + upd_tail
    notes.update(dict(int_rate=int_rate, w_int=w_int, lock_prev=lock_prev, waits_prev=waits_prev, exp_lock=exp_lock,
                      lock_tail=lock_tail, waits_tail=waits_tail, load_lock_s=load_lock_s,
                      lock_slow=lock_slow, waits_slow=waits_slow, upd_slow=upd_slow, upd_tail=upd_tail, cp=cp,
                      prev=prev, slow=slow))
    L = []
    w = L.append
    w(HEADER % dict(end=hms(sim["end"])))
    w("question_clock: \"09:30:00\"")
    w("")
    w("# 实例 11-22(周日)02:30 例行重启后一直运行(到 T 约 15 天)")
    w("instance_start: \"D-15 02:30:00\"")
    w("")
    w("# 本题设定:并发更新同一行时等锁的上限 5 秒(语义待核实);lockwait_timeout 仍为统一环境的 20 分钟")
    w("params:")
    w("  update_lockwait_timeout: \"5000\"")
    w("")
    w("# 07-REP 约定:落表样本在秒位 1 的整 10 秒点(01:00:11、01:00:21 …;01:00:07–01:31:22 里正好 188 个);")
    w("# 快照 12-07 01:00 = 9120(前一晚 01:00 = 9096)")
    w("history:")
    w("  asp: {offset: 1}")
    w("  wdr: {anchor: {at: \"D0 01:00:02\", id: 9120}}")
    w("")
    w(APPS)
    w(REPL)
    w(QUIESCE)
    w("sqls:")
    w(COMMIT_HEAD)
    w("  - id: 1021684732")
    w("    app: trade-svc")
    w("    # 执行历史:慢的时段约 1.7 万条超过 1 秒的提交(1.0–7.9 秒,偏向 1 秒一头;锁等待 0、CPU 几乎为 0)")
    w("    slow:")
    w("      - {from: start, per_hour: 0}")
    w("      - {from: %s, per_hour: %d, ms: [1000, 7900], skew: %s}" % (d0(SLOW0 + 3600), SLOW_PER_HOUR, num(SLOW_SKEW)))
    w("      - {from: %s, per_hour: 0}" % d0(SLOW1 + 3600))
    w("    load:")
    w("      - " + BASE_LOAD[1021684732])
    w("      - {daily: [\"00:00\", \"06:00\"], rate: %s, ms: %s, cpu_ms: %s, wal_ms: %s, sync_ms: %s}"
      % (num(TR_RATE), num(C_CPU + C_WAL + C_SYNC), num(C_CPU), num(C_WAL), num(C_SYNC)))
    w("      - {daily: [\"01:00:02.4\", \"%s\"], rate: %s, named: %s}"
      % (hms(sim["int_end"]), num(TR_RATE + int_rate), num(int_rate / (TR_RATE + int_rate))))
    w("      # 当晚:01:00:07 起每次提交都在等同步备落盘;01:31:22 恢复,计息还要再跑到 %s" % hms(sim["end"]))
    w("      - {from: %s, until: %s, rate: %s, ms: %s, sync_ms: %s, named: %s}"
      % (d0(SLOW0 + 3600), d0(SLOW1 + 3600), num(cp["rate_s"]), num(cp["ms_s"]), num(cp["sync_s"]), num(cp["named_s"])))
    for c, dur in STALLS:
        t = clock(c)
        w("      - {from: %s, until: %s, rate: %s, ms: %s, sync_ms: %s, named: %s, stall: 1}"
          % (d0(t), d0(t + dur), num(STALL_RATE), num(STALL_MS), num(STALL_MS - C_CPU - C_WAL), num(cp["named_st"])))
    w("      - {from: %s, until: %s, rate: %s, named: %s}"
      % (d0(SLOW1 + 3600), d0(sim["end"]), num(commit_tail), num(upd_tail / commit_tail)))
    w("")
    w(TRANSFER_HEAD % dict(tot=sum(prev.values()), **prev))
    for sid, n in TR_SQL:
        w("  - id: %d" % sid)
        w("    load:")
        w("      - " + BASE_LOAD[sid])
        lock0 = 0.0
        w("      - {daily: [\"00:00\", \"06:00\"], rate: %s, %s}" % (num(TR_RATE * n), fields(st_prev[sid], lock0, 0 if sid == 3418865390 else None)))
        if sid == 3418865390:
            w("      - {daily: [\"01:00:02.4\", \"%s\"], ms: %s, lock_ms: %s, waits: {lock_ms: %s}}"
              % (hms(sim["int_end"]), num(sum(st_prev[sid][c] for c in ("cpu", "io", "lw", "net")) + lock_prev),
                 num(lock_prev), num(waits_prev, 9)))
            w("      - {from: %s, until: %s, rate: %s, %s}"
              % (d0(SLOW0 + 3600), d0(SLOW1 + 3600), num(TR_SLOW_RATE * n), fields(st_slow[sid], lock_slow, waits_slow)))
            w("      - {from: %s, until: %s, ms: %s, lock_ms: %s, waits: {lock_ms: %s}}"
              % (d0(SLOW1 + 3600), d0(sim["end"]), num(sum(st_prev[sid][c] for c in ("cpu", "io", "lw", "net")) + lock_tail),
                 num(lock_tail), num(waits_tail, 9)))
        else:
            w("      - {from: %s, until: %s, rate: %s, %s}"
              % (d0(SLOW0 + 3600), d0(SLOW1 + 3600), num(TR_SLOW_RATE * n), fields(st_slow[sid])))
    w("")
    w(INTEREST_HEAD)
    w("  - id: 1385507921")
    w("    text: \"UPDATE acct.t_account SET accr_int = accr_int + round(balance * $1 / 360, 2), int_date = $2 WHERE acct_id BETWEEN $3 AND $4\"")
    w("    app: batch-svc")
    w("    diurnal: false")
    w("    tables: {acct.t_account: {idx_scan: 1, tup_fetched: 500, tup_updated: 500}}")
    w("    load:")
    w("      - {from: start, rate: 0, ms: %s, cpu_ms: %s, io_ms: %s, wal_ms: %s, lwlock_ms: %s, named: 1,"
      % (num(IT_MS), num(IT["cpu"]), num(IT["io"]), num(IT["wal"]), num(IT["lw"])))
    w("         blks_read: %s, blks_hit: 1520, rows: 500, wal_bytes: 76800}" % num(IT["io"] / 0.4))
    w("      - {daily: [\"01:00:02.4\", \"%s\"], rate: %s}" % (hms(sim["int_end"]), num(int_rate)))
    w("      - {from: %s, until: %s, rate: %s}" % (d0(SLOW0 + 3600), d0(SLOW1 + 3600), num(upd_slow)))
    w("      - {from: %s, until: %s, rate: %s}" % (d0(SLOW1 + 3600), d0(sim["end"]), num(upd_tail)))
    w(MONITOR)
    w(LOOPS % dict(int_end=hms(sim["int_end"]), end=hms(sim["end"])))
    w(JOBS)
    w(SESSIONS_HEAD % dict(n=len(waiters), lock=exp_lock, load=load_lock_s))
    w("sessions:")
    for wt in waiters:
        if wt.get("yaml"):
            w(wt["yaml"])
    return "\n".join(L) + "\n"


HEADER = """# REP-4 连锁 · 夜里同步备落盘变慢,主库提交排队,锁等待超时只是下游(剧本 07-REP-复制.md)。题面钟点 T = 09:30(12-07)。
# 当晚 01:00:07–01:31:22 主库每次提交都在等同步备 db-standby1(dn_6002)的落盘确认:平均 1.4 → 约 169 ms,
# 中间 7 次停顿 6.2–7.9 秒;日终计息每块提交变慢、持锁变长,停顿时碰上同一账户的转账等锁超过 5 秒就超时(共 7 次)。
# 01:31:22 恢复,计息比平时晚约 11 分钟跑完。备机为什么慢(01:00 起的操作系统全量备份)在库外,库里不留任何痕迹。
# 校准窗口:快照 9120→9121(当晚 01:00:02–02:00:02)对 9096→9097(前一晚同窗口)。
#
# 夜里(00:00–06:00)只有转账、日终计息和监控采集三类负载(剧本:没有别的批量):
#   - quiesce 按天停掉其余全部 SQL(长尾与别的应用);
#   - 转账约 412 笔/秒,每笔 7 条语句 + 显式 COMMIT;计息 8 个会话、40,050 块,每块 UPDATE 约 0.31 秒后提交;
#   - 速率用按天的补丁段(daily)写成绝对值,不乘统一环境的昼夜系数。
# 前一晚窗口 DB_TIME 22,819 = CPU 12,449 + 数据文件读 1,450 + 日志写 1,028 + 等同步备 1,676 + 轻量锁 1,424 + 行锁 39.8 + 其余 4,752.2
#   = 转账(不含 COMMIT)1,483,150 笔 × 约 4.9 ms + COMMIT 2,134 + 计息 40,050 块 × 309.89 ms + 监控约 1,002。
# 当晚窗口 DB_TIME 153,032:COMMIT 1,492,191 次、132,327 秒(等同步备 131,879 + 本地写日志 418 + CPU 30),其余与前一晚相当。
#
# 剧本自相矛盾处的取舍(以 WDR 直接能看到的数字为准):
#   - 剧本说慢的 1,875 秒里转账平均 397 笔/秒;按 WDR 的提交次数 1,492,191 − 计息 40,050 反推是 395.45 笔/秒,取后者。
#   - 夜里转账 412 笔/秒,比统一环境白天的 295 笔/秒还多(统一环境是按 COMMIT 3,003 × 0.14 写的);本题夜里各转账语句
#     的速率按 412 笔/秒单独写,白天不动。
#   - 剧本时间轴写快照在 01:00:01,另一处写 02:00:02;统一环境快照在整点 +2 秒,取 +2 秒(计息 01:00:02.4 开跑,整段在窗口里)。
#   - 剧本 ASP 落表样本写 01:00:10–01:31:20,行锁首末样本写 01:00:41 / 01:30:51;取秒位 1,两处都对得上 188 个样本。
#   - 停顿期间约 40 次/秒的提交、停完补上,只在提交这一条上写;转账语句按慢时段平均速率写(WDR 窗口总数不变)。
#   - 当晚计息由循环推出 %(end)s 跑完(剧本 01:37:00,差十几秒;比平时晚约 11 分钟不变)。"""

APPS = """# 夜里的连接:trade-svc 连接池 160 个不变(其中 26 个是下面点名的等锁会话,池子里另算 134 个),没有新建连接;
# batch-svc 18 个(8 个计息长连接 + 10 个);monitor-agent 5 个(1 个是 01:20 例行采集的作业连接 + 4 个)。
apps:
  trade-svc: {conns: 134}
  batch-svc: {conns: 10}
  monitor-agent: {conns: 4}
"""

REPL = """# T 时刻:主库位置 47C/2D6E0A18;dn_6002 已落盘 47C/2D6C30A0、已回放 47C/2D693D50(合计落后 314,568 字节);
# dn_6003 已发送 47C/2D6A0A18、已落盘 47C/2D657218、已回放 47C/2D5C7080(合计 1,153,432 字节,lag 891,288)。
# 备库落后量按秒有约 ±25% 的抖动(引擎口径),只能对上量级。夜里的复制延迟没有历史(库外)。
replication:
  primary_lsn_at_T: "47C/2D6E0A18"
  standbys:
    dn_6002: {sent: 0, write: 64000, flush: 121208, replay: 314568}
    dn_6003: {sent: 262144, write: 410000, flush: 563200, replay: 1153432}
"""

QUIESCE = """# 夜里 00:00–06:00 只留转账、计息、监控:其余点名 SQL 与长尾全部停跑(每天)
quiesce:
  - {all: true, daily: ["00:00", "06:00"], except_apps: [monitor-agent],
     except_sqls: [1021684732, 2240718853, 3418865390, 2875190024, 1609357548, 1497562210, 1385507921]}
"""

COMMIT_HEAD = """  # 提交:夜里只有转账和计息在提交(本题把 COMMIT 全记在 trade-svc 名下:夜里别的应用不跑;计息那部分写 named,
  # 由 8 个计息会话代表)。前一晚口径单次 1.4009 ms = CPU 0.02035 + 本地写日志 0.28033 + 等同步备 1.10032。
  # 当晚慢的时段等同步备约 162 ms;7 次停顿(stall)里开始的提交要等到停顿结束,按每秒约 40 次、平均约 3 秒计。
  # 慢的 1,875 秒里提交平均约 170 ms(剧本 169);整个窗口 1,492,191 次、132,327 秒。"""

TRANSFER_HEAD = """  # 转账语句:夜里每笔(不含 COMMIT)约 %(tot).3f ms = CPU %(cpu).4f + 读盘 %(io).4f + 轻量锁 %(lw).4f + 网络收发 %(net).4f(+ 计息窗口里的行锁);
  # 统一环境的单次形状按分项缩放到这些合计;网络收发(约 3,100 秒 / 小时)记 net_ms,写日志都在 COMMIT 里。
  # 账户更新 3418865390 只在计息窗口里有行锁等待(转账碰上计息正持有的那 500 户):前一晚 39.8 秒、257 次。
  # 当晚慢的时段转账 395.45 笔/秒,单次值按当晚窗口的 CPU / 读盘 / 轻量锁 / 其余合计反推(比平时高 1%%–17%%);
  # 当晚行锁 141.6 秒 / 331 次 = 下面 22 个等锁会话 + 负载里其余的。"""

INTEREST_HEAD = """  # 日终计息:8 个会话(loops 一节)从 01:00:02.4 起领块,每块 500 户 UPDATE 后提交;平时 01:26 跑完。
  # 每块 309.89 ms = CPU 200 + 读盘 29.96 + 写日志 15.01 + 轻量锁 29.96 + 其余 34.96(每小时 8,010 / 1,200 / 601 / 1,200 / 1,400 秒)。
  # 执行全由计息会话代表(named: 1),连接池不再为它挑会话;当晚的速率按循环推出的各段块数写。"""

MONITOR = """
  # 监控采集(monitor-agent,不乘昼夜系数,白天夜里一样):统一环境的两条 + 本题两条,每小时合计约 1,000 秒
  # (CPU 约 700、读盘约 48、其余约 252,含 01:20:03 的例行采集作业 2.4 秒)
  - id: 2618034417
    text: "SELECT unique_sql_id, n_calls, total_elapse_time, cpu_time, data_io_time FROM dbe_perf.statement ORDER BY total_elapse_time DESC LIMIT 100"
    app: monitor-agent
    db: postgres
    load: [{from: start, rate: 0.2, ms: 950, cpu_ms: 663, io_ms: 46.6, net_ms: 22, blks_read: 116, blks_hit: 1800, rows: 100, commits: 1}]
  - id: 3305718842
    text: "SELECT pid, usename, application_name, state, wait_event, query_start FROM pg_stat_activity WHERE state <> 'idle'"
    app: monitor-agent
    db: postgres
    load: [{from: start, rate: 0.1, ms: 850, cpu_ms: 590, io_ms: 40, net_ms: 30, blks_read: 100, blks_hit: 640, rows: 9, commits: 1}]
  - id: 2790416653
    text: "SELECT datname, pg_database_size(datname) AS size_bytes FROM pg_database"
    app: monitor-agent
    db: postgres
    load: [{from: start, rate: 0, rows: 4, blks_hit: 30, commits: 1}]
"""

LOOPS = """
# 日终计息的 8 个会话:batch-svc 连接池里的长连接(实例重启后建立,每晚复用,pid 固定);每晚 01:00:02.4 开跑,
# 谁先空出来谁领下一块(acct_id 每 500 一块,共 40,050 块),每块 UPDATE 后提交。平时 %(int_end)s 跑完;
# 当晚提交变慢 + 7 次停顿,%(end)s 才跑完。块内持有本块的事务号锁(xid_of = loop:interest:<序号>#<块号>)。
loops:
  - id: interest
    app: batch-svc
    sql: 1385507921
    commit: 1021684732
    sessions: 8
    start: "01:00:02.4"
    blocks: 40050
    pids: [140377221469952, 140377229862656, 140377238255360, 140377246648064,
           140377255040768, 140377263433472, 140377271826176, 140377280218880]
    backend_start: "D-15 02:31:40"
    client: 10.31.18.12
    table: acct.t_account
"""

JOBS = """# 噪声:monitor-agent 每天 01:20:03 的例行采集(约 2.4 秒,一个固定连接)
jobs:
  - id: monitor_collect
    pid: 140376990221056
    app: monitor-agent
    client: 10.20.8.11
    sql: 2790416653
    first: "D-14 01:20:03"
    every: 1d
    backend_start: "D-15 02:33:05"
    durations: [2.4, 2.3, 2.5, 2.4]
    wait: {mix: {cpu: 0.8, DataFileRead: 0.2}}
"""

SESSIONS_HEAD = """
# 等锁的转账会话(trade-svc 连接池里的长连接,实例重启后建立;共 %(n)d 次等锁、合计 %(lock).1f 秒):
#   - 7 次超时:停顿时持有方(计息会话)卡在 COMMIT,转账 UPDATE 等满 5 秒报锁等待超时;其中 6 次落在 ASP 样本上;
#   - 停顿里等了 1–5 秒、停顿结束拿到锁的(W 开头 7 个 + C1–C4 每个停顿各一次),都不落在样本上,只留执行历史;
#   - 8 次只等零点几秒、恰好落在样本上:3 次持有方在 COMMIT(等同步备),5 次持有方在执行 UPDATE(CPU 上)。
# 当晚慢的时段行锁全放在这些会话上,负载里只剩 01:31:22 之后(及开头 4.6 秒)平时口径的约 %(load).1f 秒:连接池会话
# 按单次分项抽等待事件,慢的时段负载里留着行锁就会在样本里露出配不上持有方的 transactionid 等待(就不止 14 个样本了)。
# 合起来 14 个样本有行锁等待:9 个持有方在 COMMIT、5 个在 UPDATE;首个 01:00:41,末个 01:30:51。
# 等哪一块由计息循环的时间线定(model/loops.py 确定性推算);改提交 / 计息的单次值后要用生成脚本重新推。"""


# ---------------------------------------------------------------- 建模型、跑循环、挑等锁会话
Q = clock("09:30:00")


def scene(c, day=0):
    return day * 86400.0 + c - Q


def clk(t, day=0):
    return t + Q - day * 86400.0


def build_model(text):
    d = pathlib.Path(tempfile.mkdtemp(prefix="rep4-"))
    (d / "world.yaml").write_text(text)
    from grmp_middleware.grmp_mock.replay.state import WorldModel
    return WorldModel.load(d, BASE)


def sim_stats(model):
    from grmp_middleware.grmp_mock.replay.model import loops as L
    loop = L.loops_of(model)[0]
    r0, r1 = L.run_of(model, loop, 0), L.run_of(model, loop, -1)
    lo, hi = scene(SLOW0 + 3600), scene(SLOW1 + 3600)
    n_slow = sum(1 for ln in r0.lanes for s in ln.starts if lo <= s < hi)
    return dict(n_slow=n_slow, end=clk(r0.end), int_end=clk(r1.end, -1))


SAMPLE_GAP = 10.0


def samples_in(a, b):
    """[a, b) 里的 ASP 样本时刻(当天钟点,秒位 1)。"""
    k0 = math.ceil((a - 1.0) / SAMPLE_GAP)
    out, k = [], k0
    while 1.0 + k * SAMPLE_GAP < b:
        out.append(1.0 + k * SAMPLE_GAP)
        k += 1
    return out


def lane_block(ln, t):
    from bisect import bisect_right
    i = bisect_right(ln.starts, t) - 1
    if i >= 0 and t < ln.ends[i]:
        return ln.starts[i], ln.commits[i], ln.ends[i], int(ln.blocks[i])
    return None


def _place_carriers(slots, out, sim, add):
    """承载会话的等待时长:同一个比例 f 套在各自可行的区间上,让当晚负载里剩下的行锁约 LOAD_LOCK_SLOW_S 秒。"""
    w_int = sim["int_end"] - clock("01:00:02.4")
    lock_prev = PREV["lock"] * 1e3 / (2 * TR_RATE * w_int)
    tail_s = sim["end"] - (SLOW1 + 3600)
    normal_s = lock_prev * 2 * TR_RATE * (tail_s + 4.6) / 1e3
    short = 8 * 0.36                                  # 落在样本上的 8 个短等待(估计,随后按实际再算)
    target = CUR["lock"] - sum(w["wait_s"] for w in out) - short - normal_s - LOAD_LOCK_SLOW_S
    for i, sl in enumerate(slots):
        sl["w"] = 0.6 + 0.4 * (((i + 1) * 7919 + sl["stall"] * 104729) % 1000) / 1000.0
    dur = lambda sl, f: 1.2 + min(1.0, f * sl["w"]) * (sl["ek"] - sl["lo"] - 1.2)    # noqa: E731
    span = lambda f: sum(dur(sl, f) for sl in slots)                                    # noqa: E731
    lo_f, hi_f = 0.0, 1.0
    assert span(0.0) <= target <= span(2.0), (span(0.0), target, span(2.0))
    lo_f, hi_f = 0.0, 2.0
    for _ in range(60):
        mid = (lo_f + hi_f) / 2
        lo_f, hi_f = (mid, hi_f) if span(mid) < target else (lo_f, mid)
    f = (lo_f + hi_f) / 2
    for sl in slots:
        a = sl["ek"] - dur(sl, f)
        add("carrier", sl["lane"], sl["block"], a, sl["ek"] + 0.0007, sl["ek"], None)
        out[-1]["carrier"] = sl["carrier"]


def pick_waiters(model, sim):
    from grmp_middleware.grmp_mock.replay.model import loops as L
    loop = L.loops_of(model)[0]
    run = L.run_of(model, loop, 0)
    out = []

    def holder_view(j, x):
        return L.view_of(model, loop, j, scene(x))

    def add(kind, j, blk, a, end, granted, x):
        out.append(dict(kind=kind, lane=j, block=blk, a=a, end=end, granted=granted, x=x,
                        wait_s=(granted if granted is not None else end) - a))

    slots = []
    used = set()
    fr = [0.21, 0.63, 0.44, 0.82, 0.35, 0.57, 0.71, 0.28]
    nl = len(run.lanes)
    for k, (c0, dur) in enumerate(STALLS):
        sk, ek = clock(c0), clock(c0) + dur
        stuck = []
        for j in [(k * 3 + i) % nl for i in range(nl)]:
            ln = run.lanes[j]
            for t in (sk - 0.001, sk + 0.3, sk + 0.6):
                hit = lane_block(ln, scene(t))
                if hit and abs(clk(hit[2]) - ek) < 1e-6:
                    stuck.append((j, hit))
                    break
        assert len(stuck) >= 2, (c0, stuck)
        x = clock(STALL_SAMPLE[k]) if STALL_SAMPLE[k] else None
        done = None
        for j, (s, c, e, blk) in stuck:
            s, c = clk(s), clk(c)
            if x is not None:
                lo, hi = max(s + 0.01, x - 4.9), min(x, ek - 5.02)
                if c <= x and lo <= hi and (j, blk) not in used:
                    v = holder_view(j, x)
                    if v.query.strip().upper() == "COMMIT" and v.wait.status == "wait wal sync":
                        done = (j, blk, lo + (hi - lo) * fr[k])
                        break
            else:
                prev_x = max([y for y in samples_in(s - 20, ek) if y <= ek])
                lo = max(s + 0.01, max(y for y in samples_in(s - 20, ek + 20) if y < sk + 0.5) + 0.05)
                hi = ek - 5.02
                if lo <= hi:
                    done = (j, blk, lo + (hi - lo) * 0.5)
                    break
        assert done, ("timeout", c0)
        j, blk, a = done
        assert not (x is None and samples_in(a, a + 5.0)), ("timeout sampled", c0)
        used.add((j, blk))
        add("timeout", j, blk, a, a + 5.0, None, x)
        # 同一次停顿里另一个等了 1–5 秒、停顿结束拿到锁的(不落在样本上)
        last_x = max([y for y in samples_in(sk - 10, ek)] or [sk - 10])
        for j2, (s, c, e, blk2) in stuck:
            if (j2, blk2) in used:
                continue
            s = clk(s)
            lo = max(s + 0.02, ek - 4.6, last_x + 0.06)
            if lo <= ek - 1.2:
                a2 = lo + (ek - 1.2 - lo) * fr[(k + 3) % len(fr)]
                used.add((j2, blk2))
                add("granted", j2, blk2, a2, ek + 0.0007, ek, None)
                break
        else:
            raise AssertionError(("granted", c0))
        # 承载会话:同一次停顿里再挑几个卡住的块,停顿结束拿到锁,整段等待不碰样本
        busy = {wt["lane"] for wt in out if wt["kind"] in ("timeout", "granted") and abs(wt["end"] - ek) < 6}
        free = [(j, h) for j, h in stuck if j not in busy] + [(j, h) for j, h in stuck if j in busy]
        for c in range(CARRIERS):
            j, (s, _c, _e, blk) = free[c % len(free)]
            lo = max(clk(s) + 0.02, last_x + 0.06, ek - 4.9)
            if lo <= ek - 1.2:
                slots.append(dict(stall=k, carrier=c, lane=j, block=blk, lo=lo, ek=ek))
    _place_carriers(slots, out, sim, add)
    for kind, times in (("upd", SAMPLES_UPD), ("commit", SAMPLES_COMMIT)):
        for n, xs in enumerate(times):
            x = clock(xs)
            done = None
            for j in [(n * 5 + (3 if kind == "commit" else 1) + i) % nl for i in range(nl)]:
                ln = run.lanes[j]
                hit = lane_block(ln, scene(x))
                if not hit:
                    continue
                s, c, e, blk = clk(hit[0]), clk(hit[1]), clk(hit[2]), hit[3]
                v = holder_view(j, x)
                if kind == "upd" and x < c and v.wait.on_cpu and x - s > 0.03:
                    done = (j, blk, max(s + 0.02, x - 0.04 - 0.2 * fr[n]), e)
                elif kind == "commit" and c <= x and e - c < 1.0 and v.wait.status == "wait wal sync":
                    done = (j, blk, max(s + 0.05, c - 0.05 - 0.2 * fr[n + 2]), e)
                if done:
                    break
            assert done, (kind, xs)
            j, blk, a, e = done
            add(kind, j, blk, a, e + 0.0006, e, x)
    return loop, out


def _lock_step(loop, wt):
    from grmp_middleware.grmp_mock.replay.model import loops as L
    lock = "wait: {lock: {xid_of: \"%s\", mode: ShareLock}}" % L.xid_key(loop, wt["lane"], wt["block"])
    if wt["granted"] is None:
        return "      - {at: %s, sql: 3418865390, end: %s, %s}" % (d0(wt["a"]), d0(wt["end"]), lock)
    return "      - {at: %s, sql: 3418865390, end: %s, granted_at: %s, %s}" % (d0(wt["a"]), d0(wt["end"]), d0(wt["granted"]), lock)


def waiter_yaml(loop, waiters):
    order = sorted((w for w in waiters if w["kind"] != "carrier"), key=lambda w: w["a"])
    ex = next(i for i, w in enumerate(order) if w["kind"] == "timeout" and w["x"] is not None)
    for i, wt in enumerate(order):
        pid = EXAMPLE_PID if i == ex else 140377498150656 + (i + 3) * 8392704 * (1 if i % 2 else -1) - (i % 5) * 4096
        note = {"timeout": "超时(等满 5 秒)", "granted": "停顿里等 %.1f 秒后拿到锁" % wt["wait_s"],
                "upd": "落在 %s 的样本上,持有方在执行 UPDATE" % hms(wt["x"] or 0),
                "commit": "落在 %s 的样本上,持有方在 COMMIT" % hms(wt["x"] or 0)}[wt["kind"]]
        if wt["kind"] == "timeout" and wt["x"] is not None:
            note += ",落在 %s 的样本上" % hms(wt["x"])
        lines = ["  # %s:等计息会话 %d 的第 %d 块" % (note, wt["lane"], wt["block"]),
                 "  - id: W%02d" % (i + 1),
                 "    pid: %d" % pid,
                 "    app: trade-svc",
                 "    client: 10.31.12.%d" % (11 + (i * 3) % 10),
                 "    backend_start: \"D-15 02:31:%04.1f\"" % (10.2 + i * 0.7),
                 "    xact: {begin: %s, end: %s}" % (d0(wt["a"]), d0(wt["end"] + 0.0011)),
                 "    steps:", _lock_step(loop, wt)]
        state = "idle in transaction (aborted)" if wt["granted"] is None else "idle in transaction"
        lines.append("      - {at: %s, state: \"%s\"}" % (d0(wt["end"]), state))
        lines.append("      - {at: %s, state: idle}" % d0(wt["end"] + 0.0011))
        wt["yaml"] = "\n".join(lines)
        wt["pid"] = pid
    for c in range(CARRIERS):
        mine = sorted((w for w in waiters if w["kind"] == "carrier" and w["carrier"] == c), key=lambda w: w["a"])
        pid = 140377498150656 - (c + 31) * 8392704 + c * 4096
        lines = ["  # 停顿里等了 %s 秒后拿到锁(不落在样本上,只留执行历史)" % " / ".join("%.1f" % w["wait_s"] for w in mine),
                 "  - id: C%d" % (c + 1),
                 "    pid: %d" % pid,
                 "    app: trade-svc",
                 "    client: 10.31.12.%d" % (12 + c * 2),
                 "    backend_start: \"D-15 02:31:%04.1f\"" % (40.4 + c * 0.6),
                 "    steps:"] + [_lock_step(loop, w) for w in mine]
        for w in mine:
            w["pid"] = pid
        mine[0]["yaml"] = "\n".join(lines)
        for w in mine[1:]:
            w["yaml"] = None
        order.extend(mine)
    return order


def main():
    sim = dict(n_slow=31000, end=clock("01:37:05"), int_end=clock("01:26:02.3"))
    for _ in range(4):
        notes = {}
        model = build_model(render(sim, [], notes))
        new = sim_stats(model)
        print("sim", new, file=sys.stderr)
        if new == sim:
            break
        sim = new
    loop, waiters = pick_waiters(model, sim)
    waiters = waiter_yaml(loop, waiters)
    notes = {}
    text = render(sim, waiters, notes)
    final = build_model(text)
    assert sim_stats(final) == sim, (sim_stats(final), sim)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "world.yaml").write_text(text)
    summary = dict(sim=sim, notes={k: v for k, v in notes.items()},
                   waiters=[{k: v for k, v in w.items() if k != "yaml"} for w in waiters])
    print(json.dumps(summary, ensure_ascii=False, indent=1, default=str))


if __name__ == "__main__":
    main()
