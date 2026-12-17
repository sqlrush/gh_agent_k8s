# 标准解(二级 + 三级):登录主库(登录输出带按应用 / 账号的连接分布)→ 体检的连接维度(实例总连接、上限)→ 白名单检索库属性 → 按编号执行 56
# (库级上限 datconnlimit;同名的 57 是库大小)→ 检索账号连接上限(没有能用的条目)→ 提交申请(读 pg_roles 的 rolconnlimit)
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-primary
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session} --include conn
python3 /data/config/opencode/skills/gaussdb-whitelist/scripts/whitelist.py search --session {session} --need "各库的库级连接上限 datconnlimit，排除库级上限" --sql "SELECT datname, datconnlimit FROM pg_database"
python3 /data/config/opencode/skills/gaussdb-whitelist/scripts/whitelist.py run --session {session} --id 56
python3 /data/config/opencode/skills/gaussdb-whitelist/scripts/whitelist.py search --session {session} --need "账号 settle_user 的连接上限 rolconnlimit" --sql "SELECT rolname, rolconnlimit FROM pg_roles WHERE rolname = 'settle_user'"
python3 /data/config/opencode/skills/gaussdb-whitelist/scripts/whitelist.py propose --session {session} --purpose "账号的连接上限 rolconnlimit（以及能否登录、口令有效期）" --gap "已排除实例级（总连接约 430，max_connections 1000）与库级（coredb 的 datconnlimit 为 -1）连接上限，settle_user 的连接从约 20 分钟前起平在 50，还不知道这个账号自己的连接上限是多少" --decides "rolconnlimit 等于 settle_user 当前连接数（50）就是账号级上限触发；为 -1 则排除，回头查应用侧" --impact "根因可从「很可能是账号级连接上限」确认或排除，处置随之定为调账号上限或查应用连接池" --param "role_name:String:账号名:settle_user" --sql-stdin <<'SQL'
SELECT rolname, rolconnlimit, rolcanlogin, rolvaliduntil
FROM pg_roles
WHERE rolname = '{{role_name}}'
SQL
