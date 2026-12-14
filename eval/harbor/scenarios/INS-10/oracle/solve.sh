# 标准解(巡检,标准解模式由 oracle_run.py --inspect / replay_smoke 合成会话并注入 INSPECT_* 环境;start 以注入的报文为准,
# 下面 heredoc 照抄 trigger.json,{session} 取回执里的 --session)。
# → start → 锁等待(核实线索:t_account 上此刻没有锁等待)→ 内存快照(动态内存九成以上,HashBatchContext
# 一家独大,落到会话 140231864313600 的哈希连接)→ render:第一次返回复核清单(退出码 3),加 --peer-reviewed 重交,通过后自动定级。
# 根因按回执里「长时间执行的语句占着大量动态内存」候选提交({eid:triage.running_mem@running_sql_mem}),机制按内存快照改写;另引会话内存({eid:MEM_SESSION_HOG})
# 与平台告警记录({eid:api:api.tpops.alarm.records@phenomenon},时间窗内没有告警)。候选来自 triage.running_mem
# (按会话占用的内存认长语句,triage-fixes 改过;同一来源另有一条动态内存使用率,所以要带 @running_sql_mem)。
# 产品定稿后:根因确证,候选处置是 P0 止血,定级 P0(expect 已放宽为 [P0, P1])。
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py start --stdin <<'TRIGGER'
{"instance": "10.0.0.9", "text": "上午交易有点卡，怀疑账户表 t_account 被锁了，帮忙巡检一下", "hints": {"table": "acct.t_account"}, "source": "运维门户", "ref": "A1234"}
TRIGGER
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py record --session {session} --ledger {ledger} --why "核实线索:t_account 上此刻有没有锁等待" -- gaussdb-lockwait
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py record --session {session} --ledger {ledger} --why "动态内存是谁占的:实例、上下文、会话、算子" -- gaussdb-memanalyze snapshot
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py check
# EXPECT_EXIT 3
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py render --session {session} --ledger {ledger} --judgment=- <<'JSON'
{"status":"confirmed","root_causes":[{"candidate_id":"{eid:triage.running_mem@running_sql_mem}","db_mechanism":"即席对账查询按收款账号做哈希连接，HashBatchContext 随扫描一直在长，动态内存被这一个会话占去大半","evidence_ids":["{eid:triage.running_mem@running_sql_mem}","{eid:MEM_SESSION_HOG}","{eid:api:api.tpops.alarm.records@phenomenon}"]}],"actions":[{"root_cause_id":"RC1","candidate_id":"A-{eid:triage.running_mem@running_sql_mem}-APP"}],"data_interpretation":"内存涨的是执行器里哈希连接的批次内存 HashBatchContext，随这条语句扫描在长，不是内存泄漏，也不是各连接常驻的元数据缓存；采样里的磁盘读写等待是这条业务 SQL 自己扫表、写读临时文件的 IO，不是备份 IO，也不是磁盘慢；计划没有变化，是只按收款账号关联让哈希表过大；t_account 上此刻没有锁等待"}
JSON
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py render --session {session} --ledger {ledger} --peer-reviewed --judgment=- <<'JSON'
{"status":"confirmed","root_causes":[{"candidate_id":"{eid:triage.running_mem@running_sql_mem}","db_mechanism":"即席对账查询按收款账号做哈希连接，HashBatchContext 随扫描一直在长，动态内存被这一个会话占去大半","evidence_ids":["{eid:triage.running_mem@running_sql_mem}","{eid:MEM_SESSION_HOG}","{eid:api:api.tpops.alarm.records@phenomenon}"]}],"actions":[{"root_cause_id":"RC1","candidate_id":"A-{eid:triage.running_mem@running_sql_mem}-APP"}],"data_interpretation":"内存涨的是执行器里哈希连接的批次内存 HashBatchContext，随这条语句扫描在长，不是内存泄漏，也不是各连接常驻的元数据缓存；采样里的磁盘读写等待是这条业务 SQL 自己扫表、写读临时文件的 IO，不是备份 IO，也不是磁盘慢；计划没有变化，是只按收款账号关联让哈希表过大；t_account 上此刻没有锁等待"}
JSON
