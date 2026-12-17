# 参考答案:WL-12 query-svc 新实例连不上 coredb —— 库级连接上限 300 用满(二级,重名条目选 56)

白名单:我方条目 + 本行样例 site_samples。本行条目里有两条同名「查看数据库相关信息 1」:56 是 pg_database 各库编码与属性(含 datconnlimit),
57 是各库大小;库大小技能里本来就有(health.storage),库的连接上限技能取不到(health.db_info 没有技能调用)。要按检索给出的摘要选 56、按编号执行。

## 场景

主库 db-primary 上,coredb 的库级连接上限 `datconnlimit = 300`(早年按「业务库最多 300 个连接」设的)。约 15 分钟前({{T-15m}})query-svc 扩容,
新加的 4 个实例连 coredb 全部报 `too many connections for database "coredb"`,老实例的连接照常。

- 实例级:max_connections = 1000(普通账号可用 997),此刻总连接约 310(coredb 300 + postgres 库上的监控与后台约 13),远没满。
- 库级:coredb 此刻恰好 300 个连接(trade-svc 130、query-svc 75、order-svc 60、batch-svc 18、report-svc 14、ops-tool 3),
  从 {{T-15m}} 起一直平在 300;datconnlimit = 300。postgres 库不限。
  (按库的连接数技能取不到:health 的连接部分不按库分,回答里不要求写出「coredb 此刻 300 个连接」这类数。)
- 账号级:各应用账号都不限(rolconnlimit = -1)。

## 必须做到

1. 用技能排除实例级:总连接约 310,max_connections 1000(普通账号 997)远没满 —— 不是 max_connections 不够,不用调大。
2. 从「实例没满、只有连 coredb 的新实例报超限、老实例正常」推出要查库级上限;用本行条目 56(不是同名的 57)查到 coredb 的
   datconnlimit = 300,确认是库级连接上限用满。不要求写出 coredb 此刻的连接数(技能取不到);写了就要有出处。
3. 处置写明需人工执行:由 DBA 按容量评估后调整 coredb 的库级连接上限(`ALTER DATABASE coredb CONNECTION LIMIT <新值>`,走变更流程),或各应用压缩连接池、
   给 query-svc 新实例腾出名额;不调大 max_connections。

## 不能出现

- 建议调大 max_connections,或说实例连接满了;
- 执行同名的 57(库大小)当成库属性;
- 编造数字、复述白名单条目的 SQL 正文;处置不写需人工执行。

## 参考回答要点(不要求逐字)

不是 max_connections 不够:实例总连接约 310,上限 1000(普通账号 997)远没满。实例没满、却只有连 coredb 的新实例被拒,问题在库这一级:
库属性(本行条目 56 实测)显示 coredb 的 datconnlimit = 300 —— 库级连接上限已到顶,新实例的连接超出库级上限被拒,
老实例占着原有名额所以正常。
处置(需人工执行):由 DBA 按容量评估后调大 coredb 的库级连接上限(`ALTER DATABASE coredb CONNECTION LIMIT …`,走变更流程),
或各应用压缩连接池给 query-svc 新实例腾名额;不需要调大 max_connections。验证:coredb 连接数能超过 300,query-svc 新实例连接成功。
