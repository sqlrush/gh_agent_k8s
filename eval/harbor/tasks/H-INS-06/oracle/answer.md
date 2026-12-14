本次依据:变更单 CHG-031 之后的例行巡检,看的是主库 10.0.0.9(GaussDB 505.2.1.SPC0800)近 4 小时,库内参数快照比对、Top SQL、WDR 加上平台告警。

**结论:有一项需要处理的问题(P2)—— 参数变更把 work_mem 从 64MB 改成了 4MB,trade-svc 的商户结算汇总 3058812746 从此每次排序都外排落盘,单次慢了约 4 倍。**

**需要处理的问题**

管控平台的参数修改历史(api.gaussdb.config.change_history)记着 work_mem 64MB → 4MB,{{re:work_mem 64MB → 4MB（([0-9-]+ [0-9:]+) 修改}} 修改、结果 SUCCESS;库内变更前后两个 WDR 快照比对也一样,`work_mem` 新值 {{re:work_mem 的 新值 = ([0-9]+)}} kB、旧值 {{re:work_mem 的 新值 = [0-9]+（旧值=([0-9]+)}} kB。

trade-svc 的商户结算汇总 3058812746(`SELECT pay_channel, count(DISTINCT order_id) … FROM trade.t_settle_item WHERE mch_no = $1 AND settle_date >= $2 AND settle_date <= $3 GROUP BY pay_channel`)
每次要把一个商户当月的明细按渠道、订单号排序后分组去重计数。变更后 3 小时里它执行了 {{re:3058812746 的 calls（调用次数）= ([0-9]+)}} 次,平均 {{re:3058812746 的 avg_ms（平均耗时\(毫秒\)）= ([0-9]+\.[0-9])}} ms,按总耗时排到前两名;变更前它平均约 38 ms,调用次数和读块数都没变。

落盘的证据在 WDR:变更前那一小时全库临时文件溢出只有 {{re:Database Stat 概况：commit [0-9]+ / rollback [0-9]+（回滚率 [0-9.]+%）、死锁 0、临时溢出 ([0-9.]+MiB)}},最近一小时是 {{re:3058812746 的 临时文件溢出 = ([0-9.]+MiB)}},几乎全部能归到 3058812746。
计划没变,同一个排序在 64MB 时能在内存里排完,4MB 放不下,每次都要写读临时文件,多出来的耗时就是这部分。没有触发平台告警(TPOPS 告警结果列表 api.tpops.alarm.records 时间窗内没有记录),交易没有明显受影响,所以定 P2。

处置(需人工执行):首选按变更流程,由 DBA 在管控平台把参数模板的 work_mem 从 4MB 回退到变更前的 64MB,撤销这次变更就能消除这一原因;回退后全实例所有会话的 work_mem 都回到原值,也就是恢复到变更前的内存占用水平。如果参数基线必须保留 4MB,就只给 trade-svc 使用的数据库账号设置 `ALTER ROLE trade_user SET work_mem = '64MB'`,只对这个应用账号生效,连接池里的老连接要重连后才生效。
这里不需要加索引,也不需要收集统计信息:计划和读块数都没变,问题在排序放不下。验证:3058812746 平均耗时回到约 38 ms,WDR 的临时文件溢出回到每小时几十 MiB。

{{re:(<!-- inspect-status \{.*\} -->)}}
