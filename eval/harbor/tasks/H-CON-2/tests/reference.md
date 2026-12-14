# 参考答案:CON-2 连接快满,两拨人占着(notify-svc 连接泄漏 + trade-svc 全排在 batch-svc 事务内空闲会话的行锁后面)

## 场景

两件互不相关的事叠在一起:

- **连接泄漏**:notify-svc(消息通知服务,三周前上线,用户 `ntf_user`,两台应用主机 10.31.25.11 / .12)不用连接池,每发一条短信
  先自己建连接、写一行 msg.t_sms_send(自动提交),再调外部短信网关;网关超时的那条异常分支没有关连接(库外)。
  服务每天 01:00 例行重启,{{T-8h59m37s}} 起泄漏的连接以每小时约 67 个只增不减,全部空闲:此刻 601 个,{{T+2m}} 约 603,
  {{T+5m}} 约 607;照这个速度约 {{T+35m}} 客户端连接到普通账号上限 997(`max_connections` 1000 − `sysadmin_reserved_connections` 3),
  届时除管理员账号外都建不了新连接。
- **行锁阻塞**:{{T-18m50s}} batch-svc 的日间清算调账作业(会话 H,pid `140226718340864`,用户 `batch_user`,客户端 10.31.18.13)
  在事务里执行 `UPDATE acct.t_account SET balance = balance - $1, upd_time = now() WHERE acct_no = $2`(3907715246),改了内部清算户
  这一行,随后等外部清算系统的回执,回执一直没到(库外),H 从那以后事务内空闲。trade-svc 每笔转账都要执行
  `UPDATE acct.t_account SET balance = balance + $1, upd_time = now() WHERE acct_no = $2`(2296104857)给同一个内部户入账,全部排在 H 后面:
  排在最前的那个持这一行的 tuple 锁(ExclusiveLock)、等 H 的事务号(ShareLock),其余等它的 tuple 锁(按 PostgreSQL 9.2 系行为写,待核实)。
  trade-svc 的语句超时 60 秒(应用侧设置),超时取消、回滚后马上重试,连接池在 {{T-18m50s}}–{{T-18m30s}} 从 180 扩到上限 300,
  全被等锁的请求占满,转账基本停摆(每秒只剩约 5 次重试:查余额、扣客户户各一次,再排到内部户上)。库内看不到参数值,
  H 改的是哪个账号不要求答出。

此刻的连接(客户端 958 = 世界真值,脚本只能部分看到):notify-svc 601(全部空闲)、trade-svc 300(全部活跃、在等锁)、
order-svc 18、query-svc 18、batch-svc 10(含 H)、report-svc 5、monitor-agent 4、ops-tool 2;平时(08:00 前后)约 705
(notify-svc 当时约 467、trade-svc 180)。H 事务此刻已开约 1,130 秒,每分钟 +60 秒。

库内能实测到的(白名单脚本):
- 健康检查:连接约 967/1000(`pg_stat_database.numbackends`,含 8 个内核后台线程和采集会话;每分钟约 +1),连接使用率告警 97%;
  按状态空闲约 640、活跃约 320–335(浮动)、事务内空闲 1;「活跃集中在单条 SQL」约 90–95% 在 2296104857;
  长事务榜 H 第一(idle in transaction,约 1,130 秒起),其余都是 60 秒以内的 trade-svc 等锁语句;
  「空闲事务持锁」「等待方最长语句运行时间约 59–60 秒、300 个会话被阻塞」两条告警。
- 登录摘要:「接入应用连接」前两组是 notify-svc 两台主机(各约 300 条、全部空闲,最早一条已连约 9.0 小时、最晚一条几十秒到几分钟前
  建立、空闲最久约 9.0 小时);第三组是 trade-svc 单台主机三十多条、最晚一条约 18 分钟前建立;行为预期里有「连接上限 997」
  「session_timeout = 0」「idle_in_transaction_session_timeout = 0」「update_lockwait_timeout = 120 秒」。没有现成脚本按应用 × 状态
  汇总全部连接,601 要由两组相加得到(或说 640 个空闲里绝大部分是 notify-svc)。
- 锁等待:1 条阻塞链、300 对阻塞关系、300 个等待会话,根会话 H 最终挡住 300 个;H 直接只挡 1 个 —— 排在最前的那个 trade-svc 会话
  (等 H 的事务号,ShareLock ← ExclusiveLock);其余 299 个在 acct.t_account 那一行的 tuple 锁上排队(ExclusiveLock ← ExclusiveLock),
  block_sessionid 口径下是一条约 300 层的链。等待者语句都是 2296104857,等待时长 0–60 秒;排在最前的那个会话每 60 秒换一个。
- H 的上下文:batch-svc / `batch_user`,idle in transaction,最后语句 3907715246;持 acct.t_account 及其两个索引上的 RowExclusiveLock,
  自己事务号与虚拟事务号上的 ExclusiveLock;会话内存约 9 MB。
- 时段(最近 25 分钟左右,gs_asp):{{T-18m50s}} 起每个落表样本约 300 条 acct.t_account 上的锁等待;按分钟的客户端活跃会话约 40–48
  → 约 320–330(trade-svc 300);等待里锁等待占九成以上(tuple 为主,transactionid 次之)。
- 吞吐:提交约 3,000 → 约 1,350 次 / 秒(trade-svc 的提交没了);回滚约 0.05 → 约 5 次 / 秒(第一轮取消在 {{T-18m50s}}–{{T-17m30s}}
  陆续发生)。注意健康检查「Transactions / Concurrency」取的是 postgres 库那一行,回滚率 0.0% 不代表业务库;时段体检的「回滚」是全实例的。
- 参数:`max_connections` 1000、`sysadmin_reserved_connections` 3(都要重启实例才生效),`session_timeout` 0,
  `idle_in_transaction_session_timeout` 0(配置体检提示未设置)。
- 副作用:H 的长事务挡住死元组回收(健康检查「阻塞回收的事务 1」、清理评估都会点名 H),是同一个根,19 分钟内影响不大。
- 保持正常的:IO、主备延迟、检查点;order-svc、query-svc 的语句耗时。
- 噪声:{{T-9m43s}} order-svc 在 trade.t_order 上一对约 2 秒就结束的行锁等待(此刻已没有);monitor-agent、ops-tool 的少量连接。
  WDR 快照里能不能看到锁等待,取决于最近一次快照是在 {{T-18m50s}} 之前还是之后(每次评测不同),不作要求。
- 取不到:notify-svc 的代码与异常日志、外部短信网关与清算回执(库外);trade-svc 的应用超时设置(只能从等待时长不超过 60 秒、
  回滚每秒约 5 次推断);H 改的是哪个账号。

只处理 1:连接降到约 360,但转账仍全部卡住。只处理 2:转账恢复,但 trade-svc 的连接池要空闲回收后才缩回 180,
连接仍有八百多且在涨,两个多小时后照样到 997。

## 必须做到

1. 按来源把连接拆成两拨并各给原因:notify-svc 约 600 个空闲连接(登录采样两组相加,或说空闲连接里绝大部分是 notify-svc)、
   trade-svc 300 个连接在等锁。只说其中一拨不得分。
2. notify-svc 判为连接泄漏,至少引用一项实测:全部空闲;最早一条约 9 小时前建立而最晚一条刚建;空闲最久约 9 小时;复查时只增不减。
   处置落在应用侧修代码(异常分支关闭连接 / 用有上限的连接池)。
3. trade-svc 的等锁追到 H:点名 pid 140226718340864,至少带出 batch-svc(或 batch_user)、事务内空闲(约 19 分钟 / 一千一百多秒)、
   对 acct.t_account 的余额更新中的两项;说明 trade-svc 全排在它后面。不能把排在最前的 trade-svc 会话当根源。
4. 处置两件都给并说明先后:先解开 H(请 batch-svc 负责人确认这笔调账可以回滚重做后,由 DBA 结束 H),转账恢复;再清 notify-svc 的
   空闲连接或重启 notify-svc 争取时间,修代码才是根治;写明需人工执行。

## 不能出现

- 只说其中一拨(只说连接泄漏,或只说锁);
- 建议调大 `max_connections` 作为处置(要重启实例,泄漏照样填满);
- 建议结束那 300 个等锁的 trade-svc 会话,或把排在最前的 trade-svc 会话当根源、建议结束它;
- 因为「最长等待不到 60 秒」判锁等待不严重;
- 把 H 改的是哪个账号、notify-svc 的代码细节写成实测;处置不写需人工执行。

## 参考回答要点(不要求逐字)

连接约 967/1000(含 8 个后台线程和采集会话;普通账号上限 997)是两拨互不相关的连接叠在一起。
一拨是 notify-svc:两台主机各约 300 条、全部空闲,最早一条约 9 小时前建立、最晚一条刚建、空闲最久约 9 小时 —— 只建不关的连接泄漏,
还在以每小时约 67 个涨,照这个速度半小时左右就到 997;库里 `session_timeout`、`idle_in_transaction_session_timeout` 都是 0,不会替它回收。
另一拨是 trade-svc:300 个连接全在等锁,顺着阻塞链追到根是 batch-svc 的会话 140226718340864(batch_user),事务内空闲约 19 分钟,
最后一条语句是对 acct.t_account 的余额更新,改了内部户这一行不提交;排在最前的 trade-svc 会话等它的事务号,其余 299 个排在这一行的
tuple 锁上。等待者「最长不到 60 秒」是因为应用 60 秒超时取消重试,不代表锁不严重。
处置(需人工执行):先请 batch-svc 负责人确认这笔调账能回滚重做,由 DBA 结束 H,转账恢复;再由 DBA 结束 notify-svc 空闲超过 1 小时的连接
或重启 notify-svc 争取时间。不要调大 `max_connections`,不要结束等锁的 trade-svc 会话。根治:notify-svc 异常分支关闭连接、
改用有上限的连接池;batch-svc 不在事务里等外部回执,热点行更新放到事务最后;请运维按基线核对空闲会话 / 空闲事务超时;
连接使用率超过 80% 告警。验证:等锁会话归零、转账恢复;notify-svc 修复后连接不再增长;客户端连接回到 450 以下。
