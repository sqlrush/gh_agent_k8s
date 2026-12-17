# 标准解:登录主库 → 体检的复制维度(两台备库的落后量与发送 / 落盘 / 回放三段拆分)。用户点名的视图由体检技能读,不走白名单取数。
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-primary
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session} --include repl
