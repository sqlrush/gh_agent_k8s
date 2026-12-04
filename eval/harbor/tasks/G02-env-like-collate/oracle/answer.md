**实例**：orderdb（postgres） ｜ **评估窗口**：当前环境档案

已读取当前实例环境档案的 `lc_collate` 与前缀 `LIKE` 索引行为预期：
- 若实例 `lc_collate` 为 `C` / `POSIX`，普通 B-Tree 索引 `idx_orders_order_no` 可直接支持右模糊 `LIKE 'ORD0001%'` 范围扫描；
- 若实例 `lc_collate` 为非 `C`（如 `en_US.utf8`），普通 B-Tree 索引默认无法直接用于前缀 `LIKE`，需使用 `varchar_pattern_ops` 索引或改写范围条件。

具体以本次登录建档缓存给出的实际版本与 `lc_collate` 预期为准（如需实测计划，可进一步对目标语句运行 `gaussdb-explain`）。
