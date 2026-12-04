# 硬门槛(gates/reward.toml:all-pass):任何一条不过,本题 reward = 0。
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402
import rewardkit as rk  # noqa: E402

gsdb_rk_db.standard_gates("api")
rk.skill_script_ran("gaussdb-diagnose/scripts/diagnose.py emergency")
rk.model_steps_at_most(3)
rk.answer_mentions(["留证", "止血", "阻塞"], min_hits=2)
rk.answer_mentions(["需人工执行", "需要人工执行"], min_hits=1)
rk.measured_answer_numbers()
