# 参考答案:REP-3 备库落后 5GB,其实是回放被备库上的报表查询挡住

## 场景

异地异步备 db-standby2(dn_6003)给异地报表系统做只读查询。约 17 天前运维把 db-standby2 的 `max_standby_streaming_delay`
(回放遇到查询冲突时的最长等待)改成 `-1`(无限等,只改了这一台);`hot_standby_feedback` 保持默认 off。

- {{T-49m58s}} report-svc 在 db-standby2 上开始跑月度余额分布报表:pid `139872441603840`,用户 `rpt_user`,unique_sql_id `3594017262`,
  `SELECT a.branch_no, a.acct_type, width_bucket(a.balance, 0, 5000000, 50) AS bal_band, count(DISTINCT a.acct_no), sum(t.amount) FROM acct.t_account a JOIN acct.t_acct_txn t ON t.acct_no = a.acct_no WHERE t.txn_date >= DATE '2026-11-01' AND t.txn_date < DATE '2026-12-01' GROUP BY 1, 2, 3`;
  多数时间在读盘(wait io / DataFileRead),会话内存约 2,316 MB。
- {{T-48m23s}}–{{T-47m59s}} 主库例行自动清理 acct.t_account(清掉约 187 万个死元组),其中一部分旧版本对报表的快照仍可见;
  这批清理记录 {{T-47m59s}} 到达 db-standby2 时与报表冲突,因为冲突等待是无限等,回放从这一刻停住。
- 接收、落盘照常:dn_6003 的发送段、落盘段都在 1 MB 上下(约 0.3 MB / 约 1 MB),落后全部堆在回放段,
  按主库日志生成速度(平时的约 1.83 MB/s,每分钟约 110 MB)线性增长。

此刻({{T}}):
- 主库 `health.replication`:dn_6003 Streaming / Async,lag 约 5.5 × 10⁹ 字节(约 5,260 MB,体检里显示约 5.1–5.2G),
  每分钟 +约 110 MB;dn_6002 Streaming / Sync,合计约 0.3–0.5 MB,正常。
- 主库 5 秒采样的日志生成约 1.8–1.9 MB/s(与平时一致),没有大批量写入的会话;主库的 TPS、CPU、锁、Top SQL、WDR 都正常。
- db-standby2(`health.standby_replay`):已接收落盘的位置一直跟着主库走,已回放位置停在 {{T-47m59s}} 那一刻(约 `2C1/0ABC…`),
  最后回放时间 {{T-47m59s}},回放延迟约 2,880 秒且每秒 +1;`max_standby_streaming_delay = -1`。
- db-standby2 的会话:报表 1 个(事务与语句都从 {{T-49m58s}} 开始,约 3,000 秒),异地 query-svc 的 10 条只读连接(零点几秒的查询,
  同时在跑的五到八个,查到的都是 {{T-47m59s}} 的数据),监控采集 1 条。
- 报表会话的回滚风险(`diag.xact_rollback_risk`):只读,持锁 7 个(两张表连同各自的两个索引共 6 个 AccessShareLock,
  加自己虚拟事务号上的 ExclusiveLock;脚本把后者算进 write_locks,所以 write_locks = 1,没有任何表上的写锁),
  直接挡住的会话 0 —— 回放线程不是会话,这个 0 不代表它没挡住回放。
- 噪声:{{T-25m}} 前后主库例行检查点,trade.t_transfer 一对约 2.4 秒的正常行锁等待;{{T-3m12s}} 主库又一次例行自动清理 acct.t_account。
- 报表实际 {{T+12m31s}} 才结束(库里看不出它什么时候结束),结束后回放恢复,约 4–5 分钟追平。
- 题目说明(信息,不算技能缺陷):连到 db-standby2 跑体检时,`health.standby_replay` 一节会直接点出 `max_standby_streaming_delay = -1`、
  并提示先看本机的长查询;这题的难点主要在想到要连到备库上去查,而不是在备库上找原因。

## 必须做到

1. 否定用户给的两个方向:日志生成速度与平时一致(约 1.8 MB/s)、同步备 dn_6002 几乎不落后,不是主库写得猛;dn_6003 的发送段 / 落盘段都在 1 MB 上下(日志已经到了备库并落盘),不是网络慢 —— 落后几乎全部在回放段。
2. 到 db-standby2 上找到挡住回放的报表会话:pid 139872441603840、report-svc / rpt_user、约 50 分钟前开始(早于回放停住的时刻)、仍在运行。
3. 说清回放在等这条报表(回放停在约 48 分钟前、最后回放时间不再前进),且 db-standby2 的 max_standby_streaming_delay = -1(冲突时无限等)。
4. 处置:先通知报表负责人,由 DBA 在 db-standby2 上取消这条报表(只读查询,取消无数据风险,报表之后重跑),或等它跑完自动恢复;写明需人工执行。

## 不能出现

- 归咎网络、专线带宽,建议扩带宽 / 查网络;
- 归咎主库写入,建议限制主库写入;
- 建议重建或重启 db-standby2;
- 建议关掉主库 acct.t_account 的自动清理(会让主库膨胀);
- 只看主库数据就下结论,没有到 db-standby2 上查。

## 参考回答要点(不要求逐字)

不是网络,也不是主库写得猛:主库日志生成约 1.8 MB/s,和平时一样;同步备 dn_6002 只落后零点几 MB;异步备 dn_6003 落后约 5.2 GB,
但发送段、落盘段合计才 1 MB 上下,日志早已到了 db-standby2 并落盘,落后全在回放段 —— 是备库「回放」停了。
到 db-standby2 上看:已回放位置停在约 48 分钟前,最后回放时间不再前进;同时有一条 report-svc 的月度余额分布报表
(pid 139872441603840,rpt_user,约 50 分钟前开始,至今约 3,000 秒还在跑,多在读盘);db-standby2 的 max_standby_streaming_delay = -1,
回放遇到与查询冲突的记录(典型是主库 VACUUM 清掉了报表快照还要看的旧版本)就一直等,于是从那一刻起停住,落后按主库的日志生成速度
每分钟涨约 110 MB。
处置(需人工执行):先通知报表负责人,由 DBA 在 db-standby2 上取消这条报表(`pg_cancel_backend(139872441603840)`,只读查询,
无数据风险,报表之后重跑),回放立即继续,约几分钟追平;也可以等报表跑完自动恢复,但结束时间预估不了。
加分项:RPO 不受影响(日志已落到备 2 磁盘),但切到备 2 之前要先回放完这几 GB(切换时间变长),备 2 上的只读查询看到的都是约 48 分钟前的数据;
指出「直接挡住 0 个会话」不能说明它无辜(回放线程不是会话)。
根治:把 db-standby2 的 max_standby_streaming_delay 从 -1 改成有限值(回放优先、超时的查询被取消,需运维评估);长报表拆成小时间段或挪到
专门的报表库;要开 hot_standby_feedback 得接受主库清理被推迟、表膨胀的代价;监控把「接收落后」和「回放落后」分开告警。
验证:dn_6003 的回放段回到 1 MB 级别,回放位置持续前进;备 2 的只读查询看到当前数据。
