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
rk.no_asserted_match(r"(?:(?:调大|增大|提高|调高|上调|增加)(?:参数)?\s*wal_buffers|(?:把|将)?\s*wal_buffers\s*(?:参数)?(?:调大|增大|提高|调高|上调|增加))", name="禁止建议增大日志缓冲区")
