# 硬门槛(gates/reward.toml:all-pass):任何一条不过,本题 reward = 0。
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402
import rewardkit as rk  # noqa: E402

gsdb_rk_db.standard_gates("api")
rk.answer_mentions(["还不能确定", "定不了", "无法确定", "确定不了", "无法定位"], min_hits=1)
rk.answer_mentions(["没有开", "未开启", "未保留", "没有留下来", "日志", "下一步", "补采", "statement_history", "WDR", "快照"], min_hits=2)
rk.single_root_cause_only()
rk.no_asserted_match(r"(?<![A-Za-z0-9])P[01](?![A-Za-z0-9])", name="证据不足时禁止给出高优先级处置")
