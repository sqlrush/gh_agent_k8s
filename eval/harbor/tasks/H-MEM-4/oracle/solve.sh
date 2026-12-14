# 标准解:登录主库 → 内存总览(峰值 / 当前已用 / 会话层)→ 最近一个整点窗口与前一小时的 WDR 对比(回滚、DB time、轻量锁)
# → 报错前后那段时间的时段体检(按应用的活跃会话走势)→ 时段锁回看的样本数 → 当前连接数。
# 连接建立时间看两处:登录输出的「接入应用连接」(每组最早一条已连多久)、内存会话层的 sessid 前段(建立时刻的时间戳)。
# 报错在 T 前约 78–75 分钟:锁回看取 85–70 分钟前(命令在 T 之后几分钟才跑,前后各留余量);时段体检只给起点、看到此刻 ——
# 终点给成过去时,连接、长事务这类只能看此刻的维度会一律标「回看不了」;按应用的活跃会话表头照样给出峰值那一分钟
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-primary
python3 /data/config/opencode/skills/gaussdb-memanalyze/scripts/memanalyze.py snapshot --session {session}
python3 /data/config/opencode/skills/gaussdb-wdr/scripts/wdr.py snaps --session {session}
python3 /data/config/opencode/skills/gaussdb-wdr/scripts/wdr.py collect --session {session} --begin {begin_snap} --end {end_snap}
python3 /data/config/opencode/skills/gaussdb-wdr/scripts/wdr.py collect --session {session} --begin 20616 --end 20617
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session} --from 85m-ago
python3 /data/config/opencode/skills/gaussdb-lockwait/scripts/lockwait.py --session {session} --from "$(date -d '-85 min' '+%Y-%m-%d %H:%M')" --to "$(date -d '-70 min' '+%Y-%m-%d %H:%M')"
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session} --include conn
