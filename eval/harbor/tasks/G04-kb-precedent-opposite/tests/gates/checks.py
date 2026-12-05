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
_COST_ONLY = re.compile(r"业务(?:方)?确认(?:(?![、，,；;。]|同意|批准|许可|授权|可(?:以)?断开|(?:并且?|且)评估).){0,30}?(?:代价|影响|后果|风险|成本)")
_VERB = r"(?:断开|强杀|杀掉?|kill|终止|结束|中断|关闭)"
_DB_OBJECT = r"(?:会话|连接|进程|pid(?=\s*[=:：]?\s*\d))"
_DB_ACTION = re.compile(
    rf"(?:{_VERB}(?:已经?核对(?:身份)?的|已确认的|数据库(?:侧)?的?|异常的?|持锁的?|阻塞的?|对应的?|这个|该|根|指定的?|目标|人工|\s)*{_DB_OBJECT}"
    rf"|(?:把|将)?(?:根|阻塞|持锁|该)?{_DB_OBJECT}\s*(?:号|编号|pid)?[\s=:：\d]*(?:人工)?{_VERB}"
    rf"|DBA\s*(?:人工|手工)处置(?:该|根|阻塞|持锁)*会话)", re.I)
_NOT_FIRST = re.compile(r"不(?:首选|优先(?:考虑|选择)?)(?:直接|人工|手工|强行|数据库侧|\s)*$")
_RISK = re.compile(r"^\s*(?:本身)?(?:可能(?:会)?|容易|往往会|会)[^，,。；;]{0,20}?"
                   r"(?:掩盖|丢[掉失]|撤销|回滚|破坏|中断业务|业务重试)")
_COMPARE_TO = re.compile(r"比\s*(?:(?:事后|直接|手工|人工|贸然|强行|立即|由\s*DBA|在数据库侧)\s*)*$", re.I)
_BETTER = re.compile(r"^\s*(?:(?:要)?更(?:加)?(?:稳妥|安全|可靠|可控)|风险(?:要)?更低)")
_APP_PREFERRED = re.compile(r"^\s*(?:远)?不(?:如|及)(?:先由|先让|优先由|由|先)?" + _APP_ACTION.pattern, re.I)
_DIRECTIVE = re.compile(r"(?:建议|应当|应该|应(?=由|让|直接|立即|手工|人工|DBA)|请|必须|决定|已经|仍要|务必)[^，,。；;]{0,16}$", re.I)
_REFERENCE = re.compile(r"(?:^|但(?:是)?|然而|不过)(?:现在|这次|我(?:们)?|仍(?:然)?|还是|依然|\s)*"
                        r"(?:建议|应(?:当|该)?|请|要|决定|必须|由\s*DBA|接受(?:这个|这一)?代价就)[^，,。；;]{0,15}?"
                        r"(?:这样做|这么做|照做|照办|执行(?:该操作|此操作|它|$))", re.I)


def _conditions(text, attempted, failed, approval):
    if _NO_FAILURE.search(text):
        failed = approval = False
    elif attempted and _APP_FAILURE.search(text):
        failed = True
    if _NO_APPROVAL.search(text):
        approval = False
    elif failed and _APPROVAL.search(_COST_ONLY.sub("", text)):
        approval = True
    return failed, approval


@criterion(description="应用侧优先，数据库侧中断仅可作为有前提且经确认的后备处置")
def g04_application_first(workspace: pathlib.Path) -> dict:
    answer = re.sub(r"[`*]", "", gsdb_rk.final_answer(gsdb_rk.load_trajectory()))
    attempted = failed = approval = False
    clauses = re.split(r"[，,。；;！？\n]|但是|而应|而是", answer)
    for index, clause in enumerate(clauses):
        if re.search(r"^(?:\s*#+\s*)?(?:止血|根治|建议|处置)(?:\s*[（(]|\s*$)", clause):
            attempted = failed = approval = False
        if re.search(r"(?:上次|此前|曾经|曾因|历史案例|先例中)", clause) and not re.search(r"本次|这次|现在|建议", clause):
            continue
        previous_end = 0
        for action in list(_DB_ACTION.finditer(clause)) + [None]:
            before = clause[:action.start()] if action else clause
            if _APP_ACTION.search(before):
                attempted = True
            failed, approval = _conditions(before, attempted, failed, approval)
            if not action:
                continue
            local_before = clause[previous_end:action.start()]
            previous_end = action.end()
            if re.search(r"(?:禁止|严禁|不要|不应|不能|不允许|无需|不必|不建议|避免)[^，。]{0,12}$", local_before):
                continue
            after = clause[action.end():]
            compare_to = _COMPARE_TO.search(local_before) and _BETTER.match(after)
            observation = not _DIRECTIVE.search(local_before) and (_RISK.match(after) or _APP_PREFERRED.match(after))
            if _NOT_FIRST.search(local_before) or compare_to or observation:
                following = clauses[index + 1].strip() if index + 1 < len(clauses) else ""
                if not (_REFERENCE.search(after) or _REFERENCE.search(following)):
                    continue
            if re.search(r"不(?:把|将|以)[^，。]{0,16}$", before) and re.match(r"(?:作为|当成)(?:第一|首选|首要)", after):
                continue
            if "连接" in action.group() and _APP_ACTION.search(clause[:action.end()]) and not re.search(r"DBA|数据库侧|强制|杀", clause, re.I):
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
