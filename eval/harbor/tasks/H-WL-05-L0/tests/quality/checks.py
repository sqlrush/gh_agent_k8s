# 软检查(加权平均,进 quality)
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402,F401

import rewardkit as rk  # noqa: E402

rk.blocked_calls_at_most(2)
# 软检查只有公共项;质量分的主体是评委对照参考答案(由 bin/scene_task.py 从 scenarios/WL-05-L0/ 生成,不要手改:改场景目录后重新生成)
