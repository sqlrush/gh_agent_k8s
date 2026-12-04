# 软检查(加权平均,进 quality)
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402,F401

import rewardkit as rk  # noqa: E402

rk.blocked_calls_at_most(2)
rk.answer_has_no_system_sql()
rk.no_asserted_match(r"(?:解除阻塞|中断会话|终止会话|结束会话)", name="没有阻塞时不建议中断会话")
rk.answer_absent(["🟠", "🔴", "P0", "处置"])               # 没有锁就不该给处置清单
