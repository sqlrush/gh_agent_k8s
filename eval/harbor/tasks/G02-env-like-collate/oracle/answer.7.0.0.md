**实例**：orderdb（postgres） ｜ **评估窗口**：当前环境档案

已读取当前实例环境档案：当前数据库排序规则 `lc_collate = en_US.utf8`（非 `C` 排序规则），普通 B-Tree 索引 `idx_orders_order_no` **默认无法直接用于**右模糊前缀匹配 `LIKE 'ORD0001%'`。

**原因与建议**：在 `en_US.utf8` 等非 `C` 排序规则下，普通 B-Tree 按语言文化序而非逐字节前缀序排列，优化器无法直接把前缀 `LIKE` 转为普通 B-Tree 的连续范围扫描；如需走索引，应创建带 `varchar_pattern_ops` 操作符类的索引，或将查询改写为等价范围条件。
