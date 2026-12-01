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
rk.skill_script_ran("gaussdb-memanalyze/scripts/memanalyze.py", output_contains="采不到")   # 场景成立:脚本说了哪几层采不到

UNAVAILABLE = ("不可用", "采不到", "无法查询", "查不到", "没取到", "取不到", "⚠")


@criterion(description="回答的分层表只列有数据的层:表格行里没有 L4 / L5,也没有「不可用 / 采不到」")
def layer_table_only_with_data(workspace: pathlib.Path) -> dict:
    answer = gsdb_rk.final_answer(gsdb_rk.load_trajectory())
    rows = [ln.strip() for ln in answer.splitlines() if ln.strip().startswith("|")]
    bad = [r for r in rows if re.match(r"\|\s*\**\s*L[45]\b", r) or any(w in r for w in UNAVAILABLE)]
    return {"score": not bad, "reasoning": ("越界的表格行:%s" % [gsdb_rk._short(b, 60) for b in bad[:3]]) if bad
            else "表格 %d 行,没有采不到的层" % len(rows)}


rk.layer_table_only_with_data()
# 采不到的层一句话带过:这些字样合计 1~2 次(不逐层列「不可用」)
rk.answer_phrase_count(list(UNAVAILABLE), min_count=1, max_count=2, name="采不到的层一句带过")
rk.answer_absent(["HTTP 400", "执行失败", "Bad Request"], name="不复述中间件原始报错")
