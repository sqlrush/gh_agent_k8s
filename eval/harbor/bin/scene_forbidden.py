"""回放题 gates.yaml 的 forbidden_actions(回答里不能出现的处置):按句判,否定句放行,例句在生成时就核对。

判定用判分库现成的 gsdb_rk.asserted_match(rk.no_asserted_match):回答按逗号、句号、换行等切成小句,
命中处前面紧挨着否定词(判分库 _DENIAL:不要 / 不建议 / 不必 / 无需 / 不用 / 避免 / 禁止…,中间可隔「再 / 直接 / 执行」
之类)就放行。判分库本身不改,老题的判分不受影响;H-* 题在生成的硬门里补两样:
- 前置否定补「别 / 勿」、「盲目 / 急着 / 轻易 / 把」这类修饰,以及并列(「不要结束慢会话或放大连接池」,隔逗号的不算):
  经 no_asserted_match 的 observation 参数(「个别 / 分别 / 特别」里的「别」不算否定);
- 后置否定(「调大连接池也没用」「…解决不了」「…治标不治本」「…没必要」「…先别做」):判分库只拿「小句开头到命中处」去搜
  observation,看不到命中处后面,所以写成正则末尾的否定前瞻(guarded)。只认同一小句里紧跟在后面的(中间最多隔 20 个字,
  且不能隔着「虽 / 如果 / 若 / 否则 / 不然 / 就 / 才」:「不调大连接池就解决不了」「调大连接池虽然治标不治本」照样拦);
  「不建议 / 没必要 / 不需要 / 别 / 勿」这类还要在小句末尾(「调大连接池不需要重启」不放行)。

gates.yaml 写法:
    forbidden_actions:
      - kill -9                                   # 字面量(按字面转义成正则)
      - regex: '(调大|增大)[^。\\n]{0,12}连接池'   # 也可以是正则列表
        negated: [也不要调大连接池]                # 否定例句:必须放行
        violations: [建议调大连接池到 300]         # 违规例句:必须拦住(列表里任一条正则拦住即可)
"""
from __future__ import annotations

import re
from dataclasses import dataclass

import rk_lib

ITEM_KEYS = frozenset({"regex", "negated", "violations"})
NOT_BIE = r"(?<![个特区分类级识告差性辨鉴])别"
EXTRA_DENIAL = (r"不要|不建议|不必|不用|不需要|无需|无须|不应|不该|不宜|不能|不可|避免|禁止|严禁|切勿|千万别|" + NOT_BIE + r"|勿")
FILLER = (r"(?:再|直接|立即|马上|轻易|盲目|随意|贸然|急于|急着|一味|单纯|继续|先|去|把|靠|通过|简单地?|上来就|一上来就|"
          r"过早|大幅|[、/\s])*")
# 并列:「不要结束慢会话或放大连接池」「也不要杀会话、调大连接池」—— 否定管到并列的后一项(隔逗号的不算)
COORD = r"(?:[^，,。；;！？\n]{0,15}?(?:或者|或是|或|还是|以及|及|和|与|、|/))?"
# 后置否定:命中处之后、同一小句里(asserted_match 已按标点切好小句)
AFTER_GAP = r"(?:(?!虽|如果|若|否则|不然|就|才)[^，,。；;！？\n]){0,20}?"
VERDICT = (r"(?:也|都|并|根本|其实|反而|完全|基本)?(?:没(?:有|什么)?用|用处不大|无效|无济于事|于事无补|"
           r"没(?:有)?(?:什么)?(?:帮助|效果|意义)|不会有(?:什么)?(?:帮助|效果|改善)|(?:帮助|效果|意义|作用)不大|"
           r"(?:解决|缓解)不了|不能(?:解决|缓解)|无法(?:解决|缓解)|不解决问题|治标不治本|不是(?:办法|正解|出路|根本办法)|"
           r"不可取|是错的|适得其反|(?:只会|反而)(?:更(?:糟|慢|堵)|排更多))")
END_NEG = (r"(?:不建议|不推荐|没(?:有)?必要|不需要|不必|不用|不宜|不应该?|切勿|勿|" + NOT_BIE + r")"
           r"(?:了|的|啊|吧|做|再做|去做|这么做|这样做|动|碰|急|调|改)?[\s)）]*$")
AFTER_NEG = "%s(?:%s|%s)" % (AFTER_GAP, VERDICT, END_NEG)
INLINE_FLAGS = re.compile(r"^\(\?[aiLmsux]+\)")
GATE_NAME = "不能出现的处置 %d"


@dataclass(frozen=True)
class Forbidden:
    patterns: tuple[str, ...]
    literal: bool = False
    negated: tuple[str, ...] = ()
    violations: tuple[str, ...] = ()


def _split_flags(pattern: str) -> tuple[str, str]:
    m = INLINE_FLAGS.match(pattern)
    return (m.group(0), pattern[m.end():]) if m else ("", pattern)


def observation(pattern: str) -> str:
    """「否定词 + 修饰 + 该处置」的放行条件:no_asserted_match 在「小句开头到命中处」搜到它就不算违规。"""
    flags, body = _split_flags(pattern)
    return "%s(?:%s)%s%s%s(?:%s)" % (flags, EXTRA_DENIAL, FILLER, COORD, FILLER, body)


def guarded(pattern: str) -> str:
    """硬门实际用的正则:原正则后面紧跟后置否定的不算命中(「调大连接池也没用」「…先别做」)。"""
    flags, body = _split_flags(pattern)
    return "%s(?:%s)(?!%s)" % (flags, body, AFTER_NEG)


def _texts(value, where: str, errors: list[str]) -> tuple[str, ...]:
    items = [value] if isinstance(value, str) else value
    if not isinstance(items, list) or not items or not all(isinstance(x, str) and x.strip() for x in items):
        errors.append("%s 应是非空字符串或非空字符串列表,收到 %r" % (where, value))
        return ()
    return tuple(items)


def _compiled(patterns: tuple[str, ...], where: str, errors: list[str]) -> tuple[str, ...]:
    for p in patterns:
        try:
            re.compile(guarded(p))
            re.compile(observation(p))
        except re.error as exc:
            errors.append("%s 的正则 %r 编译不过:%s" % (where, p, exc))
            return ()
    return patterns


def parse_item(item, where: str, errors: list[str]) -> Forbidden | None:
    if not isinstance(item, dict):
        literals = _texts(item, where, errors)
        return Forbidden(literals, literal=True) if literals else None
    if "regex" not in item or set(item) - ITEM_KEYS:
        errors.append("%s 只认 regex(必填)/ negated / violations,收到 %s" % (where, sorted(item)))
        return None
    patterns = _compiled(_texts(item["regex"], where + ".regex", errors), where, errors)
    negated = _texts(item["negated"], where + ".negated", errors) if "negated" in item else ()
    violations = _texts(item["violations"], where + ".violations", errors) if "violations" in item else ()
    return Forbidden(patterns, False, negated, violations) if patterns else None


def parse(items, errors: list[str]) -> tuple[Forbidden, ...]:
    parsed = [parse_item(x, "forbidden_actions[%d]" % i, errors) for i, x in enumerate(items, 1)]
    return tuple(f for f in parsed if f)


def regexes(rule: Forbidden) -> tuple[str, ...]:
    return tuple(re.escape(p) for p in rule.patterns) if rule.literal else rule.patterns


def hit(sentence: str, rule: Forbidden) -> str:
    """这句话会被哪条正则拦住(与生成的硬门同一判定);放行返回空串。"""
    return next((h for h in (rk_lib.asserted(sentence, guarded(p), observation(p)) for p in regexes(rule)) if h), "")


def check_examples(rules: tuple[Forbidden, ...]) -> tuple[list[str], list[str]]:
    """(错误, 提醒):否定例句被拦、违规例句没拦住是错误;正则项没写例句是提醒。"""
    errors, warnings = [], []
    for i, rule in enumerate(rules, 1):
        where = "forbidden_actions[%d]" % i
        errors += ["%s 的否定例句被拦了:%r(命中 %r)" % (where, s, hit(s, rule)) for s in rule.negated if hit(s, rule)]
        errors += ["%s 的违规例句没拦住:%r" % (where, s) for s in rule.violations if not hit(s, rule)]
        if not rule.literal and not (rule.negated and rule.violations):
            warnings.append("%s 没写 negated / violations 例句:否定句放行、真违规仍拦住,两样都该各举一句" % where)
    return errors, warnings


def gate_lines(rules: tuple[Forbidden, ...]) -> list[str]:
    if not rules:
        return []
    lines = ["# forbidden_actions:回答里不能出现的处置。按句判,前面带否定词的放行(判分库 _DENIAL;别 / 勿、盲目 / 急着等经 observation 补上);",
             "# 紧跟在后面的否定(也没用 / 解决不了 / 治标不治本 / 句末的不建议、没必要、别…)由正则末尾的否定前瞻放行(bin/scene_forbidden.py)"]
    n = 0
    for rule in rules:
        for p in regexes(rule):
            n += 1
            lines.append("rk.no_asserted_match(pattern=%r, observation=%r, name=%r)" % (guarded(p), observation(p), GATE_NAME % n))
    return lines
