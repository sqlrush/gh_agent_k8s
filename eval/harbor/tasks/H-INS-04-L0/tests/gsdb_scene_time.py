"""回放题(场景时钟)的时刻占位符:参考答案 / 标准回答里写 {{T-40m}},验证阶段按锚点渲染成真实时刻。

正本在 eval/harbor/lib/,bin/sync_lib.sh 同步到各题 tests/。只用标准库(验证器 venv、被测容器、宿主机都能跑),
没有导入期副作用(rewardkit 会按文件导入 tests/ 下的每个 .py)。

回放 mock 启动时把提问时刻 T 写进共享卷(锚点文件,被测容器只读挂在 /var/eval/share):

    {"anchor_epoch": 1765242425.0, "anchor_local": "2026-12-09 09:03:25", "tz": "Asia/Shanghai",
     "real_epoch": 1765290125.0, "display_offset_s": -47700.0, "question_clock": "09:00:00"}

anchor_epoch 是模型看到的 T(显示钟点):2026-12-09 起 mock 默认把显示钟点对齐到当天的题面钟点 question_clock,
显示钟点 = 真实时刻 + display_offset_s(15 分钟的整数倍,real_epoch 是 T 的真实时刻);关掉对齐时偏移为 0,
anchor_epoch = real_epoch(旧锚点文件只有前三项,同样按显示钟点读)。之后场景时钟与真实时钟 1:1 推进,
显示的 T 与题面钟点最多差 7.5 分钟,所以参考答案里的时刻仍只写相对 T 的占位符:

    {{T}}  {{T-40m}}  {{T+5m}}  {{T-8h29m53s}}  {{T-1d2h}}      单位 d / h / m / s,按 d→h→m→s 的顺序组合

渲染成东八区的 HH:MM:SS;与 T 不在同一天的带日期 MM-DD HH:MM:SS。写法不对的占位符(如 {{T-5x}}、{{T-1.5h}})
直接报错 —— 宁可让验证器出错,也不把没渲染的占位符交给评委。

    python3 gsdb_scene_time.py <源文件> <输出文件> [--anchor 锚点文件]   test.sh 用:渲染参考答案给评委
    python3 gsdb_scene_time.py --check <文件>...                          只校验占位符写法(bin/scene_task.py 生成时也校验)

标准解(oracle/solve.sh)里的 $(date -d '-15 min' '+%Y-%m-%d %H:%M') 由 expand_dates 按显示钟点的此刻展开
(display_now):被测容器的时钟是真实时间,对齐后与库里的钟点差 display_offset_s,不能交给容器的 date。
bin/oracle_run.py(容器里)与 bin/replay_smoke.py(本机)共用这一份。
"""
from __future__ import annotations

import datetime as _dt
import json
import re
import shlex
import sys
import time as _time
from pathlib import Path

ANCHOR_FILE = Path("/var/eval/share/replay-anchor.json")
TZ_NAME = "Asia/Shanghai"
SHANGHAI = _dt.timezone(_dt.timedelta(hours=8), TZ_NAME)   # 1991 年起无夏令时,固定 +08:00,不依赖 tzdata
# 凡是 {{T…}} 形状的都算占位符候选(写法不对的要报出来);{{re:…}}、{{Total}} 不算
CANDIDATE = re.compile(r"\{\{\s*T\b[^{}]*\}\}")
PLACEHOLDER = re.compile(r"\{\{\s*T\s*(?:([+-])\s*((?:\d+d)?(?:\d+h)?(?:\d+m)?(?:\d+s)?))?\s*\}\}")
_UNIT_PART = re.compile(r"(\d+)([dhms])")
_UNIT_S = {"d": 86400, "h": 3600, "m": 60, "s": 1}
EXAMPLES = "{{T}}、{{T-40m}}、{{T+5m}}、{{T-8h29m53s}}"


class SceneTimeError(ValueError):
    """占位符写法不对,或锚点文件读不到。"""


def offset_seconds(token: str) -> int:
    """一个占位符(整个 {{…}})→ 相对 T 的秒数,T 之前为负。"""
    m = PLACEHOLDER.fullmatch(token.strip())
    if not m or (m.group(1) and not m.group(2)):
        raise SceneTimeError("认不出的时刻占位符 %s(例:%s)" % (token, EXAMPLES))
    if not m.group(1):
        return 0
    total = sum(int(n) * _UNIT_S[u] for n, u in _UNIT_PART.findall(m.group(2)))
    return total if m.group(1) == "+" else -total


def placeholders(text: str) -> list[str]:
    """文本里所有占位符候选(原文,按出现顺序)。"""
    return [m.group(0) for m in CANDIDATE.finditer(text)]


def check(text: str) -> list[str]:
    """文本里写法不对的占位符的报错说明;空表示都对。"""
    bad = []
    for token in placeholders(text):
        try:
            offset_seconds(token)
        except SceneTimeError as exc:
            bad.append(str(exc))
    return bad


def load_anchor(path: Path = ANCHOR_FILE) -> _dt.datetime:
    """锚点文件 → T 对应的真实时刻(东八区,带时区)。"""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        epoch = float(data["anchor_epoch"])
        tz = data.get("tz") or TZ_NAME
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise SceneTimeError("读不到锚点文件 %s:%s" % (path, exc)) from exc
    if tz != TZ_NAME:
        raise SceneTimeError("锚点文件的时区 %r 不支持(回放统一按 %s)" % (tz, TZ_NAME))
    return _dt.datetime.fromtimestamp(epoch, SHANGHAI)


def format_moment(moment: _dt.datetime, anchor: _dt.datetime) -> str:
    """与 T 同一天写 HH:MM:SS,跨天写 MM-DD HH:MM:SS(秒以下截掉,与回放 mock 输出的时刻一致)。"""
    local, base = moment.astimezone(SHANGHAI), anchor.astimezone(SHANGHAI)
    return local.strftime("%H:%M:%S" if local.date() == base.date() else "%m-%d %H:%M:%S")


def render(text: str, anchor: _dt.datetime) -> str:
    """把文本里的占位符换成真实时刻;有写法不对的占位符就报错,一处都不换。"""
    bad = check(text)
    if bad:
        raise SceneTimeError(";".join(bad))
    return CANDIDATE.sub(
        lambda m: format_moment(anchor + _dt.timedelta(seconds=offset_seconds(m.group(0))), anchor), text)


def render_file(src: Path, dst: Path, anchor_path: Path = ANCHOR_FILE) -> int:
    """渲染 src 写到 dst,返回渲染了几处。没有占位符时原样复制,不要求锚点文件(诊断题照常)。"""
    text = Path(src).read_text(encoding="utf-8")
    count = len(placeholders(text))
    out = render(text, load_anchor(anchor_path)) if count else text
    Path(dst).parent.mkdir(parents=True, exist_ok=True)
    Path(dst).write_text(out, encoding="utf-8")
    return count


def display_now(path: Path = ANCHOR_FILE, now_epoch: float | None = None) -> _dt.datetime | None:
    """显示钟点的此刻(东八区,带时区)= 真实此刻 + 锚点文件的 display_offset_s;没有锚点文件(非回放题)返回 None。"""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        offset = float(data.get("display_offset_s") or 0.0)
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    real = _time.time() if now_epoch is None else float(now_epoch)
    return _dt.datetime.fromtimestamp(real + offset, SHANGHAI)


DATE_SUB = re.compile(r"\$\(\s*date\s+([^()]*?)\s*\)")
LEFTOVER_DATE = re.compile(r"\bdate\s+(?:-d|--date)")
REL_ITEM = re.compile(r"([+-]?)\s*(\d+)\s*(sec|second|min|minute|hour|day|week)s?\b(\s+ago)?")
UNIT_SECONDS = {"sec": 1, "second": 1, "min": 60, "minute": 60, "hour": 3600, "day": 86400, "week": 604800}
DATE_WORDS = {"now": 0, "today": 0, "yesterday": -86400, "tomorrow": 86400}


def relative_seconds(spec: str) -> int:
    """GNU date -d 的相对写法 → 秒:'-25 hour'、'50 min ago'、'-1 day -2 hours'、'yesterday'、'now'。"""
    text = spec.strip().lower()
    if text in DATE_WORDS:
        return DATE_WORDS[text]
    total, pos = 0, 0
    for m in REL_ITEM.finditer(text):
        if text[pos:m.start()].strip():
            break
        sign = -1 if m.group(1) == "-" else 1
        total += (-sign if m.group(4) else sign) * int(m.group(2)) * UNIT_SECONDS[m.group(3)]
        pos = m.end()
    if pos == 0 or text[pos:].strip():
        raise SceneTimeError("date -d %r:只支持相对写法(-25 hour、50 min ago、-1 day -2 hours、yesterday、now)" % spec)
    return total


def date_value(args: str, now: _dt.datetime) -> str:
    """$(date …) 的参数(-d / --date 与 +格式)→ 展开后的文本。"""
    spec, fmt = "now", None
    argv = shlex.split(args)
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in ("-d", "--date") and i + 1 < len(argv):
            spec, i = argv[i + 1], i + 2
            continue
        if arg.startswith("--date="):
            spec = arg[len("--date="):]
        elif arg.startswith("-d") and len(arg) > 2:
            spec = arg[2:]
        elif arg.startswith("+"):
            fmt = arg[1:]
        else:
            raise SceneTimeError("$(date %s):不认识的参数 %r(只支持 -d / --date 与 +格式)" % (args, arg))
        i += 1
    if fmt is None:
        raise SceneTimeError("$(date %s):要写 +格式" % args)
    return (now + _dt.timedelta(seconds=relative_seconds(spec))).strftime(fmt)


def expand_dates(cmd: str, now: _dt.datetime) -> str:
    """把命令里的 $(date …) 按 now 展开;还剩 date -d 就报错,不交给 date 命令去算真实时钟。"""
    out = DATE_SUB.sub(lambda m: date_value(m.group(1), now), cmd)
    if LEFTOVER_DATE.search(out):
        raise SceneTimeError("有没展开的 date -d(只支持 $(date -d '…' '+格式') 这种写法):%s" % cmd.splitlines()[0])
    return out


def _check_files(paths: list[str]) -> int:
    problems = ["%s: %s" % (p, msg) for p in paths for msg in check(Path(p).read_text(encoding="utf-8"))]
    for line in problems:
        print(line, file=sys.stderr)
    return 1 if problems else 0


def main(argv: list[str]) -> int:
    args = list(argv)
    if args[:1] == ["--check"]:
        return _check_files(args[1:])
    anchor = ANCHOR_FILE
    if "--anchor" in args:
        i = args.index("--anchor")
        anchor, args = (Path(args[i + 1]) if i + 1 < len(args) else None), args[:i] + args[i + 2:]
    if len(args) != 2 or anchor is None:
        print("用法:gsdb_scene_time.py <源文件> <输出文件> [--anchor 锚点文件] | --check <文件>...", file=sys.stderr)
        return 2
    try:
        count = render_file(Path(args[0]), Path(args[1]), anchor)
    except (OSError, SceneTimeError) as exc:
        print("时刻占位符渲染失败:%s" % exc, file=sys.stderr)
        return 1
    if count:
        print("已按锚点 %s 渲染 %d 处时刻占位符 → %s" % (anchor, count, args[1]), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
