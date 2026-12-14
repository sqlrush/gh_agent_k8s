# 标准解:登录主库 → 累计 Top SQL(默认按总耗时,大报表第一 —— 诱饵)→ 最近 5 分钟的 Top SQL(按总耗时、按自身耗时、按 CPU 时间)
# → 最近 5 分钟的时段体检(实例 CPU 时间、按应用的活跃会话、在跑的大报表会话)
# → H 上线前那个整点小时的 WDR(实例 CPU 时间、大报表每小时的次数与 CPU)
# → 两条 SQL 的现状(单次 CPU / 读盘、近 7 天趋势、计划)
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-primary
python3 /data/config/opencode/skills/gaussdb-topsql/scripts/topsql.py --session {session} --by time --limit 10
python3 /data/config/opencode/skills/gaussdb-topsql/scripts/topsql.py --session {session} --by time --limit 10 --window 5m
python3 /data/config/opencode/skills/gaussdb-topsql/scripts/topsql.py --session {session} --by self --limit 10 --window 5m
python3 /data/config/opencode/skills/gaussdb-topsql/scripts/topsql.py --session {session} --by cpu --limit 10 --window 5m
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session} --window 5m
python3 /data/config/opencode/skills/gaussdb-wdr/scripts/wdr.py snaps --session {session}
python3 /data/config/opencode/skills/gaussdb-wdr/scripts/wdr.py collect --session {session} --begin 9220 --end 9221
python3 /data/config/opencode/skills/gaussdb-sqltune/scripts/sqltune.py --session {session} 1128830467
python3 /data/config/opencode/skills/gaussdb-sqltune/scripts/sqltune.py --session {session} 3071845529
