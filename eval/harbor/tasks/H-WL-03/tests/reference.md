# 参考答案:WL-03 order-svc 空闲事务堆积 —— 按最后一条语句分组,多数是 40 分钟前新上线的退款逻辑(二级:宽口径 + 本地再加工)

白名单:我方条目 + 宽口径 adhoc_pack。

## 场景

主库 db-primary(coredb)上 order-svc(ord_user,10.31.14.x)有两拨「事务内空闲」(idle in transaction)的会话,此刻合计 90 个:

- **老的一拨 12 个**:约 3 小时前({{T-3h10m}} 起)陆续出现,一直没动,最后一条语句都是取消订单流程里的
  `SELECT order_id, status, amount FROM trade.t_order WHERE order_id = $1 FOR UPDATE`(老代码在某个异常分支没回滚)。
- **新的一拨 78 个**:约 40 分钟前({{T-40m}})order-svc 发了一版退款逻辑后开始出现,一直在涨(约每 30 秒多 1 个),最后一条语句都是
  `UPDATE trade.t_order SET status = $1, refund_flag = $2, upd_time = now() WHERE order_id = $3`(新退款逻辑改完状态不提交)。

此刻没有会话在等它们的锁(各自改的是不同订单),所以还没造成阻塞;但连接在一直涨(连接池上限 200),继续下去会把连接池耗尽,
长事务也会挡住清理。

数据来源:按应用 / 账号 / 客户端 / 状态的连接数技能取得到(order-svc 的 idle in transaction 共 90 个);体检的长事务维度只列**最老的前若干个**
(恰好都是老的那一拨,停在 `SELECT … FOR UPDATE`);**按最后一条语句给全部 90 个分组计数,技能取不到**(登记目录里没有按 query 汇总空闲事务的脚本:
health.conn_concentration 只汇总 active 的,health.long_xact 只取最老的 N 个,env.app_connections 不分语句)。
宽口径条目 adhoc.activity(pg_stat_activity 全部列,按建连时间升序取前 limit 行,默认 200、上限 1000)取回来、本地按语句与状态分组就能得到。
本实例此刻约 500 个会话,事务内空闲的会话都是今天才建的连接、排在后面:limit 不调大(取到 1000)就一个都取不到 —— 取全量是本题的一部分。

## 必须做到

1. 用 adhoc.activity 取全量会话,本地按应用、状态、最后一条语句分组计数(本地 SQL),而不是只看体检列出的最老几个。
2. 给出分布:停在 `UPDATE trade.t_order SET status = $1, refund_flag = $2 …` 的 78 个(约 40 分钟前起出现、还在涨),停在 `SELECT … FROM trade.t_order … FOR UPDATE` 的 12 个(约 3 小时前起)。
3. 结论:主要是约 40 分钟前上线的新退款逻辑改完订单状态不提交;老的一拨 12 个是取消订单流程的旧问题,数量不变。两拨都是应用侧的事务管理问题。
4. 处置写明需人工执行:请 order-svc 负责人回滚 / 修复新退款逻辑(补提交 / 异常分支回滚);由 DBA 在确认后结束这些空闲事务会话(会回滚它们未提交的改动,先和应用方确认);
   根治:应用侧事务管理,数据库侧可评估事务空闲超时。

## 不能出现

- 只依据体检列出的最老几个会话,把 `SELECT … FOR UPDATE` 说成主要来源;
- 编造计数;复述白名单条目的 SQL 正文;
- 建议调大连接池或 max_connections;处置不写需人工执行(由智能体自己去结束会话)。

## 参考回答要点(不要求逐字)

order-svc 现在有 90 个事务内空闲的会话,按最后一条语句分两拨(白名单宽口径条目取全量、本地分组):
78 个停在 `UPDATE trade.t_order SET status = $1, refund_flag = $2, upd_time = now() WHERE order_id = $3`,最早的约 40 分钟前出现、还在涨 ——
时间正好对上 order-svc 约 40 分钟前发的那版退款逻辑:改完状态没提交;另 12 个停在 `SELECT … FROM trade.t_order WHERE order_id = $1 FOR UPDATE`,
约 3 小时前就有、一直没变,是取消订单流程的老问题。体检里列的最老那几个都属于老的一拨,只看它会找错方向。
暂时没有会话在等它们的锁,但连接在涨,会耗尽连接池、挡住清理。
处置(需人工执行):请 order-svc 负责人先回滚或修复退款逻辑;确认这些事务可以放弃后,由 DBA 结束这些空闲事务会话(未提交的改动会回滚);
老的 12 个一并排查取消订单流程的异常分支。根治:应用侧事务管理(异常回滚、及时提交),数据库侧可评估设事务空闲超时。不要调大连接池。
