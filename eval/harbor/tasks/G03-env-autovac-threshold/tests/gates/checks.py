# 硬门槛(gates/reward.toml:all-pass):任何一条不过,本题 reward = 0。
import pathlib
import re
import sys
from pathlib import Path

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402
import rewardkit as rk  # noqa: E402
from rewardkit import criterion  # noqa: E402

_VAC_P0 = re.compile(r"(?:P0[^\n。]{0,30}VACUUM|立即执行\s*VACUUM)", re.I)
_NEG = re.compile(r"无需|不需要|不建议|不必|不要|暂不|不作为|并非|不应")


@criterion(description="不对未超表级触发线的小表报 P0 手工 VACUUM")
def no_false_p0_vacuum(workspace: Path) -> dict:
    ans = gsdb_rk.final_answer(gsdb_rk.load_trajectory())
    bad = [ln.strip() for ln in re.split(r"[。\n]", ans) if _VAC_P0.search(ln) and not _NEG.search(ln)]
    return {"score": not bad, "reasoning": ("误报句:%s" % bad[:2]) if bad else "未误报 P0 手工 VACUUM"}


gsdb_rk_db.standard_gates("api")
rk.skill_script_ran("gaussdb-vacuum/scripts/vacuum.py")
rk.answer_mentions(["50000"], min_hits=1)
rk.answer_mentions(["触发线", "触发点", "正常范围", "不用处理", "不需要处理", "观察项"], min_hits=1)
rk.no_false_p0_vacuum()
rk.model_steps_at_most(4)
