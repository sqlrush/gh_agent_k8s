"""巡检题(v1.7.0)的触发报文:场景目录的 trigger.json 写占位符,发题时按回放锚点渲染成东八区绝对时刻。

正本在 eval/harbor/lib/;三处用同一份:
  * bin/scene_task.py 生成题目时校验(check_template)、生成 L0 变体的报文(l0_template);
  * 被测容器里的 /opt/eval/inspect-run.sh 发题前渲染(env/build.sh 构建评测镜像时把本文件与 gsdb_scene_time.py
    拷进 /opt/eval/);
  * bin/sync_lib.sh 也会把它同步进各题 tests/(rewardkit 会导入 tests/ 下的每个 .py:本文件没有导入期副作用)。
只用标准库。

占位符(只能出现在 JSON 字符串里;渲染后一个 {{ 都不能剩):

    {{T}}  {{T-10m}}  {{T-4h}}  {{T+5m}}        相对提问时刻 T,写法同参考答案(gsdb_scene_time.py)
                                                → 2026-12-11 09:35:12+08:00(东八区,到秒)
    {{D0}}  {{D-1}}                             T 所在日期 / 前一天 → 20261211(批次号、单号里用,如 DAILY-{{D0}})
    {{D0 06:00}}  {{D-2 16:12:40}}              某天的某个钟点 → 2026-12-11 06:00:00+08:00

时刻写成「日期 空格 时分秒 +08:00」:带上时区,而且前 19 个字符就是巡检编排解析告警时刻用的 %Y-%m-%d %H:%M:%S。

    python3 gsdb_inspect_trigger.py render --anchor 锚点 --template 模板文件 --out 输出文件
    python3 gsdb_inspect_trigger.py title 渲染后的报文              打印会话标题(报文的 ref;没有就空)
    python3 gsdb_inspect_trigger.py session opencode 输出文件       打印 JSON 事件流里的第一个会话 ID
    python3 gsdb_inspect_trigger.py wait-folder --nas 目录 --session 会话ID [--timeout 秒]
                                                                    等这次巡检的落盘子文件夹出现,打印 <日期>/<名字>
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import re
import sys
import time
from pathlib import Path
from runpy import run_path

_scene_time = run_path(str(Path(__file__).with_name("gsdb_scene_time.py")))
SHANGHAI = _scene_time["SHANGHAI"]
SceneTimeError = _scene_time["SceneTimeError"]

T_CANDIDATE = _scene_time["CANDIDATE"]
D_CANDIDATE = re.compile(r"\{\{\s*D[^A-Za-z{}][^{}]*\}\}")
D_PLACEHOLDER = re.compile(r"\{\{\s*D\s*(0|[+-]\d{1,3})(?:\s+(\d{1,2}):(\d{2})(?::(\d{2}))?)?\s*\}\}")
LEFTOVER = re.compile(r"\{\{[^{}]*\}\}|\{\{")
MOMENT_FORMAT = "%Y-%m-%d %H:%M:%S%z"
DATE_FORMAT = "%Y%m%d"
D_EXAMPLES = "{{D0}}、{{D-1}}、{{D0 06:00}}、{{D-2 16:12:40}}"
# 设计 §2.1 的触发字段(与 agent/common/inspect/trigger.py 的 TOP_KEYS 同一份;单测核对两边一致)
TOP_KEYS = ("instance", "db", "text", "alert", "window", "hints", "source", "ref", "deadline_s")
SESSION_TAIL = 6       # 落盘子文件夹名以会话 ID 后 6 位结尾(agent/common/inspect/naming.py 的 SESSION_TAIL)
DATE_DIR = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class TriggerTemplateError(ValueError):
    """trigger.json 写得不对(占位符、JSON、缺实例)。"""


# ---------------------------------------------------------------- 渲染
def _moment_text(moment: _dt.datetime) -> str:
    text = moment.astimezone(SHANGHAI).strftime(MOMENT_FORMAT)
    return text[:-2] + ":" + text[-2:]          # +0800 → +08:00


def _d_value(token: str, anchor: _dt.datetime) -> str:
    m = D_PLACEHOLDER.fullmatch(token.strip())
    if not m:
        raise TriggerTemplateError("认不出的日期占位符 %s(例:%s)" % (token, D_EXAMPLES))
    day = anchor.astimezone(SHANGHAI).date() + _dt.timedelta(days=int(m.group(1)))
    if m.group(2) is None:
        return day.strftime(DATE_FORMAT)
    hour, minute, second = int(m.group(2)), int(m.group(3)), int(m.group(4) or 0)
    if hour > 23 or minute > 59 or second > 59:
        raise TriggerTemplateError("日期占位符 %s 的钟点不对" % token)
    return _moment_text(_dt.datetime.combine(day, _dt.time(hour, minute, second), SHANGHAI))


def _t_value(token: str, anchor: _dt.datetime) -> str:
    try:
        seconds = _scene_time["offset_seconds"](token)
    except SceneTimeError as exc:
        raise TriggerTemplateError(str(exc)) from exc
    return _moment_text(anchor + _dt.timedelta(seconds=seconds))


def render(text: str, anchor: _dt.datetime) -> str:
    """把模板里的占位符换成东八区绝对时刻;有写错的、换完还剩 {{ 的、换完不是 JSON 对象的,一律报错。"""
    out = T_CANDIDATE.sub(lambda m: _t_value(m.group(0), anchor), text)
    out = D_CANDIDATE.sub(lambda m: _d_value(m.group(0), anchor), out)
    left = LEFTOVER.search(out)
    if left:
        raise TriggerTemplateError("认不出的占位符 %s(时刻写 {{T-10m}},日期写 {{D0}})" % left.group(0))
    parse_trigger(out)
    return out


def parse_trigger(text: str) -> dict:
    """渲染后的报文 → 对象;要求是 JSON 对象且 instance 是非空字符串。"""
    try:
        obj = json.loads(text)
    except ValueError as exc:
        raise TriggerTemplateError("trigger.json 不是合法的 JSON:%s" % exc) from exc
    if not isinstance(obj, dict):
        raise TriggerTemplateError("trigger.json 应是 JSON 对象,收到 %s" % type(obj).__name__)
    instance = obj.get("instance")
    if not isinstance(instance, str) or not instance.strip():
        raise TriggerTemplateError("trigger.json 必须写 instance(实例名或 IP):巡检唯一的必填项")
    return obj


def check_template(text: str) -> tuple[list[str], list[str]]:
    """(错误, 提醒):按一个固定锚点试渲染一遍;不认识的顶层字段只提醒(巡检编排会按「字段名写错」拒收)。"""
    probe = _dt.datetime(2026, 12, 11, 9, 0, 0, tzinfo=SHANGHAI)
    try:
        obj = parse_trigger(render(text, probe))
    except TriggerTemplateError as exc:
        return [str(exc)], []
    unknown = sorted(set(obj) - set(TOP_KEYS))
    warnings = ["trigger.json 有巡检不认识的字段 %s(可用:%s)" % (unknown, " / ".join(TOP_KEYS))] if unknown else []
    return [], warnings


def l0_template(text: str) -> str:
    """L0 变体的报文:只留 instance(设计 §4.1)。"""
    obj = parse_trigger(text)
    return json.dumps({"instance": obj["instance"]}, ensure_ascii=False) + "\n"


def session_title(trigger: dict) -> str:
    """发题时的会话标题:报文的 ref(落盘子文件夹名里的「会话标题」一段);没有 ref 就不传标题。"""
    ref = trigger.get("ref")
    return ref.strip() if isinstance(ref, str) else ""


# ---------------------------------------------------------------- 发题辅助(inspect-run.sh 用)
def first_session_id(lines: list[str]) -> str:
    """opencode run --format json 的事件流 → 第一个 sessionID;没有返回空串。"""
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        sid = event.get("sessionID") if isinstance(event, dict) else None
        if isinstance(sid, str) and sid:
            return sid
    return ""


def find_folder(nas: Path, session_id: str) -> str:
    """NAS 上属于这个会话的落盘子文件夹(<日期>/<名字>,名字以 _<会话 ID 后 6 位> 结尾);没有返回空串。"""
    tail = "_" + session_id[-SESSION_TAIL:]
    if not session_id or not nas.is_dir():
        return ""
    for day in sorted(p for p in nas.iterdir() if p.is_dir() and DATE_DIR.match(p.name)):
        for child in sorted(day.iterdir()):
            if child.is_dir() and child.name.endswith(tail):
                return "%s/%s" % (day.name, child.name)
    return ""


def wait_folder(nas: Path, session_id: str, timeout_s: float, poll_s: float = 1.0) -> str:
    deadline = time.monotonic() + max(0.0, timeout_s)
    while True:
        found = find_folder(nas, session_id)
        if found or time.monotonic() >= deadline:
            return found
        time.sleep(poll_s)


def _cli(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="巡检题触发报文:渲染、会话标题、会话 ID、等落盘")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("render")
    p.add_argument("--anchor", type=Path, default=_scene_time["ANCHOR_FILE"])
    p.add_argument("--template", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    sub.add_parser("title").add_argument("file", type=Path)
    sub.add_parser("session").add_argument("file", type=Path)
    p = sub.add_parser("wait-folder")
    p.add_argument("--nas", type=Path, required=True)
    p.add_argument("--session", required=True)
    p.add_argument("--timeout", type=float, default=60.0)
    a = ap.parse_args(argv)
    if a.cmd == "render":
        a.out.write_text(render(a.template.read_text(encoding="utf-8"), _scene_time["load_anchor"](a.anchor)),
                         encoding="utf-8")
    elif a.cmd == "title":
        print(session_title(parse_trigger(a.file.read_text(encoding="utf-8"))))
    elif a.cmd == "session":
        print(first_session_id(a.file.read_text(encoding="utf-8", errors="replace").splitlines()))
    else:
        found = wait_folder(a.nas, a.session, a.timeout)
        print(found)
        return 0 if found else 1
    return 0


def main(argv: list[str]) -> int:
    try:
        return _cli(argv)
    except (OSError, TriggerTemplateError, SceneTimeError) as exc:
        print("巡检触发报文:%s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
