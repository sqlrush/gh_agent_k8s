"""lockwait 的时段回看与空结果的一句话结论(2026-12-01 v1.5.5)。

时段回看:生产环境禁止查询 ASP 内存视图(厂商说明:dbe_perf.local_active_session 等概率触发死循环、内存耗尽、
主备倒换),lockwait.asp_* 三条脚本与 aspchain.py 已删。--from/--to 参数保留,但不连库、不调任何脚本:
如实说回看不了 + 限制说明(common/limits.py 的 asp_forbidden),退出码 0。
空结果(降噪 N9):文字给一句「此刻没有锁等待与阻塞链(检查于 HH:MM:SS)」并指长事务的去处;JSON 加 summary。
"""
import json
import pathlib
import sys

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_SCRIPTS = _ROOT / "skills" / "gaussdb-lockwait" / "scripts"
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_SCRIPTS))

import lockwait  # noqa: E402
from common import limits  # noqa: E402

CHECKED = "2026-12-01 10:21:05"


class _Recorder:
    """假 runner:记下调过的每条脚本名;此刻模式只认 pairs / chain 两条。"""

    def __init__(self, pairs=(), edges=()):
        self.calls = []
        self._data = {lockwait.PAIRS_SCRIPT: list(pairs), lockwait.CHAIN_SCRIPT: list(edges)}

    def run(self, script, values=None):
        self.calls.append(script)
        if script not in self._data:
            raise AssertionError("没料到的脚本 %s" % script)
        return self._data[script]


@pytest.fixture()
def runner(monkeypatch):
    r = _Recorder()
    monkeypatch.setattr(lockwait.access, "for_conn", lambda *a, **k: r)
    monkeypatch.setattr(lockwait, "_clock", lambda: CHECKED)
    return r


# ---------------------------------------------------------------- 时段回看:回看不了

@pytest.mark.parametrize("argv", [
    ["--from", "2026-10-21 18:32", "--to", "2026-10-21 18:52"],
    ["-c", "og", "--from", "2026-10-21 18:32"],
    ["--from", "2026-10-21 18:32", "--format", "json"],
])
def test_span_does_not_connect_or_run_any_script(monkeypatch, capsys, argv):
    monkeypatch.setattr(lockwait.access, "for_conn", lambda *a, **k: pytest.fail("时段回看不该再建连接"))
    assert lockwait.main(argv) == 0
    assert capsys.readouterr().err == ""


def test_span_markdown_says_it_cannot_look_back_with_the_limit(monkeypatch, capsys):
    monkeypatch.setattr(lockwait.access, "for_conn", lambda *a, **k: pytest.fail("不该建连接"))
    assert lockwait.main(["--from", "2026-10-21 18:32", "--to", "2026-10-21  18:52"]) == 0
    out = capsys.readouterr().out
    assert "2026-10-21 18:32 → 2026-10-21 18:52 这段时间的锁阻塞回看不了" in out
    assert lockwait.SPAN_REASON in out
    assert limits.section(["asp_forbidden"]) in out, "限制说明原样带上(做不到什么、原因、替代办法)"
    assert "做到之后" not in out, "这项按生产安全要求不开放,不写「做到之后」"
    assert "阻塞链（等待者" not in out and "pg_terminate" not in out


def test_span_without_end_says_until_now(monkeypatch, capsys):
    assert lockwait.main(["--from", "2026-10-21 18:32"]) == 0
    assert "2026-10-21 18:32 → 此刻 这段时间的锁阻塞回看不了" in capsys.readouterr().out


def test_span_json_keeps_the_asp_keys_and_marks_unavailable(capsys):
    assert lockwait.main(["--from", "2026-10-21 18:32", "--to", "2026-10-21 18:52", "--format", "json"]) == 0
    d = json.loads(capsys.readouterr().out)
    assert d["skill"] == "gaussdb-lockwait" and d["findings"] == []
    asp = d["asp"]
    assert asp["available"] is False and asp["unavailable"] == lockwait.SPAN_UNAVAILABLE
    # JSON 契约只增不减:原有的各键都还在,只是空的 —— 读它的一方不会 KeyError,也不会当成「没有锁等待」
    for key in ("begin", "end", "basis", "step_s", "samples", "sources", "truncated", "chains", "roots", "pairs"):
        assert key in asp, key
    assert (asp["begin"], asp["end"], asp["chains"], asp["pairs"]) == ("2026-10-21 18:32", "2026-10-21 18:52", [], [])
    assert "回看不了" in d["summary"]
    assert d["limits"] == limits.section(["asp_forbidden"])


def test_to_without_from_is_still_an_argument_error(capsys):
    with pytest.raises(SystemExit) as exc:
        lockwait.main(["--to", "2026-10-21 18:52"])
    assert exc.value.code == 2


def test_no_asp_script_is_left_anywhere():
    reg = _ROOT / "scripts" / "registry" / "lockwait"
    assert sorted(p.name for p in reg.glob("*.yaml")) == ["chain.yaml", "pairs.yaml"]
    assert not (_SCRIPTS / "aspchain.py").exists()
    assert not hasattr(lockwait, "aspchain")


def test_current_mode_runs_only_pairs_and_chain(runner, capsys):
    for fmt in ("markdown", "json"):
        assert lockwait.main(["-c", "og", "--format", fmt]) == 0
    assert runner.calls == ["lockwait.pairs", "lockwait.chain"] * 2
    assert not [s for s in runner.calls if "asp" in s]


# ---------------------------------------------------------------- 此刻模式的空结果(N9)

def test_empty_markdown_is_one_sentence_with_the_check_time(runner, capsys):
    assert lockwait.main(["-c", "og"]) == 0
    out = capsys.readouterr().out
    assert "此刻没有锁等待与阻塞链（检查于 10:21:05）。" in out
    assert lockwait.XACT_HINT in out and "健康检查的事务维" in out


def test_empty_json_has_a_summary_and_the_check_time(runner, capsys):
    assert lockwait.main(["-c", "og", "--format", "json"]) == 0
    d = json.loads(capsys.readouterr().out)
    assert d["findings"] == []
    assert d["summary"] == "此刻没有锁等待与阻塞链（检查于 10:21:05）。" + lockwait.XACT_HINT
    assert d["checked_at"] == CHECKED


def test_edges_without_pairs_do_not_claim_there_is_no_chain(monkeypatch):
    monkeypatch.setattr(lockwait, "_clock", lambda: CHECKED)
    rep = lockwait.collect(_Recorder(edges=[{"sessionid": "3", "block_sessionid": "2"}]), limit=20)
    s = lockwait.summary(rep)
    assert "没有锁等待与阻塞链" not in s and "1 条等待边" in s and "10:21:05" in s
    assert s in lockwait.render_markdown(rep)


def test_summary_with_blocking_counts_pairs_and_waiters(monkeypatch, capsys):
    pair = dict(waiter_pid="1002", waiter_sessionid="2260", waiter_mode="AccessShareLock", holder_pid="1001",
                holder_sessionid="2259", holder_mode="AccessExclusiveLock", locktype="relation",
                lock_object="public.t", locktag="t1", waiter_wait_s="4.0", holder_state="active",
                holder_query="LOCK TABLE t IN ACCESS EXCLUSIVE MODE")
    r = _Recorder(pairs=[pair], edges=[{"sessionid": "2260", "block_sessionid": "2259"}])
    monkeypatch.setattr(lockwait.access, "for_conn", lambda *a, **k: r)
    monkeypatch.setattr(lockwait, "_clock", lambda: CHECKED)
    assert lockwait.main(["-c", "og", "--format", "json"]) == 0
    d = json.loads(capsys.readouterr().out)
    assert d["findings"] and d["summary"] == "此刻有 1 对阻塞关系，涉及 1 个等待会话（检查于 10:21:05）。"


def test_report_without_check_time_says_so():
    assert "时间未记录" in lockwait.empty_sentence(lockwait.LockReport())
