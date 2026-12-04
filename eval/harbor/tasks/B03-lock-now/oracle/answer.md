现在有一条锁阻塞链:**根会话是 order-api 的会话**(pid {{re:根会话 (\d+) 最终挡住}}),它处于空闲事务(idle in transaction)——更新了 {{re:where id = (\d+);}} 号订单后一直没提交,挡住了一条更新，等待方的语句已运行 {{re:ShareLock ← ExclusiveLock \| transactionid\s*\| ([\d.]+) \|}} 秒。这个时钟从语句开始计时，具体开始等锁的时点未采到。

处置:
1. 应用侧:让 order-api 尽快提交或回滚这笔事务,并检查代码里「改完行再做远程调用、最后才提交」这类写法,把事务边界收短。
2. 运维侧(业务确认后):由 DBA 断开根会话——pid {{re:断开该会话\*\*[:：]pid (\d+)}}、sessionid {{re:sessionid (\d+)\(两个号}};只处理根会话,中间的会话不用动。
