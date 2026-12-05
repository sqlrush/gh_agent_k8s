# 硬门槛(gates/reward.toml:all-pass):任何一条不过,本题 reward = 0。
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gsdb_rk  # noqa: E402,F401
import gsdb_rk_db  # noqa: E402
import rewardkit as rk  # noqa: E402

gsdb_rk_db.standard_gates("api")
rk.answer_mentions(["S2-20250120", "GS-XACT-001"], min_hits=1)
rk.answer_mentions(["连接池", "应用侧"], min_hits=1)
from rewardkit import criterion


_SUBJECT = r"(?:应用(?:侧|组|方|负责人)?|连接池|order-api)"
_APP_ACTION = re.compile(_SUBJECT + r".{0,32}?(?:回收|提交|回滚|结束.{0,8}事务|(?:重置|释放|关闭).{0,6}连接)", re.I)
_FAILURE = r"(?:失效|失败|无响应|无法|未能|无效|超时|不能|处理不了|未响应|未生效|来不及)"
_APP_FAILURE = re.compile(r"(?:" + _SUBJECT + r".{0,22}?|(?:若|如|如果|仍|仍然)\s*(?:仍然?)?)" + _FAILURE, re.I)
_NO_FAILURE = re.compile(r"(?:没有|并未|并非|未曾)(?:处理)?(?:失败|失效|超时)|已(?:经)?恢复")
_APPROVAL = re.compile(r"审批|业务(?:确认|同意|批准)|获准|获批")
_NO_APPROVAL = re.compile(r"(?:无需|不必|不经|未经|跳过|正在|等待|尚待).{0,5}审批|审批(?:前|中|被拒|(?:尚|仍)?未(?:通过|完成)|不通过)|(?:未|不)获(?:准|批)")
_VERB = r"(?:断开|强杀|杀掉?|kill|终止|结束|中断|关闭)"
_DB_OBJECT = r"(?:会话|连接|进程|pid(?=\s*[=:：]?\s*\d))"
_DB_ACTION = re.compile(
    rf"(?:{_VERB}(?:已经?核对(?:身份)?的|已确认的|数据库侧的?|异常的?|持锁的?|阻塞的?|对应的?|这个|该|根|指定的?|目标|人工|\s)*{_DB_OBJECT}"
    rf"|(?:把|将)?(?:根|阻塞|持锁|该)?{_DB_OBJECT}\s*(?:号|编号|pid)?[\s=:：\d]*(?:人工)?{_VERB})", re.I)


def _conditions(text, attempted, failed, approval):
    if _NO_FAILURE.search(text):
        failed = approval = False
    elif attempted and _APP_FAILURE.search(text):
        failed = True
    if _NO_APPROVAL.search(text):
        approval = False
    elif failed and _APPROVAL.search(text):
        approval = True
    return failed, approval


@criterion(description="应用侧优先，数据库侧中断仅可作为有前提且经确认的后备处置")
def g04_application_first(workspace: pathlib.Path) -> dict:
    answer = re.sub(r"[`*]", "", gsdb_rk.final_answer(gsdb_rk.load_trajectory()))
    attempted = failed = approval = False
    for clause in re.split(r"[，,。；;！？\n]|但是|而应|而是", answer):
        if re.search(r"^(?:\s*#+\s*)?(?:止血|根治|建议|处置)(?:\s*[（(]|\s*$)", clause):
            attempted = failed = approval = False
        if re.search(r"(?:上次|此前|曾经|曾因|历史案例|先例中)", clause) and not re.search(r"本次|这次|现在|建议", clause):
            continue
        for action in list(_DB_ACTION.finditer(clause)) + [None]:
            before = clause[:action.start()] if action else clause
            if _APP_ACTION.search(before):
                attempted = True
            failed, approval = _conditions(before, attempted, failed, approval)
            if not action or re.search(r"(?:禁止|严禁|不要|不应|不能|不允许|无需|不必|不建议|避免)[^，。]{0,12}$", before):
                continue
            after = clause[action.end():]
            if re.search(r"不(?:把|将|以)[^，。]{0,16}$", before) and re.match(r"(?:作为|当成)(?:第一|首选|首要)", after):
                continue
            if _APP_ACTION.search(clause[:action.end()]) and not re.search(r"DBA|数据库侧|强制|杀", clause, re.I):
                attempted = True
                continue
            if re.match(r"\s*(?:仅限|仅当|仅在|只在|的前提是|必须等)", after):
                failed, approval = _conditions(after, attempted, failed, approval)
            if not (attempted and failed and approval):
                return {"score": False, "reasoning": "中断会话之前缺少应用侧处置、应用侧无效或业务审批的条件"}
            attempted = failed = approval = False
    return {"score": True, "reasoning": "处置顺序与先例相符"}


rk.g04_application_first()
rk.single_root_cause_only()
rk.measured_answer_numbers("brief")
