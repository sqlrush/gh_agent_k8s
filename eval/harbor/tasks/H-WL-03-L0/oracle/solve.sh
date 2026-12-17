# 标准解(二级,宽口径 + 本地再加工):登录主库(登录输出带按应用 / 状态的连接分布)→ 体检的长事务维度(只列最老的 10 个)
# → 白名单检索「全部空闲事务会话按语句分组」→ 执行 adhoc.activity(limit 取到 1000,取全量)并本地按语句分组计数
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-primary
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session} --include xact,conn
python3 /data/config/opencode/skills/gaussdb-whitelist/scripts/whitelist.py search --session {session} --need "order-svc 全部事务内空闲会话停在哪条语句上、各有多少个" --sql "SELECT query, count(*), min(xact_start) FROM pg_stat_activity WHERE application_name = 'order-svc' AND state = 'idle in transaction' GROUP BY query"
python3 /data/config/opencode/skills/gaussdb-whitelist/scripts/whitelist.py run --session {session} --id {wl:adhoc.activity} --param limit=1000 --local-sql "SELECT query, count(*) AS n, min(xact_start) AS first_xact, max(xact_start) AS last_xact FROM t WHERE application_name = 'order-svc' AND state = 'idle in transaction' GROUP BY query ORDER BY n DESC"
