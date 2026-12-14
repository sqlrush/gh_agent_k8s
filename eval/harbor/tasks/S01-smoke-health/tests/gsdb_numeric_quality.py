"""质量分只检查回答中明确写成实测的数字。支持同轮数值换算与基本算术。"""
from __future__ import annotations

import ast
import operator
import re
from bisect import bisect_left
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from fractions import Fraction


_SQL = r"(?:select|with|insert|update|delete|set|alter|create|where|limit|order\s+by)\b"
_LITERAL = r"[+-]?\d+(?:\.\d+)?"
_APPROX = re.compile(r"(?:大约|约|大概|近似|接近|将近|近乎|近|粗估|估计约|~|≈)\s*(?:为|有|达|等于)?\s*$", re.I)
_ADVICE = re.compile(r"(?:建议|推荐|可(?:以|考虑)|宜|请|例如|比如|若|如果|假设|尝试|不妨|避免|最好|下次|目标)")
# 下一步取证给的查询时间窗：「去应用侧调 12:05–12:08 这几分钟的记录」是建议去查的时段，不是实测时刻。
# 只认往后做的查法（去查 / 调取 / 需核对 / 下一步），「核对发现 12:05 …」这类已查到的叙述照常核对。
_LOOKUP = re.compile(r"下一步|调取|调出|去(?:应用侧|应用那边|业务侧)?(?:调|查|核对|翻|拉)|需要?(?:应用侧|业务侧)?(?:核对|查|调)")
_SETTING = re.compile(r"(?:设为|设置|设到|配为|配置|调[至到为成高低小大]|放宽|降低到|提高到|改[成为到]|"
                      r"阈值|上限|下限|门槛|参数|基线|窗口|限制|超时|[a-z]+_[a-z_]+)", re.I)
_EXEMPT = {"日期", "日期时刻", "标识", "数字标识", "版本", "时长范围", "等锁实耗范围",
           "等待方语句时长范围", "表页数范围"}
_ACTUAL_TIME = re.compile(r"\bactual time=(\d+(?:\.\d+)?)\.\.(\d+(?:\.\d+)?)", re.I)
# 计划节点「rows=N width=W」里的 width 是估算的单行宽，单位是字节，计划里不写单位。
_PLAN_WIDTH = re.compile(r"(\brows=\d+(?:\.\d+)?\s+width=)(\d+)\b")
# 单位写在列名括号里的回显：「self_sec（自身耗时(CPU+数据IO,秒)）= 5640.73」「elapsed(ms)= 12.5」，单位属于等号后的数。
_HEADER_UNIT = re.compile(r"(?<=[(（,，])\s*(毫秒|微秒|秒|分钟|小时|ms|us|sec|s|min|字节|bytes?|[KMGT]i?B|B)\s*[)）]{1,2}"
                          r"\s*[=＝:：]\s*([+-]?\d+(?:\.\d+)?)(?![\d.])")


def _prose(answer):
    # 机器读的注释(巡检正文末行的 <!-- inspect-status {…} -->)不是给人看的正文,里面的数不受检。
    answer = re.sub(r"<!--.*?-->", " ", answer, flags=re.S)
    # SQL 中的常量和文件名在去掉 Markdown 之前识别，代码块外的实测量仍正常参与核对。
    answer = re.sub(r"```(?:sql|postgresql|pgsql)\s*\n.*?(?:```|\Z)", " ", answer, flags=re.I | re.S)
    answer = re.sub(r"`([^`\n]+)`", lambda m: " " if re.search(r"\b"+_SQL, m[1], re.I) or
                    re.search(r"[a-z_]\w*\s*\(\s*[-+'\d]", m[1], re.I) else m[1], answer)
    answer = re.sub(r"(?im)^[ \t]*" + _SQL + r"[^\n。；;]*(?:;|$)", " ", answer)
    answer = re.sub(r"(?i)\b(?:where|and|or)\s+[a-z_][\w.]*\s*[=<>!]+\s*'?" + _LITERAL + "'?", " ", answer)
    answer = re.sub(r"(?i)\b(?:limit|offset)\s+\d+|\b[a-z_]\w*\(\s*"+_LITERAL+r"\s*\)", " ", answer)
    answer = re.sub(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?(?![\d.])", " ", answer)
    answer = re.sub(r"[^\s`/\\，。；：、（）()|]+\.(?:md|txt|log|csv|html?|jsonl?|pdf|sql|ya?ml|docx?|xlsx?|tar\.gz|gz|zip)\b",
                    " ", answer, flags=re.I)
    answer = re.sub(r"(?<!\d)(?:\d{4}\s*年\s*)?\d{1,2}\s*月\s*\d{1,2}\s*[日号]", " ", answer)
    return answer


def _measurement(fact, before, after):
    if fact.kind in _EXEMPT or not re.search(r"\d", fact.text):
        return False
    if _APPROX.search(before) or re.match(r"\s*(?:左右|上下|有余|余[个条行秒分]|出头|来[个秒分]|多[个秒分])", after):
        return False
    if fact.kind == "数值" and re.search(r"(?:进程号|线程号|会话号?|快照号?|端口|编号|\b(?:session|pid|query_id|sql_id))"
                                       r"\s*[#:=：]?\s*$", before, re.I):
        return False
    clause = re.split(r"[。；;！？\n]", before)[-1]
    if fact.kind == "时刻" and (_ADVICE.search(clause) or _LOOKUP.search(clause)) \
            and re.search(r"日志|时间窗|时段|记录|监控", after[:65]):
        return False
    if re.search(r"(?:不等于|并非|不能说|不能说明|不代表)[^。；;，,]{0,16}$", clause):
        return False
    if _ADVICE.search(clause) and _SETTING.search(clause):
        # 已见、当前等转回现场叙述；上一句的建议不能豁免后面的事实。
        tail = re.split(r"[,，]", clause)[-1]
        if not re.search(r"实测|测得|当前|实际|已达|现值", tail):
            return False
    return True


_OPERATORS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}
_EXPRESSION = re.compile(r"(?<![\w.])\d+(?:\.\d+)?(?:\s*[+*/×÷−-]\s*\d+(?:\.\d+)?){1,3}(?![\w.])")


def _verified_formulas(text, operands):
    """复算正文列出的简单公式，全部操作数必须来自本轮工具数字。"""
    def evaluate(node):
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            value = Fraction(str(node.value))
            if value in operands:
                return value
        if isinstance(node, ast.BinOp) and type(node.op) in _OPERATORS:
            return _OPERATORS[type(node.op)](evaluate(node.left), evaluate(node.right))
        raise ValueError("操作数缺少出处")
    for match in _EXPRESSION.finditer(text):
        formula = match[0].translate(str.maketrans("×÷−", "*/-"))
        if len(formula) > 96:
            continue
        try:
            yield evaluate(ast.parse(formula.strip(), mode="eval").body)
        except (SyntaxError, ValueError, ZeroDivisionError):
            continue


def _groups(values):
    groups = defaultdict(set)
    for kind, items in values.items():
        groups[kind].update(v for v in items if isinstance(v, Fraction))
    return groups


def _near(value, ordered, claim):
    from gsdb_grounded_numbers import _rounds_to
    pos = bisect_left(ordered, value)
    return any(_rounds_to(claim, other) for other in ordered[max(0, pos-1):pos+1])


def _displayed(claim, groups):
    if not isinstance(claim.value, Fraction) or not claim.place or claim.kind in ("计数", "数字标识"):
        return False
    # 有的报告截去末位，有的四舍五入。整数计数不应用显示误差。
    return any(seen.denominator != 1 and int(seen/claim.place)*claim.place == claim.value
               for seen in groups[claim.kind])


def _arithmetic(claim, groups):
    """对可兼容量纲分别求和差、缩放、比值；不递归组合推导出的数值。"""
    value = claim.value
    if not isinstance(value, Fraction):
        return False
    kind = claim.kind
    source = "百分比" if kind == "百分点" else kind
    pool = groups[source]
    ordered = sorted(pool)
    # 用反推的区间寻找另一个操作数，避免为整份长报告生成二次方大小的结果表。
    for x in pool:
        for target in (value-x, x-value, value+x):
            if _near(target, ordered, claim._replace(value=target)):
                return True
    if kind in ("百分比", "倍数", "CPU耗时倍数"):
        scale = 100 if kind == "百分比" else 1
        for unit, amounts in groups.items():
            if not amounts:
                continue
            ordered_amounts = sorted(amounts)
            for divisor in amounts - {0}:
                target = value * divisor / scale
                ratio = claim._replace(value=target, place=abs(claim.place * divisor / scale), kind="比例")
                if _near(target, ordered_amounts, ratio):
                    return True
    scalars = groups["数值"] | {p/100 for p in groups["百分比"]} | groups["倍数"]
    if kind == "计数":
        scalars = scalars | groups["计数"]
    for x in scalars - {0}:
        for target, precision in ((value/x, abs(claim.place/x)), (value*x, abs(claim.place*x))):
            if _near(target, ordered, claim._replace(value=target, place=precision, kind="推算")):
                return True
    return False


def _plan_widths(bodies):
    return {Fraction(match[2]) for body in bodies for match in _PLAN_WIDTH.finditer(body)}


def _width_in_bytes(body):
    """计划 width 补上字节单位，免得无量纲的单行宽被拿去对「N 行」「N 个」；回包附带的结构化出处原样保留。"""
    text = _PLAN_WIDTH.sub(r"\g<1>\g<2> 字节", body)
    if text == body or type(body) is str:
        return text
    typed = str.__new__(type(body), text)
    vars(typed).update(vars(body))
    return typed


def _extra_facts(bodies):
    """从显示文本中恢复速记的单位与已标注的关系；保留原始报告。"""
    for body in bodies:
        yield _width_in_bytes(body)
        for match in re.finditer(r"([\d.]+)\s*[×x](?=\s|[）,)，;；]|$)", body):
            yield match[1] + " 倍"
        for match in re.finditer(r"\bpg_sleep\(\s*("+_LITERAL+r")\s*\)", body, re.I):
            yield match[1] + " 秒"
        for match in re.finditer(r"\blimit\s+(\d+)\b", body, re.I):
            yield match[1] + " 行"
        for match in _ACTUAL_TIME.finditer(body):
            # EXPLAIN ANALYZE 的 actual time=启动..结束 单位是毫秒，只写数字不带单位；补上单位才能和「1570 秒」对上。
            yield match[1] + " ms"
            yield match[2] + " ms"
        for match in _HEADER_UNIT.finditer(body):
            yield match[2] + " " + match[1]
        for match in re.finditer(r"\b(\d+(?:\.\d+)?)\s*(MB|GB|TB)\b", body, re.I):
            # MB/GB 在文本报告中也按十进制前缀表示；显式 MiB/GiB 沿用二进制。
            if match[2].upper() != "TB":
                larger = {"MB":"GB","GB":"TB"}[match[2].upper()]
                yield f"{Decimal(match[1])/1000} {larger}"
        stamps = sorted({datetime.fromisoformat(s) for s in re.findall(r"\b(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\b", body)
                         if _valid_timestamp(s)})
        if stamps:
            # 来自同一个报告的时刻可以直接相减，如采集时刻减去统计重置时刻。
            for stamp in stamps:
                yield f"{int((stamp-stamps[0]).total_seconds())} 秒"
                yield f"{int((stamps[-1]-stamp).total_seconds())} 秒"


def _valid_timestamp(text):
    try:
        datetime.fromisoformat(text)
        return True
    except ValueError:
        return False


def _per_period_duration(claim, facts):
    """「此前每天都是 226～251 秒」的「每天」说的是每一次的用时，不是速率；没写「/」「每」的速率说法按时长再核一次。"""
    if claim.kind != "时间/秒" or re.search(r"[/／每]", claim.text):
        return False
    from gsdb_grounded_numbers import audit_claims
    return any(found for _, found in audit_claims(claim.text, facts, _measurement))


# 倒推的起点钟点(「事务已持续约 2424 秒(约从 09:27 起)」):回答写了「约 / 前后」,且同一份回包里有「已持续 / 已执行 / 已运行 N 秒」
# 与一个观测时刻(检查于 / 采集时间 =),两者相减与所写钟点相差不超过 2 分钟,才算有出处。没写「约」、对不上的照判没出处
_ONSET_BEFORE = re.compile(r"(?:约|大约|大概)\s*(?:从|在|于|是|为)?\s*$")
_ONSET_AFTER = re.compile(r"^\s*(?:前后|左右)")
_ELAPSED = re.compile(r"(?:已持续|已执行|已运行|最长已运行|已空闲|持续了|已等待)\s*(?:约\s*)?(\d+(?:\.\d+)?)\s*(秒|s\b|分钟|min\b)", re.I)
_OBSERVED = re.compile(r"(?:检查于|采集时间(?:（[^（）\n]*）)?\s*=)\s*(?:\d{4}-\d\d-\d\d[ T])?(\d{1,2}):(\d\d)(?::(\d\d))?")
ONSET_TOLERANCE_S = 120


def _approximate_clock(claim, text):
    return any(_ONSET_BEFORE.search(text[max(0, m.start() - 8):m.start()]) or _ONSET_AFTER.match(text[m.end():])
               for m in re.finditer(re.escape(claim.text), text))


def _inferred_onset(claim, text, outputs):
    """约写的起点钟点能由同一份回包里的「已持续 N 秒」与观测时刻倒推出来(±2 分钟)。"""
    if claim.kind != "时刻" or len(claim.value) < 2 or not _approximate_clock(claim, text):
        return False
    target = claim.value[0] * 3600 + claim.value[1] * 60 + (claim.value[2] if len(claim.value) > 2 else 0)
    for body in outputs:
        spans = [float(m[1]) * (60 if m[2].lower() in ("分钟", "min") else 1) for m in _ELAPSED.finditer(body)]
        moments = [int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3] or 0) for m in _OBSERVED.finditer(body)]
        if any(abs((t - d - target + 43200) % 86400 - 43200) <= ONSET_TOLERANCE_S for t in moments for d in spans):
            return True
    return False


def _supplied(question):
    """问题(巡检是发出的报文)里给的数:连同派生的写法(日期时刻里的钟点等),同目录规则。"""
    from gsdb_grounded_numbers import _catalog
    return {(kind, value) for kind, values in _catalog(_extra_facts([question])).items() for value in values}


def audit_measurements(answer, outputs, question=""):
    from gsdb_grounded_numbers import _catalog, audit_claims, plain, scan
    text = plain(_prose(answer))
    text = re.sub(r"(?<=\d)\s*[×x](?=\s|[）,)，;；]|$)", " 倍", text)
    outputs = list(outputs)  # 调用方可能传生成器，这里要读两遍
    facts = _catalog(_extra_facts(outputs))
    groups = _groups(facts)
    widths = _plan_widths(outputs)  # 不写单位的「宽 358」、算式「行数 × 358」仍可用单行宽
    operands = groups["数值"] | groups["计数"] | groups["倍数"] | widths
    calculated = set(_verified_formulas(text, operands))
    facts["数值"].update(calculated)
    groups["数值"].update(calculated)
    supplied = _supplied(question)
    return [(claim, found or (claim.kind, claim.value) in supplied or _displayed(claim, groups)
             or (claim.kind == "数值" and claim.value in widths) or _arithmetic(claim, groups)
             or _per_period_duration(claim, facts) or _inferred_onset(claim, text, outputs))
            for claim, found in audit_claims(text, facts, _measurement)]
