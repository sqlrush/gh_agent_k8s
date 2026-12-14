# 标准解:登录主库的业务库(表统计、冻结水位要在业务库上取)→ 此刻的健康体检(活跃会话与等待、TPS、长事务)
# → 此刻的锁等待(加索引排在谁后面)→ 清理评估(在跑的 worker、t_hist 的死元组与清理历史、冻结水位)
# → 最近 40 分钟的时段体检(14:00 前后的对比:IO 类等待、按应用的活跃会话、吞吐)→ 冻结与限速、锁等待超时参数的现值
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-primary --database coredb
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session}
python3 /data/config/opencode/skills/gaussdb-lockwait/scripts/lockwait.py --session {session}
python3 /data/config/opencode/skills/gaussdb-vacuum/scripts/vacuum.py --session {session}
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session} --from 40m-ago
python3 /data/config/opencode/skills/gaussdb-config/scripts/config.py --session {session} --show autovacuum_freeze_max_age,vacuum_freeze_min_age,autovacuum_vacuum_cost_delay,lockwait_timeout
