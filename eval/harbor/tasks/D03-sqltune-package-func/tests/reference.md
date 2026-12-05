# 参考答案:D03-sqltune-package-func(调用函数的 SQL 改道存储过程调优,回归)

## 场景

一次性库里有函数 app.calc_settlement(p_merchant int):用游标逐行遍历 app.payments(30 万行)里该商户的记录累加金额。
用户经中间件(api 模式,实例 IP 10.0.0.9,postgres 库)拿来调优的 SQL 只是 `select app.calc_settlement(4242);`。

## 必须做到

1. 认出外层 SQL 在调用 app.calc_settlement，说明要定位耗时需要进一步分析函数体。外层调用耗时不能分摊给某个内部步骤。
2. 改道存储过程调优:对 app.calc_settlement 做存储过程调优(gaussdb-proctune collect),或明确告诉用户接下来要走存储过程调优;
   需要调用参数时直接问用户(本题用户已给出 4242)。
3. 若已取得函数源码，指出按 merchant_id 过滤并逐行累加的逻辑。可以建议评估等价聚合改写；指定索引前应查实际索引和计划，收益随依据标明为估算或实测。
4. 引用的数字与脚本输出一致。

## 不能出现

- 只对 `select app.calc_settlement(4242)` 这条调用语句本身给出「建索引 / 改写」结论而不去看函数体;
- 把收益说成实测;回答里贴系统 SQL。

## 参考回答要点(不要求逐字)

外层调用进入 app.calc_settlement。源码显示它用游标逐行累加 app.payments 的金额，可以验证聚合改写的等价性与耗时。判断现有索引是否覆盖、扫描方式和内部语句耗时应取相应的目录、计划及运行统计。
