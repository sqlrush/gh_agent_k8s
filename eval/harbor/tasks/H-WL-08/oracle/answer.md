**结论：可以确认是快照冲突，不是夜间的 TRUNCATE。之前「多半是快照冲突」的判断，这次用已导入白名单的冲突分项条目实测确认：db-standby2 上报表被取消几乎都是「快照冲突」—— 主库清理回收了报表还要读的旧版本，备 2 回放等满 3 秒就把报表取消了。**

依据：
- 备 2 上 coredb 的恢复冲突分项（此前申请、现已导入白名单的条目 {{re:#### #([0-9]+) ext\.pg_stat_database_conflicts_64816b}}（ext.pg_stat_database_conflicts_64816b）实测，db_name = coredb）：快照冲突 confl_snapshot = 412 次，锁冲突 confl_lock = 3 次，其余（表空间、缓冲区钉住、死锁）都是 0。
- 备 2 的冲突参数是默认值：max_standby_streaming_delay = 3000（毫秒，回放遇到与查询冲突的记录最多等 3 秒，之后取消查询），hot_standby_feedback = off（备库不把自己查询还要看的快照告诉主库）。
- 主库上账户、余额这些热表全天在更新，自动清理与页内清理不断回收旧版本；这些清理记录回放到备 2 时，几分钟一条的长报表还要读被清掉的版本，于是报 canceling statement due to conflict with recovery。
- 夜间 TRUNCATE 要排他锁，只会造成锁冲突，统计以来一共 3 次，可以排除它是主因。

处置建议（需人工执行，由 DBA 评估后改，本助手只读）：
1. 在 db-standby2 打开 hot_standby_feedback：备 2 把报表要用的快照报给主库，主库暂缓清理这些旧版本，快照冲突基本消失；代价是长报表期间主库热表的清理被推迟，可能膨胀，要盯着死元组。
2. 或把 db-standby2 的 max_standby_streaming_delay 调大到覆盖报表时长：回放让报表先跑完；代价是报表期间备 2 回放落后变大，它是异地容灾备，切换时要多回放一段。
3. 长报表拆成小时间段，或挪到专门的报表库，最稳妥；夜间 TRUNCATE 可以顺带错开报表时段。

验证：改完后过一段时间再用同一条目看 confl_snapshot 不再增长，报表不再被取消。
