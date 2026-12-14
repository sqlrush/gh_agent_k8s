"""回放冒烟的可选核对:首诊「评估：」行的时段要和登记的故障时段有交集(bin/replay_smoke.py 调用)。

为什么要有:oracle_check 用的是绝对时刻,查不出「N 小时前」按容器本机时钟、不按库此刻换算这类问题 ——
对齐显示钟点后,整段评估时段会错开几个小时,首诊照样跑完、不报错。

故障时段登记在世界剧本(scenarios/<题号>/world.yaml)顶层,写法同剧本里的时刻(T-40m、D-1 15:08:00):
    fault_window: {from: 'D-1 15:08:00', to: 'D-1 15:21:00'}      # to 不写 = 到提问时还没结束
没登记、也没在命令行用 --fault-window 给,就跳过这项核对。只是评测侧的标注:mock 不读它,交付镜像打包时去掉。

核对口径:首诊输出里每一行「评估：<起> ~ <止>」—— 起止是时刻(YYYY-MM-DD HH:MM[:SS])时,[起, 止] 与故障时段
要有交集;「now ~ now」按这条命令开始时的显示钟点算;起止是快照号的认不出钟点,记成提示、不算失败。
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import re
from pathlib import Path
from typing import NamedTuple, Optional

import yaml

KEY = "fault_window"
EVAL_LINE = re.compile(r"评估：\s*(\S[^｜\n]*?)\s*~\s*(\S[^｜\n]*?)\s*(?:｜|$)", re.M)
FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M")
SHOW = "%Y-%m-%d %H:%M:%S"


class WindowError(ValueError):
    """登记的故障时段写法不对。"""


class Window(NamedTuple):
    begin: dt.datetime
    end: Optional[dt.datetime]      # None = 到提问时还没结束

    def text(self) -> str:
        return "%s ~ %s" % (self.begin.strftime(SHOW), self.end.strftime(SHOW) if self.end else "仍在持续")


def _timespec(agent: Path):
    """回放 mock 的时刻写法解析(只依赖标准库,按文件载入,不导入整个 mock 包)。"""
    path = agent / "grmp_middleware" / "grmp_mock" / "replay" / "timespec.py"
    spec = importlib.util.spec_from_file_location("_smoke_timespec", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _world(path: Path) -> dict:
    return (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.is_file() else {}


def registered(scene: Path) -> Optional[tuple]:
    """世界剧本里登记的 (from, to);没登记给 None。"""
    spec = _world(scene / "world.yaml").get(KEY)
    if spec is None:
        return None
    if not isinstance(spec, dict) or "from" not in spec or set(spec) - {"from", "to"}:
        raise WindowError("%s 要写成 {from: …, to: …}(to 可省),实际 %r" % (KEY, spec))
    return spec["from"], spec.get("to")


def question_clock(scene: Path, base: Path) -> Optional[str]:
    """T 在剧本里的钟点:本题没写就取统一环境的(D 写法换算要用)。"""
    clock = _world(scene / "world.yaml").get("question_clock")
    return clock if clock is not None else _world(base / "world.yaml").get("question_clock")


def from_cli(text: str) -> tuple:
    """--fault-window 'D-1 15:08:00,D-1 15:21:00'(逗号后留空 = 仍在持续)。"""
    parts = [p.strip() for p in text.split(",")]
    if len(parts) != 2 or not parts[0]:
        raise WindowError("--fault-window 写成「起,止」,如 'D-1 15:08:00,D-1 15:21:00' 或 'T-40m,'")
    return parts[0], parts[1] or None


def resolve(spec: tuple, clock: Optional[str], shown_t: dt.datetime, agent: Path) -> Window:
    """(from, to) 按剧本写法换算成显示钟点:显示的 T + 相对 T 的秒数。"""
    ts = _timespec(agent)
    try:
        begin = shown_t + dt.timedelta(seconds=ts.at(spec[0], clock))
        end = None if spec[1] in (None, "") else shown_t + dt.timedelta(seconds=ts.at(spec[1], clock))
    except ts.TimeSpecError as exc:
        raise WindowError("故障时段写法认不出:%s" % exc) from None
    if end is not None and end < begin:
        raise WindowError("故障时段止早于起:%r" % (spec,))
    return Window(begin, end)


def _moment(text: str, now: dt.datetime) -> Optional[dt.datetime]:
    if text.strip().lower() == "now":
        return now
    for fmt in FORMATS:
        try:
            return dt.datetime.strptime(text.strip(), fmt)
        except ValueError:
            continue
    return None


def check(output: str, window: Window, now: dt.datetime) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(问题, 提示):每行「评估：」与故障时段比;now 是这条命令开始时的显示钟点(不带时区)。"""
    problems, notes = [], []
    for m in EVAL_LINE.finditer(output):
        begin, end = _moment(m.group(1), now), _moment(m.group(2), now)
        if begin is None or end is None:
            notes.append("评估时段 %s ~ %s 不是钟点(快照号等),没核对故障时段" % (m.group(1), m.group(2)))
            continue
        fault_end = window.end or max(now, window.begin)
        if end < window.begin or begin > fault_end:
            problems.append("首诊评估时段 %s ~ %s 与登记的故障时段 %s 没有交集"
                            % (begin.strftime(SHOW), end.strftime(SHOW), window.text()))
    return tuple(problems), tuple(notes)
