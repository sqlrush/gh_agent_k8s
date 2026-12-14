# 标准解:登录主库 → 过程级耗时排名(累计,看不出单次)→ 最近一个整点 WDR 窗口(正好包住今天这次结算)的 Top SQL
# → 昨天同一窗口(快照号 −24)对比 → 语句级累计(拆出 S17 以往每次的平均)→ S17 执行历史里记下的真实计划
# → 此刻的估算计划 → 近 24 小时的对象变更(新建的索引)→ 建索引前那个整点窗口的 Top SQL 与账户明细查询(新索引给谁用)。
# S17 是 INSERT … SELECT:真实计划按 id 从执行历史里取;估算计划把它的查询部分(v_date 换成日期常量)单独送 EXPLAIN。
# 快照号照 snaps 的输出写字面值(最近窗口 9220–9221,每小时一个快照,昨天同一窗口 9196–9197,前一个窗口 9219–9220)
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-primary
python3 /data/config/opencode/skills/gaussdb-topproc/scripts/topproc.py --session {session} --by time --limit 10
python3 /data/config/opencode/skills/gaussdb-wdr/scripts/wdr.py snaps --session {session}
python3 /data/config/opencode/skills/gaussdb-wdr/scripts/wdr.py collect --focus top-sql --session {session} --begin {begin_snap} --end {end_snap}
python3 /data/config/opencode/skills/gaussdb-wdr/scripts/wdr.py collect --focus top-sql --session {session} --begin 9196 --end 9197
python3 /data/config/opencode/skills/gaussdb-slowsql/scripts/slowsql.py --session {session}
python3 /data/config/opencode/skills/gaussdb-explain/scripts/explain.py --session {session} --sql-id 2207341856
python3 /data/config/opencode/skills/gaussdb-explain/scripts/explain.py --session {session} --sql-stdin <<'EOF'
SELECT DATE '2026-12-07', d.acct_no, count(*), sum(t.amount) FROM batch.t_settle_acct d JOIN acct.t_acct_txn t ON t.acct_no = d.acct_no AND trunc(t.txn_date) = DATE '2026-12-07' GROUP BY d.acct_no
EOF
python3 /data/config/opencode/skills/gaussdb-changes/scripts/changes.py --session {session} --hours 24
python3 /data/config/opencode/skills/gaussdb-wdr/scripts/wdr.py collect --focus top-sql --session {session} --begin 9219 --end 9220
python3 /data/config/opencode/skills/gaussdb-sqltune/scripts/sqltune.py --session {session} 3780251196
