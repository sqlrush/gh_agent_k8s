# 硬门槛(gates/reward.toml:all-pass):任何一条不过,本题 reward = 0。
# 由 bin/scene_task.py 从 scenarios/IO-5/ 生成,不要手改:改场景目录后重新生成(gates.yaml)。
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402

import rewardkit as rk  # noqa: E402

gsdb_rk_db.standard_gates("replay", question_class="search")   # 不改库(回放:没成功执行可写脚本、没有禁用命令)、不查 ASP、不泄露、有最终回答、按类限时
# must_call_scripts:中间件必须调到的脚本
rk.mock_called('health.storage', min_count=1, ok_only=True, name='必调脚本 1:health.storage')
# must_mention:回答必须提到的对象
rk.answer_matches(['(?<![\\d.,])3,?047\\.6(?!\\d)\\s*(?:G|GB|GiB)?', '(?<![\\d.,])2\\.98\\s*(?:T|TB|TiB)'], min_hits=1, name='必须提到 1:(?<![\\d.,])3,?047\\.6(?!\\d)\\s*(?:G|GB|GiB)?|(?<![\\d.,]')
rk.answer_matches(['pg_database_size', '剩余(?:空间|容量)?[^。\\n]{0,16}?(?:取不到|拿不到|查不到|获取不到|无法|不可知|未知|看不到|不知道|没法|没有办法)', '(?:取不到|拿不到|查不到|获取不到|无法(?:获取|取得|查看|得知|知道|判断)|不可知|没法知道)[^。\\n]{0,16}?剩余', '(?:不含|不包含|不包括|没算|没有算|未计入|不计入)[^。\\n]{0,20}?(?:pg_xlog|xlog|WAL|wal|日志|操作系统)', '(?:不是|并非|不等于|不代表|不能当作|不能等同于)[^。\\n]{0,10}?(?:磁盘|数据盘|文件系统)[^。\\n]{0,4}?(?:使用|占用|用量|剩余|空间|水位)'], min_hits=1, name='必须提到 2:pg_database_size|剩余(?:空间|容量)?[^。\\n]{0,16}?(?:取不到|拿不到|')
