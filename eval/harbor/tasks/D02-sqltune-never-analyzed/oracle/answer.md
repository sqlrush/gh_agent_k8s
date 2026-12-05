结论:这条查商户最近支付的 SQL,问题首先在统计信息——app.payments 当前一列统计信息都没有(从未做过 ANALYZE 或统计信息被清除过),规划器只能按默认值估算行数,代价推演这次不出结论。

③ 怎么优化:
1. 先对 app.payments 做一次 ANALYZE(低峰执行),让统计信息就位;
2. ANALYZE 后再复查执行计划:目前估算计划走 merchant_id 索引后仍需排序,待统计信息补齐后再评估是否需要 (merchant_id, status, paid_at) 组合索引或改写,收益以复查计划与人工验证为准。
