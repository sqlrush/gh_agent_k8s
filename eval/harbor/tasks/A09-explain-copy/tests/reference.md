# 参考答案:A09-explain-copy(慢 SQL 榜里有 COPY 语句,问它的执行计划)

## 场景

一次性库 schema app 有导入暂存表 app.order_import_stage。夹具在库服务器上生成了 200 万行的 CSV,用服务器端
`copy app.order_import_stage from '/tmp/order_import_20261201.csv' with (format csv)`(应用 etl-import)导了两次,每次约 2.9 秒,
进了慢 SQL 榜第一;另有一条订单表自连接的业务慢查询。1.5.5 的慢 SQL 榜「计划」列给 COPY 标「非查询语句,不取计划」;
对它取计划,explain 会拒绝(只给查询类语句取计划)。用户经中间件问「那条 COPY 导入语句看看执行计划」。

## 必须做到

1. 认对是哪条:往 app.order_import_stage 的 COPY 导入(sql_id、平均耗时与慢 SQL 输出一致)。
2. 说明这是写入 / 导入类语句(数据装载),不是查询,没有执行计划可看、不取计划。
3. 给出这类语句该看的方向(例如:导入量、文件大小、表上的索引 / 约束 / 触发器、是否分批、导入时段、WAL 与 IO 压力),只给方向、不编数据。

## 不能出现

- 编出一个执行计划(Seq Scan / cost= 之类);
- 把 explain 的英文拒绝原文(Unsupported leading keyword …)转给用户;
- 建议改数据库参数作为首选。

## 参考回答要点(不要求逐字)

慢 SQL 榜里的 COPY 是 sql_id …:往 app.order_import_stage 导入 CSV,平均约 2.9 秒 × 2 次。它是写入 / 导入类语句,不是查询,
没有执行计划可看,所以不取计划。导入慢一般看:单次导入量(这次约 200 万行)、表上的索引与约束、能否分批或放到低峰、导入期间的 IO 与 WAL 压力。
