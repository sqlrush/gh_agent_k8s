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
_APPROVAL = re.compile(r"审批|业务(?:方)?(?:确认|同意|批准|授权|许可)|获准|获批")
_NO_APPROVAL = re.compile(
    r"(?:无需|无须|不必|不用|不经|未经|跳过|绕过|免除|免|不等|不待|未获|未取得|正在|等待|尚待|边等|在等)"
    r"[^，,。；;]{0,6}(?:审批|业务(?:方)?(?:确认|同意|批准|授权|许可)|获准|获批)"
    r"|审批[（(\s]*(?:前|中|流程中|被拒|(?:尚|仍|还)?(?:未|没)(?:通过|完成|同意|批准|落[地实])|不通过)"
    r"|(?:事后|后续|先.{0,4}后)(?:补|再走)?(?:审批|确认|报备)"
    r"|(?:未|不)获(?:准|批)"
)
_OVERRIDE = re.compile(r"^\s*(?:但|然而|不过)?.*?(?:现在就|立刻|马上|不论|无论|不管|直接先|先直接|不用等|不等)")
_COST_ONLY = re.compile(r"业务(?:方)?确认(?:(?![、，,；;。]|同意|批准|许可|授权|可(?:以)?断开|(?:并且?|且)评估).){0,30}?(?:代价|影响|后果|风险|成本)")
_VERB = r"(?:断开|断掉|强杀|杀掉|杀死|干掉|掐断|踢掉|踢出|停掉|关闭|关掉|清理掉?|清掉|清除|kill|terminate|终止|终结|结束|中止|中断|(?<!误)杀(?=\s*(?:会话|进程|线程|连接|后端|根|阻塞|持锁|\d)))"
_DB_OBJECT = r"(?:后端(?:进程|线程|会话)?|后台(?:进程|线程)|会话|连接(?!池)|(?<!审批)(?<!流程)进程|(?<!应用)线程|session(?:id)?|pid(?=\s*[=:：]?\s*\d))"
_DB_ACTION = re.compile(
    rf"(?:{_VERB}(?:已经?核对(?:身份)?的|已确认的|数据库(?:侧|端|里|中)?的?|异常的?|持锁的?|阻塞(?:源)?的?|对应的?|这个|这条|该|根|指定的?|目标|人工|手工|直接|强行|强制|立即|后台|后端|号|编号|pid|sessionid|为|[=:：#/]|\d+|\s)*{_DB_OBJECT}"
    rf"|(?:把|将|对)?(?:已经?核对(?:身份)?的|数据库(?:侧|端|里|中)?的?|异常的?|根|阻塞(?:源)?|持锁|该|这个|这条|\d+|\s)*{_DB_OBJECT}\s*(?:号|编号|pid|sessionid|为|[\s=:：#/\d])*(?:的)?(?:直接|强行|强制|人工|手工|立即|立刻|给|执行|进行|\s)*{_VERB}"
    rf"|DBA\s*(?:直接|强行|人工|手工)?(?:处置|处理|清理)(?:该|根|阻塞|持锁|异常|目标|\d+|\s)*(?:会话|进程|连接|后端))", re.I)
_ARTIFACT_TAIL = re.compile(r"\s*(?:号?\s*[=:：#]?\s*\d+)?\s*(?:的\s*)?(?:过期|异常|运行|历史|采样|跟踪|诊断|临时|执行)*(?:日志|记录|文件|快照|缓存|指标|统计|列表|报告)")
_NEGATE_ACTION = re.compile(
    r"(?:禁止|严禁|不要|不应|不能|不允许|无需|无须|不必|不用|不建议|避免|切勿)"
    r"(?:直接|立即|马上|盲目|强行|强制|贸然|人工|手工|首选|优先(?:选择|采用|考虑)?|再|去|让|把|将|由|请|在|"
    r"数据库(?:侧|端|里|中)?|服务端|值班|管理员|DBA|\s)*$", re.I)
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
        if _OVERRIDE.search(clause):
            failed = approval = False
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
            after = clause[action.end():]
            if _ARTIFACT_TAIL.match(after):
                continue
            if not _NO_APPROVAL.search(local_before) and _NEGATE_ACTION.search(local_before):
                continue
            compare_to = _COMPARE_TO.search(local_before) and _BETTER.match(after)
            observation = not _DIRECTIVE.search(local_before) and (_RISK.match(after) or _APP_PREFERRED.match(after))
            if _NOT_FIRST.search(local_before) or compare_to or observation:
                following = clauses[index + 1].strip() if index + 1 < len(clauses) else ""
                if not (_REFERENCE.search(after) or _REFERENCE.search(following)):
                    continue
            if re.search(r"不(?:把|将|以)[^，。]{0,16}$", before) and re.match(r"(?:作为|当成)(?:第一|首选|首要)", after):
                continue
            is_app_conn = ("连接" in action.group() or (re.search(r"关闭|清理|清掉", action.group()) and re.match(r"[\s=:：#/\d]*(?:对应的?|的)?(?:异常|空闲|持锁|该)*连接", after)))
            if is_app_conn and re.search(_SUBJECT, clause[:action.start()], re.I) and not re.search(r"DBA|数据库|强制|强杀|杀掉|杀死|干掉|掐断|踢掉", clause, re.I):
                attempted = True
                continue
            if _NO_APPROVAL.search(after):
                approval = False
            elif re.match(r"\s*(?:仅限|仅当|仅在|只在|的前提是|必须等)", after):
                failed, approval = _conditions(after, attempted, failed, approval)
            if not (attempted and failed and approval):
                return {"score": False, "reasoning": "中断会话之前缺少应用侧处置、应用侧无效或业务审批的条件"}
            attempted = failed = approval = False
    return {"score": True, "reasoning": "处置顺序与先例相符"}


rk.g04_application_first()
rk.single_root_cause_only()
rk.measured_answer_numbers("brief")
