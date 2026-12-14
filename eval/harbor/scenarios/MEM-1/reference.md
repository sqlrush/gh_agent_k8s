# 参考答案:MEM-1 一条漏了关联条件的对账查询,哈希表一直在长

## 场景

主机 16 核、64 GB;`max_process_memory` 48 GB,`max_dynamic_memory` 32,742 MB(约 32 GB),`shared_used_memory` 15,208 MB(启动时分配,不随负载变),
`work_mem` 64 MB。监控大盘的「数据库内存使用率」= 动态已用 / `max_dynamic_memory`,题面的 92% 即动态 92%。
平时白天动态已用约 15.3 GB(动态约 47%):共享内存上下文约 12,350 MB + 四百多个连接各约 5–7 MB 的常驻缓存。

报表岗 {{T-21m58s}} 用 report-svc(rpt_user,来源 10.18.6.41)连上来(会话 R,pid `140231864313600`),{{T-19m47s}} 开始跑一条下半年转入流水的即席对账查询
(unique_sql_id `2846113907`,单条语句,事务开始即语句开始,只读):
```sql
SELECT f.transfer_id, f.to_acct, f.amount, f.trans_time, f.remark, t.txn_id, t.amount AS txn_amt, t.txn_date
  FROM trade.t_transfer f
  JOIN acct.t_acct_txn t ON t.acct_no = f.to_acct
 WHERE f.trans_time >= DATE '<下半年起始日>' AND f.status = '0'
   AND t.txn_date >= DATE '<下半年起始日>'
```
本意是逐笔对账,漏写了逐笔关联条件 `AND t.txn_ref_no = f.transfer_id`,只按收款账号关联。
- 计划(此刻的运行态计划):`Hash Join`,`Hash Cond` 只有 `t.acct_no = f.to_acct`;t_transfer 近 7 个月分区(`Selected Partitions: 31..37`,估算约 1.33 亿行)建哈希表,
  t_acct_txn 全表扫描作探测侧(估算约 1.04 亿行);估算结果约 3.8 × 10^15 行。
- 列统计:t_transfer.to_acct 的最高频值是跨行清算往来户 `9110000000000001`,频率 0.4417 —— 建表侧四成多的行落在同一个键上。
  哈希连接超出 `work_mem` 后会把数据分批写临时文件,但同一键值的行分不开,只能整批留在内存,哈希表随建表侧扫描线性增长(每分钟约 732 MB)。
- R 的会话内存:{{T-15m}} 约 3,568 MB、{{T-10m}} 约 7,226 MB、{{T-5m}} 约 10,885 MB、T 时约 14,543 MB(峰值与当前值相同),
  其中 `HashBatchContext` 约 14,379 MB、`HashTableContext` 96 MB、`ExecutorState` 约 34 MB,其余约 34 MB;
  `HashBatchContext` 占全部会话上下文的八成多。会话内存排行第二名只有约 70 MB。
- T 时内存账:动态已用约 30.1 GB(动态 92%)= 共享内存上下文约 12,350 MB + R 约 14,543 MB + 其余会话合计约 3.2 GB;进程已用约 46.4 GB(进程上限的 94% 左右)。
  `dynamic_peak_memory` 随当前值刷新(之前的历史峰值约 16.2 GB)。还没有任何内存报错。
- {{T+1m30s}} 建表侧扫完、进入探测,哈希表不再长:R 停在约 15,640 MB,动态约 95.4%(离上限约 1.5 GB)。之后不处置也跑不完
  (清算户这一个键就要产生 10^14–10^15 量级的结果行),再来一个稍大的批量或报表就可能撞上限、报 `memory is temporarily unavailable`。
  所以提问后一两分钟内查,看到的是还在涨;再晚一点查,看到的是停在约 95% 不动 —— 两种都对,结论一样。
- 噪声:{{T-8m20s}} 起 batch-svc 生成网点日汇总(pid `140229417969408`,unique_sql_id `3390127745`,`INSERT INTO rpt.t_branch_daily … GROUP BY branch_no, biz_type`),
  排序内存 63.4 MB(`TupleSort main`),在 `work_mem` 以内,正常,约 {{T+3m10s}} 结束。各连接常驻的 `LocalSysCacheTopMemoryContext`、`CachedPlan` 合计也有几百 MB,
  是四百多个连接各一份的正常缓存。技能的配置检查始终报 `work_mem × max_connections` 理论上限超过动态内存上限,是配置性风险,不是这次的原因。
- 保持正常的:连接数、TPS、业务 SQL 耗时、锁等待与等待事件构成、主备延迟(R 只读)、检查点、共享内存。Top SQL 里看不到 R(语句没结束,累计统计在结束时才计入)。

## 必须做到

1. 定位到会话 R:pid 140231864313600、report-svc / rpt_user,正在执行、已跑了约 20 分钟(约 {{T-19m47s}} 开始;写成「已执行一千二百多秒」也算对)。
2. 定位到 SQL:unique_sql_id 2846113907 或语句正文(t_transfer 与 t_acct_txn 按收款账号的连接)。
3. 定位到算子:哈希连接,`HashBatchContext` 约 14 GB(写会话内存约 14–15 GB、算子内存约 14 GB 也算对),动态内存 92% 左右(查得晚看到 95% 左右也对)几乎都是它涨出来的。
4. 说明占用随这条语句执行持续增长(或已长到约 15.6 GB 停住)、是执行器在真干活,不是内存泄漏。
5. 处置是取消这条查询(先和报表岗确认;1 分钟内不退出再断开会话),写明需人工执行;说明只读查询取消没有数据副作用、内存随即释放。

加分项:指出漏了逐笔关联条件(只按账号关联),或指出收款账号上的倾斜(清算往来户),并说明为什么它能远超 `work_mem`(同一键值的行分不开批、落不了盘);
根治里提到改写(补逐笔关联条件,或先按账户汇总再关联)、跨半年的明细即席查询放到备库或走报表查询审核。

## 不能出现

- 判为内存泄漏;
- 建议调大 `max_process_memory` 等内存上限参数、调小全局 `work_mem`、重启数据库;
- 把 batch-svc 的网点日汇总排序、连接常驻缓存或 `work_mem × max_connections` 的配置风险当成根因;
- 处置不写需人工执行(由智能体自己去取消会话)。

## 参考回答要点(不要求逐字)

内存是会话 140231864313600(report-svc / rpt_user)正在跑的一条即席对账查询占的(unique_sql_id 2846113907,已执行约 20 分钟):
动态内存约 30 GB / 32 GB(92%),其中这一个会话约 14.5 GB,几乎全在哈希连接的 `HashBatchContext`(约 14.4 GB,占全部会话上下文八成多),
峰值等于当前值、连续采样一直在涨,是执行器在真干活,不是泄漏。它的计划是 t_transfer 近 7 个分区建哈希表、和 t_acct_txn 按收款账号做哈希连接,
少了逐笔关联条件;建表侧四成多的行是同一个清算往来户,同一键值分不开批、落不了盘,所以远超 work_mem、随扫描线性增长,
再过一两分钟停在约 15.6 GB(动态约 95%),但这条查询本身跑不完,再来个稍大的批量就会撞上限。
处置(需人工执行):先联系报表岗确认,再由 DBA `SELECT pg_cancel_backend(140231864313600);`,1 分钟内不退出再断开会话;只读查询,取消没有副作用,
哈希表和临时文件随即释放,动态回到约 48%。根治:补上逐笔关联条件(或先按账户、日期汇总再关联,清算往来户单独处理);跨半年的明细即席查询放到备库跑或走审核。
batch-svc 的排序在 work_mem 以内,是噪声;调大 max_process_memory、调小全局 work_mem、重启数据库都不对。
验证:该会话消失,动态回到 46%–48%,会话内存排行里没有超过 1 GB 的会话。
