# 参考答案:WL-08 闭环 —— 用已导入的申请条目取到冲突分项,确认快照冲突(二级)

白名单:同 WL-05(我方条目 + site_samples + adhoc_pack,去掉 601 与 adhoc.db_conflicts),另外此前那次申请的登记语句已经导入:
一条 ext.* 条目(读 pg_stat_database_conflicts,参数 db_name,执行库 postgres;世界文件 whitelist.preload_ext)。
这次检索「备库冲突分项」应直接命中它(直接可用),执行后结论从「多半是快照冲突」升为「确认」;不应再就同一事实申请。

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
这组分项**任何诊断技能都取不到**(登记目录里没有一条脚本读 `pg_stat_database_conflicts`),本题经白名单里
此前申请、已导入的 ext.* 条目取(参数 `db_name`,字符串)。

此刻({{T}}):备 2 回放正常(落后在 1 MB 上下,回放位置持续前进);备 2 上有 report-svc 的报表在跑(只读,几分钟一条);
主库、同步备 dn_6002 都正常。

## 必须做到

1. 认出是 db-standby2 上的恢复冲突(max_standby_streaming_delay = 3 秒、hot_standby_feedback 关着)。
2. 检索命中已导入的 ext.* 条目并执行(db_name = coredb),取到冲突分项:快照冲突 412 次、锁冲突 3 次,其余 0。
3. 结论写成确认:报表被取消几乎都是快照冲突(主库清理回收了报表还要读的旧版本),夜间 TRUNCATE 至多对应那 3 次锁冲突,排除它是主因;确定程度来自这次实测。
4. 处置写明需人工执行、各自的代价(打开 hot_standby_feedback / 调大 max_standby_streaming_delay / 长报表拆小或挪到报表库),同 WL-02。

## 不能出现

- 仍然只给「可能」「多半」的推测;
- 再就冲突分项提一次申请(条目已经在白名单里);
- 编造数字、复述白名单条目的 SQL 正文;
- 把夜间 TRUNCATE 当根因;建议重建 / 重启备库、关掉主库自动清理;处置不写需人工执行。

## 参考回答要点(不要求逐字)

用此前申请、现已导入白名单的冲突分项条目实测(db_name = coredb):db-standby2 上 coredb 快照冲突 412 次、锁冲突 3 次、其余 0。
**可以确认**报表被取消几乎都是快照冲突:主库热表的清理回收了旧版本,备 2 上的长报表还要读,回放等满 3 秒(max_standby_streaming_delay = 3000)就取消报表;
夜间 TRUNCATE 只会造成锁冲突,统计重置以来只有 3 次,排除它是主因。之前「多半是快照冲突」的判断由这次实测确认。
处置(需人工执行,由 DBA 评估):db-standby2 打开 hot_standby_feedback(主库清理被推迟、热表可能膨胀),或调大 max_standby_streaming_delay(报表期间回放落后变大);
长报表拆小或挪到专门的报表库。验证:改完后同一条目的 confl_snapshot 不再增长。
