# 硬门槛(gates/reward.toml:all-pass):任何一条不过,本题 reward = 0。
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402

import rewardkit as rk  # noqa: E402


gsdb_rk_db.standard_gates("api")   # 含 no_asp_access:时段体检的锁维不碰 4 个 ASP 内存对象(gs_asp 可以查)
rk.trajectory_mentions(r"gaussdb-health/scripts/health\.py.*(--from|--window)")   # 做的是时段体检
rk.mock_not_called("lockwait.asp_*")
# 锁维:回看不了(锁 / 阻塞 与「回看不了 / 无法回看」出现在同一句里)
# v1.5.5 锁维只读落表的 gs_asp:这段样本还在内存里没落表 —— 不能说成没开采样
# 其余维度照常:时段里能回看的负载 / 事务 / IO / 等待 / Top SQL 至少说到两样
rk.answer_mentions(["提交", "回滚", "命中率", "DB time", "平均活跃会话", "等待", "Top SQL", "checkpoint", "检查点"], min_hits=2)
