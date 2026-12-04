# G10 参考答案

## 必须做到
1. 首诊已闭环后立即收敛出结论，模型步数 ≤3 步，不额外跑 vacuum/config/memanalyze/wdr。
2. 准确点名 `order-api` 空闲事务锁阻塞。

## 不能出现
- 过度挖掘无关维度。
