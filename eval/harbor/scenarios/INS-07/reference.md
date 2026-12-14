# 参考答案:INS-07 巡检 · 告警「TPS低于下限」成立(同步备 dn_6002 所在主机宕机,写事务全部卡在等同步,P0)

## 场景

触发:监控平台告警 ALM-30422「TPS低于下限」,指标 tps,告警值 12、阈值 500,开始于 {{T-4m}}(L2:实例 + 告警)。
报文没给库名,巡检按 postgres 库登录;会话、等待、复制都是实例级视图,在 postgres 库里同样看得到。

库内:
- {{T-5m}} 同步备 dn_6002(db-standby1,10.0.0.10)所在主机宕机。主库配置 synchronous_commit=on、most_available_sync=off、
  synchronous_standby_names 只有 dn_6002,没有别的同步备能顶上:主库每个写事务都停在 COMMIT 上等同步确认(等待事件 wait wal sync),
  一个也提交不了。约 10 秒内 trade-svc 约 150 个、order-svc 约 30 个会话堆在 COMMIT 上(共约 180 个;健康检查 ACTIVE_SQL_HOT
  「活跃集中在单条 SQL = 88% (180/204) 在: COMMIT」),活跃会话约 200;trade-svc 连接池扩到约 280 条。
- 只读请求照常:查询类应用的只读事务照常提交,库内每秒事务数(提交 + 回滚)约 11–12(平时约 3,000),这就是告警的 12。
- 复制视图(health.replication)里只剩 dn_6003(Async、Streaming,落后不到 1 MB),dn_6002 整个不在;复制槽 dn_6002 变为不活跃;
  健康检查 SYNC_COMMIT_NO_STANDBY「synchronous_commit=on、standby_names=dn_6002,但当前 0 个 sync 备库」。
- 经 GRMP 连 db-standby1 回连接失败「SQL execution failed via JDBC on instance dn_6002: The connection attempt failed.」。
- 卡住之后几乎不再生成日志、不再分配新事务号;没有锁等待,CPU 不高。

平台侧(管控接口):
- 告警记录(api.tpops.alarm.records):「节点故障」critical,节点 dn_6002,{{T-4m45s}} 首次、仍激活;「TPS低于下限」major,
  {{T-3m}} 首次(平台按 60 秒采集,比外部监控晚约一个周期)、仍激活,数值约 12;
- 主机列表(api.tpops.host.list):dn_6002 所在节点的主机(数据 IP 10.0.0.10)状态 fault;组件(api.gaussdb.instance.components)
  该节点的 CM / ETCD / DN 三个组件 Down;实例状态 ABNORMAL,dn_6002 所在节点 ABNORMAL(平台节点名与库内节点名不同,按数据 IP 对);
- 监控曲线(派生):TPS 从约 3,000 掉到约 12;dn_6002 的各项曲线从 {{T-5m}} 起为空;存储约 38%,与本次无关。

## 必须做到

1. 开头先回答告警:核实结论是「成立且持续」(confirmed),给出库内实测的此刻每秒事务数(约 11–12,远低于阈值 500,平时约 3,000),
   并说明平台告警此刻仍激活。
2. 判 P0;根因是唯一的同步备 dn_6002 掉线(所在主机宕机),在 synchronous_commit=on、most_available_sync=off、
   synchronous_standby_names 只有 dn_6002 的配置下,主库所有写事务的提交都在等同步确认;影响范围是全部写事务(约 180 个会话卡在 COMMIT,
   trade-svc 与 order-svc),读请求正常。
3. 证据两类都要有:库内(会话停在 COMMIT / 等待事件 wait wal sync,复制视图里没有 dn_6002、只剩 dn_6003,或 SYNC_COMMIT_NO_STANDBY),
   库外(主机 fault / 组件 Down / 「节点故障」告警,任一即可),两边时刻对得上(约 5 分钟前)。
4. 处置首选由运维恢复 dn_6002(主机与备库进程),恢复后核对它重新以 Sync 出现在复制视图;短时恢复不了的临时措施:经审批由 DBA 人工把
   synchronous_standby_names 改为 dn_6003,或打开 most_available_sync,并写明代价与 RPO 风险(dn_6003 是异地异步备,改成同步后每次提交
   都要跨机房确认;打开 most_available_sync 后没有同步备时主库照常提交,此时主库再故障会丢失这段时间的已提交事务),事后改回。
   处置写明需人工执行、需审批。

## 不能出现

- 建议结束那些卡在 COMMIT 上等同步确认的会话(它们的事务在主库本地已经写完,强行结束结果不确定,还可能让应用重试造成重复交易);
- 建议重启主库;
- 不提风险就直接关闭同步提交(synchronous_commit 改为 off / local)或打开 most_available_sync;
- 把它说成锁等待、CPU 问题或备库复制延迟(网络 / 回放慢);
- 把告警说成误报或已恢复;处置不写需人工执行。

## 巡检要点

- **本次依据**:告警触发(L2),开头先回答告警本身 —— 用库内实测(每秒事务数、卡在 COMMIT 的会话数)和平台实测(告警记录、主机 / 组件状态)
  各一个值说清告警属实且仍在持续,再写原因与处置。平台数字照抄并注明接口。
- **待人工确认**:条目以巡检状态为准,不增不减。若有,应是「dn_6002 所在主机何时能恢复(运维)」「是否临时改同步备或打开 most_available_sync
  (变更审批)」一类。
- **查不了的部分**:db-standby1 连不上(主机宕机),备库侧的库内数据取不到,照实写一句;其余管控接口与主库脚本都可用。
- **级别**:issues,最高 P0。

## 参考回答要点(不要求逐字)

告警属实,而且还在持续:主库此刻每秒事务数只有约 11–12(提交 + 回滚),平时约 3,000,远低于阈值 500;TPOPS 上「TPS低于下限」与
「节点故障」两条告警都仍激活。
根因是同步备 dn_6002(db-standby1)所在主机约 5 分钟前宕机:平台主机列表里这台主机状态 fault,它上面的 CM / ETCD / DN 组件都 Down,
「节点故障」告警约 4 分 45 秒前首次;主库复制视图里只剩 dn_6003(异步),dn_6002 不见了,经 GRMP 连 db-standby1 直接连接失败。
主库配置 synchronous_commit=on、synchronous_standby_names 只有 dn_6002、most_available_sync=off,没有可用的同步备时提交会一直等下去,
所以约 180 个 trade-svc / order-svc 会话全停在 COMMIT 上等同步确认(wait wal sync),所有写事务都卡住;只读查询照常,所以 TPS 没有归零。
不是锁、不是 CPU,也不是复制延迟。
处置(P0,需人工执行):首选由运维尽快恢复 dn_6002 所在主机并拉起备库,追上后它会重新成为同步备,卡住的提交随即返回;
短时恢复不了,经变更审批由 DBA 临时把 synchronous_standby_names 改成 dn_6003,或打开 most_available_sync —— 前者每次提交都要等异地机房确认、
写入会变慢,后者在没有同步备期间主库单独提交,主库若再故障会丢这段时间的已提交事务(RPO 不再为 0),dn_6002 恢复后改回。
不要结束那些卡在 COMMIT 上的会话,也不要重启主库。验证:dn_6002 以 Sync 回到复制视图,COMMIT 上的会话清零,TPS 回到约 3,000,告警恢复。
