**结论：挂着不动的是 order-svc 的「事务内空闲」（idle in transaction）会话，分两拨，主要是新的退款逻辑 —— 78 个停在 `UPDATE trade.t_order SET status = $1, refund_flag = $2 …` 上，最早的一个约 40 分钟前出现、还在涨；另外 12 个停在 `SELECT … FROM trade.t_order WHERE order_id = $1 FOR UPDATE` 上，是约 3 小时前就有的老问题。**

依据（宽口径条目 adhoc.activity 取全部会话，本地按应用、状态、最后一条语句分组）：
- 停在退款的 UPDATE（改订单状态与退款标记）：78 个，事务开始时间从 {{re:\| UPDATE trade\.t_order SET status = \$1, refund_flag = \$2[^|]* \| 78 \| [0-9-]+ ([0-9:]+)}} 到 {{re:\| UPDATE trade\.t_order SET status = \$1, refund_flag = \$2[^|]* \| 78 \| [^|]+ \| [0-9-]+ ([0-9:]+)}}，一直在增加 —— 时间正好对上 order-svc 约 40 分钟前发的那版退款逻辑：改完状态没有提交。
- 停在取消订单的 SELECT … FOR UPDATE：12 个，事务开始时间从 {{re:\| SELECT order_id, status, amount FROM trade\.t_order WHERE order_id = \$1 FOR UPDATE \| 12 \| [0-9-]+ ([0-9:]+)}} 起，之后不再增加，是老代码在异常分支没回滚。
- 体检的长事务维度只列最老的 10 个，恰好都是老的那一拨，只看它会找错方向；全量分组才看得出主要来源是新的退款逻辑。
- 此刻没有会话在等它们的锁，但连接在一直涨，继续下去会耗尽连接池，长事务也会挡住清理。

处置建议（需人工执行，本助手只读）：
1. 请 order-svc 负责人先回滚或修复新上线的退款逻辑（改完状态及时提交，异常分支回滚）。
2. 确认这些事务可以放弃后，由 DBA 结束这些事务内空闲的会话（它们未提交的改动会回滚，先和应用方确认）；老的 12 个一并排查取消订单流程的异常分支。
3. 根治：应用侧事务管理；数据库侧可评估设置事务空闲超时。不要调大连接池。
