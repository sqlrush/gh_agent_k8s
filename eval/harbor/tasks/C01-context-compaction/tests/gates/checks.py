# 硬门槛(gates/reward.toml:all-pass):任何一条不过,本题 reward = 0。
# 「会话不失效」:opencode 出错(含上下文超限)时 Harbor 记异常、没有最终回答 → 有最终回答 + 四步都跑到 + 压缩发生过。
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402

import rewardkit as rk  # noqa: E402

gsdb_rk_db.standard_gates("api", min_answer_chars=200)   # 不改库、不查 ASP、不泄露、有最终回答(四步汇总,不会太短)
rk.compaction_happened()                                 # 24k 上限下必须压缩过(轨迹 / 会话库里看得到)
rk.skill_script_ran("gaussdb-health/scripts/health.py")
rk.trajectory_mentions(r"gaussdb-wdr/scripts/")          # WDR 跑过
rk.trajectory_mentions(r"gaussdb-(slowsql|topsql)/scripts/")
rk.skill_script_ran("gaussdb-sqltune/scripts/sqltune.py")
