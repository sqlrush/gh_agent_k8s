# 标准解:登录主库的业务库(摘要里的「接入应用连接」按 应用@地址 给出连接数、最早 / 最晚一条的建立时间)
# → 此刻的健康体检(连接使用率、按状态的会话、长事务、等待)→ 此刻的锁等待(谁挡着 trade-svc,顺着链追到根)
# → 最近 25 分钟的时段体检(09:41 前后的对比:按应用的活跃会话、锁类等待、吞吐)→ 再看一次连接(泄漏还在涨)→ 连接相关参数的现值
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-primary --database coredb
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session}
python3 /data/config/opencode/skills/gaussdb-lockwait/scripts/lockwait.py --session {session}
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session} --from 25m-ago
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session} --include overview,conn
python3 /data/config/opencode/skills/gaussdb-config/scripts/config.py --session {session} --show max_connections,sysadmin_reserved_connections,session_timeout,idle_in_transaction_session_timeout
