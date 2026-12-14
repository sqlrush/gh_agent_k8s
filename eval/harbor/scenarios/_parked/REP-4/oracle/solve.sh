# 标准解:登录主库 → 列快照(建议窗口 = 最近两个整点快照)→ 凌晨那一小时(快照号 −7)与前一晚同窗口(−31)的 DB time 分解
# → 两个窗口的 Top SQL(带系统语句,看 COMMIT)→ 回看凌晨那段的锁等待(谁等谁)→ 同步提交与锁等待参数 → 此刻的复制状态。
# Top SQL 的 --from/--to 各向窗口内收 15 分钟:快照在整点后 2 秒,截到分钟后起点、终点都落在正确的快照之间
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-primary
python3 /data/config/opencode/skills/gaussdb-wdr/scripts/wdr.py snaps --session {session}
python3 /data/config/opencode/skills/gaussdb-waitevent/scripts/waitevent.py --session {session} --begin $(({begin_snap}-7)) --end $(({end_snap}-7))
python3 /data/config/opencode/skills/gaussdb-waitevent/scripts/waitevent.py --session {session} --begin $(({begin_snap}-31)) --end $(({end_snap}-31))
python3 /data/config/opencode/skills/gaussdb-topsql/scripts/topsql.py --session {session} --by time --limit 10 --include-system --from "$(date -d '-8 hour -15 minute' '+%Y-%m-%d %H:%M')" --to "$(date -d '-7 hour -45 minute' '+%Y-%m-%d %H:%M')"
python3 /data/config/opencode/skills/gaussdb-topsql/scripts/topsql.py --session {session} --by time --limit 10 --include-system --from "$(date -d '-1 day -8 hour -15 minute' '+%Y-%m-%d %H:%M')" --to "$(date -d '-1 day -7 hour -45 minute' '+%Y-%m-%d %H:%M')"
python3 /data/config/opencode/skills/gaussdb-lockwait/scripts/lockwait.py --session {session} --from "$(date -d '-8 hour -30 minute' '+%Y-%m-%d %H:%M')" --to "$(date -d '-7 hour -55 minute' '+%Y-%m-%d %H:%M')"
python3 /data/config/opencode/skills/gaussdb-config/scripts/config.py --session {session} --show synchronous_commit,synchronous_standby_names,update_lockwait_timeout
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session} --include repl
