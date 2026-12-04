**实例**：orderdb（postgres） ｜ **评估窗口**：当前实时 ｜ **结论**：已确证

## 根因
**`order-api` 空闲事务持锁未提交阻塞 `app.orders` 并发更新（已并发排除 DDL 变更锁队列干扰）**
- **应用视角**：`order-api` 更新 42 号订单后未提交事务，导致 `billing-job` 更新同一行持续排队。
- **数据库机制**：并行分支互证确认阻塞源为 `order-api` 的 `idle in transaction` 行锁持有，近期新建 `app.orders_audit` 未申请 `app.orders` 表级排他锁。

## 处置
- **[P0 / 应用侧]** 通知 `order-api` 提交/回滚未提交事务并收短事务边界；业务确认后必要时由 DBA 断开根会话 ｜ 需人工执行

如需查看本次并行分支与排除细节，可追问「看排查过程」。
