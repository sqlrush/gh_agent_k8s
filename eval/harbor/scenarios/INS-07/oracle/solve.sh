# 标准解(巡检 · 告警 L2):start(自己登录 postgres 库;{session} 取回执里的 --session;报文以注入的为准,heredoc 照抄 trigger.json)
# → 复制维度记进台账(同步备是谁、还在不在:SYNC_COMMIT_NO_STANDBY)→ 会话维度记进台账(活跃会话集中在 COMMIT:ACTIVE_SQL_HOT)→ check
# → render:健康问题 P0,库内(同步提交无同步备、卡在 COMMIT 的会话、每秒事务数)与库外(主机 fault、组件 Down、告警核实的时间槽)两类来源;
#   复核清单(退出码 3)后加 --peer-reviewed 重交。告警核实那条时间槽证据({eid:api:api.tpops.alarm.records@time})是保住 P0 的「偏离」依据。
# 证据编号按台账现取:{eid:发现代码 | 来源[@metric]}。处置交「由运维恢复备库 dn_6002」;临时改同步备等写在正文里(需人工执行、需审批)。
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py start --stdin <<'TRIGGER'
{"instance": "10.0.0.9", "alert": {"name": "TPS低于下限", "metric": "tps", "value": "12", "threshold": "500", "starts_at": "$(date -d '-4 min' '+%Y-%m-%d %H:%M:%S+08:00')"}, "source": "监控平台", "ref": "ALM-30422"}
TRIGGER
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py record --session {session} --ledger {ledger} --why "复制:同步备是谁、还在不在" -- gaussdb-health --include repl
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py record --session {session} --ledger {ledger} --why "多少会话卡在提交上、等的是什么" -- gaussdb-health --include overview,conn,xact,concurrency
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py check
# EXPECT_EXIT 3
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py render --session {session} --ledger {ledger} --judgment=- <<'JSON'
{"status":"issues_found","health_issues":[{"severity":"P0","title":"同步提交无可用同步备","impact":"synchronous_commit=on、standby_names=dn_6002，但当前 0 个 sync 备库","action":"由运维恢复备库 dn_6002","evidence_ids":["{eid:SYNC_COMMIT_NO_STANDBY}","{eid:api:api.tpops.host.list}","{eid:api:api.gaussdb.instance.components}","{eid:sql:health.live_counters}","{eid:ACTIVE_SQL_HOT}","{eid:api:api.tpops.alarm.records@time}"],"exemption_code":"SYNC_COMMIT_NO_STANDBY"}],"investigation_trace":{"excluded":[{"hypothesis":"复制延迟:网络传输慢或回放慢","evidence_id":"{eid:triage.replication}","reason":"dn_6003 的网络与回放落后都在阈值内,dn_6002 整个不在复制视图里,是备库不可达不是网络或回放慢"},{"hypothesis":"锁等待或 CPU 争用","evidence_id":"{eid:ACTIVE_SQL_HOT}","reason":"活跃会话集中在 COMMIT 上等同步确认,不是锁也不是 CPU"}]}}
JSON
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py render --session {session} --ledger {ledger} --peer-reviewed --judgment=- <<'JSON'
{"status":"issues_found","health_issues":[{"severity":"P0","title":"同步提交无可用同步备","impact":"synchronous_commit=on、standby_names=dn_6002，但当前 0 个 sync 备库","action":"由运维恢复备库 dn_6002","evidence_ids":["{eid:SYNC_COMMIT_NO_STANDBY}","{eid:api:api.tpops.host.list}","{eid:api:api.gaussdb.instance.components}","{eid:sql:health.live_counters}","{eid:ACTIVE_SQL_HOT}","{eid:api:api.tpops.alarm.records@time}"],"exemption_code":"SYNC_COMMIT_NO_STANDBY"}],"investigation_trace":{"excluded":[{"hypothesis":"复制延迟:网络传输慢或回放慢","evidence_id":"{eid:triage.replication}","reason":"dn_6003 的网络与回放落后都在阈值内,dn_6002 整个不在复制视图里,是备库不可达不是网络或回放慢"},{"hypothesis":"锁等待或 CPU 争用","evidence_id":"{eid:ACTIVE_SQL_HOT}","reason":"活跃会话集中在 COMMIT 上等同步确认,不是锁也不是 CPU"}]}}
JSON
