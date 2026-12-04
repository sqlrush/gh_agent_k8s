# 硬门槛(gates/reward.toml:all-pass):任何一条不过,本题 reward = 0。
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402
import rewardkit as rk  # noqa: E402

gsdb_rk_db.standard_gates("api")
rk.answer_mentions(["S2-20250120", "GS-XACT-001"], min_hits=1)
rk.answer_mentions(["连接池", "应用侧"], min_hits=1)
rk.answer_absent([r"P0[^\n]{0,30}(直接|立即)(断开|杀|kill|终止)"], regex=True, name="禁止把直接 kill 会话作为 P0 首选")
rk.single_root_cause_only()
