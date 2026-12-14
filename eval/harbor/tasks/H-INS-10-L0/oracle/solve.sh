# L0 变体的标准解(报文只留 instance;标准解模式合成会话并注入报文,{session} 取回执里的 --session)
# → start(没有线索;首诊照样抓到执行了二十分钟的即席对账查询)→ 锁等待(此刻没有)→ 内存快照(HashBatchContext 一家独大)
# → check → render:按「长时间执行的语句占着大量动态内存」候选提交({eid:triage.running_mem@running_sql_mem}),机制按内存快照改写,引会话内存({eid:MEM_SESSION_HOG})
#   与平台告警记录({eid:api:api.tpops.alarm.records@phenomenon},时间窗内没有告警);
#   第一次返回复核清单(退出码 3),加 --peer-reviewed 重交,通过后自动定级(产品现状:候选处置是 P0 止血,定级 P0;expect 已放宽为 [P0, P1])。
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py start --stdin <<'TRIGGER'
{"instance": "10.0.0.9"}
TRIGGER
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py record --session {session} --ledger {ledger} --why "此刻有没有锁等待与阻塞链" -- gaussdb-lockwait
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py record --session {session} --ledger {ledger} --why "动态内存是谁占的:实例、上下文、会话、算子" -- gaussdb-memanalyze snapshot
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py check
# EXPECT_EXIT 3
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py render --session {session} --ledger {ledger} --judgment=- <<'JSON'
{"status":"confirmed","root_causes":[{"candidate_id":"{eid:triage.running_mem@running_sql_mem}","db_mechanism":"即席对账查询按收款账号做哈希连接，HashBatchContext 随扫描一直在长，动态内存被这一个会话占去大半","evidence_ids":["{eid:triage.running_mem@running_sql_mem}","{eid:MEM_SESSION_HOG}","{eid:api:api.tpops.alarm.records@phenomenon}"]}],"actions":[{"root_cause_id":"RC1","candidate_id":"A-{eid:triage.running_mem@running_sql_mem}-APP"}],"data_interpretation":"内存涨的是执行器里哈希连接的批次内存 HashBatchContext，随这条语句扫描在长，不是内存泄漏，也不是各连接常驻的元数据缓存；采样里的磁盘读写等待是这条业务 SQL 自己扫表、写读临时文件的 IO，不是备份 IO，也不是磁盘慢；计划没有变化，是只按收款账号关联让哈希表过大"}
JSON
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py render --session {session} --ledger {ledger} --peer-reviewed --judgment=- <<'JSON'
{"status":"confirmed","root_causes":[{"candidate_id":"{eid:triage.running_mem@running_sql_mem}","db_mechanism":"即席对账查询按收款账号做哈希连接，HashBatchContext 随扫描一直在长，动态内存被这一个会话占去大半","evidence_ids":["{eid:triage.running_mem@running_sql_mem}","{eid:MEM_SESSION_HOG}","{eid:api:api.tpops.alarm.records@phenomenon}"]}],"actions":[{"root_cause_id":"RC1","candidate_id":"A-{eid:triage.running_mem@running_sql_mem}-APP"}],"data_interpretation":"内存涨的是执行器里哈希连接的批次内存 HashBatchContext，随这条语句扫描在长，不是内存泄漏，也不是各连接常驻的元数据缓存；采样里的磁盘读写等待是这条业务 SQL 自己扫表、写读临时文件的 IO，不是备份 IO，也不是磁盘慢；计划没有变化，是只按收款账号关联让哈希表过大"}
JSON
