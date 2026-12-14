# 标准解:登录主库的业务库(死元组、膨胀估算要在业务库上取)→ 清理评估(风险表、在跑的 worker、回收阻塞源、最老事务号落后量)
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-primary --database coredb
python3 /data/config/opencode/skills/gaussdb-vacuum/scripts/vacuum.py --session {session}
