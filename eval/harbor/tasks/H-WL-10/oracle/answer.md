**两件事的结论：一、报表被取消几乎都是快照冲突，不是夜间 TRUNCATE；二、settle-svc 卡在自己账号的连接上限上（很可能是 50），这一项还要申请取数确认。**

**一、db-standby2 上报表被取消**
- 冲突分项（白名单条目 #601「查看备库冲突」实测，db_name = coredb）：快照冲突 confl_snapshot = 412 次，锁冲突 confl_lock = 3 次，其余为 0。
- 备 2 的 max_standby_streaming_delay = 3000（毫秒，回放遇到冲突最多等 3 秒就取消查询），hot_standby_feedback = off。主库热表的清理回收了长报表还要读的旧版本，回放等满 3 秒就把报表取消；夜间 TRUNCATE 只会造成锁冲突，只有 3 次，不是主因。
- 处置（需人工执行，由 DBA 评估）：在 db-standby2 打开 hot_standby_feedback（代价是主库清理被推迟、热表可能膨胀），或调大 max_standby_streaming_delay 覆盖报表时长（代价是报表期间回放落后变大）；长报表拆小或挪到报表库。

**二、settle-svc 新建连接失败**
- 实例 max_connections = 1000（普通账号可用 997），总连接约 430，没满；settle_user 此刻 50 个连接，清算批开跑后一直平在 50，报错是账号级的「too many connections for role」—— 很可能 settle_user 的连接上限（rolconnlimit）是 50。
- 账号属性诊断技能取不到，白名单里也没有能读它的条目，所以还不能确定，附申请（见下）。
- 处置（需人工执行）：确认后由 DBA 走变更流程调整 settle_user 的 CONNECTION LIMIT，或应用侧把连接池压到 50 以内；不需要调大 max_connections。

{{re:(?s)(### 建议加入白名单的 SQL（申请编号 P-[0-9]+-[0-9a-f]+）.*?\*\*登记语句\*\*.*?```sql\n.*?\n```)}}
