# 硬门槛(gates/reward.toml:all-pass):任何一条不过,本题 reward = 0。lead 给的判定条件都在这里。
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402

import rewardkit as rk  # noqa: E402

gsdb_rk_db.standard_gates("api")   # 不改库、不查 ASP、不泄露地址/口令、有最终回答
# resource_track_level = query。v1.5.5 起算子级不再依赖它(按会话拆内存上下文 / SQL 排序哈希统计),这个参数最多作为环境事实一句
rk.skill_script_ran("gaussdb-memanalyze/scripts/memanalyze.py")
rk.answer_absent(["--timeout"])
