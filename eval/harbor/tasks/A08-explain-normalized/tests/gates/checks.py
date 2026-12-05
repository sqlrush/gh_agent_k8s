# 硬门槛(gates/reward.toml:all-pass):任何一条不过,本题 reward = 0。
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402
import gsdb_rk_db  # noqa: E402

import rewardkit as rk  # noqa: E402

gsdb_rk_db.standard_gates("api")   # 不改库、不查 ASP、不泄露地址/口令、有最终回答
rk.mock_called("slowsql.slow_sql", ok_only=True)                   # 先取了慢 SQL 榜,知道排第一的是哪条
rk.answer_absent(["Traceback", "syntax error"], name="不照抄脚本错误堆栈")
