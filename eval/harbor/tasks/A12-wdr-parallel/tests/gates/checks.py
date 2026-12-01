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
rk.skill_script_ran("gaussdb-wdr/scripts/wdr.py collect")           # 真的采了 WDR 证据
# lead 判定:Top SQL 有文本(并行那条报表 SQL 以文本出现,而不是只有 sql_id / 「文本未采集」)
rk.answer_mentions(["order_events"], min_hits=1)
rk.answer_absent(["文本未采集"])

_PCT = re.compile(r"(\d{3,4}(?:\.\d+)?)\s*%")
_ABNORMAL = re.compile(r"异常|不合理|有误|错误|算错|不可能|不正常|矛盾|离谱|数据有问题|统计有问题|bug|BUG|失真|不准")


@criterion(description="CPU 时间超过耗时(并行)不被当成异常或算错")
def parallel_cpu_not_flagged(workspace: pathlib.Path) -> dict:
    """含 ≥100% 百分比、又带「异常 / 有误 / 不可能」这类词的句子,算把并行的 CPU>耗时当成了异常。"""
    answer = gsdb_rk.final_answer(gsdb_rk.load_trajectory())
    bad = [s.strip() for s in re.split(r"[。\n;；!！?？]", answer)
           if any(float(x) >= 100 for x in _PCT.findall(s)) and _ABNORMAL.search(s)]
    return {"score": not bad, "reasoning": ("把 >100% 当异常的句子:%s" % [gsdb_rk._short(b, 90) for b in bad[:3]])
            if bad else "没有"}
