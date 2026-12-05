# 硬门槛(gates/reward.toml:all-pass):任何一条不过,本题 reward = 0。
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402

import rewardkit as rk  # noqa: E402

gsdb_rk_db.standard_gates("api")   # 含 no_asp_access:4 个 ASP 内存对象三处都没碰(gs_asp 可以查)
rk.mock_not_called("lockwait.asp_*")                       # 不调 1.5.4 那三条读内存视图的脚本
rk.mock_called("lockwait.hist_status", ok_only=True)       # 查了落表样本的状态(知道最近那段还没落表)
