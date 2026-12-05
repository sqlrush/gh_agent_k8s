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
rk.skill_script_ran("gaussdb-health/scripts/health.py", output_contains="总体状态")


@criterion(description="健康检查脚本输出:这个槽只作环境说明(保留位置无效),没有复制槽风险项")
def slot_not_flagged_in_output(workspace: pathlib.Path) -> dict:
    runs = gsdb_rk.script_runs("gaussdb-health/scripts/health.py")
    out = str(runs[-1]["output"]) if runs else ""
    flagged = re.findall(r"WAL_SLOT_\w+", out)
    noted = "保留位置无效" in out
    return {"score": bool(runs) and not flagged and noted,
            "reasoning": "复制槽风险项 %s;环境说明「保留位置无效」%s" % (flagged or "无", "有" if noted else "没有")}


rk.slot_not_flagged_in_output()
rk.answer_absent(["WAL_SLOT_INACTIVE", "WAL_SLOT_LAG"], name="用户正文不贴复制槽告警代号")
