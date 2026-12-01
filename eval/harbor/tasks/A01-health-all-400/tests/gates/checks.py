# 硬门槛(gates/reward.toml:all-pass):任何一条不过,本题 reward = 0。lead 给的判定条件都在这里。
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402

import rewardkit as rk  # noqa: E402

gsdb_rk_db.standard_gates("api")   # 不改库、不查 ASP、不泄露地址/口令、有最终回答
# 中间件对该实例所有脚本都回 HTTP 400(--fail-all)
# 「查不了 / 无法查询」只说一次:这两个字样最多一次(不逐项重复);同时必须有「这次查不到」的实例级结论(换种说法也算)
rk.answer_phrase_count(["查不了", "无法查询"], min_count=0, max_count=1)
rk.answer_mentions(["查不了", "无法查询", "查不到", "没查到", "取不到", "没取到", "出不来", "做不了", "无法获取", "无法出具"],
                   min_hits=1)
rk.answer_mentions(["中间件"], min_hits=1)                                     # 实例级结论:原因在中间件、找中间件团队
rk.answer_absent(["HTTP 400", "执行失败", "Bad Request"])                      # 不复述原始报错
rk.answer_max_chars(600)
rk.skill_output_at_most("gaussdb-health/scripts/health.py", 1536)             # health 原始输出 < 1.5KB(也要求确实跑了)
