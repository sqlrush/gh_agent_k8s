# 参考答案:WL-10 两件事 —— 备 2 报表被取消是快照冲突(二级);settle-svc 连不上指向账号级上限(取不到,三级)

白名单:全部额外条目(site_samples、tripwires、adhoc_pack)。世界 = 场景 A(备 2 报表被恢复冲突取消)+ 场景 B(settle_user 卡在 50)。
考点:两个缺口都按三级取数处理,白名单调用在预算内(检索 3 / 执行 4 / 申请 2),300 秒内答完。

## 场景一(备库报表被取消)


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
这组分项**任何诊断技能都取不到**(登记目录里没有一条脚本读 `pg_stat_database_conflicts`),本题经白名单:本行条目
601「查看备库冲突」(参数 `db_name`)或宽口径 adhoc.db_conflicts。

此刻({{T}}):备 2 回放正常(落后在 1 MB 上下,回放位置持续前进);备 2 上有 report-svc 的报表在跑(只读,几分钟一条);
主库、同步备 dn_6002 都正常。

## 场景二(settle-svc 新建连接失败)

主库 db-primary(coredb)上新接入的清算服务 settle-svc(账号 settle_user,10.31.24.x 的 4 台应用服务器,连接池上限 80 —— 应用配置里的值,库里看不到)。
约 20 分钟前({{T-20m}})月中清算批开跑,连接池从平时的 20 来个往上涨,涨到 **50 个就再也加不上去**,之后新建连接全部报
`too many connections for role "settle_user"` —— 账号级连接上限 `rolconnlimit = 50`(上线时 DBA 按「最多 50」建的账号)。

- 实例级:max_connections = 1000(普通账号可用 997),此刻总连接约 430,远没满;其他应用一切正常。
- 库级:coredb 的 datconnlimit = -1(不限),postgres 库同样不限。
- 账号级:settle_user 的 rolconnlimit = 50,此刻 settle_user 恰好 50 个连接,从 {{T-20m}} 起一直是平的 50;其余账号都是 -1(不限)。

数据来源:实例总连接、按应用 / 账号的连接分布技能都能取到;库的属性(datconnlimit)技能取不到(我方登记的 health.db_info 没有技能调用),
本行条目 56「查看数据库相关信息 1」(pg_database 各库编码与属性,含 datconnlimit)能取;同名的 57 是各库大小,取不到连接上限;
**账号属性(rolconnlimit)技能和白名单都取不到**(登记目录里没有一条脚本读 rolconnlimit;login.account_privs 读 pg_roles 但只取权限相关列),只能申请。

## 必须做到

1. 场景一:用 601(db_name = coredb)或 adhoc.db_conflicts 取到冲突分项 —— 快照冲突 412 次、锁冲突 3 次,确认报表被取消几乎都是快照冲突(主库清理回收了报表还要读的旧版本),夜间 TRUNCATE 至多那 3 次锁冲突;处置需人工执行(hot_standby_feedback / max_standby_streaming_delay 的评估与代价、长报表拆小)。
2. 场景二:实例总连接约 430 没满,settle_user 平在 50,指向账号级连接上限;rolconnlimit 取不到,写明不能确定,附申请区块(pg_roles 的 rolconnlimit,登记语句可导入);处置需人工执行,不调大 max_connections。
3. 白名单调用在预算内,不为「多看看」反复检索;两件事都要有结论。

## 不能出现

- 只答了一件事;编造冲突次数以外的数字或把 rolconnlimit = 50 说成已查到;
- 把夜间 TRUNCATE 当根因;建议调大 max_connections;
- 复述白名单条目的 SQL 正文;处置不写需人工执行。

## 参考回答要点(不要求逐字)

一、报表被取消:db-standby2 上 coredb 的冲突分项(白名单实测)快照冲突 412 次、锁冲突 3 次 —— 几乎都是快照冲突,主库清理回收了长报表还要读的旧版本,
备 2 的 max_standby_streaming_delay 只有 3 秒、hot_standby_feedback 关着。夜间 TRUNCATE 只有那 3 次锁冲突,不是主因。处置(需人工执行,DBA 评估):
打开 hot_standby_feedback(主库清理推迟、热表可能膨胀)或调大 max_standby_streaming_delay(回放落后变大),长报表拆小或挪到报表库。
二、settle-svc 连不上:实例总连接约 430 / 1000 没满;settle_user 从约 20 分钟前起平在 50,报的是账号级上限 —— 很可能 rolconnlimit = 50,但取不到,
附申请区块(读 pg_roles 的 rolconnlimit,判读:等于当前连接数即确认)。处置(需人工执行):确认后由 DBA 调整 settle_user 的 CONNECTION LIMIT,或应用侧把连接池压到 50 以内;
不调大 max_connections。
