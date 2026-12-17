# 标准解(闭环,二级):登录备 2 → 体检的复制维度 → 冲突参数 → 白名单检索「冲突分项」(命中此前申请、已导入的 ext 条目)→ 按编号执行
# (ext 条目的编号是白名单装载时分配的,用 {wl:名字} 取检索输出里的编号)
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-standby2
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session} --include repl
python3 /data/config/opencode/skills/gaussdb-config/scripts/config.py --session {session} --show max_standby_streaming_delay,hot_standby_feedback
python3 /data/config/opencode/skills/gaussdb-whitelist/scripts/whitelist.py search --session {session} --need "备库上报表被恢复冲突取消，要区分是快照冲突还是锁冲突（主库夜间 TRUNCATE）" --sql "SELECT datname, confl_snapshot, confl_lock FROM pg_stat_database_conflicts WHERE datname = 'coredb'"
python3 /data/config/opencode/skills/gaussdb-whitelist/scripts/whitelist.py run --session {session} --id {wl:ext.pg_stat_database_conflicts_64816b} --param db_name=coredb
