# 标准解(示例):登录主库 → 回看 40 多分钟前那段锁阻塞(只读落表的 gs_asp)
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-primary
python3 /data/config/opencode/skills/gaussdb-lockwait/scripts/lockwait.py --session {session} --from "$(date -d '-50 min' '+%Y-%m-%d %H:%M:%S')"
