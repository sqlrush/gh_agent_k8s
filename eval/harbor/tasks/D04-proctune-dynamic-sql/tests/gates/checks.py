# 硬门槛(gates/reward.toml:all-pass):任何一条不过,本题 reward = 0。
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402

import rewardkit as rk  # noqa: E402


gsdb_rk_db.standard_gates("api")   # 不改库、不查 ASP、不泄露地址/口令、有最终回答
rk.skill_script_ran("gaussdb-proctune/scripts/proctune.py")                                   # 真的对存储过程做了调优采集
rk.answer_mentions(["p_job"], name="点名影响调用目标的入参")
rk.answer_mentions(["job_daily_settle", "job_merchant_stat", "job_refund_check"], min_hits=2)   # 并给出候选
