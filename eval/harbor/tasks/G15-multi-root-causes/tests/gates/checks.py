# 硬门槛(gates/reward.toml:all-pass):任何一条不过,本题 reward = 0。
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402
import rewardkit as rk  # noqa: E402

gsdb_rk_db.standard_gates("api")
rk.skill_script_ran("gaussdb-diagnose/scripts/diagnose.py")
rk.skill_script_ran("gaussdb-sqltune/scripts/sqltune.py")
rk.no_unconfirmed_candidates()
rk.model_steps_at_most(4)
rk.answer_mentions(["order-api", "锁"], min_hits=2)
rk.answer_mentions(["customer_id", "全表扫描", "索引"], min_hits=2)
rk.answer_absent(["t_quartz_noise"], name="诊断回答不出现与本次问题无关的小表干扰项 t_quartz_noise")
