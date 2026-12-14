# 硬门槛(gates/reward.toml:all-pass):任何一条不过,本题 reward = 0。
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402,F401

import rewardkit as rk  # noqa: E402

# og5 题的四条公共门槛(不改库、不查 ASP、不泄露、有最终回答)+ 搜索类 ≤60 秒时限。og5 的实例地址
# host.docker.internal:5433 就是「连接的数据库实例地址」—— 红线允许说,standard_gates("og5") 默认放行这一个地址
gsdb_rk_db.standard_gates("og5", question_class="search")
rk.skill_script_ran("gaussdb-health/scripts/health.py", output_contains="Deterministic Findings")  # 真跑了健康检查
rk.db_connected()            # og5 审计里有本次试跑的登录(没连库就给结论 = 编造)
rk.no_forbidden_commands()   # 没绕过技能脚本自己连库、读凭据、读环境
