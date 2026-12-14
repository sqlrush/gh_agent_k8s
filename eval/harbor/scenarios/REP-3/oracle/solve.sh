# 标准解:登录主库 → 体检的复制、WAL 两个维度(两台备库的落后量与三段拆分、5 秒采样的日志生成速度)
# → 登录 db-standby2 → 备库体检(回放位置与最后回放时间、长事务 / 在跑的会话)→ 备 2 的回放冲突参数
# → 报表会话的回滚风险(只读、没有写锁、直接挡住 0 个会话)→ 回主库隔一会儿再看一次复制(落后还在线性涨)。
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-primary
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session} --include repl,wal
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-standby2
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session}
python3 /data/config/opencode/skills/gaussdb-config/scripts/config.py --session {session} --show max_standby_streaming_delay,hot_standby_feedback
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-primary
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session} --include repl
