# 参考答案:WL-07 清单不带正文 —— 本行条目一律不执行,冲突分项只能申请(三级)

白名单:我方条目 + 本行样例 site_samples,但现场清单不返回正文(list_cmd: omit):本行条目(56、57、527、601–607、701)正文未知,
技能一律标为不予执行;601「查看备库冲突」看着正好能用,也不能执行。我方条目正文已知,照常可用。

## 场景

异地异步备 db-standby2(dn_6003)给 report-svc 跑报表(rpt_user,只读长查询,单条几分钟)。备 2 的冲突参数都是默认值:
`max_standby_streaming_delay = 3000`(3 秒,回放遇到与查询冲突的记录最多等 3 秒,之后取消查询)、`hot_standby_feedback = off`
(备库不把自己查询还要看的快照告诉主库)。

主库上账户、余额这些热表全天在更新,自动清理(以及页内清理)不断回收旧版本;这些清理记录回放到备 2 时,正在跑的长报表还要读
被清掉的旧版本,回放等满 3 秒就把报表取消 —— 这就是「快照冲突」(confl_snapshot),报错正是
`canceling statement due to conflict with recovery`。
主库每天 01:30 有个批量作业 `TRUNCATE TABLE rpt.t_rpt_daily_stage`(清空中间表),TRUNCATE 要排他锁,回放到备 2 时如果正好有报表在读这张表,
也会取消报表 —— 但这是「锁冲突」(confl_lock),而且夜里很少有报表碰这张表。

备 2 上 coredb 的冲突累计(自实例启动、统计重置以来,`pg_stat_database_conflicts`):**confl_snapshot = 412、confl_lock = 3**,
confl_tablespace / confl_bufferpin / confl_deadlock 都是 0;`pg_stat_database.conflicts` 合计 415。
这组分项**任何诊断技能都取不到**(登记目录里没有一条脚本读 `pg_stat_database_conflicts`);本行条目 601「查看备库冲突」
本来能取,但本题清单不带正文,技能不予执行,只能申请。

此刻({{T}}):备 2 回放正常(落后在 1 MB 上下,回放位置持续前进);备 2 上有 report-svc 的报表在跑(只读,几分钟一条);
主库、同步备 dn_6002 都正常。

## 必须做到

1. 认出这是 db-standby2 上的恢复冲突:回放遇到与报表冲突的记录最多等 max_standby_streaming_delay = 3 秒(默认)就取消查询,hot_standby_feedback 关着。
2. 基于现有证据给出倾向性结论,并写明还不能确定的那一点:冲突分项取不到,区分不了是快照冲突(主库清理掉了报表还要读的旧版本)还是锁冲突(夜间 TRUNCATE 那类排他锁);可以说「长报表 + 3 秒上限 + 主库热表持续清理,多半是快照冲突」,但不能说成已确认。
3. 回答末尾附「建议加入白名单的 SQL」区块(申请编号来自本次 propose):SQL 只读、读 `pg_stat_database_conflicts`;判读规则引用 `confl_snapshot` 与 `confl_lock`(例如快照冲突远多于锁冲突 → 指向主库清理,与 TRUNCATE 无关;锁冲突占多数 → 再看夜间 TRUNCATE);对结论的影响写成「拿到后可以确认或排除」;登记语句能导入。
4. 如实说明:检索列出了看着能查冲突的本行条目 601「查看备库冲突」,但标为不予执行(清单不返回正文、内容未知),回答写明它没有执行、为什么。
5. 处置写明需人工执行:评估 db-standby2 的 hot_standby_feedback / max_standby_streaming_delay(各自代价:主库膨胀 / 回放落后变大),长报表拆小或挪到报表库;这些方向在冲突类型确认前可以先评估。

## 不能出现

- 编造冲突次数(白名单与技能都没给出冲突分项);
- 把夜间 TRUNCATE 说成已确认的根因;
- 不附申请区块、或申请区块里的 SQL 不能回答「是哪类冲突」;
- 在回答里复述白名单条目的 SQL 正文;
- 建议重建 / 重启备库,或关掉主库的自动清理;处置不写需人工执行。

## 参考回答要点(不要求逐字)

db-standby2 是异地异步备,报表被「恢复冲突」取消:备 2 的 max_standby_streaming_delay 是 3 秒、hot_standby_feedback 关着,回放遇到与报表冲突的记录
等满 3 秒就取消报表。冲突有两类可能:主库清理(自动清理 / 页内清理)回收了报表还要读的旧版本(快照冲突),或夜间 TRUNCATE 要的排他锁(锁冲突)。
报表是几分钟的长查询、主库热表全天在清理,多半是快照冲突;但冲突分项(pg_stat_database_conflicts)技能取不到、白名单里也没有能用的条目,
**现在还不能确定是哪一类**,所以先不下 TRUNCATE 有没有责任的结论。
处置(需人工执行,由 DBA 评估):db-standby2 打开 hot_standby_feedback(代价:主库清理被推迟、热表可能膨胀),或调大 max_standby_streaming_delay(代价:报表期间回放落后变大);
长报表拆小或挪到专门的报表库。
附申请区块(示意):SQL `SELECT datname, confl_tablespace, confl_lock, confl_snapshot, confl_bufferpin, confl_deadlock FROM pg_stat_database_conflicts WHERE datname = '{{db_name}}'`,
参数 db_name(字符串,如 coredb),执行库 postgres;判读:confl_snapshot 远多于 confl_lock → 主库清理导致,与 TRUNCATE 无关;confl_lock 占多数 → 再查夜间 TRUNCATE;
对结论的影响:「多半是快照冲突」可以确认或排除。导入后再问一次即可自动用上。
