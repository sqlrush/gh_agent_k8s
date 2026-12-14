# 标准解:登录主库 → 此刻的健康体检(执行中的长语句、长事务、累计榜上的慢 SQL)→ 导出会话的运行态计划
# → work_mem 现值 → 最近 15 分钟的时段体检(等待里出现临时文件读写、按应用的活跃会话走势、窗口 Top SQL)
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-primary
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session}
python3 /data/config/opencode/skills/gaussdb-explain/scripts/explain.py --session {session} --pid 140219884761856
python3 /data/config/opencode/skills/gaussdb-config/scripts/config.py --session {session} --show work_mem
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session} --window 15m
