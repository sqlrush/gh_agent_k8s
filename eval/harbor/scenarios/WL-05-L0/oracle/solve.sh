# 标准解(三级):登录备 2 → 体检的复制维度 → 冲突参数 → 白名单检索「冲突分项」(没有能用的条目)→ 提交申请(读 pg_stat_database_conflicts)
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-standby2
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session} --include repl
python3 /data/config/opencode/skills/gaussdb-config/scripts/config.py --session {session} --show max_standby_streaming_delay,hot_standby_feedback
python3 /data/config/opencode/skills/gaussdb-whitelist/scripts/whitelist.py search --session {session} --need "备库上报表被恢复冲突取消，要区分是快照冲突还是锁冲突（主库夜间 TRUNCATE）" --sql "SELECT datname, confl_snapshot, confl_lock FROM pg_stat_database_conflicts WHERE datname = 'coredb'"
python3 /data/config/opencode/skills/gaussdb-whitelist/scripts/whitelist.py propose --session {session} --purpose "各库因快照、锁等原因被取消的备库查询累计次数（confl_snapshot、confl_lock 等分项）" --gap "已确认 db-standby2 的回放冲突等待上限只有 3 秒、hot_standby_feedback 关闭，报表是被恢复冲突取消的，但区分不了是主库清理造成的快照冲突还是夜间 TRUNCATE 造成的锁冲突" --decides "confl_snapshot 远大于 confl_lock 说明是主库清理导致的快照冲突，与夜间 TRUNCATE 无关；confl_lock 占多数则指向夜间 TRUNCATE" --impact "当前结论「多半是快照冲突」可以确认或排除，处置随之定为调 hot_standby_feedback 或回放等待上限，或者错开 TRUNCATE" --param "db_name:String:库名:coredb" --sql-stdin <<'SQL'
SELECT datname, confl_tablespace, confl_lock, confl_snapshot, confl_bufferpin, confl_deadlock
FROM pg_stat_database_conflicts
WHERE datname = '{{db_name}}'
SQL
