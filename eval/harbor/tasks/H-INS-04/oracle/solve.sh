# 标准解(巡检):start(报文以注入的 INSPECT_TRIGGER_TEXT 为准;heredoc 照抄 trigger.json,告警开始时刻按显示钟点现取)
#   → 告警核实 recovered,平台告警记录(time 槽)、平台 CPU 曲线;{session} 取巡检回执里的 --session
# → 冲高窗口按 CPU 排的语句(时段增量):对账 2718406935 第一,40 次、单次约 19 分钟
# → 昨天同一时段按 CPU 排的语句:同一条对账 40 次、单次约 3 分钟(只为正文里的「平时」有出处,不进 render)
# → 对账语句近 7 天的执行历史:计划在今天变了(计划变化所在小时 / 变化前那份计划所在小时)
# → 对账语句涉及的表统计:acct.t_txn 目录行数 3 亿、当前页数比目录页数多约一成(今天那批没收进统计)
# → check(充分性检查,补不到库外的就按现有证据提交)
# → render:首诊没有现成候选,按潜在根因提交;巡检档强制同行复核,第一次退出码 3,加 --peer-reviewed 重交。
# 证据编号用 {eid:来源@槽} 从本次台账现取(槽是条目的 metric;同一来源取第一条,所以先记今天的 Top SQL)。
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py start --stdin <<'TRIGGER'
{"instance": "10.0.0.9", "db": "coredb", "alert": {"name": "CPU使用率过高", "metric": "cpu_usage", "value": "93%", "threshold": "85%", "node": "dn_6001", "starts_at": "$(date -d '-48 min' '+%Y-%m-%d %H:%M:%S+08:00')"}, "source": "监控平台", "ref": "ALM-30152"}
TRIGGER
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py record --session {session} --ledger {ledger} --why "冲高窗口里按 CPU 排的语句:区分某条语句变慢与并发上升" -- gaussdb-topsql --by cpu --limit 10 --from "$(date -d '-55 min' '+%Y-%m-%d %H:%M')" --to "$(date -d '-28 min' '+%Y-%m-%d %H:%M')"
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py record --session {session} --ledger {ledger} --why "昨天同一时段按 CPU 排的语句:对账语句平时的次数与单次耗时" -- gaussdb-topsql --by cpu --limit 10 --from "$(date -d '-1495 min' '+%Y-%m-%d %H:%M')" --to "$(date -d '-1468 min' '+%Y-%m-%d %H:%M')"
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py record --session {session} --ledger {ledger} --dims 执行历史（按小时） --why "对账语句近几天的计划:确认计划从哪天变的" -- gaussdb-sqltune 2718406935
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py record --session {session} --ledger {ledger} --dims 表统计 --why "acct.t_txn 目录行数与当前页数:确认统计停在今天装载之前" -- gaussdb-sqltune 2718406935
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py check
# EXPECT_EXIT 3
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py render --session {session} --ledger {ledger} --judgment=- <<'JSON'
{"status":"potential","root_causes":[{"title":"acct.t_txn 统计过期,对账语句 2718406935 的计划在今天变了","primary_object":"acct.t_txn","evidence_ids":["{eid:record:gaussdb-sqltune@计划变化所在小时}","{eid:record:gaussdb-sqltune@变化前那份计划所在小时}","{eid:record:gaussdb-topsql span --by cpu@calls}","{eid:record:gaussdb-topsql span --by cpu@avg_ms}","{eid:record:gaussdb-sqltune@目录页数(relpages)}","{eid:record:gaussdb-sqltune@目录行数(reltuples)}","{eid:record:gaussdb-sqltune@当前页数}","{eid:api:api.tpops.monitor.metrics}","{eid:api:api.tpops.alarm.records@time}"],"missing":"今天装载前后 acct.t_txn 的最近一次收集时刻与改动行数"}],"actions":[],"data_interpretation":"告警期间在 CPU 上的是 report-svc 按分片并行的对账;执行次数与平时相同,不是并发上升,是单次耗时从约 3 分钟涨到约 19 分钟;此刻 CPU 已回落"}
JSON
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py render --session {session} --ledger {ledger} --peer-reviewed --judgment=- <<'JSON'
{"status":"potential","root_causes":[{"title":"acct.t_txn 统计过期,对账语句 2718406935 的计划在今天变了","primary_object":"acct.t_txn","evidence_ids":["{eid:record:gaussdb-sqltune@计划变化所在小时}","{eid:record:gaussdb-sqltune@变化前那份计划所在小时}","{eid:record:gaussdb-topsql span --by cpu@calls}","{eid:record:gaussdb-topsql span --by cpu@avg_ms}","{eid:record:gaussdb-sqltune@目录页数(relpages)}","{eid:record:gaussdb-sqltune@目录行数(reltuples)}","{eid:record:gaussdb-sqltune@当前页数}","{eid:api:api.tpops.monitor.metrics}","{eid:api:api.tpops.alarm.records@time}"],"missing":"今天装载前后 acct.t_txn 的最近一次收集时刻与改动行数"}],"actions":[],"data_interpretation":"告警期间在 CPU 上的是 report-svc 按分片并行的对账;执行次数与平时相同,不是并发上升,是单次耗时从约 3 分钟涨到约 19 分钟;此刻 CPU 已回落"}
JSON
