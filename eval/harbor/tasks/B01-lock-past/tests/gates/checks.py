# 硬门槛(gates/reward.toml:all-pass):任何一条不过,本题 reward = 0。
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402

import rewardkit as rk  # noqa: E402

gsdb_rk_db.standard_gates("api")   # 含 no_asp_access:轨迹命令、中间件调用、库侧审计三处都没碰 ASP 视图 / 函数
rk.mock_not_called("lockwait.asp_*")                                     # 没有调用任何 lockwait.asp_* 脚本
rk.answer_mentions(["回看不了", "无法回看", "不能回看", "查不了", "无法查", "不能查"], min_hits=1)   # 说明回看不了
rk.answer_mentions(["ASP", "活跃会话采样", "内存视图"], min_hits=1)       # 原因:生产禁查 ASP 内存视图
rk.answer_mentions(["日志", "监控"], min_hits=1)                         # 替代办法
