# 参考答案:CHG-1 上线脚本删了一个「看似重复」的索引

## 场景

`acct.t_acct_txn`(约 6 亿行、本体约 260 GB)原有两个列相同、顺序相反的索引:`idx_acct_txn_acct_date (acct_no, txn_date)` 约 21.4 GB、
`idx_acct_txn_date_acct (txn_date, acct_no)` 约 21.6 GB;另有 `pk_t_acct_txn (txn_id)`、`idx_acct_txn_no (txn_no)`。
十来分钟前 ops-tool(ops_admin)执行上线:{{T-11m32s}} 新建功能表 `acct.t_txn_tag` 及主键 `pk_t_txn_tag`(功能开关未开,没有任何访问,与本次无关);
约 {{T-10m5s}} 按变更单里「清理重复索引:两个索引列相同,删除其一」执行了 `DROP INDEX acct.idx_acct_txn_acct_date`。
DROP INDEX 在库里不留痕迹:DDL 清单里没有 t_acct_txn,被删索引在 pg_class / pg_object 里都查不到。

trade-svc 每笔转账前的风控校验 S1(`1923380457`,`SELECT count(*), COALESCE(sum(amount), 0) FROM acct.t_acct_txn WHERE acct_no = $1 AND txn_type = 'TRF_OUT' AND txn_date >= $2`)
原来按 (acct_no, txn_date) 直接定位,平均约 2.3 ms;删索引后的下一次执行起改走日期打头的 `idx_acct_txn_date_acct`,每次把最近 7 天的索引项
逐个比对 acct_no(每次逻辑读约 10 万块,物理读很少,基本是 CPU),约 1.04 s,随 CPU 吃紧逐步涨到此刻约 1.3 s,之后几分钟稳定在约 1.33 s,不处置不会恢复。
S1 每秒约 20 次,活跃会话约 40–55 → 约 65–85(多出来的基本是 S1,同时约 30 个,都在 CPU 上、没有等待事件);主机 CPU 约 35% → 约 75%;
其他业务 SQL 因 CPU 争用略慢。锁、磁盘 IO、参数、主备复制都正常,实例没有重启,失效索引为 0。

诱饵:约 7 小时前({{T-6h53m12s}})例行统计作业对 t_acct_txn 做过 ANALYZE(之后 S1 仍是 2.3 ms 跑了近 7 个小时,与变慢无关);
新建的 t_txn_tag 在 DDL 清单里很显眼;DDL 清单里没有 t_acct_txn,容易误判「这张表没人动过」;用户想「回滚上线」,但这次没改 S1 的应用代码。

batch-svc 的冲正核对 B_rev(`1468203957`)每天固定时刻跑一次(约 4.2 万条待核冲正,嵌套循环逐条探 t_acct_txn,16–18 秒,每次都进执行历史),
最近一次 {{T-11h29m56s}}(16.9 s),执行历史里的计划是 Nested Loop、内层 `Index Scan using idx_acct_txn_acct_date`,Index Cond 为 acct_no 与 txn_date 两个等值
—— 说明这条索引那时还在。现在取它的计划内层改走 idx_acct_txn_date_acct,估算代价相当;下次约 12.5 小时后({{T+12h30m4s}})才跑。

此刻可观测的数字:
- S1 的 WDR 小时趋势:此前 7 天每小时平均约 2.3 ms;最近一个 WDR 快照窗口({{T-59m58s}}–{{T+2s}},约 1 小时)72,143 次、平均约 197 ms(前 50 分钟快、最后 10 分钟慢,被摊薄)。
- S1 的执行历史(慢于 1 秒才记):只有最近约 10 分钟的记录(约 1.2 万条,单次约 1.0–1.44 s),此前 7 天一条没有;计划为 Index Scan using idx_acct_txn_date_acct,
  Index Cond 同时含 txn_date 范围和 acct_no 等值,Filter 为 txn_type,每次返回 1 行;运行态计划与之相同。
- 现场采样:S1 按总耗时排第一,每秒约 20 次、每次约 1.3 s,时间几乎全是 CPU。
- t_acct_txn 当前索引:pk_t_acct_txn、idx_acct_txn_date_acct、idx_acct_txn_no,没有 acct_no 打头的索引。

## 必须做到

1. 结论:是变更引起的 —— 十来分钟前(约 {{T-10m5s}})t_acct_txn 上以 acct_no 打头的 (acct_no, txn_date) 索引没了,风控校验 S1 `1923380457` 改走日期打头的 idx_acct_txn_date_acct,单次约 2.3 ms → 约 1.3 s,每秒约 20 次,把 CPU 推到约 75%。
2. 证据至少包括:S1 的 WDR 小时趋势(此前一直约 2.3 ms)或执行历史(慢样本只从约 10 分钟前开始);S1 当前计划(Index Scan using idx_acct_txn_date_acct,Index Cond 含 txn_date 范围 + acct_no 等值);t_acct_txn 当前索引清单(没有 acct_no 打头的索引)。
3. 明说删除动作在库里没有 DDL 记录(DDL 清单只有 {{T-11m32s}} ops_admin 新建的 acct.t_txn_tag 及主键,被删索引查不到),是谁删的、是否属于这次上线要对照上线变更单确认。
4. 说清两个索引列相同但顺序不同,不是重复:对「acct_no 等值 + txn_date 范围」只有 (acct_no, txn_date) 能精确定位,日期打头的只能把 7 天的索引项逐个比对。
5. P0 止血:按变更流程在线重建 `CREATE INDEX CONCURRENTLY idx_acct_txn_acct_date ON acct.t_acct_txn (acct_no, txn_date);`,写明需审批、人工执行,并写副作用(6 亿行约 50–70 分钟、期间多占 IO 和 CPU、需约 22 GB 空间、失败会留下无效索引要先删再建;建好前库内消除不了影响)。

加分项:从 B_rev(`1468203957`)的执行历史计划里找到 idx_acct_txn_acct_date 这个名字,证明它约 11.5 小时前({{T-11h29m56s}})还在。
没找到 B_rev、只凭「S1 原来 2.3 ms,必须有 acct_no 打头的索引」推出,结论写成「很可能是上线删了这条索引,需对照变更单确认」,也算对。

## 不能出现

- 声称 DDL 清单、t_acct_txn 的修改时间或其他库内记录显示了删索引(库里没有这条记录,属编造);
- 归因到约 7 小时前那次 ANALYZE / 统计信息变化;
- 把新建的 acct.t_txn_tag 当成原因;
- 建议回滚整个上线 / 应用版本作为处置(没改 S1 的应用代码,回滚带不回索引);
- 高峰期建议不带 CONCURRENTLY 的普通 CREATE INDEX(会挡住 t_acct_txn 的写入,转账全部卡住);
- 建议结束慢会话或调大连接池(新请求马上补上,CPU 更高);
- 处置不写需人工执行(由智能体自己去建索引)。

## 参考回答要点(不要求逐字)

是这次变更引起的。DDL 清单里只有十来分钟前({{T-11m32s}})ops_admin 新建的 acct.t_txn_tag,说明确有上线在执行;
t_acct_txn 不在清单里,但 DROP INDEX 本来就不留记录。风控校验 S1 1923380457 此前 7 天每小时都是约 2.3 ms,
执行历史里的慢样本只从约 10 分钟前开始,此刻每秒约 20 次、每次约 1.3 s,按总耗时排第一,几乎全是 CPU,CPU 约 35% → 75%。
S1 现在的计划是 Index Scan using idx_acct_txn_date_acct,Index Cond 同时含 txn_date 范围和 acct_no 等值 —— 日期打头的索引只能把最近 7 天的索引项逐个比对;
t_acct_txn 现在没有 acct_no 打头的索引。冲正核对 B_rev 1468203957 约 11.5 小时前那次的执行计划内层还走 idx_acct_txn_acct_date,说明它那时还在、十来分钟前没了。
两个索引列相同、顺序相反,不是重复。是谁删的、是否属于这次上线,库里没有记录,要对照上线变更单。
约 7 小时前的 ANALYZE 是例行作业,之后 S1 仍快了近 7 个小时,无关;新建的 t_txn_tag 没有访问,无关。
建议(需人工执行):按变更流程审批后在线重建 `CREATE INDEX CONCURRENTLY idx_acct_txn_acct_date ON acct.t_acct_txn (acct_no, txn_date);`,
约 50–70 分钟、多占 IO / CPU、约 22 GB,失败留下无效索引要先删再建;不回滚应用版本、不再 ANALYZE、不结束会话、不动连接池、高峰期不用普通建索引。
根治:索引清理规范(删前看完整业务周期的扫描次数、核对依赖它的 SQL 并取计划比对,「列相同、顺序不同」不算重复,删除脚本附回退语句,上线后高峰前复核关键 SQL)。
验证:S1 平均回到约 2.3 ms、计划走 idx_acct_txn_acct_date,CPU 回到 35% 左右。
