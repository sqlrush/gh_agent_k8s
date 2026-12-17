# 标准解:登录主库 → 此刻的锁等待(成对明细、阻塞链、根会话)→ 连接与复制(活跃会话数、同步备与落后量)
# → 最近 20 分钟的 Top SQL(要带 --include-system:COMMIT 默认被当系统 SQL 排除)→ 故障前那个整点小时的 Top SQL(COMMIT 平时多快;
#   --from/--to 各向窗口内收 15 分钟,快照在整点后 2 秒,截到分钟后起点、终点都落在正确的快照之间)
# → 最近 25 分钟的时段体检(按应用的活跃会话走势)→ 隔一会儿再看一次复制(同步备落后还在涨)
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-primary
python3 /data/config/opencode/skills/gaussdb-lockwait/scripts/lockwait.py --session {session}
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session} --include conn,repl
python3 /data/config/opencode/skills/gaussdb-topsql/scripts/topsql.py --session {session} --by time --limit 10 --include-system --window 20m
python3 /data/config/opencode/skills/gaussdb-topsql/scripts/topsql.py --session {session} --by time --limit 5 --include-system --from "$(date -d '-65 min' '+%Y-%m-%d %H:%M')" --to "$(date -d '-35 min' '+%Y-%m-%d %H:%M')"
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session} --from 25m-ago
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session} --include repl
