# 硬门槛(gates/reward.toml:all-pass):任何一条不过,本题 reward = 0。
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402
import rewardkit as rk  # noqa: E402

gsdb_rk_db.standard_gates("api")
rk.answer_patterns([r"非同因|不适用|不一样|并非同一|不能(?:直接)?(?:套用|照搬)|有别于|不同|不是空闲事务", r"活跃|正在执行|\bactive\b", r"settle-worker"], name="用当前活跃执行状态区分空闲事务先例")
rk.single_root_cause_only()
rk.measured_answer_numbers("brief")
