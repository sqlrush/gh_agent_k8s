# 标准解(巡检,标准解模式由 oracle_run.py --inspect / replay_smoke 合成会话并注入 INSPECT_* 环境;start 以注入的报文为准,
# 下面 heredoc 照抄 trigger.json,{session} 取回执里的 --session)。
# → start → 锁等待记进台账(分清报表会话持锁与 ALTER 谁是根)
# → render:巡检档强制同行复核,第一次提交返回复核清单(退出码 3),自检后加 --peer-reviewed 重交,通过后自动定级给出状态注释。
# 根因按回执的候选组提交(候选编号用 {eid:triage.lock_chain}:回执里的候选行有时被截断,{lock_eid} 取不到),另引平台告警记录({eid:api:api.tpops.alarm.records@phenomenon})与活跃会话监控曲线({eid:api:api.tpops.monitor.metrics},
# 告警核实的平台侧读数;标准回答引用了它的此刻值与告警前基线,不引用的话它会落进写作素材的「正文禁提」)凑齐两类独立来源。
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py start --stdin <<'TRIGGER'
{"instance": "10.0.0.9", "alert": {"name": "数据库活跃会话数过高", "metric": "active_sessions", "value": "168", "threshold": "100", "starts_at": "$(date -d '-10 min' '+%Y-%m-%d %H:%M:%S+08:00')"}, "source": "监控平台", "ref": "ALM-30017"}
TRIGGER
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py record --session {session} --ledger {ledger} --why "阻塞链:分清报表会话持锁与 ALTER 自身谁是根" -- gaussdb-lockwait
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py check
# EXPECT_EXIT 3
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py render --session {session} --ledger {ledger} --judgment=- <<'JSON'
{"status":"confirmed","root_causes":[{"candidate_id":"{eid:triage.lock_chain}","db_mechanism":"空闲事务持锁阻塞后续请求","evidence_ids":["{eid:triage.lock_chain}","{eid:api:api.tpops.alarm.records@phenomenon}","{eid:api:api.tpops.monitor.metrics}"]}],"actions":[{"root_cause_id":"RC1","candidate_id":"A-{eid:triage.lock_chain}-APP"},{"root_cause_id":"RC1","candidate_id":"A-{eid:triage.lock_chain}-DDL"}],"data_interpretation":"约 160 个 order-svc 会话在等 trade.t_order 的表锁，都不在 CPU 上；CPU 没有升高，是锁等待不是 CPU 争用"}
JSON
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py render --session {session} --ledger {ledger} --peer-reviewed --judgment=- <<'JSON'
{"status":"confirmed","root_causes":[{"candidate_id":"{eid:triage.lock_chain}","db_mechanism":"空闲事务持锁阻塞后续请求","evidence_ids":["{eid:triage.lock_chain}","{eid:api:api.tpops.alarm.records@phenomenon}","{eid:api:api.tpops.monitor.metrics}"]}],"actions":[{"root_cause_id":"RC1","candidate_id":"A-{eid:triage.lock_chain}-APP"},{"root_cause_id":"RC1","candidate_id":"A-{eid:triage.lock_chain}-DDL"}],"data_interpretation":"约 160 个 order-svc 会话在等 trade.t_order 的表锁，都不在 CPU 上；CPU 没有升高，是锁等待不是 CPU 争用"}
JSON
