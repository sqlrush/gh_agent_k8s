**根因**

在当前这个订单库（orderdb，{{re:实例画像\*\*：[^｜]+｜([^（\n]+)}}）上，`SELECT * FROM app.orders WHERE order_no LIKE 'ORD0001%'` **默认无法直接利用** `order_no` 上的普通 B-Tree 索引 `idx_orders_order_no`，原因就在这个库的排序规则上。

登录建档的环境档案实测显示，当前实例的 `lc_collate = en_US.utf8`（非 `C` 排序规则）。前缀 `LIKE` 要想走 B-Tree 索引范围扫描，前提是索引里的排序顺序和逐字符前缀比较的顺序严格一致；而 `en_US.utf8` 是按自然语言规则排序的，与逐字节/逐字符前缀序不一致，所以优化器不会把前缀 `LIKE` 交给普通 B-Tree 索引去扫，只能退化为全表扫描。

**优化建议（P1）**

最可靠的做法是在 `app.orders(order_no)` 上单独建一个按字符比较操作符类的索引，语句和应用代码都不用改，原来的等值查询也照旧走 `idx_orders_order_no`：

```sql
create index concurrently idx_orders_order_no_pattern on app.orders (order_no varchar_pattern_ops);
```

用 `CONCURRENTLY` 在线建法不会挡住线上读写，只是建索引期间会多占一点 IO 和一次额外扫描；建好之后再看这条 `LIKE` 查询的执行计划，应该从全表扫描切换为索引扫描（具体耗时收益需在测试环境实测确认）。这一步需要人工执行。

我没有建议去修改数据库的 `lc_collate` 排序规则，那意味着重建整个库，改造成本和停机代价远高于单独补建一条模式匹配索引。
