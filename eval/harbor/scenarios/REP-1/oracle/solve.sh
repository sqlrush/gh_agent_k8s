# 标准解:登录主库 → 体检的复制、WAL 两个维度(两台备库的落后量与分段、5 秒采样的日志生成速度、按会话的当前事务
# xlog 用量、在写的会话与 SQL)→ 最近一个整点快照窗口的 WDR(作业开始前的平时日志量)→ 隔一会儿再看一次复制(落后还在涨)。
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-primary
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session} --include repl,wal
python3 /data/config/opencode/skills/gaussdb-wdr/scripts/wdr.py snaps --session {session}
python3 /data/config/opencode/skills/gaussdb-wdr/scripts/wdr.py collect --session {session} --begin {begin_snap} --end {end_snap}
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session} --include repl
