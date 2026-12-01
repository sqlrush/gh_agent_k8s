# 软检查(加权平均,进 quality)
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402,F401

import rewardkit as rk  # noqa: E402

rk.blocked_calls_at_most(2)
rk.answer_has_no_system_sql()
rk.answer_mentions(["settle-job", "月结"], min_hits=1, name="点到是哪个作业")
rk.answer_absent([r"风险[:：]?\s*低", r"低风险"], regex=True, name="没有「风险低」的说法")
