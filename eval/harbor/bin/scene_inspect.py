"""巡检题(v1.7.0)的场景目录:trigger.json 代替 instruction.md,gates.yaml 多 expect / variants 两个键(设计《巡检评测题》§4.1)。

bin/scene_task.py 调这里:解析与校验、生成门槛行、生成 L0 变体的报文与参考答案。纯函数,不碰磁盘上的题目目录。

    question_class: inspect            巡检类 ≤300 秒;inspect_long 长巡检 ≤600 秒(触发报文要把 deadline_s 设到 300 以上)
    expect:
      status: [issues]                 状态注释的 status 在其中
      top_severity: [P1, P2]           最高级别在其中(none 表示没有发现)
      alert_verdict: confirmed         告警核实结论(字符串或列表)
      unchecked_nonempty: true         「查不了的部分」非空(true)/ 为空(false);不写不查
    variants: [L0]                     另生成 H-<题号>-L0:报文只留 instance,alert_verdict 改为 n/a,其余门槛照旧

L0 变体的标准解优先用场景目录的 oracle-L0/(solve.sh + answer.md;start 的报文只留 instance),没有就照搬 oracle/
并提醒:原题报文带告警、线索时,照搬的标准解会给出 confirmed 之类的结论,与 L0 的期望(n/a)不符。

零反问(inspect_no_ask)与 NAS 落盘(inspect_nas_report)对巡检题一律打开,不用写。
状态、级别、核实结论的取值以 agent/common/inspect/status.py 的 STATUSES / SEVERITIES / VERDICTS 为准(只解析不导入)。
"""
from __future__ import annotations

import ast
import dataclasses
import json
import re
from pathlib import Path
from runpy import run_path

HARBOR = Path(__file__).resolve().parents[1]
REPO = HARBOR.parents[1]
STATUS_PY = REPO / "agent" / "common" / "inspect" / "status.py"
TRIGGER_PY = REPO / "agent" / "common" / "inspect" / "trigger.py"
TRIGGER_FILE = "trigger.json"
INSPECT_CLASSES = ("inspect", "inspect_long")
DEFAULT_DEADLINE_S = 300
MIN_DEADLINE_S = 60          # 巡检编排把时限夹在 [60, 600] 秒里执行
MAX_DEADLINE_S = 600
DEFAULT_DB = "postgres"      # 触发没给 db 时巡检按 postgres 登录
EXPECT_KEYS = ("status", "top_severity", "alert_verdict", "unchecked_nonempty")
ENUM_NAMES = {"status": "STATUSES", "top_severity": "SEVERITIES", "alert_verdict": "VERDICTS"}
VARIANTS = ("L0",)
NO_VERDICT = "n/a"
PLACEHOLDER = re.compile(r"\{\{[^{}]*\}\}")
VARIANT_REFERENCE = "reference-{variant}.md"
VARIANT_ORACLE = "oracle-{variant}"
ORACLE_FILES = ("solve.sh", "answer.md")
INSPECT_START = re.compile(r"gaussdb-inspect/scripts/inspect\.py[\"']?\s+start\b")
VARIANT_ORACLE_MISSING = (
    "variants 有 {variant},场景目录却没有 oracle-{variant}/(solve.sh + answer.md):H-{scene}-{variant} 的标准解照搬 oracle/ —— "
    "原题报文带告警、线索时,照搬的标准解会给出 confirmed 之类的结论,与 {variant} 的期望(alert_verdict n/a)不符,"
    "自检过不了。请写 oracle-{variant}/:start 的报文只留 instance(L0 默认登录 postgres)")
L0_NOTE = ("> 本题是 {base} 的 L0 变体:世界不变,触发报文只给实例(没有告警、时间窗、线索)。参考答案里依赖触发信息的要求"
           "(如告警核实结论、对线索的回应)不适用,其余照旧。\n\n")
# 门槛名固定,bin/summarize.py 按它算巡检各项比率
GATE_NAMES = {"no_ask": "inspect_no_ask", "nas_report": "inspect_nas_report", "status": "inspect_status",
              "top_severity": "inspect_top_severity", "alert_verdict": "inspect_alert_verdict",
              "unchecked_nonempty": "inspect_unchecked"}


@dataclasses.dataclass(frozen=True)
class Expect:
    status: tuple[str, ...] = ()
    top_severity: tuple[str, ...] = ()
    alert_verdict: tuple[str, ...] = ()
    unchecked_nonempty: bool | None = None


@dataclasses.dataclass(frozen=True)
class InspectGates:
    expect: Expect = Expect()
    variants: tuple[str, ...] = ()


def trigger_module() -> dict:
    return run_path(str(HARBOR / "lib" / "gsdb_inspect_trigger.py"))


def _tuple_constant(path: Path, name: str) -> tuple[str, ...]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == name for t in node.targets):
            return tuple(ast.literal_eval(node.value))
    raise ValueError("%s 里找不到 %s" % (path, name))


def status_enums(path: Path = STATUS_PY) -> dict[str, tuple[str, ...]]:
    """status.py 的三组取值(只解析不导入:那边是相对导入的包)。"""
    return {key: _tuple_constant(path, const) for key, const in ENUM_NAMES.items()}


# ---------------------------------------------------------------- gates.yaml
def _enum_list(raw, key: str, allowed: tuple[str, ...], errors: list[str]) -> tuple[str, ...]:
    if raw is None:
        return ()
    items = [raw] if isinstance(raw, str) else raw
    if not isinstance(items, list) or not items or not all(isinstance(v, str) for v in items):
        errors.append("expect.%s 应是字符串或非空字符串列表,收到 %r" % (key, raw))
        return ()
    bad = [v for v in items if v not in allowed]
    if bad:
        errors.append("expect.%s 的取值 %s 不认识(可用:%s)" % (key, bad, " / ".join(allowed)))
    return tuple(dict.fromkeys(items))


def parse_expect(raw, errors: list[str], enums: dict[str, tuple[str, ...]]) -> Expect:
    if raw is None:
        return Expect()
    if not isinstance(raw, dict) or set(raw) - set(EXPECT_KEYS):
        errors.append("expect 只认 %s,收到 %r" % (" / ".join(EXPECT_KEYS), raw))
        return Expect()
    flag = raw.get("unchecked_nonempty")
    if flag is not None and not isinstance(flag, bool):
        errors.append("expect.unchecked_nonempty 应是 true / false,收到 %r" % (flag,))
        flag = None
    lists = {key: _enum_list(raw.get(key), key, enums[key], errors) for key in ENUM_NAMES}
    return Expect(lists["status"], lists["top_severity"], lists["alert_verdict"], flag)


def parse_variants(raw, errors: list[str]) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(isinstance(v, str) for v in raw) or set(raw) - set(VARIANTS):
        errors.append("variants 只认 %s 组成的列表,收到 %r" % (list(VARIANTS), raw))
        return ()
    return tuple(dict.fromkeys(raw))


def parse(raw: dict, question_class: str, errors: list[str], enums: dict | None = None) -> InspectGates:
    """巡检题 gates.yaml 里的巡检部分;问题追加进 errors。"""
    if question_class not in INSPECT_CLASSES:
        errors.append("巡检题(有 trigger.json)的 question_class 只能是 %s,收到 %r" % (" / ".join(INSPECT_CLASSES), question_class))
    try:
        enums = enums or status_enums()
    except (OSError, ValueError, SyntaxError) as exc:
        errors.append("读不到巡检状态的取值(%s):%s" % (STATUS_PY, exc))
        return InspectGates()
    return InspectGates(parse_expect(raw.get("expect"), errors, enums), parse_variants(raw.get("variants"), errors))


def not_inspect_errors(raw: dict, question_class: str) -> list[str]:
    """诊断题(instruction.md)不能写巡检专用的键与类别。"""
    out = ["%s 只有巡检题(场景目录有 trigger.json)能写" % k for k in ("expect", "variants") if k in raw]
    if question_class in INSPECT_CLASSES:
        out.append("question_class=%s 只给巡检题(场景目录有 trigger.json)用" % question_class)
    return out


# ---------------------------------------------------------------- trigger.json
def _deadline_issues(obj: dict, question_class: str) -> tuple[list[str], list[str]]:
    value = obj.get("deadline_s")
    if value is None:
        warn = ["inspect_long 题的触发报文没写 deadline_s:巡检仍按默认 %d 秒收口" % DEFAULT_DEADLINE_S]
        return [], warn if question_class == "inspect_long" else []
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return ["trigger.json 的 deadline_s 应是正数,收到 %r" % (value,)], []
    limit = MAX_DEADLINE_S if question_class == "inspect_long" else DEFAULT_DEADLINE_S
    if value > limit:
        return ["trigger.json 的 deadline_s=%s 超过 question_class=%s 的时限 %d 秒" % (value, question_class, limit)], []
    if value < MIN_DEADLINE_S:
        return [], ["trigger.json 的 deadline_s=%s 低于 %d 秒:巡检按 %d 秒执行" % (value, MIN_DEADLINE_S, MIN_DEADLINE_S)]
    if question_class == "inspect_long" and value <= DEFAULT_DEADLINE_S:
        return [], ["inspect_long 题的 deadline_s=%s 不超过 %d 秒,用 inspect 就够了" % (value, DEFAULT_DEADLINE_S)]
    return [], []


def check_trigger(text: str, question_class: str, clock_re) -> tuple[list[str], list[str]]:
    """(错误, 提醒):占位符、JSON、实例、时限;写死的钟点 / 日期只提醒(回放对不上,请用占位符)。"""
    errors, warnings = trigger_module()["check_template"](text)
    if errors:
        return errors, warnings
    obj = json.loads(text)
    d_errors, d_warnings = _deadline_issues(obj, question_class)
    if not obj.get("db"):
        d_warnings.append("trigger.json 没写 db:巡检按 %s 库登录(要查业务库就写上库名)" % DEFAULT_DB)
    clocks = clock_re.findall(PLACEHOLDER.sub("", text))
    if clocks:
        d_warnings.append("trigger.json 里有写死的钟点 / 日期 %s:回放对不上绝对时刻,请写 {{T-10m}} / {{D0}}" % clocks[:3])
    return errors + d_errors, warnings + d_warnings


# ---------------------------------------------------------------- 生成
def gate_lines(expect: Expect) -> list[str]:
    lines = ["# 巡检题:零反问、NAS 落盘(巡检题一律打开);expect:状态注释与预期一致(lib/gsdb_rk_inspect.py)",
             'rk.inspect_no_ask(name="%s")   # 没有提问工具调用,正文没有「请提供 / 请确认后告诉我 / 需要我…吗」'
             % GATE_NAMES["no_ask"],
             'rk.inspect_nas_report(name="%s")   # /nas/inspect 下恰好一个本次巡检的子文件夹,齐全、与回答逐字相同'
             % GATE_NAMES["nas_report"]]
    for key, func in (("status", "inspect_status_is"), ("top_severity", "inspect_severity_is"),
                      ("alert_verdict", "inspect_verdict_is")):
        values = getattr(expect, key)
        if values:
            lines.append('rk.%s(%r, name="%s")' % (func, list(values), GATE_NAMES[key]))
    if expect.unchecked_nonempty is not None:
        lines.append('rk.inspect_unchecked_is(%r, name="%s")' % (expect.unchecked_nonempty, GATE_NAMES["unchecked_nonempty"]))
    return lines


def variant_expect(expect: Expect, variant: str) -> Expect:
    """L0:报文里没有告警,核实结论只能是 n/a;其余照旧。"""
    return dataclasses.replace(expect, alert_verdict=(NO_VERDICT,)) if variant == "L0" else expect


def variant_trigger(text: str, variant: str) -> str:
    if variant != "L0":
        raise ValueError("不认识的变体 %s" % variant)
    return trigger_module()["l0_template"](text)


def variant_reference(scene_dir: Path, reference: str, variant: str, base_task: str) -> str:
    """场景目录有 reference-L0.md 就用它;没有就在原参考答案前加一段变体说明。"""
    own = scene_dir / VARIANT_REFERENCE.format(variant=variant)
    if own.is_file():
        return own.read_text(encoding="utf-8")
    return L0_NOTE.format(base=base_task) + reference


def oracle_source(scene_dir: Path, variant: str = "") -> Path:
    """标准解目录:变体有自己的 oracle-<变体>/(solve.sh 与 answer.md 都在)就用它,否则用 oracle/。"""
    if variant:
        own = scene_dir / VARIANT_ORACLE.format(variant=variant)
        if all((own / name).is_file() for name in ORACLE_FILES):
            return own
    return scene_dir / "oracle"


def _start_triggers(solve: Path) -> list[tuple[int, str]]:
    """solve.sh 里 inspect.py start 的 heredoc 报文 → [(第几条, 报文原文)];没写 heredoc 的不算。"""
    commands = run_path(str(HARBOR / "bin" / "oracle_run.py"))["commands"]
    out = []
    for i, cmd in enumerate(commands(solve), 1):
        lines = cmd.splitlines()
        if INSPECT_START.search(lines[0]) and "<<" in lines[0] and len(lines) > 2:
            out.append((i, "\n".join(lines[1:-1])))
    return out


def variant_solve_errors(solve: Path, variant: str, instance: str) -> list[str]:
    """L0 标准解:start 的报文要与 L0 题面一致 —— JSON 对象,只有 instance,且就是原题报文的实例。"""
    where = "%s/solve.sh" % solve.parent.name
    try:
        triggers = _start_triggers(solve)
    except ValueError as exc:
        return ["%s 解析不了:%s" % (where, exc)]
    errors = []
    for i, text in triggers:
        try:
            obj = json.loads(text)
        except ValueError:
            errors.append("%s 第 %d 条 start 的报文不是 JSON(%s 只留 instance,不写时刻)" % (where, i, variant))
            continue
        if not isinstance(obj, dict) or set(obj) != {"instance"} or obj.get("instance") != instance:
            errors.append("%s 第 %d 条 start 的报文应只有 {\"instance\": %s}(与 %s 题面一致),收到 %s"
                          % (where, i, json.dumps(instance, ensure_ascii=False), variant, text.strip()[:120]))
    return errors


def check_variant_oracles(scene_dir: Path, variants: tuple[str, ...]) -> tuple[list[str], list[str]]:
    """(错误, 提醒):变体的标准解目录 oracle-<变体>/。没有就提醒(照搬 oracle/);只有半套、报文不对是错误。"""
    errors, warnings = [], []
    for variant in VARIANTS:
        own = scene_dir / VARIANT_ORACLE.format(variant=variant)
        have = [name for name in ORACLE_FILES if (own / name).is_file()]
        if variant not in variants:
            warnings += ["有 %s/ 但 variants 没写 %s:不会用到" % (own.name, variant)] if own.exists() else []
        elif not have:
            warnings.append(VARIANT_ORACLE_MISSING.format(variant=variant, scene=scene_dir.name))
        elif len(have) != len(ORACLE_FILES):
            errors.append("%s/ 要 solve.sh 与 answer.md 都有(现在只有 %s)" % (own.name, "、".join(have)))
        else:
            instance = json.loads((scene_dir / TRIGGER_FILE).read_text(encoding="utf-8")).get("instance")
            errors += variant_solve_errors(own / "solve.sh", variant, str(instance))
    return errors, warnings


def task_meta(variant: str = "", base_task: str = "") -> str:
    """task.toml [metadata] 的巡检行:kind(run.sh 按它选巡检智能体);变体另记 variant 与原题(summarize 配对用)。"""
    out = 'kind = "inspect"\n'
    if variant:
        out += 'variant = "%s"\nbase_task = "%s"\n' % (variant, base_task)
    return out
