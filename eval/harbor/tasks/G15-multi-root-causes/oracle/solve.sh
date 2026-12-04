python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias orderdb
python3 /data/config/opencode/skills/gaussdb-diagnose/scripts/diagnose.py triage --session {session} --query "下单更新卡住 锁阻塞 customer_id 查询慢"
python3 /data/config/opencode/skills/gaussdb-sqltune/scripts/sqltune.py --session {session} --sql-stdin --schema app <<< "select id, order_no, status, amount from app.orders where customer_id = 123 order by amount desc limit 20;"
