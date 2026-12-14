# 标准解:登录主库 → 近 24 小时变更(DDL 只有上线新建的空表;凌晨一批表被收了统计,快照表在其中)
# → 体检(快照表统计 0 行、212480 页 vs 实际 20310000 行、409600 页;三张早间报表在跑、成了长事务)
# → 日终对账 B1 按 sql_id 调优(趋势 357 s → 12221 s;执行历史计划由 Hash Left Join 变成 Nested Loop Left Join,快照表估 1 行)
# → 报表 R1 的运行态计划(同样是嵌套循环)
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-primary
python3 /data/config/opencode/skills/gaussdb-changes/scripts/changes.py --session {session} --hours 24 --detail
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session}
python3 /data/config/opencode/skills/gaussdb-sqltune/scripts/sqltune.py 2650017734 --session {session}
python3 /data/config/opencode/skills/gaussdb-explain/scripts/explain.py --session {session} --pid 140227716114176
