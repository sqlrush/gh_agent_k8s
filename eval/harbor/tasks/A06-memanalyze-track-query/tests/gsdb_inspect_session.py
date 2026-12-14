"""巡检题发题后的「等收尾」(env/inspect-run.sh 调;构建巡检评测镜像时拷进 /opt/eval/,bin/sync_lib.sh 也会同步进各题 tests/,
没有导入期副作用)。只用标准库。

opencode run --attach 在会话第一次空闲时就退出,而巡检收尾时智能体可能再写一轮(状态与台账核对不上时被要求重写)——
那一轮不在 run 的事件流里,Harbor 按事件流(opencode.txt)转出的轨迹就停在中间态。这里按部署说明的「判断结束」规则
再取一次会话消息:

    最后一条是助手消息、info.time.completed 有值、正文最后一行是 <!-- inspect-status {…} -->,
    隔 settle 秒(默认 5)再取一次,消息条数不变 —— 才算结束。

结束后把事件流里没有的步骤(按 step-finish 的 part ID 认)照 `opencode run --format json` 的事件形状补打到标准输出
(inspect-run.sh 的标准输出就是 opencode.txt),Harbor 照常转轨迹。最后一条是错误(超时被中止,「已中止」)时不等:
兜底正文只写在 NAS 上,判分以 NAS 为准。

    python3 gsdb_inspect_session.py follow --url http://127.0.0.1:4096 --session ses_… --events run 的事件流文件
                                            [--timeout 180] [--settle 5] [--record 结果.json]
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable

STATUS_LINE = re.compile(r"^<!-- inspect-status (\{.*\}) -->$")     # 同 common/inspect/naming.py 的 _STATUS_LINE
NOT_DONE = ("tool-calls", "unknown")                                # 这一步结束了,智能体还要接着跑
PART_EVENTS = {"step-start": "step_start", "text": "text", "reasoning": "reasoning", "tool": "tool_use",
               "step-finish": "step_finish"}
RUNNING, FINAL, PLAIN, ERROR = "running", "final", "plain", "error"
PLAIN_SETTLE_S = 30.0       # 答完了但末行不是状态注释:多等一会儿,收尾可能还会要求重写
MAX_FETCH_ERRORS = 3
FETCH_TIMEOUT_S = 10.0


# ---------------------------------------------------------------- 消息
def reply_text(message: dict) -> str:
    """一条消息的正文(同落盘守护进程:text 部分,去掉 synthetic / ignored)。"""
    return "\n\n".join(str(p.get("text") or "") for p in message.get("parts") or []
                       if isinstance(p, dict) and p.get("type") == "text" and not p.get("synthetic")
                       and not p.get("ignored") and p.get("text"))


def has_status_line(text: str) -> bool:
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    m = STATUS_LINE.match(lines[-1]) if lines else None
    if not m:
        return False
    try:
        return isinstance(json.loads(m.group(1)), dict)
    except ValueError:
        return False


def reply_state(messages: list) -> str:
    """running:还在跑;final:答完且末行是状态注释;plain:答完但没有状态注释;error:最后一条是错误(如已中止)。"""
    if not messages:
        return RUNNING
    info = messages[-1].get("info") or {}
    if info.get("role") != "assistant":
        return RUNNING
    if info.get("error"):
        return ERROR
    if not (info.get("time") or {}).get("completed") or info.get("finish") in NOT_DONE:
        return RUNNING
    return FINAL if has_status_line(reply_text(messages[-1])) else PLAIN


def settle(fetch: Callable[[], list], timeout_s: float, settle_s: float = 5.0, poll_s: float = 1.0,
           clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> tuple[list, str]:
    """轮询到结束 → (消息, 结局)。结局:done / plain(没有状态注释,等够 PLAIN_SETTLE_S)/ error / timeout。
    fetch 抛 OSError / ValueError 连续 MAX_FETCH_ERRORS 次 → unreachable。"""
    end, last_n, quiet_since, errors, messages = clock() + max(0.0, timeout_s), -1, None, 0, []
    while True:
        try:
            messages, errors = fetch(), 0
        except (OSError, ValueError):
            errors += 1
            if errors >= MAX_FETCH_ERRORS:
                return messages, "unreachable"
        state, now = reply_state(messages), clock()
        if state == ERROR:
            return messages, "error"
        if state in (FINAL, PLAIN) and len(messages) == last_n and quiet_since is not None:
            if now - quiet_since >= (settle_s if state == FINAL else max(settle_s, PLAIN_SETTLE_S)):
                return messages, "done" if state == FINAL else "plain"
        elif state in (FINAL, PLAIN):
            quiet_since = now
        else:
            quiet_since = None
        last_n = len(messages)
        if now >= end:
            return messages, "timeout"
        sleep(poll_s)


# ---------------------------------------------------------------- 事件
def seen_step_finishes(lines: list[str]) -> set[str]:
    """run 的事件流里已经有的步骤(step_finish 的 part ID)。"""
    seen = set()
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        part = event.get("part") if isinstance(event, dict) and event.get("type") == "step_finish" else None
        if isinstance(part, dict) and part.get("id"):
            seen.add(str(part["id"]))
    return seen


def _event(kind: str, part: dict, session_id: str, created: Any) -> dict:
    stamp = (part.get("time") or {}).get("start") if isinstance(part.get("time"), dict) else None
    return {"type": kind, "timestamp": stamp or created, "sessionID": session_id, "part": part}


def missing_events(messages: list, seen: set[str], session_id: str) -> list[dict]:
    """助手消息里事件流没有的完整步骤(step-start … step-finish),按 run --format json 的事件形状。没收尾的半截步骤不补。"""
    out: list[dict] = []
    for message in messages:
        info = message.get("info") or {}
        if info.get("role") != "assistant":
            continue
        created, group = (info.get("time") or {}).get("created"), []
        for part in message.get("parts") or []:
            kind = PART_EVENTS.get(part.get("type")) if isinstance(part, dict) else None
            if kind is None:
                continue
            group = [] if kind == "step_start" else group
            group.append(_event(kind, part, session_id, created))
            if kind == "step_finish":
                out += group if str(part.get("id") or "") not in seen else []
                group = []
    return out


# ---------------------------------------------------------------- 接口
def fetch_messages(url: str, session_id: str, password: str = "", timeout: float = FETCH_TIMEOUT_S) -> list:
    """GET /session/{id}/message;设了 OPENCODE_SERVER_PASSWORD 时带 HTTP Basic(口令只进请求头)。"""
    req = urllib.request.Request("%s/session/%s/message" % (url.rstrip("/"), session_id))
    if password:
        req.add_header("Authorization", "Basic " + base64.b64encode(("opencode:" + password).encode()).decode())
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if not isinstance(data, list):
        raise ValueError("消息列表不是 JSON 数组")
    return data


def follow(url: str, session_id: str, events_file: Path, timeout_s: float, settle_s: float,
           out=sys.stdout) -> dict:
    """等收尾并补打事件 → {"settle": 结局, "appended": 补了几条事件, "messages": 消息条数}。"""
    password = os.environ.get("OPENCODE_SERVER_PASSWORD", "")
    messages, outcome = settle(lambda: fetch_messages(url, session_id, password), timeout_s, settle_s)
    try:
        lines = Path(events_file).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    extra = missing_events(messages, seen_step_finishes(lines), session_id) if outcome != "unreachable" else []
    for event in extra:
        out.write(json.dumps(event, ensure_ascii=False) + "\n")
    out.flush()
    return {"settle": outcome, "appended": len(extra), "messages": len(messages)}


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="巡检发题后等收尾,把事件流里没有的步骤补打到标准输出")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("follow")
    p.add_argument("--url", required=True)
    p.add_argument("--session", required=True)
    p.add_argument("--events", type=Path, required=True)
    p.add_argument("--timeout", type=float, default=180.0)
    p.add_argument("--settle", type=float, default=5.0)
    p.add_argument("--record", type=Path)
    a = ap.parse_args(argv)
    result = follow(a.url, a.session, a.events, a.timeout, a.settle)
    if a.record:
        a.record.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    print("等收尾:%s,补了 %d 条事件(会话共 %d 条消息)" % (result["settle"], result["appended"], result["messages"]),
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
