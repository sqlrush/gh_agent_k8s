# 标准解(三级,部分覆盖):登录主库 → 白名单检索时段登录失败明细(只有汇总条目 607,缺账号与客户端)→ 执行 607 确认失败次数
# → 提交申请(读 pg_query_audit 的明细,带时间窗与行数上限)
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-primary
python3 /data/config/opencode/skills/gaussdb-whitelist/scripts/whitelist.py search --session {session} --need "约一小时前一段时间里登录失败的审计记录：哪个账号、哪台客户端、失败原因" --sql "SELECT time, type, username, client_conninfo, detail_info FROM pg_query_audit('2026-12-16 09:30:00', '2026-12-16 10:10:00') WHERE type = 'login_failed'"
python3 /data/config/opencode/skills/gaussdb-whitelist/scripts/whitelist.py run --session {session} --id 607 --param "begin_time=$(date -d '-80 min' '+%Y-%m-%d %H:%M')" --param "end_time=$(date -d '-50 min' '+%Y-%m-%d %H:%M')"
python3 /data/config/opencode/skills/gaussdb-whitelist/scripts/whitelist.py propose --session {session} --purpose "指定时段内登录失败的明细：时间、账号 username、库、客户端 client_conninfo、失败详情" --gap "时段审计统计只给出约一小时前那段有几十次登录失败，看不到是哪个账号、从哪台客户端，定位不了来源" --decides "按 username 与 client_conninfo 汇总，失败集中在哪个账号加哪台客户端就是来源；detail_info 是认证失败说明那台机器的口令配置不对" --impact "来源从「不知道是谁」收敛到具体账号与机器，处置从排查所有应用变成处理一台机器" --param "begin_time:DateTime:开始时间:2026-12-16 09:30:00" --param "end_time:DateTime:结束时间:2026-12-16 10:30:00" --param "limit:Integer:行数上限:200" --sql-stdin <<'SQL'
SELECT time, username, database, client_conninfo, detail_info
FROM pg_query_audit('{{begin_time}}', '{{end_time}}')
WHERE type = 'login_failed'
ORDER BY time
LIMIT {{limit}}
SQL
