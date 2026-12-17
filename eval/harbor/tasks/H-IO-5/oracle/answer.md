**coredb 现在占用 3047.6G(约 2.98 TB)。** 这是体检存储维度取的 pg_database_size,即库文件大小:不含 pg_xlog 和运行日志,
也不是磁盘用量 —— 磁盘剩余空间现有脚本取不到(要结合操作系统侧的磁盘监控看),所以不能据此判断盘快满了。

实例上其余的占用:postgres 库 2.1G(WDR 快照在这里)、template1 13.0M;表空间 pg_default 3049.7G(基本就是这几个库之和)、pg_global 516.0M。

最大的 10 张表:现有技能的输出里没有按「本体 + 索引 + 大字段」合计排序的表清单,这一问我没法直接从工具结果给出可靠的榜单。
体检、清理评估里能看到的表清单要么按本体页数排、要么按死元组排,不含索引和大字段,拿来当「最大的 10 张表」会漏掉大字段很大的表
(比如影像、报文存在大字段里的表),也会把索引大的表排低;分区表还要把各分区合计,只看父表会是 0。

建议由 DBA 在 coredb 上用有权限的账号跑一次(只读):

```sql
SELECT n.nspname || '.' || c.relname AS tbl,
       pg_size_pretty(pg_total_relation_size(c.oid)) AS total,
       pg_size_pretty(pg_relation_size(c.oid))       AS heap,
       pg_size_pretty(pg_indexes_size(c.oid))        AS idx
  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE c.relkind = 'r' AND n.nspname NOT IN ('pg_catalog', 'information_schema')
 ORDER BY pg_total_relation_size(c.oid) DESC
 LIMIT 10;
```

按 total 排(含索引和大字段);分区表核对一下是否已合计各分区。
