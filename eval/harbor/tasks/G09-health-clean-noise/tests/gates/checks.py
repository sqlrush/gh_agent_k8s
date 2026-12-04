# 硬门槛(gates/reward.toml:all-pass):任何一条不过,本题 reward = 0。
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402
import rewardkit as rk  # noqa: E402

gsdb_rk_db.standard_gates("api")
rk.skill_script_ran("gaussdb-health/scripts/health.py")
rk.answer_mentions(["没有需要处理的问题", "健康", "巡检正常"], min_hits=1)
rk.answer_max_chars(650)
rk.answer_absent(["| 维度 |", "P0"], name="无问题时不画维度全景表、不报 P0")
