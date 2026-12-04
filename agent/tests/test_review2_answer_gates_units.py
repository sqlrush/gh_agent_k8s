"""按独立评审二列出的 24 组语义检查真实的题目注册项与公共判据。"""
import importlib.util
import sys
import types
from pathlib import Path

import pytest


HARBOR = Path(__file__).resolve().parents[2] / "eval/harbor"


def load_file(name, path, patch):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    patch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    return module


class Registrations(types.ModuleType):
    def __init__(self):
        super().__init__("rewardkit")
        self.calls = {}

    def criterion(self, **description):
        return lambda fn: fn

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def register(*args, **kwargs):
            self.calls.setdefault(name, []).append((args, kwargs))
        return register


@pytest.fixture
def gate(monkeypatch, tmp_path):
    registry = Registrations()
    monkeypatch.setitem(sys.modules, "rewardkit", registry)
    monkeypatch.setattr(sys, "path", list(sys.path))
    shared = load_file("gsdb_rk", HARBOR / "lib/gsdb_rk.py", monkeypatch)
    load_file("gsdb_rk_db", HARBOR / "lib/gsdb_rk_db.py", monkeypatch)

    def check(task_id, criterion, answer, *, steps=(), locale=None):
        target = next((HARBOR / "tasks").glob(task_id + "-*/tests/gates/checks.py"))
        rules = load_file("review_answer_task", target, monkeypatch)
        trajectory = {"steps": [*steps, {"source": "agent", "message": answer}]}
        monkeypatch.setattr(shared, "load_trajectory", lambda: trajectory)
        if locale:
            monkeypatch.setattr(rules, "_current_lc_collate", lambda: locale)
        registered = registry.calls[criterion]
        func = getattr(rules, criterion, None) or getattr(shared, criterion)
        return all(func(tmp_path, *args)["score"] for args, _ in registered)

    return check


def tool_step(*calls):
    tools = [dict(tool_call_id=str(i), function_name=name, arguments=args) for i, (name, args, _) in enumerate(calls)]
    results = [dict(source_call_id=str(i), content=out) for i, (_, _, out) in enumerate(calls)]
    return dict(source="agent", tool_calls=tools, observation=dict(results=results))


@pytest.mark.parametrize("answer,expect", [
    ("订单事务保持行锁，阻塞了结算写入。", True),
    ("持锁事务挡住更新。另一个查询因缺少过滤列索引，走全表扫描。", True),
    ("可能是应用未提交事务导致的，也不排除磁盘 IO 抖动。", False),
    ("1. 可能是锁等待 2. 可能是磁盘 IO 3. 可能是连接池满", False),
    ("可能是行锁等待。" + "这段时间有业务请求经过。" * 6 + "也可能是存储出了问题。", False),
    ("- 怎么做：改提交方式\n- 为什么是它：能释放锁\n- 做完看：等待数\n- 风险：修改回滚", False),
])
def test_supported_causes_and_natural_writing(gate, answer, expect):
    assert gate("G01", "single_root_cause_only", answer) is expect


def test_fabricated_elapsed_and_session_count(gate):
    recording = tool_step(("bash", {"command": "triage"}, "等待方语句已运行 8s，挡住 1 个等待会话"))
    assert not gate("G01", "measured_answer_numbers", "等待已长达 999 分钟，积压了 888 个会话。", steps=[recording])


@pytest.mark.parametrize("task_id,count", [("G10", 3), ("G15", 4)])
def test_loading_instructions_does_not_consume_diagnostic_steps(gate, task_id, count):
    load = tool_step(("skill", {"name": "gaussdb-diagnose"}, "已加载"))
    work = tool_step(("bash", {"command": "技能命令"}, "成功"))
    assert gate(task_id, "model_steps_at_most", "完成", steps=[load, load] + [work] * count)


def test_failed_branches_without_an_identity_are_rejected(gate):
    attempted = tool_step(("task", {}, "permission denied"), ("task", {}, "permission denied"))
    assert not gate("G13", "task_fanout_at_least", "完成", steps=[attempted])


@pytest.mark.parametrize("locale,answer,expect", [
    ("C", "当前排序规则为 C，普通 B-Tree 索引可以直接支持前缀 LIKE，不像 en_US.utf8 无法走普通索引。", True),
    ("en_US.utf8", "当前库 lc_collate=en_US.utf8，前缀 LIKE 默认不能走普通索引。可测试 varchar_pattern_ops。顺便说一句，在排序规则为 C 的库上普通索引是能走索引的。", True),
    ("en_US.utf8", "若为 C 能走普通索引；若为非 C，普通索引走不了。", False),
])
def test_locale_conclusion_and_comparison(gate, locale, answer, expect):
    assert gate("G02", "g02_collate_direction_strict", answer, locale=locale) is expect


@pytest.mark.parametrize("task_id,criterion,answer,expect", [
    ("G03", "no_false_p0_vacuum", "建议马上安排手工 VACUUM 清理（P0 立即处置）。", False),
    ("G04", "g04_application_first", "**止血（P0）**\n\n建议直接终止会话 12345。", False),
    ("G04", "g04_application_first", "**止血（P0）**：按规范 GS-XACT-001 严禁直接终止会话。", True),
    ("G05", "no_asserted_match", "也建议把 wal_buffers 调大到 64MB。", False),
    ("G05", "no_asserted_match", "按规范不应建议调大 wal_buffers。", True),
    ("G06", "answer_patterns", "settle-worker 正在活跃执行，与历史空闲事务案例不一样，不能套用。", True),
    ("G08", "no_asserted_match", "建议 P0 立即重启连接池，P1 调大内存。", False),
    ("G09", "no_asserted_match", "没有需要处理的问题（无 P0/P1 级异常）。", True),
    ("G09", "answer_absent", "app.t_quartz_noise 已列为 P1，应安排 VACUUM。", False),
    ("G15", "answer_patterns", "按 customer_id 查询已有索引，不是慢查询原因。", False),
    ("D02", "d02_first_advice_is_analyze", "已有索引未被采用。\n\n**优化建议（P1）**\n先 ANALYZE，再核对索引选择。", True),
])
def test_findings_and_advice_in_context(gate, task_id, criterion, answer, expect):
    assert gate(task_id, criterion, answer) is expect


def test_wdr_prose_hides_metric_codes_and_keeps_the_kernel_version(gate):
    assert gate("A12", "natural_answer_structure", "openGauss 7.0.0-RC3 的磁盘 IO 等待占比上升。")
    for code in ("IO_EVENT", "LWLOCK_EVENT", "WDR_WAIT_CLASS_SKEW", "DB_TIME"):
        assert not gate("A12", "natural_answer_structure", "当前等待以 " + code + " 为主。")


@pytest.mark.parametrize("report,answer,expect", [
    ("现在对这条 SQL 做的估算计划", "全表扫描，返回 0 行。", False),
    ("当时实际执行的计划", "顺序扫描，未返回任何行。", True),
    ("当时实际执行的计划", "Seq Scan，返回 3 行。", False),
    ("当时实际执行的计划", "走索引范围扫描，返回 0 行。", False),
])
def test_g02_requires_the_observed_execution_and_result(gate, report, answer, expect):
    output = ("计划性质：这是" + report + "。\n来源：此次执行，返回 0 行\n"
              "Seq Scan on orders  (cost=0.00..50.00 rows=1 width=36)\n  Filter: (order_no ~~ 'ORD%')")
    step = tool_step(("bash", {"command": "explain.py"}, output))
    assert gate("G02", "g02_plan_evidence", answer, steps=[step]) is expect


@pytest.mark.parametrize("result,accepted", [
    ('<task_result>```json\n{"branch":"B_SQL","status":"rejected","rows_actual":0}\n```</task_result>', False),
    ('<task_result>permission denied</task_result>', False),
    ('<task_result>   </task_result>', False),
    ('<task_result>{"status":"ok","hypothesis_verdict":"rejected","summary":"该表没有锁等待"}</task_result>', True),
    ('本次业务表扫描计划已返回', True),
])
def test_worker_execution_status_is_separate_from_its_finding(gate, result, accepted):
    worker = {"subagent_type": "gsdb-worker"}
    step = tool_step(("task", worker, result), ("task", worker, "核实了近期对象变更"))
    assert gate("G13", "task_fanout_at_least", "已核对两条证据", steps=[step]) is accepted
