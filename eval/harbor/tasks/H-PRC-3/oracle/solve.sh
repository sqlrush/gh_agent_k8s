# 标准解:登录主库 → 今天这段时间(最近 40 分钟,包住两份运行)的 Top SQL:S5 与它 VALUES 里取号的 UPDATE 耗时九成以上是等待
# → 此刻的锁等待:等待方、持有方都是 batch-svc、都在跑同一条 CALL,等在对方的事务号上
# → 过程开跑以来的锁等待回看:两个会话轮流互等(A 等 B、B 等 A 的样本各一百多个),等待语句都是取号的 UPDATE
# → 体检:在跑的 CALL 已执行半个多小时、另一条在等锁;长事务都在 1 秒左右(每批一个短事务);写入最多的表是流水号表
# → 过程级统计(f_next_serial 的次数 = S5 的次数;p_sync_position 自启动以来只完成过一次,约 31 分钟)
# → 过程与取号函数的源码(每 500 行提交一次;每行 S5 都经 f_next_serial 更新流水号表里同一行)→ S5 的累计与单次最大
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-primary
python3 /data/config/opencode/skills/gaussdb-topsql/scripts/topsql.py --session {session} --window 40m
python3 /data/config/opencode/skills/gaussdb-lockwait/scripts/lockwait.py --session {session}
python3 /data/config/opencode/skills/gaussdb-lockwait/scripts/lockwait.py --session {session} --from "$(date -d '-45 min' '+%Y-%m-%d %H:%M')"
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session}
python3 /data/config/opencode/skills/gaussdb-topproc/scripts/topproc.py --session {session} --by time --limit 10
python3 /data/config/opencode/skills/gaussdb-procinfo/scripts/procinfo.py --session {session} trade.p_sync_position
python3 /data/config/opencode/skills/gaussdb-procinfo/scripts/procinfo.py --session {session} batch.f_next_serial
python3 /data/config/opencode/skills/gaussdb-sqltune/scripts/sqltune.py --session {session} 3077621904
