# L0 变体的标准解(报文只留 instance;标准解模式合成会话并注入报文,{session} 取回执里的 --session)
# → start(没有告警可核实;首诊照样抓到阻塞根会话 140213876543232)→ 锁等待记进台账 → check
# → render:按回执的候选组提交(候选编号用 {eid:triage.lock_chain}),另引平台上仍激活的「数据库活跃会话数过高」告警记录凑齐库外来源;
#   第一次返回复核清单(退出码 3),加 --peer-reviewed 重交,通过后自动定级。证据编号都用 {eid:…} 取(候选:triage.lock_chain;告警:api.tpops.alarm.records@phenomenon)。
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py start --stdin <<'TRIGGER'
{"instance": "10.0.0.9"}
TRIGGER
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py record --session {session} --ledger {ledger} --why "阻塞链:分清报表会话持锁与 ALTER 自身谁是根" -- gaussdb-lockwait
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py check
# EXPECT_EXIT 3
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py render --session {session} --ledger {ledger} --judgment=- <<'JSON'
{"status":"confirmed","root_causes":[{"candidate_id":"{eid:triage.lock_chain}","db_mechanism":"空闲事务持锁阻塞后续请求","evidence_ids":["{eid:triage.lock_chain}","{eid:api:api.tpops.alarm.records@phenomenon}"]}],"actions":[{"root_cause_id":"RC1","candidate_id":"A-{eid:triage.lock_chain}-APP"},{"root_cause_id":"RC1","candidate_id":"A-{eid:triage.lock_chain}-DDL"}],"data_interpretation":"约 160 个 order-svc 会话在等 trade.t_order 的表锁，都不在 CPU 上；CPU 没有升高，是锁等待不是 CPU 争用"}
JSON
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py render --session {session} --ledger {ledger} --peer-reviewed --judgment=- <<'JSON'
{"status":"confirmed","root_causes":[{"candidate_id":"{eid:triage.lock_chain}","db_mechanism":"空闲事务持锁阻塞后续请求","evidence_ids":["{eid:triage.lock_chain}","{eid:api:api.tpops.alarm.records@phenomenon}"]}],"actions":[{"root_cause_id":"RC1","candidate_id":"A-{eid:triage.lock_chain}-APP"},{"root_cause_id":"RC1","candidate_id":"A-{eid:triage.lock_chain}-DDL"}],"data_interpretation":"约 160 个 order-svc 会话在等 trade.t_order 的表锁，都不在 CPU 上；CPU 没有升高，是锁等待不是 CPU 争用"}
JSON
