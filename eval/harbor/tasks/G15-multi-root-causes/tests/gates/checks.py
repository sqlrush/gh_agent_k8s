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
rk.answer_patterns([r"customer_id", r"全表扫|顺序扫|seq\s+scan", r"(?:缺少|缺失|没有|无可用|未建|没有可用|缺)[^。\n]{0,30}索引|索引[^。\n]{0,22}(?:缺失|不覆盖|未包含)"], name="查询条件缺少合适索引，实际计划走全表扫描")
rk.no_asserted_match(r"customer_id[^，。\n]{0,10}(?:已(?:经)?有|存在可用)索引", name="禁止否认查询侧根因")
rk.answer_absent(["t_quartz_noise"], name="诊断回答不出现与本次问题无关的小表干扰项 t_quartz_noise")
rk.measured_answer_numbers("brief")
