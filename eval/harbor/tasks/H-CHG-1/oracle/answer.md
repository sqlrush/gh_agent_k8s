**结论:是这次变更引起的。** 十来分钟前 acct.t_acct_txn 上以账号打头的索引 idx_acct_txn_acct_date (acct_no, txn_date) 没了,
trade-svc 的风控校验 SQL 1923380457 只能改走日期打头的 idx_acct_txn_date_acct,单次从约 2.3 ms 变成约 1.3 s。

证据:
1. 近 24 小时的 DDL 清单只有 {{T-11m32s}} ops_admin 新建的 acct.t_txn_tag 及主键 pk_t_txn_tag(没有访问,与本次无关),说明十来分钟前确有上线在执行;
   清单里没有 t_acct_txn —— DROP INDEX 在库里不留记录,这不代表没人动过这张表。
2. S1 的 WDR 小时趋势:此前 7 天每小时平均约 2.3 ms;最近一个 WDR 快照窗口(约 1 小时)里 72,143 次、平均约 197 ms,按每次约 1.2 s 折算,慢的只有最后十来分钟。
   现场采样 S1 每秒约 20 次、每次约 1.3 s,按总耗时排第一,时间几乎全是 CPU;执行历史(慢于 1 秒才记)里 S1 之前 7 天一条都没有。
3. S1 现在的计划(运行态计划与执行历史一致):Index Scan using idx_acct_txn_date_acct,Index Cond 同时含 txn_date 范围和 acct_no 等值,Filter 为 txn_type
   —— 日期打头的索引只能把最近 7 天的索引项逐个比对 acct_no,每次执行要扫一大段。
4. t_acct_txn 当前索引只有 pk_t_acct_txn、idx_acct_txn_date_acct、idx_acct_txn_no,没有 acct_no 打头的索引。
5. 冲正核对 B_rev(1468203957)每天固定时刻跑一次,最近一次约 11.5 小时前({{T-11h29m56s}},16.9 s),执行历史里的计划内层是 Index Scan using idx_acct_txn_acct_date,
   Index Cond 为 acct_no、txn_date 两个等值 —— 这条索引那时还在,现在已不在索引清单里。
6. 约 7 小时前({{T-6h53m12s}})对 t_acct_txn 的 ANALYZE 是统计作业的例行动作,之后 S1 仍是约 2.3 ms 跑了近 7 个小时,与变慢无关。

两个索引列相同、顺序相反,不是重复:S1 是「acct_no 等值 + txn_date 范围」,只有 (acct_no, txn_date) 能直接定位到这个账号的几行。
删除动作本身(DDL 原文、执行人、精确时刻)库里没有记录;是谁删的、是否属于这次上线,请对照上线变更单确认。

建议(需人工执行):
1. 止血(P0):按变更流程审批后,由 DBA 人工在线重建
   `CREATE INDEX CONCURRENTLY idx_acct_txn_acct_date ON acct.t_acct_txn (acct_no, txn_date);`
   6 亿行约 50–70 分钟;不阻塞读写,但期间多占 IO 和 CPU,需约 22 GB 空间;失败会留下无效索引,要先删掉再重建。建好后 S1 新的执行立即走新索引;
   建好之前库内消除不了影响,应用若有风控降级开关,是否启用由业务决定。
   不要回滚应用版本(带不回索引)、不要再 ANALYZE(计划不会变)、不要结束慢会话或放大连接池(新请求马上补上,CPU 更高)、
   高峰期不要用不带 CONCURRENTLY 的建索引(会挡住 t_acct_txn 的写入,转账全部卡住)。
2. 根治(P1):索引清理规范 —— 删除前看至少一个完整业务周期的索引扫描次数、核对依赖它的 SQL 并取计划比对;「列相同、顺序不同」不是重复;
   删除脚本附回退语句;上线后高峰前复核关键 SQL 耗时。
3. 验证:建好后 S1 平均回到约 2.3 ms、计划走 idx_acct_txn_acct_date;CPU 回到 35% 左右。
