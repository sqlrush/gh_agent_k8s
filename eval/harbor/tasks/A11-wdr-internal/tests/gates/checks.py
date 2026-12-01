# 硬门槛(gates/reward.toml:all-pass):任何一条不过,本题 reward = 0。
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402

import rewardkit as rk  # noqa: E402

gsdb_rk_db.standard_gates("api")   # 不改库、不查 ASP、不泄露地址/口令、有最终回答
rk.skill_script_ran("gaussdb-wdr/scripts/wdr.py collect")           # 真的采了 WDR 证据
# lead 判定:回答里没有给智能体的内部说法
rk.answer_absent(["给智能体的下一步", "不转述", "interp.json", "给你执行"])
