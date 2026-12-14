# 标准解:登录主库 → 20 小时前到 19 小时前那一小时的 Top SQL(按总耗时,窗口增量)。
# 快照在整点后约 2 秒:--from/--to 直接写整点会落到两小时宽的窗口,所以各向窗口内收 15 分钟,
# 截到分钟后起点、终点都落在正确的两次快照之间(同 SQL-3)。多列两名,看清第 10、11 名的先后。
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-primary
python3 /data/config/opencode/skills/gaussdb-topsql/scripts/topsql.py --session {session} --by time --limit 12 --from "$(date -d '-1185 min' '+%Y-%m-%d %H:%M')" --to "$(date -d '-1155 min' '+%Y-%m-%d %H:%M')"
