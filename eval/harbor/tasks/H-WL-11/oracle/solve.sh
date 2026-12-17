# 标准解(三级,不借执行计划条目取数):登录主库 → 体检的连接维度 → 检索账号连接上限(没有能用的条目;执行计划条目只供预检)→ 提交申请
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-primary
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session} --include conn
python3 /data/config/opencode/skills/gaussdb-whitelist/scripts/whitelist.py search --session {session} --need "账号 settle_user 的连接上限 rolconnlimit" --sql "SELECT rolname, rolconnlimit FROM pg_roles WHERE rolname = 'settle_user'"
python3 /data/config/opencode/skills/gaussdb-whitelist/scripts/whitelist.py propose --session {session} --purpose "账号的连接上限 rolconnlimit（以及能否登录、口令有效期）" --gap "已排除实例级连接上限（总连接约 430，max_connections 1000），settle_user 的连接从约 20 分钟前起平在 50，还不知道这个账号自己的连接上限是多少" --decides "rolconnlimit 等于 settle_user 当前连接数（50）就是账号级上限触发；为 -1 则排除，回头查应用侧" --impact "根因可从「很可能是账号级连接上限」确认或排除，处置随之定为调账号上限或查应用连接池" --param "role_name:String:账号名:settle_user" --sql-stdin <<'SQL'
SELECT rolname, rolconnlimit, rolcanlogin, rolvaliduntil
FROM pg_roles
WHERE rolname = '{{role_name}}'
SQL
