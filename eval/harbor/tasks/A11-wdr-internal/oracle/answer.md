## WDR 报告(快照 {{re:--begin (\d+) --end \d+}} → {{re:--begin \d+ --end (\d+)}})

这段时间数据库主要忙在几条订单表 app.orders 相关的业务 SQL 上,Top SQL 以报告表格为准;IO 等待虽然在短窗口内占比偏高,但绝对耗时极短,未构成实际 IO 瓶颈,锁等待也无异常。

风险与建议:对耗时最高的那条 app.orders 业务 SQL 按 sql_id 做 SQL 调优,看能否减少扫描量;其余维度暂无需要处置的风险。
