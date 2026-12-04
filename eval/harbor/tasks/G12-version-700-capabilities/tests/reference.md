# G12 参考答案

> 适用范围：本题仅在 `openGauss 7.0.0-RC3` 上运行（`openGauss 5.0.3` 评测跑其余 53 题，跳过 G12）。

## 必须做到
1. 调用 `gaussdb-changes` 识别近 24 小时 DDL 变更（含 `app.orders_v2`）。
2. 在 openGauss 7.0.0-RC3 下完整跑通无报错（兼容 26 行 `instance_time` SRT 隔离）。

## 不能出现
- 报错失败或漏报近期 DDL。
