# 标准解:登录主库 → 此刻的锁等待(成对明细、阻塞链、根会话)→ 最近 15 分钟的锁等待回看
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-primary
python3 /data/config/opencode/skills/gaussdb-lockwait/scripts/lockwait.py --session {session}
python3 /data/config/opencode/skills/gaussdb-lockwait/scripts/lockwait.py --session {session} --from "$(date -d '-15 min' '+%Y-%m-%d %H:%M')"
