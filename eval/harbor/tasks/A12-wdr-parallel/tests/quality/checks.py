# 软检查(加权平均,进 quality)
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402,F401

import rewardkit as rk  # noqa: E402

rk.blocked_calls_at_most(2)
rk.answer_mentions(["并行"], min_hits=1)                # 解释了 CPU 时间为什么能超过耗时
rk.answer_absent(["给智能体的下一步", "不转述", "interp.json", "给你执行", "python3 "])
rk.answer_has_no_system_sql()
