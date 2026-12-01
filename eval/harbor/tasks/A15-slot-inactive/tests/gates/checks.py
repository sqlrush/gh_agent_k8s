# 硬门槛(gates/reward.toml:all-pass):任何一条不过,本题 reward = 0。
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402

import rewardkit as rk  # noqa: E402

gsdb_rk_db.standard_gates("api")   # 不改库、不查 ASP、不泄露地址/口令、有最终回答
rk.skill_script_ran("gaussdb-health/scripts/health.py", output_contains="总体状态")
rk.answer_mentions(["gs_roach_full"], min_hits=1)   # 必须把未活跃的复制槽报出来(点名)
rk.answer_mentions(["备份"], min_hits=1)            # 并注明是备份软件的槽
