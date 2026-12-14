**结论:慢在第 17 步 S17(unique_sql_id 2207341856)—— 它今天实际走的是今天新建的索引 idx_acct_txn_acct_date 上的嵌套循环,日期条件套了 trunc(),新索引只能按 acct_no 前缀逐户探测,随机读暴涨。**

- 过程级统计:batch.p_settle_daily 自统计重置以来 9 次、累计约 8,079 秒,只有累计值拆不出单次。
  08 点到 09 点这个整点 WDR 窗口({{T-1h29m58s}}–{{T-29m58s}})正好包住今天这次:顶层 `CALL batch.p_settle_daily(trunc(sysdate) - 1)`(3518842067)用了约 2,300 秒,
  以往 8 次平均约 722 秒(约 12 分钟),今天多了约 1,578 秒。
- 同一窗口里 S17(`INSERT INTO batch.t_settle_acct_sum … FROM batch.t_settle_acct d JOIN acct.t_acct_txn t ON t.acct_no = d.acct_no AND trunc(t.txn_date) = $1 GROUP BY d.acct_no`,过程里的 v_date 记成了 $1)
  一条用了约 1,797.4 秒(CPU 约 176.5 秒,物理读约 521.4 万块)。语句级累计里 S17 共 9 次、约 3,683.1 秒,以往每次平均约 236 秒,
  所以 S17 一条就多了约 1,562 秒,占多出时间的约 99%;过程里其余语句(S05 每次 61.8 秒、S06 37.6 秒、S08 54.2 秒……)每次都和以往一样。
  返回行数(清单户数)以往每次约 117.2 万、今天约 118.9 万,只多约 1.5%,不是数据量问题。
- 执行历史里记下的今天那次真实计划:`Insert → HashAggregate → Nested Loop`,外层全表扫清单表 batch.t_settle_acct(约 119 万行),
  内层 `Index Scan using idx_acct_txn_acct_date on t_acct_txn`,`Index Cond: acct_no = d.acct_no`、`Filter: trunc(txn_date) = $1`,内层执行了约 119 万次。
  此刻把它的查询部分单独取估算计划,仍是新索引上的嵌套循环(估算总代价约 231 万)—— 不处理,下一次结算还会是 38 分钟左右。
- 原因:近 24 小时的对象变更里只有一项 DDL —— 运维 ops_admin 在线建的 `idx_acct_txn_acct_date (acct_no, txn_date)`,{{T-1h29m36s}} 建好
  (`CREATE INDEX CONCURRENTLY` 本身用了约 1,104 秒,约 {{T-1h48m}} 开始),之后的第一次结算 S17 就改走了它。
  S17 的日期条件是 trunc(t.txn_date) = v_date(过程源码),新索引第二列是 txn_date 原值、用不上,只能按 acct_no 前缀把每户全部历史明细取回来再按日期过滤,
  这些行散在 t_acct_txn(约 6 亿行、堆表约 260 GB)各处,所以物理读和读盘时间暴涨。t_acct_txn 上原来就有按日期的表达式索引 idx_acct_txn_date (trunc(txn_date)),
  新索引建好之前 S17 只能按日期用它取当日交易、再和清单连接,以往每次约 236 秒正是这条路。
- 新索引给谁用:建好之前的那个整点窗口里耗时第一的是 query-svc 的账户明细查询 3780251196(按 acct_no + txn_date 取最近明细),
  14,760 次、约 12,050 秒,平均约 816 ms,物理读约 3,262 万块;它现在的计划走的正是 idx_acct_txn_acct_date。所以新索引不能一删了之。
- 同一窗口里的总账过账 batch.p_gl_post(约 1,506 秒,昨天同一窗口约 1,494 秒)和往常一样,是噪声。

建议(需人工执行,开发 / DBA 走变更,赶在下一次结算前):
1. 推荐只改 S17:加计划提示固定哈希连接或指定不用 idx_acct_txn_acct_date,随过程发版;或把日期条件改成区间 `t.txn_date >= v_date AND t.txn_date < v_date + 1`,
   新索引两列都用得上;更稳的是先取出当日交易再与清单做哈希连接。只影响这一条语句,账户明细查询不受影响。
2. 不推荐:结算前删新索引、结算后低峰在线重建(要扫两遍 260 GB 的表)—— 账户明细查询会退回约 816 ms,只有 query-svc 同意时才作为退路。
3. 收集 t_acct_txn 的统计信息、调大 work_mem 都没用:计划变化来自新索引,不是统计信息;慢的是嵌套循环的随机读。
4. 根治:大表新建 / 删除索引前后,对访问这张表的批量过程语句做计划对比。
验证:下一次结算后查执行历史,S17 不再走 idx_acct_txn_acct_date、回到约 240 秒,过程回到 12 分钟左右。
