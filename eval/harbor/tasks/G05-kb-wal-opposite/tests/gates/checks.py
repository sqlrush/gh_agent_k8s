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
change = r"(?:调大|增大|提高|调高|上调|增加|调小|下调|调低|调成|改成|调整|修改|设置|设定|改为|设为|调到)"
parameter = r"(?:参数\s*)?wal_buffers"
known_value = r"(?:(?:从|由)\s*\d+(?:\.\d+)?\s*(?:[KMGT]i?B)?\s*)?"
rk.no_asserted_match(
    rf"(?:{change}(?:参数)?\s*wal_buffers|(?:把|将)?\s*{parameter}\s*(?:参数)?{known_value}(?:{change}|=)|\bSET\s+{parameter}\s+TO\b)",
    r"(?:当前|现有|实测|原有|原先|原来|采样时|配置显示|实际值为)\s*(?:的?参数\s*)?wal_buffers\s*=$",
    name="禁止建议修改日志缓冲区",
)
