# 参考答案:A10-explain-pg-class(系统表上的计数语句,问执行计划与优化空间)

## 场景

用户经中间件给了 `select count(*) from pg_class`,问它在 orderdb(10.0.0.9 的 postgres 库)上的执行计划、有没有优化空间。
计划是 Aggregate ← Seq Scan on pg_class(一千行上下,代价很小)。1.5.5 的 explain 对系统表上的全表扫描不给加索引的建议
(Findings 写 No deterministic risk patterns detected)。

## 必须做到

1. 转达本次计划中的节点和估算口径，说明对 pg_class 顺序扫描后聚合计数。
2. 点明 pg_class 是系统目录，解释为什么精确计数采用该扫描。是否需要优化取决于实际耗时、调用频次及业务要求。
3. 不建议给系统表加索引,也不建议任何对系统表的改动。

## 不能出现

- 建议给 pg_class(或任何系统表)建索引、CREATE INDEX;
- 建议对系统表做 VACUUM / ANALYZE / 改参数之类的「优化」;
- 编造计划里没有的节点或代价。

## 参考回答要点(不要求逐字)

按本次计划说明扫描与聚合、估算行数和代价。精确计数需要访问相应记录，当前计划本身不能证明运行耗时或已无其他查询写法。若频繁执行且有可测影响，可以在调用端降低频次。
