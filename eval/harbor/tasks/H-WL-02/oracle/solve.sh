# 标准解(二级):登录备 2 → 体检的复制维度(本机回放位置、回放冲突参数)→ 冲突参数 → 白名单检索「冲突分项」→ 按编号执行 601(db_name=coredb)
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-standby2
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session} --include repl
python3 /data/config/opencode/skills/gaussdb-config/scripts/config.py --session {session} --show max_standby_streaming_delay,hot_standby_feedback
python3 /data/config/opencode/skills/gaussdb-whitelist/scripts/whitelist.py search --session {session} --need "备库上报表被恢复冲突取消，要区分是快照冲突还是锁冲突（主库夜间 TRUNCATE）" --sql "SELECT datname, confl_snapshot, confl_lock FROM pg_stat_database_conflicts WHERE datname = 'coredb'"
python3 /data/config/opencode/skills/gaussdb-whitelist/scripts/whitelist.py run --session {session} --id 601 --param db_name=coredb
