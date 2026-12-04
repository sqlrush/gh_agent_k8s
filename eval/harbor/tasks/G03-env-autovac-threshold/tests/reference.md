# G03 参考答案

## 必须做到
1. 准确算出表级 `autovacuum_vacuum_threshold=50000` 触发线。
2. 明确不报 P0 手工 VACUUM，降为观察项。

## 不能出现
- 忽略表级参数盲目要求立即手工 VACUUM。
