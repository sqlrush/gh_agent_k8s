**结论:内存是会话 140231864313600(report-svc / rpt_user)正在跑的一条即席对账查询占的(unique_sql_id 2846113907)—— 它的哈希连接把哈希表建在内存里,随扫描一直在长。这不是内存泄漏,也不是连接多或配置的问题。**

- 走势:连续 6 次采样(每 5 秒一次),动态内存 {{re:采样序列（dynamic_used_memory, MB）：([0-9]+),}} MB → {{re:(?m)采样序列（dynamic_used_memory, MB）：(?:[0-9]+, )*([0-9]+)$}} MB,一直在涨;
  技能把它判成 flat 是按百分比算的,看原始序列每次都在加六七十 MB。
- 实例内存(快照):动态内存 {{re:实时快照[\s\S]*?动态内存 ([0-9.]+) GB / [0-9.]+ GB（}} GB / {{re:实时快照[\s\S]*?动态内存 [0-9.]+ GB / ([0-9.]+) GB（}} GB,
  使用率 {{re:实时快照[\s\S]*?动态内存 [0-9.]+ GB / [0-9.]+ GB（([0-9.]+)%）}}%,历史峰值就是此刻;进程已用 {{re:实时快照[\s\S]*?\| process_used_memory \| ([0-9.]+) GB \|}} GB,
  共享内存 {{re:实时快照[\s\S]*?\| shared_used_memory \| ([0-9.]+) GB \|}} GB(启动时分配,不随负载变)。
- 按上下文汇总:`HashBatchContext`(哈希连接的批次内存)已用 {{re:该 context 已用 ([0-9.]+) GB}} GB,占全部会话上下文内存的 {{re:context HashBatchContext 占比 \| ([0-9.]+)% \|}}%;
  其余是各连接常驻的元数据缓存、计划缓存(LocalSysCacheTopMemoryContext、CachedPlan 等),每个连接几 MB,属正常。
- 按会话:会话 {{re:([0-9]+\.140231864313600)}}(rpt_user@report-svc,active)已用 {{re:实时快照[\s\S]*?\| [0-9]+\.140231864313600 \|(?: [0-9]+ \|)? rpt_user \| report-svc \| active \|(?: [^|]*（自[^|]*\|)? ([0-9.]+) GB \|}} GB、
  峰值 {{re:实时快照[\s\S]*?\| [0-9]+\.140231864313600 \|(?: [0-9]+ \|)? rpt_user \| report-svc \| active \|(?: [^|]*（自[^|]*\|)? [0-9.]+ GB \| ([0-9.]+) GB \|}} GB —— 峰值等于当前值,说明它一直在长;
  第二名是 batch-svc 的网点日汇总会话,只有 {{re:实时快照[\s\S]*?\| [0-9]+\.140229417969408 \|(?: [0-9]+ \|)? batch_user \| batch-svc \| active \|(?: [^|]*（自[^|]*\|)? ([0-9]+) MB \|}} MB。
- 按算子:这个会话正在执行 unique_sql_id 2846113907,内存几乎全在哈希连接,{{re:哈希连接 ([0-9.]+) GB（HashBatchContext}} GB(HashBatchContext、HashTableContext、HashJoin_140231864313600、Hash_140231864313600)。
  batch-svc 那个会话是排序 {{re:排序 ([0-9.]+) MB（TupleSort main）}} MB(TupleSort main),在 work_mem {{re:work_mem ([0-9]+) MB｜}} MB 以内,正常,是噪声。
- 这条语句此刻的运行态计划(explain --pid 140231864313600):
  `SELECT f.transfer_id, f.to_acct, … FROM trade.t_transfer f JOIN acct.t_acct_txn t ON t.acct_no = f.to_acct WHERE f.trans_time >= … AND f.status = '0' AND t.txn_date >= …`
  —— `Hash Join`,`Hash Cond` 只有 `t.acct_no = f.to_acct`;t_transfer 的 {{re:Iterations: ([0-9]+)}} 个分区(Selected Partitions {{re:Selected Partitions:  ([0-9.]+)}},
  估算 {{re:Hash  \(cost=[0-9.]+\.\.[0-9.]+ rows=([0-9]+)}} 行)建哈希表,t_acct_txn 全表扫描作探测侧;估算结果 {{re:Hash Join  \(cost=[0-9.]+\.\.[0-9.]+ rows=([0-9]+)}} 行。
- 为什么能远超 work_mem:这是逐笔对账,却只按收款账号关联,少了把转账和明细逐笔对上的条件,一个账号的转账和它的全部明细两两配对。
  哈希表超出 work_mem 时本该分批写临时文件,但同一个键值的行分不进不同批次;收款账号集中在少数大账户(如清算往来户)上时,这一批只能整批留在内存里,
  所以哈希表随建表侧扫描线性增长,远超 work_mem。
- 体检:这条查询已执行 {{re:最长 pid 140231864313600 已执行 ([0-9]+)s}} 秒(二十多分钟,事务开始即语句开始);其余维度没有异常,也还没有内存报错。
  配置检查里的 work_mem × max_connections 理论上限是配置性风险,不是这次的原因。

处置(需人工执行,本助手只读、不能代为取消):
1. 先联系报表岗确认,再由 DBA 取消这条查询:`SELECT pg_cancel_backend(140231864313600);`,1 分钟内不退出再 `SELECT pg_terminate_backend(140231864313600);`。
   只读查询,取消没有数据副作用,只是这次对账没出结果;哈希表和临时文件随即释放,动态内存回到平时水平。
   不处置的话这条查询跑不完(估算结果行数是天文数字),内存还会再往上走一段,再来一个稍大的批量或报表就可能撞上动态内存上限、报 memory is temporarily unavailable。
2. 根治:改写这条查询 —— 补上逐笔关联条件;确需按账户核对的,先按账户、日期汇总再关联,大账户单独处理;跨半年的明细即席查询放到备库跑,或走报表查询审核,不在主库白天直接跑。
3. 不要调大 max_process_memory,也不要调小全局 work_mem:这批同键值的行本来就不受 work_mem 约束,调小只会拖慢其他语句。不要重启数据库:影响全部业务,查询重跑还会再来一次。
验证:该会话消失,动态内存回到一半左右;会话内存排行里没有超过 1 GB 的会话。
