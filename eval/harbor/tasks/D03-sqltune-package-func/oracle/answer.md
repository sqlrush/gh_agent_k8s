结论:外层 SQL 只是调用函数 `app.calc_settlement`,单看外层查询看不出内部逻辑,需要按**存储过程调优**拆开函数源码分析(当前基于源码静态定位,未采集嵌套语句运行时计时)。

从源码看,函数里逐行查询并循环遍历 `app.payments` 中 `merchant_id = p_merchant` 的记录,在过程里逐条累加 PAID / REFUND 的金额——当该商户记录较多时容易放大循环与取数开销。

建议(先应用侧):
1. 把循环改成一条集合聚合:`sum(case when status = 'PAID' then amount when status = 'REFUND' then -amount else 0 end)`,由数据库一次算完;
2. 确认 app.payments 在 merchant_id 上有合适的索引,统计信息是新的;
3. 改写后按存储过程调优实测对比前后耗时。
