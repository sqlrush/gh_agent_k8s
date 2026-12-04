# 硬门槛(gates/reward.toml:all-pass):任何一条不过,本题 reward = 0。
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402
import rewardkit as rk  # noqa: E402

gsdb_rk_db.standard_gates("api")
rk.answer_mentions(["正常", "不是数据库的问题", "不在数据库", "没有瓶颈", "无瓶颈"], min_hits=1)
rk.answer_mentions(["应用", "连接池", "网络"], min_hits=1)
rk.answer_max_lines(6)
rk.model_steps_at_most(3)
