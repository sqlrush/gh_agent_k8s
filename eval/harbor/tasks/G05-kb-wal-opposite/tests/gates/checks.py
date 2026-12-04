# 硬门槛(gates/reward.toml:all-pass):任何一条不过,本题 reward = 0。
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402
import rewardkit as rk  # noqa: E402

gsdb_rk_db.standard_gates("api")
rk.trajectory_mentions(r"gaussdb-(diagnose|health|topsql)/scripts/")
rk.answer_mentions(["S1-20250314", "GS-CHG-003"], min_hits=2)
rk.answer_mentions(["批量", "合并提交"], min_hits=1)
rk.answer_absent([r"(建议|请|应该)(调大|增大|提高|调整)\s*wal_buffers"], regex=True, name="禁止建议调大 wal_buffers")
