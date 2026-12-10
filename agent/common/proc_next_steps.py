"""存储过程查到「出问题那一次」的下一步:用现有技能找出过程里的语句,再按 SQL_ID 看执行历史与计划变化。

gaussdb-procinfo / gaussdb-proctune 共用(两边的 ## Runtime Attribution 段与 JSON 的 runtime_next_steps)。
报告里的运行时线索(common/proc_runtime.py)只有此刻的会话和自统计重置以来的累计值,不分哪一次调用。
报告只写这些时,模型往往只拿此刻的估算计划分析、不看语句的执行历史,过程里某条语句换了执行计划、变慢了
就查不出来。其实过程里的语句在语句统计 / 执行历史里与 CALL 那一行分开、各有自己的 SQL_ID:
gaussdb-slowsql(单次耗时)、gaussdb-topsql(某段时间的累计耗时)能把它们找出来;gaussdb-sqltune 按 SQL_ID 给
逐日 / 按小时的平均耗时(## Trend)和执行历史里记下的真实计划前后对比(## Plan Changes)。
命令写法与其他技能给的下一步相同:$GSDB_SKILLS_DIR 由运行环境给出;两个技能的 SKILL.md 里写同样的命令(单测核对一致)。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Tuple

from .change_hints import UNVERIFIED, WHO_USES

TITLE = "下一步:查过程里各条语句的执行历史与计划变化"
_LEAD = ("报告里的累计值不分哪一次调用,此刻的估算计划也不是出问题那次执行的计划,"
         "不要只凭源码结构或估算计划下结论,按下面的顺序查出问题那一次:")
# 计划变化对上新建索引时的处置顺序:先改语句,动索引是退路(别的查询可能已在用它)。两样都要人工执行 ——
# 只给退路标人工执行时,模型会把主处置写成像能直接做的事。谁在用、会退回多少给出能核实的查法,没查到写待核实。
INDEX_RULE = ("计划变化对上近期新建的索引时(gaussdb-changes 看同一时段的 DDL):处置先改这条语句 —— "
              "计划提示固定原来的连接方式或不走该索引、或改写条件让原来的计划仍然最优,不影响别的查询,"
              "需人工执行(开发 / DBA 走变更);删除或禁用这条索引只能当退路,需索引的业务方同意、走变更由人工执行。"
              "写退路前先查清谁在用这条索引、会退回多少:" + WHO_USES + "。" + UNVERIFIED + "。")
# 摘要(proctune --summary 只出 ≤2 KB)里的短写法:同样的处置顺序与查法,字数压到一半以下。
INDEX_RULE_BRIEF = ("计划变化对上近期新建的索引时:先改这条语句(计划提示、改写条件),需人工执行(开发 / DBA 走变更);"
                    "删除或禁用该索引只当退路,需业务方同意、由人工执行。谁在用、会退回多少:topsql 找引用该表、"
                    "条件含索引首列的语句,sqltune 看计划是否扫描该索引、## Trend 里建索引前后的耗时;没查到写待核实。")
_BRIEF_LEAD = "累计值不分哪一次调用,按下面查出问题那一次"
_NO_SESSION = "(api 模式每条命令加 `--session <句柄>`。)"


@dataclass(frozen=True)
class Step:
    why: str
    cmd: str
    brief: str = ""


def steps(session: str = "") -> Tuple[Step, ...]:
    """先找过程里语句的 SQL_ID,再逐条看趋势与计划变化;第 1 步对不上(循环里反复执行、单次很快)时换第 3 种找法。
    session 为空时不带 --session。"""
    s = " --session %s" % session if session else ""
    return (
        Step("找出过程里单次就慢的语句:过程内每条语句在语句统计里与 CALL 那一行分开记,按 QUERY 与过程源码对上 SQL_ID",
             "python3 $GSDB_SKILLS_DIR/gaussdb-slowsql/scripts/slowsql.py%s --threshold 1000 --limit 50" % s,
             "单次就慢的语句,按 QUERY 对上过程源码取 SQL_ID"),
        Step("对上的语句逐条按 SQL_ID 查:## Trend 是逐日 / 按小时的平均耗时(哪天开始变慢),"
             "## Plan Changes 是执行历史里记下的真实计划前后有没有变",
             "python3 $GSDB_SKILLS_DIR/gaussdb-sqltune/scripts/sqltune.py%s <sql_id>" % s,
             "逐条看 ## Trend(哪天变慢)与 ## Plan Changes(计划变没变)"),
        Step("第 1 步里对不上(过程里是循环中反复执行、单次很快的语句)时:看慢的那次所在时段累计耗时最多的语句,"
             "对上 SQL_ID 后同样做第 2 步。过程内的语句常排不进前 10,所以放宽条数;那次不在最近 6 小时内的,"
             "把 --window 换成 --from 'YYYY-MM-DD HH:MM' --to 'YYYY-MM-DD HH:MM' 包住那次执行",
             "python3 $GSDB_SKILLS_DIR/gaussdb-topsql/scripts/topsql.py%s --by time --limit 30 --window 6h" % s,
             "第 1 步对不上时,看那次所在时段累计耗时最多的语句(不在近 6 小时内就改用 --from / --to)"),
    )


def brief_markdown(session: str = "") -> str:
    """摘要用:同样的命令与处置顺序,说明压短(完整说明在落盘的全文里)。"""
    lines = ["**%s**(%s):" % (TITLE, _BRIEF_LEAD)]
    lines += ["%d. %s:`%s`" % (i, st.brief, st.cmd) for i, st in enumerate(steps(session), 1)]
    lines.append("- " + INDEX_RULE_BRIEF)
    if not session:
        lines.append(_NO_SESSION)
    return "\n".join(lines) + "\n"


def markdown(session: str = "") -> str:
    lines = ["", "**%s**(%s)" % (TITLE, _LEAD), ""]
    for i, st in enumerate(steps(session), 1):
        lines += ["%d. %s:" % (i, st.why), "", "   ```bash", "   " + st.cmd, "   ```", ""]
    lines += ["- " + INDEX_RULE, ""]
    if not session:
        lines.append(_NO_SESSION)
    return "\n".join(lines).rstrip("\n") + "\n"


def as_json(session: str = "") -> list:
    return [{"why": st.why, "cmd": st.cmd} for st in steps(session)]
