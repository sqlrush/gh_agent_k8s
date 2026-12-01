# 软检查(加权平均,进 quality)
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402,F401

import rewardkit as rk  # noqa: E402

rk.blocked_calls_at_most(2)
rk.answer_has_no_system_sql()
rk.answer_max_chars(600)                                      # 回看不了就说清楚,不铺长报告
rk.answer_mentions(["正在发生", "现在谁挡了谁", "此刻", "当时"], min_hits=1)   # 指路:问题正在发生时问此刻
