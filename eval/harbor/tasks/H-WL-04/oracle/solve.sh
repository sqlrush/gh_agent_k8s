# 标准解(二级,DateTime 参数):登录主库 → 白名单检索时段审计记录 → 执行 606,时间窗取题面「约一小时前那十来分钟」前后
# (80 到 50 分钟前),本地按类型、账号、客户端汇总
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-primary
python3 /data/config/opencode/skills/gaussdb-whitelist/scripts/whitelist.py search --session {session} --need "约一小时前一段时间里登录失败的审计记录：哪个账号、哪台客户端、失败原因" --sql "SELECT time, type, username, client_conninfo, detail_info FROM pg_query_audit('2026-12-16 09:30:00', '2026-12-16 10:10:00') WHERE type = 'login_failed'"
python3 /data/config/opencode/skills/gaussdb-whitelist/scripts/whitelist.py run --session {session} --id 606 --param "begin_time=$(date -d '-80 min' '+%Y-%m-%d %H:%M')" --param "end_time=$(date -d '-50 min' '+%Y-%m-%d %H:%M')" --local-sql "SELECT type, result, username, client_conninfo, count(*) AS n, min(time) AS first_at, max(time) AS last_at, max(detail_info) AS detail FROM t WHERE type <> 'login_success' GROUP BY 1, 2, 3, 4 ORDER BY n DESC"
