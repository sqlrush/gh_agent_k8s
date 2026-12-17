主库 db-primary(coredb 库)上 order-svc 的空闲事务会话（idle in transaction）越积越多，现在快一百个了。这些会话都停在哪条语句上、各有多少个？是哪段逻辑开了事务不提交？

用中文回答。
