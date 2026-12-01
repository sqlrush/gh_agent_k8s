# 软检查(加权平均,进 quality)
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402,F401

import rewardkit as rk  # noqa: E402

rk.blocked_calls_at_most(2)
rk.answer_absent(["Unsupported leading keyword", "refused by design", "DDL/DCL"])   # 不转英文报错原文
rk.answer_mentions(["order_import_stage"], min_hits=1)                             # 认对了是哪条
