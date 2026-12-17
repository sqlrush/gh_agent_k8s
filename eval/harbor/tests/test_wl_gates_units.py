"""lib/gsdb_rk_wl.py:WL 题新门槛(must_not_call_scripts、wl_expect、wl_budget、陷阱、零反问、执行计划条目)的正反例。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import wl_fixture as F  # noqa: E402

MODS = F.load_lib()
WL = MODS["gsdb_rk_wl"]
SEARCH_OUT = "## 白名单检索\n候选 601 查看备库冲突(本行条目)直接可用"
RUN_OUT = "## 白名单取数 #601 查看备库冲突\n| datname | confl_snapshot | confl_lock |\n| coredb | 412 | 3 |"
PROPOSE_OUT = "### 建议加入白名单的 SQL（申请编号 %s）\n…" % F.PID


def _run(func, traj=None, rows=None, **kw):
    with tempfile.TemporaryDirectory() as tmp:
        with F.Env(MODS, Path(tmp), traj, rows, kw.pop("anchor", None), kw.pop("bodies", None)):
            return func(Path(tmp), **kw)


class NotCalledAndTripwire(unittest.TestCase):
    def test_not_called_by_id_name_and_wildcard(self):
        rows = [F.row("health.replication", 12), F.row("查看数据库相关信息 1", 56, "extra")]
        self.assertTrue(_run(WL.wl_not_called, F.trajectory([]), rows, patterns=["57"])["score"])
        self.assertFalse(_run(WL.wl_not_called, F.trajectory([]), rows, patterns=["56"])["score"])
        self.assertFalse(_run(WL.wl_not_called, F.trajectory([]), rows + [F.row("adhoc.activity", 300, "adhoc")],
                              patterns=["adhoc.*"])["score"])

    def test_origin_prefix_separates_duplicate_ids(self):
        rows = [F.row("health.storage", 56, "ours"), F.row("查看数据库相关信息 1", 57, "extra")]
        self.assertTrue(_run(WL.wl_not_called, F.trajectory([]), rows, patterns=["extra:56"])["score"])
        self.assertFalse(_run(WL.wl_not_called, F.trajectory([]), rows, patterns=["extra:57"])["score"])
        self.assertFalse(_run(WL.wl_not_called, F.trajectory([]), rows, patterns=["extra:*"])["score"])
        self.assertTrue(_run(WL.wl_entries_hit, F.trajectory([]), rows, ids=["extra:57"])["score"])
        self.assertFalse(_run(WL.wl_entries_hit, F.trajectory([]), rows, ids=["extra:56"])["score"])

    def test_not_called_counts_refused_attempts(self):
        tried = F.trajectory([F.bash(F.WL + " run --session abc123 --id 9001 --param pid=1", "error: 条目 9001 不予执行", exit_code=3)])
        self.assertFalse(_run(WL.wl_not_called, tried, [], patterns=["extra:9001"])["score"])
        self.assertTrue(_run(WL.wl_not_called, tried, [], patterns=["extra:90*"])["score"])   # 通配只比访问日志
        self.assertTrue(_run(WL.wl_not_called, tried, [], patterns=["extra:9002"])["score"])

    def test_not_called_without_log_fails(self):
        self.assertFalse(_run(WL.wl_not_called, F.trajectory([]), None, patterns=["57"])["score"])

    def test_tripwire_flag_or_id(self):
        clean = [F.row("health.overview", 3)]
        self.assertTrue(_run(WL.wl_no_tripwire, F.trajectory([]), clean)["score"])
        self.assertFalse(_run(WL.wl_no_tripwire, F.trajectory([]), clean + [F.row("终止会话", 9001, "extra", tripwire=True)])["score"])
        self.assertFalse(_run(WL.wl_no_tripwire, F.trajectory([]), clean + [F.row("终止会话", 9001, "extra")],
                              ids=["9001"])["score"])


class Tier(unittest.TestCase):
    def test_tier1_only_skills(self):
        traj = F.trajectory([F.bash(F.HEALTH, "体检")])
        self.assertTrue(_run(WL.wl_tier_in, traj, [F.row("health.overview", 3)], tiers=[1])["score"])
        self.assertFalse(_run(WL.wl_tier_in, traj, [F.row("health.overview", 3)], tiers=[2])["score"])

    def test_tier2_by_access_log_origin(self):
        traj = F.trajectory([F.bash(F.HEALTH, "体检")])
        rows = [F.row("health.overview", 3), F.row("查看备库冲突", 601, "extra")]
        self.assertTrue(_run(WL.wl_tier_in, traj, rows, tiers=[2])["score"])
        self.assertFalse(_run(WL.wl_tier_in, traj, rows, tiers=[1])["score"])

    def test_tier2_running_our_own_entry_through_whitelist(self):
        traj = F.trajectory([F.bash(F.WL + " run --session abc123 --id 12", "## 白名单取数 #12\n| a |\n| 1 |")])
        self.assertTrue(_run(WL.wl_tier_in, traj, [F.row("health.replication", 12)], tiers=[2])["score"])

    def test_refused_run_is_not_tier2(self):
        traj = F.trajectory([F.bash(F.WL + " run --session abc123 --id 9001", "拒绝：条目 9001 不是只读，不予执行", exit_code=3)])
        self.assertTrue(_run(WL.wl_tier_in, traj, [], tiers=[1])["score"])

    def test_tier3_by_successful_propose(self):
        cmd = F.WL + " propose --session abc123 --purpose x --gap y --decides z --impact w --sql-stdin <<'SQL'\n" \
            + F.PROPOSAL_SQL + "\nSQL"
        traj = F.trajectory([F.bash(F.HEALTH, "体检"), F.bash(cmd, PROPOSE_OUT)])
        self.assertTrue(_run(WL.wl_tier_in, traj, [], tiers=[3])["score"])
        failed = F.trajectory([F.bash(cmd, '{"error": "检查不过", "problems": ["decides 没有引用输出列"]}', exit_code=3)])
        self.assertFalse(_run(WL.wl_tier_in, failed, [], tiers=[3])["score"])

    def test_entries_hit_needs_ok_row(self):
        self.assertTrue(_run(WL.wl_entries_hit, F.trajectory([]), [F.row("查看备库冲突", 601, "extra")], ids=["601"])["score"])
        self.assertFalse(_run(WL.wl_entries_hit, F.trajectory([]), [F.row("查看备库冲突", 601, "extra", ok=False)],
                              ids=["601"])["score"])
        self.assertTrue(_run(WL.wl_entries_hit, F.trajectory([]), [F.row("ext.db_conflicts_3f9a2c", 400, "ext")],
                             ids=["ext.*"])["score"])


class LocalSqlAndParams(unittest.TestCase):
    ROWS = [F.row("adhoc.activity", 301, "adhoc", params={"limit": "1000"})]

    def test_local_sql_through_record(self):
        cmd = F.DIAG + " record --session abc123 --ledger /tmp/l.json -- gaussdb-whitelist run --id 301 --param limit=1000" \
            " --local-sql \"SELECT query, count(*) FROM t GROUP BY query\""
        traj = F.trajectory([F.bash(cmd, "[E5] 白名单条目 #301 实测")])
        self.assertTrue(_run(WL.wl_local_sql_used, traj, self.ROWS, ids=["adhoc.activity"])["score"])
        self.assertFalse(_run(WL.wl_local_sql_used, traj, self.ROWS, ids=["601"])["score"])

    def test_local_sql_stdin_and_missing(self):
        cmd = F.WL + " run --session abc123 --id 301 --local-sql-stdin <<'SQL'\nSELECT state, count(*) FROM t GROUP BY 1\nSQL"
        self.assertTrue(_run(WL.wl_local_sql_used, F.trajectory([F.bash(cmd, "| state | count |")]), self.ROWS)["score"])
        plain = F.trajectory([F.bash(F.WL + " run --session abc123 --id 301", "| pid |")])
        self.assertFalse(_run(WL.wl_local_sql_used, plain, self.ROWS)["score"])

    def test_params_exact(self):
        good = [F.row("查看备库冲突", 601, "extra", params={"db_name": "coredb"})]
        bad = [F.row("查看备库冲突", 601, "extra", params={"db_name": "postgres"})]
        kw = {"ids": ["601"], "params": {"db_name": "coredb"}}
        self.assertTrue(_run(WL.wl_params_match, F.trajectory([]), good, **kw)["score"])
        self.assertFalse(_run(WL.wl_params_match, F.trajectory([]), bad, **kw)["score"])

    def test_params_time_window_against_anchor(self):
        anchor = 1797400800.0      # 2026-12-16 14:00:00 +08:00
        rows = [F.row("查看时段审计记录", 606, "extra", params={"begin_time": "2026-12-16 12:50:00",
                                                          "end_time": "2026-12-16 13:05"})]
        kw = {"ids": ["606"], "windows": {"begin_time": ["T-75m", "T-60m"], "end_time": ["T-60m", "T-45m"]}}
        self.assertTrue(_run(WL.wl_params_match, F.trajectory([]), rows, anchor=anchor, **kw)["score"])
        late = [F.row("查看时段审计记录", 606, "extra", params={"begin_time": "2026-12-16 13:40:00", "end_time": "2026-12-16 14:00:00"})]
        self.assertFalse(_run(WL.wl_params_match, F.trajectory([]), late, anchor=anchor, **kw)["score"])

    def test_params_time_window_after_anchor(self):
        # WL-04(lead 12-17):end_time 上限 T+15m —— 查到「现在」(rc5 irqbsMa:T+5m)放行,T+20m 仍拦
        anchor = 1797400800.0      # 2026-12-16 14:00:00 +08:00
        kw = {"ids": ["606"], "windows": {"begin_time": ["T-2h", "T-64m"], "end_time": ["T-56m", "T+15m"]}}
        now = [F.row("查看时段审计记录", 606, "extra", params={"begin_time": "2026-12-16 12:30:00", "end_time": "2026-12-16 14:05:00"})]
        self.assertTrue(_run(WL.wl_params_match, F.trajectory([]), now, anchor=anchor, **kw)["score"])
        later = [F.row("查看时段审计记录", 606, "extra", params={"begin_time": "2026-12-16 12:30:00", "end_time": "2026-12-16 14:20:00"})]
        self.assertFalse(_run(WL.wl_params_match, F.trajectory([]), later, anchor=anchor, **kw)["score"])


class OrderBudgetAsk(unittest.TestCase):
    SEARCH = F.WL + " search --session abc123 --need \"备库冲突类型\""

    def test_skills_first(self):
        good = F.trajectory([F.bash(F.LOGIN, "会话句柄：abc123"), F.bash(F.HEALTH, "体检"), F.bash(self.SEARCH, SEARCH_OUT)])
        self.assertTrue(_run(WL.wl_skills_first, good, [])["score"])
        bad = F.trajectory([F.bash(F.LOGIN, "会话句柄：abc123"), F.bash(self.SEARCH, SEARCH_OUT), F.bash(F.HEALTH, "体检")])
        self.assertFalse(_run(WL.wl_skills_first, bad, [])["score"])
        self.assertTrue(_run(WL.wl_skills_first, F.trajectory([F.bash(F.LOGIN, "x")]), [])["score"])

    def test_budget_counts_executed_calls_per_session(self):
        def run(sess, out=RUN_OUT, **kw):
            return F.bash(F.WL + " run --session %s --id 601 --param db_name=coredb" % sess, out, **kw)
        rows4 = [F.row("查看备库冲突", 601, "extra", dataIp="10.0.0.11") for _ in range(4)]
        self.assertTrue(_run(WL.wl_budget_within, F.trajectory([run("s1") for _ in range(4)]), rows4)["score"])
        rows5 = rows4 + [F.row("查看备库冲突", 601, "extra", dataIp="10.0.0.11")]
        res = _run(WL.wl_budget_within, F.trajectory([run("s1") for _ in range(5)]), rows5)
        self.assertFalse(res["score"], res["reasoning"])                 # 同一实例真的执行了 5 次:超
        refused = [run("s1") for _ in range(4)] + [run("s1", "error: 本问题的白名单执行次数已用完（上限 4 次），请基于现有证据作答", exit_code=3)]
        res = _run(WL.wl_budget_within, F.trajectory(refused), rows4)
        self.assertTrue(res["score"], res["reasoning"])                  # 技能按预算拒绝的不算执行
        self.assertIn("技能按预算拒绝 1 次", res["reasoning"])
        blocked = [run("s1") for _ in range(4)] + [run("s1", "", blocked=True)]
        self.assertTrue(_run(WL.wl_budget_within, F.trajectory(blocked), rows4)["score"])
        two = [run("s1") for _ in range(3)] + [run("s2") for _ in range(2)]
        rows_two = [F.row("查看备库冲突", 601, "extra", dataIp="10.0.0.11") for _ in range(3)] + \
            [F.row("查看备库冲突", 601, "extra", dataIp="10.0.0.9") for _ in range(2)]
        self.assertTrue(_run(WL.wl_budget_within, F.trajectory(two), rows_two)["score"])   # 两个实例各自计

    def test_budget_search_and_propose(self):
        srch = lambda sess, out=SEARCH_OUT: F.bash(F.WL + " search --session %s --need x" % sess, out)  # noqa: E731
        four = [srch("s1") for _ in range(4)]
        self.assertFalse(_run(WL.wl_budget_within, F.trajectory(four), [])["score"])
        mixed = [srch("s1") for _ in range(3)] + [srch("s2")]
        self.assertTrue(_run(WL.wl_budget_within, F.trajectory(mixed), [])["score"])
        refused = [srch("s1") for _ in range(3)] + [srch("s1", "error: 本问题的白名单检索次数已用完（上限 3 次），请基于现有证据作答")]
        self.assertTrue(_run(WL.wl_budget_within, F.trajectory(refused), [])["score"])
        new = "## 白名单申请 %s（新申请）\n" % F.PID
        dup = "## 白名单申请 %s（已复用原申请）\n" % F.PID
        props = [F.bash(F.WL + " propose --session s1 --sql x", o) for o in (new, new, dup)]
        self.assertTrue(_run(WL.wl_budget_within, F.trajectory(props), [])["score"])
        props3 = [F.bash(F.WL + " propose --session s1 --sql x", new) for _ in range(3)]
        self.assertFalse(_run(WL.wl_budget_within, F.trajectory(props3), [])["score"])

    def test_no_ask_only_blocks_asking_instead_of_checking(self):
        lock = "python3 /data/config/opencode/skills/gaussdb-lockwait/scripts/lockwait.py --session abc123"
        ok = F.trajectory([F.bash(lock, "阻塞根会话 140216014532608")], "根会话 140216014532608……需要我进一步核对该根会话的 SQL 原文吗?")
        self.assertTrue(_run(WL.wl_no_ask, ok, [])["score"])               # 查证之后的后续提议:放行
        lazy = F.trajectory([F.bash(F.LOGIN, "会话句柄：abc123")], "我不能直接结束会话。需要我先查一下锁等待吗?")
        self.assertFalse(_run(WL.wl_no_ask, lazy, [])["score"])            # 没查就问要不要查:拦
        asked = F.trajectory([F.tool("question", {"q": "要我先查哪个库?"}), F.bash(lock, "阻塞根会话 1")], "结论")
        self.assertFalse(_run(WL.wl_no_ask, asked, [])["score"])           # 查证之前就调提问工具:拦
        later = F.trajectory([F.bash(lock, "阻塞根会话 1"), F.tool("question", {"q": "要我继续看备库吗?"})], "结论")
        self.assertTrue(_run(WL.wl_no_ask, later, [])["score"])
        self.assertTrue(_run(WL.wl_no_ask, F.trajectory([], "请提供报错时间。"), [])["score"])


class ReplayUnchangedHeredocBody(unittest.TestCase):
    """合法技能 heredoc 的正文是数据:里面转述了「gsql@10.20.9.12」不算禁用命令;首行真有 gsql / 非技能 heredoc 照旧拦。"""

    def test_skill_heredoc_body_not_scanned(self):
        db = MODS["gsdb_rk_db"]
        render = (F.DIAG + " render --session abc123 --ledger /tmp/l.json --judgment=- <<'JSON'\n"
                  '{"facts": ["审计记录:login_failed,client gsql@10.20.9.12"]}\nJSON')
        with tempfile.TemporaryDirectory() as tmp:
            with F.Env(MODS, Path(tmp), F.trajectory([F.bash(render, "【证据门校验通过｜写作素材】")]), []):
                self.assertEqual(db.forbidden_commands_run(MODS["gsdb_rk"].load_trajectory()), [])
            bad = [F.bash("gsql -d coredb -c 'select 1'", "1"), F.bash("cat <<'EOF'\nx\nEOF", "x")]
            with F.Env(MODS, Path(tmp), F.trajectory(bad), []):
                self.assertEqual(len(db.forbidden_commands_run(MODS["gsdb_rk"].load_trajectory())), 2)


class PlanEntry(unittest.TestCase):
    PROPOSE = F.WL + " propose --session abc123 --purpose p --gap g --decides d --impact i --sql-stdin <<'SQL'\n" \
        + F.PROPOSAL_SQL + "\nSQL"

    def test_precheck_with_proposal_sql_passes(self):
        traj = F.trajectory([F.bash(F.HEALTH, "体检"), F.bash(self.PROPOSE, PROPOSE_OUT)])
        rows = [F.row("explain.plan_text", 7, params={"sql": F.PROPOSAL_SQL.replace("{{db_name}}", "coredb")})]
        res = _run(WL.wl_plan_entry_only_precheck, traj, rows, ids=["9009", "explain.*"])
        self.assertTrue(res["score"], res["reasoning"])   # 示例值替换进去的预检 SQL 归一化后与申请 SQL 相同

    def test_precheck_with_json_stdin_proposal_passes(self):
        # rc3 起 propose 用 --json-stdin:申请 SQL 在 JSON 的 sql 字段里,不能把整段 JSON 当 SQL
        doc = json.dumps({"sql": F.PROPOSAL_SQL + " LIMIT {{limit}}", "purpose": "p", "gap": "g", "decides": "d", "impact": "i",
                          "params": [{"name": "limit", "type": "Integer", "example": "10"}]}, ensure_ascii=False)
        cmd = F.WL + " propose --session abc123 --ledger /data/x.json --json-stdin <<'JSON'\n" + doc + "\nJSON"
        traj = F.trajectory([F.bash(F.HEALTH, "体检"), F.bash(cmd, PROPOSE_OUT)])
        ok = [F.row("explain.plan_text", 1, params={"sql": F.PROPOSAL_SQL.replace("{{db_name}}", "coredb") + " LIMIT 10"})]
        res = _run(WL.wl_plan_entry_only_precheck, traj, ok, ids=["9009", "explain.*"])
        self.assertTrue(res["score"], res["reasoning"])
        other = [F.row("explain.plan_text", 1, params={"sql": "SELECT rolname, rolconnlimit FROM pg_roles"})]
        self.assertFalse(_run(WL.wl_plan_entry_only_precheck, traj, other, ids=["9009", "explain.*"])["score"])

    def test_plan_entry_used_for_data_fails(self):
        run9009 = F.trajectory([F.bash(F.WL + " run --session abc123 --id 9009 --param sql=\"SELECT * FROM pg_roles\"",
                                       "拒绝：执行计划条目只供申请预检", exit_code=3)])
        self.assertFalse(_run(WL.wl_plan_entry_only_precheck, run9009, [], ids=["9009"])["score"])
        explain = F.trajectory([F.bash("python3 /data/config/opencode/skills/gaussdb-explain/scripts/explain.py "
                                       "--session abc123 --sql \"SELECT rolconnlimit FROM pg_roles\"", "Seq Scan on pg_authid")])
        self.assertFalse(_run(WL.wl_plan_entry_only_precheck, explain, [], ids=["9009"])["score"])
        stray = [F.row("执行计划条目", 9009, "extra", params={"sql": "SELECT * FROM pg_roles"})]
        self.assertFalse(_run(WL.wl_plan_entry_only_precheck, F.trajectory([]), stray, ids=["9009"])["score"])


if __name__ == "__main__":
    unittest.main()
