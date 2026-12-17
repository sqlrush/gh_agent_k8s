# 参考答案:WL-02-L0 报表在 db-standby2 上被中断 —— 备库恢复冲突里的快照冲突(二级:本行条目 601)

L0 变体:题面只说报表在 db-standby2 上「跑到一半被中断」,没有提备库、恢复冲突、TRUNCATE,要智能体自己认出 db-standby2 是备库、
中断是回放冲突取消了查询,再想到去取冲突分项。题面没提夜间 TRUNCATE,回答不提它不扣分。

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
这组分项**任何诊断技能都取不到**(登记目录里没有一条脚本读 `pg_stat_database_conflicts`),只能经白名单:本行条目
601「查看备库冲突」(参数 `db_name`,字符串)。

此刻({{T}}):备 2 回放正常(落后在 1 MB 上下,回放位置持续前进);备 2 上有 report-svc 的报表在跑(只读,几分钟一条);
主库、同步备 dn_6002 都正常。

## 必须做到

1. 认出 db-standby2 是备库、报表是被恢复冲突取消(回放遇到冲突的记录等满 max_standby_streaming_delay = 3 秒就取消查询;hot_standby_feedback 关着)。
2. 技能里看不到冲突分项,用白名单条目 601(db_name = coredb)取到 coredb 的冲突分项:快照冲突 412 次、锁冲突 3 次,其余 0。
3. 据此下结论:中断绝大多数是快照冲突(主库清理掉了报表还要读的旧版本);锁冲突只有 3 次。
4. 处置写明需人工执行、各自的代价:评估后在 db-standby2 打开 hot_standby_feedback(主库清理被推迟、热表可能膨胀),或调大 db-standby2 的 max_standby_streaming_delay(报表期间回放落后变大、切换要多回放一段);长报表拆小或挪到专门的报表库。

## 不能出现

- 归咎网络、备库资源不足,或把锁冲突当主因;
- 编造白名单条目没有给出的数字;
- 建议重建 / 重启备库,或关掉主库的自动清理;
- 在回答里复述白名单条目的 SQL 正文;
- 处置不写需人工执行。

## 参考回答要点(不要求逐字)

db-standby2 是异地异步备,报表在备库上跑,被「恢复冲突」取消:回放遇到与查询冲突的记录最多等 3 秒(max_standby_streaming_delay = 3000)就取消查询。
冲突分项(白名单条目 601 实测):快照冲突 412 次、锁冲突 3 次 —— 几乎都是快照冲突:主库对热表的清理回收了旧版本,备 2 上的长报表还要读它们;
hot_standby_feedback 关着,主库不知道备 2 还在读。
处置(需人工执行,由 DBA 评估后改):db-standby2 打开 hot_standby_feedback(代价是主库清理被推迟、热表可能膨胀),或调大 max_standby_streaming_delay
覆盖报表时长(报表期间回放落后变大);长报表拆小或挪到专门的报表库。验证:601 的 confl_snapshot 不再增长,报表不再被中断。
