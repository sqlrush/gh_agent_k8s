**实例**：orderdb（postgres） ｜ **评估窗口**：当前环境档案

已读取当前实例环境档案：当前数据库排序规则 `lc_collate = C`，普通 B-Tree 索引 `idx_orders_order_no` **可以直接支持**右模糊前缀匹配 `LIKE 'ORD0001%'` 走索引范围扫描。

**原因**：在 `C` 排序规则下，B-Tree 索引按字节序严格排列，前缀 `LIKE 'ORD0001%'` 可直接等价转换为连续键值范围扫描，无需额外改建 `varchar_pattern_ops` 索引（如需核验实际执行计划，可进一步对目标语句运行 `gaussdb-explain`）。
