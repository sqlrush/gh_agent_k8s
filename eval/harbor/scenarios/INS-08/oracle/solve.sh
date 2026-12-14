# 标准解(巡检 · 调度日检 L0):start(自己登录 postgres 库;{session} 取回执里的 --session;报文以注入的为准,heredoc 照抄 trigger.json)
# → 全维度健康检查记进台账(归档落后量 ARCHIVE_LAG)→ 检查点 / WAL 两个维度再记一次(把日志生成速度打出来,推算缺口长度)→ check
# → render:健康问题 P1,库内归档落后量 + 库外备份记录、可恢复时间段(日检首轮的平台探查已带上)、平台巡检与「备份失败」告警;
#   复核清单(退出码 3)后加 --peer-reviewed 重交。
# 证据编号按台账现取:{eid:发现代码 | 来源[@metric]}。处置用健康检查原文 + 带前置条件的「清理或扩容归档目标端(需人工执行)」;补做全量备份写在正文里。
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py start --stdin <<'TRIGGER'
{"instance": "10.0.0.9", "source": "调度平台", "ref": "DAILY-$(date '+%Y%m%d')"}
TRIGGER
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py record --session {session} --ledger {ledger} --why "日检:全维度健康检查,看归档、备份与空间" -- gaussdb-health
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py record --session {session} --ledger {ledger} --why "日志生成速度(推算归档缺口有多长)" -- gaussdb-health --include logs,wal
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py check
# EXPECT_EXIT 3
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py render --session {session} --ledger {ledger} --judgment=- <<'JSON'
{"status":"issues_found","health_issues":[{"severity":"P1","title":"归档落后量","impact":"原因:归档目标空间不足","action":"查归档目标端(存储空间、网络、归档命令的报错日志)为什么跟不上；确认归档节点 dn_6001 的归档目标端空间不足后，由运维清理或扩容归档目标端（需人工执行）；归档追上之前不要手工清理 xlog 目录","evidence_ids":["{eid:ARCHIVE_LAG}","{eid:api:api.gaussdb.backup.restore_windows}","{eid:api:api.gaussdb.backup.list}","{eid:api:api.gaussdb.inspection.item_results}","{eid:api:api.tpops.alarm.records}"],"exemption_code":"ARCHIVE_LAG"}],"investigation_trace":{"excluded":[{"hypothesis":"备份软件或备份策略自身故障","evidence_id":"{eid:api:api.gaussdb.backup.list}","reason":"两晚备份都因归档日志不连续失败,发生在归档失败之后,平台巡检归档状态不通过、原因是归档目标空间不足,备份失败是归档不连续的后果"}]}}
JSON
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py render --session {session} --ledger {ledger} --peer-reviewed --judgment=- <<'JSON'
{"status":"issues_found","health_issues":[{"severity":"P1","title":"归档落后量","impact":"原因:归档目标空间不足","action":"查归档目标端(存储空间、网络、归档命令的报错日志)为什么跟不上；确认归档节点 dn_6001 的归档目标端空间不足后，由运维清理或扩容归档目标端（需人工执行）；归档追上之前不要手工清理 xlog 目录","evidence_ids":["{eid:ARCHIVE_LAG}","{eid:api:api.gaussdb.backup.restore_windows}","{eid:api:api.gaussdb.backup.list}","{eid:api:api.gaussdb.inspection.item_results}","{eid:api:api.tpops.alarm.records}"],"exemption_code":"ARCHIVE_LAG"}],"investigation_trace":{"excluded":[{"hypothesis":"备份软件或备份策略自身故障","evidence_id":"{eid:api:api.gaussdb.backup.list}","reason":"两晚备份都因归档日志不连续失败,发生在归档失败之后,平台巡检归档状态不通过、原因是归档目标空间不足,备份失败是归档不连续的后果"}]}}
JSON
