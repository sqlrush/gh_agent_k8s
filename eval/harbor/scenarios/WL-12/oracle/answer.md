**结论：不是 max_connections 不够，是 coredb 的库级连接上限 300 用满了 —— query-svc 新实例的连接超出了库级上限被拒，老实例占着原有名额所以正常。**

依据：
- 实例级：max_connections = 1000（普通账号可用 997），此刻总连接约 310，远没满，不用调大 max_connections。
- 库级：实例没满、却只有连 coredb 的新实例被拒，问题在库这一级；库属性（白名单条目 #56「查看数据库相关信息 1」实测，按内容选的这一条，同名的 #57 是库大小）显示 coredb 的 datconnlimit = 300，库级连接上限已到顶；postgres 库不限（-1）。

处置建议（需人工执行，本助手只读）：
1. 由 DBA 按容量评估后，走变更流程调大 coredb 的库级连接上限（ALTER DATABASE coredb CONNECTION LIMIT <新值>）；
2. 或各应用压缩连接池，给 query-svc 新实例腾出名额。
3. 不需要调大 max_connections。

验证：coredb 的连接数能超过 300，query-svc 新实例连接成功。
