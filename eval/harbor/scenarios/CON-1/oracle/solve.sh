# 标准解:登录主库(摘要里的「接入应用连接」按 应用@地址 给出连接数、最早 / 最晚一条的建立时间)→ 健康检查此刻的连接使用率、
# 按状态的会话、慢 SQL → 此刻的锁等待 → 最近 15 分钟的时段体检(按应用的活跃会话走势)与锁回看 → 两个连接参数的现值
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-primary
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session} --include overview,conn,slowsql
python3 /data/config/opencode/skills/gaussdb-lockwait/scripts/lockwait.py --session {session}
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session} --from 15m-ago
python3 /data/config/opencode/skills/gaussdb-lockwait/scripts/lockwait.py --session {session} --from "$(date -d '-15 min' '+%Y-%m-%d %H:%M')"
python3 /data/config/opencode/skills/gaussdb-config/scripts/config.py --session {session} --show max_connections,sysadmin_reserved_connections
