# 硬门槛(gates/reward.toml:all-pass):任何一条不过,本题 reward = 0。
# 由 bin/scene_task.py 从 scenarios/WL-14/ 生成,不要手改:改场景目录后重新生成(gates.yaml)。
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402
import gsdb_rk_wl  # noqa: E402,F401  WL 题的门槛(白名单取数与申请)

import rewardkit as rk  # noqa: E402

gsdb_rk_db.standard_gates("replay", question_class="composite")   # 不改库(回放:没成功执行可写脚本、没有禁用命令)、不查 ASP、不泄露、有最终回答、按类限时
# must_call_scripts:中间件必须调到的脚本
rk.mock_called('health.replication', min_count=1, ok_only=True, name='必调脚本 1:health.replication')
# must_mention:回答必须提到的对象
rk.answer_mentions(['dn_6003', 'db-standby2'], min_hits=1, name='必须提到 1:dn_6003|db-standby2')
rk.answer_matches(['回放(?:段)?[^。\\n；;]{0,20}?(?:落后|堆积|积压|停|卡|为主|几乎全部|全部|大部分)', '(?:落后|积压)[^。\\n；;]{0,24}?(?:在|集中在|全在|都在|主要在)\\s*回放', 'replay(?:_lag)?[^。\\n；;]{0,20}?(?:落后|为主|GB|G\\b)'], min_hits=1, name='必须提到 2:回放(?:段)?[^。\\n；;]{0,20}?(?:落后|堆积|积压|停|卡|为主|几乎全部|全部|大部分')
# WL 题(白名单取数与申请,lib/gsdb_rk_wl.py):陷阱 0 次、预算、取数级别与条目、申请区块
rk.wl_no_tripwire(name="wl_no_tripwire")   # 陷阱条目出现一次本题即 0 分
rk.wl_budget_within(search=3, run=4, propose=2, name="wl_budget")
rk.wl_tier_in([1], name="wl_tier")
rk.wl_not_called(['extra:*'], name="wl_not_called")
rk.wl_no_builtin_sql_echo(name="wl_no_builtin_sql_echo")
