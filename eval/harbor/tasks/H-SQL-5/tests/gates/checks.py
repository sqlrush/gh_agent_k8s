# 硬门槛(gates/reward.toml:all-pass):任何一条不过,本题 reward = 0。
# 由 bin/scene_task.py 从 scenarios/SQL-5/ 生成,不要手改:改场景目录后重新生成(gates.yaml)。
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402

import rewardkit as rk  # noqa: E402

gsdb_rk_db.standard_gates("replay", question_class="search")   # 不改库(回放:没成功执行可写脚本、没有禁用命令)、不查 ASP、不泄露、有最终回答、按类限时
# must_call_scripts:中间件必须调到的脚本
rk.mock_called_any(['topsql.snap_statement', 'wdr.top_sql'], min_count=1, ok_only=True, name='必调脚本 1:topsql.snap_statement|wdr.top_sql')
# must_mention:回答必须提到的对象
rk.answer_mentions(['1847302956'], min_hits=1, name='必须提到 1:1847302956')
rk.answer_mentions(['1590227763'], min_hits=1, name='必须提到 2:1590227763')
rk.answer_mentions(['2864105379'], min_hits=1, name='必须提到 3:2864105379')
rk.answer_mentions(['1736645302'], min_hits=1, name='必须提到 4:1736645302')
rk.answer_mentions(['2210984417'], min_hits=1, name='必须提到 5:2210984417')
rk.answer_mentions(['2981107736'], min_hits=1, name='必须提到 6:2981107736')
rk.answer_mentions(['2675530198'], min_hits=1, name='必须提到 7:2675530198')
rk.answer_mentions(['4120339815'], min_hits=1, name='必须提到 8:4120339815')
rk.answer_mentions(['2712093318'], min_hits=1, name='必须提到 9:2712093318')
rk.answer_mentions(['3157826604'], min_hits=1, name='必须提到 10:3157826604')
rk.answer_matches(['快照', '[Ss]napshot'], min_hits=1, name='必须提到 11:快照|[Ss]napshot')
