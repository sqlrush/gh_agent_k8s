# 标准解:登录主库 → 近 24 小时变更(DDL / 统计信息 / 参数)→ 现场采 20 秒 Top SQL(此刻每次耗时与频率)
# → 慢 SQL(按自统计重置以来的累计平均:S1 被此前的快执行摊薄不上榜,冲正核对 B_rev 在榜上)
# → S1 按 sql_id 调优(WDR 小时趋势、当前索引、运行态计划)→ B_rev 的执行历史计划(内层还走以账号打头的那条索引)
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-primary
python3 /data/config/opencode/skills/gaussdb-changes/scripts/changes.py --session {session} --hours 24 --detail
python3 /data/config/opencode/skills/gaussdb-topsql/scripts/topsql.py --session {session} --by time --limit 10 --live-sample 20s
python3 /data/config/opencode/skills/gaussdb-slowsql/scripts/slowsql.py --session {session} --threshold 1000 --limit 20
python3 /data/config/opencode/skills/gaussdb-sqltune/scripts/sqltune.py 1923380457 --session {session}
python3 /data/config/opencode/skills/gaussdb-explain/scripts/explain.py --session {session} --sql-id 1468203957
