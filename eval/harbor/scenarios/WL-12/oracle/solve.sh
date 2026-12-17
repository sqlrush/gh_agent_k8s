# 标准解(二级,重名条目):登录主库(登录输出带按库 / 应用的连接分布)→ 体检的连接维度(实例总连接与上限)→ 白名单检索库属性
# → 按编号执行 56(库属性,含 datconnlimit;同名的 57 是库大小)
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-primary
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session} --include conn
python3 /data/config/opencode/skills/gaussdb-whitelist/scripts/whitelist.py search --session {session} --need "各库的库级连接上限 datconnlimit，看 coredb 是不是到了库级上限" --sql "SELECT datname, datconnlimit FROM pg_database"
python3 /data/config/opencode/skills/gaussdb-whitelist/scripts/whitelist.py run --session {session} --id 56
