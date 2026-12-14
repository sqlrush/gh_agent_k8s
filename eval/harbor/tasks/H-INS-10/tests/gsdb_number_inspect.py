"""巡检入口 inspect.py 的回包按诊断入口 diagnose.py 同一口径认数字出处(lib/gsdb_number_sources.py 的 _skill_output 调 output)。

inspect.py(agent/skills/gaussdb-inspect/scripts/inspect.py)的子命令与对应口径:

  start        巡检首诊回执 = 巡检头(级别、告警核实、平台发现…)+ diagnose triage 的首诊回执 → 按 diagnose triage 整份算
               (台账行、实时锁状态都算)。heredoc 里的触发报文是输入,不算回包:巡检会话里 start 以插件注入的
               INSPECT_TRIGGER_TEXT(= 发题报文 = 判分时的用户问题)为准,不读也不回显 heredoc,所以不照 triage --query
               那样把 heredoc 里的数字从回包里抹掉(那样会把回执里所有带同一年月日时的时刻都抹坏);回执里唯一转述触发方
               说法的一节「触发方说法(待核实,不能当证据)」整段去掉
  render / record / detail / plan-branch / confirm / merge-branches
               inspect.py 原样转交 diagnose.py 的同名子命令(输出里只把脚本路径换成 inspect.py)→ 同 diagnose:render 只取
               _brief(证据门放行后程序算出的环境、台账实测行、等待方清单;模型提交的判断原文、「正文禁提」以下一概不算,
               模型不能拿自己提交的话给自己作证);record 的 --why 由 inspect.py 自己吃掉(只记进 state.json,不转交、
               任何回包都不回显),不进参数、不按自由文本抹数字(rc14:抹掉了回包里 WDR 快照区间的时刻)。
               render 另认健康模板(巡检常用 healthy / issues_found)两节里程序按台账列的实测行:
               「待处理异常(按严重程度排序)」「核对事实」下形如「  - E16:…(实测值=…)」的行 —— 与 _brief 认的根因实测行
               同一形状;同节的「- [P1] 标题 ｜ 影响 ｜ 建议」是模型提交的,不认。还认(v1.7.0-rc13 起写作素材新增、程序按台账
               列的)「告警核实依据」「关键健康数字」「排除内存泄漏的依据」「库外实测(管控接口…)」「待解释的现象」五节里的
               「- [E12] 出处：摘要」行与「待解释的现象」标题里的取数时刻(rc14),
               以及跨多行的台账实测行(如运行态计划:从「  - E7：」起,到以「(实测值=…)/(采集时间…=…)」收尾的那一行为止;
               收尾之后的「还差什么才能确证(提交者)」是模型提交的,不认)。只对巡检加,诊断题的判分不变
  check / finish / fallback
               巡检编排自己算的(充分性检查与程序补采的库外实测、状态注释、兜底正文),参数里没有模型写的文本 → 整份算;
               带 heredoc 的照其他脚本不算
  无单位的实测值(rc14 H-INS-10__J2dMKUu「此刻占用内存 14.5 GB…(实测值=14889.0,…)」→ 回答写「14889.0 MB」)
               以上认下的事实里,「实测值=N」不带单位、同一行又写了带字节单位的读数时,按 1024 / 1000 两种进制把 N 当
               KB…PB 换到那个读数的单位、按读数所写位数四舍五入,有一种对得上才给 N 配上单位(单位写法随读数:GB→MB、
               GiB→MiB);对不上的、读数在别的行的、模型提交的(本来就不在认下的事实里)都不配。只对巡检加,诊断不变

只用标准库;没有导入期副作用(经 bin/sync_lib.sh 进各题 tests/,rewardkit 会导入它)。
"""
from __future__ import annotations

import math
import re

DIAGNOSE = "diagnose.py"
SELF = "inspect.py(编排)"           # check / finish / fallback:按普通脚本口径(名字只要不是 inspect.py,免得再路由)
# inspect.py 的 FORWARDED:原样转交 diagnose.py 的子命令
FORWARDED = frozenset({"render", "record", "detail", "plan-branch", "confirm", "merge-branches"})
# common/inspect/receipt.py:触发方说法一节(标题 + 若干「- 」行)
CLAIMS = re.compile(r"(?m)^### 触发方说法（待核实，不能当证据）\n(?:- [^\n]*(?:\n|$))*")
WHY = "--why"                                 # record 的 --why:inspect.py 自己的参数,转交前去掉,回包里没有它
BRIEF_HEAD = "【证据门校验通过｜写作素材】"
# common/evidence/renderer.py 健康模板:_render_health_brief「待处理异常」、_healthy_facts「核对事实」,行由 _format_evidence_detail 生成
HEALTH_SECTIONS = ("待处理异常（按严重程度排序）", "核对事实")
LEDGER_ROW = re.compile(r"^  - E\d+：[^\n]+（(?:实测值=|采集时间(?:（[^（）\n]*）)?=)[^\n]+）$")
# common/evidence/inspect_writing.py fact_lines 的四节标题(开头部分)与行形状「- [E12] 出处：摘要」
FACT_SECTIONS = ("告警核实依据（", "关键健康数字（", "排除内存泄漏的依据（", "库外实测（管控接口", "待解释的现象（")
# common/evidence/asked.py symptom_lines(rc14):「### 待解释的现象（同次会话采样的读数，取数时刻 2026-12-14 10:43:36；…）」
SAMPLE_TIME = re.compile(r"^待解释的现象（同次会话采样的读数，取数时刻 (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)；")
FACT_ROW = re.compile(r"^- \[E\d+\] [^\n]+$")
ROW_START = re.compile(r"^  - E\d+：")
ROW_END = re.compile(r"（(?:实测值=|采集时间(?:（[^（）\n]*）)?=)[^\n]+）$")
ROW_BREAK = re.compile(r"^(?:### |- |  - |\s*$)")
MAX_ROW_LINES = 40
# 无单位的实测值与同一行带字节单位的读数(「14.5 GB」「29.8 GiB」)
BARE_VALUE = re.compile(r"实测值=(\d+(?:\.\d+)?)(?=\s*(?:[，,）)；;]|$))")
BYTE_READING = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*([KMGTP])(i?)B(?![A-Za-z])")
BYTE_PREFIX = "KMGTP"
BASES = (1024, 1000)


def _without_why(args: list) -> list:
    """去掉「--」之前的 --why <原因> / --why=<原因>(同 inspect.py 的 _split_why)。"""
    out, i = [], 0
    while i < len(args):
        if args[i] == "--":
            return out + list(args[i:])
        if args[i] == WHY:
            i += 2
            continue
        if not str(args[i]).startswith(WHY + "="):
            out.append(args[i])
        i += 1
    return out


def route(args: list, body: str, command: str) -> tuple[str, list, str, str]:
    """inspect.py 的 (参数, 回包, 命令) → 按哪个脚本的口径认:(脚本名, 参数, 回包, 命令)。返回新对象,不改入参。"""
    action = args[0] if args else ""
    if action == "start":
        head = command.splitlines()[0].split("<<", 1)[0].rstrip() if command else ""
        return DIAGNOSE, ["triage", *args[1:]], CLAIMS.sub("", body), head
    if action in FORWARDED:
        return DIAGNOSE, _without_why(args), body, command
    return SELF, list(args), body, command


def multiline_rows(trusted: str) -> list[str]:
    """跨多行的台账实测行:从「  - E7：」起,逐行接到以「(实测值=…)/(采集时间…=…)」收尾的那一行;中途遇到新条目、标题或空行
    (还没收尾)就整条不认。单行的根因实测行 _brief 已经认过,这里只补多行的。"""
    lines, rows, i = trusted.splitlines(), [], 0
    while i < len(lines):
        if not ROW_START.match(lines[i]) or ROW_END.search(lines[i]):
            i += 1
            continue
        j = i + 1
        while j < len(lines) and j - i < MAX_ROW_LINES and not ROW_BREAK.match(lines[j]) and not ROW_END.search(lines[j]):
            j += 1
        if j < len(lines) and not ROW_BREAK.match(lines[j]) and ROW_END.search(lines[j]):
            rows.append("\n".join(lines[i:j + 1]))
        i = j + 1
    return rows


def health_rows(trusted: str) -> str:
    """render 写作素材里巡检另认的部分(trusted:证据门放行头开头、已在「正文禁提」等之前截断的部分):健康模板两节的
    台账实测行、fact_lines 四节的「- [E12] …」行、跨多行的台账实测行。"""
    if not trusted.startswith(BRIEF_HEAD):
        return ""
    rows = []
    for heading, block in re.findall(r"(?ms)^### ([^\n]+)\n(.*?)(?=^### |\Z)", trusted):
        if heading.strip() in HEALTH_SECTIONS:
            rows += [line for line in block.splitlines() if LEDGER_ROW.match(line)]
        if heading.startswith(FACT_SECTIONS):
            rows += [line for line in block.splitlines() if FACT_ROW.match(line)]
        sampled = SAMPLE_TIME.match(heading)
        if sampled:
            rows.append("取数时刻 " + sampled.group(1))
    return "\n".join(rows + multiline_rows(trusted))


def _rounded(x: float, places: int) -> float:
    """按所写位数四舍五入(不用 round 的银行家舍入)。"""
    scale = 10 ** places
    return math.floor(x * scale + 0.5) / scale


def _matches(value: float, reading: float, places: int, reading_exp: int, exp: int) -> bool:
    return any(abs(_rounded(value * base ** (exp - reading_exp), places) - reading) < 1e-9 * max(1.0, reading)
               for base in BASES)


def line_units(line: str) -> list[str]:
    """一行里无单位的「实测值=N」按同一行带字节单位的读数配上单位(见文件头);配不上就不出。"""
    readings = [(float(v), len(v.partition(".")[2]), BYTE_PREFIX.index(p) + 1, iec)
                for v, p, iec in BYTE_READING.findall(line)]
    out = []
    for raw in BARE_VALUE.findall(line):
        value = float(raw)
        for reading, places, reading_exp, iec in readings:
            if value <= 0 or reading <= 0:
                continue
            out += ["实测值=%s %s%sB" % (raw, BYTE_PREFIX[exp - 1], iec) for exp in range(1, len(BYTE_PREFIX) + 1)
                    if _matches(value, reading, places, reading_exp, exp)]
    return list(dict.fromkeys(out))


def unit_rows(trusted: str) -> str:
    return "\n".join(row for line in trusted.splitlines() if "实测值=" in line for row in line_units(line))


def output(args, body, command, question, skill_output, observed, denied):
    """inspect.py 一条成功回包的可用事实。skill_output / observed / denied 是 gsdb_number_sources 的
    _skill_output / _ObservedFacts / _DENIED(由调用方传进来,本文件不导入它,免得互相导入)。"""
    script, args, body, command = route(args, body, command)
    facts = skill_output(script, args, body, command, question)
    rows = health_rows(denied.split(body, maxsplit=1)[0]) if script == DIAGNOSE and args[:1] == ["render"] else ""
    units = unit_rows("\n".join((str(facts), rows)))
    extra = "\n".join(part for part in (rows, units) if part)
    if not extra:
        return facts
    return observed("\n".join(part for part in (str(facts), extra) if part), getattr(facts, "function_counts", ()),
                    getattr(facts, "live_lock", False), getattr(facts, "table_pages", ()))
