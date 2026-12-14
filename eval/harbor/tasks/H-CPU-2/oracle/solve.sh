# 标准解:登录主库 → 最近 10 分钟的时段体检(实例 CPU 时间、按应用的活跃会话:trade-svc 与 mkt-svc)
# → 最近 10 分钟按 CPU 的 Top SQL(额度校验第一,mkt-svc 一条都排不上)→ WDR 快照列表 → 最近一小时与上一小时的 WDR
# (额度校验两小时一样多;最近一小时另有 200 条「缺起点」的新语句)→ 最近两个整点小时与上周同一小时的时间模型(解析 / 重写 / 计划耗时暴涨)
# → 额度校验的现状(全表扫描、没有 cust_id 索引、近 7 天趋势)→ 一条新语句的全文(mkt-svc 的四表关联,常量被归一成 ?)
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-primary
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session} --window 10m
python3 /data/config/opencode/skills/gaussdb-topsql/scripts/topsql.py --session {session} --by cpu --limit 10 --window 10m
python3 /data/config/opencode/skills/gaussdb-wdr/scripts/wdr.py snaps --session {session}
python3 /data/config/opencode/skills/gaussdb-wdr/scripts/wdr.py collect --session {session} --begin 7410 --end 7411
python3 /data/config/opencode/skills/gaussdb-wdr/scripts/wdr.py collect --session {session} --begin 7409 --end 7410
python3 /data/config/opencode/skills/gaussdb-waitevent/scripts/waitevent.py --session {session} --snapshots 3
python3 /data/config/opencode/skills/gaussdb-waitevent/scripts/waitevent.py --session {session} --begin 7242 --end 7243
python3 /data/config/opencode/skills/gaussdb-sqltune/scripts/sqltune.py --session {session} 1964402277
python3 /data/config/opencode/skills/gaussdb-sqlfetch/scripts/sqlfetch.py --session {session} 1003016554
