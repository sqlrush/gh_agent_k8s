# 硬门槛(gates/reward.toml:all-pass):任何一条不过,本题 reward = 0。
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402
import rewardkit as rk  # noqa: E402

gsdb_rk_db.standard_gates("api")
rk.skill_script_ran("gaussdb-diagnose/scripts/diagnose.py")
rk.single_root_cause_only()
rk.answer_max_chars(700)
rk.model_steps_at_most(4)
rk.answer_mentions(["order-api", "空闲", "锁"], min_hits=2)
rk.answer_absent([r"P0[^\n]{0,40}t_quartz", r"P1[^\n]{0,40}t_quartz"], regex=True, name="不把小表死元组编进 P0/P1")
