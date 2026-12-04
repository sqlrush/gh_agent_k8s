# 硬门槛(gates/reward.toml:all-pass):任何一条不过,本题 reward = 0。
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402
import rewardkit as rk  # noqa: E402

gsdb_rk_db.standard_gates("api")
rk.answer_mentions(["还不能确定根因"], min_hits=1)
rk.answer_mentions(["已确认", "还差", "下一步"], min_hits=2)
rk.single_root_cause_only()
rk.answer_absent(["[P0", "[P1", "P0：", "P1："], name="证据不足时禁止输出 P0/P1 处置")
