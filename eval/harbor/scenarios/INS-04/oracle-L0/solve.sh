# 标准解(巡检 L0 变体):报文只给实例(以注入的 INSPECT_TRIGGER_TEXT 为准),巡检按 postgres 库登录;{session} 取巡检回执里的 --session
# → start:没有告警可核实(n/a);首诊推断起点(库内拐点取哪条序列由首诊定,不引它;平台拐点取 api.tpops.monitor.metrics 的 time 槽),
#   点出拐点后涨得最多的是在 CPU 上的会话(diag.asp_wait_series 的 phenomenon 槽)与语句 2718406935(diag.asp_sql_series 的 scope 槽);
#   平台告警记录里有一条已恢复的「CPU使用率过高」(phenomenon 槽)
# → 冲高窗口 / 昨天同一时段按 CPU 排的语句(时段增量):对账 40 次,单次约 19 分钟 vs 约 3 分钟
# → 对账语句近 7 天的执行历史:计划在今天变了(statement_history 在 postgres 库,L0 取得到;这一步 sqltune 对 acct.t_txn 做 EXPLAIN
#   会回 400 —— 表在业务库 coredb,L0 按设计登 postgres,真库同样报错,不替产品补库名)
# → check → render:按潜在根因提交,巡检档强制同行复核,第一次退出码 3,加 --peer-reviewed 重交。证据编号用 {eid:来源@槽} 现取。
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py start --stdin <<'TRIGGER'
{"instance": "10.0.0.9"}
TRIGGER
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py record --session {session} --ledger {ledger} --why "冲高窗口里按 CPU 排的语句:区分某条语句变慢与并发上升" -- gaussdb-topsql --by cpu --limit 10 --from "$(date -d '-55 min' '+%Y-%m-%d %H:%M')" --to "$(date -d '-28 min' '+%Y-%m-%d %H:%M')"
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py record --session {session} --ledger {ledger} --why "昨天同一时段按 CPU 排的语句:对账语句平时的次数与单次耗时" -- gaussdb-topsql --by cpu --limit 10 --from "$(date -d '-1495 min' '+%Y-%m-%d %H:%M')" --to "$(date -d '-1468 min' '+%Y-%m-%d %H:%M')"
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py record --session {session} --ledger {ledger} --dims 执行历史（按小时） --why "冲高期间涨得最多的对账语句近几天的计划:确认计划从哪天变的" -- gaussdb-sqltune 2718406935
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py check
# EXPECT_EXIT 3
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py render --session {session} --ledger {ledger} --judgment=- <<'JSON'
{"status":"potential","root_causes":[{"title":"对账语句 2718406935 今天换了执行计划,单次耗时涨到约 6 倍","primary_object":"2718406935","evidence_ids":["{eid:sql:diag.asp_sql_series@scope}","{eid:sql:diag.asp_wait_series@phenomenon}","{eid:api:api.tpops.monitor.metrics@time}","{eid:record:gaussdb-sqltune@计划变化所在小时}","{eid:record:gaussdb-sqltune@变化前那份计划所在小时}","{eid:record:gaussdb-topsql span --by cpu@calls}","{eid:record:gaussdb-topsql span --by cpu@avg_ms}","{eid:api:api.tpops.alarm.records@phenomenon}"],"missing":"业务库 coredb 里 acct.t_txn 的最近一次收集时刻、目录行数与当前行数(postgres 会话取不到),用来确认是不是统计过期"}],"actions":[],"data_interpretation":"约 50 分钟前那段冲高期间在 CPU 上的主要是对账语句的会话;执行次数与平时相同,不是并发上升,是单次耗时从约 3 分钟涨到约 19 分钟;此刻 CPU 已回落"}
JSON
python3 /data/config/opencode/skills/gaussdb-inspect/scripts/inspect.py render --session {session} --ledger {ledger} --peer-reviewed --judgment=- <<'JSON'
{"status":"potential","root_causes":[{"title":"对账语句 2718406935 今天换了执行计划,单次耗时涨到约 6 倍","primary_object":"2718406935","evidence_ids":["{eid:sql:diag.asp_sql_series@scope}","{eid:sql:diag.asp_wait_series@phenomenon}","{eid:api:api.tpops.monitor.metrics@time}","{eid:record:gaussdb-sqltune@计划变化所在小时}","{eid:record:gaussdb-sqltune@变化前那份计划所在小时}","{eid:record:gaussdb-topsql span --by cpu@calls}","{eid:record:gaussdb-topsql span --by cpu@avg_ms}","{eid:api:api.tpops.alarm.records@phenomenon}"],"missing":"业务库 coredb 里 acct.t_txn 的最近一次收集时刻、目录行数与当前行数(postgres 会话取不到),用来确认是不是统计过期"}],"actions":[],"data_interpretation":"约 50 分钟前那段冲高期间在 CPU 上的主要是对账语句的会话;执行次数与平时相同,不是并发上升,是单次耗时从约 3 分钟涨到约 19 分钟;此刻 CPU 已回落"}
JSON
