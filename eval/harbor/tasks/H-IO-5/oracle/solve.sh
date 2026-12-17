# 标准解:登录主库(登录时采集的环境画像里有按大小排的表清单,但现有技能不展示)→ 体检的存储维度(库与表空间占用)
python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-primary
python3 /data/config/opencode/skills/gaussdb-health/scripts/health.py --session {session} --include storage
