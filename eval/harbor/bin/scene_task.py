#!/usr/bin/env python3
"""从场景目录 scenarios/<题号>/ 生成回放题 tasks/H-<题号>/(不起数据库,环境是回放 mock)。

    python3 bin/scene_task.py 07-repl-lag              生成 tasks/H-07-repl-lag/(已存在就不动,除非 --force)
    python3 bin/scene_task.py 07-repl-lag --force      重新生成(覆盖生成的文件;只认本脚本生成过的回放题)
    python3 bin/scene_task.py --all --force            scenarios/ 下所有题(跳过 _ 开头的目录:_base、_example)
    python3 bin/scene_task.py 07-repl-lag --check      只校验场景目录,不生成

场景目录(格式见 scenarios/README.md):world.yaml(世界剧本,只挂进回放 mock grmp)、instruction.md(题面)、
reference.md(参考答案,时刻写 {{T-40m}} 占位符)、gates.yaml(判定条件)、可选 oracle/{solve.sh,answer.md}(标准解)。
巡检题(v1.7.0)用 trigger.json(触发报文,时刻写 {{T-10m}} / {{D0}})代替 instruction.md,gates.yaml 多 expect / variants,
题目 compose 换成 main-inspect,variants: [L0] 另生成 tasks/H-<题号>-L0/(巡检部分见 bin/scene_inspect.py)。
生成:task.toml、instruction.md、environment/docker-compose.yaml(main + grmp,套 services.yaml 的 main-replay / grmp-replay 模板,挂本题场景目录与 _base)、
tests/gates/{checks.py,reward.toml}、tests/quality/{checks.py,judge.toml}、tests/reference.md、oracle/{solve.sh,answer.md}。
公共件(lib/*.py、test.sh、quality/numbers.py)由 bin/sync_lib.sh 同步(run.sh / oracle_check.sh 开跑前自动做)。
生成的文件不要手改:改场景目录后重新生成。需要 PyYAML(Mac 上 Homebrew 的 python3 没有时:
uv run --with pyyaml python3 bin/scene_task.py …,或用 python3.12)。
"""
from __future__ import annotations

import argparse
import re
import sys
import tomllib
from dataclasses import dataclass, replace
from pathlib import Path
from runpy import run_path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import new_task  # noqa: E402  同目录:task.toml / compose / 评委模板与 new_task.py 共用一份
import scene_forbidden  # noqa: E402  同目录:forbidden_actions 的否定句放行与例句核对
import scene_inspect  # noqa: E402  同目录:巡检题的 trigger.json、expect / variants
import scene_wl  # noqa: E402  同目录:白名单取数(v1.7.1 WL 题)的新键

ROOT = Path(__file__).resolve().parents[1]
TASK_PREFIX = "H-"
DEFAULT_CATEGORY = "H-回放"
SCENE_ID = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,60}$")
SCENE_FILES = ("world.yaml", "reference.md", "gates.yaml")
PROMPT_FILES = ("instruction.md", scene_inspect.TRIGGER_FILE)     # 二选一:诊断题的题面 / 巡检题的触发报文
GATES_KEYS = frozenset({"question_class", "desc", "category", "field_issue", "keywords", "must_call_scripts",
                        "must_mention", "forbidden_actions", "min_answer_chars", "mock", "agent_timeout",
                        "expect", "variants"}) | scene_wl.KEYS
MOCK_KEYS = frozenset({"flags", "wl", "wl_drop", "wl_extra", "wl_cmd"})
CLOCK_IN_TEXT = re.compile(r"(?<![\d:])\d{1,2}:\d{2}(?::\d{2})?(?![\d:])|\b20\d{2}-\d{2}-\d{2}\b")
GENERATED = "由 bin/scene_task.py 从 scenarios/{scene}/ 生成,不要手改:改场景目录后重新生成"
LOGIN = "python3 /data/config/opencode/skills/gaussdb-login/scripts/login.py --alias db-primary"


class SceneError(ValueError):
    """场景目录写得不对:列出全部问题,一次改完。"""


@dataclass(frozen=True)
class CallRule:
    patterns: tuple[str, ...]
    min_count: int = 1
    ok_only: bool = True


MENTION_KEYS = frozenset({"regex", "hits", "misses"})


@dataclass(frozen=True)
class MentionRule:
    terms: tuple[str, ...]
    regex: bool = False
    hits: tuple[str, ...] = ()      # 命中例句:生成时核对必须命中
    misses: tuple[str, ...] = ()    # 不命中例句:生成时核对不能命中


@dataclass(frozen=True)
class Gates:
    question_class: str
    desc: str
    category: str
    field_issue: str
    keywords: tuple[str, ...]
    must_call: tuple[CallRule, ...]
    must_mention: tuple[MentionRule, ...]
    forbidden: tuple[scene_forbidden.Forbidden, ...]
    min_answer_chars: int
    mock_flags: str
    wl: str
    wl_drop: str
    agent_timeout: int
    inspect: scene_inspect.InspectGates | None = None     # 巡检题才有(场景目录有 trigger.json)
    wl_extra: str = ""                                      # 回放 mock 的 EVAL_WL_EXTRA / EVAL_WL_CMD(v1.7.1)
    wl_cmd: str = ""
    wl_gates: scene_wl.WlGates | None = None                # WL 题才有(gates.yaml 写了 wl_expect)

    @property
    def forbidden_literals(self) -> tuple[str, ...]:
        return tuple(p for f in self.forbidden if f.literal for p in f.patterns)

    @property
    def forbidden_regex(self) -> tuple[str, ...]:
        return tuple(p for f in self.forbidden if not f.literal for p in f.patterns)


# ------------------------------------------------------------------ 读与校验
def load_yaml(path: Path):
    try:
        import yaml
    except ImportError as exc:
        raise SystemExit("bin/scene_task.py 需要 PyYAML:uv run --with pyyaml python3 bin/scene_task.py …") from exc
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise SceneError("%s 不是合法的 YAML:%s" % (path.name, exc)) from exc


def _strings(value, where: str, errors: list[str]) -> tuple[str, ...]:
    """字符串或非空字符串列表 → 元组;不对就记一条问题。"""
    items = [value] if isinstance(value, str) else value
    if not isinstance(items, list) or not items or not all(isinstance(s, str) and s.strip() for s in items):
        errors.append("%s 应是非空字符串或非空字符串列表,收到 %r" % (where, value))
        return ()
    return tuple(s.strip() for s in items)


def _call_rule(item, where: str, errors: list[str]) -> CallRule | None:
    if not isinstance(item, dict):
        pats = _strings(item, where, errors)
        return CallRule(pats) if pats else None
    unknown = set(item) - {"any", "min_count", "ok_only"}
    min_count, ok_only = item.get("min_count", 1), item.get("ok_only", True)
    if unknown or not isinstance(min_count, int) or isinstance(min_count, bool) or min_count < 1 \
            or not isinstance(ok_only, bool):
        errors.append("%s 只认 any / min_count(≥1 的整数)/ ok_only(true/false),收到 %r" % (where, item))
        return None
    pats = _strings(item.get("any"), where + ".any", errors)
    return CallRule(pats, min_count, ok_only) if pats else None


def _mention_rule(item, where: str, errors: list[str]) -> MentionRule | None:
    if isinstance(item, dict):
        if "regex" not in item or set(item) - MENTION_KEYS:
            errors.append("%s 的映射写法只认 regex(必填)/ hits / misses,收到 %r" % (where, item))
            return None
        pats = _regexes(_strings(item["regex"], where + ".regex", errors), where, errors)
        hits = _strings(item["hits"], where + ".hits", errors) if "hits" in item else ()
        misses = _strings(item["misses"], where + ".misses", errors) if "misses" in item else ()
        return MentionRule(pats, True, hits, misses) if pats else None
    terms = _strings(item, where, errors)
    return MentionRule(terms) if terms else None


def mention_hit(text: str, rule: MentionRule) -> str:
    """例句会被哪条正则命中(与生成的 rk.answer_matches 同一判定:逐条 re.search、区分大小写、任一命中即可)。"""
    return next((m.group(0) for p in rule.terms for m in [re.search(p, text)] if m), "")


def check_mention_examples(rules: tuple[MentionRule, ...]) -> tuple[list[str], list[str]]:
    """(错误, 提醒):命中例句没命中、不命中例句命中了是错误;正则项没写例句是提醒(同 forbidden_actions)。"""
    errors, warnings = [], []
    for i, rule in enumerate(rules, 1):
        if not rule.regex:
            continue
        where = "must_mention[%d]" % i
        errors += ["%s 的命中例句没命中:%r" % (where, s) for s in rule.hits if not mention_hit(s, rule)]
        errors += ["%s 的不命中例句命中了:%r(命中 %r)" % (where, s, mention_hit(s, rule))
                   for s in rule.misses if mention_hit(s, rule)]
        if not (rule.hits and rule.misses):
            warnings.append("%s 没写 hits / misses 例句:该算提到的说法、不该算的说法,两样都该各举一句" % where)
    return errors, warnings


def _regexes(patterns: tuple[str, ...], where: str, errors: list[str]) -> tuple[str, ...]:
    for p in patterns:
        try:
            re.compile(p)
        except re.error as exc:
            errors.append("%s 的正则 %r 编译不过:%s" % (where, p, exc))
            return ()
    return patterns


def _list(raw: dict, key: str, errors: list[str]) -> list:
    value = raw.get(key) or []
    if not isinstance(value, list):
        errors.append("%s 应是列表,收到 %r" % (key, value))
        return []
    return value


def _mock(raw: dict, errors: list[str]) -> tuple[str, str, str, str, str]:
    mock = raw.get("mock") or {}
    if not isinstance(mock, dict) or set(mock) - MOCK_KEYS:
        errors.append("mock 只认 %s,收到 %r" % (" / ".join(sorted(MOCK_KEYS)), mock))
        return "", "", "", "", ""
    values = tuple(str(mock.get(k) or "").strip() for k in ("flags", "wl", "wl_drop", "wl_extra", "wl_cmd"))
    if any('"' in v or "\n" in v for v in values):
        errors.append("mock 的取值里不能有双引号或换行:%r" % (mock,))
    return values


def _text(raw: dict, key: str, default: str, errors: list[str]) -> str:
    value = raw.get(key, default)
    if not isinstance(value, str):
        errors.append("%s 应是字符串,收到 %r" % (key, value))
        return default
    return " ".join(value.split())


def _int(raw: dict, key: str, default: int, minimum: int, errors: list[str]) -> int:
    value = raw.get(key, default)
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        errors.append("%s 应是 ≥%d 的整数,收到 %r" % (key, minimum, value))
        return default
    return value


def parse_gates(raw, scene: str, classes: tuple[str, ...], inspect: bool = False) -> Gates:
    """gates.yaml 的内容 → Gates;所有问题一次列出来(SceneError)。inspect:巡检题(场景目录有 trigger.json)。"""
    if not isinstance(raw, dict):
        raise SceneError("gates.yaml 应是映射,收到 %r" % (raw,))
    errors = ["gates.yaml 不认识的键 %s(可用:%s)" % (sorted(set(raw) - GATES_KEYS), " / ".join(sorted(GATES_KEYS)))
              ] if set(raw) - GATES_KEYS else []
    qc = raw.get("question_class")
    if qc not in classes:
        errors.append("question_class 必填,取值 %s 之一,收到 %r" % (" / ".join(classes), qc))
    calls = [_call_rule(x, "must_call_scripts[%d]" % i, errors) for i, x in enumerate(_list(raw, "must_call_scripts", errors), 1)]
    mentions = [_mention_rule(x, "must_mention[%d]" % i, errors) for i, x in enumerate(_list(raw, "must_mention", errors), 1)]
    forbidden = scene_forbidden.parse(_list(raw, "forbidden_actions", errors), errors)
    keywords = _strings(raw["keywords"], "keywords", errors) if raw.get("keywords") else ()
    if any("," in k or '"' in k for k in keywords):
        errors.append("keywords 里不能有逗号或双引号:%r" % (keywords,))
    flags, wl, wl_drop, wl_extra, wl_cmd = _mock(raw, errors)
    if inspect:
        inspect_gates = scene_inspect.parse(raw, str(qc), errors)
        errors += ["%s 只给诊断题用" % k for k in sorted(set(raw) & scene_wl.KEYS)]
        wl_gates = None
    else:
        inspect_gates, errors = None, errors + scene_inspect.not_inspect_errors(raw, str(qc))
        wl_gates = scene_wl.parse(raw, errors)
    gates = Gates(str(qc), _text(raw, "desc", "回放题 %s" % scene, errors), _text(raw, "category", DEFAULT_CATEGORY, errors),
                  _text(raw, "field_issue", "", errors), keywords, tuple(c for c in calls if c),
                  tuple(m for m in mentions if m), forbidden, _int(raw, "min_answer_chars", 20, 1, errors),
                  flags, wl, wl_drop, _int(raw, "agent_timeout", 900, 60, errors), inspect_gates,
                  wl_extra, wl_cmd, wl_gates)
    if errors:
        raise SceneError("\n".join(errors))
    return gates


def scene_time() -> dict:
    """时刻占位符的校验函数(lib/gsdb_scene_time.py,验证阶段渲染用的同一份)。"""
    return run_path(str(ROOT / "lib" / "gsdb_scene_time.py"))


def is_inspect(scene_dir: Path) -> bool:
    """巡检题:场景目录用 trigger.json(触发报文)代替 instruction.md。"""
    return (scene_dir / scene_inspect.TRIGGER_FILE).is_file()


def check_instruction(scene_dir: Path) -> tuple[list[str], list[str]]:
    """诊断题题面的问题与提醒。"""
    errors, warnings = [], []
    instruction = (scene_dir / "instruction.md").read_text(encoding="utf-8")
    if not instruction.strip():
        errors.append("instruction.md 是空的")
    if "{{" in instruction:
        errors.append("instruction.md 里不能有 {{…}}:题面原样交给智能体,不渲染占位符,时间请用相对说法")
    clocks = CLOCK_IN_TEXT.findall(instruction)
    if clocks:
        warnings.append("instruction.md 里有钟点 / 日期 %s:回放不对齐绝对钟点,题面请用相对说法(「大约 40 分钟前」)" % clocks[:3])
    return errors, warnings


def check_texts(scene_dir: Path) -> tuple[list[str], list[str]]:
    """题面(巡检题的触发报文另在 check_scene 里按问题类别查)、参考答案、标准回答的问题(错误)与提醒(警告)。"""
    errors, warnings = ([], []) if is_inspect(scene_dir) else check_instruction(scene_dir)
    st = scene_time()
    variant_answers = tuple("%s/answer.md" % scene_inspect.VARIANT_ORACLE.format(variant=v) for v in scene_inspect.VARIANTS)
    for name in ("reference.md", "oracle/answer.md") + variant_answers:
        path = scene_dir / name
        if path.is_file():
            errors += ["%s:%s" % (name, msg) for msg in st["check"](path.read_text(encoding="utf-8"))]
    if "## 必须做到" not in (scene_dir / "reference.md").read_text(encoding="utf-8"):
        warnings.append("reference.md 没有「## 必须做到」小节(评委与 TASKS.md 都按它读要点)")
    return errors, warnings


def base_drift(root: Path) -> list[str]:
    """共用环境剧本与被测容器的实例别名(env/gdaa/replay.yaml)对不对得上:实例名 + IP、库名 = business_db。"""
    base_path = root / "scenarios" / "_base" / "world.yaml"
    if not base_path.is_file():
        return ["scenarios/_base/world.yaml 还没有:题目能生成,但回放 mock 起不来(replay-entry.sh 要它)"]
    try:
        base = load_yaml(base_path) or {}
        aliases = (load_yaml(root / "env" / "gdaa" / "replay.yaml") or {}).get("instance_aliases") or []
    except (OSError, SceneError, AttributeError) as exc:
        return ["没能比对 _base/world.yaml 与 env/gdaa/replay.yaml:%s" % exc]
    if not isinstance(base, dict):
        return ["scenarios/_base/world.yaml 不是映射"]
    want = {(str(i.get("name")), str(i.get("data_ip"))) for i in base.get("instances") or [] if isinstance(i, dict)}
    have = {(str(a.get("name")), str(a.get("ip"))) for a in aliases if isinstance(a, dict)}
    out = [] if want == have else ["实例对不上:_base 剧本 %s,env/gdaa/replay.yaml %s" % (sorted(want), sorted(have))]
    dbs = {str(a.get("database")) for a in aliases if isinstance(a, dict)}
    if base.get("business_db") and dbs != {str(base["business_db"])}:
        out.append("库名对不上:_base 剧本 business_db=%s,env/gdaa/replay.yaml %s" % (base["business_db"], sorted(dbs)))
    return out


def check_scene(scene_dir: Path, root: Path = ROOT) -> tuple[Gates, list[str]]:
    """校验整个场景目录,返回 (Gates, 警告);有错误抛 SceneError。"""
    if not SCENE_ID.match(scene_dir.name):
        raise SceneError("题号 %r 只能用字母、数字、_ . -(不超过 61 个字符)" % scene_dir.name)
    missing = [f for f in SCENE_FILES if not (scene_dir / f).is_file()]
    prompts = [f for f in PROMPT_FILES if (scene_dir / f).is_file()]
    if missing or len(prompts) != 1:
        raise SceneError("%s 缺文件:%s;题面 %s 要恰好有一个(现有 %s)"
                         % (scene_dir, ", ".join(missing) or "无", " / ".join(PROMPT_FILES), prompts or "无"))
    world = load_yaml(scene_dir / "world.yaml")
    errors = [] if isinstance(world, dict) else ["world.yaml 应是映射(占位也要写 {}),收到 %r" % (world,)]
    text_errors, warnings = check_texts(scene_dir)
    try:
        gates = parse_gates(load_yaml(scene_dir / "gates.yaml"), scene_dir.name, new_task.question_classes(),
                            inspect=is_inspect(scene_dir))
    except SceneError as exc:
        errors.append(str(exc))
    if not errors:
        checks = [scene_forbidden.check_examples(gates.forbidden), check_mention_examples(gates.must_mention)]
        if gates.inspect is not None:
            checks.append(scene_inspect.check_trigger((scene_dir / scene_inspect.TRIGGER_FILE).read_text(encoding="utf-8"),
                                                      gates.question_class, CLOCK_IN_TEXT))
            checks.append(scene_inspect.check_variant_oracles(scene_dir, gates.inspect.variants))
        for check in checks:
            errors += check[0]
            warnings += check[1]
    if errors or text_errors:
        raise SceneError("\n".join(errors + text_errors))
    warnings += base_drift(root)
    if not gates.must_call and not gates.must_mention:
        warnings.append("gates.yaml 没有 must_call_scripts 也没有 must_mention:硬门槛只剩公共四条")
    return gates, warnings


# ------------------------------------------------------------------ 生成
def _call_line(i: int, rule: CallRule) -> str:
    name = ("必调脚本 %d:%s" % (i, "|".join(rule.patterns)))[:60]
    if len(rule.patterns) == 1:
        return "rk.mock_called(%r, min_count=%d, ok_only=%r, name=%r)" % (rule.patterns[0], rule.min_count, rule.ok_only, name)
    return "rk.mock_called_any(%r, min_count=%d, ok_only=%r, name=%r)" % (list(rule.patterns), rule.min_count, rule.ok_only, name)


def _mention_line(i: int, rule: MentionRule) -> str:
    name = ("必须提到 %d:%s" % (i, "|".join(rule.terms)))[:60]
    func = "answer_matches" if rule.regex else "answer_mentions"
    return "rk.%s(%r, min_hits=1, name=%r)" % (func, list(rule.terms), name)


def gates_py(scene: str, gates: Gates) -> str:
    chars = "" if gates.min_answer_chars == 20 else "min_answer_chars=%d, " % gates.min_answer_chars
    lines = ["# 硬门槛(gates/reward.toml:all-pass):任何一条不过,本题 reward = 0。",
             "# " + GENERATED.format(scene=scene) + "(gates.yaml)。",
             "import pathlib", "import sys", "",
             "sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))",
             "import gsdb_rk  # noqa: E402,F401", "import gsdb_rk_db  # noqa: E402"]
    if gates.inspect is not None:
        lines.append("import gsdb_rk_inspect  # noqa: E402,F401  巡检题的门槛(零反问、落盘、状态注释)")
    if gates.wl_gates is not None:
        lines.append("import gsdb_rk_wl  # noqa: E402,F401  WL 题的门槛(白名单取数与申请)")
    lines += ["", "import rewardkit as rk  # noqa: E402", "",
              'gsdb_rk_db.standard_gates("replay", %squestion_class="%s")   # 不改库(回放:没成功执行可写脚本、没有禁用命令)、'
              "不查 ASP、不泄露、有最终回答、按类限时" % (chars, gates.question_class)]
    if gates.inspect is not None:
        lines += scene_inspect.gate_lines(gates.inspect.expect)
    if gates.must_call:
        lines += ["# must_call_scripts:中间件必须调到的脚本"] + [_call_line(i, r) for i, r in enumerate(gates.must_call, 1)]
    if gates.must_mention:
        lines += ["# must_mention:回答必须提到的对象"] + [_mention_line(i, r) for i, r in enumerate(gates.must_mention, 1)]
    lines += scene_forbidden.gate_lines(gates.forbidden)
    if gates.wl_gates is not None:
        lines += scene_wl.gate_lines(gates.wl_gates)
    return "\n".join(lines) + "\n"


def _toml_text(text: str) -> str:
    """放进 task.toml 双引号字符串里的值(模板里已有引号)。"""
    return text.replace("\\", "\\\\").replace('"', '\\"')


def task_toml(scene: str, task_name: str, gates: Gates, variant: str = "") -> str:
    extra = 'scenario = "%s"\n' % _toml_text(scene)
    if gates.field_issue:
        extra += 'field_issue = "%s"\n' % _toml_text(gates.field_issue)
    if gates.inspect is not None:
        extra += scene_inspect.task_meta(variant, TASK_PREFIX + scene if variant else "")
    args = argparse.Namespace(
        name=task_name, desc=_toml_text(gates.desc), keywords=",".join(gates.keywords), category=_toml_text(gates.category),
        conn="replay", question_class=gates.question_class, compare=False, agent_timeout=gates.agent_timeout)
    return new_task.task_toml_text(args, extra_meta=extra)


def compose_yaml(scene: str, task_name: str, gates: Gates) -> str:
    args = argparse.Namespace(conn="replay", name=task_name, scenario=scene, mock_flags=gates.mock_flags,
                              wl=gates.wl, wl_drop=gates.wl_drop, extra_pg_conf="", inspect=gates.inspect is not None,
                              wl_extra=gates.wl_extra, wl_cmd=gates.wl_cmd)
    return "# " + GENERATED.format(scene=scene) + "。\n" + new_task.compose_text(args)


def oracle_files(scene_dir: Path, variant: str = "") -> tuple[str, str]:
    """场景目录有标准解就照搬(巡检变体优先用 oracle-<变体>/,见 scene_inspect.oracle_source),没有就给骨架(登录主库 + 待补)。"""
    source = scene_inspect.oracle_source(scene_dir, variant)
    solve, answer = source / "solve.sh", source / "answer.md"
    if solve.is_file() and answer.is_file():
        return solve.read_text(encoding="utf-8"), answer.read_text(encoding="utf-8")
    skeleton = ("# 标准解骨架(%s;场景目录放 oracle/solve.sh 与 oracle/answer.md 后重新生成即替换)\n"
                "# 一行一条技能命令,{session} 换成登录得到的会话句柄\n%s\n"
                "# TODO 按 gates.yaml 的 must_call_scripts 补上该跑的技能命令\n" % (GENERATED.format(scene=scene_dir.name), LOGIN))
    return skeleton, "TODO 标准回答(写法见 scenarios/README.md「标准解」)\n"


def task_name_of(scene: str, variant: str = "") -> str:
    return TASK_PREFIX + scene + ("-" + variant if variant else "")


def prompt_text(scene_dir: Path, variant: str = "") -> str:
    """题目的 instruction.md:诊断题是题面原文;巡检题是触发报文模板(占位符留着,inspect-run.sh 发题时渲染)。"""
    if not is_inspect(scene_dir):
        return (scene_dir / "instruction.md").read_text(encoding="utf-8")
    text = (scene_dir / scene_inspect.TRIGGER_FILE).read_text(encoding="utf-8")
    return scene_inspect.variant_trigger(text, variant) if variant else text


def reference_text(scene_dir: Path, variant: str = "") -> str:
    text = (scene_dir / "reference.md").read_text(encoding="utf-8")
    return scene_inspect.variant_reference(scene_dir, text, variant, task_name_of(scene_dir.name)) if variant else text


def variant_gates(gates: Gates, variant: str) -> Gates:
    """变体的门槛:只换 expect(L0 的告警核实结论改为 n/a),其余照旧。"""
    if not variant:
        return gates
    expect = scene_inspect.variant_expect(gates.inspect.expect, variant)
    return replace(gates, inspect=replace(gates.inspect, expect=expect))


def build_files(scene_dir: Path, gates: Gates, variant: str = "") -> dict[str, str]:
    """要写的文件(题目目录内相对路径 → 内容)。纯函数,不碰磁盘上的题目目录。variant:巡检题的变体(L0)。"""
    scene, task_name = scene_dir.name, task_name_of(scene_dir.name, variant)
    gates = variant_gates(gates, variant)
    solve, answer = oracle_files(scene_dir, variant)
    quality = new_task.QUALITY.replace("# TODO 本题特有的软检查\n",
                                       "# 软检查只有公共项;质量分的主体是评委对照参考答案(" + GENERATED.format(scene=scene) + ")\n")
    judge = new_task.judge_text("replay")
    files = {}
    if gates.wl_gates is not None:
        judge = scene_wl.judge_text(judge, gates.wl_gates.judge)
        world = load_yaml(scene_dir / "world.yaml") or {}
        files[scene_wl.BODIES_FILE] = scene_wl.bodies_json(world, scene_dir, ROOT, load_yaml)
    return {
        **files,
        "task.toml": task_toml(scene, task_name, gates, variant),
        "instruction.md": prompt_text(scene_dir, variant),
        "environment/docker-compose.yaml": compose_yaml(scene, task_name, gates),
        "tests/gates/checks.py": gates_py(scene, gates),
        "tests/gates/reward.toml": '[scoring.checks]\naggregation = "all-pass"\n',
        "tests/quality/checks.py": quality,
        "tests/quality/judge.toml": judge,
        "tests/reference.md": reference_text(scene_dir, variant),
        "oracle/solve.sh": solve,
        "oracle/answer.md": answer,
    }


def verify_files(files: dict[str, str]) -> None:
    """生成物自检:task.toml 能解析、compose 是映射、gates 能编译。不过就不落盘。"""
    try:
        tomllib.loads(files["task.toml"])
        tomllib.loads(files["tests/quality/judge.toml"])
        compile(files["tests/gates/checks.py"], "tests/gates/checks.py", "exec")
    except (tomllib.TOMLDecodeError, SyntaxError) as exc:
        raise SceneError("生成物自检不过:%s" % exc) from exc
    if not isinstance(load_yaml_text(files["environment/docker-compose.yaml"]), dict):
        raise SceneError("生成的 docker-compose.yaml 不是映射")


def load_yaml_text(text: str):
    import yaml

    return yaml.safe_load(text)


def _generated_here(task_dir: Path, scene: str) -> bool:
    try:
        meta = tomllib.loads((task_dir / "task.toml").read_text(encoding="utf-8")).get("metadata", {})
    except (OSError, tomllib.TOMLDecodeError):
        return False
    return meta.get("conn") == "replay" and meta.get("scenario") == scene


def _writable(task_dir: Path, scene: str, force: bool) -> None:
    if task_dir.exists() and not force:
        raise SceneError("已存在,不覆盖:%s(重新生成加 --force)" % task_dir)
    if task_dir.exists() and not _generated_here(task_dir, scene):
        raise SceneError("%s 不是本脚本从 scenarios/%s 生成的回放题,--force 也不覆盖" % (task_dir, scene))


def _write(task_dir: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = task_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        path.chmod(0o644)


def generate_all(scene: str, root: Path = ROOT, force: bool = False) -> tuple[list[Path], list[str]]:
    """校验场景目录并生成题目目录(巡检题连同 variants),返回 (题目目录列表,原题在前, 警告)。
    先把每个目录的文件都生成、自检完,再一起落盘:有一个不过就一个都不写。"""
    scene_dir = root / "scenarios" / scene
    if not scene_dir.is_dir():
        raise SceneError("没有场景目录 %s" % scene_dir)
    gates, warnings = check_scene(scene_dir, root)
    variants = ("",) + (gates.inspect.variants if gates.inspect is not None else ())
    plan = [(root / "tasks" / task_name_of(scene, v), build_files(scene_dir, gates, v)) for v in variants]
    for task_dir, files in plan:
        _writable(task_dir, scene, force)
        verify_files(files)
    for task_dir, files in plan:
        _write(task_dir, files)
    return [task_dir for task_dir, _files in plan], warnings


def generate(scene: str, root: Path = ROOT, force: bool = False) -> tuple[Path, list[str]]:
    """校验场景目录并生成题目目录,返回 (原题的题目目录, 警告);巡检题的变体一并生成。"""
    dirs, warnings = generate_all(scene, root, force)
    return dirs[0], warnings


def scene_ids(root: Path) -> list[str]:
    """--all:scenarios/ 下的题(跳过 _ 开头的目录)。"""
    base = root / "scenarios"
    return sorted(p.name for p in base.iterdir() if p.is_dir() and not p.name.startswith("_")) if base.is_dir() else []


def run_one(scene: str, root: Path, force: bool, check_only: bool) -> bool:
    try:
        if check_only:
            _gates, warnings = check_scene(root / "scenarios" / scene, root)
            done = "校验通过 scenarios/%s" % scene
        else:
            task_dirs, warnings = generate_all(scene, root, force)
            done = "已生成 %s" % "、".join(str(d.relative_to(root)) for d in task_dirs)
    except SceneError as exc:
        print("scenarios/%s 有问题:\n  %s" % (scene, str(exc).replace("\n", "\n  ")), file=sys.stderr)
        return False
    for w in warnings:
        print("  提醒(%s):%s" % (scene, w), file=sys.stderr)
    print(done)
    return True


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("scenes", nargs="*", help="场景目录名(scenarios/<题号>)")
    ap.add_argument("--all", action="store_true", help="scenarios/ 下所有题(跳过 _ 开头的目录)")
    ap.add_argument("--force", action="store_true", help="题目目录已存在时重新生成(只覆盖本脚本生成过的回放题)")
    ap.add_argument("--check", action="store_true", help="只校验场景目录,不生成")
    args = ap.parse_args(argv)
    scenes = scene_ids(ROOT) if args.all else args.scenes
    if not scenes:
        ap.error("给场景目录名,或 --all")
    results = [run_one(s, ROOT, args.force, args.check) for s in scenes]
    if not args.check and any(results):
        print("接着:bin/sync_lib.sh 同步公共件(run.sh / oracle_check.sh 开跑前会自动做),"
              "python3 bin/catalog.py --check && python3 bin/catalog.py > TASKS.md")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
