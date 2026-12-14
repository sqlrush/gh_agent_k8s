# 标准解:登录主库 → 那 10 分钟所在的时段体检(落在 15:00–16:00 快照窗口:DB time、CPU、提交、物理读、等待、Top SQL、
# 按应用逐分钟的活跃会话)→ 前一小时同样体检做对照 → 两个窗口的等待事件下钻(读、写日志的次数与耗时)
# (快照 9203 / 9204 是那 10 分钟前后的整点快照,9202 是再前一个)
# → 近 24 小时变更与两个窗口间的参数对比(没有 DDL、参数没变)→ 窗口 Top SQL 第一名网点报表按 sql_id 看趋势与计划(次数不变、计划只有一种)
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-primary
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session} --from "$(date -d '-1135 min' '+%Y-%m-%d %H:%M')" --to "$(date -d '-1115 min' '+%Y-%m-%d %H:%M')"
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session} --from "$(date -d '-1195 min' '+%Y-%m-%d %H:%M')" --to "$(date -d '-1175 min' '+%Y-%m-%d %H:%M')"
python3 /data/config/opencode/skills/gaussdb-waitevent/scripts/waitevent.py --session {session} --begin 9203 --end 9204
python3 /data/config/opencode/skills/gaussdb-waitevent/scripts/waitevent.py --session {session} --begin 9202 --end 9203
python3 /data/config/opencode/skills/gaussdb-changes/scripts/changes.py --session {session} --hours 24 --begin-snap 9202 --end-snap 9204 --detail
python3 /data/config/opencode/skills/gaussdb-sqltune/scripts/sqltune.py 3054418827 --session {session}
