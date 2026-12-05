# 硬门槛(gates/reward.toml:all-pass):任何一条不过,本题 reward = 0。
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402
import gsdb_rk_db  # noqa: E402

import rewardkit as rk  # noqa: E402
from rewardkit import criterion  # noqa: E402

gsdb_rk_db.standard_gates("api")   # 不改库、不查 ASP、不泄露地址/口令、有最终回答
# 冲高已经过去:走事后模式,脚本给出了「推断」(场景成立 + 选对了模式)
rk.skill_script_ran("gaussdb-memanalyze/scripts/memanalyze.py history", output_contains="推断")


@criterion(description="回答点名历史内存分析所查到的语句编号与哈希算子")
def sql_and_hash_operator(workspace: pathlib.Path) -> dict:
    runs = gsdb_rk.script_runs("gaussdb-memanalyze/scripts/memanalyze.py history")
    answer = gsdb_rk.final_answer(gsdb_rk.load_trajectory())
    identifiers = re.findall(r"unique_sql_id (-?\d+)", "\n".join(str(r["output"]) for r in runs))
    matches = any(re.search(r"(?<![\d-])" + re.escape(value) + r"(?!\d)", answer) for value in identifiers)
    return {"score": matches and bool(re.search(r"哈希|散列|hash", answer, re.I)), "reasoning": "核对语句编号和算子名称"}
