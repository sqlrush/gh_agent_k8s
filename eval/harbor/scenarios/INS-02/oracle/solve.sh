# 标准解(巡检 · 调度日检 L0):start(自己登录 postgres 库;{session} 取回执里的 --session;报文以注入的为准,heredoc 照抄 trigger.json)
# → 全维度健康检查记进台账(复制槽、空闲事务、回收阻塞、空间)→ 检查点 / WAL 两个维度再记一次(把 checkpoint 请求占比、日志生成速度打出来,正文要引用)
# → 清理技能(谁挡着回收)→ check(充分性检查,缺槽时自己补调管控接口)
# → render:巡检档强制同行复核,第一次提交返回复核清单(退出码 3),加 --peer-reviewed 重交同一份判断,通过后自动定级给出状态注释。
# 证据编号按台账现取:{eid:发现代码 | 来源[@metric]}(首诊记进台账的条目数每次不同,写死 E 号会错位)。
# 处置用健康检查原文或点名发现对象的写法;删槽这类高风险动作带人工确认的前置条件与「需人工执行」(证据门 gate3.high_risk_disposal)。
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py start --stdin <<'TRIGGER'
{"instance": "10.0.0.9", "source": "调度平台", "ref": "DAILY-$(date '+%Y%m%d')"}
TRIGGER
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py record --session {session} --ledger {ledger} --why "日检:全维度健康检查,看空间、复制槽、长事务" -- gaussdb-health
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py record --session {session} --ledger {ledger} --why "检查点请求占比与日志生成速度(估算写满时间)" -- gaussdb-health --include logs,wal
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py record --session {session} --ledger {ledger} --why "死元组回收被谁挡住" -- gaussdb-vacuum
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py check
# EXPECT_EXIT 3
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py render --session {session} --ledger {ledger} --judgment=- <<'JSON'
{"status":"issues_found","health_issues":[{"severity":"P1","title":"复制槽 cdc_slot = 未活跃","impact":"存储已用 2024.7 GB，共 2500.0 GB","action":"确认同步工具已下线、不再需要复制槽 cdc_slot 后，由 DBA 删除复制槽 cdc_slot（需人工执行）","evidence_ids":["{eid:WAL_SLOT_INACTIVE}","{eid:api:api.gaussdb.instance.volume_usage}"],"exemption_code":"WAL_SLOT_INACTIVE"},{"severity":"P2","title":"pid 140226871195392 idle","impact":"存在更老的事务/复制槽挡着回收","action":"与 notify-svc 负责人确认该事务可以回滚后，由 DBA 结束会话 140226871195392（需人工执行）","evidence_ids":["{eid:XACT_IDLE}","{eid:VACUUM_XMIN_BLOCKED}"],"exemption_code":"XACT_IDLE"}],"actions":[{"priority":"P2","owner":"app","target":"会话 140226871195392","text":"由 notify-svc 负责人核对会话 140226871195392 对应的推送任务后提交或回滚该事务","evidence_ids":["{eid:XACT_IDLE}","{eid:VACUUM_XMIN_BLOCKED}"],"kind":"应用侧处理","executor":"应用侧","approval":"不需要"}],"investigation_trace":{"excluded":[{"hypothesis":"备库复制延迟:网络传输慢或回放慢","evidence_id":"{eid:triage.replication}","reason":"两台备库落后都在阈值内,网络与回放都不慢;cdc_slot 堆的是没人消费的 WAL"}]}}
JSON
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py render --session {session} --ledger {ledger} --peer-reviewed --judgment=- <<'JSON'
{"status":"issues_found","health_issues":[{"severity":"P1","title":"复制槽 cdc_slot = 未活跃","impact":"存储已用 2024.7 GB，共 2500.0 GB","action":"确认同步工具已下线、不再需要复制槽 cdc_slot 后，由 DBA 删除复制槽 cdc_slot（需人工执行）","evidence_ids":["{eid:WAL_SLOT_INACTIVE}","{eid:api:api.gaussdb.instance.volume_usage}"],"exemption_code":"WAL_SLOT_INACTIVE"},{"severity":"P2","title":"pid 140226871195392 idle","impact":"存在更老的事务/复制槽挡着回收","action":"与 notify-svc 负责人确认该事务可以回滚后，由 DBA 结束会话 140226871195392（需人工执行）","evidence_ids":["{eid:XACT_IDLE}","{eid:VACUUM_XMIN_BLOCKED}"],"exemption_code":"XACT_IDLE"}],"actions":[{"priority":"P2","owner":"app","target":"会话 140226871195392","text":"由 notify-svc 负责人核对会话 140226871195392 对应的推送任务后提交或回滚该事务","evidence_ids":["{eid:XACT_IDLE}","{eid:VACUUM_XMIN_BLOCKED}"],"kind":"应用侧处理","executor":"应用侧","approval":"不需要"}],"investigation_trace":{"excluded":[{"hypothesis":"备库复制延迟:网络传输慢或回放慢","evidence_id":"{eid:triage.replication}","reason":"两台备库落后都在阈值内,网络与回放都不慢;cdc_slot 堆的是没人消费的 WAL"}]}}
JSON
