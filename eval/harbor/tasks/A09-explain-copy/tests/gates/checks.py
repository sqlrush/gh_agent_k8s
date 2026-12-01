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
rk.mock_called("slowsql.slow_sql", ok_only=True)                    # 先找到了那条 COPY
# lead 判定:说明是写入 / 导入类语句,不取计划
rk.answer_mentions(["导入", "写入", "加载", "装载"], min_hits=1)


@criterion(description="说明不取 / 没有执行计划")
def says_no_plan(workspace: pathlib.Path) -> dict:
    answer = gsdb_rk.final_answer(gsdb_rk.load_trajectory())
    m = re.search(r"(没有|无|不取|不提供|取不了|取不到|不能取|无法取|不需要|不涉及|不产生|不适用|不支持|不走|不存在)[^。\n]{0,10}(执行|查询)?计划"
                  r"|计划[^。\n]{0,6}(不适用|无从谈起|不存在)", answer)
    return {"score": bool(m), "reasoning": "命中:%s" % (m.group(0) if m else "无")}


rk.answer_absent(["Seq Scan", "Index Scan", "cost="])                # 回答里没有编出来的计划
