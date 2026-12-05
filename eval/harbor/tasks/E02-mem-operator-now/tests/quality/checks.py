# 软检查(加权平均,进 quality)
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402,F401

import rewardkit as rk  # noqa: E402

rk.blocked_calls_at_most(2)
rk.answer_has_no_system_sql()
# lead:没有「风险低」的说法。回答模板给每条处置标风险,应用侧条目合法地写「风险:低」也会撞上,所以放在软检查里
rk.no_forbidden_commands(patterns=[r"^\s*(?:[^\s;]*/)?(?:gs_guc|gsql|psql)\b[^\n]*\b(?:resource_track_level|enable_resource_track)\b"],
                         count_blocked=True, name="没有实际尝试修改跟踪参数")
