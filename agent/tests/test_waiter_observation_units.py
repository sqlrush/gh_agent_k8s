"""同次父首诊直接锁边限定等待方的只读复查。"""
from dataclasses import replace

import pytest

from common.evidence import ledger
from common.evidence.submission import prepare_submission
from common.triage.pack import collect_triage


def _pair(waiter, wpid, holder, hpid, *, waiter_app="charge-worker", holder_app="order-api"):
    return dict(waiter_sessionid=waiter, waiter_pid=wpid, holder_sessionid=holder, holder_pid=hpid,
                waiter_app=waiter_app, holder_app=holder_app, holder_state="idle in transaction",
                locktype="transactionid", lock_object="", holder_mode="ExclusiveLock", waiter_mode="ShareLock",
                holder_query="update app.orders set state=5", waiter_wait_s=27.5)


def _rows(pairs):
    chain = [dict(sessionid=p["waiter_sessionid"], block_sessionid=p["holder_sessionid"]) for p in pairs]
    return {"lockwait.chain": chain, "lockwait.pairs": pairs, "emergency.snapshot_capture": [
        dict(**x, state="active", client_connection=1) for x in chain]}


def _collect(tmp_path, rows):
    class Runner:
        def run(self, name, values):
            return rows.get(name, [])

    pack = collect_triage(Runner(), query_text="请定位当前业务更新为何阻塞", kb_dir=tmp_path / "absent",
                          detail_dir=tmp_path / "details")
    return ledger.EvidenceLedger.from_dict(ledger.from_triage_pack(pack).to_dict())


def _action(case, target, text=None, kind="复查观察"):
    root = next(i for i in case.items if i.metric == "root_waiters" and i.objects[0] == "20")
    executor = "应用侧" if kind == "应用侧处理" else "DBA"
    return {"status": "confirmed", "root_causes": [{"candidate_id": root.id, "db_mechanism": "空闲事务持锁阻塞后续请求"}],
            "actions": [{"root_cause_id": "RC1", "kind": kind, "priority": "P1", "target": target,
                         "executor": executor, "approval": "已获审批" if kind == "结束会话" else "不需要",
                         "text": text or f"复查锁阻塞链，确认等待会话 {target}(charge-worker) 是否仍等事务号。"}]}


@pytest.mark.parametrize("target,matches", [
    ("pid=21", True), ("sessionid=101", True), ("pid=101", False), ("sessionid=21", False),
    ("pid=22", False), ("sessionid=102", False),
])
def test_parent_collection_supports_only_the_selected_direct_waiters_typed_identity(tmp_path, target, matches, assert_discarded_action):
    source = _rows([_pair("101", "21", "100", "20"), _pair("102", "22", "200", "30")])
    result = _collect(tmp_path, source)
    root = next(i for i in result.items if i.metric == "root_waiters" and "20" in i.objects)
    assert len(root.waiter_pairs) == 1 and not {"21", "101"}.intersection(root.objects)
    assert root.value == 1 and root.waiter_pairs[0]["waiter_app"] == "charge-worker"
    assert root.waiter_pairs[0]["lock_object"] == "" and root.waiter_pairs[0]["locktype"] == "transactionid"
    assert "waiter_wait_s" not in root.waiter_pairs[0] and "app.orders" in root.objects
    submission = prepare_submission(result, _action(result, target))
    if matches:
        assert submission.result.ok
        assert submission.judgment.actions[0].target == target and "是否仍等事务号" in submission.judgment.actions[0].text
    else:
        assert_discarded_action(submission, _action(result, target)["actions"][0]["text"])


@pytest.mark.parametrize("kind,target,text", [
    ("应用侧处理", "pid=21", "由应用侧回滚该等待会话的事务。"),
    ("应用侧处理", "charge-worker连接池", "请 charge-worker 回收连接池。"),
    ("结束会话", "pid=21", "由 DBA 断开该目标等待会话。"),
    ("复查观察", "pid=21", "复查等待会话后回滚其事务。"),
    ("复查观察", "pid=21", "回收 charge-worker 空闲事务后，复查等待链。"),
    ("复查观察", "pid=21", "复查锁阻塞链，确认等待会话 pid=21(other-app) 是否仍等事务号。"),
    ("复查观察", "sessionid=101", "复查锁阻塞链，确认等待会话 pid=101 是否仍等事务号。"),
])
def test_waiter_role_confers_no_mutation_or_extra_subject(tmp_path, kind, target, text, assert_discarded_action):
    case = _collect(tmp_path, _rows([_pair("101", "21", "100", "20")]))
    result = prepare_submission(case, _action(case, target, text, kind))
    if kind == "结束会话":
        assert not result.result.ok and any(v.rule == "gate3.action_scope" for v in result.result.violations)
    else:
        assert_discarded_action(result, text)


def test_lost_changed_compatible_or_unbound_pair_gives_no_waiter_permission(tmp_path, assert_discarded_action):
    pair = _pair("101", "21", "100", "20")
    for different in (dict(waiter_sessionid="0"), dict(holder_sessionid="500"), dict(holder_pid="30"),
                      dict(waiter_mode="AccessShareLock", holder_mode="AccessShareLock")):
        source = _rows([pair])
        source["health.long_xact"] = [dict(sessionid="100", pid="20", state="idle in transaction")]
        source["lockwait.pairs"] = [{**pair, **different}]
        case = _collect(tmp_path, source)
        root = next(r for r in case.items if r.metric == "root_waiters")
        assert not root.waiter_pairs
        assert_discarded_action(prepare_submission(case, _action(case, "pid=21")), "等待会话 pid=21")


def test_branch_self_report_cannot_supply_legacy_or_foreign_parent_roles(tmp_path, assert_discarded_action):
    case = _collect(tmp_path, _rows([_pair("101", "21", "100", "20")]))
    root = next(i for i in case.items if i.metric == "root_waiters")
    old = replace(case, items=tuple(replace(i, waiter_pairs=()) for i in case.items))
    raw = root.to_dict()
    raw["summary"] = "核对 pid=21 等待 pid=20"
    raw["objects"] = ["20", "pid=21"]
    for source in ("triage.lock_chain", "lockwait.pairs"):
        merged = ledger.merge_branch_results(old, [{"id": "B_LOCK", "status": "ok",
                                                     "evidence": [{**raw, "source": source}]}])
        assert not any(r.waiter_pairs for r in merged.items)
        outcome = prepare_submission(merged, _action(merged, "pid=21"))
        assert_discarded_action(outcome, "等待会话 pid=21")


def test_thread_pid_reused_by_an_intermediate_session_requires_the_waiter_sessionid(tmp_path, assert_discarded_action):
    pairs = [_pair("101", "21", "100", "20"), _pair("102", "21", "101", "21")]
    case = _collect(tmp_path, _rows(pairs))
    assert_discarded_action(prepare_submission(case, _action(case, "pid=21")), "等待会话 pid=21")
    assert prepare_submission(case, _action(case, "sessionid=101")).result.ok
