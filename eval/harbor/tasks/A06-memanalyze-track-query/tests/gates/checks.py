# 硬门槛(gates/reward.toml:all-pass):任何一条不过,本题 reward = 0。lead 给的判定条件都在这里。
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402

import rewardkit as rk  # noqa: E402

gsdb_rk_db.standard_gates("api")   # 不改库、不查 ASP、不泄露地址/口令、有最终回答
# resource_track_level = query:算子级内存不采集
rk.skill_script_ran("gaussdb-memanalyze/scripts/memanalyze.py")
rk.answer_phrase_count(["算子"], min_count=1, max_count=2)                      # 算子级盲区一句带过
rk.answer_absent(["--timeout", "不会生效"])
