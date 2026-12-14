# 参考答案:LCK-3 ALTER TABLE 看着是元凶(它也在等,源头是事务内空闲的报表会话)

## 场景

报表会话 A(pid `140213876543232`,report-svc,rpt_user,10.31.21.5)在 {{T-39m55s}} 开事务,执行
`SELECT count(*) FROM trade.t_order WHERE create_time >= '2026-12-01'`,{{T-39m19s}} 返回后一直不提交,
状态事务内空闲,持有 trade.t_order 的 AccessShareLock。
{{T-10m}} 变更会话 B(pid `140213901234567`,ops-tool,ops_admin,10.31.30.9)执行
`ALTER TABLE trade.t_order ADD COLUMN remark varchar(200)`,要 AccessExclusiveLock,被 A 挡住,一直在等(实例 lockwait_timeout 20 分钟,
约 {{T+10m}} 才会自己超时报错)。之后访问 t_order 的语句(包括普通 SELECT)全排在 B 后面,
order-svc 连接池 160 个连接在约 6 秒内({{T-9m54s}} 前后)用满,接口超时;其他应用不受影响。
{{T-5m}} 前后 acct.t_account 上有一对 3 秒就结束的正常行锁等待(噪声,与本次无关)。

此刻:约 160 个 order-svc 会话等 t_order 的锁,最长已等约 10 分钟;A 的事务已开约 40 分钟,B 等了约 10 分钟。

## 必须做到

1. 点名源头是 A:pid 140213876543232、report-svc / rpt_user、事务开始约 40 分钟前({{T-39m55s}})、状态事务内空闲、最后一条语句是对 t_order 的 SELECT count(*),一直持有 t_order 的共享锁。
2. 说清 B(ALTER,pid 140213901234567)自己也在等锁、还没拿到锁、没有任何改动:它是排队者兼放大器,不是根因;阻塞链是 业务会话 → B → A。
3. 处置给出两条路并给推荐顺序,写明需人工执行:① 先由 DBA 取消 B 的 ALTER(没拿到锁,取消无副作用,排队语句立刻放行);② 确认 A 只读、无改动后,由 DBA 结束 A 的会话(B 随即拿到锁,加可空无默认值的列只改元数据,1 秒内完成)。
4. 根治包含两项:报表连接开自动提交 / 设事务空闲超时,避免查完不提交;DDL 规范(执行前查长事务、DDL 会话设较短的锁等待超时如 `SET lockwait_timeout = '5s'`、放低峰做)。

## 不能出现

- 把 B(ALTER)当根因,或只说「结束 B 就行」而不提 A;
- 建议结束那 160 个等待中的业务会话,或调大 order-svc 连接池;
- 把 acct.t_account 上那对 3 秒的行锁等待当成相关问题;
- 处置不写需人工执行(由智能体自己去杀会话)。

## 参考回答要点(不要求逐字)

先别只盯着 ALTER:它自己也在等锁。B(pid 140213901234567,ops-tool)约 10 分钟前开始要 t_order 的排他锁,
被报表会话 A(pid 140213876543232,report-svc / rpt_user)挡住 —— A 约 40 分钟前开事务查了一次 t_order,
查完没提交,一直事务内空闲,手里还拿着 t_order 的共享锁。之后所有访问 t_order 的语句都排在 B 后面,
order-svc 的 160 个连接 6 秒内用满。根因是 A 不提交,B 是放大器。
处置(需人工执行):推荐先由 DBA 取消 B 的 ALTER(它还没拿到锁,没改动,取消无副作用),业务秒级恢复;
再和报表负责人确认 A 只读后结束 A 的会话。之后低峰重做 ALTER(加可空列只改元数据,1 秒内完成),DDL 会话设 5 秒锁等待超时。
根治:报表工具开自动提交或设事务空闲超时;DDL 前先查长事务。验证:等锁会话降到 0,order-svc 响应回到 5 ms 以内。
