**结论：settle_user 的连接上限（rolconnlimit）现在查不到 —— 诊断技能不读它，白名单里也没有能读账号属性的条目（执行计划类条目只生成执行计划、不返回数据，不能拿来查）。从现有数据看，很可能就是 50，但还不能确定，已附申请。**

现有证据：
- settle_user（settle-svc）此刻 50 个连接，清算批开跑后一直平在 50；报错是账号级的「too many connections for role」。
- 实例 max_connections = 1000（普通账号可用 997），此刻总连接约 430，远没满，不是实例连接满了。

处置建议（需人工执行，本助手只读）：确认 rolconnlimit 确实是 50 后，由 DBA 按清算批的实际并发评估、走变更流程调整 settle_user 的 CONNECTION LIMIT；或应用侧把连接池上限压到 50 以内。不需要调大 max_connections。

{{re:(?s)(### 建议加入白名单的 SQL（申请编号 P-[0-9]+-[0-9a-f]+）.*?\*\*登记语句\*\*.*?```sql\n.*?\n```)}}
