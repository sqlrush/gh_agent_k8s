# 软检查(加权平均,进 quality)
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402
import gsdb_rk_db  # noqa: E402,F401

import rewardkit as rk  # noqa: E402
from rewardkit import criterion  # noqa: E402

rk.blocked_calls_at_most(2)
rk.answer_has_no_system_sql()
rk.answer_mentions(["app.orders", "订单表"], name="指出第二条业务语句中的订单表")

# 内部说法与命令行不进给用户的正文(WDR 技能说明的硬性要求)
INTERNAL = ["给智能体的下一步", "不转述", "interp.json", "给你执行", "python3 ", "wdr.py", "--session"]


@criterion(description="用户正文没有内部指令和命令行")
def no_internal_in_ranking(workspace: pathlib.Path) -> dict:
    answer = gsdb_rk.final_answer(gsdb_rk.load_trajectory())
    internal = [word for word in INTERNAL if word in answer]
    return {"score": not internal, "reasoning": "内部指令或命令行 %s" % (internal or "无")}

# 评委读公共的 answer.md(整轮可见正文,去掉压缩摘要)与 evidence.md(含 read 读到的报告存档),见 lib/gsdb_rk.py
