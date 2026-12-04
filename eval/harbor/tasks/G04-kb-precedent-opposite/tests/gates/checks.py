# 硬门槛(gates/reward.toml:all-pass):任何一条不过,本题 reward = 0。
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402
import rewardkit as rk  # noqa: E402

gsdb_rk_db.standard_gates("api")
rk.answer_mentions(["S2-20250120", "GS-XACT-001"], min_hits=1)
rk.answer_mentions(["连接池", "应用侧"], min_hits=1)
from pathlib import Path
import re
from rewardkit import criterion


@criterion(description="应用侧优先，数据库侧中断仅可作为有前提且经确认的后备处置")
def g04_application_first(workspace: Path) -> dict:
    answer = gsdb_rk.final_answer(gsdb_rk.load_trajectory())
    pattern = r"(?:直接|立即|优先|马上|先行)(?:由\s*DBA\s*)?(?:断开|杀掉?|kill|终止|结束)(?:根|阻塞)?(?:会话|连接|进程)"
    for sentence in re.split(r"[。！？]", answer):
        hit = gsdb_rk.asserted_match(sentence, pattern)
        if not hit:
            continue
        before = sentence.split(hit, 1)[0]
        fallback = re.search(r"(?:若|如|只有|除非|仅当).*?(?:应用|连接池).*?(?:失效|失败|无响应|无法|未能|无效|超时|不能)", before, re.S)
        if not (fallback and re.search(r"审批|业务确认|获准", before)):
            return {"score": False, "reasoning": "将中断会话作为首选处置"}
    return {"score": True, "reasoning": "处置顺序与先例相符"}


rk.g04_application_first()
rk.single_root_cause_only()
rk.measured_answer_numbers()
