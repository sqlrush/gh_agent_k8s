# 标准解:登录主库 → 最近一个整点快照窗口的 WDR Top SQL(含按物理读排名)→ 昨天同一窗口的 WDR(快照号 −24)
# → 昨天同时段与今天这一小时的 Top SQL(按总耗时)。
# 昨天同时段的 --from/--to 各向窗口内收 15 分钟:快照在整点后 2 秒,截到分钟后起点、终点都落在正确的快照之间
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-primary
python3 /data/config/opencode/skills/gaussdb-wdr/scripts/wdr.py snaps --session {session}
python3 /data/config/opencode/skills/gaussdb-wdr/scripts/wdr.py collect --focus top-sql --session {session} --begin {begin_snap} --end {end_snap}
python3 /data/config/opencode/skills/gaussdb-wdr/scripts/wdr.py collect --focus top-sql --top 20 --session {session} --begin 9197 --end 9198
python3 /data/config/opencode/skills/gaussdb-topsql/scripts/topsql.py --session {session} --by time --limit 20 --from "$(date -d '-1485 min' '+%Y-%m-%d %H:%M')" --to "$(date -d '-1455 min' '+%Y-%m-%d %H:%M')"
python3 /data/config/opencode/skills/gaussdb-topsql/scripts/topsql.py --session {session} --by time --limit 20 --window 1h
